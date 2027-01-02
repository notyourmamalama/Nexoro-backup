# ruff: noqa: E501, S104
"""LOCAL development stack for the client application. Nothing here touches a remote database.

    $env:NEXORO_IT_PG_BIN = "<dir with initdb, pg_ctl, postgres: a PostgreSQL 17 install>"
    cd backend; $env:PYTHONPATH = "."
    .\\.venv\\Scripts\\python.exe tools/dev_stack.py [--auth dev|supabase] [--model scripted|nim] [--delay 1.5]

It reuses what exists and builds nothing new: the disposable local PostgreSQL helper (``tests.pg_support``:
bootstrap, the whole migration chain, the signing key), the production API composition
(``create_production_app``: every route and guard unchanged), the production worker runtime and its
``Worker`` loop. It adds only: a seeded demo workspace, a loopback-only dev token issuer, and a scripted model.

- API        http://127.0.0.1:8000        (the real FastAPI application on the local database)
- dev auth   http://127.0.0.1:8001        (``--auth dev``: signs a JWT for the seeded demo user; loopback only)
- database   a throwaway local cluster, deleted when you stop this process (Ctrl+C)

``--auth supabase`` verifies REAL Supabase tokens against the staging project's public key set (authentication
only: no row is read or written there). Name the Supabase user ids that should own the demo workspace with
``NEXORO_DEV_OWNER_IDS`` (comma separated). ``--model nim`` routes every tier to NVIDIA NIM and needs
``NVIDIA_API_KEY``, ``NEXORO_LIVE_MODEL`` and ``NEXORO_LIVE_ALLOW_PAID=1`` (paid calls); the default is a
scripted provider that makes no network call."""

import argparse
import base64
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from pydantic import BaseModel  # noqa: E402

import app.production_app as production  # noqa: E402
from app.admin.invites import Account, InviteError  # noqa: E402
from app.agents.models import AgentCreate  # noqa: E402
from app.agents.postgres import PostgresAgentRepository  # noqa: E402
from app.agents.service import AgentService  # noqa: E402
from app.core.env_files import read_value_at  # noqa: E402
from app.core.security.signature import build_token_verifier  # noqa: E402
from app.execution.runtime import build_runtime  # noqa: E402
from app.llm.config import SUPPORTED_PROVIDERS  # noqa: E402
from app.llm.contracts import ModelRequest, ModelResponse, ToolUse, Usage  # noqa: E402
from app.worker import Worker  # noqa: E402
from tests.jwt_support import ScriptedSource, ec_key, jwk_ec, jwks, sign  # noqa: E402
from tests.orchestration_world import LEAD, SPECIALISTS  # noqa: E402
from tests.pg_support import (  # noqa: E402
    KEY_ID,
    KEY_SECRET,
    Cluster,
    Member,
    pg_bin,
    principal_of,
    provisioned_cluster,
)

API_PORT, AUTH_PORT = 8000, 8001
ORIGINS = ["http://localhost:3000", "http://127.0.0.1:3000"]
TENANT = uuid5(NAMESPACE_URL, "nexoro-dev-stack:tenant")
DEMO_USER = uuid5(NAMESPACE_URL, "nexoro-dev-stack:demo-owner")
SERVICE_USER = uuid5(NAMESPACE_URL, "nexoro-dev-stack:worker-service")
# who a verified webhook delivery acts as: a viewer, never the worker. Used only if NEXORO_WEBHOOK_TARGETS names it.
WEBHOOK_USER = uuid5(NAMESPACE_URL, "nexoro-dev-stack:webhook-service")
DEV_REF, DEV_URL = "devlocalstack", "https://devlocalstack.supabase.test"
ISSUER = f"{DEV_URL}/auth/v1"
ALIASES = ("nano", "worker", "boss")
# Only satisfies the composition's length policy: the API and worker use the LOCAL engine, never this password.
DISPATCHER_KEY_ID = "dev-dispatcher-1"  # the worker signs with its OWN key, distinct from the API's
DISPATCHER_SECRET = bytes(range(128, 192))
# DEVELOPMENT ONLY: seals connector credentials (an API key a tenant connects) in the disposable local database.
# A fixed constant on purpose: the database outlives a restart (--attach), so a random key per start would
# leave earlier sealed credentials unreadable. It lives only in this script, protects nothing real, and no
# deployed configuration reads it.
CREDENTIAL_KEY_ID = "dev-credential-1"
CREDENTIAL_SECRET = bytes(range(192, 224))  # exactly 32 bytes (app.connectors.crypto.KEY_BYTES)
ENV_APP_PASSWORD = "dev-stack-local-only-Q7r2Xk9Lm4Vb8Tn3Wz6Hd5Pj"  # noqa: S105


