# ruff: noqa: E501, F401, F811, S608
"""The connection lifecycle on a REAL PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set): the
migration and its privileges, expiry by database time, revocation and reconnection under concurrency,
the same-transaction audit trail, tenant isolation and that no secret reaches any column."""

import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from app.connectors.agentmail import AgentMailProvider
from app.connectors.crypto import CredentialCipher, CredentialError, CredentialKey, SealedSecret
from app.connectors.models import AuthType, ConnectionEventType, ConnectionStatus, ConnectionUpdate
from app.connectors.provider import ToolRegistry
from app.connectors.repository import NewConnection
from app.connectors.service import ConnectionService
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError
from app.db.migrate import BASE, HEAD, rollback_statements
from app.skills.errors import ConflictError, InvalidReferenceError
from tests.pg_support import Cluster, Member, add_member, principal_of, rows, scalar
from tests.test_agentmail import API
from tests.test_gmail import Google, MockTransport
from tests.test_pg_integration import (  # noqa: F401 - fixtures and helpers shared with that module
    DbError,
    Stack,
    fresh_cluster,
    pg_cluster,
    stack,
    threads,
)

KEY = "am_live_PG-SECRET-KEY-1"
NEW_KEY = "am_live_PG-REPLACEMENT-2"
CIPHER = CredentialCipher(CredentialKey("k-1", bytes(range(32))))


def service_for(stack: Stack) -> ConnectionService:
    from httpx import Response

    api = Google()
    api.responses[f"{API}/inboxes?"] = Response(200, json={"inboxes": []})
    provider = AgentMailProvider(MockTransport(api))
    return ConnectionService(
        stack.connectors, ToolRegistry([provider]), CIPHER, agents=stack.agents
    )


def new_connection(stack: Stack, who: Member, expires_in: float | None = None, **kw: Any) -> Any:
    svc = service_for(stack)
    expires = datetime.now(UTC) + timedelta(seconds=expires_in) if expires_in else None
    return svc, svc.connect_api_key(
        principal_of(who), "agentmail", "Support", KEY, None, expires, kw.get("metadata")
    )


def kinds(stack: Stack, who: Member, connection: UUID) -> list[str]:
    return [
        e.event_type.value
        for e in reversed(stack.connectors.list_events(principal_of(who), connection, 100))
    ]


def test_cm1_defaults_privileges_constraints_and_rollback_guard(fresh_cluster: Cluster) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, "rp1_0001")
    member = add_member(cluster)
    connection = uuid4()
    with cluster.admin() as conn:  # a connection that exists BEFORE the lifecycle columns
        conn.execute(
            "INSERT INTO nexoro.connections (id, tenant_id, connector_id, label, auth_type, scopes, created_by) VALUES (%s, %s, 'agentmail', 'l', 'api_key', ARRAY['s'], %s)",
            [connection, member.tenant, member.user],
        )
    cluster.migrate("rp1_0001", HEAD)
    assert rows(
        cluster,
        "SELECT expires_at, metadata, status FROM nexoro.connections WHERE id = %s",
        [connection],
    ) == [(None, {}, "active")]
    for column, wanted in (
        ("label", True),
        ("scopes", True),
        ("expires_at", True),
        ("metadata", True),
        ("status", True),
        ("credential_version", True),
        ("connector_id", False),
        ("auth_type", False),
        ("tenant_id", False),
        ("id", False),
        ("created_by", False),
    ):
        assert (
            scalar(
                cluster,
                "SELECT has_column_privilege('nexoro_app', 'nexoro.connections', %s, 'UPDATE')",
                [column],
            )
            is wanted
        ), column
    for table, update in (("connection_events", False),):
        assert (
            scalar(
                cluster,
                "SELECT relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
                [f"nexoro.{table}"],
            )
            is True
        )
        assert (
            scalar(
                cluster,
                "SELECT has_table_privilege('nexoro_app', %s, 'UPDATE')",
                [f"nexoro.{table}"],
            )
            is update
        )
        assert (
            scalar(
                cluster,
                "SELECT has_table_privilege('nexoro_app', %s, 'DELETE')",
                [f"nexoro.{table}"],
            )
            is False
        )
    for bad in (
        "UPDATE nexoro.connections SET status = 'bogus' WHERE id = %s",
        "UPDATE nexoro.connections SET metadata = '[]'::jsonb WHERE id = %s",
        "UPDATE nexoro.connections SET metadata = jsonb_build_object('k', repeat('x', 3000)) WHERE id = %s",
    ):
        with pytest.raises(psycopg.Error), cluster.admin() as conn:
            conn.execute(bad, [connection])
    with cluster.admin() as conn:
        conn.execute("UPDATE nexoro.connections SET status = 'expired' WHERE id = %s", [connection])
    with pytest.raises(
        psycopg.Error
    ) as refused:  # dropping the status rule would strand an expired connection
        cluster.run_statements(rollback_statements(HEAD, "rp1_0001"))
    assert "cm1 downgrade refused" in str(refused.value)
    with cluster.admin() as conn:
        conn.execute("UPDATE nexoro.connections SET status = 'active' WHERE id = %s", [connection])
    cluster.run_statements(rollback_statements(HEAD, "rp1_0001"))
    assert scalar(cluster, "SELECT to_regclass('nexoro.connection_events') IS NULL") is True
    cluster.migrate("rp1_0001", HEAD)


