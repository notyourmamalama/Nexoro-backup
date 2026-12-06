# ruff: noqa: E501
"""LOCAL ONLY: ``dev_stack`` with a SECOND throwaway workspace, for the two-customer sign-in check (S6-T01).

    cd backend; $env:PYTHONPATH = "."; $env:NEXORO_IT_PG_BIN = "<PostgreSQL 17 bin>"
    .\\.venv\\Scripts\\python.exe tools/dev_stack_two.py --stop-file <path> [--fake-sign-in]

Creating the stop file does what Ctrl+C does: ``dev_stack`` stops and removes only the two folders it made.

``--fake-sign-in`` serves a loopback stand-in for Supabase on port 8001 (password, refresh, logout) with two TEST
accounts below; build the frontend with NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:8001. ``POST /control`` makes new
sessions short-lived and unrefreshable (``ttl``) or makes logout fail (``fail_logout``). Without it, real Supabase
sign-in is used: NEXORO_DEV_OWNER_IDS names account A's user id and NEXORO_DEV_B_ID account B's."""

import _thread
import argparse
import json
import os
import secrets
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware

from tools import dev_stack as stack

TENANT_B = uuid5(NAMESPACE_URL, "nexoro-dev-stack:tenant-b")
SERVICE_B = uuid5(
    NAMESPACE_URL, "nexoro-dev-stack:worker-service-b"
)  # the dispatcher refuses a shared one
FAKE_B = uuid5(NAMESPACE_URL, "nexoro-dev-stack:demo-owner-b")
TEST_PASSWORD = "local-test-only-two-workspaces"  # noqa: S105 - the stand-in's own test accounts
TEST_EMAILS = ("a@example.test", "b@example.test")  # A owns the first workspace, B the second
STAFF = uuid5(NAMESPACE_URL, "nexoro-dev-stack:staff")  # a platform administrator with no workspace
STAFF_EMAIL = "staff@example.test"
NEW_OWNER = uuid5(
    NAMESPACE_URL, "nexoro-dev-stack:new-owner"
)  # signs in; its user row exists only once staff create its workspace
NEW_OWNER_EMAIL = "new-owner@example.test"


def fake_sign_in(users: list[UUID], key: Any) -> FastAPI:
    """Replaces ``dev_stack.dev_issuer``: the Supabase endpoints the browser uses, nothing else."""
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(
        CORSMiddleware, allow_origins=stack.ORIGINS, allow_methods=["*"], allow_headers=["*"]
    )
    accounts = {
        **dict(zip(TEST_EMAILS, (users[0], FAKE_B), strict=True)),
        STAFF_EMAIL: STAFF,
        NEW_OWNER_EMAIL: NEW_OWNER,
    }
    state: dict[str, Any] = {"ttl": 3600, "fail_logout": False}
    refreshable: dict[str, UUID] = {}

    def issue(who: UUID) -> dict[str, str]:
        now = int(time.time())
        claims = {"iss": stack.ISSUER, "aud": "authenticated", "sub": str(who), "iat": now - 5}
        claims["exp"] = now + state["ttl"]
        refresh = secrets.token_urlsafe(24)
        refreshable[refresh] = who
        return {
            "access_token": stack.sign(claims, key, "ES256", "dev1"),
            "refresh_token": refresh,
        }

    @api.post("/auth/v1/token")
    def token(grant_type: str, body: dict[str, str]) -> dict[str, str]:
        if grant_type == "password" and body.get("password") == TEST_PASSWORD:
            who = accounts.get(body.get("email", ""))
        elif grant_type == "refresh_token" and state["ttl"] >= 3600:
            who = refreshable.pop(body.get("refresh_token", ""), None)
        else:
            who = None
        if who is None:
            raise HTTPException(status_code=400, detail="refused")
        return issue(who)

    @api.post("/auth/v1/logout")
    def logout() -> Response:
        return Response(status_code=500 if state["fail_logout"] else 204)

    @api.post("/control")
    def control(body: dict[str, Any]) -> dict[str, Any]:
        state.update({k: v for k, v in body.items() if k in state})
        return state

    return api