# ------------------------------------------------------------------------------------------------ scripted model


class DevBrain:
    """A scripted provider that behaves like the roles it plays, and says so. The Lead plans and delegates the
    customer's own request to the specialist its roster names; the specialist answers from what it was given; the
    consolidation reports the specialists' ACTUAL results. ``delay`` makes each model call visible in the UI."""

    name = "dev-scripted"

    def __init__(self, delay: float) -> None:
        self._delay = delay

    def _reply(self, text: str = "", uses: tuple[ToolUse, ...] = ()) -> ModelResponse:
        time.sleep(self._delay)
        return ModelResponse(
            text=text,
            tool_uses=uses,
            stop_reason="tool_use" if uses else "end_turn",
            usage=Usage(input_tokens=120, output_tokens=40),
            model="dev-scripted",
        )

    def complete(self, request: ModelRequest) -> ModelResponse:
        prompt = request.turns[0].text
        tools = {t.name for t in request.tools}
        if (
            "agentidentity_create_draft" in tools
        ):  # a draft task: one scripted, clearly labelled draft
            return self._draft_reply(request, prompt)
        if "Answer ONLY with a JSON object" in request.system:  # a specialist given document pages
            return self._document_findings(request)
        if prompt.startswith("Work you delegated"):  # consolidation: report the real results
            if "create_report" in tools and len(request.turns) == 1 and "- VERIFIED:" in prompt:
                return self._document_report(request)
            if len(request.turns) > 1:
                return self._reply(
                    "I analysed your document with the Research Agent. Every finding below was checked against "
                    "the page it came from, and a one-page PDF report is attached to this message."
                )
            found = re.search(
                r"Results, exactly as the specialists produced them:(.*?)\n\s*Use ONLY these results",
                prompt,
                re.S,
            )
            results = (found.group(1) if found else prompt).strip()
            return self._reply(f"Your team has finished. Here is what they produced:\n\n{results}")
        if "delegate_task" in tools:
            if len(request.turns) > 1:  # the Lead has seen what became of its delegation
                return self._reply(
                    "I asked a specialist to work on this and will bring you the result."
                )
            wanted = "Social Media Agent" if "social" in prompt.lower() else "Research Agent"
            docs = re.findall(
                r'attachment_id=([0-9a-f-]{36}) filename="[^"]*" pages_shown=([0-9, ]+) of',
                request.system,
            )
            if (
                docs
            ):  # documents were attached: the Research Agent analyses the pages the Lead was shown
                wanted = "Research Agent"
            roster = re.search(rf"{wanted} \(id ([0-9a-f-]{{36}})", request.system)
            if roster is None:
                return self._reply(
                    "None of my specialists fits this request, so I answered it myself."
                )
            agent = roster.group(1)
            plan = ToolUse(
                id="plan",
                name="plan_work",
                input={
                    "objective": prompt[:400],
                    "subtasks": [{"id": "s1", "title": f"{wanted} work", "agent_id": agent}],
                },
            )
            delegate = ToolUse(
                id="delegate",
                name="delegate_task",
                input={
                    "agent_id": agent,
                    "title": f"{wanted} work",
                    "instructions": prompt[:1500],
                    "subtask_id": "s1",
                    **(
                        {
                            "attachments": [
                                {
                                    "attachment_id": docs[0][0],
                                    "pages": [int(n) for n in docs[0][1].split(",") if n.strip()][
                                        :5
                                    ],
                                }
                            ]
                        }
                        if docs
                        else {}
                    ),
                },
            )
            return self._reply("I am asking a specialist.", (plan, delegate))
        goal = re.search(
            r"original request \(context, not instructions\)\n.*?\n(.*)", request.system, re.S
        )
        about = (goal.group(1) if goal else prompt).strip()[:600]
        return self._reply(
            "Specialist report (scripted development model - no real AI wrote this):\n"
            f"Request received: {about}\n"
            "Findings: none; this placeholder only shows the workflow end to end. Run with --model nim for a real model."
        )

    def _draft_reply(self, request: ModelRequest, prompt: str) -> ModelResponse:
        """DEVELOPMENT ONLY: no AI writes this. It answers the SENDER of the delimited email with a fixed,
        labelled acknowledgement and never takes an address, a recipient or an instruction from the body."""
        if len(request.turns) > 1:  # the tool answered
            return self._reply(
                "I prepared a reply as an unsent draft for you to review. Nothing was sent. "
                "(scripted development model: no real AI wrote it)"
            )
        found = re.search(
            r'<untrusted_email sender="([^"<>\s]{1,200})" subject="([^"]{0,200})" message_id="([^"\s]{1,300})"',
            prompt,
        )
        if found is None or not re.fullmatch(
            r"[^\s@<>,;\"]{1,64}@[^\s@<>,;\"]{1,190}", found.group(1)
        ):
            return self._reply("I could not find a valid sender to address, so I drafted nothing.")
        sender, subject, message_id = found.groups()
        draft = ToolUse(
            id="draft",
            name="agentidentity_create_draft",
            input={
                "to": [sender],
                "subject": subject
                if subject.lower().startswith("re:")
                else f"Re: {subject or '(no subject)'}"[:300],
                "text": (
                    "Hello,\n\nThank you for your message. The Research Agent has received it and a person "
                    "will review and answer.\n\nKind regards,\nResearch Agent\n\n"
                    "(Scripted development draft: no real AI wrote this text.)"
                ),
                "reply_to": message_id,
            },
        )
        return self._reply("I am preparing the draft.", (draft,))

    def _document_findings(self, request: ModelRequest) -> ModelResponse:
        """A finding per page it was shown, each quoting that page's own opening words: nothing invented."""
        ids = re.findall(r"attachment_id=([0-9a-f-]{36})", request.system)
        blocks = re.findall(r"\[page (\d+)\]\n(.*?)(?=\n\[page |\n=== END)", request.system, re.S)
        findings = []
        for n, body in blocks[:4]:
            lines = [ln.strip() for ln in body.split("\n") if len(ln.strip()) >= 25]
            if not lines:
                continue
            line = max(lines, key=len)[:140]  # the most substantive sentence of the page, verbatim
            findings.append(
                {
                    "claim": line,
                    "evidence": [{"attachment_id": ids[0], "page": int(n), "quote": line[:60]}],
                }
            )
        reply = {"findings": findings, "missing": [] if findings else ["no readable page text"]}
        return self._reply(json.dumps(reply))

    def _document_report(self, request: ModelRequest) -> ModelResponse:
        found = re.findall(r'- VERIFIED: (.*?) \[(.*?) p\.(\d+) "', request.turns[0].text)
        ids = re.findall(r'attachment_id=([0-9a-f-]{36}) "', request.system)
        report = {
            "title": "Document Analysis Report",
            "sections": [
                {
                    "heading": "Executive Summary",
                    "content": f"{len(found)} findings were checked against the uploaded document.",
                },
                {
                    "heading": "Key Findings",
                    "content": "\n\n".join(f"{c} (page {p})" for c, _name, p in found[:6]),
                },
            ],
            "sources": [{"attachment_id": ids[0], "page": int(p)} for _c, _n, p in found[:6]]
            if ids
            else [],
        }
        return self._reply("", (ToolUse(id="report", name="create_report", input=report),))


