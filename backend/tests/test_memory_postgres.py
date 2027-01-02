# ruff: noqa: E501
"""PostgreSQL memory repository (offline), against a scripted fake database.

Proves what the repository asks of the database, in what order and under which signed tenant
context, and how it reads the answers. It is not evidence about the real server: the row-level
security, constraints and full text search it relies on are reviewed in ``test_memory_sql.py``.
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
from app.memory import postgres as pg
from app.memory.models import (
    ConversationCreate,
    MemoryCategory,
    MemoryStatus,
    MessageCreate,
    SummaryCreate,
)
from app.memory.repository import NewMemory
from app.skills.errors import ConflictError

SECRET = bytes(range(64, 96))
USER = UUID("00000000-0000-4000-8000-000000000001")
TENANT = UUID("00000000-0000-4000-8000-0000000000a1")
OTHER_TENANT = UUID("00000000-0000-4000-8000-0000000000a2")
NOW = 1_800_000_000.0
STAMP = datetime(2026, 11, 17, tzinfo=UTC)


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

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class FakeDatabase:
    def __init__(self) -> None:
        self.txid = 100
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.script: dict[str, Any] = {}
        self.keys = {"k-1": (SECRET, KeyStatus.ACTIVE)}
        self.begun = 0
        self.committed = 0
        self.tokens: list[str] = []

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
            self.tokens.append(params[0])
            return _Result()
        answer = self.script.get(sql)
        if answer is None:  # a statement the test did not script is a test bug
            for prefix, rows in self.script.items():
                if sql.startswith(prefix):
                    answer = rows
                    break
        if isinstance(answer, Exception):
            raise answer
        return _Result(answer or [])

    def statements(self) -> list[tuple[str, tuple[Any, ...]]]:
        return [c for c in self.calls if c[0] not in (tenant_tx._TXID, tenant_tx._SET_CONTEXT)]


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresRepository(db, signer)  # type: ignore[arg-type]


def memory_row(tenant: UUID = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": uuid4(),
        "tenant_id": tenant,
        "category": "business",
        "subject_ref": None,
        "fact_key": "hours",
        "content": "Open 9 to 5",
        "source_kind": "user_stated",
        "source_ref": None,
        "verification": "verified",
        "confidence": None,
        "created_by": USER,
        "created_at": STAMP,
        "updated_at": STAMP,
        "expires_at": None,
        "status": "active",
        "archived_at": None,
        "archived_reason": None,
        "supersedes": None,
        "conflicts_with": None,
        **changes,
    }
    return tuple(values[c] for c in pg._MEMORY_COLUMNS)


def conversation_row(cid: UUID | None = None, tenant: UUID = TENANT) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": cid or uuid4(),
        "tenant_id": tenant,
        "agent_id": None,
        "subject_ref": "cust-1",
        "title": None,
        "metadata": {"channel": "chat"},
        "message_count": 0,
        "created_by": USER,
        "created_at": STAMP,
        "updated_at": STAMP,
        "last_message_at": None,
    }
    return tuple(values[c] for c in pg._CONVERSATION_COLUMNS)


def message_row(
    cid: UUID, seq: int = 1, tenant: UUID = TENANT, content: str = "hi"
) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": uuid4(),
        "tenant_id": tenant,
        "conversation_id": cid,
        "seq": seq,
        "role": "customer",
        "agent_id": None,
        "content": content,
        "created_by": USER,
        "created_at": STAMP,
        "task_id": None,
        "step_id": None,
    }
    return tuple(values[c] for c in pg._MESSAGE_COLUMNS)


def event_row(cid: UUID, type: str, tenant: UUID = TENANT) -> tuple[Any, ...]:  # noqa: A002
    values: dict[str, Any] = {
        "seq": 1,
        "tenant_id": tenant,
        "conversation_id": cid,
        "type": type,
        "message_id": None,
        "task_id": None,
        "actor_id": USER,
        "data": {},
        "created_at": STAMP,
    }
    return tuple(values[c] for c in pg._EVENT_COLUMNS)


def new_memory(**changes: Any) -> NewMemory:
    values: dict[str, Any] = {
        "category": MemoryCategory.BUSINESS,
        "subject_ref": None,
        "fact_key": "hours",
        "content": "Open 9 to 5",
        "source_kind": "user_stated",
        "source_ref": None,
        "verification": "verified",
        "confidence": None,
        "expires_at": None,
        **changes,
    }
    return NewMemory(**values)


def error(cls: type[Exception], sqlstate: str) -> Exception:
    return cls("SELECT secret", None, OrigError(sqlstate))


# ------------------------------------------------------------------ one signed transaction per call


def test_each_call_is_one_transaction_txid_then_signed_tenant_context_then_statements(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    repo.list_conversations(principal(), None, 10)
    assert [c[0] for c in db.calls][:2] == [tenant_tx._TXID, tenant_tx._SET_CONTEXT]
    assert verify_tenant_token(db.tokens[0], db.keys, txid=101, now=NOW) == (USER, TENANT)
    assert db.begun == 1 and db.committed == 1
    repo.list_conversations(principal(), None, 10)
    assert db.begun == 2 and db.txid == 102  # a new transaction, a new signed context


def test_every_read_names_the_callers_tenant_first(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    some = uuid4()
    repo.get_memory(principal(), some)
    repo.list_memories(
        principal(), category=None, subject_ref=None, status=None, include_expired=True, limit=5
    )
    repo.get_conversation(principal(), some)
    repo.recent_messages(principal(), some, 5, None)
    repo.get_summary(principal(), some)
    repo.delete_memory(principal(), some)
    repo.delete_conversation(principal(), some)
    for _, params in db.statements():
        assert params[0] == TENANT


# ------------------------------------------------------------------ memories


def test_insert_memory_binds_every_value_and_never_the_tenant_from_the_caller(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT_MEMORY] = [memory_row(content="x'; DROP TABLE y; --")]
    stored = repo.insert_memory(principal(), new_memory(content="x'; DROP TABLE y; --"))
    assert stored.tenant_id == TENANT
    [(sql, params)] = db.statements()
    assert "DROP" not in sql and sql.count("%s") == 14
    assert params[1] == TENANT and params[10] == USER  # tenant and author come from the principal
    assert params[2:10] == (
        "business",
        None,
        "hours",
        "x'; DROP TABLE y; --",
        "user_stated",
        None,
        "verified",
        None,
    )


def test_a_second_active_verified_fact_is_a_conflict_and_a_missing_target_is_not_found(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT_MEMORY] = error(IntegrityError, "23505")
    with pytest.raises(ConflictError):
        repo.insert_memory(principal(), new_memory())
    db.script[pg._INSERT_MEMORY] = error(IntegrityError, "23503")
    with pytest.raises(TenantNotFoundError):
        repo.insert_memory(principal(), new_memory(conflicts_with=uuid4()))


def test_search_uses_full_text_with_a_bound_query_and_explicit_scope(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    repo.search_memories(principal(), MemoryCategory.CUSTOMER, "cust-1", "peanut allergy", 7)
    [(sql, params)] = db.statements()
    assert "websearch_to_tsquery('simple', %s)" in sql and "content_tsv @@ q" in sql
    assert "peanut" not in sql and params == ("peanut allergy", TENANT, "customer", "cust-1", 7)
    assert "m.subject_ref = %s" in sql and "m.status = 'active'" in sql
    assert "m.conflicts_with IS NULL" in sql  # an unverified disagreement is never served as a fact
    assert "m.expires_at > pg_catalog.now()" in sql  # expired facts are not served
    assert sql.index("(m.verification = 'verified') DESC") < sql.index("ts_rank")  # verified first


def test_a_business_search_has_no_subject_and_a_search_without_a_query_uses_no_tsquery(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    repo.search_memories(principal(), MemoryCategory.BUSINESS, None, None, 3)
    [(sql, params)] = db.statements()
    assert "m.subject_ref IS NULL" in sql and "tsquery" not in sql
    assert params == (TENANT, "business", 3)


def test_listing_hides_expired_active_records_unless_asked(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    repo.list_memories(
        principal(),
        category=MemoryCategory.CUSTOMER,
        subject_ref="c-1",
        status=MemoryStatus.ACTIVE,
        include_expired=False,
        limit=9,
    )
    repo.list_memories(
        principal(), category=None, subject_ref=None, status=None, include_expired=True, limit=9
    )
    (hidden, hidden_params), (shown, shown_params) = db.statements()
    assert "expires_at > pg_catalog.now()" in hidden and "pg_catalog.now()" not in shown
    assert hidden_params == (TENANT, "customer", "c-1", "active", 9) and shown_params == (TENANT, 9)


def test_correcting_is_one_transaction_archive_then_insert_linked_to_the_old_record(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    old = uuid4()
    db.script[pg._ARCHIVE_MEMORY] = [memory_row(id=old, status="archived", archived_at=STAMP)]
    db.script[pg._INSERT_MEMORY] = [memory_row(supersedes=old)]
    replacement = repo.replace_memory(principal(), old, new_memory(content="Open 8 to 6"))
    assert replacement is not None and replacement.supersedes == old
    archive, insert = db.statements()
    assert archive[0] == pg._ARCHIVE_MEMORY and archive[1] == ("superseded", TENANT, old)
    assert insert[0] == pg._INSERT_MEMORY and insert[1][12] == old  # supersedes
    assert db.begun == 1 and db.committed == 1  # both, or neither


def test_nothing_is_inserted_when_there_is_no_active_record_to_replace(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    db.script[pg._ARCHIVE_MEMORY] = []
    assert repo.replace_memory(principal(), uuid4(), new_memory()) is None
    assert [c[0] for c in db.statements()] == [pg._ARCHIVE_MEMORY]


def test_a_failed_replacement_is_not_committed(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    db.script[pg._ARCHIVE_MEMORY] = [memory_row(status="archived", archived_at=STAMP)]
    db.script[pg._INSERT_MEMORY] = error(IntegrityError, "23505")
    with pytest.raises(ConflictError):
        repo.replace_memory(principal(), uuid4(), new_memory())
    assert db.committed == 0  # the archive is rolled back with the failed insert


def test_archiving_only_touches_active_records_and_deleting_reports_a_row(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    assert repo.archive_memory(principal(), uuid4(), "archived") is None
    assert (
        "status = 'active'" in pg._ARCHIVE_MEMORY
        and "content" not in pg._ARCHIVE_MEMORY.split("WHERE")[0]
    )
    some = uuid4()
    db.script[pg._DELETE_MEMORY] = [(some,)]
    assert repo.delete_memory(principal(), some) is True
    db.script[pg._DELETE_MEMORY] = []
    assert repo.delete_memory(principal(), some) is False


def test_conflicts_pair_each_claim_with_its_established_fact(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    fact_row = memory_row()
    claim = memory_row(
        verification="unverified", source_kind="agent_inferred", conflicts_with=fact_row[0]
    )
    db.script["SELECT c."] = [(*claim, *fact_row)]
    [(claim_memory, established)] = repo.list_conflicts(
        principal(), MemoryCategory.BUSINESS, None, 5
    )
    assert claim_memory.conflicts_with == established.id
    [(sql, _)] = db.statements()
    assert "e.tenant_id = c.tenant_id" in sql and "e.status = 'active'" in sql


# ------------------------------------------------------------------ conversations and messages


def test_creating_a_conversation_stores_json_metadata_and_the_principal_as_author(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    row = conversation_row()
    db.script[pg._INSERT_CONVERSATION] = [row]
    db.script[pg._INSERT_EVENT] = [event_row(row[0], "conversation.created")]
    repo.create_conversation(
        principal(), ConversationCreate(subject_ref="cust-1", metadata={"channel": "chat"})
    )
    [(_, params), (event_sql, event_params)] = db.statements()  # the event: same transaction
    assert isinstance(params[5], Jsonb) and params[1] == TENANT and params[6] == USER
    assert event_sql == pg._INSERT_EVENT and event_params[:3] == (
        TENANT,
        row[0],
        "conversation.created",
    )
    assert db.begun == 1 and db.committed == 1


def test_a_message_gets_its_number_from_the_locked_conversation_row(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    cid = uuid4()
    db.script[pg._NEXT_SEQ] = [(7,)]
    db.script[pg._INSERT_MESSAGE] = [message_row(cid, 7, content="  keep\nas sent  ")]
    db.script[pg._INSERT_EVENT] = [event_row(cid, "message.added")]
    message = repo.add_message(
        principal(), cid, MessageCreate(role="customer", content="  keep\nas sent  ")
    )
    assert message is not None and message.seq == 7 and message.content == "  keep\nas sent  "
    first, second, third = db.statements()
    assert first[0] == pg._NEXT_SEQ and "message_count + 1" in first[0]
    assert third[0] == pg._INSERT_EVENT and third[1][2] == "message.added"  # same transaction
    assert second[1][2:7] == (
        cid,
        7,
        "customer",
        None,
        "  keep\nas sent  ",
    )  # the original text, unchanged
    assert db.begun == 1 and db.committed == 1


def test_a_message_for_an_unknown_conversation_inserts_nothing(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    db.script[pg._NEXT_SEQ] = []
    assert (
        repo.add_message(principal(), uuid4(), MessageCreate(role="customer", content="x")) is None
    )
    assert [c[0] for c in db.statements()] == [pg._NEXT_SEQ]
    db.script[pg._NEXT_SEQ] = [(1,)]
    db.script[pg._INSERT_MESSAGE] = error(IntegrityError, "23503")  # an agent of another tenant
    with pytest.raises(TenantNotFoundError):
        repo.add_message(
            principal(), uuid4(), MessageCreate(role="agent", content="x", agent_id=uuid4())
        )


def test_recent_messages_come_back_oldest_first_and_page_backwards(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    cid = uuid4()
    db.script["SELECT "] = [message_row(cid, 5), message_row(cid, 4)]  # newest first from SQL
    assert [m.seq for m in repo.recent_messages(principal(), cid, 2, 6)] == [4, 5]
    [(sql, params)] = db.statements()
    assert (
        "ORDER BY seq DESC LIMIT %s" in sql and "seq < %s" in sql and params == (TENANT, cid, 6, 2)
    )


def test_history_search_is_bound_to_one_subject_inside_the_tenant(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    here = uuid4()
    repo.search_messages(principal(), "cust-1", "peanut", 4, here)
    repo.search_messages(principal(), "cust-1", "peanut", 4, None)
    (with_exclude, p1), (without, p2) = db.statements()
    for sql in (with_exclude, without):
        assert "c.subject_ref = %s" in sql and "c.tenant_id = m.tenant_id" in sql
        assert "websearch_to_tsquery('simple', %s)" in sql and "m.tenant_id = %s" in sql
    assert p1 == ("peanut", TENANT, "cust-1", here, 4) and p2 == ("peanut", TENANT, "cust-1", 4)
    assert "m.conversation_id <> %s" in with_exclude and "<>" not in without


def test_deleting_a_conversation_is_one_delete_and_the_database_removes_its_messages(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    cid = uuid4()
    db.script[pg._LOCK_TO_DELETE] = [(1,)]
    db.script[pg._DELETE_CONVERSATION] = [(cid,)]
    assert repo.delete_conversation(principal(), cid) is True
    assert [c[0] for c in db.statements()] == [  # no per-message statement
        pg._LOCK_TO_DELETE,
        pg._UNFINISHED_TASK,
        pg._DELETE_CONVERSATION,
    ]


# ------------------------------------------------------------------ summaries


def test_a_summary_is_an_upsert_that_bumps_the_revision_and_keeps_its_sources(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    cid, ids = uuid4(), [uuid4(), uuid4()]
    db.script[pg._PUT_SUMMARY] = [(cid, TENANT, "s", ids, 2, USER, STAMP, STAMP)]
    summary = repo.put_summary(principal(), cid, SummaryCreate(content="s", source_message_ids=ids))
    assert summary is not None and summary.revision == 2 and summary.source_message_ids == ids
    [(sql, params)] = db.statements()
    assert "ON CONFLICT (conversation_id) DO UPDATE" in sql and "revision + 1" in sql
    assert params == (cid, TENANT, "s", ids, USER)


def test_citations_are_counted_inside_the_tenant_and_conversation(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    cid, ids = uuid4(), [uuid4(), uuid4()]
    db.script[pg._COUNT_MESSAGES] = [(2,)]
    assert repo.count_messages(principal(), cid, ids) == 2
    [(sql, params)] = db.statements()
    assert "tenant_id = %s AND conversation_id = %s AND id = ANY(%s)" in sql and params == (
        TENANT,
        cid,
        ids,
    )


# ------------------------------------------------------------------ fail closed


def test_rows_of_another_tenant_or_with_invalid_content_are_never_served(
    repo: pg.PostgresRepository, db: FakeDatabase
) -> None:
    some = uuid4()
    db.script[pg._GET_MEMORY] = [memory_row(OTHER_TENANT)]  # RLS never does this
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_memory(principal(), some)
    db.script[pg._GET_MEMORY] = [memory_row(category="weird")]  # not a valid memory
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_memory(principal(), some)
    db.script[pg._GET_MEMORY] = [memory_row(), memory_row()]  # two rows for one id
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_memory(principal(), some)
    db.script[pg._GET_CONVERSATION] = [conversation_row(tenant=OTHER_TENANT)]
    with pytest.raises(InfrastructureUnavailableError):
        repo.get_conversation(principal(), some)


@pytest.mark.parametrize(
    ("sqlstate", "reason"),
    [("08006", InfrastructureReason.DATABASE), ("42501", InfrastructureReason.PRINCIPAL_REJECTED)],
)
def test_driver_failures_are_a_generic_503_and_nothing_is_committed(
    repo: pg.PostgresRepository, db: FakeDatabase, sqlstate: str, reason: InfrastructureReason
) -> None:
    db.script[pg._GET_MEMORY] = error(OperationalError, sqlstate)
    with pytest.raises(InfrastructureUnavailableError) as caught:
        repo.get_memory(principal(), uuid4())
    assert caught.value.reason is reason and "hunter2" not in str(caught.value)
    assert caught.value.__cause__ is None and db.committed == 0
