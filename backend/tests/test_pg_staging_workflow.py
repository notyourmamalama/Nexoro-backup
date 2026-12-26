# ruff: noqa: E501, S603
"""ONE connected Nexoro workflow on a REAL local PostgreSQL 17, with a REAL separate worker process:

    authenticated API request -> PostgreSQL -> the production dispatcher in its own OS process
    -> sandbox manager (in-process backend; no E2B) -> step results and execution records in PostgreSQL
    -> the same authenticated API reads the result

It is the staging path with the staging database replaced by a disposable local cluster (no TLS, no
Supabase) and the model replaced by a scripted provider. Nothing leaves the machine. It proves the wiring and
the isolation rules; it is NOT a staging verification and says nothing about E2B."""

import base64
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.pg_support import (
    APP_PASSWORD,
    KEY_ID,
    KEY_SECRET,
    Cluster,
    Member,
    provisioned_cluster,
    rows,
    scalar,
    wait_until,
)
from tests.test_pg_integration import Stack, _binaries, _worker_env

pytestmark = pytest.mark.pgreal
BACKEND = Path(__file__).resolve().parents[1]
STEP = {"model": {"model": "nano", "prompt": "summarise", "max_tokens": 50}}
LEASE, BEAT = "6", "2"
API_PASSWORD = "Zx9-Qw8-Er7-Ty6-Ui5-Op4-As3-Df2-Gh1-Jk0-Lm9-Nb8"  # noqa: S105 - a throwaway value


@pytest.fixture(scope="module")
def cluster() -> Iterator[Cluster]:
    c = provisioned_cluster(_binaries())
    try:
        yield c
    finally:
        c.stop()


@pytest.fixture(scope="module")
def stack(cluster: Cluster) -> Iterator[Stack]:
    s = Stack(cluster)
    try:
        yield s
    finally:
        s.engine.dispose()