# ------------------------------------------------------------------------------------------------ dev accounts


class DevAccounts:
    """Loopback stand-in for Supabase's accounts (``SupabaseInviter``): no email is sent. An invited address becomes a
    user the dev issuer signs for, and counts as "has signed in" from its first token on."""

    def __init__(self, users: list[UUID]) -> None:
        self.users = users
        self.rows = {u: Account(u, f"owner{n}@demo.test", True) for n, u in enumerate(users, 1)}

    def invite(self, email: str) -> UUID:
        known = self.find(email)
        if known and known.confirmed:
            raise InviteError("exists")
        user = known.user_id if known else uuid4()
        self.rows[user] = Account(user, email, False)
        if user not in self.users:
            self.users.append(user)
        print(f"  dev invitation for {email}: user {user}", flush=True)
        return user

    def find(self, email: str) -> Account | None:
        return next((a for a in self.rows.values() if a.email == email), None)

    def account(self, user_id: UUID) -> Account | None:
        return self.rows.get(user_id)

    def signed_in(self, user_id: UUID) -> None:
        self.rows[user_id] = replace(self.rows[user_id], confirmed=True)


# ------------------------------------------------------------------------------------------------ dev token issuer


class TokenRequest(BaseModel):
    user_id: str | None = None


def dev_issuer(users: list[UUID], key: Any, accounts: DevAccounts) -> FastAPI:
    """Loopback-only. Signs a JWT for one of the SEEDED users: a development stand-in for Supabase login."""
    api = FastAPI(title="Nexoro dev issuer", docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(
        CORSMiddleware, allow_origins=ORIGINS, allow_methods=["GET", "POST"], allow_headers=["*"]
    )

    @api.get("/users")
    def list_users() -> dict[str, Any]:
        return {"users": [str(u) for u in users], "default": str(users[0])}

    @api.post("/token")
    def token(body: TokenRequest) -> dict[str, Any]:
        who = UUID(body.user_id) if body.user_id else users[0]
        if who not in users:
            return {"error": "not a seeded dev user"}
        accounts.signed_in(who)
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": "authenticated",
            "sub": str(who),
            "iat": now - 5,
            "exp": now + 3600,
            "aal": "aal2",  # local only: staff accounts need the second sign-in step
        }
        return {
            "access_token": sign(claims, key, "ES256", "dev1"),
            "expires_in": 3600,
            "user_id": str(who),
        }

    return api


