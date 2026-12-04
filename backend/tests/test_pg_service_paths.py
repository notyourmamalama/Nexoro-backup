# ruff: noqa: E501, F401, F811, S101
"""S4-T21 on a REAL PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): what the VIEWER-only service identity can
actually read and write, and the two narrow service-only paths (``ChannelService.pull_for_service`` and
``TaskService.create_pending_for_connector``) end to end through row-level security on a throwaway cluster.

The membership is a REAL viewer row, resolved through ``ServiceIdentities``; every statement runs as the
application role under that identity's signed tenant context, exactly as the worker's would. Nothing here
touches any other database, a mailbox or a model."""

from typing import Any
from uuid import UUID, uuid4

import pytest

from app.comms.models import ChannelKind, ChannelStatus, EventStatus, NewChannel
from app.comms.postgres import PostgresChannelRepository
from app.comms.service import ChannelService
from app.connectors.models import AuthType
from app.connectors.repository import NewConnection
from app.connectors.service import ConnectionService
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError, TenantRole
from app.skills.errors import ConflictError
from app.tasks.models import Origin, StepCreate, TaskStatus
from tests.inbound_support import Directory
from tests.pg_support import Member, principal_of
from tests.test_agentidentity import ADDRESS, AID, IDENTITY, KEY, MAIL, MESSAGE
from tests.test_draft_planner import other
from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    DbError,
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
)

pytestmark = pytest.mark.pgreal

DRAFT = "agentidentity.create_draft"


class Tenant:
    """One tenant: an owner, a REAL viewer membership resolved as the service identity, an Agent Identity connection
    with a sealed credential, and its mailbox channel. ``a`` supplies the scripted provider, registry and cipher."""

    def __init__(self, stack: Stack, a: AID) -> None:
        self.stack, self.a = stack, a
        self.owner = stack.member()
        self.po = principal_of(self.owner)
        self.viewer: Member = stack.member(self.owner.tenant, role="viewer")
        self.service = Directory().service(self.owner.tenant, self.viewer.user, TenantRole.VIEWER)
        self.repo = PostgresChannelRepository(stack.engine, stack.signer)
        self.connection = uuid4()
        sealed = a.cipher.seal(
            f'{{"access_token": "{KEY}"}}'.encode(),
            purpose="connection",
            tenant_id=self.owner.tenant,
            record_id=str(self.connection),
        )
        stack.connectors.insert_connection(
            self.po,
            NewConnection(
                self.connection,
                "agentidentity",
                "mail",
                AuthType.API_KEY,
                ["agentidentity.mailbox"],
            ),
            sealed,
        )
        self.channel = self.repo.insert_channel(
            self.po,
            NewChannel(
                uuid4(),
                self.connection,
                ChannelKind.EMAIL,
                "agentidentity",
                IDENTITY,
                ADDRESS,
                False,
            ),
        )
        self.channels = ChannelService(
            self.repo,
            ConnectionService(stack.connectors, a.registry, a.cipher, agents=stack.agents),
            a.registry,
            stack.agents,
        )

    def events(self) -> list[tuple[Any, ...]]:
        return self.stack.read(
            self.owner,
            "SELECT status, event_id FROM nexoro.channel_events WHERE channel_id = %s",
            (self.channel.id,),
        )


def pulls(a: AID) -> int:
    return len(a.requests("/messages", "GET"))


def messages(a: AID) -> None:
    a.script(f"{MAIL}/messages", {"items": [MESSAGE], "next_cursor": None})


def refused(stack: Stack, who: Member, statement: str, params: tuple[Any, ...] = ()) -> str:
    """How the database answers a statement run as ``who``: ``policy`` (row-level security or a missing grant, SQLSTATE
    42501), another SQLSTATE, or ``none`` = no row touched. ``ok`` means it WROTE something (the thing to avoid)."""
    try:
        touched = stack.sql(who, statement, params)
    except DbError as error:
        return "policy" if str(error) == "42501" else str(error)
    return "ok" if touched else "none"


# ---------------------------------------------------------------- the two narrow paths on PostgreSQL