class Api:
    """The production API over the disposable cluster, called with real signed bearer tokens."""

    def __init__(self, stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
        from fastapi.testclient import TestClient

        import app.production_app as production
        from app.core.security.signature import build_token_verifier as real_verifier
        from tests.jwt_support import ScriptedSource, ec_key, jwk_ec, jwks, sign

        self._sign, self._key = sign, ec_key("staging-workflow")
        source = ScriptedSource(jwks(jwk_ec(self._key, "k1")))
        monkeypatch.setattr(
            production,
            "build_token_verifier",
            lambda settings: real_verifier(settings, source=source),
        )
        monkeypatch.setattr(
            production, "create_app_engine", lambda *a, **k: stack.cluster.app_engine()
        )
        for name, value in (
            ("ENVIRONMENT", "staging"),
            ("SUPABASE_URL", "https://abcdefgh.supabase.co"),
            ("AUTH_JWT_ALGORITHMS", "ES256"),
        ):
            monkeypatch.setenv(name, value)
        self.client = TestClient(
            production.create_production_app(
                {
                    "ENVIRONMENT": "staging",
                    "SUPABASE_PROJECT_REF": "abcdefgh",
                    "DATABASE_ADMIN_URL": "postgresql://x:y@db.example/postgres",
                    "NEXORO_APP_DB_PASSWORD": API_PASSWORD,
                    "NEXORO_PRINCIPAL_KEY_ID": KEY_ID,
                    "NEXORO_PRINCIPAL_KEY": base64.urlsafe_b64encode(KEY_SECRET).decode(),
                }
            )
        )

    def auth(self, who: Member) -> dict[str, str]:
        now = int(time.time())
        claims = {
            "iss": "https://abcdefgh.supabase.co/auth/v1",
            "aud": "authenticated",
            "sub": str(who.user),
            "iat": now - 60,
            "exp": now + 3600,
            "aal": "aal2",
        }
        return {"Authorization": "Bearer " + self._sign(claims, self._key, "ES256", "k1")}

    def url(self, who: Member, path: str) -> str:
        return f"/api/v1/client/tenants/{who.tenant}{path}"

    def get(self, who: Member, path: str, as_: Member | None = None) -> Any:
        return self.client.get(self.url(who, path), headers=self.auth(as_ or who))

    def post(self, who: Member, path: str, body: dict[str, Any], as_: Member | None = None) -> Any:
        return self.client.post(self.url(who, path), headers=self.auth(as_ or who), json=body)

    def create_task(self, owner: Member, steps: int = 1) -> str:
        agent = self.post(
            owner, "/agents", {"name": "Nano", "instructions": "Be brief.", "tier": "nano"}
        )
        assert agent.status_code == 201
        made = self.post(
            owner,
            "/tasks",
            {
                "title": "staging workflow",
                "agent_id": agent.json()["id"],
                "steps": [{"title": f"step {i + 1}", "input": STEP} for i in range(steps)],
            },
        )
        assert made.status_code == 201 and made.json()["status"] == "queued"
        return str(made.json()["id"])


@pytest.fixture
def api(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> Api:
    return Api(stack, monkeypatch)


class Worker:
    """One OS process running the real ``app.worker.main`` (``tests.worker_launcher``)."""

    def __init__(
        self, cluster: Cluster, service: Member, name: str, seconds: float, log: Path, *flags: str
    ) -> None:
        env = {
            k: v
            for k, v in os.environ.items()
            if k in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")
        }
        env.update(_worker_env(cluster, [service], [service], {}))
        if os.environ.get("NEXORO_DISPATCH_SOURCE"):  # the clients come from the database instead
            del env["NEXORO_DISPATCH_TARGETS"]
            env["NEXORO_DISPATCH_SOURCE"] = "database"
        env.update(
            PYTHONPATH=str(BACKEND), NEXORO_DISABLE_DOTENV="1", IT_WORKER_NAME=name,
            IT_MODEL_SECONDS=str(seconds), IT_PG_PORT=str(cluster.port), IT_PG_PASSWORD=APP_PASSWORD,
            IT_PG_DATABASE=cluster.dbname, NEXORO_WORKER_POLL_SECONDS="0.2",
            NEXORO_TASK_LEASE_SECONDS=LEASE, NEXORO_TASK_HEARTBEAT_SECONDS=BEAT,
        )  # fmt: skip
        self.log = log
        self.process = subprocess.Popen(
            [sys.executable, "-m", "tests.worker_launcher", *flags],
            cwd=BACKEND, env=env, stdin=subprocess.DEVNULL, stdout=log.open("wb"), stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )  # fmt: skip

    def text(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
            try:
                self.process.wait(30)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(30)


@pytest.fixture
def workers(cluster: Cluster, tmp_path: Path) -> Iterator[Any]:
    started: list[Worker] = []

    def start(service: Member, name: str, seconds: float, *flags: str) -> Worker:
        started.append(Worker(cluster, service, name, seconds, tmp_path / f"{name}.log", *flags))
        return started[-1]

    yield start
    for w in started:  # whatever a test did, never leave a worker behind
        if w.process.poll() is None:
            w.process.kill()
            w.process.wait(30)


def task_row(cluster: Cluster, task: str) -> tuple[Any, ...]:
    return rows(
        cluster, "SELECT status, attempts, claimed_by FROM nexoro.tasks WHERE id = %s", [task]
    )[0]


def step_rows(cluster: Cluster, task: str) -> list[tuple[Any, ...]]:
    return rows(
        cluster,
        "SELECT step_order, status, output, completed_at FROM nexoro.task_steps WHERE task_id = %s ORDER BY step_order",
        [task],
    )


# ---------------------------------------------------------------------------- the workflow


def test_one_task_travels_from_the_api_through_a_separate_worker_and_back_to_the_api(
    stack: Stack, cluster: Cluster, api: Api, workers: Any
) -> None:
    service = stack.member(role="member")  # the dispatcher's own service identity
    owner, outsider = (
        stack.member(service.tenant),
        stack.member(role="owner"),
    )  # outsider owns ANOTHER tenant
    viewer = stack.member(owner.tenant, "viewer")
    task = api.create_task(owner)
    assert task_row(cluster, task) == ("queued", 0, None)  # persisted by the API, claimed by no one

    worker = workers(service, "stg-w1", 0.2, "--once")  # a separate OS process, one pass
    assert worker.process.wait(120) == 0, worker.text()[-1500:]

    # the result, read back through the same authenticated API
    read = api.get(owner, f"/tasks/{task}")
    assert (
        read.status_code == 200
        and read.json()["status"] == "completed"
        and read.json()["attempts"] == 1
    )
    [step] = api.get(owner, f"/tasks/{task}/steps").json()
    assert step["status"] == "completed" and step["output"], step  # a structured result, not empty
    assert "done" in str(step["output"])  # the scripted model's answer
    # execution and audit records persisted by the worker, readable through the API
    [execution] = api.get(owner, f"/sandbox/executions?task_id={task}").json()
    assert (execution["backend"], execution["status"], execution["cleanup"]) == (
        "in_process",
        "completed",
        "done",
    )
    assert execution["worker"] == "stg-w1" and execution["attempt"] == 1
    assert task_row(cluster, task) == ("completed", 1, None)  # the claim was released
    assert (
        scalar(cluster, "SELECT count(*) FROM nexoro.usage_records WHERE task_id = %s", [task]) >= 1
    )

    # tenant isolation and authorization, end to end
    assert api.get(owner, f"/tasks/{task}", as_=outsider).status_code in (
        403,
        404,
    )  # not a member of this tenant
    assert api.get(outsider, f"/tasks/{task}").status_code == 404  # another tenant cannot see it
    assert api.get(outsider, "/tasks").json() == []
    assert (
        api.get(owner, f"/tasks/{task}", as_=viewer).status_code == 403
    )  # a viewer has no task access
    assert (
        api.post(owner, "/tasks", {"title": "x"}, as_=viewer).status_code == 403
    )  # nor can it create one
    assert api.get(owner, f"/sandbox/executions?task_id={task}", as_=viewer).status_code == 403
    assert "Bearer" not in worker.text() and APP_PASSWORD not in worker.text()
    assert os.environ.get("NEXORO_SANDBOX_BACKEND", "") == ""  # no E2B anywhere in this workflow


def test_a_task_the_worker_may_not_serve_is_never_touched(
    stack: Stack, cluster: Cluster, api: Api, workers: Any
) -> None:
    served = stack.member(role="member")
    other = stack.member(role="owner")  # a different tenant the worker has no identity for
    task = api.create_task(other)
    worker = workers(served, "stg-w2", 0.1, "--once")
    assert worker.process.wait(120) == 0, worker.text()[-1500:]
    assert task_row(cluster, task) == (
        "queued",
        0,
        None,
    )  # nobody outside the dispatcher's targets runs it
    assert (
        scalar(cluster, "SELECT count(*) FROM nexoro.sandbox_executions WHERE task_id = %s", [task])
        == 0
    )


def test_a_killed_worker_resumes_from_the_completed_step_and_its_execution_is_recovered(
    stack: Stack, cluster: Cluster, api: Api, workers: Any
) -> None:
    service = stack.member(role="member")
    owner = stack.member(service.tenant)
    task = api.create_task(owner, steps=2)
    dead = workers(
        service, "stg-dead", 4
    )  # each model call takes 4 s: step 1 finishes, step 2 is in flight
    assert wait_until(
        lambda: [r[1] for r in step_rows(cluster, task)] == ["completed", "running"], 90, 0.1
    ), dead.text()[-1500:]
    first_done = step_rows(cluster, task)[0]
    dead.process.kill()  # no SIGTERM, no cleanup: the lease just stops being renewed
    dead.process.wait(30)

    rescuer = workers(service, "stg-rescue", 0.2)
    assert wait_until(lambda: task_row(cluster, task)[0] == "completed", 90, 0.2), rescuer.text()[
        -1500:
    ]
    assert task_row(cluster, task) == ("completed", 2, None)  # reclaimed once, finished once
    done = step_rows(cluster, task)
    assert [r[1] for r in done] == ["completed", "completed"]
    assert (
        done[0][2:] == first_done[2:]
    )  # step 1's checkpoint (output and time) was kept, never redone
    assert (
        scalar(cluster, "SELECT count(*) FROM nexoro.usage_records WHERE task_id = %s", [task]) >= 2
    )  # both steps, attempt 2 added its own
    executions = rows(
        cluster,
        "SELECT attempt, worker, status, outcome_code, cleanup FROM nexoro.sandbox_executions WHERE task_id = %s ORDER BY attempt",
        [task],
    )
    assert executions == [
        (
            1,
            "stg-dead",
            "abandoned",
            "worker_lost",
            "done",
        ),  # recovered by the next attempt, not left running
        (2, "stg-rescue", "completed", None, "done"),
    ]
    result = api.get(owner, f"/tasks/{task}").json()  # and the API tells the same story
    assert result["status"] == "completed" and result["attempts"] == 2
    rescuer.stop()
    assert rescuer.process.returncode == 0