def add_second_workspace(owner_b: UUID) -> None:
    """Wraps ``dev_stack``'s seed and environment so the throwaway database holds a second workspace."""
    seed, runtime_env = stack.seed, stack.runtime_env

    def seed_two(cluster: Any, owners: list[UUID], delay: float) -> dict[str, UUID]:
        ids = seed(cluster, owners, delay)
        with cluster.admin() as conn:
            conn.execute(
                "INSERT INTO nexoro.users (id, is_platform_admin) VALUES (%s, true)", [STAFF]
            )
            conn.execute("INSERT INTO nexoro.tenants (id) VALUES (%s)", [TENANT_B])
            for user, role in ((owner_b, "owner"), (SERVICE_B, "member")):
                conn.execute("INSERT INTO nexoro.users (id) VALUES (%s)", [user])
                conn.execute(
                    "INSERT INTO nexoro.memberships (user_id, tenant_id, role, status) VALUES (%s, %s, %s, 'active')",
                    [user, TENANT_B, role],
                )
        owner = stack.principal_of(stack.Member(TENANT_B, owner_b, "owner"))
        agents = stack.AgentService(
            stack.PostgresAgentRepository(cluster.app_engine(pool_size=2), cluster.signer())
        )
        name, description, instructions = stack.LEAD
        agents.create(
            owner,
            stack.AgentCreate(
                name=name,
                description=description,
                instructions=instructions,
                tier="worker",
                coordinator=True,
            ),
        )
        for name, description, instructions in stack.SPECIALISTS:
            agents.create(
                owner,
                stack.AgentCreate(
                    name=name, description=description, instructions=instructions, tier="nano"
                ),
            )
        print(f"  second     tenant {TENANT_B}", flush=True)
        return ids

    def env_two(args: argparse.Namespace, ref: str, url: str, storage: str) -> dict[str, str]:
        env = runtime_env(args, ref, url, storage)
        env["NEXORO_DISPATCH_TARGETS"] += f",{TENANT_B}:{SERVICE_B}"
        allowed = json.loads(env["NEXORO_MODEL_ALLOWED"])
        allowed[str(TENANT_B)] = list(stack.ALIASES)
        env["NEXORO_MODEL_ALLOWED"] = json.dumps(allowed)
        print(f"  files      {storage}", flush=True)
        return env

    stack.seed, stack.runtime_env = seed_two, env_two


def main() -> int:
    parser = argparse.ArgumentParser(description="Two throwaway workspaces on the local stack")
    parser.add_argument("--stop-file", type=Path, required=True)
    parser.add_argument("--fake-sign-in", action="store_true")
    parser.add_argument(
        "--fake-mail", action="store_true", help="AgentMail runs over an in-memory stand-in"
    )
    parser.add_argument("--delay", default="0.3", help="seconds each scripted model call takes")
    args = parser.parse_args()
    if args.stop_file.exists():
        sys.exit("the stop file already exists: remove it first")
    owner_b = FAKE_B
    if args.fake_sign_in:
        stack.dev_issuer = fake_sign_in
    else:
        owner_b = UUID(os.environ.get("NEXORO_DEV_B_ID", ""))
        if str(owner_b) in os.environ.get("NEXORO_DEV_OWNER_IDS", ""):
            sys.exit("account B must not also own the first workspace")
    if args.fake_mail:
        import app.production_app as production
        from tools import fake_mail

        fake_mail.install(production)
    add_second_workspace(owner_b)
    provision = stack.provisioned_cluster

    def provision_and_say(binaries: Path) -> Any:
        cluster = provision(binaries)
        print(f"  database   {cluster.root}", flush=True)
        return cluster

    stack.provisioned_cluster = provision_and_say

    def watch() -> None:
        while not args.stop_file.exists():
            time.sleep(0.5)
        _thread.interrupt_main()

    # interrupt_main does nothing where SIGINT is ignored, as it can be for a background process
    signal.signal(signal.SIGINT, signal.default_int_handler)
    threading.Thread(target=watch, daemon=True, name="stop-file").start()
    return stack.main(
        [
            "--auth",
            "dev" if args.fake_sign_in else "supabase",
            "--model",
            "scripted",
            "--delay",
            args.delay,
        ]
    )


if __name__ == "__main__":
    raise SystemExit(main())
