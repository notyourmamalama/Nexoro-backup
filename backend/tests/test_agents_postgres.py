"""PostgreSQL agent repository (offline), against a fake database that applies the SPECIFIED
row-level security: the verified tenant context, the membership re-check and the table policies.

This proves what the repository asks of the database and how it reads the answers. It is not
evidence about the real server: that is the first live run on nexoro-test.
"""

import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import OperationalError

from app import entitlements
from app.agents import postgres as pg
from app.agents.models import AgentCreate, AgentUpdate
from app.core.security.contracts import TenantPrincipal, TenantRole, TenantScope
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.principal_context import ContextKey, KeyStatus, PrincipalContextRejected
from app.db.tenant_context import TenantContextSigner, verify_tenant_token

SECRET = bytes(range(96, 128))
USER = UUID("00000000-0000-4000-8000-000000000001")
OTHER_USER = UUID("00000000-0000-4000-8000-000000000002")
TENANT_A = UUID("00000000-0000-4000-8000-0000000000a1")
TENANT_B = UUID("00000000-0000-4000-8000-0000000000a2")
NOW = 1_800_000_000.0
NOW_DT = datetime(2026, 11, 16, tzinfo=UTC)


def principal(user: UUID = USER, tenant: UUID = TENANT_A) -> TenantPrincipal:
    return TenantPrincipal(user_id=user, tenant=TenantScope(tenant, TenantRole.MEMBER))


class OrigError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("host=secret.example password=hunter2")  # driver text must never surface
        self.sqlstate = sqlstate


def error(sqlstate: str) -> OperationalError:
    return OperationalError("SELECT secret", None, OrigError(sqlstate))


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None, scalar: Any = None) -> None:
        self._rows, self._scalar = rows or [], scalar

    def all(self) -> list[tuple[Any, ...]]:
        return self._rows

    def scalar_one(self) -> Any:
        return self._scalar

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class FakeDatabase:
    """One database. ``members`` is the set of active (user, tenant) pairs the re-check accepts."""

    def __init__(self) -> None:
        self.keys = {"k-1": (SECRET, KeyStatus.ACTIVE)}
        self.members = {(USER, TENANT_A), (OTHER_USER, TENANT_B)}
        self.rows: dict[UUID, list[Any]] = {}  # id -> columns in pg._COLUMNS order
        self.txid = 100
        self.statements: list[str] = []
        self.setting: str | None = None
        self.fail_with: Exception | None = None
        self.extra_rows: list[tuple[Any, ...]] | None = None  # force a contradictory answer

    # --- the engine side
    def begin(self) -> "FakeDatabase":
        self.txid += 1
        self.setting = None
        if self.fail_with is not None:
            raise self.fail_with
        return self

    def __enter__(self) -> "FakeDatabase":
        return self

    def __exit__(self, *exc: object) -> None:
        self.setting = None  # set_config(..., true) ends with the transaction

    # --- the connection side
    def _current_tenant(self) -> UUID | None:
        """``nexoro_sec.current_tenant_id()``: verify, then re-check; 42501 when it fails."""
        try:
            claims = verify_tenant_token(self.setting, self.keys, txid=self.txid, now=NOW)
        except PrincipalContextRejected:
            raise error("42501") from None
        if claims is None:
            return None
        if claims not in self.members:
            raise error("42501")
        return claims[1]

    def exec_driver_sql(self, sql: str, params: tuple[Any, ...] = ()) -> _Result:
        self.statements.append(sql)
        if sql == pg._TXID:
            return _Result(scalar=self.txid)
        if sql == pg._SET_CONTEXT:
            self.setting = params[0]
            return _Result()
        if sql == entitlements._READ:
            return _Result()  # no plan row: everything allowed
        current = self._current_tenant()
        if self.extra_rows is not None:
            return _Result(self.extra_rows)
        if sql == pg._INSERT:
            new_id, tenant, *fields = params
            if tenant != current:  # the INSERT policy's WITH CHECK
                raise error("42501")
            *plain, coordinator, role, parent = fields
            row = [
                new_id,
                tenant,
                *plain,
                NOW_DT,
                NOW_DT,
                coordinator,
                role,
                "active",
                parent,
                False,  # staff_stopped
            ]  # pg._COLUMNS order
            self.rows[new_id] = row
            return _Result([tuple(row)])
        if sql in (pg._INSERT_FIRST_VERSION, pg._INSERT_PUBLICATION):
            tenant = params[1] if sql == pg._INSERT_FIRST_VERSION else params[0]
            if tenant != current:  # the versions' and publications' INSERT policy
                raise error("42501")
            return _Result()
        visible = [r for r in self.rows.values() if current is not None and r[1] == current]
        if sql == pg._LIST:
            return _Result([tuple(r) for r in visible if r[1] == params[0]])
        if sql == pg._GET:
            return _Result([tuple(r) for r in visible if r[1] == params[0] and r[0] == params[1]])
        match = re.fullmatch(
            r"UPDATE nexoro\.agents SET (.*), updated_at = pg_catalog\.now\(\) "
            r"WHERE tenant_id = %s AND id = %s RETURNING .*",
            sql,
        )
        assert match, sql
        columns = [c.split(" = ")[0] for c in match.group(1).split(", ")]
        values, tenant, agent_id = params[: len(columns)], params[-2], params[-1]
        hit = [r for r in visible if r[1] == tenant and r[0] == agent_id]
        for row in hit:
            for column, value in zip(columns, values, strict=True):
                row[pg._COLUMNS.split(", ").index(column)] = value
        return _Result([tuple(r) for r in hit])


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresAgentRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresAgentRepository(db, signer)  # type: ignore[arg-type]


