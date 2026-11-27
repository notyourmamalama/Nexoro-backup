# ruff: noqa: E501, S608
"""Migration kn1_0001 and the PostgreSQL knowledge repository (offline: SQL text and a scripted fake
database). No live evidence; nothing is applied."""

import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb
from sqlalchemy.exc import IntegrityError

from app.db.names import APP_ROLE
from app.db.principal_context import ContextKey
from app.db.tenant_context import TenantContextSigner
from app.evaluation.sql import REVISION as EV1
from app.knowledge import postgres as pg
from app.knowledge import sql
from app.knowledge.models import Evidence, ProposalStatus
from app.knowledge.repository import NewProposal, NewSource
from app.knowledge.text import RawSection
from app.memory.models import MemoryCategory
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

BACKEND_DIR = Path(__file__).resolve().parent.parent
UP = "\n".join(s.sql for s in sql.upgrade_statements())
DOWN = "\n".join(s.sql for s in sql.downgrade_statements())
CONTEXT = "tenant_id = (SELECT nexoro_sec.current_tenant_id())"
BARE = re.sub(r"CONSTRAINT \w+ ", "", UP)  # rules without their names
TABLES = (sql.SOURCES, sql.BLOBS, sql.SECTIONS, sql.PROPOSALS)
HASH = "a" * 64


def test_every_table_is_forced_rls_tenant_isolated_and_exactly_granted() -> None:
    for table in TABLES:
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP, table
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP, table
        assert f"REVOKE ALL ON TABLE {table} FROM PUBLIC, anon, authenticated, service_role" in UP
        granted = re.findall(
            rf"GRANT (\w+)(?: \(([^)]*)\))? ON TABLE {re.escape(table)} TO (\w+)", UP
        )
        assert {g[2] for g in granted} == {APP_ROLE}
        assert [g[0] for g in granted] == list(sql.POLICIES[table][1]), (
            table
        )  # exactly the intended commands
        policies = re.findall(
            rf"CREATE POLICY (\w+) ON {re.escape(table)} AS PERMISSIVE FOR (\w+) TO (\w+) (.*)", UP
        )
        assert [p[1] for p in policies] == list(sql.POLICIES[table][1])
        assert all(p[2] == APP_ROLE and CONTEXT in p[3] for p in policies), table
    # only blobs and sections may ever be deleted (the purge on removal); sources and proposals never
    assert [t for t in TABLES if "DELETE" in sql.POLICIES[t][1]] == [sql.BLOBS, sql.SECTIONS]
    assert UP.count("kn1 invariant") >= len(TABLES)  # the boundary is asserted inside the migration


def test_columns_the_application_may_write_exclude_identity_and_decision_stamps() -> None:
    insert = {
        g[0]: g[1]
        for g in re.findall(rf"GRANT (INSERT) \(([^)]*)\) ON TABLE {re.escape(sql.PROPOSALS)}", UP)
    }
    columns = insert["INSERT"].split(", ")
    assert (
        "status" not in columns and "memory_id" not in columns and "decided_by" not in columns
    )  # a proposal is born pending
    update = re.search(rf"GRANT UPDATE \(([^)]*)\) ON TABLE {re.escape(sql.PROPOSALS)}", UP)
    assert update is not None and update.group(1).split(", ") == [
        "status",
        "memory_id",
        "decided_by",
        "decided_at",
    ]
    sources = re.search(rf"GRANT UPDATE \(([^)]*)\) ON TABLE {re.escape(sql.SOURCES)}", UP)
    assert sources is not None and not {
        "id",
        "tenant_id",
        "created_by",
        "created_at",
    } & set(sources.group(1).split(", "))