def test_expiry_is_enforced_by_database_time_persisted_and_audited(stack: Stack) -> None:
    owner = stack.member()
    svc, connection = new_connection(stack, owner, expires_in=2, metadata={"team": "support"})
    p = principal_of(owner)
    assert connection.metadata == {"team": "support"} and svc.access_token(p, connection) == KEY
    assert stack.connectors.get_credential(p, connection.id) is not None
    time.sleep(3)
    assert (
        stack.connectors.get_credential(p, connection.id) is None
    )  # refused by now(), before anything persisted the expiry
    with pytest.raises(CredentialError):
        svc.access_token(p, connection)  # and the service persists it
    current = stack.connectors.get_connection(p, connection.id)
    assert current is not None and current.status is ConnectionStatus.EXPIRED
    assert (
        scalar(
            stack.cluster,
            "SELECT count(*) FROM nexoro.connection_credentials WHERE connection_id = %s",
            [connection.id],
        )
        == 0
    )  # wiped
    assert kinds(stack, owner, connection.id) == ["created", "expired"]
    assert (
        stack.connectors.expire_connection(p, connection.id, force=False) is None
    )  # already expired: nothing to do
    with pytest.raises(ConflictError):
        svc.update(
            p, connection.id, ConnectionUpdate(expires_at=datetime.now(UTC) + timedelta(days=1))
        )


def test_reconnect_and_revoke_are_decided_once_under_concurrency_with_one_event_each(
    stack: Stack,
) -> None:
    owner = stack.member()
    svc, connection = new_connection(stack, owner)
    p = principal_of(owner)
    svc.expire(p, connection.id)
    results: list[str] = []

    def reconnect(i: int) -> None:
        try:
            svc.reconnect_api_key(p, connection.id, NEW_KEY)
            results.append("ok")
        except ConflictError:
            results.append("conflict")

    threads_ = [__import__("threading").Thread(target=reconnect, args=(i,)) for i in range(6)]
    for t in threads_:
        t.start()
    for t in threads_:
        t.join()
    assert results.count("ok") == 1 and results.count("conflict") == 5
    revived = stack.connectors.get_connection(p, connection.id)
    assert revived is not None and (revived.status, revived.credential_version) == (
        ConnectionStatus.ACTIVE,
        2,
    )
    assert svc.access_token(p, revived) == NEW_KEY
    outcomes = threads(6, lambda i: _revoke(svc, p, connection.id))
    assert sorted(outcomes) == ["conflict"] * 5 + ["ok"]
    assert (
        stack.connectors.get_credential(p, connection.id) is None
    )  # revocation is immediate at the database
    assert kinds(stack, owner, connection.id) == ["created", "expired", "reconnected", "revoked"]
    with pytest.raises(ConflictError):
        svc.reconnect_api_key(p, connection.id, NEW_KEY)