NEW = AgentCreate(name="Support", description="d", instructions="Be brief.")


# ----------------------------------------------------------------------------------- CRUD


def test_create_get_list_update_round_trip(repo: pg.PostgresAgentRepository) -> None:
    created = repo.create(principal(), NEW)
    assert created.tenant_id == TENANT_A and created.enabled is True
    assert repo.get(principal(), created.id) == created
    assert repo.list(principal()) == [created]
    changed = repo.update(principal(), created.id, AgentUpdate(enabled=False, name="Billing"))
    assert changed is not None and changed.enabled is False and changed.name == "Billing"
    assert changed.instructions == "Be brief."  # fields not sent are untouched
    assert repo.get(principal(), created.id) == changed


def test_an_empty_update_changes_nothing_and_an_unknown_id_is_none(
    repo: pg.PostgresAgentRepository, db: FakeDatabase
) -> None:
    created = repo.create(principal(), NEW)
    db.statements.clear()
    assert repo.update(principal(), created.id, AgentUpdate()) == created
    assert not any(s.startswith("UPDATE") for s in db.statements)
    assert repo.get(principal(), uuid4()) is None
    assert repo.update(principal(), uuid4(), AgentUpdate(name="x")) is None


# ------------------------------------------------------------- one signed transaction per call


def test_each_call_is_one_transaction_txid_then_context_then_the_statement(
    repo: pg.PostgresAgentRepository, db: FakeDatabase
) -> None:
    repo.list(principal())
    assert db.statements == [pg._TXID, pg._SET_CONTEXT, pg._LIST]
    repo.list(principal())
    assert db.txid == 102  # a new transaction, a new signed context each time
    assert db.setting is None  # nothing leaks past the transaction


def test_the_context_names_the_verified_user_and_tenant_and_is_never_in_the_sql(
    repo: pg.PostgresAgentRepository, db: FakeDatabase
) -> None:
    seen: list[str] = []
    real = db.exec_driver_sql

    def spy(sql: str, params: tuple[Any, ...] = ()) -> _Result:
        if sql == pg._SET_CONTEXT:
            seen.append(params[0])
        return real(sql, params)

    db.exec_driver_sql = spy  # type: ignore[method-assign]
    repo.list(principal())
    assert verify_tenant_token(seen[0], db.keys, txid=101, now=NOW) == (USER, TENANT_A)
    assert all(seen[0] not in s for s in db.statements) and "%s" in pg._SET_CONTEXT


