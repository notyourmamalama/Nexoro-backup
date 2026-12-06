# ruff: noqa: E501, S101, F401, F811
"""S4-T18 on a REAL PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): integration permissions at the real execution boundary.
The REAL executor, connection service, task service and repositories run against a throwaway cluster; the only double is a
scripted Google that records every request (nothing leaves the process). Everything is disposable: tenants, agents, a connection
with a sealed fake credential, a skill, a task scope and a grant. The fixture does NOT revoke, ungrant, rotate or expire anything;
each test performs its own lifecycle operation."""

from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import httpx
import pytest
from httpx import Response

from app.connectors import gmail
from app.connectors.crypto import CredentialCipher
from app.connectors.executor import ToolExecutor
from app.connectors.gmail import COMPOSE, READONLY, GmailProvider
from app.connectors.models import ExecutionStatus, InvokeRequest, OAuthComplete, OAuthStart
from app.connectors.provider import ToolRegistry
from app.connectors.service import ConnectionService
from app.skills.models import SkillCreate
from tests.pg_support import Member, principal_of
from tests.test_connectors import ACCESS, CONTRACT, K1, REFRESH
from tests.test_gmail import CONFIG, Google, MockTransport
from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal

TOOL = "gmail.search_messages"


class Side:
    """One disposable tenant: its owner, one agent holding a skill that requires the tool. Nothing is granted yet."""

    def __init__(self, perm: "Perm", stack: Stack) -> None:
        self.owner: Member = stack.member()
        self.po = principal_of(self.owner)
        self.agent: UUID = stack.agent(self.owner)
        skill = stack.skills.create_skill(
            self.po,
            SkillCreate(
                name="Search mail",
                instructions="Search.",
                required_tools=[{"name": TOOL}],
                input_schema=CONTRACT,
                output_schema=CONTRACT,
            ),
        )
        stack.skills.assign(self.po, self.agent, skill.id, 1)
        self.skill = skill.id
        self.perm, self.stack = perm, stack

    def connect(self) -> Any:
        """A real OAuth flow against the scripted Google: a sealed credential in the database."""
        scopes = [READONLY, COMPOSE]
        self.perm.google.responses[gmail.TOKEN_URL] = Response(
            200,
            json={
                "access_token": ACCESS,
                "refresh_token": REFRESH,
                "expires_in": 3600,
                "scope": " ".join(scopes),
            },
        )
        started = self.perm.service.start_oauth(
            self.po, OAuthStart(connector_id="gmail", scopes=scopes, label="Disposable inbox")
        )
        state = parse_qs(urlparse(started.authorization_url).query)["state"][0]
        return self.perm.service.complete_oauth(
            self.po, OAuthComplete(state=state, code="auth-code")
        )

    def task(self, agent: UUID | None = None) -> Any:
        """A queued task of this tenant that declares just this tool (the per-task scope the executor requires)."""
        return self.stack.task(self.owner, agent or self.agent, scope=(TOOL,))

    def invoke(
        self,
        connection: UUID,
        *,
        who: "Side | None" = None,
        agent: UUID | None = None,
        task: Any = None,
    ) -> Any:
        """The REAL executor, as `who` (default: this tenant's owner) with `agent` (default: this tenant's agent)."""
        caller = who or self
        the_agent = agent or caller.agent
        task = task or caller.task(the_agent)
        return self.perm.executor.invoke(
            caller.po,
            InvokeRequest(
                tool_id=TOOL,
                connection_id=connection,
                agent_id=the_agent,
                skill_id=caller.skill,
                task_id=task.id,
                input={"query": "is:unread"},
            ),
        )


