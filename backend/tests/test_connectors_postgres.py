# ruff: noqa: E501
"""PostgreSQL connector repository (offline), against a scripted fake database. Proves what it asks
of the database and what it can reach; real RLS, constraints and the identity behaviour are only
reviewed in ``test_connectors_sql.py`` and need the first live run (nothing is applied)."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError

from app.connectors import postgres as pg
from app.connectors.crypto import SealedSecret
from app.connectors.models import AuthType, ConnectionStatus, ExecutionStatus
from app.connectors.repository import NewConnection, NewExecution, NewOAuthState
from app.core.security.contracts import TenantNotFoundError
from app.core.security.infrastructure import InfrastructureUnavailableError
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner
from app.skills.errors import ConflictError
from tests.test_memory_postgres import (
    NOW,
    OTHER_TENANT,
    SECRET,
    STAMP,
    TENANT,
    USER,
    FakeDatabase,
    error,
    principal,
)

SEALED = SealedSecret("k-1", bytes(12), b"c" * 40)


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresConnectorRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresConnectorRepository(db, signer)  # type: ignore[arg-type]


def connection_row(tenant: UUID = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": uuid4(),
        "tenant_id": tenant,
        "connector_id": "gmail",
        "label": "Inbox",
        "auth_type": "oauth2",
        "status": "active",
        "scopes": ["https://www.googleapis.com/auth/gmail.readonly"],
        "created_by": USER,
        "created_at": STAMP,
        "updated_at": STAMP,
        "revoked_at": None,
        "credential_version": 1,
        "expires_at": None,
        "metadata": {},
        **changes,
    }
    return tuple(values[c] for c in pg._CONNECTION_COLUMNS)


def new_connection() -> NewConnection:
    return NewConnection(uuid4(), "gmail", "Inbox", AuthType.OAUTH2, ["s1"])


def statements(db: FakeDatabase) -> list[str]:
    return [s for s, _ in db.statements()]


def test_connection_reads_have_no_credential_column_to_select() -> None:
    for sql in (pg._GET_CONNECTION, pg._INSERT_CONNECTION, pg._REVOKE, pg._BUMP_VERSION):
        assert not any(
            w in sql for w in ("ciphertext", "nonce", "key_id", "connection_credentials")
        )
    assert "connection_credentials" in pg._GET_CREDENTIAL  # the one place credentials are read


def test_a_connection_and_its_sealed_credential_are_written_in_one_transaction(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT_CONNECTION] = [connection_row()]
    new = new_connection()
    stored = repo.insert_connection(principal(), new, SEALED)
    assert stored.status is ConnectionStatus.ACTIVE and stored.tenant_id == TENANT
    insert = next(c for c in db.statements() if c[0] == pg._INSERT_CONNECTION)
    assert insert[1][1] == TENANT and insert[1][6] == USER  # tenant and owner: the principal's
    cred = next(c for c in db.statements() if c[0] == pg._INSERT_CREDENTIAL)
    assert cred[1] == (new.id, TENANT, "k-1", SEALED.nonce, SEALED.ciphertext)
    assert db.begun == 1 and db.committed == 1


def test_the_credential_is_returned_sealed_with_its_version_and_only_for_active_connections(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    cid = uuid4()
    assert repo.get_credential(principal(), cid) is None
    db.script[pg._GET_CREDENTIAL] = [("k-1", memoryview(bytes(12)), memoryview(b"c" * 40), 3)]
    sealed, version = repo.get_credential(principal(), cid) or (None, 0)
    assert sealed == SEALED and version == 3
    sql, params = db.statements()[-1]
    assert "n.status = 'active'" in sql and params == (TENANT, cid)


def test_replacing_a_credential_is_a_compare_and_set_on_the_version(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    cid = uuid4()
    assert repo.replace_credential(principal(), cid, SEALED, 1) is None  # lost the race
    assert pg._REPLACE_CREDENTIAL not in statements(db)  # and wrote nothing
    db.script[pg._BUMP_VERSION] = [connection_row(id=cid, credential_version=2)]
    updated = repo.replace_credential(principal(), cid, SEALED, 1)
    assert updated is not None and updated.credential_version == 2
    bump = next(c for c in db.statements() if c[0] == pg._BUMP_VERSION)
    assert bump[1] == (TENANT, cid, 1) and "credential_version = %s" in bump[0]
    assert pg._REPLACE_CREDENTIAL in statements(db)


def test_revoking_marks_the_connection_and_deletes_the_credential_atomically(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    cid = uuid4()
    assert repo.revoke_connection(principal(), cid, "unconfirmed") is None
    assert pg._WIPE_CREDENTIAL not in statements(db)  # not active: nothing to wipe
    db.script[pg._REVOKE] = [connection_row(id=cid, status="revoked", revoked_at=STAMP)]
    revoked = repo.revoke_connection(principal(), cid, "unconfirmed")
    assert revoked is not None and revoked.status is ConnectionStatus.REVOKED
    order = statements(db)
    assert order.index(pg._REVOKE) < order.index(pg._WIPE_CREDENTIAL)
    assert "status IN ('active', 'expired')" in pg._REVOKE
    assert pg._INSERT_EVENT in order  # the audit event is written in the same transaction


def test_an_oauth_state_stores_a_hash_and_is_consumed_by_one_guarded_update(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT_STATE] = [(STAMP,)]
    new = NewOAuthState("a" * 64, "gmail", ["s1"], "Inbox", SEALED, 600)
    assert repo.insert_oauth_state(principal(), new) == STAMP
    params = db.statements()[-1][1]
    assert (
        params[0] == "a" * 64 and params[1] == TENANT and params[2] == USER and params[-1] == 600.0
    )
    assert repo.consume_oauth_state(principal(), "a" * 64) is None  # nothing matched
    sql, args = db.statements()[-1]
    assert args == (TENANT, "a" * 64, USER)  # tenant AND user must match
    assert "consumed_at IS NULL" in sql and "expires_at > pg_catalog.now()" in sql
    db.script[pg._CONSUME_STATE] = [
        (
            "a" * 64,
            TENANT,
            USER,
            "gmail",
            ["s1"],
            "Inbox",
            "k-1",
            memoryview(bytes(12)),
            memoryview(b"c" * 40),
            STAMP,
        )
    ]
    state = repo.consume_oauth_state(principal(), "a" * 64)
    assert state is not None and state.verifier == SEALED and state.label == "Inbox"


def test_executions_are_inserted_with_metadata_only(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    row = (
        uuid4(),
        TENANT,
        "gmail.search_messages",
        1,
        uuid4(),
        uuid4(),
        None,
        None,
        None,
        "denied",
        "agent_disabled",
        3,
        "d" * 64,
        None,
        USER,
        STAMP,
    )
    db.script[pg._INSERT_EXECUTION] = [row]
    new = NewExecution(
        row[0],
        "gmail.search_messages",
        1,
        row[4],
        row[5],
        None,
        None,
        None,
        ExecutionStatus.DENIED,
        "agent_disabled",
        3,
        "d" * 64,
        None,
    )
    stored = repo.insert_execution(principal(), new)
    assert stored.status is ExecutionStatus.DENIED and stored.error_code == "agent_disabled"
    sql, params = db.statements()[-1]
    assert sql.count("%s") == 15 and params[1] == TENANT and params[-1] == USER
    assert not any(w in sql for w in ("input,", "output,", "payload", "token"))


def test_listings_name_the_tenant_first_and_bind_every_filter(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    agent, task = uuid4(), uuid4()
    repo.list_connections(
        principal(), status=ConnectionStatus.ACTIVE, connector_id="gmail", limit=5
    )
    repo.list_executions(
        principal(), tool_id="t", agent_id=agent, task_id=task, connection_id=None, limit=7
    )
    (s1, p1), (s2, p2) = db.statements()
    assert p1 == (TENANT, "active", "gmail", 5) and "status = %s AND connector_id = %s" in s1
    assert (
        p2 == (TENANT, "t", agent, task, 7)
        and "tool_id = %s AND agent_id = %s AND task_id = %s" in s2
    )


def test_rows_of_another_tenant_or_invalid_rows_are_never_served(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    some = uuid4()
    db.script[pg._GET_CONNECTION] = [connection_row(tenant=OTHER_TENANT)]
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_connection(principal(), some)
    db.script[pg._GET_CONNECTION] = [connection_row(status="exploded")]
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_connection(principal(), some)
    db.script[pg._CONSUME_STATE] = [
        ("a" * 64, OTHER_TENANT, USER, "gmail", [], "x", "k", bytes(12), b"c", STAMP)
    ]
    with pytest.raises(InfrastructureUnavailableError):
        repo.consume_oauth_state(principal(), "a" * 64)


def test_database_errors_map_to_domain_errors_or_a_generic_503(
    repo: pg.PostgresConnectorRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT_CONNECTION] = error(IntegrityError, "23505")
    with pytest.raises(ConflictError):
        repo.insert_connection(principal(), new_connection(), SEALED)
    db.script[pg._INSERT_EXECUTION] = error(IntegrityError, "23503")
    new = NewExecution(
        uuid4(),
        "t",
        1,
        uuid4(),
        uuid4(),
        None,
        None,
        None,
        ExecutionStatus.DENIED,
        "x",
        0,
        "d" * 64,
        None,
    )
    with pytest.raises(TenantNotFoundError):
        repo.insert_execution(principal(), new)
    db.script[pg._GET_CONNECTION] = error(OperationalError, "08006")
    with pytest.raises(InfrastructureUnavailableError) as raised:
        repo.get_connection(principal(), uuid4())
    assert "secret" not in str(raised.value) and "hunter2" not in repr(raised.value)