def test_the_rules_bounds_and_tenant_keys_are_database_constraints() -> None:
    for rule in (
        "CHECK (status IN ('ready', 'failed', 'removed'))",
        "CHECK (size_bytes BETWEEN 0 AND 5000000)",
        "sha256 ~ '^[0-9a-f]{64}$'",
        "CHECK ((status = 'removed') = (removed_at IS NOT NULL))",
        "CHECK ((status = 'failed') = (error_code IS NOT NULL))",
        "CREATE UNIQUE INDEX ksources_content_once ON nexoro.knowledge_sources (tenant_id, sha256) WHERE status = 'ready'",
        "CHECK (pg_catalog.octet_length(content) BETWEEN 1 AND 5000000)",
        "CHECK (pg_catalog.char_length(text) BETWEEN 1 AND 2000)",
        "CONSTRAINT ksections_order_key UNIQUE (source_id, seq)",
        "USING gin (text_tsv)",
        "to_tsvector('simple'",
        "CHECK (status IN ('pending', 'approved', 'rejected', 'superseded'))",
        "CHECK ((status = 'approved') = (memory_id IS NOT NULL))",
        "CHECK ((status IN ('approved', 'rejected')) = (decided_by IS NOT NULL))",
        "CHECK ((category = 'business') = (subject_ref IS NULL))",
        "CHECK (confidence BETWEEN 0 AND 100)",
        "FOREIGN KEY (source_id, tenant_id) REFERENCES nexoro.knowledge_sources (id, tenant_id)",
        "FOREIGN KEY (memory_id, tenant_id) REFERENCES nexoro.memories (id, tenant_id)",
    ):
        assert rule in BARE or rule in UP, rule
    assert "ON DELETE CASCADE" not in UP  # nothing is silently dropped with its parent
    assert (
        "pgvector" not in UP.lower() and "CREATE EXTENSION" not in UP
    )  # no extension is installed


def test_the_temporary_grants_are_revoked_the_revision_follows_ev1_and_rollback_refuses_data() -> (
    None
):
    for text in (
        "GRANT USAGE ON SCHEMA nexoro_sec TO nexoro_owner",
        "REVOKE USAGE ON SCHEMA nexoro_sec FROM nexoro_owner",
        "GRANT EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() TO nexoro_owner",
        "REVOKE EXECUTE ON FUNCTION nexoro_sec.current_tenant_id() FROM nexoro_owner",
    ):
        assert UP.count(text) == 1, text
    assert sql.DOWN_REVISION == EV1 and sql.REVISION == "kn1_0001" and len(sql.REVISION) <= 32
    assert "CASCADE" not in DOWN and "RAISE EXCEPTION" in DOWN
    assert DOWN.index("DROP TABLE nexoro.knowledge_proposals") < DOWN.index(
        "DROP TABLE nexoro.knowledge_sources"
    )  # dependents first
    source = (BACKEND_DIR / "alembic" / "versions" / "kn1_0001_knowledge.py").read_text("utf-8")
    assert source.count("op.execute(") == 2 and "sa.text" not in source


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def repo(db: FakeDatabase) -> pg.PostgresKnowledgeRepository:
    signer = TenantContextSigner(ContextKey("k-1", SECRET), lambda: NOW)
    return pg.PostgresKnowledgeRepository(db, signer)  # type: ignore[arg-type]


def source_row(tenant: Any = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": uuid4(), "tenant_id": tenant, "title": "Handbook", "filename": "h.txt", "media_type": "text/plain",
        "size_bytes": 10, "sha256": HASH, "status": "ready", "error_code": None, "extraction_status": "none",
        "extraction_code": None, "version": 1, "section_count": 1, "created_by": USER, "created_at": STAMP,
        "updated_at": STAMP, "removed_at": None, **changes,
    }  # fmt: skip
    return tuple(values[c] for c in pg._SOURCE_COLUMNS)


def section_row(tenant: Any = TENANT, **changes: Any) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "id": uuid4(), "tenant_id": tenant, "source_id": uuid4(), "version": 1, "seq": 1, "heading": None,
        "text": "Hours: 9 to 5", "char_count": 13, **changes,
    }  # fmt: skip
    return tuple(values[c] for c in pg._SECTION_COLUMNS)


def proposal_row(tenant: Any = TENANT, **changes: Any) -> tuple[Any, ...]:
    sid = uuid4()
    values: dict[str, Any] = {
        "id": uuid4(), "tenant_id": tenant, "source_id": uuid4(), "source_version": 1, "category": "business",
        "subject_ref": None, "fact_key": "hours", "content": "Hours: 9 to 5",
        "evidence": {"section_id": str(sid), "quote": "Hours: 9 to 5", "start": 0, "end": 13},
        "confidence": 80, "extractor": "rules.v1", "status": "pending", "conflicts": [], "memory_id": None,
        "decided_by": None, "decided_at": None, "created_at": STAMP, **changes,
    }  # fmt: skip
    return tuple(values[c] for c in pg._PROPOSAL_COLUMNS)