def test_the_service_identity_is_a_real_viewer_and_pulls_its_own_mailbox_on_postgres(
    stack: Stack,
) -> None:
    a = AID()
    t = Tenant(stack, a)
    messages(a)
    assert t.service.principal.tenant.role is TenantRole.VIEWER
    assert t.channels.pull_for_service(t.service, t.channel.id) == {
        "stored": 1,
        "duplicate": 0,
    }  # the sealed credential opened AS a viewer
    assert t.channels.pull_for_service(t.service, t.channel.id) == {"stored": 0, "duplicate": 1}
    assert [row[0] for row in t.events()] == ["received"] and pulls(a) == 2


def test_the_pull_is_refused_for_another_tenant_a_router_channel_and_an_inactive_one_on_postgres(
    stack: Stack,
) -> None:
    a = AID()
    mine, theirs = Tenant(stack, a), Tenant(stack, a)
    messages(a)
    with pytest.raises(
        TenantNotFoundError
    ):  # row-level security: the other tenant's channel does not exist for it
        mine.channels.pull_for_service(mine.service, theirs.channel.id)
    router = mine.repo.insert_channel(
        mine.po,
        NewChannel(
            uuid4(),
            mine.connection,
            ChannelKind.EMAIL,
            "agentmail",
            "ext-1",
            "a@agentmail.to",
            True,
        ),
    )
    with pytest.raises(PermissionDeniedError):
        mine.channels.pull_for_service(mine.service, router.id)
    mine.channels.deactivate(mine.po, mine.channel.id)
    with pytest.raises(ConflictError):
        mine.channels.pull_for_service(mine.service, mine.channel.id)
    assert pulls(a) == 0  # not one provider request in any refused case
    assert theirs.events() == [] and mine.events() == []


def spec(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "Draft a reply",
        "description": "d",
        "input": {"inbound": {"event_id": str(uuid4())}},
        "steps": [StepCreate(title="s", input={"model": {"model": "nano", "prompt": "p"}})],
        "idempotency_key": f"email-draft:{uuid4()}",
        "tool_scope": [DRAFT],
    }
    return {**base, **over}


def test_the_pending_draft_task_is_agent_less_connector_origin_idempotent_and_unclaimable_on_postgres(
    stack: Stack,
) -> None:
    a = AID()
    t, other_tenant = Tenant(stack, a), Tenant(stack, a)
    one = spec()
    task = stack.tasks.create_pending_for_connector(t.service, **one)
    assert (task.status, task.agent_id, task.origin, task.tool_scope) == (
        TaskStatus.PENDING,
        None,
        Origin.CONNECTOR,
        [DRAFT],
    )
    assert (
        stack.tasks.create_pending_for_connector(t.service, **one).id == task.id
    )  # one key, one task (a unique index)
    [row] = stack.read(
        t.owner,
        "SELECT status, agent_id, origin, tool_scope FROM nexoro.tasks WHERE id = %s",
        (task.id,),
    )
    assert row == ("pending", None, "connector", [DRAFT])
    assert stack.read(
        other_tenant.owner, "SELECT count(*) FROM nexoro.tasks WHERE id = %s", (task.id,)
    ) == [(0,)]  # tenant isolation
    assert (
        stack.claim(t.owner, "w1") is None
    )  # nothing can claim an agent-less task: a person must assign it
    for scope in (
        [],
        ["agentidentity.send_message"],
        [DRAFT, "agentidentity.send_message"],
        ["gmail.send_message"],
    ):
        with pytest.raises(PermissionDeniedError):
            stack.tasks.create_pending_for_connector(t.service, **spec(tool_scope=scope))
    assert stack.read(t.owner, "SELECT count(*) FROM nexoro.tasks", ()) == [
        (1,)
    ]  # the refusals wrote nothing


def test_the_general_manage_paths_stay_closed_to_the_viewer_on_postgres(stack: Stack) -> None:
    from app.tasks.models import TaskCreate

    a = AID()
    t = Tenant(stack, a)
    with pytest.raises(PermissionDeniedError):
        t.channels.sync_inbound(
            t.service.principal, t.channel.id
        )  # the owner's route is still manage-only
    with pytest.raises(PermissionDeniedError):
        stack.tasks.create(t.service.principal, TaskCreate(title="x"))


# ---------------------------------------------------------------- the viewer's actual database permissions


