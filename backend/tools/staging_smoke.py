# ruff: noqa: E501
"""Smoke client for a DEPLOYED staging API. Two commands, both explicit:

    python tools/staging_smoke.py check --api https://<staging api host> --tenant <tenant uuid>
    python tools/staging_smoke.py task  --api https://<staging api host> --tenant <tenant uuid> --allow-model-call

    python tools/staging_smoke.py create-tenant --api https://<staging api host> --owner <owner user uuid>

    python tools/staging_smoke.py tenant-data --api https://<staging api host> --tenant <tenant uuid>

``tenant-data`` is read-only: the owner's token reads this tenant's agent and task lists (200), the SAME token is refused
on a random other tenant (never 200), and no token is refused (401). It proves the isolation boundary on the hosted stack.

    python tools/staging_smoke.py show --api https://<staging api host> --tenant <tenant uuid> --task <task uuid>

``show`` is read-only and makes no model call: it prints the task's and its steps' status, error code and error message
(text the platform wrote, cut to 300 characters), for reading why a task failed.

``create-tenant`` makes the ONE demo workspace through the admin API (the token must belong to a platform
admin); it creates a tenant row, an owner membership and an audit row on staging and prints the new tenant id.

``check`` is read-only and calls nothing but your own API: ``/health``, ``/ready`` (database and auth) and the
authenticated ``/me``. ``task`` creates ONE agent and ONE task whose single step is a model call, waits for
the separate worker to finish it and prints the structured result and the execution records. That step makes
the deployment's configured model provider answer (an external, billable call), so it refuses to run without
``--allow-model-call``.

The bearer token is read with a hidden prompt (or ``NEXORO_STAGING_TOKEN`` if you set it yourself), is sent
only to the host you named, only over https (plain http only for loopback), is never printed, and redirects
are refused so it cannot be forwarded elsewhere. Nothing here touches the database, E2B or any other service.
"""

import argparse
import getpass
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any, Protocol
from uuid import UUID, uuid4


class Transport(Protocol):
    def __call__(
        self, base: str, method: str, path: str, token: str, body: dict[str, Any] | None = None
    ) -> tuple[int, Any]: ...


TERMINAL = frozenset({"completed", "failed", "cancelled"})
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
TOKEN_VARIABLE = "NEXORO_STAGING_TOKEN"  # noqa: S105 - a variable name, not a credential