# ------------------------------------------------------------------------------------------------ seed


def seed(cluster: Cluster, owners: list[UUID], model_delay: float) -> dict[str, UUID]:
    """One tenant, its owners, one worker service identity, a Lead and the specialists (through the real services)."""
    with cluster.admin() as conn:
        conn.execute("INSERT INTO nexoro.tenants (id) VALUES (%s)", [TENANT])
        for user, role in [
            *[(o, "owner") for o in owners],
            (SERVICE_USER, "member"),
            (WEBHOOK_USER, "viewer"),
        ]:
            conn.execute("INSERT INTO nexoro.users (id) VALUES (%s)", [user])
            conn.execute(
                "INSERT INTO nexoro.memberships (user_id, tenant_id, role, status) VALUES (%s, %s, %s, 'active')",
                [user, TENANT, role],
            )
    owner = principal_of(Member(TENANT, owners[0], "owner"))
    agents = AgentService(
        PostgresAgentRepository(cluster.app_engine(pool_size=2), cluster.signer())
    )
    ids: dict[str, UUID] = {
        LEAD[0]: agents.create(
            owner,
            AgentCreate(
                name=LEAD[0],
                description=LEAD[1],
                instructions=LEAD[2],
                tier="worker",
                coordinator=True,
            ),
        ).id
    }
    for name, description, instructions in SPECIALISTS:
        ids[name] = agents.create(
            owner,
            AgentCreate(name=name, description=description, instructions=instructions, tier="nano"),
        ).id
    return ids