class Perm:
    """Tenant A and tenant B (each with one agent), the real services over PostgreSQL and a recording Google."""

    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.google = Google()
        self.google.responses[f"{gmail.API}/messages"] = Response(
            200, json={"messages": [{"id": "m1", "threadId": "t1"}], "resultSizeEstimate": 1}
        )
        self.provider = GmailProvider(CONFIG, MockTransport(self.google))
        self.registry = ToolRegistry([self.provider])
        self.cipher = CredentialCipher(K1)
        self.service = ConnectionService(
            stack.connectors, self.registry, self.cipher, agents=stack.agents
        )
        args = (
            stack.connectors,
            self.registry,
            self.service,
            stack.agents,
            stack.skills,
            stack.tasks_repo,
        )
        self.executor = ToolExecutor(*args)  # direct calls
        # the worker path: the sandbox boundary needs an executor that enforces it
        self.worker_executor = ToolExecutor(*args, sandboxes=stack.active)
        self.a, self.b = Side(self, stack), Side(self, stack)
        self.connection = self.a.connect()  # Connection A, owned by tenant A; no grant yet

    def api_calls(self) -> int:
        """Requests that reached the Gmail API itself (the provider boundary)."""
        return len(
            [
                r
                for r in self.google.requests
                if str(r.url).startswith(gmail.API) and not r.url.path.endswith("/profile")
            ]  # the account lookup at sign-in is not a use of the mailbox
        )

    def revoke_calls(self) -> int:
        return len([r for r in self.google.requests if str(r.url) == gmail.REVOKE_URL])

    def credentials(self, connection: UUID) -> int:
        return int(
            self.stack.read(
                self.a.owner,
                "SELECT count(*) FROM nexoro.connection_credentials WHERE connection_id = %s",
                (connection,),
            )[0][0]
        )

    def events(self, connection: UUID) -> list[str]:
        rows = self.stack.read(
            self.a.owner,
            "SELECT event_type FROM nexoro.connection_events WHERE connection_id = %s ORDER BY created_at, id",
            (connection,),
        )
        return [r[0] for r in rows]

    def executions(self, connection: UUID, who: Side | None = None) -> list[tuple[str, str | None]]:
        rows = self.stack.read(
            (who or self.a).owner,
            "SELECT status, error_code FROM nexoro.tool_executions WHERE connection_id = %s ORDER BY created_at, id",
            (connection,),
        )
        return [(r[0], r[1]) for r in rows]


@pytest.fixture
def perm(stack: Stack) -> Perm:
    return Perm(stack)


def test_revoked_connection_blocks_next_executor_call(perm: Perm) -> None:
    conn = perm.connection.id
    perm.service.grant(perm.a.po, conn, perm.a.agent)  # 1. the test grants Agent A access
    first = perm.a.invoke(conn)  # 2. an authorized call through the real executor
    assert (first.execution.status, first.execution.error_code) == (ExecutionStatus.SUCCEEDED, None)
    assert (
        perm.api_calls() == 1 and perm.credentials(conn) == 1
    )  # 3. exactly one request reached the provider
    perm.service.revoke(perm.a.po, conn)  # 4. the test revokes Connection A
    assert (
        perm.revoke_calls() == 1
    )  # (Gmail's own revoke call: counted apart from the API boundary)
    after = perm.a.invoke(conn)  # 5. the next call through the real executor
    assert (after.execution.status, after.execution.error_code) == (
        ExecutionStatus.DENIED,
        "connection_unusable",
    )  # 6.
    assert perm.api_calls() == 1  # 7. no additional request crossed the provider boundary
    assert perm.credentials(conn) == 0  # 8. the credential row is gone
    events = perm.events(conn)
    assert (
        events.count("revoked") == 1 and events[0] == "created"
    )  # 9. exactly one revocation event
    assert perm.executions(conn) == [
        ("succeeded", None),
        ("denied", "connection_unusable"),
    ]  # 10. the denial is a persisted row


def second_agent(perm: Perm) -> UUID:
    """Another agent of tenant A with the same skill but no grant: 'Agent B'."""
    agent = perm.stack.agent(perm.a.owner)
    perm.stack.skills.assign(perm.a.po, agent, perm.a.skill, 1)
    return agent


def test_ungrant_blocks_the_very_next_call(perm: Perm) -> None:
    conn = perm.connection.id
    perm.service.grant(perm.a.po, conn, perm.a.agent)
    assert perm.a.invoke(conn).execution.status is ExecutionStatus.SUCCEEDED
    assert perm.api_calls() == 1
    perm.service.ungrant(perm.a.po, conn, perm.a.agent)
    denied = perm.a.invoke(conn)
    assert (denied.execution.status, denied.execution.error_code) == (
        ExecutionStatus.DENIED,
        "connection_not_granted",
    )
    assert (
        perm.api_calls() == 1 and perm.credentials(conn) == 1
    )  # nothing crossed the boundary; the connection itself is untouched
    assert perm.events(conn) == ["created", "granted", "ungranted"]
    assert perm.executions(conn) == [("succeeded", None), ("denied", "connection_not_granted")]


