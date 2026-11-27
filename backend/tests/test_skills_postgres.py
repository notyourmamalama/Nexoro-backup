# ruff: noqa: E501
"""PostgreSQL skill repository (offline), against a scripted fake database.

Proves what the repository asks of the database, in what order and under which signed tenant
context, and how it reads the answers. It is not evidence about the real server; the row-level
security and constraints it relies on are reviewed in ``test_skills_sql.py``.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb
from sqlalchemy.exc import IntegrityError, OperationalError

from app.core.security.contracts import (
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
    TenantScope,
)
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db import tenant_tx
from app.db.principal_context import ContextKey, KeyStatus
from app.db.tenant_context import TenantContextSigner, verify_tenant_token
from app.skills import postgres as pg
from app.skills.errors import ConflictError
from app.skills.models import SkillCreate, SkillUpdate, SkillVersionCreate

SECRET = bytes(range(64, 96))
USER = UUID("00000000-0000-4000-8000-000000000001")
TENANT = UUID("00000000-0000-4000-8000-0000000000a1")
OTHER_TENANT = UUID("00000000-0000-4000-8000-0000000000a2")
NOW = 1_800_000_000.0
STAMP = datetime(2026, 11, 17, tzinfo=UTC)
CONTRACT = {"type": "object", "properties": {"q": {"type": "string"}}}
CONTENT = {
    "instructions": "Do it.",
    "required_tools": [{"name": "web.search"}],
    "input_schema": CONTRACT,
    "output_schema": CONTRACT,
}


def principal() -> TenantPrincipal:
    return TenantPrincipal(user_id=USER, tenant=TenantScope(TENANT, TenantRole.MEMBER))


class OrigError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("host=secret.example password=hunter2")  # driver text must never surface
        self.sqlstate = sqlstate


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None, scalar: Any = None) -> None:
        self._rows, self._scalar = rows or [], scalar

    def all(self) -> list[tuple[Any, ...]]:
        return self._rows

    def scalar_one(self) -> Any:
        return self._scalar


class FakeDatabase:
    """Answers statements from a script (sql -> rows or an exception) and records everything."""

    def __init__(self) -> None:
        self.txid = 100
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.script: dict[str, Any] = {}
        self.keys = {"k-1": (SECRET, KeyStatus.ACTIVE)}
        self.begun = 0
        self.committed = 0

    def begin(self) -> "FakeDatabase":
        self.txid += 1
        self.begun += 1
        return self

    def __enter__(self) -> "FakeDatabase":
        return self

    def __exit__(self, exc_type: object, *rest: object) -> None:
        if exc_type is None:
            self.committed += 1

    def exec_driver_sql(self, sql: str, params: tuple[Any, ...] = ()) -> _Result:
        self.calls.append((sql, params))
        if sql == tenant_tx._TXID:
            return _Result(scalar=self.txid)
        if sql == tenant_tx._SET_CONTEXT:
            return _Result()
        answer = self.script.get(sql, [])
        if isinstance(answer, Exception):
            raise answer
        return _Result(answer)

    def after_context(self) -> list[tuple[str, tuple[Any, ...]]]:
        return [c for c in self.calls if c[0] not in (tenant_tx._TXID, tenant_tx._SET_CONTEXT)]


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresSkillRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresSkillRepository(db, signer)  # type: ignore[arg-type]


def skill_row(skill_id: UUID, tenant: UUID = TENANT, version: int = 1) -> tuple[Any, ...]:
    return (skill_id, tenant, "Summarize", "d", True, version, STAMP, STAMP)


def version_row(
    skill_id: UUID, number: int = 1, tenant: UUID = TENANT, **changes: Any
) -> tuple[Any, ...]:
    values = {**CONTENT, **changes}
    return (
        skill_id,
        tenant,
        number,
        values["instructions"],
        values["required_tools"],
        values["input_schema"],
        values["output_schema"],
        STAMP,
    )


def error(cls: type[Exception], sqlstate: str) -> Exception:
    return cls("SELECT secret", None, OrigError(sqlstate))


# ------------------------------------------------------------------ one signed transaction per call


def test_each_call_is_one_transaction_txid_then_signed_context_then_statements(
    repo: pg.PostgresSkillRepository, db: FakeDatabase
) -> None:
    seen: list[str] = []
    real = db.exec_driver_sql

    def spy(sql: str, params: tuple[Any, ...] = ()) -> _Result:
        if sql == tenant_tx._SET_CONTEXT:
            seen.append(params[0])
        return real(sql, params)

    db.exec_driver_sql = spy  # type: ignore[method-assign]
    repo.list_skills(principal())
    assert [c[0] for c in db.calls] == [tenant_tx._TXID, tenant_tx._SET_CONTEXT, pg._LIST_SKILLS]
    assert verify_tenant_token(seen[0], db.keys, txid=101, now=NOW) == (USER, TENANT)
    assert db.begun == 1 and db.committed == 1
    repo.list_skills(principal())
    assert db.begun == 2 and db.txid == 102  # a new transaction, a new signed context


def test_every_statement_names_the_callers_tenant_first(
    repo: pg.PostgresSkillRepository, db: FakeDatabase
) -> None:
    sid = uuid4()
    repo.get_skill(principal(), sid)
    repo.get_version(principal(), sid, 1)
    repo.list_assignments(principal(), uuid4())
    repo.unassign(principal(), uuid4(), sid)
    for _, params in db.after_context():
        assert params[0] == TENANT


# ------------------------------------------------------------------ the operations


def test_create_skill_inserts_the_skill_and_version_one_in_one_transaction(
    repo: pg.PostgresSkillRepository, db: FakeDatabase
) -> None:
    def insert_skill(sql: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        return [skill_row(params[0])]

    real = db.exec_driver_sql

    def scripted(sql: str, params: tuple[Any, ...] = ()) -> _Result:
        if sql == pg._INSERT_SKILL:
            db.calls.append((sql, params))
            return _Result(insert_skill(sql, params))
        if sql == pg._INSERT_VERSION:
            db.calls.append((sql, params))
            return _Result([version_row(params[0])])
        return real(sql, params)

    db.exec_driver_sql = scripted  # type: ignore[method-assign]
    created = repo.create_skill(principal(), SkillCreate(name="Summarize", **CONTENT))
    assert created.tenant_id == TENANT and created.latest_version == 1
    skill_call, version_call = [c for c in db.after_context()]
    assert skill_call[1][1] == TENANT and version_call[1][:3] == (created.id, TENANT, 1)
    assert all(isinstance(p, Jsonb) for p in version_call[1][4:])  # contracts and tools are JSON
    assert db.begun == 1 and db.committed == 1  # both rows, or neither


def test_publish_version_takes_the_number_from_the_locked_skill_row(
    repo: pg.PostgresSkillRepository, db: FakeDatabase
) -> None:
    sid = uuid4()
    db.script[pg._NEXT_VERSION] = [(5,)]
    db.script[pg._INSERT_VERSION] = [version_row(sid, 5)]
    version = repo.publish_version(principal(), sid, SkillVersionCreate(**CONTENT))
    assert version is not None and version.version == 5
    first, second = db.after_context()
    assert first[0] == pg._NEXT_VERSION and "latest_version + 1" in first[0]
    assert second[1][:3] == (sid, TENANT, 5)  # the INSERT uses the number the UPDATE returned


def test_publishing_for_an_unknown_skill_inserts_nothing(
    repo: pg.PostgresSkillRepository, db: FakeDatabase
) -> None:
    db.script[pg._NEXT_VERSION] = []
    assert repo.publish_version(principal(), uuid4(), SkillVersionCreate(**CONTENT)) is None
    assert [c[0] for c in db.after_context()] == [pg._NEXT_VERSION]


def test_update_uses_only_the_editable_columns_and_bound_values(
    repo: pg.PostgresSkillRepository, db: FakeDatabase
) -> None:
    sid = uuid4()
    update = repo.update_skill(principal(), sid, SkillUpdate(description="x'; DROP TABLE y; --"))
    assert update is None
    ((sql, params),) = db.after_context()
    assert "DROP" not in sql and sql.count("%s") == 3  # value, tenant, id
    assert set(pg._EDITABLE) == {"name", "description", "enabled"}
    assert (
        "latest_version" not in sql.split("WHERE")[0] and "tenant_id =" not in sql.split("WHERE")[0]
    )
    assert params[0].startswith("x'")
    db.calls.clear()
    assert repo.update_skill(principal(), sid, SkillUpdate()) is None  # empty: a plain read
    assert [c[0] for c in db.after_context()] == [pg._GET_SKILL]


def test_assign_maps_a_duplicate_and_a_missing_target_and_hides_everything_else(
    repo: pg.PostgresSkillRepository, db: FakeDatabase
) -> None:
    aid, sid = uuid4(), uuid4()
    db.script[pg._ASSIGN] = [(aid, sid, 1, STAMP)]
    assert repo.assign(principal(), aid, sid, 1).version == 1
    db.script[pg._ASSIGN] = error(IntegrityError, "23505")  # unique violation: already assigned
    with pytest.raises(ConflictError):
        repo.assign(principal(), aid, sid, 1)
    db.script[pg._ASSIGN] = error(IntegrityError, "23503")  # composite FK: not in this tenant
    with pytest.raises(TenantNotFoundError):
        repo.assign(principal(), aid, sid, 1)
    db.script[pg._ASSIGN] = error(OperationalError, "08006")
    with pytest.raises(InfrastructureUnavailableError) as caught:
        repo.assign(principal(), aid, sid, 1)
    assert caught.value.reason is InfrastructureReason.DATABASE
    assert "hunter2" not in str(caught.value) and caught.value.__cause__ is None


def test_unassign_reports_whether_a_row_was_removed(
    repo: pg.PostgresSkillRepository, db: FakeDatabase
) -> None:
    sid = uuid4()
    db.script[pg._UNASSIGN] = [(sid,)]
    assert repo.unassign(principal(), uuid4(), sid) is True
    db.script[pg._UNASSIGN] = []
    assert repo.unassign(principal(), uuid4(), sid) is False


def test_list_assignments_returns_the_pinned_version_content(
    repo: pg.PostgresSkillRepository, db: FakeDatabase
) -> None:
    aid, sid = uuid4(), uuid4()
    db.script[pg._LIST_ASSIGNED] = [(aid, sid, "Summarize", STAMP, *version_row(sid, 2))]
    [item] = repo.list_assignments(principal(), aid)
    assert item.skill_name == "Summarize" and item.skill.version == 2
    assert item.skill.input_schema == CONTRACT


# ------------------------------------------------------------------ fail closed


def test_a_row_of_another_tenant_or_with_a_corrupt_contract_is_never_served(
    repo: pg.PostgresSkillRepository, db: FakeDatabase
) -> None:
    sid = uuid4()
    db.script[pg._GET_SKILL] = [skill_row(sid, OTHER_TENANT)]  # RLS never does this
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_skill(principal(), sid)
    db.script[pg._GET_VERSION] = [version_row(sid, tenant=OTHER_TENANT)]
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_version(principal(), sid, 1)
    db.script[pg._GET_VERSION] = [version_row(sid, input_schema={"type": "array"})]  # stored junk
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_version(principal(), sid, 1)
    db.script[pg._GET_SKILL] = [skill_row(sid), skill_row(sid)]  # two rows for one id
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_skill(principal(), sid)


@pytest.mark.parametrize(
    ("sqlstate", "reason"),
    [("08006", InfrastructureReason.DATABASE), ("42501", InfrastructureReason.PRINCIPAL_REJECTED)],
)
def test_driver_failures_are_a_generic_503(
    repo: pg.PostgresSkillRepository, db: FakeDatabase, sqlstate: str, reason: InfrastructureReason
) -> None:
    db.script[pg._LIST_SKILLS] = error(OperationalError, sqlstate)
    with pytest.raises(InfrastructureUnavailableError) as caught:
        repo.list_skills(principal())
    assert caught.value.reason is reason and "hunter2" not in str(caught.value)
    assert db.committed == 0  # nothing committed after a failure
