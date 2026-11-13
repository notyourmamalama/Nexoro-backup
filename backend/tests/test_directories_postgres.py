"""The PostgreSQL-backed directories (DS-1), against a fake engine. No database, no network.

``ModelDatabase`` answers the three lookup statements the way ``principal_sql.py`` specifies,
using ``verify_principal_token`` as the verifier. It is a MODEL of the SQL for exercising the Python
side (what is sent, in what order, how results and errors are mapped), not evidence of how a real
PostgreSQL behaves: that is ``test_principal_live.py``.
"""

import logging
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
import sqlalchemy.exc
from sqlalchemy.engine import Engine

from app.api import deps
from app.core.security.contracts import MembershipDirectory, TenantRole, UserDirectory
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.directories import PostgresMembershipDirectory, PostgresUserDirectory
from app.db.principal_context import (
    ContextKey,
    KeyStatus,
    PrincipalContextRejected,
    PrincipalContextSigner,
    verify_principal_token,
)
from tests.auth_support import LEAK_MARKER
from tests.rbac_support import build_world

SECRET = b"synthetic-principal-context-key-000000"
NOW = 1_800_000_000.0

U_ACTIVE = UUID("00000000-0000-4000-8000-000000000001")
U_ADMIN = UUID("00000000-0000-4000-8000-0000000000ff")
U_OFF = UUID("00000000-0000-4000-8000-000000000013")
U_OTHER = UUID("00000000-0000-4000-8000-000000000002")
T_A = UUID("00000000-0000-4000-8000-0000000000a1")
T_B = UUID("00000000-0000-4000-8000-0000000000a2")
T_SUSPENDED = UUID("00000000-0000-4000-8000-0000000000a3")
T_OTHER = UUID("00000000-0000-4000-8000-0000000000a4")


@dataclass
class Result:
    rows: list[tuple[Any, ...]]

    def scalar_one(self) -> Any:
        assert len(self.rows) == 1
        return self.rows[0][0]

    def all(self) -> list[tuple[Any, ...]]:
        return self.rows


