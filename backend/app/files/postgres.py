# ruff: noqa: S608, E501 - every interpolation is a module constant
"""PostgreSQL file repository as ``nexoro_app`` (migration ``fl1_0001``): one short transaction per
call under the signed tenant context, so RLS isolates the tenant exactly as for every other table."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.files.models import Extraction, FileRecord, NewFile, Page
from app.memory.models import Message
from app.memory.postgres import Row, _build, _corrupt, _one, _rows
from app.skills.errors import ConflictError

_ACTIVE_REF = (
    "EXISTS (SELECT 1 FROM nexoro.tasks t WHERE t.tenant_id = f.tenant_id AND t.status NOT IN "
    "('completed', 'failed', 'cancelled') AND (t.id = f.task_id OR t.input -> 'documents' -> 'files' @> %s))"
)
_COLUMNS = (
    "id, tenant_id, conversation_id, message_id, task_id, created_by, direction, original_filename, "
    "storage_key, mime_type, size_bytes, sha256, status, error_code, created_at, updated_at"
).split(", ")
FILE = ", ".join(_COLUMNS)
_EXT_COLUMNS = (
    "file_id, tenant_id, status, page_count, char_count, pages, metadata, error_code, extractor"
).split(", ")
EXT = ", ".join(_EXT_COLUMNS)
STALE_SECONDS = (
    120  # a file stuck in validating/processing this long is taken again (a worker died)
)


def _file(row: Row, tenant: UUID) -> FileRecord:
    return _build(FileRecord, _COLUMNS, row, tenant)


def _extraction(row: Row, tenant: UUID) -> Extraction:
    data = dict(zip(_EXT_COLUMNS, row, strict=True))
    data["pages"] = [Page(**p) for p in data["pages"]]
    return _build(Extraction, _EXT_COLUMNS, [data[c] for c in _EXT_COLUMNS], tenant)


class PostgresFileRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work)

    def insert(self, principal: TenantPrincipal, new: NewFile) -> FileRecord:
        tenant = principal.tenant.tenant_id
        sql = (
            "INSERT INTO nexoro.files (id, tenant_id, conversation_id, task_id, created_by, direction, "
            "original_filename, storage_key, mime_type, size_bytes, sha256, status) "
            f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {FILE}"
        )
        params = (
            new.id, tenant, new.conversation_id, new.task_id, principal.user_id, new.direction,
            new.original_filename, new.storage_key, new.mime_type, new.size_bytes, new.sha256,
            new.status,
        )  # fmt: skip

        def work(c: Connection) -> FileRecord:
            row = _one(_rows(c, sql, params))
            if row is None:
                raise _corrupt()
            return _file(row, tenant)

        stored: FileRecord = self._run(principal, work)
        return stored

    def get(self, principal: TenantPrincipal, file_id: UUID) -> FileRecord | None:
        tenant = principal.tenant.tenant_id
        sql = f"SELECT {FILE} FROM nexoro.files WHERE tenant_id = %s AND id = %s"
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, (tenant, file_id)))
        row = _one(rows)
        return _file(row, tenant) if row else None

    def get_many(self, principal: TenantPrincipal, ids: Sequence[UUID]) -> list[FileRecord]:
        tenant = principal.tenant.tenant_id
        sql = f"SELECT {FILE} FROM nexoro.files WHERE tenant_id = %s AND id = ANY(%s) ORDER BY created_at, id"
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, (tenant, list(ids))))
        return [_file(r, tenant) for r in rows]

    def for_conversation(
        self, principal: TenantPrincipal, conversation_id: UUID, limit: int = 500
    ) -> list[FileRecord]:
        tenant = principal.tenant.tenant_id
        sql = (
            f"SELECT {FILE} FROM nexoro.files WHERE tenant_id = %s AND conversation_id = %s "
            "ORDER BY created_at, id LIMIT %s"
        )
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, sql, (tenant, conversation_id, limit))
        )
        return [_file(r, tenant) for r in rows]

    def for_task(self, principal: TenantPrincipal, task_id: UUID) -> list[FileRecord]:
        tenant = principal.tenant.tenant_id
        sql = (
            f"SELECT {FILE} FROM nexoro.files WHERE tenant_id = %s AND task_id = %s "
            "AND direction = 'generated' ORDER BY created_at, id"
        )
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, (tenant, task_id)))
        return [_file(r, tenant) for r in rows]

    def claim_pending(self, principal: TenantPrincipal, limit: int) -> list[FileRecord]:
        """Take uploaded files for processing (SKIP LOCKED: two workers never share one), plus files a dead
        worker left half-way. Each is now ``validating``."""
        tenant = principal.tenant.tenant_id
        sql = (
            "UPDATE nexoro.files SET status = 'validating', updated_at = pg_catalog.now() WHERE id IN ("
            "SELECT id FROM nexoro.files WHERE tenant_id = %s AND direction = 'inbound' AND ("
            "status = 'uploaded' OR (status IN ('validating', 'processing') "
            "AND updated_at < pg_catalog.now() - pg_catalog.make_interval(secs => %s))) "
            "ORDER BY created_at LIMIT %s FOR UPDATE SKIP LOCKED) "
            f"RETURNING {FILE}"
        )
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, sql, (tenant, STALE_SECONDS, limit))
        )
        return [_file(r, tenant) for r in rows]

    def set_status(
        self,
        principal: TenantPrincipal,
        file_id: UUID,
        status: str,
        error_code: str | None = None,
    ) -> None:
        sql = (
            "UPDATE nexoro.files SET status = %s, error_code = %s, updated_at = pg_catalog.now() "
            "WHERE tenant_id = %s AND id = %s AND (status <> 'removed' OR %s = 'removed')"
        )  # a slow worker finishing late can never bring a removed file back
        tenant = principal.tenant.tenant_id
        self._run(
            principal,
            lambda c: c.exec_driver_sql(sql, (status, error_code, tenant, file_id, status)),
        )

    def bind_generated(self, principal: TenantPrincipal, task_id: UUID, message_id: UUID) -> None:
        tenant = principal.tenant.tenant_id
        sql = (
            "UPDATE nexoro.files SET message_id = %s, updated_at = pg_catalog.now() "
            "WHERE tenant_id = %s AND task_id = %s AND direction = 'generated' AND message_id IS NULL"
        )
        self._run(principal, lambda c: c.exec_driver_sql(sql, (message_id, tenant, task_id)))

    # ------------------------------------------------------------------ removal

    def mark_removed(self, principal: TenantPrincipal, file_id: UUID) -> FileRecord | None:
        """Tombstone the file unless it is still in use. One statement, so a task that starts using the
        file at this moment cannot be missed: None means "not removable now"."""
        tenant = principal.tenant.tenant_id
        sql = (
            "UPDATE nexoro.files f SET status = 'removed', error_code = NULL, updated_at = pg_catalog.now() "
            "WHERE f.tenant_id = %s AND f.id = %s AND f.status IN ('ready', 'partial', 'failed', 'unsupported') "
            f"AND NOT {_ACTIVE_REF} RETURNING {', '.join('f.' + c for c in _COLUMNS)}"
        )
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, sql, (tenant, file_id, Jsonb(str(file_id))))
        )
        row = _one(rows)
        return _file(row, tenant) if row else None

    def purge_extraction(self, principal: TenantPrincipal, file_id: UUID) -> None:
        tenant = principal.tenant.tenant_id
        sql = (
            "UPDATE nexoro.file_extractions SET pages = '[]', page_count = 0, char_count = 0, "
            "metadata = '{\"purged\": true}', updated_at = pg_catalog.now() WHERE tenant_id = %s AND file_id = %s"
        )
        self._run(principal, lambda c: c.exec_driver_sql(sql, (tenant, file_id)))

    def put_extraction(self, principal: TenantPrincipal, extraction: Extraction) -> None:
        tenant = principal.tenant.tenant_id
        pages = Jsonb([p.model_dump() for p in extraction.pages])
        meta = Jsonb(extraction.metadata)
        sql = (
            "INSERT INTO nexoro.file_extractions (file_id, tenant_id, status, page_count, char_count, "
            "pages, metadata, error_code, extractor) SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s "
            "WHERE EXISTS (SELECT 1 FROM nexoro.files WHERE tenant_id = %s AND id = %s AND status <> 'removed') "
            "ON CONFLICT (file_id) DO UPDATE SET status = EXCLUDED.status, page_count = EXCLUDED.page_count, "
            "char_count = EXCLUDED.char_count, pages = EXCLUDED.pages, metadata = EXCLUDED.metadata, "
            "error_code = EXCLUDED.error_code, extractor = EXCLUDED.extractor, updated_at = pg_catalog.now()"
        )
        params = (
            extraction.file_id, tenant, extraction.status, extraction.page_count,
            extraction.char_count, pages, meta, extraction.error_code, extraction.extractor,
            tenant, extraction.file_id,
        )  # fmt: skip
        self._run(principal, lambda c: c.exec_driver_sql(sql, params))

    def get_extraction(self, principal: TenantPrincipal, file_id: UUID) -> Extraction | None:
        tenant = principal.tenant.tenant_id
        sql = f"SELECT {EXT} FROM nexoro.file_extractions WHERE tenant_id = %s AND file_id = %s"
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, (tenant, file_id)))
        row = _one(rows)
        return _extraction(row, tenant) if row else None


def keys_of_conversation(connection: Connection, tenant: UUID, conversation_id: UUID) -> list[str]:
    sql = "SELECT storage_key FROM nexoro.files WHERE tenant_id = %s AND conversation_id = %s"
    return [r[0] for r in _rows(connection, sql, (tenant, conversation_id))]


def attach_in_transaction(
    connection: Connection,
    tenant: UUID,
    conversation_id: UUID,
    ids: Sequence[UUID],
    key: str | None,
    message: Message,
    created: bool,
) -> None:
    """Bind a message's attachments INSIDE the transaction that stores the message.

    ``MemoryRepository.add_message_ex`` calls this on its own connection while it holds the
    conversation row lock, so for one conversation the message and its files commit together or not at
    all, and two requests can never interleave between "check the files" and "bind them". Raising rolls
    the whole transaction back: a losing request leaves no message, no event, no binding (and, because
    the task is created only after this returns, no task).

    - a NEW message: every file must belong to this tenant (``TenantNotFoundError`` otherwise), be an
      inbound, ready file of this conversation and still unsent; any other state is a ``ConflictError``.
    - a REPLAY of an idempotency key: nothing is written, and the files must be exactly the ones the
      first request bound, otherwise it is a different request (``ConflictError``).
    """
    want = set(ids)
    if not created:
        bound = {
            r[0]
            for r in _rows(
                connection,
                "SELECT id FROM nexoro.files WHERE tenant_id = %s AND message_id = %s",
                (tenant, message.id),
            )
        }
        if bound != want:
            raise ConflictError  # the same key with other attachments is not a retry
        return
    if not want:
        return
    known = {
        r[0]
        for r in _rows(
            connection,
            "SELECT id FROM nexoro.files WHERE tenant_id = %s AND id = ANY(%s)",
            (tenant, list(want)),
        )
    }
    if known != want:
        raise TenantNotFoundError  # another tenant's file is the same answer as a missing one
    bound_now = connection.exec_driver_sql(
        "UPDATE nexoro.files SET message_id = %s, request_key = %s, updated_at = pg_catalog.now() "
        "WHERE tenant_id = %s AND conversation_id = %s AND id = ANY(%s) AND direction = 'inbound' "
        "AND status IN ('ready', 'partial') AND message_id IS NULL",
        (message.id, key, tenant, conversation_id, list(want)),
    ).rowcount
    if bound_now != len(want):
        raise ConflictError  # not ready, removed, another conversation's, or already sent