NEW = NewSource(
    title="Handbook", filename="h.txt", media_type="text/plain", size_bytes=10, sha256=HASH
)


def test_ingesting_stores_source_blob_and_sections_in_one_transaction_for_the_callers_tenant(
    repo: pg.PostgresKnowledgeRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT_SOURCE] = [source_row(section_count=2)]
    stored = repo.insert_source(
        principal(), NEW, b"original bytes", [RawSection(None, "one"), RawSection("H", "two")], None
    )
    assert stored.tenant_id == TENANT and db.begun == 1 and db.committed == 1
    texts = [c[0] for c in db.statements()]
    assert texts == [pg._INSERT_SOURCE, pg._INSERT_BLOB, pg._INSERT_SECTION, pg._INSERT_SECTION]
    assert all(p[1] == TENANT for _, p in db.statements())  # every statement binds the tenant
    source_params = db.statements()[0][1]
    assert source_params[1] == TENANT and source_params[-1] == USER and source_params[7] == "ready"
    assert (
        db.statements()[1][1][2] == b"original bytes" and "%s" in pg._INSERT_BLOB
    )  # bound, never interpolated


def test_a_failed_source_stores_no_content_and_a_duplicate_hash_is_a_conflict(
    repo: pg.PostgresKnowledgeRepository, db: FakeDatabase
) -> None:
    db.script[pg._INSERT_SOURCE] = [
        source_row(status="failed", error_code="invalid_encoding", section_count=0)
    ]
    repo.insert_source(principal(), NEW, None, [], "invalid_encoding")
    assert [c[0] for c in db.statements()] == [pg._INSERT_SOURCE]
    assert db.statements()[0][1][7:9] == ("failed", "invalid_encoding")
    db.script[pg._INSERT_SOURCE] = error(
        IntegrityError, "23505"
    )  # the partial unique index: concurrent ingestion
    with pytest.raises(ConflictError):
        repo.insert_source(principal(), NEW, b"x", [RawSection(None, "x")], None)


def test_replace_is_optimistic_and_changes_blob_sections_and_proposals_together(
    repo: pg.PostgresKnowledgeRepository, db: FakeDatabase
) -> None:
    sid = uuid4()
    db.script[pg._REPLACE_SOURCE] = []  # the version moved
    assert repo.replace_content(principal(), sid, 1, NEW, b"new", [RawSection(None, "n")]) is None
    assert [c[0] for c in db.statements()] == [pg._REPLACE_SOURCE]
    assert "version = %s" in pg._REPLACE_SOURCE and "status = 'ready'" in pg._REPLACE_SOURCE
    db.calls.clear()
    db.script[pg._REPLACE_SOURCE] = [source_row(version=2)]
    done = repo.replace_content(principal(), sid, 1, NEW, b"new", [RawSection(None, "n")])
    assert done is not None and done.version == 2
    assert [c[0] for c in db.statements()] == [
        pg._REPLACE_SOURCE,
        pg._REPLACE_BLOB,
        pg._PURGE_SECTIONS,
        pg._INSERT_SECTION,
        pg._SUPERSEDE,
    ]
    assert all(TENANT in p for t, p in db.statements() if t in (pg._PURGE_SECTIONS, pg._SUPERSEDE))


def test_removal_purges_content_and_supersedes_in_one_transaction_and_repeats_are_no_ops(
    repo: pg.PostgresKnowledgeRepository, db: FakeDatabase
) -> None:
    sid = uuid4()
    db.script[pg._REMOVE_SOURCE] = [source_row(status="removed", removed_at=STAMP, section_count=0)]
    assert repo.remove_source(principal(), sid) is not None
    assert [c[0] for c in db.statements()] == [
        pg._REMOVE_SOURCE,
        pg._PURGE_BLOB,
        pg._PURGE_SECTIONS,
        pg._SUPERSEDE,
    ]
    assert db.begun == 1
    db.calls.clear()
    db.script[pg._REMOVE_SOURCE] = []
    assert repo.remove_source(principal(), sid) is None and [c[0] for c in db.statements()] == [
        pg._REMOVE_SOURCE
    ]