def _revoke(svc: ConnectionService, p: Any, connection_id: UUID) -> str:
    try:
        svc.revoke(p, connection_id)
        return "ok"
    except ConflictError:
        return "conflict"


def test_every_lifecycle_change_writes_its_event_in_the_same_transaction_and_isolates_tenants(
    stack: Stack,
) -> None:
    owner, other = stack.member(), stack.member()
    svc, connection = new_connection(stack, owner)
    p, po = principal_of(owner), principal_of(other)
    agent = stack.agent(owner)
    stack.connectors.add_grant(p, connection.id, agent)
    svc.update(p, connection.id, ConnectionUpdate(label="Renamed", metadata={"team": "ops"}))
    stack.connectors.remove_grant(p, connection.id, agent)
    events = list(reversed(stack.connectors.list_events(p, connection.id, 50)))
    assert [e.event_type.value for e in events] == ["created", "granted", "updated", "ungranted"]
    assert (
        events[1].agent_id == agent
        and all(e.actor_id == owner.user for e in events)
        and events[2].detail == {"fields": ["label", "metadata"]}
    )
    # isolation: another tenant sees nothing and can change nothing
    assert (
        stack.connectors.get_connection(po, connection.id) is None
        and stack.connectors.list_events(po, connection.id, 50) == []
    )
    for call in (
        lambda: svc.update(po, connection.id, ConnectionUpdate(label="x")),
        lambda: svc.expire(po, connection.id),
        lambda: svc.events(po, connection.id),
    ):
        with pytest.raises(TenantNotFoundError):
            call()  # type: ignore[no-untyped-call]
    assert stack.connectors.update_connection(po, connection.id, {"label": "x"}) is None
    assert stack.connectors.expire_connection(po, connection.id, force=True) is None
    with pytest.raises(
        DbError
    ):  # an event cannot point at another tenant's connection or be rewritten or deleted
        stack.sql(
            other,
            "INSERT INTO nexoro.connection_events (id, tenant_id, connection_id, event_type, actor_id) VALUES (gen_random_uuid(), %s, %s, 'updated', %s)",
            (other.tenant, connection.id, other.user),
        )
    for statement in (
        "UPDATE nexoro.connection_events SET event_type = 'revoked' WHERE connection_id = %s",
        "DELETE FROM nexoro.connection_events WHERE connection_id = %s",
    ):
        with pytest.raises(DbError):
            stack.sql(owner, statement, (connection.id,))
    with pytest.raises(DbError):  # identity columns never change
        stack.sql(
            owner,
            "UPDATE nexoro.connections SET connector_id = 'gmail' WHERE id = %s",
            (connection.id,),
        )


def test_no_secret_is_stored_in_any_plain_column_or_event(stack: Stack) -> None:
    owner = stack.member()
    svc, connection = new_connection(stack, owner, metadata={"team": "support"})
    p = principal_of(owner)
    svc.update(p, connection.id, ConnectionUpdate(label="Renamed"))
    svc.expire(p, connection.id)
    svc.reconnect_api_key(p, connection.id, NEW_KEY)
    text = (
        scalar(
            stack.cluster,
            "SELECT string_agg(c::text, ' ') FROM nexoro.connections c WHERE id = %s",
            [connection.id],
        )
        or ""
    )
    text += (
        scalar(
            stack.cluster,
            "SELECT string_agg(e::text, ' ') FROM nexoro.connection_events e WHERE connection_id = %s",
            [connection.id],
        )
        or ""
    )
    for secret in (KEY, NEW_KEY):
        assert secret not in text
    sealed = rows(
        stack.cluster,
        "SELECT ciphertext FROM nexoro.connection_credentials WHERE connection_id = %s",
        [connection.id],
    )
    assert (
        len(sealed) == 1
        and NEW_KEY.encode() not in bytes(sealed[0][0])
        and KEY.encode() not in bytes(sealed[0][0])
    )