def test_agent_b_cannot_use_agent_a_connection_or_grant(perm: Perm) -> None:
    conn, other = perm.connection.id, second_agent(perm)
    perm.service.grant(perm.a.po, conn, perm.a.agent)  # only Agent A is granted
    refused = perm.a.invoke(conn, agent=other)
    assert (refused.execution.status, refused.execution.error_code) == (
        ExecutionStatus.DENIED,
        "connection_not_granted",
    )
    assert perm.api_calls() == 0
    assert [g.agent_id for g in perm.service.grants(perm.a.po, conn)] == [
        perm.a.agent
    ]  # Agent A's grant is not shared
    assert (
        perm.a.invoke(conn).execution.status is ExecutionStatus.SUCCEEDED and perm.api_calls() == 1
    )  # Agent A still works
    assert perm.executions(conn) == [("denied", "connection_not_granted"), ("succeeded", None)]


def test_tenant_b_cannot_use_tenant_a_connection_or_grant(perm: Perm) -> None:
    from app.core.security.contracts import TenantNotFoundError

    conn = perm.connection.id
    perm.service.grant(perm.a.po, conn, perm.a.agent)
    with pytest.raises(
        TenantNotFoundError
    ):  # tenant B's agent and owner against tenant A's connection: it does not exist for them
        perm.b.invoke(conn)
    with pytest.raises(TenantNotFoundError):  # tenant A's own agent id, asked for by tenant B
        perm.b.invoke(conn, agent=perm.a.agent)
    with pytest.raises(TenantNotFoundError):
        perm.service.grant(perm.b.po, conn, perm.b.agent)
    with pytest.raises(TenantNotFoundError):
        perm.service.revoke(perm.b.po, conn)  # nor can it revoke it
    assert perm.service.list_connections(perm.b.po, status=None, connector_id=None, limit=50) == []
    assert (
        perm.api_calls() == 0
        and perm.credentials(conn) == 1
        and perm.events(conn) == ["created", "granted"]
    )
    assert (
        perm.executions(conn) == [] and perm.executions(conn, perm.b) == []
    )  # no row anywhere: the tenant could not even name it
    assert (
        perm.a.invoke(conn).execution.status is ExecutionStatus.SUCCEEDED
    )  # tenant A is unaffected


def test_a_new_grant_on_a_revoked_connection_is_refused(perm: Perm) -> None:
    from app.skills.errors import ConflictError

    conn = perm.connection.id
    perm.service.revoke(perm.a.po, conn)
    with pytest.raises(ConflictError):
        perm.service.grant(perm.a.po, conn, perm.a.agent)
    assert perm.service.grants(perm.a.po, conn) == [] and perm.events(conn) == [
        "created",
        "revoked",
    ]
    denied = perm.a.invoke(
        conn
    )  # no grant exists, and grants are checked before the connection state
    assert (denied.execution.status, denied.execution.error_code) == (
        ExecutionStatus.DENIED,
        "connection_not_granted",
    )
    assert perm.api_calls() == 0


# Inbound delivery to a revoked connection is already proven on PostgreSQL by
# tests/test_pg_agentmail.py::test_revoked_and_expired_connections_accept_no_delivery (retained as the regression evidence).


def credential_row(perm: Perm, conn: UUID) -> tuple[Any, ...]:
    return perm.stack.read(
        perm.a.owner,
        "SELECT key_id, nonce, ciphertext FROM nexoro.connection_credentials WHERE connection_id = %s",
        (conn,),
    )[0]


def version(perm: Perm, conn: UUID) -> int:
    return int(
        perm.stack.read(
            perm.a.owner, "SELECT credential_version FROM nexoro.connections WHERE id = %s", (conn,)
        )[0][0]
    )


def opened(perm: Perm, conn: UUID) -> dict[str, Any]:
    import json

    sealed, _ = perm.stack.connectors.get_credential(perm.a.po, conn)
    out: dict[str, Any] = json.loads(
        perm.cipher.open(
            sealed, purpose="connection", tenant_id=perm.a.owner.tenant, record_id=str(conn)
        )
    )
    return out