def test_the_viewers_actual_reads_and_writes_in_the_database(stack: Stack) -> None:
    """The evidence for the permission review: what a viewer-only identity may read, and what it may not write."""
    a = AID()
    t = Tenant(stack, a)
    other_tenant = Tenant(stack, a)
    agent = stack.agent(t.owner)
    messages(a)
    t.channels.pull_for_service(t.service, t.channel.id)
    t.repo.assign(t.po, t.channel.id, agent, can_send=False)
    stack.tasks.create_pending_for_connector(t.service, **spec())
    v = t.viewer
    # READS: own tenant's rows are visible, the other tenant's are not
    reads = {
        "channels": "SELECT count(*) FROM nexoro.channels",
        "channel_events": "SELECT count(*) FROM nexoro.channel_events",
        "channel_agents": "SELECT count(*) FROM nexoro.channel_agents",
        "connections": "SELECT count(*) FROM nexoro.connections",
        "connection_credentials": "SELECT count(*) FROM nexoro.connection_credentials",
        "agents": "SELECT count(*) FROM nexoro.agents",
        "agent_versions": "SELECT count(*) FROM nexoro.agent_versions",
        "tasks": "SELECT count(*) FROM nexoro.tasks",
    }
    seen = {name: stack.read(v, sql, ())[0][0] for name, sql in reads.items()}
    assert seen["channels"] == 1 and seen["channel_events"] == 1 and seen["channel_agents"] == 1
    assert seen["connections"] == 1 and seen["agents"] == 1 and seen["tasks"] == 1
    assert (
        seen["connection_credentials"] == 1
    )  # the sealed blob (useless without the key) is readable by the viewer
    # WRITES the viewer must NOT have (anything but an insert of an event or a connector task)
    denied = {
        "update a connection": refused(stack, v, "UPDATE nexoro.connections SET label = 'x'"),
        "delete a credential": refused(stack, v, "DELETE FROM nexoro.connection_credentials"),
        "rewrite a credential": refused(
            stack, v, "UPDATE nexoro.connection_credentials SET key_id = 'x'"
        ),
        "insert a channel": refused(
            stack,
            v,
            "INSERT INTO nexoro.channels (id, tenant_id, connection_id, kind, provider, external_id, address, shared, created_by) VALUES (%s, %s, %s, 'email', 'agentidentity', 'x', 'x@x.dev', false, %s)",
            (uuid4(), v.tenant, t.connection, v.user),
        ),
        "assign an agent to a channel": refused(
            stack,
            v,
            "INSERT INTO nexoro.channel_agents (channel_id, agent_id, tenant_id, can_send, granted_by) VALUES (%s, %s, %s, true, %s)",
            (t.channel.id, stack.agent(t.owner), v.tenant, v.user),
        ),
        "turn on sending": refused(stack, v, "UPDATE nexoro.channel_agents SET can_send = true"),
        "create an agent": refused(
            stack,
            v,
            "INSERT INTO nexoro.agents (id, tenant_id, name, instructions) VALUES (%s, %s, 'x', 'x')",
            (uuid4(), v.tenant),
        ),
        "change an event": refused(stack, v, "UPDATE nexoro.channel_events SET sender = 'x'"),
        "delete an event": refused(stack, v, "DELETE FROM nexoro.channel_events"),
        "delete a task": refused(stack, v, "DELETE FROM nexoro.tasks"),
        "assign the pending task": refused(
            stack, v, "UPDATE nexoro.tasks SET agent_id = %s, status = 'queued'", (agent,)
        ),
    }
    # What the DATABASE itself refuses a viewer context: events are immutable and tasks are never deleted.
    assert {k for k, outcome in denied.items() if outcome == "policy"} == {
        "change an event",
        "delete an event",
        "delete a task",
    }, denied
    # FINDING (pre-existing, not widened by the two service paths): row-level security is per TENANT, not per ROLE, so
    # the database does not stop a viewer-signed context from these writes; "viewer-only" is enforced by the SERVICE LAYER
    # (every manage check in Python), and these two paths needed none of them. Hardening is a separate, migration-level
    # decision. If role-aware policies are added later, this block must change deliberately.
    assert {k for k, outcome in denied.items() if outcome == "ok"} == {
        "update a connection",
        "delete a credential",
        "insert a channel",
        "assign an agent to a channel",
        "turn on sending",
        "create an agent",
        "assign the pending task",
    }, denied
    # tenant isolation for writes: a row for ANOTHER tenant is refused
    assert refused(
        stack,
        v,
        "INSERT INTO nexoro.channel_events (id, tenant_id, channel_id, event_id, message_id, thread_id, sender, subject, text, received_at) VALUES (%s, %s, %s, 'e', 'm', 't', 's', 'x', 'y', now())",
        (uuid4(), other_tenant.owner.tenant, other_tenant.channel.id),
    ) in ("policy", "23503")
    assert stack.read(other_tenant.owner, "SELECT count(*) FROM nexoro.channel_events", ()) == [
        (0,)
    ]