def test_the_account_recorded_at_connect_is_read_back_per_tenant(stack: Stack) -> None:
    owner, outsider = stack.member(), stack.member()
    p, other = principal_of(owner), principal_of(outsider)
    made = stack.connectors.insert_connection(
        p,
        NewConnection(uuid4(), "gmail", "Inbox", AuthType.OAUTH2, ["s"], account="f" * 64),
        SealedSecret("k-1", bytes(12), bytes(32)),
    )
    stack.connectors.expire_connection(p, made.id, force=True)  # the credential goes; this stays
    assert stack.connectors.connected_account(p, made.id) == "f" * 64
    assert stack.connectors.connected_account(other, made.id) is None
    stack.connectors.revoke_connection(p, made.id, "shared")
    assert stack.connectors.list_events(p, made.id, 1)[0].detail["provider_revocation"] == "shared"


# ---------------------------------------------------------------- rr1_0001: refused refreshes

REFUSALS = "nexoro.connection_refresh_refusals"


def oauth_connection(stack: Stack, p: Any) -> Any:
    return stack.connectors.insert_connection(
        p,
        NewConnection(uuid4(), "gmail", "Inbox", AuthType.OAUTH2, ["s"]),
        SealedSecret("k-1", bytes(12), bytes(32)),
    )


def stored(stack: Stack, connection: UUID) -> list[Any]:
    return rows(
        stack.cluster,
        f"SELECT credential_version FROM {REFUSALS} WHERE connection_id = %s",
        [connection],
    )


def test_a_refusal_is_visible_and_writable_only_in_its_own_workspace(stack: Stack) -> None:
    owner, outsider = stack.member(), stack.member()
    p, other = principal_of(owner), principal_of(outsider)
    repo = stack.connectors
    made = oauth_connection(stack, p)
    before = (
        repo.get_connection(p, made.id),
        repo.get_credential(p, made.id),
        kinds(stack, owner, made.id),
    )
    repo.record_refresh_refusal(p, made.id, 1)
    repo.record_refresh_refusal(p, made.id, 1)  # repeated: still one row
    assert stored(stack, made.id) == [(1,)]
    assert repo.refused_connections(p) == {made.id} and repo.refused_connections(other) == set()
    after = (
        repo.get_connection(p, made.id),
        repo.get_credential(p, made.id),
        kinds(stack, owner, made.id),
    )
    assert after == before  # connection, credential and events are untouched

    def as_outsider(sql: str, *params: Any) -> int:
        return int(repo._run(other, lambda c: c.exec_driver_sql(sql, params or None).rowcount))

    assert as_outsider(f"SELECT * FROM {REFUSALS}") == 0
    assert as_outsider(f"UPDATE {REFUSALS} SET credential_version = 9") == 0
    for tenant in (outsider.tenant, owner.tenant):  # neither its own name nor the victim's
        with pytest.raises(Exception):  # noqa: B017 - the foreign key or the row policy refuses
            as_outsider(
                f"INSERT INTO {REFUSALS} (tenant_id, connection_id, credential_version) VALUES (%s, %s, 9)",
                tenant,
                made.id,
            )
    with pytest.raises(Exception):  # noqa: B017 - nobody in the application may delete
        repo._run(p, lambda c: c.exec_driver_sql(f"DELETE FROM {REFUSALS}"))
    assert stored(stack, made.id) == [(1,)]