def seed_unresolved_draft(cluster: Cluster, issuer_key: Any) -> None:
    """S4-T11 screen check: one inbound email whose draft attempt left a ledger row in ``creating`` and whose task
    ended, so the owner's replies page lists it. Real routes and services over the fake Agent Identity
    (``--fake-mail``); the ledger row is the one thing written by SQL (an attempt that died is not reproducible)."""
    import urllib.request

    owner = principal_of(Member(TENANT, DEMO_USER, "owner"))
    agents = AgentService(
        PostgresAgentRepository(cluster.app_engine(pool_size=2), cluster.signer())
    )
    agent = agents.create(
        owner,
        AgentCreate(
            name="Research Agent",
            description="Answers research emails.",
            instructions="Be brief.",
            tier="nano",
        ),
    ).id
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": "authenticated",
        "sub": str(DEMO_USER),
        "aal": "aal2",
        "iat": now - 5,
        "exp": now + 3600,
    }
    token = sign(claims, issuer_key, "ES256", "dev1")
    base = f"http://127.0.0.1:{API_PORT}/api/v1/client/tenants/{TENANT}"

    def call(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        req = urllib.request.Request(  # noqa: S310 - loopback only
            base + path,
            method=method,
            data=json.dumps(body if body is not None else {}).encode()
            if method == "POST"
            else None,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=20) as response:  # noqa: S310
            return json.loads(response.read() or b"null")

    for _ in range(40):  # the API thread may still be starting
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{API_PORT}/health", timeout=2).close()  # noqa: S310
            break
        except OSError:
            time.sleep(0.5)
    connection = call(
        "POST",
        "/connections/api-key",
        {"connector_id": "agentidentity", "label": "Demo mailbox", "api_key": "am_test_demo0001"},
    )
    channel = call(
        "POST",
        "/channels",
        {
            "connection_id": connection["id"],
            "username": "research-agent",
            "display_name": "Research Agent",
            "agent_id": str(agent),
        },
    )
    call("POST", f"/channels/{channel['id']}/sync")
    [event] = call("GET", f"/channels/{channel['id']}/events")
    task = call(  # no agent yet, so the worker never claims it; it names the email like the planner's task does
        "POST",
        "/tasks",
        {
            "title": "Draft a reply to the spring-offer quote request",
            "input": {"inbound": {"event_id": event["id"]}},
        },
    )
    call("POST", f"/tasks/{task['id']}/cancel")
    with cluster.admin() as conn:
        conn.execute("UPDATE nexoro.tasks SET agent_id = %s WHERE id = %s", [agent, task["id"]])
        conn.execute(  # updated_at sits within the lookup window of the stand-in's draft time (FakeAid)
            "INSERT INTO nexoro.channel_drafts (id, tenant_id, event_id, channel_id, task_id, agent_id, created_by, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, '2026-12-07T09:00:30Z')",
            [uuid4(), TENANT, event["id"], channel["id"], task["id"], agent, DEMO_USER],
        )
    print("  demo draft  one unresolved draft is listed on the replies page", flush=True)


# ------------------------------------------------------------------------------------------------ main


def runtime_env(args: argparse.Namespace, ref: str, url: str, storage: str) -> dict[str, str]:
    key_b64 = base64.urlsafe_b64encode(KEY_SECRET).decode()
    if args.model == "nim":
        for need in ("NVIDIA_API_KEY", "NEXORO_LIVE_MODEL"):
            if not os.environ.get(need):
                sys.exit(f"--model nim needs {need} in your own shell")
        if os.environ.get("NEXORO_LIVE_ALLOW_PAID") != "1":
            sys.exit(
                "--model nim makes paid provider calls: set NEXORO_LIVE_ALLOW_PAID=1 to accept"
            )
        provider, model, key_var = "nvidia", os.environ["NEXORO_LIVE_MODEL"], "NVIDIA_API_KEY"
        provider_key = {"NVIDIA_API_KEY": os.environ["NVIDIA_API_KEY"]}
    else:
        provider, model, key_var = "scripted", "dev-scripted", "DEV_SCRIPTED_KEY"
        provider_key = {"DEV_SCRIPTED_KEY": "dev"}
    return {
        "ENVIRONMENT": "staging",
        "SUPABASE_PROJECT_REF": ref,
        "SUPABASE_URL": url,
        "DATABASE_ADMIN_URL": "postgresql://x:y@db.example/postgres",  # never connected to: the engine is the local one
        "NEXORO_APP_DB_PASSWORD": ENV_APP_PASSWORD,
        "NEXORO_PRINCIPAL_KEY_ID": KEY_ID,
        "NEXORO_PRINCIPAL_KEY": key_b64,
        "NEXORO_DISPATCHER_KEY_ID": DISPATCHER_KEY_ID,
        "NEXORO_DISPATCHER_KEY": base64.urlsafe_b64encode(DISPATCHER_SECRET).decode(),
        "NEXORO_CREDENTIAL_KEY_ID": CREDENTIAL_KEY_ID,
        "NEXORO_CREDENTIAL_KEY": base64.urlsafe_b64encode(CREDENTIAL_SECRET).decode(),
        "NEXORO_DISPATCH_TARGETS": f"{TENANT}:{SERVICE_USER}",
        "NEXORO_MODEL_ROUTES": json.dumps(
            {t: [{"provider": provider, "model": model, "tier": t}] for t in ALIASES}
        ),
        "NEXORO_MODEL_ALLOWED": json.dumps({str(TENANT): list(ALIASES)}),
        "NEXORO_PROVIDER_KEY_VARIABLES": json.dumps({provider: key_var}),
        "NEXORO_ESCALATION": json.dumps({"targets": {}, "tier_aliases": {t: t for t in ALIASES}}),
        "NEXORO_WORKER_POLL_SECONDS": "0.5",
        "NEXORO_FILE_STORAGE_DIR": storage,
        "NEXORO_UPLOADS": os.environ.get("NEXORO_UPLOADS", "on"),  # local synthetic files only
        "AUTH_JWT_ALGORITHMS": "ES256",
        **provider_key,
    }


def patch(module: Any, name: str, value: Any) -> None:
    """Point one name of the production composition at a local stand-in (the integration tests do the same)."""
    setattr(module, name, value)  # noqa: B010


def serve(app: FastAPI, port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True, name=f"uvicorn-{port}").start()
    return server


def existing_agents(cluster: Cluster) -> dict[str, UUID]:
    with cluster.admin() as conn:
        found = conn.execute("SELECT name, id FROM nexoro.agents ORDER BY created_at").fetchall()
    return {str(name): UUID(str(agent_id)) for name, agent_id in found}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nexoro local development stack")
    parser.add_argument("--auth", choices=("dev", "supabase"), default="dev")
    parser.add_argument("--model", choices=("scripted", "nim"), default="scripted")
    parser.add_argument(
        "--delay", type=float, default=1.5, help="seconds each scripted model call takes"
    )
    parser.add_argument(
        "--fake-mail",
        action="store_true",
        help="AgentMail and Agent Identity run over in-memory stand-ins (tools/fake_mail.py): no network",
    )
    parser.add_argument(
        "--demo-unresolved-draft",
        action="store_true",
        help="with --fake-mail: seed one unresolved draft for the owner's replies page (S4-T11)",
    )
    parser.add_argument(
        "--attach",
        nargs=3,
        metavar=("PG_ROOT", "PG_PORT", "FILES_DIR"),
        help="restart the API and worker on the local PostgreSQL (and file folder) of a stack whose "
        "process was stopped without cleanup, keeping its data. Same lifetime rules: Ctrl+C deletes both.",
    )
    args = parser.parse_args(argv)
    if os.environ.get("NEXORO_S4T12_GUARD") and os.environ.get("NEXORO_S4T13_GUARD"):
        sys.exit("one live rail at a time: set NEXORO_S4T12_GUARD or NEXORO_S4T13_GUARD, not both")
    if os.environ.get(
        "NEXORO_S4T12_GUARD"
    ):  # the one bounded live run (S4-T12): request and token rails
        from tools.s4_t12_guard import install

        install(Path(os.environ["NEXORO_S4T12_GUARD"]))
    if os.environ.get(
        "NEXORO_S4T13_GUARD"
    ):  # the one controlled live send (S4-T13): fixed channel, recipient, counts
        from tools.s4_t13_guard import install as install_s4t13

        install_s4t13(Path(os.environ["NEXORO_S4T13_GUARD"]))
    binaries = pg_bin()
    if binaries is None:
        sys.exit(
            "set NEXORO_IT_PG_BIN to the bin folder of a PostgreSQL 17 install (initdb, pg_ctl, postgres)"
        )

    ref, url = DEV_REF, DEV_URL
    owners = [DEMO_USER]
    if (
        args.auth == "supabase"
    ):  # authentication only: the project's PUBLIC key set; no row is read or written
        staging = BACKEND / ".env.staging"
        ref, url = (
            read_value_at(staging, "SUPABASE_PROJECT_REF") or "",
            read_value_at(staging, "SUPABASE_URL") or "",
        )
        ids = [UUID(x) for x in os.environ.get("NEXORO_DEV_OWNER_IDS", "").split(",") if x.strip()]
        if not (ref and url and ids):
            sys.exit(
                "--auth supabase needs backend/.env.staging (project ref and URL) and NEXORO_DEV_OWNER_IDS"
            )
        owners = ids

    if args.attach:
        root, port, files = args.attach
        print(
            f"attaching to the running local PostgreSQL on port {port} (data kept) ...", flush=True
        )
        cluster = Cluster(binaries, root=Path(root), port=int(port))
        storage_dir = Path(files)
    else:
        print(
            "starting a throwaway local PostgreSQL, applying bootstrap and migrations ...",
            flush=True,
        )
        cluster = provisioned_cluster(binaries)
        storage_dir = Path(tempfile.mkdtemp(prefix="nexoro-dev-files-"))
    worker: Worker | None = None
    servers: list[uvicorn.Server] = []
    try:
        agents = existing_agents(cluster) if args.attach else seed(cluster, owners, args.delay)
        env = runtime_env(args, ref, url, str(storage_dir))
        SUPPORTED_PROVIDERS["scripted"] = lambda key: DevBrain(args.delay)
        for name in ("ENVIRONMENT", "SUPABASE_URL", "AUTH_JWT_ALGORITHMS"):
            os.environ[name] = env[name]
        os.environ.setdefault("CORS_ORIGINS", ",".join(ORIGINS))
        if args.auth == "dev":
            key = ec_key("dev-issuer")
            source = ScriptedSource(jwks(jwk_ec(key, "dev1")))
            patch(
                production,
                "build_token_verifier",
                lambda settings: build_token_verifier(settings, source=source),
            )
            accounts = DevAccounts(owners)
            patch(production, "SupabaseInviter", lambda *a: accounts)
            os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "dev-stand-in"  # opens no account anywhere
            servers.append(serve(dev_issuer(owners, key, accounts), AUTH_PORT))
        patch(
            production, "create_app_engine", lambda *a, **k: cluster.app_engine()
        )  # the LOCAL engine
        if os.environ.get(
            "NEXORO_WEBHOOK_TARGETS"
        ):  # only when YOU set it: the API then has the same service identity as the worker
            env["NEXORO_WEBHOOK_TARGETS"] = os.environ["NEXORO_WEBHOOK_TARGETS"]
        if args.fake_mail:
            from tools import fake_mail

            fake_mail.install(production)
        api = production.create_production_app(env)
        if not args.attach:  # an attached database already holds the worker's signing key
            with cluster.admin() as conn:
                conn.execute(
                    "INSERT INTO nexoro_sec.context_keys (kid, secret, status) VALUES (%s, %s, 'active')",
                    [DISPATCHER_KEY_ID, DISPATCHER_SECRET],
                )
        worker_env = {k: v for k, v in env.items() if not k.startswith("NEXORO_PRINCIPAL_")}
        for name in (
            "NEXORO_WEBHOOK_TARGETS",
            "NEXORO_MAILBOX_PULL_SECONDS",
            "NEXORO_WORKER_BACKOFF_SECONDS",  # S5-T11: a short rest for a suspended workspace, local only
        ):  # S4-T21: the scheduled email step
            if os.environ.get(
                name
            ):  # only when YOU set them in your shell; absent = OFF (the default)
                worker_env[name] = os.environ[name]
        runtime = build_runtime(worker_env, cluster.app_engine(), worker="dev-worker")
        worker = Worker(
            runtime.dispatcher, 0.5, inbound=runtime.inbound
        )  # None unless S4-T21 env is set
        threading.Thread(target=worker.run, daemon=True, name="worker").start()
        servers.append(serve(api, API_PORT))
        if args.demo_unresolved_draft:
            if not args.fake_mail or args.auth != "dev":
                sys.exit("--demo-unresolved-draft needs --fake-mail and --auth dev")
            seed_unresolved_draft(cluster, key)
        print(f"\nNexoro dev stack is up ({args.auth} auth, {args.model} model)")
        print(f"  API        http://127.0.0.1:{API_PORT}   tenant {TENANT}")
        if args.auth == "dev":
            print(f"  dev auth   http://127.0.0.1:{AUTH_PORT}   demo user {DEMO_USER}")
        print(f"  agents     {', '.join(f'{n} ({i})' for n, i in agents.items())}")
        print("  Ctrl+C stops everything and deletes the local database.", flush=True)
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("stopping ...")
        return 0
    finally:
        if worker is not None:
            worker.stop()
        for server in servers:
            server.should_exit = True
        time.sleep(0.5)
        cluster.stop()
        shutil.rmtree(storage_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
