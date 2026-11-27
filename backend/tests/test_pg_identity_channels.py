# ruff: noqa: E501, F401, F811
"""Migration ``ai1_0001`` and its repositories on a REAL PostgreSQL 17 (skipped unless
NEXORO_IT_PG_BIN is set, exactly like ``test_pg_integration``, whose fixtures and helpers it reuses)."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import psycopg
import pytest

from app.agents.models import AgentCreate, AgentLifecycle, AgentUpdate
from app.agents.service import AgentService
from app.comms.models import ChannelKind, NewChannel, NewChannelEvent
from app.comms.postgres import PostgresChannelRepository
from app.connectors.crypto import CredentialCipher, CredentialKey
from app.connectors.models import AuthType
from app.connectors.repository import NewConnection
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.db.migrate import BASE, HEAD, rollback_statements
from app.skills.errors import ConflictError
from tests.pg_support import Cluster, Member, add_member, principal_of, rows, scalar
from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    DbError,
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
    threads,
)


def test_ai1_defaults_existing_agents_guards_its_rollback_and_locks_down_the_new_tables(
    fresh_cluster: Cluster,
) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, "co1_0001")
    tenant, agent = add_member(cluster).tenant, uuid4()
    with cluster.admin() as conn:  # an agent that exists BEFORE the identity columns
        conn.execute(
            "INSERT INTO nexoro.agents (id, tenant_id, name, instructions, enabled) VALUES (%s, %s, 'a', 'x', true)",
            [agent, tenant],
        )
    cluster.migrate("co1_0001", HEAD)
    assert rows(
        cluster, "SELECT role, lifecycle, parent_agent_id FROM nexoro.agents WHERE id = %s", [agent]
    ) == [("", "active", None)]
    for column, privilege, wanted in (
        ("role", "UPDATE", True),
        ("lifecycle", "UPDATE", True),
        ("parent_agent_id", "UPDATE", True),
        ("role", "INSERT", True),
        ("lifecycle", "INSERT", False),  # a new agent is always created active
        ("id", "UPDATE", False),
        ("tenant_id", "UPDATE", False),
    ):
        got = scalar(
            cluster,
            "SELECT has_column_privilege('nexoro_app', 'nexoro.agents', %s, %s)",
            [column, privilege],
        )
        assert got is wanted, (column, privilege)
    for table in ("channels", "channel_agents", "channel_events"):
        qualified = f"nexoro.{table}"
        assert rows(
            cluster,
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
            [qualified],
        ) == [(True, True)], table
        for privilege in ("TRUNCATE", "REFERENCES", "TRIGGER"):
            assert (
                scalar(
                    cluster,
                    "SELECT has_table_privilege('nexoro_app', %s, %s)",
                    [qualified, privilege],
                )
                is False
            )
    assert (
        scalar(
            cluster, "SELECT has_table_privilege('nexoro_app', 'nexoro.channel_agents', 'DELETE')"
        )
        is True
    )
    for table in ("channels", "channel_events"):  # never deleted; events never change
        assert (
            scalar(
                cluster,
                "SELECT has_table_privilege('nexoro_app', %s, 'DELETE')",
                [f"nexoro.{table}"],
            )
            is False
        )
    assert (
        scalar(
            cluster, "SELECT has_table_privilege('nexoro_app', 'nexoro.channel_events', 'UPDATE')"
        )
        is False
    )
    with cluster.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET lifecycle = 'retired' WHERE id = %s", [agent])
    with pytest.raises(psycopg.Error) as refused:  # dropping the columns would silently revive it
        cluster.run_statements(rollback_statements(HEAD, "co1_0001"))
    assert "ai1 downgrade refused" in str(refused.value)
    with cluster.admin() as conn:
        conn.execute("UPDATE nexoro.agents SET lifecycle = 'active' WHERE id = %s", [agent])
    cluster.run_statements(rollback_statements(HEAD, "co1_0001"))
    gone = scalar(
        cluster,
        "SELECT count(*) FROM information_schema.columns WHERE table_name = 'agents' AND column_name IN ('role', 'lifecycle', 'parent_agent_id')",
    )
    assert gone == 0 and scalar(cluster, "SELECT to_regclass('nexoro.channels') IS NULL") is True


def _api_key_connection(stack: Stack, who: Member) -> UUID:
    cipher = CredentialCipher(CredentialKey("k-1", bytes(range(32))))
    connection = uuid4()
    sealed = cipher.seal(
        b'{"access_token": "k"}',
        purpose="connection",
        tenant_id=who.tenant,
        record_id=str(connection),
    )
    created = stack.connectors.insert_connection(
        principal_of(who),
        NewConnection(connection, "agentmail", "mail", AuthType.API_KEY, ["agentmail.mailbox"]),
        sealed,
    )
    return created.id


def test_channels_assignments_and_events_are_tenant_isolated_idempotent_and_constrained(
    stack: Stack,
) -> None:
    repo = PostgresChannelRepository(stack.engine, stack.signer)
    one, two = stack.member(), stack.member()  # two tenants
    p1, p2 = principal_of(one), principal_of(two)
    connection = _api_key_connection(stack, one)  # also proves the widened auth_type rule
    agent_one, agent_two = stack.agent(one), stack.agent(two)
    inbox = "bot@agentmail.to"
    channel = repo.insert_channel(
        p1, NewChannel(uuid4(), connection, ChannelKind.EMAIL, "agentmail", inbox, inbox, True)
    )
    assert channel.tenant_id == one.tenant and channel.shared is True
    with pytest.raises(ConflictError):  # the same provider inbox cannot be registered twice
        repo.insert_channel(
            p1,
            NewChannel(uuid4(), connection, ChannelKind.EMAIL, "agentmail", inbox, "x@y.co", False),
        )
    with pytest.raises(
        TenantNotFoundError
    ):  # a channel on ANOTHER tenant's connection: the foreign key
        repo.insert_channel(
            p2,
            NewChannel(
                uuid4(),
                connection,
                ChannelKind.EMAIL,
                "agentmail",
                "o@agentmail.to",
                "o@agentmail.to",
                False,
            ),
        )
    assert (
        repo.get_channel(p2, channel.id) is None and repo.list_channels(p2) == []
    )  # row-level security
    assert repo.find_by_external(p2, connection, inbox) is None
    grant = repo.assign(p1, channel.id, agent_one, can_send=False)
    assert grant.can_send is False
    with pytest.raises(ConflictError):
        repo.assign(p1, channel.id, agent_one, can_send=True)
    with pytest.raises(
        TenantNotFoundError
    ):  # another tenant's agent cannot be granted this channel
        repo.assign(p1, channel.id, agent_two, can_send=True)
    with pytest.raises(TenantNotFoundError):  # and another tenant cannot grant at all
        repo.assign(p2, channel.id, agent_two, can_send=True)
    changed = repo.set_can_send(p1, channel.id, agent_one, True)
    assert changed is not None and changed.can_send is True
    assert repo.set_can_send(p2, channel.id, agent_one, False) is None
    assert [a.agent_id for a in repo.list_assignments(p1, agent_id=agent_one)] == [agent_one]
    assert repo.list_assignments(p2) == []
    when = datetime.now(UTC)

    def deliver(_: int) -> tuple[object, bool]:
        return repo.insert_event(
            p1,
            NewChannelEvent(
                uuid4(), channel.id, "evt-1", "<m1>", "t1", "a@b.co", "Hello", "text", when
            ),
        )

    results = threads(8, deliver)  # eight concurrent redeliveries of ONE provider event
    assert sorted(created for _, created in results) == [False] * 7 + [True]
    assert (
        len(repo.list_events(p1, channel.id, 10)) == 1
        and repo.list_events(p2, channel.id, 10) == []
    )
    assert repo.unassign(p1, channel.id, agent_one) is True
    assert repo.unassign(p1, channel.id, agent_one) is False
    stopped = repo.deactivate_channel(p1, channel.id)
    assert stopped is not None and stopped.status.value == "deactivated"
    assert repo.deactivate_channel(p2, channel.id) is None
    for statement in (
        "DELETE FROM nexoro.channels WHERE id = %s",
        "UPDATE nexoro.channel_events SET subject = 'x' WHERE channel_id = %s",
        "UPDATE nexoro.channels SET address = 'x@y.co' WHERE id = %s",
    ):
        with pytest.raises(DbError):  # no delete, events are append-only, identity never changes
            stack.sql(one, statement, (channel.id,))


def test_agent_identity_attributes_persist_and_the_hierarchy_is_enforced_by_postgres(
    stack: Stack,
) -> None:
    owner, other = stack.member(), stack.member()
    svc = AgentService(stack.agents)
    po = principal_of(owner)
    lead = svc.create(po, AgentCreate(name="Lead", instructions="x", coordinator=True, role="Lead"))
    desk = svc.create(
        po, AgentCreate(name="Desk", instructions="x", role="Receptionist", parent_agent_id=lead.id)
    )
    read = svc.get(po, desk.id)
    assert (read.role, read.parent_agent_id, read.lifecycle) == (
        "Receptionist",
        lead.id,
        AgentLifecycle.ACTIVE,
    )
    with pytest.raises(ConflictError):
        svc.update(po, lead.id, AgentUpdate(parent_agent_id=desk.id))  # a cycle
    foreign = svc.create(principal_of(other), AgentCreate(name="F", instructions="x"))
    with pytest.raises(TenantNotFoundError):
        svc.update(po, desk.id, AgentUpdate(parent_agent_id=foreign.id))
    with pytest.raises(
        DbError
    ):  # even a direct write cannot cross tenants: the composite foreign key
        stack.sql(
            owner,
            "UPDATE nexoro.agents SET parent_agent_id = %s WHERE id = %s",
            (foreign.id, desk.id),
        )
    with pytest.raises(DbError):  # nor make an agent its own parent
        stack.sql(owner, "UPDATE nexoro.agents SET parent_agent_id = id WHERE id = %s", (desk.id,))
    member = stack.member(owner.tenant, role="member")
    with pytest.raises(PermissionDeniedError):
        svc.update(principal_of(member), desk.id, AgentUpdate(lifecycle=AgentLifecycle.RETIRED))
    retired = svc.update(po, desk.id, AgentUpdate(lifecycle=AgentLifecycle.RETIRED))
    assert retired.lifecycle is AgentLifecycle.RETIRED and retired.enabled is False
    again = svc.get(po, desk.id)
    assert (again.lifecycle, again.enabled, again.id) == (AgentLifecycle.RETIRED, False, desk.id)
    with pytest.raises(ConflictError):
        svc.update(po, desk.id, AgentUpdate(enabled=True))
    assert svc.update(po, lead.id, AgentUpdate(parent_agent_id=None)).parent_agent_id is None
