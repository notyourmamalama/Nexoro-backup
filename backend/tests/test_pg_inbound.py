# ruff: noqa: E501, F401, F811
"""Inbound event processing on a REAL PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): the
service identity's context, one task per event under real concurrency, tenant isolation of events
and tasks, the status rules and the migration's guards. Reuses ``test_pg_integration``'s fixtures."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from app.comms.inbound import InboundRouter
from app.comms.models import ChannelKind, EventStatus, NewChannel, NewChannelEvent
from app.comms.postgres import PostgresChannelRepository
from app.core.security.contracts import TenantRole
from app.core.security.service_identity import ServicePrincipal
from app.db.migrate import BASE, HEAD, rollback_statements
from tests.inbound_support import Directory
from tests.pg_support import Cluster, Member, add_member, principal_of, rows, scalar
from tests.test_pg_identity_channels import _api_key_connection
from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    DbError,
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
    threads,
)

ALIASES = {"nano": "m", "worker": "m", "boss": "m"}
INBOX = "bot@agentmail.to"


def service_for(stack: Stack, tenant_member: Member) -> ServicePrincipal:
    """A REAL viewer membership in the database, resolved through the identity rules."""
    viewer = stack.member(tenant_member.tenant, role="viewer")
    return Directory().service(tenant_member.tenant, viewer.user, TenantRole.VIEWER)


class World:
    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.repo = PostgresChannelRepository(stack.engine, stack.signer)
        self.owner = stack.member()
        self.po = principal_of(self.owner)
        self.service = service_for(stack, self.owner)
        self.connection = _api_key_connection(stack, self.owner)
        self.agent = stack.agent(self.owner)
        self.channel = self.repo.insert_channel(
            self.po,
            NewChannel(
                uuid4(), self.connection, ChannelKind.EMAIL, "agentmail", INBOX, INBOX, False
            ),
        )
        self.repo.assign(self.po, self.channel.id, self.agent, can_send=False)
        self.router = InboundRouter(self.repo, stack.agents, stack.tasks, ALIASES)

    def event(self, key: str = "evt-1", as_service: bool = True) -> UUID:
        stored, created = self.repo.insert_event(
            self.service.principal if as_service else self.po,
            NewChannelEvent(
                uuid4(),
                self.channel.id,
                key,
                f"<{key}>",
                "t1",
                "Jane <j@x.co>",
                "Hello",
                "Please call",
                datetime.now(UTC),
            ),
        )
        assert created
        return stored.id

    def connector_tasks(self) -> list[Any]:
        return self.stack.read(
            self.owner,
            "SELECT id, agent_id, tool_scope, origin FROM nexoro.tasks WHERE origin = 'connector' ORDER BY created_at",
        )


def test_one_verified_event_becomes_exactly_one_task_under_real_concurrency(stack: Stack) -> None:
    w = World(stack)
    event_id = w.event()  # written AS the tenant's service identity (viewer): RLS lets it, a user context signed for it
    results = threads(8, lambda i: w.router.process(w.service, event_id))
    assert {r.status for r in results} == {EventStatus.ROUTED} and len(
        {r.task_id for r in results}
    ) == 1
    [task] = w.connector_tasks()
    assert (
        task[1] == w.agent and task[2] == [] and task[3] == "connector"
    )  # the agent's, no tools, connector origin
    [row] = rows_of(stack, w.owner, event_id)
    assert row == ("routed", task[0], 0, None)
    again = w.router.process(
        w.service, event_id
    )  # a late retry: final, nothing changes, no second task
    assert again.status is EventStatus.ROUTED and len(w.connector_tasks()) == 1
    assert [e.status for e in w.repo.list_events(w.po, w.channel.id, 10)] == [EventStatus.ROUTED]


def rows_of(stack: Stack, who: Member, event_id: UUID) -> list[tuple[Any, ...]]:
    return stack.read(
        who,
        "SELECT status, task_id, attempts, error_code FROM nexoro.channel_events WHERE id = %s",
        (event_id,),
    )


def test_failures_count_attempts_and_the_sweep_recovers_without_duplicates(stack: Stack) -> None:
    w = World(stack)
    event_id = w.event()
    no_model = InboundRouter(w.repo, stack.agents, stack.tasks, {})
    assert no_model.process(w.service, event_id).status is EventStatus.FAILED
    [row] = rows_of(stack, w.owner, event_id)
    assert row == ("failed", None, 1, "model_unconfigured")
    assert w.router.sweep(w.service) == []  # inside its 30 s backoff the event is not eligible
    stack.sql(
        w.owner,
        "UPDATE nexoro.channel_events SET next_attempt_at = now() - interval '1 second' WHERE id = %s",
        (event_id,),
    )
    assert [r.status for r in w.router.sweep(w.service)] == [EventStatus.ROUTED]
    assert w.router.sweep(w.service) == [] and len(w.connector_tasks()) == 1
    dead_id = w.event("evt-2")
    limited = InboundRouter(w.repo, stack.agents, stack.tasks, {}, max_attempts=2)
    assert [
        limited.process(w.service, dead_id).status,
        limited.process(w.service, dead_id).status,
    ] == [EventStatus.FAILED, EventStatus.DEAD]
    assert len(w.connector_tasks()) == 1


def test_events_and_tasks_never_cross_tenants_and_the_status_rules_hold(stack: Stack) -> None:
    a, b = World(stack), World(stack)  # two tenants, each with its own channel, agent and identity
    event_a = a.event()
    foreign = b.router.process(
        b.service, event_a
    )  # tenant B's identity cannot see tenant A's event
    assert (foreign.status, foreign.reason) == (EventStatus.SKIPPED, "event_missing")
    assert b.repo.pending_events(b.service.principal, 10) == [] and b.connector_tasks() == []
    a.router.process(a.service, event_a)
    [task_a] = a.connector_tasks()
    b_event = b.event()
    second_a = a.event("evt-2")  # a second event of the same tenant
    for statement, params in (
        (
            "UPDATE nexoro.channel_events SET task_id = %s, status = 'routed' WHERE id = %s",
            (task_a[0], b_event),
        ),  # another tenant's task
        (
            "UPDATE nexoro.channel_events SET status = 'routed' WHERE id = %s",
            (b_event,),
        ),  # routed without a task
        ("UPDATE nexoro.channel_events SET status = 'bogus' WHERE id = %s", (b_event,)),
        (
            "UPDATE nexoro.channel_events SET task_id = %s, status = 'routed' WHERE id = %s",
            (task_a[0], second_a),
        ),  # a SECOND event cannot claim the same task
        (
            "UPDATE nexoro.channel_events SET text = 'rewritten' WHERE id = %s",
            (event_a,),
        ),  # the original message never changes
        ("UPDATE nexoro.channel_events SET channel_id = channel_id WHERE id = %s", (event_a,)),
        ("DELETE FROM nexoro.channel_events WHERE id = %s", (event_a,)),
    ):
        with pytest.raises(DbError):
            stack.sql(
                b.owner if "bogus" in statement or b_event in params else a.owner, statement, params
            )
    assert a.repo.get_event(b.po, event_a) is None  # row-level security
    assert (
        a.repo.mark_event(
            b.service.principal,
            event_a,
            status=EventStatus.SKIPPED,
            task_id=None,
            error_code="x",
            allowed_from=frozenset({EventStatus.RECEIVED, EventStatus.ROUTED}),
        )
        is None
    )


def test_ib1_guards_its_rollback_and_the_service_identity_membership_is_rechecked(
    fresh_cluster: Cluster,
) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, HEAD)
    assert (
        scalar(
            cluster,
            "SELECT has_column_privilege('nexoro_app', 'nexoro.channel_events', 'status', 'UPDATE')",
        )
        is True
    )
    for column in (
        "text",
        "subject",
        "sender",
        "event_id",
        "channel_id",
        "tenant_id",
        "received_at",
    ):
        assert (
            scalar(
                cluster,
                "SELECT has_column_privilege('nexoro_app', 'nexoro.channel_events', %s, 'UPDATE')",
                [column],
            )
            is False
        ), column
    assert (
        scalar(
            cluster, "SELECT has_table_privilege('nexoro_app', 'nexoro.channel_events', 'DELETE')"
        )
        is False
    )
    cluster.run_statements(rollback_statements(HEAD, "ai1_0001"))  # empty: the rollback is allowed
    assert (
        scalar(
            cluster,
            "SELECT count(*) FROM information_schema.columns WHERE table_name = 'channel_events' AND column_name IN ('status', 'task_id')",
        )
        == 0
    )
    cluster.migrate("ai1_0001", HEAD)  # and re-applies cleanly


def test_ib1_refuses_to_roll_back_over_processed_events(fresh_cluster: Cluster) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, HEAD)
    member = add_member(cluster)
    connection, channel, event = uuid4(), uuid4(), uuid4()
    with cluster.admin() as conn:
        conn.execute(
            "INSERT INTO nexoro.connections (id, tenant_id, connector_id, label, auth_type, scopes, created_by) VALUES (%s, %s, 'agentmail', 'l', 'api_key', ARRAY['s'], %s)",
            [connection, member.tenant, member.user],
        )
        conn.execute(
            "INSERT INTO nexoro.channels (id, tenant_id, connection_id, kind, provider, external_id, address, shared, created_by) VALUES (%s, %s, %s, 'email', 'agentmail', 'a@b.co', 'a@b.co', false, %s)",
            [channel, member.tenant, connection, member.user],
        )
        conn.execute(
            "INSERT INTO nexoro.channel_events (id, tenant_id, channel_id, event_id, message_id, received_at) VALUES (%s, %s, %s, 'e', 'm', now())",
            [event, member.tenant, channel],
        )
        conn.execute(
            "UPDATE nexoro.channel_events SET status = 'skipped', error_code = 'no_assignment' WHERE id = %s",
            [event],
        )
    with pytest.raises(psycopg.Error) as refused:
        cluster.run_statements(rollback_statements(HEAD, "ai1_0001"))
    assert "ib1 downgrade refused" in str(refused.value)