class SmokeError(Exception):
    """A refusal or a failed check. Messages carry fixed text and status codes, never a token or a body."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # the token must never follow a redirect to another host


def check_url(api: str) -> str:
    parts = urllib.parse.urlsplit(api)
    host = parts.hostname or ""
    if parts.scheme != "https" and not (parts.scheme == "http" and host in LOOPBACK):
        raise SmokeError("the API address must be https (plain http only for loopback)")
    if (
        not host
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or parts.path not in ("", "/")
    ):
        raise SmokeError("the API address must be a bare origin: scheme://host[:port]")
    return f"{parts.scheme}://{parts.netloc}"


def http(
    base: str, method: str, path: str, token: str, body: dict[str, Any] | None = None
) -> tuple[int, Any]:
    """One request to ``base`` only. Returns (status, parsed JSON or None)."""
    data = json.dumps(body).encode() if body is not None else None
    headers = (
        {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        if token
        else {"Accept": "application/json"}
    )
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)  # noqa: S310 - scheme checked by check_url
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=20) as reply:  # noqa: S310
            raw, status = reply.read(1_000_000), reply.status
    except urllib.error.HTTPError as refused:
        raw, status = refused.read(1_000_000), refused.code
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SmokeError("the API could not be reached") from None
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, None


def _expect(status: int, wanted: int, what: str) -> None:
    if status != wanted:
        raise SmokeError(f"{what}: expected HTTP {wanted}, got {status}")


def check(base: str, tenant: str, token: str, call: Transport) -> dict[str, Any]:
    """Read-only: liveness, readiness and who the token is. Raises ``SmokeError`` on the first failure."""
    status, _ = call(base, "GET", "/health", "")
    _expect(status, 200, "health")
    status, ready = call(base, "GET", "/ready", "")
    _expect(status, 200, "ready")
    checks = (ready or {}).get("checks", {})
    if (
        (ready or {}).get("status") != "ready"
        or not checks
        or not all(v is True for v in checks.values())
    ):
        raise SmokeError("ready: not every readiness check passed")
    status, me = call(base, "GET", f"/api/v1/client/tenants/{tenant}/me", token)
    _expect(status, 200, "authenticated /me (is the token for this tenant?)")
    return {"ready": sorted(checks), "role": (me or {}).get("role")}


LISTS = ("agents", "tasks")


def tenant_data(base: str, tenant: str, token: str, call: Transport, other: str) -> dict[str, Any]:
    """Read-only isolation check. ``other`` is a tenant the token has no membership in."""
    own: dict[str, int] = {}
    for name in LISTS:
        status, rows = call(base, "GET", f"/api/v1/client/tenants/{tenant}/{name}", token)
        _expect(status, 200, f"own {name}")
        own[name] = len(rows) if isinstance(rows, list) else -1
    for name in LISTS:
        status, _ = call(base, "GET", f"/api/v1/client/tenants/{other}/{name}", token)
        if status not in (403, 404):
            raise SmokeError(f"other tenant {name}: expected HTTP 403 or 404, got {status}")
        status, _ = call(base, "GET", f"/api/v1/client/tenants/{tenant}/{name}", "")
        _expect(status, 401, f"{name} without a token")
    return {"own_rows": own, "other_tenant": "refused", "no_token": "refused"}


def _cut(value: Any) -> str | None:
    return None if value is None else str(value)[:300]


def show_task(base: str, tenant: str, task: str, token: str, call: Transport) -> dict[str, Any]:
    root = f"/api/v1/client/tenants/{tenant}/tasks/{task}"
    status, state = call(base, "GET", root, token)
    _expect(status, 200, "read task")
    status, steps = call(base, "GET", f"{root}/steps", token)
    _expect(status, 200, "read steps")
    return {
        "status": (state or {}).get("status"),
        "error_code": _cut((state or {}).get("error_code")),
        "error_message": _cut((state or {}).get("error_message")),
        "steps": [
            {
                "status": s.get("status"),
                "error_code": _cut(s.get("error_code")),
                "error_message": _cut(s.get("error_message")),
            }
            for s in steps or []
        ],
    }


def create_tenant(base: str, owner: str, token: str, call: Transport) -> dict[str, Any]:
    body = {"owner_user_id": owner, "name": "Smoke test"}
    status, made = call(base, "POST", "/api/v1/admin/tenants", token, body)
    _expect(status, 201, "create tenant (is the token a platform admin's?)")
    return {"tenant_id": (made or {}).get("tenant_id")}


def run_task(
    base: str,
    tenant: str,
    token: str,
    call: Transport,
    *,
    timeout: float = 120.0,
    poll: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    root = f"/api/v1/client/tenants/{tenant}"
    status, agent = call(
        base,
        "POST",
        f"{root}/agents",
        token,
        {"name": "staging-smoke", "instructions": "Answer in one short sentence.", "tier": "nano"},
    )
    _expect(status, 201, "create agent")
    step = {
        "title": "answer",
        "input": {
            "model": {
                "model": "nano",
                "prompt": "Say that the staging workflow works.",
                "max_tokens": 50,
            }
        },
    }
    status, made = call(
        base,
        "POST",
        f"{root}/tasks",
        token,
        {"title": "staging smoke", "agent_id": agent["id"], "steps": [step]},
    )
    _expect(status, 201, "create task")
    task, deadline = made["id"], now() + timeout
    state: dict[str, Any] = made
    while state.get("status") not in TERMINAL:
        if now() >= deadline:
            raise SmokeError(
                f"the task {task} did not finish in {timeout:.0f}s (is a worker running for this tenant?)"
            )
        sleep(poll)
        status, state = call(base, "GET", f"{root}/tasks/{task}", token)
        _expect(status, 200, "read task")
    _, steps = call(base, "GET", f"{root}/tasks/{task}/steps", token)
    _, executions = call(base, "GET", f"{root}/sandbox/executions?task_id={task}", token)
    return {
        "task": task,
        "status": state["status"],
        "attempts": state.get("attempts"),
        "steps": [
            {"status": s.get("status"), "output": str(s.get("output"))[:300]} for s in steps or []
        ],
        "executions": [
            {
                k: e.get(k)
                for k in ("backend", "isolation", "status", "cleanup", "worker", "attempt")
            }
            for e in executions or []
        ],
    }


def _token() -> str:
    token = (
        os.environ.get(TOKEN_VARIABLE, "").strip()
        or getpass.getpass("staging bearer token (hidden): ").strip()
    )
    if not token:
        raise SmokeError("no token was given")
    return token


def main(
    argv: Sequence[str] | None = None, call: Transport | None = None, token: str | None = None
) -> int:
    parser = argparse.ArgumentParser(prog="staging_smoke", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "task"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--api", required=True)
        cmd.add_argument("--tenant", required=True)
    data = sub.add_parser("tenant-data")
    data.add_argument("--api", required=True)
    data.add_argument("--tenant", required=True)
    shown = sub.add_parser("show")
    shown.add_argument("--api", required=True)
    shown.add_argument("--tenant", required=True)
    shown.add_argument("--task", required=True)
    made = sub.add_parser("create-tenant")
    made.add_argument("--api", required=True)
    made.add_argument("--owner", required=True)
    sub.choices["task"].add_argument("--allow-model-call", action="store_true")
    sub.choices["task"].add_argument("--timeout", type=float, default=120.0)
    args = parser.parse_args(argv)
    try:
        base = check_url(args.api)
        transport: Transport = call or http
        if args.command == "create-tenant":
            owner = str(UUID(args.owner))
            print(
                json.dumps({"ok": True, **create_tenant(base, owner, token or _token(), transport)})
            )
            return 0
        UUID(args.tenant)
        if args.command == "show":
            result = show_task(
                base, args.tenant, str(UUID(args.task)), token or _token(), transport
            )
            print(json.dumps({"ok": True, **result}, indent=2))
            return 0
        if args.command == "tenant-data":
            result = tenant_data(base, args.tenant, token or _token(), transport, str(uuid4()))
            print(json.dumps({"ok": True, **result}))
            return 0
        if args.command == "task" and not args.allow_model_call:
            raise SmokeError(
                "task refused: its step makes the configured model provider answer (an external, billable call); pass --allow-model-call to allow it"
            )
        secret = token if token is not None else _token()
        if args.command == "check":
            print(json.dumps({"ok": True, **check(base, args.tenant, secret, transport)}))
            return 0
        result = run_task(base, args.tenant, secret, transport, timeout=args.timeout)
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "completed" else 1
    except (SmokeError, ValueError) as refused:
        print(
            f"ERROR: {refused if isinstance(refused, SmokeError) else 'the tenant or owner must be a UUID'}"
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