@dataclass
class ModelDatabase:
    """Tables + the verifier + the three functions, in Python."""

    users: dict[UUID, tuple[bool, bool]] = field(default_factory=dict)  # id -> (active, admin)
    tenants: dict[UUID, str] = field(default_factory=dict)  # id -> status
    memberships: dict[tuple[UUID, UUID], tuple[str, str]] = field(default_factory=dict)
    keys: dict[str, tuple[bytes, KeyStatus]] = field(default_factory=dict)
    next_txid: int = 1000
    transactions: int = 0
    log: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    fail_with: BaseException | None = None
    # per-transaction state
    _txid: int = 0
    _setting: str | None = None

    def seed(self) -> "ModelDatabase":
        self.keys = {"k1": (SECRET, KeyStatus.ACTIVE)}
        self.users = {U_ACTIVE: (True, False), U_ADMIN: (True, True), U_OFF: (False, False)}
        self.users[U_OTHER] = (True, False)
        self.tenants = {T_A: "active", T_B: "active", T_SUSPENDED: "suspended", T_OTHER: "active"}
        m = self.memberships
        m[(U_ACTIVE, T_A)] = ("owner", "active")
        m[(U_ACTIVE, T_B)] = ("viewer", "active")
        m[(U_ACTIVE, T_SUSPENDED)] = ("member", "active")
        m[(U_OFF, T_A)] = ("owner", "active")
        m[(U_OTHER, T_OTHER)] = ("owner", "active")
        return self

    # ---- engine / connection protocol used by ``app.db.directories``
    @contextmanager
    def begin(self) -> Iterator["ModelDatabase"]:
        self.transactions += 1
        self.next_txid += 1
        self._txid, self._setting = self.next_txid, None
        yield self
        self._setting = None  # transaction-local: gone at commit

    def exec_driver_sql(self, sql: str, params: tuple[Any, ...] = ()) -> Result:
        self.log.append((sql, params))
        if self.fail_with is not None:
            raise self.fail_with
        if "txid_current" in sql:
            return Result([(self._txid,)])
        if "set_config" in sql:
            self._setting = params[0]
            return Result([(self._setting,)])
        return Result(self._function(sql, params))

    # ---- the SQL functions, as specified
    def _principal(self) -> UUID | None:
        try:
            return verify_principal_token(self._setting, self.keys, txid=self._txid, now=NOW)
        except PrincipalContextRejected:
            raise _SqlError("42501") from None

    def _function(self, sql: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        principal = self._principal()
        if principal is None:
            return []
        if params[0] != principal:
            raise _SqlError("42501")
        user = params[0]
        active_user = self.users.get(user, (False, False))[0]
        if "get_active_user" in sql:
            return [(user, True, self.users[user][1])] if active_user else []

        def active(tenant: UUID) -> bool:
            row = self.memberships.get((user, tenant))
            return bool(row and row[1] == "active" and self.tenants[tenant] == "active")

        if "resolve_membership" in sql:
            tenant = params[1]
            return (
                [(tenant, self.memberships[(user, tenant)][0])]
                if active_user and ((user, tenant) in self.memberships and active(tenant))
                else []
            )
        rows = sorted(
            (tenant, role) for (u, tenant), (role, _) in self.memberships.items() if u == user
        )
        return [(t, r) for t, r in rows if active_user and active(t)]


class _SqlError(psycopg.errors.InsufficientPrivilege):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("insufficient privilege")
        self._state = sqlstate


def directories(db: ModelDatabase, now: float = NOW) -> tuple[Any, Any]:
    signer = PrincipalContextSigner(ContextKey("k1", SECRET), clock=lambda: now)
    engine = cast(Engine, db)
    return PostgresUserDirectory(engine, signer), PostgresMembershipDirectory(engine, signer)


@pytest.fixture
def db() -> ModelDatabase:
    return ModelDatabase().seed()


# ---------------------------------------------------------------- the protocol and the happy path


def test_the_directories_satisfy_the_frozen_protocols(db: ModelDatabase) -> None:
    users, memberships = directories(db)
    _: UserDirectory = users  # static check: assignable to the frozen Protocols
    __: MembershipDirectory = memberships


def test_get_active_returns_the_stored_record(db: ModelDatabase) -> None:
    users, _ = directories(db)
    record = users.get_active(U_ADMIN)
    assert record is not None and record.user_id == U_ADMIN
    assert record.is_active and record.is_platform_admin
    regular = users.get_active(U_ACTIVE)
    assert regular is not None and not regular.is_platform_admin


def test_an_inactive_or_unknown_user_is_none(db: ModelDatabase) -> None:
    users, _ = directories(db)
    assert users.get_active(U_OFF) is None
    assert users.get_active(UUID(int=12345)) is None


def test_resolve_and_list_return_active_memberships_in_active_tenants_only(
    db: ModelDatabase,
) -> None:
    _, memberships = directories(db)
    scope = memberships.resolve(U_ACTIVE, T_A)
    assert scope is not None and (scope.tenant_id, scope.role) == (T_A, TenantRole.OWNER)
    assert memberships.resolve(U_ACTIVE, T_SUSPENDED) is None  # suspended tenant
    assert memberships.resolve(U_ACTIVE, T_OTHER) is None  # someone else's tenant
    listed = memberships.list_active(U_ACTIVE)
    assert [(s.tenant_id, s.role) for s in listed] == sorted(
        [(T_A, TenantRole.OWNER), (T_B, TenantRole.VIEWER)]
    )
    assert isinstance(listed, tuple)


def test_revoked_pending_and_suspended_memberships_are_not_returned(db: ModelDatabase) -> None:
    _, memberships = directories(db)
    for status in ("revoked", "pending", "suspended"):
        db.memberships[(U_ACTIVE, T_A)] = ("owner", status)
        assert memberships.resolve(U_ACTIVE, T_A) is None
        assert T_A not in [s.tenant_id for s in memberships.list_active(U_ACTIVE)]


def test_a_user_never_sees_another_users_memberships(db: ModelDatabase) -> None:
    _, memberships = directories(db)
    assert [s.tenant_id for s in memberships.list_active(U_OTHER)] == [T_OTHER]
    assert memberships.resolve(U_OTHER, T_A) is None


def test_a_deactivated_user_loses_every_membership_at_once(db: ModelDatabase) -> None:
    _, memberships = directories(db)
    assert memberships.list_active(U_OFF) == ()
    assert memberships.resolve(U_OFF, T_A) is None


# ---------------------------------------------------------------- what is sent, in what order


def test_each_lookup_is_one_transaction_of_three_statements_in_order(db: ModelDatabase) -> None:
    users, _ = directories(db)
    users.get_active(U_ACTIVE)
    assert db.transactions == 1
    [(txid_sql, _), (ctx_sql, ctx_params), (query_sql, query_params)] = db.log
    assert "txid_current" in txid_sql
    assert "set_config('app.ctx', %s, true)" in ctx_sql  # transaction-local, bound parameter
    assert query_sql.endswith("FROM nexoro_auth.get_active_user(%s)")
    assert query_params == (U_ACTIVE,)
    assert len(ctx_params) == 1


def test_the_signed_context_names_exactly_the_user_asked_for_and_the_current_transaction(
    db: ModelDatabase,
) -> None:
    users, memberships = directories(db)
    users.get_active(U_ACTIVE)
    memberships.resolve(U_ACTIVE, T_A)
    tokens = [p[0] for sql, p in db.log if "set_config" in sql]
    assert len(tokens) == 2 and tokens[0] != tokens[1]  # one per transaction, never reused
    # The first call ran in transaction 1001, the second in 1002.
    assert verify_principal_token(tokens[0], db.keys, txid=1001, now=NOW) == U_ACTIVE
    assert verify_principal_token(tokens[1], db.keys, txid=1002, now=NOW) == U_ACTIVE
    with pytest.raises(PrincipalContextRejected):  # a token is useless in another transaction
        verify_principal_token(tokens[0], db.keys, txid=1002, now=NOW)


def test_the_token_and_the_key_are_never_in_the_sql_text(db: ModelDatabase) -> None:
    users, _ = directories(db)
    users.get_active(U_ACTIVE)
    token = next(p[0] for sql, p in db.log if "set_config" in sql)
    for sql, _params in db.log:
        assert token not in sql and SECRET.decode() not in sql
        assert not re.search(r"v1\.[A-Za-z0-9_-]{20,}", sql)


def test_every_statement_is_fully_schema_qualified(db: ModelDatabase) -> None:
    """``nexoro_app`` has ``search_path = ''``: an unqualified name would not resolve."""
    users, memberships = directories(db)
    users.get_active(U_ACTIVE)
    memberships.resolve(U_ACTIVE, T_A)
    memberships.list_active(U_ACTIVE)
    for sql, _params in db.log:
        for name in re.findall(r"(?:FROM|JOIN) ([\w.]+)", sql):
            assert name.startswith("nexoro_auth."), sql
        # Every function call is qualified (``pg_catalog.x(`` or ``nexoro_auth.x(``).
        assert not re.findall(r"(?<![\w.])[a-z_]+\(", sql), sql
    assert db.transactions == 3


def test_nothing_is_cached_between_calls(db: ModelDatabase) -> None:
    users, memberships = directories(db)
    assert users.get_active(U_ACTIVE) is not None
    db.users[U_ACTIVE] = (False, False)  # deactivated between two requests
    assert users.get_active(U_ACTIVE) is None
    assert memberships.resolve(U_ACTIVE, T_A) is None
    assert db.transactions == 3


# ---------------------------------------------------------------- the principal binding


def test_the_database_refuses_a_user_other_than_the_signed_principal(db: ModelDatabase) -> None:
    """What the SQL guarantees, on the model: a context for A cannot ask about user B."""
    signer = PrincipalContextSigner(ContextKey("k1", SECRET), clock=lambda: NOW)
    with db.begin() as tx:
        txid = tx.exec_driver_sql("SELECT pg_catalog.txid_current()").scalar_one()
        tx.exec_driver_sql("SELECT set_config('app.ctx', %s, true)", (signer.sign(U_ACTIVE, txid),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            tx.exec_driver_sql("SELECT * FROM nexoro_auth.get_active_user(%s)", (U_ADMIN,))
        assert tx.exec_driver_sql(
            "SELECT * FROM nexoro_auth.get_active_user(%s)", (U_ACTIVE,)
        ).all()


def test_no_context_returns_zero_rows_and_an_invalid_one_is_refused(db: ModelDatabase) -> None:
    with db.begin() as tx:
        assert (
            tx.exec_driver_sql("SELECT * FROM nexoro_auth.get_active_user(%s)", (U_ACTIVE,)).all()
            == []
        )
        tx.exec_driver_sql("SELECT set_config('app.ctx', %s, true)", ("v1.garbage.garbage",))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            tx.exec_driver_sql("SELECT * FROM nexoro_auth.get_active_user(%s)", (U_ACTIVE,))


# ---------------------------------------------------------------- fail closed on lookup errors


def failing(error: BaseException) -> ModelDatabase:
    model = ModelDatabase().seed()
    model.fail_with = error
    return model


@pytest.mark.parametrize(
    "error",
    [
        psycopg.OperationalError(f"connection to host failed {LEAK_MARKER}"),
        psycopg.InterfaceError(LEAK_MARKER),
        psycopg.errors.UndefinedFunction(f"function does not exist {LEAK_MARKER}"),
        psycopg.errors.DataError(LEAK_MARKER),
        sqlalchemy.exc.OperationalError("SELECT 1", {"p": LEAK_MARKER}, Exception(LEAK_MARKER)),
        sqlalchemy.exc.TimeoutError(LEAK_MARKER),
        sqlalchemy.exc.StatementError(LEAK_MARKER, "SELECT 1", None, Exception()),
    ],
)
def test_every_driver_error_is_a_generic_503_and_leaks_nothing(
    error: BaseException, caplog: pytest.LogCaptureFixture
) -> None:
    users, memberships = directories(failing(error))
    calls: list[Callable[[], object]] = [
        lambda: users.get_active(U_ACTIVE),
        lambda: memberships.resolve(U_ACTIVE, T_A),
        lambda: memberships.list_active(U_ACTIVE),
    ]
    for call in calls:
        with (
            caplog.at_level(logging.DEBUG),
            pytest.raises(InfrastructureUnavailableError) as raised,
        ):
            call()
        assert raised.value.reason is InfrastructureReason.DIRECTORY
        assert LEAK_MARKER not in str(raised.value) + repr(raised.value) + caplog.text
        assert raised.value.__cause__ is None and raised.value.__suppress_context__


def test_a_refused_principal_context_is_reported_as_such_not_as_an_empty_answer() -> None:
    users, _ = directories(failing(psycopg.errors.InsufficientPrivilege(LEAK_MARKER)))
    with pytest.raises(InfrastructureUnavailableError) as raised:
        users.get_active(U_ACTIVE)
    assert raised.value.reason is InfrastructureReason.PRINCIPAL_REJECTED


def test_a_revoked_signing_key_fails_closed_through_the_real_path(db: ModelDatabase) -> None:
    users, memberships = directories(db)
    db.keys = {"k1": (SECRET, KeyStatus.REVOKED)}
    calls: list[Callable[[], object]] = [
        lambda: users.get_active(U_ACTIVE),
        lambda: memberships.resolve(U_ACTIVE, T_A),
    ]
    for call in calls:
        with pytest.raises(InfrastructureUnavailableError) as raised:
            call()
        assert raised.value.reason is InfrastructureReason.PRINCIPAL_REJECTED


def test_an_expired_context_fails_closed(db: ModelDatabase) -> None:
    users, _ = directories(db, now=NOW - 3600)  # the backend's clock is an hour behind
    with pytest.raises(InfrastructureUnavailableError):
        users.get_active(U_ACTIVE)


def test_an_unrelated_exception_is_not_swallowed(db: ModelDatabase) -> None:
    users, _ = directories(failing(RuntimeError("a bug")))
    with pytest.raises(RuntimeError):
        users.get_active(U_ACTIVE)


# ---------------------------------------------------------------- results that make no sense


class Scripted:
    """An engine whose lookup statement returns exactly the rows given."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    @contextmanager
    def begin(self) -> Iterator["Scripted"]:
        yield self

    def exec_driver_sql(self, sql: str, params: tuple[Any, ...] = ()) -> Result:
        if "txid_current" in sql:
            return Result([(7,)])
        if "set_config" in sql:
            return Result([("ok",)])
        return Result(self.rows)


def scripted(rows: list[tuple[Any, ...]]) -> tuple[Any, Any]:
    engine = cast(Engine, Scripted(rows))
    signer = PrincipalContextSigner(ContextKey("k1", SECRET), clock=lambda: NOW)
    return PostgresUserDirectory(engine, signer), PostgresMembershipDirectory(engine, signer)


@pytest.mark.parametrize(
    "rows",
    [
        [(U_OTHER, True, False)],  # another user than the one asked about
        [(U_ACTIVE, True, False), (U_ACTIVE, True, False)],  # more than one row
        [(U_ACTIVE, "yes", False)],  # not a boolean
        [(U_ACTIVE, True, None)],
    ],
)
def test_a_contradictory_user_row_is_refused(rows: list[tuple[Any, ...]]) -> None:
    users, _ = scripted(rows)
    with pytest.raises(InfrastructureUnavailableError):
        users.get_active(U_ACTIVE)


def test_an_inactive_row_is_treated_as_no_user_even_if_the_database_returned_it() -> None:
    users, _ = scripted([(U_ACTIVE, False, False)])
    assert users.get_active(U_ACTIVE) is None


def test_a_contradictory_membership_row_is_refused() -> None:
    _, memberships = scripted([(T_B, "owner")])  # another tenant than the one asked about
    with pytest.raises(InfrastructureUnavailableError):
        memberships.resolve(U_ACTIVE, T_A)
    _, memberships = scripted([(T_A, "owner"), (T_A, "owner")])
    with pytest.raises(InfrastructureUnavailableError):
        memberships.resolve(U_ACTIVE, T_A)


def test_an_unknown_role_means_no_membership_never_a_guess() -> None:
    _, memberships = scripted([(T_A, "superuser")])
    assert memberships.resolve(U_ACTIVE, T_A) is None
    _, memberships = scripted([(T_A, "superuser"), (T_B, "viewer")])
    assert [s.tenant_id for s in memberships.list_active(U_ACTIVE)] == [T_B]


# ---------------------------------------------------------------- through the real HTTP app


def app_with(db: ModelDatabase) -> Any:
    world = build_world()
    users, memberships = directories(db)
    world.app.dependency_overrides[deps.get_user_directory] = lambda: users
    world.app.dependency_overrides[deps.get_membership_directory] = lambda: memberships
    return world


def test_the_app_authorizes_from_the_database_directories(db: ModelDatabase) -> None:
    world = app_with(db)
    # ``build_world`` tokens map to rbac_support ids; those equal the ids seeded above.
    owner = world.tokens["owner_a"]
    assert world.get("/api/v1/me", owner).status_code == 200
    assert world.get(f"/api/v1/client/tenants/{T_A}/me", owner).json()["role"] == "owner"
    assert world.get(f"/api/v1/client/tenants/{T_OTHER}/me", owner).status_code == 404
    assert world.get(f"/api/v1/client/tenants/{T_SUSPENDED}/me", owner).status_code == 404
    assert world.get("/api/v1/admin/me", owner).status_code == 403
    assert world.get("/api/v1/admin/me", world.tokens["admin"]).status_code == 200
    # An admin without a membership gets no tenant access: DS-14 stays closed.
    assert world.get(f"/api/v1/client/tenants/{T_A}/me", world.tokens["admin"]).status_code == 404


def test_the_app_answers_503_not_401_when_the_database_directories_fail(db: ModelDatabase) -> None:
    db.fail_with = psycopg.OperationalError(LEAK_MARKER)
    world = app_with(db)
    response = world.get("/api/v1/me", world.tokens["owner_a"])
    assert response.status_code == 503
    assert response.json() == {"detail": "Service unavailable"}
    assert "www-authenticate" not in response.headers
    assert LEAK_MARKER not in response.text


def test_removal_and_suspension_apply_on_the_very_next_request(db: ModelDatabase) -> None:
    world = app_with(db)
    owner = world.tokens["owner_a"]
    path = f"/api/v1/client/tenants/{T_A}/me"
    assert world.get(path, owner).status_code == 200
    db.memberships[(U_ACTIVE, T_A)] = ("owner", "revoked")
    assert world.get(path, owner).status_code == 404
    db.users[U_ACTIVE] = (False, False)
    assert world.get("/api/v1/me", owner).status_code == 401