def test_only_the_current_credential_version_counts(stack: Stack) -> None:
    owner = stack.member()
    p, repo = principal_of(owner), stack.connectors
    sealed = SealedSecret("k-1", bytes(12), bytes(32))
    made = oauth_connection(stack, p)
    repo.record_refresh_refusal(p, made.id, 1)
    assert repo.replace_credential(p, made.id, sealed, 1) is not None  # version 2
    assert repo.refused_connections(p) == set()
    repo.record_refresh_refusal(p, made.id, 1)  # a late answer about the old credential
    assert repo.refused_connections(p) == set()
    repo.record_refresh_refusal(p, made.id, 2)
    repo.record_refresh_refusal(p, made.id, 1)  # never replaces the newer
    assert stored(stack, made.id) == [(2,)] and repo.refused_connections(p) == {made.id}
    repo.expire_connection(p, made.id, force=True)
    assert repo.refused_connections(p) == set()  # expired is already shown as such
    assert repo.reconnect_connection(p, made.id, sealed, None) is not None  # version 3
    assert repo.refused_connections(p) == set()


def test_concurrent_refusals_and_a_replacement_leave_the_new_credential_clean(
    stack: Stack,
) -> None:
    owner = stack.member()
    p, repo = principal_of(owner), stack.connectors
    sealed = SealedSecret("k-1", bytes(12), bytes(32))
    for _ in range(10):
        made = oauth_connection(stack, p)
        calls = (
            lambda made=made: repo.record_refresh_refusal(p, made.id, 1),
            lambda made=made: repo.record_refresh_refusal(p, made.id, 1),
            lambda made=made: repo.replace_credential(p, made.id, sealed, 1),
        )
        done = threads(3, lambda i, calls=calls: calls[i]())
        assert not [r for r in done if isinstance(r, BaseException)]
        assert len(stored(stack, made.id)) == 1
        assert made.id not in repo.refused_connections(p)


def test_rr1_is_additive_keeps_data_and_will_not_drop_recorded_refusals(
    fresh_cluster: Cluster,
) -> None:
    cluster = fresh_cluster
    cluster.migrate(BASE, "ph1_0001")
    member = add_member(cluster)
    connection = uuid4()
    with cluster.admin() as conn:  # a connection that exists before the table
        conn.execute(
            "INSERT INTO nexoro.connections (id, tenant_id, connector_id, label, auth_type, scopes, created_by) VALUES (%s, %s, 'gmail', 'l', 'oauth2', ARRAY['s'], %s)",
            [connection, member.tenant, member.user],
        )
    cluster.migrate("ph1_0001", HEAD)
    assert (
        scalar(cluster, "SELECT count(*) FROM nexoro.connections WHERE id = %s", [connection]) == 1
    )
    assert rows(
        cluster,
        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
        [REFUSALS],
    ) == [(True, True)]
    assert (
        scalar(
            cluster,
            "SELECT count(*) FROM pg_policies WHERE tablename = 'connection_refresh_refusals'",
        )
        == 3
    )
    assert (
        scalar(cluster, "SELECT has_table_privilege('nexoro_app', %s, 'DELETE')", [REFUSALS])
        is False
    )
    with cluster.admin() as conn:
        conn.execute(
            f"INSERT INTO {REFUSALS} (tenant_id, connection_id, credential_version) VALUES (%s, %s, 1)",
            [member.tenant, connection],
        )
    with pytest.raises(psycopg.Error) as refused:
        cluster.run_statements(rollback_statements(HEAD, "ph1_0001"))
    assert "rr1 downgrade refused" in str(refused.value)
    with cluster.admin() as conn:
        conn.execute(f"DELETE FROM {REFUSALS}")
    cluster.run_statements(rollback_statements(HEAD, "ph1_0001"))
    assert scalar(cluster, "SELECT to_regclass(%s) IS NULL", [REFUSALS]) is True
    cluster.migrate("ph1_0001", HEAD)