# ------------------------------------------------------------------------- tenant isolation


def test_another_tenant_sees_nothing_and_cannot_change_anything(
    repo: pg.PostgresAgentRepository,
) -> None:
    created = repo.create(principal(), NEW)
    other = principal(OTHER_USER, TENANT_B)
    assert repo.list(other) == [] and repo.get(other, created.id) is None
    assert repo.update(other, created.id, AgentUpdate(name="Hijacked")) is None
    assert repo.get(principal(), created.id) == created  # untouched


def test_the_database_isolates_even_when_the_statement_names_the_wrong_tenant(
    repo: pg.PostgresAgentRepository,
) -> None:
    created = repo.create(principal(), NEW)
    # Bypass the repository's own tenant filter: the policy alone must still hide the row.
    rows = repo._run(principal(OTHER_USER, TENANT_B), pg._GET, (TENANT_A, created.id))
    assert rows == []
    with pytest.raises(InfrastructureUnavailableError) as caught:  # INSERT into another tenant
        repo._run(
            principal(OTHER_USER, TENANT_B),
            pg._INSERT,
            (uuid4(), TENANT_A, "x", "", "y", True, False, "", None),
        )
    assert caught.value.reason is InfrastructureReason.PRINCIPAL_REJECTED


def test_a_user_who_is_not_a_member_is_refused_by_the_recheck(
    repo: pg.PostgresAgentRepository,
) -> None:
    with pytest.raises(InfrastructureUnavailableError) as caught:
        repo.list(
            principal(OTHER_USER, TENANT_A)
        )  # signed for a tenant the user does not belong to
    assert caught.value.reason is InfrastructureReason.PRINCIPAL_REJECTED


def test_a_row_that_contradicts_the_question_is_refused(
    repo: pg.PostgresAgentRepository, db: FakeDatabase
) -> None:
    db.extra_rows = [
        (uuid4(), TENANT_B, "n", "d", "i", True, NOW_DT, NOW_DT, False, "", "active", None, False)
    ]  # not our tenant
    with pytest.raises(InfrastructureUnavailableError):
        repo.list(principal())
    db.extra_rows = [
        (uuid4(), TENANT_A, "n", "d", "i", True, NOW_DT, NOW_DT, False, "", "active", None, False)
    ] * 2
    with pytest.raises(InfrastructureUnavailableError):
        repo.get(principal(), uuid4())


# ----------------------------------------------------------------------------- fail closed


@pytest.mark.parametrize(
    ("sqlstate", "reason"),
    [("08006", InfrastructureReason.DATABASE), ("42501", InfrastructureReason.PRINCIPAL_REJECTED)],
)
def test_driver_failures_are_a_generic_503_without_driver_text(
    repo: pg.PostgresAgentRepository, db: FakeDatabase, sqlstate: str, reason: InfrastructureReason
) -> None:
    db.fail_with = error(sqlstate)
    with pytest.raises(InfrastructureUnavailableError) as caught:
        repo.create(principal(), NEW)
    assert caught.value.reason is reason
    assert "hunter2" not in str(caught.value) and "secret" not in str(caught.value)
    assert caught.value.__cause__ is None  # raised ``from None``: no driver chain to log


def test_the_update_sql_uses_only_the_editable_columns_and_bound_values(
    repo: pg.PostgresAgentRepository, db: FakeDatabase
) -> None:
    created = repo.create(principal(), NEW)
    repo.update(principal(), created.id, AgentUpdate(description='it\'s "quoted"; DROP TABLE x'))
    update = next(s for s in db.statements if s.startswith("UPDATE"))
    assert "DROP" not in update and update.count("%s") == 3  # value, tenant, id
    assert set(pg._EDITABLE) == {
        "name",
        "description",
        "instructions",
        "enabled",
        "coordinator",
        "role",
        "lifecycle",
        "parent_agent_id",
    }
    assert "tenant_id =" not in update.split("WHERE")[0]  # the tenant can never be reassigned