def test_search_binds_the_user_text_as_a_parameter_and_only_serves_ready_sources(
    repo: pg.PostgresKnowledgeRepository, db: FakeDatabase
) -> None:
    hostile = "x'); DROP TABLE nexoro.knowledge_sources; --"
    db.script[pg._SEARCH] = [(*section_row(), *source_row())]
    [(found, source)] = repo.search_sections(principal(), hostile, 5)
    assert found.tenant_id == TENANT and source.tenant_id == TENANT
    text, params = db.statements()[0]
    assert params == (hostile, TENANT, 5) and "DROP" not in text and "websearch_to_tsquery" in text
    assert "src.status = 'ready'" in text and "s.tenant_id = %s" in text
    assert (
        repo.search_sections(principal(), "   ", 5) == [] and len(db.statements()) == 1
    )  # blank: no query at all


def test_proposals_are_replaced_atomically_against_the_locked_source_version(
    repo: pg.PostgresKnowledgeRepository, db: FakeDatabase
) -> None:
    sid = uuid4()
    quote = Evidence(section_id=uuid4(), quote="Hours: 9 to 5", start=0, end=13)
    new = [
        NewProposal(
            MemoryCategory.BUSINESS, None, "hours", "Hours: 9 to 5", quote, 80, "rules.v1", []
        )
    ]
    db.script[pg._LOCK_SOURCE] = [("ready", 2)]  # the document moved on to version 2
    assert repo.replace_pending_proposals(principal(), sid, 1, new) is None
    assert [c[0] for c in db.statements()] == [pg._LOCK_SOURCE]  # nothing superseded or inserted
    db.calls.clear()
    db.script[pg._LOCK_SOURCE] = [("ready", 1)]
    db.script[pg._INSERT_PROPOSAL] = [proposal_row()]
    [stored] = repo.replace_pending_proposals(principal(), sid, 1, new) or []
    assert stored.status is ProposalStatus.PENDING and stored.tenant_id == TENANT
    assert [c[0] for c in db.statements()] == [pg._LOCK_SOURCE, pg._SUPERSEDE, pg._INSERT_PROPOSAL]
    params = db.statements()[2][1]
    assert params[1] == TENANT and isinstance(params[8], Jsonb) and isinstance(params[11], Jsonb)
    db.script[pg._LOCK_SOURCE] = [("removed", 1)]
    assert repo.replace_pending_proposals(principal(), sid, 1, new) is None


def test_a_decision_is_only_taken_once_and_records_who_decided(
    repo: pg.PostgresKnowledgeRepository, db: FakeDatabase
) -> None:
    pid, memory = uuid4(), uuid4()
    db.script[pg._DECIDE] = [
        proposal_row(status="approved", memory_id=memory, decided_by=USER, decided_at=STAMP)
    ]
    done = repo.decide_proposal(principal(), pid, ProposalStatus.APPROVED, memory)
    assert done is not None and done.memory_id == memory
    assert db.statements()[0][1] == ("approved", memory, USER, TENANT, pid)
    assert "status = 'pending'" in pg._DECIDE  # a decided proposal cannot be decided again
    db.script[pg._DECIDE] = []
    assert repo.decide_proposal(principal(), pid, ProposalStatus.REJECTED, None) is None


def test_reads_name_the_tenant_and_rows_of_another_tenant_are_never_served(
    repo: pg.PostgresKnowledgeRepository, db: FakeDatabase
) -> None:
    sid = uuid4()
    assert (
        repo.get_source(principal(), sid) is None and repo.find_by_hash(principal(), HASH) is None
    )
    assert (
        repo.get_content(principal(), sid) is None and repo.get_proposal(principal(), sid) is None
    )
    repo.list_sections(principal(), sid, limit=5, offset=0)
    repo.list_proposals(principal(), status=ProposalStatus.PENDING, source_id=sid, limit=5)
    for _, params in db.statements():
        assert TENANT in params[:2] or TENANT in params
    assert "src.status = 'ready'" in pg._GET_CONTENT  # a removed source's content is never served
    db.script[pg._GET_SOURCE] = [source_row(tenant=OTHER_TENANT)]
    with pytest.raises(Exception, match="service unavailable"):
        repo.get_source(principal(), sid)