def test_rotation_reseals_a_new_version_and_the_old_one_can_no_longer_be_written(
    perm: Perm,
) -> None:
    conn = perm.connection.id
    perm.service.grant(perm.a.po, conn, perm.a.agent)
    before, v0 = credential_row(perm, conn), version(perm, conn)
    old_sealed, old_version = perm.stack.connectors.get_credential(perm.a.po, conn)
    assert opened(perm, conn)["access_token"] == ACCESS and old_version == v0
    perm.google.responses[gmail.TOKEN_URL] = Response(
        200,
        json={
            "access_token": "ya29.ROTATED-2",
            "expires_in": 3600,
            "scope": f"{READONLY} {COMPOSE}",
        },
    )
    perm.service.rotate(perm.a.po, conn)
    assert (
        version(perm, conn) == v0 + 1 and credential_row(perm, conn) != before
    )  # a new version, sealed afresh
    now = opened(perm, conn)
    assert (
        now["access_token"] == "ya29.ROTATED-2" and now["refresh_token"] == REFRESH
    )  # the new token; the refresh token is kept
    assert "ya29.ROTATED-2" not in repr(
        credential_row(perm, conn)
    )  # sealed: not readable in the table
    assert (
        perm.stack.connectors.replace_credential(perm.a.po, conn, old_sealed, old_version) is None
    )  # compare-and-set: the old version cannot overwrite
    assert opened(perm, conn)["access_token"] == "ya29.ROTATED-2"
    used = perm.a.invoke(conn)  # the executor now uses the new token, never the old one
    assert used.execution.status is ExecutionStatus.SUCCEEDED
    [last] = [r for r in perm.google.requests if str(r.url).startswith(gmail.API)][-1:]
    assert (
        last.headers["authorization"] == "Bearer ya29.ROTATED-2"
        and ACCESS not in last.headers["authorization"]
    )
    assert perm.events(conn) == ["created", "granted", "rotated"]


def test_a_failed_rotation_changes_nothing(perm: Perm) -> None:
    from app.skills.errors import UpstreamError

    conn = perm.connection.id
    before, v0, events = credential_row(perm, conn), version(perm, conn), perm.events(conn)
    perm.google.responses[gmail.TOKEN_URL] = Response(
        400, json={"error": "invalid_grant"}
    )  # the provider refuses the refresh
    with pytest.raises(UpstreamError):
        perm.service.rotate(perm.a.po, conn)
    assert (
        credential_row(perm, conn) == before
        and version(perm, conn) == v0
        and perm.events(conn) == events
    )
    assert opened(perm, conn)["access_token"] == ACCESS  # the old credential is still the live one
    perm.service.grant(perm.a.po, conn, perm.a.agent)
    assert perm.a.invoke(conn).execution.status is ExecutionStatus.SUCCEEDED


def queued_task(perm: Perm, conn: UUID) -> Any:
    """A task that already exists and requires Connection A (one tool-call step), created BEFORE any revocation. Not yet run."""
    from app.tasks.models import StepCreate, TaskCreate

    return perm.stack.tasks.create(
        perm.a.po,
        TaskCreate(
            title="search the inbox",
            agent_id=perm.a.agent,
            tool_scope=[TOOL],
            steps=[
                StepCreate(
                    title="search",
                    input={
                        "tool_call": {
                            "tool_id": TOOL,
                            "connection_id": str(conn),
                            "skill_id": str(perm.a.skill),
                            "input": {"query": "is:unread"},
                        }
                    },
                )
            ],
        ),
    )


def dispatch(perm: Perm) -> Any:
    """ONE pass of the real PostgreSQL worker path: a dispatcher member claims the queued task and runs it through the real executor."""
    from app.execution.runner import TaskRunner
    from app.sandbox.service import SandboxManager

    dispatcher = principal_of(perm.stack.member(perm.a.owner.tenant, role="member"))
    sandbox = SandboxManager(
        perm.stack.sandbox_repo,
        perm.worker_executor,
        perm.stack.backend,
        registry=perm.stack.active,
    )
    return TaskRunner(perm.stack.tasks, perm.worker_executor, sandbox).run_once(
        dispatcher, "s4t18-worker"
    )


