# ruff: noqa: E501, S603
"""The production API as a REAL uvicorn OS process, against a throwaway local PostgreSQL.

How to run (same variable as the other real-PostgreSQL tests):

    NEXORO_IT_PG_BIN="C:\\path\\to\\postgresql-17\\bin" uv run pytest tests/test_pg_process.py -q

Each test starts ``python -m uvicorn tests.pg_launcher:factory --factory`` (see that module for the
two test-only substitutions) with ONLY a synthetic environment, talks to it over real HTTP on
127.0.0.1, and always terminates the process (and the cluster) in ``finally``. Output goes to a log
file in a temp directory, never a pipe, so a chatty process cannot block; the file is scanned for
every secret the process was given."""

import base64
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from tests.jwt_support import ec_key, jwk_ec, jwks, sign
from tests.pg_support import (
    APP_PASSWORD,
    KEY_ID,
    KEY_SECRET,
    Cluster,
    Member,
    _free_port,
    add_member,
    provisioned_cluster,
    scalar,
)
from tests.test_pg_integration import _binaries

pytestmark = pytest.mark.pgreal
BACKEND = Path(__file__).resolve().parents[1]
APP_DB_PASSWORD = "Zx9-Qw8-Er7-Ty6-Ui5-Op4-As3-Df2-Gh1-Jk0-Lm9-Nb8"
PRINCIPAL_KEY = base64.urlsafe_b64encode(KEY_SECRET).decode()
ISSUER = "https://abcdefgh.supabase.co/auth/v1"
SECRETS = (APP_PASSWORD, APP_DB_PASSWORD, PRINCIPAL_KEY, base64.b64encode(KEY_SECRET).decode())
KEY = ec_key("process-api")


@pytest.fixture(scope="module")
def cluster() -> Iterator[Cluster]:
    c = provisioned_cluster(_binaries())
    try:
        yield c
    finally:
        c.stop()  # also stops it when a test left the server down


@dataclass
class Api:
    process: subprocess.Popen[bytes]
    base: str
    log: Path
    client: httpx.Client

    def text(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def get(self, path: str, **kw: Any) -> httpx.Response:
        return self.client.get(self.base + path, **kw)

    def post(self, path: str, **kw: Any) -> httpx.Response:
        return self.client.post(self.base + path, **kw)

    def wait_for(self, check: Callable[[], bool], seconds: float, what: str) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                pytest.fail(
                    f"the API process exited ({self.process.returncode}) while waiting for {what}\n{self.text()[-1500:]}"
                )
            try:
                if check():
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        pytest.fail(f"timed out waiting for {what}\n{self.text()[-1500:]}")

    def interrupt(self) -> None:
        """The platform's graceful stop: Ctrl+Break to the process group on Windows, SIGTERM elsewhere."""
        if os.name == "nt":
            self.process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            self.process.send_signal(signal.SIGTERM)


def _environment(cluster: Cluster, tmp: Path, **overrides: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")
    }
    env.update(
        {
            "PYTHONPATH": str(BACKEND),
            "NEXORO_DISABLE_DOTENV": "1",
            "ENVIRONMENT": "staging",
            "SUPABASE_URL": "https://abcdefgh.supabase.co",
            "AUTH_JWT_ALGORITHMS": "ES256",
            "SUPABASE_PROJECT_REF": "abcdefgh",
            "DATABASE_ADMIN_URL": "postgresql://x:y@db.example/postgres",
            "NEXORO_APP_DB_PASSWORD": APP_DB_PASSWORD,
            "NEXORO_PRINCIPAL_KEY_ID": KEY_ID,
            "NEXORO_PRINCIPAL_KEY": PRINCIPAL_KEY,
            "IT_JWKS": jwks(jwk_ec(KEY, "k1")).decode(),
            "IT_PG_PORT": str(cluster.port),
            "IT_PG_PASSWORD": APP_PASSWORD,
            "IT_PG_DATABASE": cluster.dbname,
        }
    )
    env.update(overrides)
    return {k: v for k, v in env.items() if v != ""}


@contextmanager
def running_api(
    cluster: Cluster, tmp_path: Path, *, wait_ready: bool = True, **overrides: str
) -> Iterator[Api]:
    port = _free_port()
    log = tmp_path / "api.log"
    out = log.open("wb")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "tests.pg_launcher:factory",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "info",
        ],
        cwd=BACKEND,
        env=_environment(cluster, tmp_path, **overrides),
        stdin=subprocess.DEVNULL,
        stdout=out,
        stderr=subprocess.STDOUT,
        creationflags=flags,
    )
    api = Api(process, f"http://127.0.0.1:{port}", log, httpx.Client(timeout=5, trust_env=False))
    try:
        if wait_ready:
            api.wait_for(
                lambda: api.get("/health").status_code == 200, 60, "the API to answer /health"
            )
        yield api
    finally:
        api.client.close()
        if process.poll() is None:  # whatever the test did, never leave the process behind
            process.kill()
        process.wait(timeout=30)
        out.close()


def token(who: Member, audience: str = "authenticated") -> dict[str, str]:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": audience,
        "sub": str(who.user),
        "aal": "aal2",
        "iat": now - 60,
        "exp": now + 3600,
    }
    return {"Authorization": "Bearer " + sign(claims, KEY, "ES256", "k1")}


def tenant(m: Member) -> str:
    return f"/api/v1/client/tenants/{m.tenant}"


def assert_no_secrets(text: str, *extra: str) -> None:
    for secret in (*SECRETS, *extra):
        assert secret not in text, "a secret appeared in the process log"


# ---------------------------------------------------------------------------- the tests


