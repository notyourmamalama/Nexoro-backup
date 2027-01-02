# ruff: noqa: E501, F811
"""S2-T08: the usage API over a REAL PostgreSQL, through the PRODUCTION app (marker pgreal).

Model-call token records (what a real model call writes) are stored through the real repository, then read
back by ``GET /usage/records`` and ``GET /usage/summary`` with real JWT authentication: per-tenant totals,
tenant isolation, and the viewer refusal. The model calls themselves are recorded with a provider double:
this proves the reporting path, not real inference."""

import base64
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from app.usage.service import UsageService
from tests.pg_support import KEY_ID, KEY_SECRET, Member, principal_of
from tests.test_pg_integration import Stack, pg_cluster, stack  # noqa: F401 - the shared fixtures

pytestmark = pytest.mark.pgreal


def production_client(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, extra_env: dict[str, str] | None = None
) -> tuple[Any, Callable[[Member], dict[str, str]], Callable[[Member, str], str]]:
    """The PRODUCTION app on the disposable PostgreSQL with real JWT authentication:
    (client, headers for a member, usage url for a member). Shared with the Stage 2 live harness."""
    from fastapi.testclient import TestClient

    import app.production_app as production
    from app.core.security.signature import build_token_verifier as real_verifier
    from tests.jwt_support import ScriptedSource, ec_key, jwk_ec, jwks, sign

    key = ec_key("usage-api")
    source = ScriptedSource(jwks(jwk_ec(key, "k1")))
    monkeypatch.setattr(
        production, "build_token_verifier", lambda s: real_verifier(s, source=source)
    )
    monkeypatch.setattr(
        production, "create_app_engine", lambda *args, **kw: stack.cluster.app_engine()
    )
    for name, value in (
        ("ENVIRONMENT", "staging"),
        ("SUPABASE_URL", "https://abcdefgh.supabase.co"),
        ("AUTH_JWT_ALGORITHMS", "ES256"),
    ):
        monkeypatch.setenv(name, value)
    env = {
        "ENVIRONMENT": "staging",
        "SUPABASE_PROJECT_REF": "abcdefgh",
        "DATABASE_ADMIN_URL": "postgresql://x:y@db.example/postgres",
        "NEXORO_APP_DB_PASSWORD": "Zx9-Qw8-Er7-Ty6-Ui5-Op4-As3-Df2-Gh1-Jk0-Lm9-Nb8",
        "NEXORO_PRINCIPAL_KEY_ID": KEY_ID,
        "NEXORO_PRINCIPAL_KEY": base64.urlsafe_b64encode(KEY_SECRET).decode(),
        **(extra_env or {}),
    }
    client = TestClient(production.create_production_app(env))

    def token(who: Member) -> dict[str, str]:
        now = int(time.time())
        claims = {
            "iss": "https://abcdefgh.supabase.co/auth/v1",
            "aud": "authenticated",
            "sub": str(who.user),
            "aal": "aal2",
            "iat": now - 60,
            "exp": now + 3600,
        }
        return {"Authorization": "Bearer " + sign(claims, key, "ES256", "k1")}

    def url(m: Member, path: str) -> str:
        return f"/api/v1/client/tenants/{m.tenant}/usage/{path}"

    return client, token, url


def test_the_usage_api_reports_model_token_totals_per_tenant_on_real_postgres(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:  # noqa: F811
    a, b = stack.member(role="owner"), stack.member(role="owner")
    viewer_a = stack.member(a.tenant, "viewer")
    agent_a, agent_b = stack.agent(a), stack.agent(b)
    usage = UsageService(stack.usage_repo, stack.tasks_repo)
    runs = ((a, agent_a, 1000, 250), (a, agent_a, 400, 100), (b, agent_b, 7, 3))
    task_of: dict[int, object] = {}
    for n, (who, agent, tokens_in, tokens_out) in enumerate(runs):
        task = stack.task(who, agent, steps=({"model": {"model": "nano", "prompt": "p"}},))
        claimed = stack.claim(who, f"w{n}")
        assert claimed is not None and claimed.id == task.id
        step = stack.tasks_repo.list_steps(principal_of(who), task.id)[0]
        usage.record_model_call(
            principal_of(who),
            claimed,
            f"w{n}",
            step.id,
            0,
            "nvidia",
            "model-x",
            tokens_in,
            tokens_out,
            "nano",
        )
        task_of[n] = task.id

    client, token, url = production_client(stack, monkeypatch)

    # tenant A: two model calls, 1400 input and 350 output tokens, every record carrying alias and task
    summary_a = client.get(url(a, "summary") + "?category=model_input_tokens", headers=token(a))
    assert summary_a.status_code == 200
    [row] = summary_a.json()
    assert (row["records"], Decimal(row["quantity"]), row["unit"]) == (2, Decimal(1400), "token")
    out_a = client.get(url(a, "summary") + "?category=model_output_tokens", headers=token(a)).json()
    assert [(r["records"], Decimal(r["quantity"])) for r in out_a] == [(2, Decimal(350))]
    records = client.get(
        url(a, "records") + "?category=model_input_tokens", headers=token(a)
    ).json()
    assert sorted(Decimal(r["quantity"]) for r in records) == [Decimal(400), Decimal(1000)]
    assert {r["task_id"] for r in records} == {str(task_of[0]), str(task_of[1])}
    assert {r["provider"] for r in records} == {"nvidia"} and {
        r["resource_id"] for r in records
    } == {"model-x"}
    assert {r["provenance"]["alias"] for r in records} == {"nano"}
    assert all("tenant_id" not in r and "idempotency_key" not in r for r in records)  # not exposed
    # tenant B sees only its own, and A's task ids are not reachable through B
    b_in = client.get(url(b, "summary") + "?category=model_input_tokens", headers=token(b)).json()
    assert [(r["records"], Decimal(r["quantity"])) for r in b_in] == [(1, Decimal(7))]
    b_records = client.get(url(b, "records"), headers=token(b)).json()
    assert {r["task_id"] for r in b_records if r["task_id"]} == {str(task_of[2])}
    assert client.get(url(b, "records") + f"?task_id={task_of[0]}", headers=token(b)).json() == []
    assert client.get(url(a, "summary"), headers=token(b)).status_code in (
        403,
        404,
    )  # not a member of A
    # a viewer may not read usage, and no token is no access
    assert client.get(url(a, "summary"), headers=token(viewer_a)).status_code == 403
    assert client.get(url(a, "records")).status_code == 401