def test_revoked_connection_blocks_preexisting_undispatched_task(perm: Perm) -> None:
    conn = perm.connection.id
    perm.service.grant(
        perm.a.po, conn, perm.a.agent
    )  # the agent is granted: only the revocation can stop this task
    task = queued_task(perm, conn)  # 1-2. it exists and no worker has started it
    assert (
        perm.stack.tasks.get(perm.a.po, task.id).status.value == "queued" and perm.api_calls() == 0
    )
    perm.service.revoke(perm.a.po, conn)  # 3. Connection A is revoked while the task waits
    report = dispatch(perm)  # 4-5. the real worker path claims it and reaches the real executor
    assert report.outcome != "idle"
    assert perm.executions(conn) == [
        ("denied", "connection_unusable")
    ]  # 6. the executor denied it with the connection error
    assert perm.api_calls() == 0  # 7. no provider request, ever
    finished = perm.stack.tasks.get(
        perm.a.po, task.id
    )  # 8. the denial and the task's end are persisted
    assert finished.status.value == "failed" and finished.error_code
    [(tool_task,)] = perm.stack.read(
        perm.a.owner, "SELECT task_id FROM nexoro.tool_executions WHERE connection_id = %s", (conn,)
    )
    assert tool_task == task.id  # the denied row belongs to that task
    assert perm.events(conn).count("revoked") == 1 and perm.credentials(conn) == 0


def race(perm: Perm, target: Any, name: str) -> Any:
    """Run ONE executor call in a thread, pause it at the boundary `name` of `target`, revoke from this thread (a real,
    separate, committed transaction), then let the call continue. Deterministic: two events, no sleeps."""
    import threading

    reached, proceed, out = threading.Event(), threading.Event(), {}
    real = getattr(target, name)

    def gate(*args: Any, **kwargs: Any) -> Any:
        reached.set()
        assert proceed.wait(15)
        return real(*args, **kwargs)

    setattr(target, name, gate)
    worker = threading.Thread(target=lambda: out.update(result=perm.a.invoke(perm.connection.id)))
    worker.start()
    assert reached.wait(
        15
    )  # the call is paused at the boundary, every earlier check already passed
    perm.service.revoke(perm.a.po, perm.connection.id)  # revocation commits here
    proceed.set()
    worker.join(30)
    setattr(target, name, real)
    return out["result"]


def test_revocation_before_the_credential_is_opened_stops_the_call_cleanly(perm: Perm) -> None:
    conn = perm.connection.id
    perm.service.grant(perm.a.po, conn, perm.a.agent)
    result = race(
        perm, perm.service, "access_token"
    )  # the call passed every permission check; revocation lands before the credential is read
    assert (result.execution.status, result.execution.error_code) == (
        ExecutionStatus.FAILED,
        "credential_unavailable",
    )
    assert perm.api_calls() == 0  # nothing crossed the provider boundary
    assert perm.events(conn).count("revoked") == 1 and perm.credentials(conn) == 0
    assert perm.executions(conn) == [
        ("failed", "credential_unavailable")
    ]  # the state says what happened: no success
    after = perm.a.invoke(conn)
    assert (after.execution.status, after.execution.error_code) == (
        ExecutionStatus.DENIED,
        "connection_unusable",
    ) and perm.api_calls() == 0


def test_a_call_already_past_the_credential_read_may_complete_but_no_new_call_crosses_after_revocation(
    perm: Perm,
) -> None:
    """In-flight provider calls are not retroactively cancelled. The guarantee is that no new provider call crosses the
    provider boundary after revocation takes effect. A call already underway may complete."""
    conn = perm.connection.id
    perm.service.grant(perm.a.po, conn, perm.a.agent)
    result = race(
        perm, perm.provider, "execute"
    )  # paused with the token already in hand, revoked, then released
    assert (
        result.execution.status is ExecutionStatus.SUCCEEDED and perm.api_calls() == 1
    )  # the call already underway completed: honestly recorded as a success
    assert perm.events(conn).count("revoked") == 1 and perm.credentials(conn) == 0
    after = perm.a.invoke(conn)  # every NEW call is denied and crosses nothing
    assert (after.execution.status, after.execution.error_code) == (
        ExecutionStatus.DENIED,
        "connection_unusable",
    )
    assert perm.api_calls() == 1  # still exactly the one in-flight request
    assert perm.executions(conn) == [("succeeded", None), ("denied", "connection_unusable")]
