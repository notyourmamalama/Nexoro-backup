# ruff: noqa: E501
"""The staging smoke client, offline: a fake transport stands in for the deployed API. No socket is opened."""

import importlib.util
import json
import urllib.request
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

SPEC = importlib.util.spec_from_file_location(
    "staging_smoke", Path(__file__).resolve().parents[1] / "tools" / "staging_smoke.py"
)
assert SPEC is not None and SPEC.loader is not None
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)

TENANT = str(uuid4())
BASE = "https://staging-api.example.com"
TOKEN = "tok-secret-value-123"  # noqa: S105 - synthetic


class Api:
    """A scripted API: records every call, answers the smoke client's requests."""

    def __init__(self, ready: bool = True, final: str = "completed", stall: bool = False) -> None:
        self.calls: list[tuple[str, str, str, str, dict[str, Any] | None]] = []
        self.ready, self.final, self.stall, self.reads = ready, final, stall, 0

    def __call__(
        self, base: str, method: str, path: str, token: str, body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        self.calls.append((base, method, path, token, body))
        if path == "/health":
            return 200, {"status": "ok"}
        if path == "/ready":
            return 200, {
                "status": "ready" if self.ready else "not_ready",
                "checks": {"database": self.ready, "auth": True},
            }
        if path.endswith("/me"):
            return (200, {"role": "owner"}) if token else (401, None)
        if path.endswith("/agents"):
            return 201, {"id": "agent-1"}
        if path.endswith("/steps"):
            return 200, [{"status": "completed", "output": {"text": "the staging workflow works"}}]
        if "/sandbox/executions" in path:
            return 200, [
                {
                    "backend": "in_process",
                    "isolation": "logical",
                    "status": "completed",
                    "cleanup": "done",
                    "worker": "stg-1",
                    "attempt": 1,
                }
            ]
        if method == "POST" and path.endswith("/tasks"):
            return 201, {"id": "task-1", "status": "queued", "attempts": 0}
        self.reads += 1
        status = "running" if self.stall or self.reads < 2 else self.final
        return 200, {"id": "task-1", "status": status, "attempts": 1}


def test_check_is_read_only_and_reports_readiness_and_role() -> None:
    api = Api()
    out = smoke.check(BASE, TENANT, TOKEN, api)
    assert out == {"ready": ["auth", "database"], "role": "owner"}
    assert {c[1] for c in api.calls} == {"GET"}  # nothing is written
    assert [c[3] for c in api.calls] == [
        "",
        "",
        TOKEN,
    ]  # the token goes only to the authenticated route


def test_a_not_ready_deployment_fails_the_check() -> None:
    with pytest.raises(smoke.SmokeError, match="readiness"):
        smoke.check(BASE, TENANT, TOKEN, Api(ready=False))


def test_a_token_for_another_tenant_fails_the_check() -> None:
    with pytest.raises(smoke.SmokeError, match="authenticated /me"):
        smoke.check(BASE, TENANT, "", Api())


def test_task_creates_one_agent_and_one_model_task_and_reports_the_structured_result() -> None:
    api = Api()
    result = smoke.run_task(BASE, TENANT, TOKEN, api, sleep=lambda s: None)
    writes = [(c[1], c[2].rsplit("/", 1)[-1], c[4]) for c in api.calls if c[1] == "POST"]
    assert [w[1] for w in writes] == ["agents", "tasks"]  # exactly one agent and one task
    task_body = writes[1][2]
    assert (
        task_body is not None
        and len(task_body["steps"]) == 1
        and "model" in task_body["steps"][0]["input"]
    )
    assert result["status"] == "completed" and result["attempts"] == 1
    assert result["steps"][0]["status"] == "completed" and "works" in result["steps"][0]["output"]
    assert result["executions"][0]["cleanup"] == "done"
    assert TOKEN not in json.dumps(result)


def test_a_task_that_never_finishes_times_out_naming_the_task_not_the_token() -> None:
    clock = iter(range(0, 1000, 10))
    with pytest.raises(smoke.SmokeError, match="did not finish") as refused:
        smoke.run_task(
            BASE,
            TENANT,
            TOKEN,
            Api(stall=True),
            timeout=30,
            sleep=lambda s: None,
            now=lambda: float(next(clock)),
        )
    assert TOKEN not in str(refused.value)


def test_the_task_command_refuses_without_the_explicit_model_call_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = Api()
    assert smoke.main(["task", "--api", BASE, "--tenant", TENANT], call=api, token=TOKEN) == 2
    assert (
        "--allow-model-call" in capsys.readouterr().out and api.calls == []
    )  # not even a request was made


def test_the_commands_run_end_to_end_and_never_print_the_token(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert smoke.main(["check", "--api", BASE, "--tenant", TENANT], call=Api(), token=TOKEN) == 0
    assert (
        smoke.main(
            ["task", "--api", BASE, "--tenant", TENANT, "--allow-model-call"],
            call=Api(final="failed"),
            token=TOKEN,
        )
        == 1
    )
    out = capsys.readouterr().out
    assert TOKEN not in out and '"ok": true' in out and '"status": "failed"' in out


@pytest.mark.parametrize(
    "api",
    [
        "http://staging-api.example.com",
        "ftp://x",
        "https://user:pw@h.example",
        "https://h.example/path",
        "https://h.example/?q=1",
        "https://h.example/#f",
        "staging-api.example.com",
        "",
    ],
)
def test_only_a_bare_https_origin_is_accepted(api: str) -> None:
    with pytest.raises(smoke.SmokeError):
        smoke.check_url(api)
    assert (
        smoke.check_url("http://127.0.0.1:8000") == "http://127.0.0.1:8000"
    )  # loopback may be plain http
    assert smoke.check_url("https://staging-api.example.com/") == "https://staging-api.example.com"


def test_a_bad_tenant_is_refused_before_any_request(capsys: pytest.CaptureFixture[str]) -> None:
    api = Api()
    assert (
        smoke.main(["check", "--api", BASE, "--tenant", "not-a-uuid"], call=api, token=TOKEN) == 2
    )
    assert api.calls == []


def test_redirects_are_never_followed_so_the_token_cannot_leave_the_named_host() -> None:
    handler = smoke._NoRedirect()
    request = urllib.request.Request(BASE + "/x", headers={"Authorization": "Bearer " + TOKEN})  # noqa: S310
    assert (
        handler.redirect_request(request, None, 302, "Found", {}, "https://evil.example/") is None
    )


OWNER = str(uuid4())


def test_create_tenant_posts_the_owner_and_a_name_to_the_admin_route_and_prints_no_token(
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = Api()

    def call(
        base: str, method: str, path: str, token: str, body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        api.calls.append((base, method, path, token, body))
        return 201, {"tenant_id": "11111111-1111-1111-1111-111111111111"}

    code = smoke.main(["create-tenant", "--api", BASE, "--owner", OWNER], call=call, token=TOKEN)
    out = capsys.readouterr().out
    assert code == 0 and "11111111-1111-1111-1111-111111111111" in out and TOKEN not in out
    body = {"owner_user_id": OWNER, "name": "Smoke test"}
    assert api.calls == [(BASE, "POST", "/api/v1/admin/tenants", TOKEN, body)]


def test_create_tenant_refuses_a_bad_owner_and_a_non_201(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        smoke.main(["create-tenant", "--api", BASE, "--owner", "srv-abc"], call=Api(), token=TOKEN)
        == 2
    )
    assert "UUID" in capsys.readouterr().out
    refuse = lambda *a, **k: (403, None)  # noqa: E731
    assert (
        smoke.main(["create-tenant", "--api", BASE, "--owner", OWNER], call=refuse, token=TOKEN)
        == 2
    )
    out = capsys.readouterr().out
    assert "got 403" in out and TOKEN not in out
    assert (
        smoke.main(
            ["create-tenant", "--api", "http://staging-api.example.com", "--owner", OWNER],
            call=Api(),
            token=TOKEN,
        )
        == 2
    )


def test_tenant_data_reads_own_lists_and_needs_the_other_tenant_and_no_token_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[tuple[str, str, str]] = []

    def call(
        base: str, method: str, path: str, token: str, body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        calls.append((method, path, token))
        if not token:
            return 401, None
        return (200, []) if TENANT in path else (404, None)

    assert (
        smoke.main(["tenant-data", "--api", BASE, "--tenant", TENANT], call=call, token=TOKEN) == 0
    )
    out = capsys.readouterr().out
    assert '"own_rows": {"agents": 0, "tasks": 0}' in out and TOKEN not in out
    assert all(m == "GET" for m, _, _ in calls) and len(calls) == 6
    others = {p.split("/")[5] for _, p, t in calls if TENANT not in p}
    assert len(others) == 1 and others != {TENANT}  # one random other tenant, never the demo one


@pytest.mark.parametrize("leak", [200, 500])
def test_tenant_data_fails_if_another_tenant_is_readable_or_errors(
    capsys: pytest.CaptureFixture[str], leak: int
) -> None:
    def call(
        base: str, method: str, path: str, token: str, body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        if not token:
            return 401, None
        return (200, []) if TENANT in path else (leak, [])

    assert (
        smoke.main(["tenant-data", "--api", BASE, "--tenant", TENANT], call=call, token=TOKEN) == 2
    )
    assert f"got {leak}" in capsys.readouterr().out


def test_tenant_data_fails_when_an_unauthenticated_read_succeeds(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def call(
        base: str, method: str, path: str, token: str, body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        return (200, []) if TENANT in path else (404, None)

    assert (
        smoke.main(["tenant-data", "--api", BASE, "--tenant", TENANT], call=call, token=TOKEN) == 2
    )
    assert "without a token" in capsys.readouterr().out


def test_show_prints_the_platform_error_fields_only_makes_get_calls_and_never_the_token(
    capsys: pytest.CaptureFixture[str],
) -> None:
    task = str(uuid4())
    calls: list[tuple[str, str]] = []

    def call(
        base: str, method: str, path: str, token: str, body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        calls.append((method, path))
        if path.endswith("/steps"):
            return 200, [
                {
                    "status": "failed",
                    "output": {"secret": "x"},
                    "error_code": "provider_unavailable",
                    "error_message": "m" * 500,
                }
            ]
        return 200, {
            "status": "failed",
            "error_code": "step_failed",
            "error_message": "step failed",
        }

    assert (
        smoke.main(
            ["show", "--api", BASE, "--tenant", TENANT, "--task", task], call=call, token=TOKEN
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "provider_unavailable" in out and "step_failed" in out and TOKEN not in out
    assert (
        "secret" not in out and "m" * 301 not in out
    )  # step output is not printed; messages are cut
    assert [m for m, _ in calls] == ["GET", "GET"]
    assert (
        smoke.main(
            ["show", "--api", BASE, "--tenant", TENANT, "--task", "nope"], call=call, token=TOKEN
        )
        == 2
    )