# ---------------------------------------------------------------- the runtime setting: OFF by default


def _runtime(stack: Stack, monkeypatch: pytest.MonkeyPatch, **extra: str) -> Any:
    from app.execution.runtime import build_runtime
    from app.llm.fake import ScriptedProvider
    from tests.test_pg_integration import _scripted, _worker_env

    _scripted(monkeypatch, ScriptedProvider())

    worker = stack.member(
        role="member"
    )  # the dispatcher's own identity (a member): it may NOT be the webhook identity
    service = stack.member(
        worker.tenant, role="viewer"
    )  # the viewer-only identity of the scheduled inbound step
    env = _worker_env(stack.cluster, [worker], [worker], {})
    env.pop("NEXORO_ESCALATION")
    env["NEXORO_WEBHOOK_TARGETS"] = f"{worker.tenant}:{service.user}"
    return build_runtime(env | extra, stack.cluster.app_engine(), worker="it-inbound")


def test_the_scheduled_mailbox_step_is_off_by_default_and_on_only_when_the_interval_is_set(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    off = _runtime(stack, monkeypatch)
    try:
        assert (
            off.inbound is not None and off.inbound._mailbox is None
        )  # configured identities, step still OFF
    finally:
        off.close()
    empty = _runtime(stack, monkeypatch, NEXORO_MAILBOX_PULL_SECONDS="  ")
    try:
        assert empty.inbound is not None and empty.inbound._mailbox is None  # blank is OFF too
    finally:
        empty.close()
    on = _runtime(stack, monkeypatch, NEXORO_MAILBOX_PULL_SECONDS="90")
    try:
        assert (
            on.inbound is not None and on.inbound._mailbox is not None
        )  # only an explicit interval turns it on
    finally:
        on.close()


@pytest.mark.parametrize("value", ["abc", "2", "4.9", "7200", "-5"])
def test_a_bad_interval_is_refused_at_startup_naming_the_variable(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    from app.db.errors import DatabaseConfigError

    with pytest.raises(DatabaseConfigError, match="NEXORO_MAILBOX_PULL_SECONDS"):
        _runtime(stack, monkeypatch, NEXORO_MAILBOX_PULL_SECONDS=value)


# ---------------------------------------------------------------- agent_tools_for_service on PostgreSQL


CONTRACT = {"type": "object", "properties": {"q": {"type": "string"}}}


def _executor(stack: Stack, a: AID) -> Any:
    from app.connectors.executor import ToolExecutor

    return ToolExecutor(
        stack.connectors,
        a.registry,
        ConnectionService(stack.connectors, a.registry, a.cipher, agents=stack.agents),
        stack.agents,
        stack.skills,
        stack.tasks_repo,
    )


def _ready_agent(stack: Stack, t: Tenant, *, grant: bool = True, skill: bool = True) -> UUID:
    from app.skills.models import SkillCreate

    agent = stack.agent(t.owner)
    if skill:
        created = stack.skills.create_skill(
            t.po,
            SkillCreate(
                name="Mail",
                instructions="Draft.",
                required_tools=[{"name": DRAFT}],
                input_schema=CONTRACT,
                output_schema=CONTRACT,
            ),
        )
        stack.skills.assign(t.po, agent, created.id, 1)
    if grant:
        stack.connectors.add_grant(t.po, t.connection, agent)
    return agent


def test_the_service_read_equals_the_managers_check_on_postgres_and_a_viewer_can_make_it(
    stack: Stack,
) -> None:
    a = AID()
    t = Tenant(stack, a)
    executor = _executor(stack, a)
    agent = _ready_agent(stack, t)
    seen = executor.agent_tools_for_service(t.service, agent)
    assert seen == executor.agent_tools(t.po, agent)  # the same answer as the normal planner's
    [access] = seen
    assert (access.tool_id, access.available, access.reason, access.connection_ids) == (
        DRAFT,
        True,
        "ok",
        [t.connection],
    )
    with pytest.raises(PermissionDeniedError):
        executor.agent_tools(
            t.service.principal, agent
        )  # the manage-only check is unchanged for a viewer


def test_missing_grants_skills_and_cross_tenant_access_are_refused_on_postgres(
    stack: Stack,
) -> None:
    a = AID()
    mine, theirs = Tenant(stack, a), Tenant(stack, a)
    executor = _executor(stack, a)
    ungranted = _ready_agent(stack, mine, grant=False)
    [no_grant] = executor.agent_tools_for_service(mine.service, ungranted)
    assert (no_grant.available, no_grant.reason, no_grant.connection_ids) == (
        False,
        "connection_not_granted",
        [],
    )
    assert (
        executor.agent_tools_for_service(mine.service, _ready_agent(stack, mine, skill=False)) == []
    )
    their_agent = _ready_agent(stack, theirs)
    with pytest.raises(
        TenantNotFoundError
    ):  # row-level security: tenant A's service cannot see tenant B's agent
        executor.agent_tools_for_service(mine.service, their_agent)
    with pytest.raises(TypeError):
        executor.agent_tools_for_service(mine.viewer, their_agent)  # type: ignore[arg-type]


def test_the_service_read_writes_nothing_and_a_due_expiry_is_not_live_on_postgres(
    stack: Stack,
) -> None:
    a = AID()
    t = Tenant(stack, a)
    executor = _executor(stack, a)
    agent = _ready_agent(stack, t)
    with (
        stack.cluster.admin() as conn
    ):  # make the connection's expiry due (the owner-side setup, as the database admin)
        conn.execute(
            "UPDATE nexoro.connections SET expires_at = now() - interval '1 minute' WHERE id = %s",
            [t.connection],
        )
    [access] = executor.agent_tools_for_service(t.service, agent)
    assert (access.available, access.reason) == (False, "no_connection")
    rows = stack.read(
        t.owner,
        "SELECT status, expires_at IS NOT NULL FROM nexoro.connections WHERE id = %s",
        (t.connection,),
    )
    assert rows == [("active", True)]  # still active: the viewer's read persisted no expiry
    assert stack.read(
        t.owner,
        "SELECT count(*) FROM nexoro.connection_credentials WHERE connection_id = %s",
        (t.connection,),
    ) == [(1,)]  # credential not wiped
    assert stack.read(
        t.owner,
        "SELECT count(*) FROM nexoro.connection_events WHERE connection_id = %s AND event_type = 'expired'",
        (t.connection,),
    ) == [(0,)]


def test_the_planner_as_a_viewer_service_identity_plans_one_pending_task_on_postgres(
    stack: Stack,
) -> None:
    from app.comms.inbound import DraftPlanner, DraftSweep

    a = AID()
    t = Tenant(stack, a)
    executor = _executor(stack, a)
    agent = _ready_agent(stack, t)
    t.repo.assign(t.po, t.channel.id, agent, can_send=False)
    messages(a)
    t.channels.pull_for_service(t.service, t.channel.id)
    planner = DraftPlanner(
        t.repo, stack.agents, stack.tasks, executor, {"nano": "m", "worker": "m", "boss": "m"}
    )
    assert planner.sweep(
        t.service.principal, ignore_backoff=False, service=t.service
    ) == DraftSweep(routed=1)
    [row] = stack.read(
        t.owner,
        "SELECT status, agent_id, origin, tool_scope, idempotency_key FROM nexoro.tasks",
        (),
    )
    [(event_id,)] = stack.read(t.owner, "SELECT id FROM nexoro.channel_events", ())
    assert row == ("pending", None, "connector", [DRAFT], f"email-draft:{event_id}")
    assert (
        planner.sweep(t.service.principal, ignore_backoff=False, service=t.service) == DraftSweep()
    )  # nothing new
    assert stack.read(
        t.owner, "SELECT status, task_id IS NOT NULL FROM nexoro.channel_events", ()
    ) == [("routed", True)]
    assert stack.claim(t.owner, "w1") is None  # no worker can claim it: a person assigns it


# ---------------------------------------------------------------- S4-T13: a draft snapshot becomes a reviewable proposal on PostgreSQL


def test_a_completed_draft_task_becomes_one_immutable_blocked_or_reviewable_proposal_on_postgres(
    stack: Stack,
) -> None:
    from app.comms.replies import ReplyService
    from app.comms.reply_postgres import PostgresReplyRepository
    from app.tasks.models import StepStatus, TaskAssign, TaskStatus

    a = AID()
    t = Tenant(stack, a)
    agent = _ready_agent(stack, t)
    t.repo.assign(t.po, t.channel.id, agent, can_send=False)
    messages(a)
    t.channels.pull_for_service(t.service, t.channel.id)
    [(event_id, thread)] = stack.read(
        t.owner, "SELECT id, thread_id FROM nexoro.channel_events", ()
    )
    draft = {
        "to": ["jane@example.com"],
        "subject": "Re: Hello",
        "text": "Hello Jane, we will call you tomorrow.",
        "reply_to": "msg_1",
    }
    task = stack.tasks.create_pending_for_connector(
        t.service,
        **spec(
            input={"inbound": {"event_id": str(event_id)}},
            idempotency_key=f"email-draft:{event_id}",
        ),
    )
    stack.tasks.assign(t.po, task.id, TaskAssign(agent_id=agent))
    claimed = stack.claim(t.owner, "w1")
    assert claimed is not None and claimed.id == task.id
    [step] = stack.tasks_repo.list_steps(t.po, task.id)
    mv = dict(attempt=claimed.attempts, worker="w1", error_code=None, error_message=None)
    stack.tasks_repo.move_step(
        t.po,
        task.id,
        step.id,
        expected=StepStatus.PENDING,
        new=StepStatus.RUNNING,
        output=None,
        **mv,
    )
    calls = {
        "text": "done",
        "tool_calls": [
            {
                "tool_id": DRAFT,
                "execution_id": str(uuid4()),
                "result": {"message_id": "d1", "snapshot": draft},
            }
        ],
    }
    stack.tasks_repo.move_step(
        t.po,
        task.id,
        step.id,
        expected=StepStatus.RUNNING,
        new=StepStatus.COMPLETED,
        output=calls,
        **mv,
    )
    stack.tasks_repo.finish(
        t.po,
        task.id,
        attempt=claimed.attempts,
        worker="w1",
        new=TaskStatus.COMPLETED,
        output={"text": "done"},
        error_code=None,
        error_message=None,
        retry_in=None,
    )
    # the snapshot is read from the step record, by the viewer-only service identity
    [(found, snap)] = stack.tasks.completed_draft_tasks(t.service)
    assert found.id == task.id and snap == draft
    replies = ReplyService(
        PostgresReplyRepository(stack.engine, stack.signer),
        t.repo,
        stack.agents,
        stack.tasks,
        stack.tasks_repo,
        stack.skills,
        a.registry,
        connectors=stack.connectors,
    )
    [proposal] = replies.collect(t.service)
    assert (
        proposal.recipient,
        proposal.subject,
        proposal.body,
        proposal.origin_task_id,
        proposal.event_id,
    ) == ("jane@example.com", "Re: Hello", draft["text"], task.id, event_id)
    assert (
        proposal.blocked_reason == "send_not_permitted" and proposal.status.value == "pending"
    )  # sending is off until a person enables it
    assert replies.collect(t.service) == []  # idempotent: one proposal per draft task
    rows = stack.read(
        t.owner, "SELECT recipient, subject, body, status FROM nexoro.reply_proposals", ()
    )
    assert rows == [("jane@example.com", "Re: Hello", draft["text"], "pending")]
    review = replies.review(t.po, proposal.id)
    assert (review.state, review.inbound.thread_id, review.thread_changed) == (
        "BLOCKED",
        thread,
        False,
    )
    assert stack.read(other_owner(stack), "SELECT count(*) FROM nexoro.reply_proposals", ()) == [
        (0,)
    ]  # another tenant sees none


def other_owner(stack: Stack) -> Any:
    return stack.member()


def test_the_production_app_serves_the_reply_review_routes_on_postgres(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_pg_usage_api import production_client

    t = Tenant(stack, AID())
    client, token, url = production_client(stack, monkeypatch)
    base = f"/api/v1/client/tenants/{t.owner.tenant}/replies"
    assert (
        client.get(base, headers=token(t.owner)).status_code == 200
    )  # wired in the production composition, not only in tests
    assert client.get(base, headers=token(t.owner)).json() == []
    assert (
        client.get(base, headers=token(t.viewer)).status_code == 403
    )  # a viewer may not read proposals
    assert client.get(base).status_code == 401