def test_a_real_uvicorn_process_serves_liveness_readiness_and_authenticated_tenant_requests(
    cluster: Cluster, tmp_path: Path
) -> None:
    owner_a, owner_b = add_member(cluster, role="owner"), add_member(cluster, role="owner")
    viewer_a = add_member(cluster, owner_a.tenant, "viewer")
    with running_api(cluster, tmp_path) as api:
        assert api.process.poll() is None
        assert api.get("/health").json()["status"] == "ok"
        ready = api.get("/ready")
        assert (ready.status_code, ready.json()) == (
            200,
            {"status": "ready", "checks": {"database": True, "auth": True}},
        )
        # authentication
        assert api.get(tenant(owner_a) + "/me").status_code == 401
        assert (
            api.get(tenant(owner_a) + "/me", headers=token(owner_a, "wrong-audience")).status_code
            == 401
        )
        me = api.get(tenant(owner_a) + "/me", headers=token(owner_a))
        assert (me.status_code, me.json()["role"]) == (200, "owner")
        # cross-tenant: A's member is nobody in B, and B cannot read A's agent
        assert api.get(tenant(owner_b) + "/me", headers=token(owner_a)).status_code in (403, 404)
        made = api.post(
            tenant(owner_a) + "/agents",
            headers=token(owner_a),
            json={"name": "Nano", "instructions": "Be brief.", "tier": "nano"},
        )
        assert made.status_code == 201
        agent = made.json()["id"]
        assert (
            scalar(
                cluster,
                "SELECT tier FROM nexoro.agent_versions WHERE agent_id = %s AND version = 1",
                [UUID(agent)],
            )
            == "nano"
        )
        assert api.get(tenant(owner_b) + "/agents", headers=token(owner_b)).json() == []
        assert (
            api.get(f"{tenant(owner_b)}/agents/{agent}", headers=token(owner_b)).status_code == 404
        )
        # authorization: a viewer reads, cannot create
        assert api.get(tenant(owner_a) + "/agents", headers=token(viewer_a)).status_code == 200
        assert (
            api.post(
                tenant(owner_a) + "/agents",
                headers=token(viewer_a),
                json={"name": "x", "instructions": "y"},
            ).status_code
            == 403
        )
        sent = token(owner_a)["Authorization"].removeprefix("Bearer ")
    assert_no_secrets(api.text(), sent)
    assert "Traceback" not in api.text()


def test_a_database_outage_is_detected_liveness_holds_and_the_api_recovers(
    cluster: Cluster, tmp_path: Path
) -> None:
    member = add_member(cluster, role="owner")
    with running_api(cluster, tmp_path) as api:
        assert api.get("/ready").status_code == 200
        assert (
            api.get(tenant(member) + "/me", headers=token(member)).status_code == 200
        )  # warms the pool
        cluster.stop_server()  # a real outage: the server process is gone
        try:
            api.wait_for(
                lambda: api.get("/ready").status_code == 503, 30, "readiness to notice the outage"
            )
            down = api.get("/ready")
            assert down.json() == {
                "status": "not_ready",
                "checks": {"database": False, "auth": True},
            }
            assert "127.0.0.1" not in down.text and "nexoro_app" not in down.text
            assert api.get("/health").status_code == 200  # alive, though not ready
            during = api.get(tenant(member) + "/me", headers=token(member))
            assert (
                during.status_code == 503
                and "psycopg" not in during.text
                and "127.0.0.1" not in during.text
            )
        finally:
            cluster.start_server()  # always restore, so later tests and cleanup see a running server
        api.wait_for(lambda: api.get("/ready").status_code == 200, 60, "readiness to recover")
        assert api.get(tenant(member) + "/me", headers=token(member)).status_code == 200
        assert api.process.poll() is None  # it never crashed
    assert_no_secrets(api.text())


def test_a_graceful_stop_finishes_the_server_cleanly_with_no_secret_in_the_log(
    cluster: Cluster, tmp_path: Path
) -> None:
    member = add_member(cluster, role="owner")
    with running_api(cluster, tmp_path) as api:
        assert api.get(tenant(member) + "/me", headers=token(member)).status_code == 200
        api.interrupt()
        code = api.process.wait(timeout=30)
    log = api.text()
    # uvicorn re-raises the signal it handled once it has finished: Ctrl+Break ends with 3 on Windows,
    # SIGTERM with -15 elsewhere; the log lines below prove the shutdown itself was orderly
    assert code in ({3} if os.name == "nt" else {0, -signal.SIGTERM}), log[-1500:]
    assert "Shutting down" in log and "Finished server process" in log
    assert_no_secrets(log)
    assert "Traceback" not in log


@pytest.mark.parametrize(
    ("label", "change"),
    [
        ("no principal key", {"NEXORO_PRINCIPAL_KEY": "", "NEXORO_PRINCIPAL_KEY_ID": ""}),
        ("no token verification", {"AUTH_JWT_ALGORITHMS": ""}),
        ("development environment", {"ENVIRONMENT": "development"}),
        ("password too short", {"NEXORO_APP_DB_PASSWORD": "short"}),
    ],
)
def test_a_misconfigured_process_refuses_to_start_and_names_no_secret(
    label: str, change: dict[str, str], cluster: Cluster, tmp_path: Path
) -> None:
    with running_api(cluster, tmp_path, wait_ready=False, **change) as api:
        api.process.wait(timeout=60)
        assert api.process.returncode not in (0, None), label
    log = api.text()
    assert "production configuration refused" in log, (label, log[-800:])
    assert_no_secrets(log)
    with pytest.raises(httpx.HTTPError):  # nothing is listening: it never served a request
        httpx.get(api.base + "/health", timeout=2, trust_env=False)
