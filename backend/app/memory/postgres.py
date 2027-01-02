# ruff: noqa: S608 - every interpolation is a module constant or a fixed fragment, never input
"""PostgreSQL memory repository as ``nexoro_app`` (DECISIONS S3b, migration ``mem1_0001``).

Each call is ONE transaction under the signed tenant context (``app.db.tenant_tx``). Row-level
security isolates the tenant and every statement also names ``tenant_id``. The composite foreign
keys keep conversations, messages, agents and summaries inside one tenant whatever the application
does.

Search is PostgreSQL full text over the ``tsvector`` generated columns (``websearch_to_tsquery``
never raises on user text). Subject isolation is explicit in every query: a customer memory or a
message is only returned for the subject it belongs to, and there is no query without a subject for
them. SQL fragments are fixed text chosen by Python branches; every value is a bound parameter.
"""

from collections.abc import Callable, Sequence
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import ValidationError
from sqlalchemy.engine import Connection, Engine

from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.tenant_context import TenantContextSigner
from app.db.tenant_tx import run_in_tenant_transaction
from app.memory.models import (
    Conversation,
    ConversationCreate,
    ConversationEvent,
    ConversationEventType,
    Memory,
    MemoryCategory,
    MemoryStatus,
    Message,
    MessageCreate,
    MessageSource,
    Summary,
    SummaryCreate,
)
from app.memory.repository import ClaimFence, Cursor, NewMemory, StaleClaimError
from app.skills.errors import ConflictError

Row = Sequence[Any]

_MEMORY_COLUMNS = (
    "id, tenant_id, category, subject_ref, fact_key, content, source_kind, source_ref, "
    "verification, confidence, created_by, created_at, updated_at, expires_at, status, "
    "archived_at, archived_reason, supersedes, conflicts_with"
).split(", ")
_CONVERSATION_COLUMNS = (
    "id, tenant_id, agent_id, subject_ref, title, metadata, message_count, created_by, "
    "created_at, updated_at, last_message_at"
).split(", ")
_MESSAGE_COLUMNS = (
    "id, tenant_id, conversation_id, seq, role, agent_id, content, created_by, created_at, "
    "task_id, step_id"
).split(", ")
_EVENT_COLUMNS = (
    "seq, tenant_id, conversation_id, type, message_id, task_id, actor_id, data, created_at"
).split(", ")
_SUMMARY_COLUMNS = (
    "conversation_id, tenant_id, content, source_message_ids, revision, created_by, created_at, "
    "updated_at"
).split(", ")


def _cols(columns: list[str], alias: str | None = None) -> str:
    return ", ".join(f"{alias}.{c}" if alias else c for c in columns)


MEMORY, CONVERSATION, MESSAGE, SUMMARY = (
    _cols(_MEMORY_COLUMNS),
    _cols(_CONVERSATION_COLUMNS),
    _cols(_MESSAGE_COLUMNS),
    _cols(_SUMMARY_COLUMNS),
)
EVENT = _cols(_EVENT_COLUMNS)
_LIVE = "(expires_at IS NULL OR expires_at > pg_catalog.now())"
_LIVE_M = "(m.expires_at IS NULL OR m.expires_at > pg_catalog.now())"

_INSERT_MEMORY = (
    "INSERT INTO nexoro.memories (id, tenant_id, category, subject_ref, fact_key, content, "
    "source_kind, source_ref, verification, confidence, created_by, expires_at, supersedes, "
    f"conflicts_with) VALUES ({', '.join(['%s'] * 14)}) RETURNING {MEMORY}"
)
# The claim row is locked FOR SHARE until the transaction ends: a takeover or lease expiry (an
# UPDATE of that row) waits for the insert to commit, so the claim cannot change between check
# and write.
_FENCE_TASK = (
    "SELECT 1 FROM nexoro.tasks WHERE tenant_id = %s AND id = %s AND status = 'running' "
    "AND claimed_by = %s AND attempts = %s AND claim_expires_at > pg_catalog.now() FOR SHARE"
)
_GET_MEMORY = f"SELECT {MEMORY} FROM nexoro.memories WHERE tenant_id = %s AND id = %s"
_ARCHIVE_MEMORY = (
    "UPDATE nexoro.memories SET status = 'archived', archived_at = pg_catalog.now(), "
    "archived_reason = %s, updated_at = pg_catalog.now() "
    f"WHERE tenant_id = %s AND id = %s AND status = 'active' RETURNING {MEMORY}"
)
_DELETE_MEMORY = "DELETE FROM nexoro.memories WHERE tenant_id = %s AND id = %s RETURNING id"
_SEARCH_MEMORY = (
    "(pg_catalog.strpos(pg_catalog.lower(content), pg_catalog.lower(%s)) > 0 "
    "OR content_tsv @@ pg_catalog.websearch_to_tsquery('simple', %s))"
)

_INSERT_CONVERSATION = (
    "INSERT INTO nexoro.conversations (id, tenant_id, agent_id, subject_ref, title, metadata, "
    f"created_by) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING {CONVERSATION}"
)
_GET_CONVERSATION = (
    f"SELECT {CONVERSATION} FROM nexoro.conversations WHERE tenant_id = %s AND id = %s"
)
_SEARCH_CONVERSATION = (
    "(pg_catalog.strpos(pg_catalog.lower(title), pg_catalog.lower(%s)) > 0 OR id IN ("
    "SELECT m.conversation_id FROM nexoro.messages AS m WHERE m.tenant_id = %s "
    "AND m.content_tsv @@ pg_catalog.websearch_to_tsquery('simple', %s)))"
)
_RENAME_CONVERSATION = (
    "UPDATE nexoro.conversations SET title = %s WHERE tenant_id = %s AND id = %s "
    f"AND (title IS NULL OR NOT %s) RETURNING {CONVERSATION}"
)
# FOR UPDATE: a message, file or task that names the chat waits until the delete is decided.
_LOCK_TO_DELETE = "SELECT 1 FROM nexoro.conversations WHERE tenant_id = %s AND id = %s FOR UPDATE"
# The chat's own tasks and every part handed on: a part has no chat of its own, and its parent may
# have ended already while the final answer waits for it.
_UNFINISHED_TASK = (
    "WITH RECURSIVE work AS ("
    "SELECT id, tenant_id, status FROM nexoro.tasks WHERE tenant_id = %s AND conversation_id = %s "
    "UNION SELECT t.id, t.tenant_id, t.status FROM nexoro.tasks AS t "
    "JOIN work ON t.parent_task_id = work.id AND t.tenant_id = work.tenant_id) "
    "SELECT 1 FROM work WHERE status NOT IN ('completed', 'failed', 'cancelled') LIMIT 1"
)
_DELETE_CONVERSATION = (
    "DELETE FROM nexoro.conversations WHERE tenant_id = %s AND id = %s RETURNING id"
)
_NEXT_SEQ = (
    "UPDATE nexoro.conversations SET message_count = message_count + 1, "
    "last_message_at = pg_catalog.now(), updated_at = pg_catalog.now() "
    "WHERE tenant_id = %s AND id = %s RETURNING message_count"
)
_INSERT_MESSAGE = (
    "INSERT INTO nexoro.messages (id, tenant_id, conversation_id, seq, role, agent_id, content, "
    "created_by, task_id, step_id, idempotency_key) "
    f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {MESSAGE}"
)
# Serializes every add to one conversation (so a duplicate key is seen, not raced) without
# conflicting with the foreign-key locks other tables take on the row.
_LOCK_CONVERSATION = (
    "SELECT 1 FROM nexoro.conversations WHERE tenant_id = %s AND id = %s FOR NO KEY UPDATE"
)
_MESSAGE_BY_KEY = (
    f"SELECT {MESSAGE} FROM nexoro.messages "
    "WHERE tenant_id = %s AND conversation_id = %s AND idempotency_key = %s"
)
_INSERT_EVENT = (
    "INSERT INTO nexoro.conversation_events (tenant_id, conversation_id, type, message_id, "
    f"task_id, actor_id, data) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING {EVENT}"
)
# No row: the conversation is not in the tenant, OR the dedupe key was already used (then the
# existing event is read back). The event is selected FROM the conversation row.
_APPEND_EVENT = (
    "INSERT INTO nexoro.conversation_events (tenant_id, conversation_id, type, message_id, "
    "task_id, actor_id, data, dedupe_key) SELECT c.tenant_id, c.id, %s, %s, %s, %s, %s, %s "
    "FROM nexoro.conversations AS c WHERE c.tenant_id = %s AND c.id = %s "
    "ON CONFLICT (conversation_id, dedupe_key) WHERE dedupe_key IS NOT NULL DO NOTHING "
    f"RETURNING {EVENT}"
)
_EVENT_BY_KEY = (
    f"SELECT {EVENT} FROM nexoro.conversation_events "
    "WHERE tenant_id = %s AND conversation_id = %s AND dedupe_key = %s"
)
# Gap-safe cursor. ``seq`` is an identity, so a transaction that commits late becomes visible AFTER
# a higher seq and an ``after_seq`` reader would skip it. ``txid`` is the writing transaction: only
# events whose transaction is older than every transaction still open are served, so a reader never
# passes an in-flight event. Tradeoff: a long open transaction anywhere in the database delays
# event visibility until it ends (an idle-in-transaction timeout bounds it).
_VISIBLE = "txid < pg_catalog.pg_snapshot_xmin(pg_catalog.pg_current_snapshot())"
_COUNT_MESSAGES = (
    "SELECT pg_catalog.count(*) FROM nexoro.messages "
    "WHERE tenant_id = %s AND conversation_id = %s AND id = ANY(%s)"
)
_PUT_SUMMARY = (
    "INSERT INTO nexoro.conversation_summaries (conversation_id, tenant_id, content, "
    "source_message_ids, created_by) VALUES (%s, %s, %s, %s, %s) "
    "ON CONFLICT (conversation_id) DO UPDATE SET content = EXCLUDED.content, "
    "source_message_ids = EXCLUDED.source_message_ids, created_by = EXCLUDED.created_by, "
    "revision = nexoro.conversation_summaries.revision + 1, updated_at = pg_catalog.now() "
    f"RETURNING {SUMMARY}"
)
_GET_SUMMARY = (
    f"SELECT {SUMMARY} FROM nexoro.conversation_summaries "
    "WHERE tenant_id = %s AND conversation_id = %s"
)

_UNIQUE_VIOLATION = "23505"
_FOREIGN_KEY_VIOLATION = "23503"
_KNOWN = {
    _UNIQUE_VIOLATION: ConflictError,  # a second ACTIVE VERIFIED fact for the same key
    _FOREIGN_KEY_VIOLATION: TenantNotFoundError,  # no such agent or conversation in this tenant
}


def _corrupt() -> InfrastructureUnavailableError:
    return InfrastructureUnavailableError(InfrastructureReason.DATABASE)


def _rows(connection: Connection, sql: str, params: tuple[Any, ...]) -> list[Row]:
    return [tuple(r) for r in connection.exec_driver_sql(sql, params).all()]


def _build[T](model: type[T], columns: list[str], row: Row, tenant_id: UUID) -> T:
    """A model from a row; a row of another tenant or invalid stored data is never served."""
    try:
        item = model(**dict(zip(columns, row, strict=True)))
    except ValidationError:
        raise _corrupt() from None
    if item.tenant_id != tenant_id:  # type: ignore[attr-defined]  # RLS never returns this
        raise _corrupt()
    return item


def _memory(row: Row, tenant: UUID) -> Memory:
    return _build(Memory, _MEMORY_COLUMNS, row, tenant)


def _one[T](rows: list[T]) -> T | None:
    if len(rows) > 1:
        raise _corrupt()
    return rows[0] if rows else None


def _subject(alias: str, subject_ref: str | None) -> tuple[str, tuple[Any, ...]]:
    column = f"{alias}.subject_ref" if alias else "subject_ref"
    return (f"{column} IS NULL", ()) if subject_ref is None else (f"{column} = %s", (subject_ref,))


def _hold(connection: Connection, tenant: UUID, fence: ClaimFence | None) -> None:
    """With a fence, the claim must still be the task's live one, checked in THIS transaction with
    the task row locked FOR SHARE: nothing is written otherwise."""
    if fence is not None and not _rows(
        connection, _FENCE_TASK, (tenant, fence.task_id, fence.worker, fence.attempt)
    ):
        raise StaleClaimError


def _insert_event(
    connection: Connection,
    principal: TenantPrincipal,
    conversation_id: UUID,
    type: ConversationEventType,  # noqa: A002
    message_id: UUID | None,
    task_id: UUID | None,
    data: dict[str, Any] | None = None,
) -> ConversationEvent:
    tenant = principal.tenant.tenant_id
    params = (
        tenant,
        conversation_id,
        type.value,
        message_id,
        task_id,
        principal.user_id,
        Jsonb(data or {}),
    )
    stored = _one(_rows(connection, _INSERT_EVENT, params))
    if stored is None:
        raise _corrupt()
    return _build(ConversationEvent, _EVENT_COLUMNS, stored, tenant)


def _memory_params(tenant: UUID, created_by: UUID, new: NewMemory) -> tuple[Any, ...]:
    return (
        uuid4(),
        tenant,
        new.category.value,
        new.subject_ref,
        new.fact_key,
        new.content,
        str(new.source_kind),
        new.source_ref,
        new.verification.value,
        new.confidence,
        created_by,
        new.expires_at,
        new.supersedes,
        new.conflicts_with,
    )


class PostgresRepository:
    def __init__(self, engine: Engine, signer: TenantContextSigner) -> None:
        self._engine = engine
        self._signer = signer

    def _run(self, principal: TenantPrincipal, work: Any, known: Any = _KNOWN) -> Any:
        return run_in_tenant_transaction(self._engine, self._signer, principal, work, known)

    # ------------------------------------------------------------------ memories

    def insert_memory(self, principal: TenantPrincipal, new: NewMemory) -> Memory:
        tenant = principal.tenant.tenant_id
        params = _memory_params(tenant, principal.user_id, new)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _INSERT_MEMORY, params))
        stored = _one(rows)
        if stored is None:
            raise _corrupt()
        return _memory(stored, tenant)

    def insert_memory_fenced(
        self, principal: TenantPrincipal, new: NewMemory, fence: ClaimFence
    ) -> Memory | None:
        tenant = principal.tenant.tenant_id
        params = _memory_params(tenant, principal.user_id, new)

        def work(c: Connection) -> Memory | None:
            if not _rows(c, _FENCE_TASK, (tenant, fence.task_id, fence.worker, fence.attempt)):
                return None  # not the live claim: nothing is written
            stored = _one(_rows(c, _INSERT_MEMORY, params))
            if stored is None:
                raise _corrupt()
            return _memory(stored, tenant)

        result: Memory | None = self._run(principal, work)
        return result

    def active_by_key(
        self,
        principal: TenantPrincipal,
        category: MemoryCategory,
        subject_ref: str | None,
        fact_key: str,
    ) -> list[Memory]:
        tenant = principal.tenant.tenant_id
        subject_sql, subject_params = _subject("", subject_ref)
        sql = (
            f"SELECT {MEMORY} FROM nexoro.memories WHERE tenant_id = %s AND category = %s "
            f"AND status = 'active' AND fact_key = %s AND {subject_sql}"
        )
        params = (tenant, category.value, fact_key, *subject_params)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, params))
        return [_memory(r, tenant) for r in rows]

    def get_memory(self, principal: TenantPrincipal, memory_id: UUID) -> Memory | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _GET_MEMORY, (tenant, memory_id)))
        found = _one(rows)
        return _memory(found, tenant) if found else None

    def list_memories(
        self,
        principal: TenantPrincipal,
        *,
        category: MemoryCategory | None,
        subject_ref: str | None,
        status: MemoryStatus | None,
        include_expired: bool,
        limit: int,
        document: UUID | None = None,
        search: str = "",
        before: Cursor | None = None,
    ) -> list[Memory]:
        tenant = principal.tenant.tenant_id
        where: list[str] = ["tenant_id = %s"]
        params: list[Any] = [tenant]
        if category is not None:
            where.append("category = %s")
            params.append(category.value)
        if subject_ref is not None:
            where.append("subject_ref = %s")
            params.append(subject_ref)
        if status is not None:
            where.append("status = %s")
            params.append(status.value)
        if not include_expired:
            where.append(f"(status = 'archived' OR {_LIVE})")  # expiry only hides ACTIVE records
        if document is not None:
            where.append("source_ref LIKE %s")
            params.append(f"knowledge:{document}:v%")
        if search:
            where.append(_SEARCH_MEMORY)
            params += [search, search]
        if before is not None:
            where.append("(created_at, id) < (%s, %s)")
            params += before
        sql = (
            f"SELECT {MEMORY} FROM nexoro.memories WHERE {' AND '.join(where)} "
            "ORDER BY created_at DESC, id DESC LIMIT %s"
        )
        args = (*params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_memory(r, tenant) for r in rows]

    def search_memories(
        self,
        principal: TenantPrincipal,
        category: MemoryCategory,
        subject_ref: str | None,
        query: str | None,
        limit: int,
    ) -> list[Memory]:
        tenant = principal.tenant.tenant_id
        subject_sql, subject_params = _subject("m", subject_ref)
        scope = (
            "m.tenant_id = %s AND m.category = %s AND m.status = 'active' "
            f"AND {_LIVE_M} AND m.conflicts_with IS NULL AND {subject_sql}"
        )
        scope_params = (tenant, category.value, *subject_params)
        if query is None:
            sql = (
                f"SELECT {_cols(_MEMORY_COLUMNS, 'm')} FROM nexoro.memories AS m WHERE {scope} "
                "ORDER BY (m.verification = 'verified') DESC, m.created_at DESC LIMIT %s"
            )
            args: tuple[Any, ...] = (*scope_params, limit)
        else:
            sql = (
                f"SELECT {_cols(_MEMORY_COLUMNS, 'm')} FROM nexoro.memories AS m, "
                "pg_catalog.websearch_to_tsquery('simple', %s) AS q "
                f"WHERE {scope} AND m.content_tsv @@ q "
                "ORDER BY (m.verification = 'verified') DESC, "
                "pg_catalog.ts_rank(m.content_tsv, q) DESC, m.created_at DESC LIMIT %s"
            )
            args = (query, *scope_params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_memory(r, tenant) for r in rows]

    def list_conflicts(
        self,
        principal: TenantPrincipal,
        category: MemoryCategory,
        subject_ref: str | None,
        limit: int,
    ) -> list[tuple[Memory, Memory]]:
        tenant = principal.tenant.tenant_id
        subject_sql, subject_params = _subject("c", subject_ref)
        width = len(_MEMORY_COLUMNS)
        sql = (
            f"SELECT {_cols(_MEMORY_COLUMNS, 'c')}, {_cols(_MEMORY_COLUMNS, 'e')} "
            "FROM nexoro.memories AS c JOIN nexoro.memories AS e "
            "ON e.id = c.conflicts_with AND e.tenant_id = c.tenant_id "
            "WHERE c.tenant_id = %s AND c.category = %s AND c.status = 'active' "
            "AND e.status = 'active' AND (c.expires_at IS NULL OR c.expires_at > pg_catalog.now()) "
            f"AND {subject_sql} ORDER BY c.created_at DESC, c.id DESC LIMIT %s"
        )
        args = (tenant, category.value, *subject_params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [(_memory(r[:width], tenant), _memory(r[width:], tenant)) for r in rows]

    def archive_memory(
        self, principal: TenantPrincipal, memory_id: UUID, reason: str
    ) -> Memory | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _ARCHIVE_MEMORY, (reason, tenant, memory_id))
        )
        found = _one(rows)
        return _memory(found, tenant) if found else None

    def replace_memory(
        self, principal: TenantPrincipal, old_id: UUID, new: NewMemory
    ) -> Memory | None:
        tenant = principal.tenant.tenant_id
        replacement = new.model_copy(update={"supersedes": old_id})
        params = _memory_params(tenant, principal.user_id, replacement)

        def work(connection: Connection) -> Memory | None:
            archived = _rows(connection, _ARCHIVE_MEMORY, ("superseded", tenant, old_id))
            if not archived:
                return None
            stored = _one(
                _rows(connection, _INSERT_MEMORY, params)
            )  # one transaction: both or none
            if stored is None:
                raise _corrupt()
            return _memory(stored, tenant)

        result: Memory | None = self._run(principal, work)
        return result

    def delete_memory(self, principal: TenantPrincipal, memory_id: UUID) -> bool:
        tenant = principal.tenant.tenant_id
        try:
            rows: list[Row] = self._run(
                principal, lambda c: _rows(c, _DELETE_MEMORY, (tenant, memory_id))
            )
        except TenantNotFoundError:  # a reference, here TO the note: a confirmed document fact
            raise ConflictError from None
        return _one(rows) is not None

    # ------------------------------------------------------------------ conversations

    def create_conversation(
        self, principal: TenantPrincipal, data: ConversationCreate
    ) -> Conversation:
        tenant = principal.tenant.tenant_id
        params = (
            uuid4(),
            tenant,
            data.agent_id,
            data.subject_ref,
            data.title,
            Jsonb(data.metadata),
            principal.user_id,
        )

        def work(connection: Connection) -> Conversation:
            stored = _one(_rows(connection, _INSERT_CONVERSATION, params))
            if stored is None:
                raise _corrupt()
            conversation = _build(Conversation, _CONVERSATION_COLUMNS, stored, tenant)
            _insert_event(
                connection, principal, conversation.id, ConversationEventType.CREATED, None, None
            )
            return conversation

        result: Conversation = self._run(principal, work)
        return result

    def get_conversation(
        self, principal: TenantPrincipal, conversation_id: UUID
    ) -> Conversation | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _GET_CONVERSATION, (tenant, conversation_id))
        )
        found = _one(rows)
        return _build(Conversation, _CONVERSATION_COLUMNS, found, tenant) if found else None

    def list_conversations(
        self,
        principal: TenantPrincipal,
        subject_ref: str | None,
        limit: int,
        *,
        search: str = "",
        before: Cursor | None = None,
    ) -> list[Conversation]:
        tenant = principal.tenant.tenant_id
        where = "tenant_id = %s AND last_message_at IS NOT NULL"
        params: list[Any] = [tenant]
        if subject_ref is not None:
            where += " AND subject_ref = %s"
            params.append(subject_ref)
        if search:
            where += f" AND {_SEARCH_CONVERSATION}"
            params += [search, tenant, search]
        if before is not None:
            where += " AND (last_message_at, id) < (%s, %s)"
            params += before
        sql = (
            f"SELECT {CONVERSATION} FROM nexoro.conversations WHERE {where} "
            "ORDER BY last_message_at DESC, id DESC LIMIT %s"
        )
        args = (*params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_build(Conversation, _CONVERSATION_COLUMNS, r, tenant) for r in rows]

    def rename_conversation(
        self, principal: TenantPrincipal, conversation_id: UUID, title: str, *, unnamed_only: bool
    ) -> Conversation | None:
        tenant = principal.tenant.tenant_id
        args = (title, tenant, conversation_id, unnamed_only)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _RENAME_CONVERSATION, args))
        found = _one(rows)
        return _build(Conversation, _CONVERSATION_COLUMNS, found, tenant) if found else None

    def delete_conversation(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        erase: Callable[[Connection], None] | None = None,
    ) -> bool:
        which = (principal.tenant.tenant_id, conversation_id)

        def work(connection: Connection) -> bool:
            if not _rows(connection, _LOCK_TO_DELETE, which):
                return False
            if _rows(connection, _UNFINISHED_TASK, which):
                raise ConflictError
            if erase is not None:
                erase(connection)
            # messages, files and summary go with it (ON DELETE CASCADE); tasks only lose the link
            return _one(_rows(connection, _DELETE_CONVERSATION, which)) is not None

        deleted: bool = self._run(principal, work)
        return deleted

    def add_message(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        data: MessageCreate,
        source: MessageSource | None = None,
    ) -> Message | None:
        stored = self.add_message_ex(principal, conversation_id, data, source)
        return None if stored is None else stored[0]

    def add_message_ex(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        data: MessageCreate,
        source: MessageSource | None = None,
        fence: ClaimFence | None = None,
        attach: Callable[[Connection, Message, bool], None] | None = None,
    ) -> tuple[Message, bool] | None:
        tenant = principal.tenant.tenant_id
        key = data.idempotency_key

        def work(connection: Connection) -> tuple[Message, bool] | None:
            _hold(connection, tenant, fence)
            if key is not None:
                if not _rows(connection, _LOCK_CONVERSATION, (tenant, conversation_id)):
                    return None
                earlier = _one(_rows(connection, _MESSAGE_BY_KEY, (tenant, conversation_id, key)))
                if earlier is not None:
                    found = _build(Message, _MESSAGE_COLUMNS, earlier, tenant)
                    if found.task_id is None and (found.role, found.content) != (
                        data.role,
                        data.content,
                    ):
                        raise ConflictError  # the key was used for a different message
                    if attach is not None:
                        attach(connection, found, False)  # same transaction, lock held
                    return found, False  # a stored reply stands, whatever a retry produced
            numbered = _rows(connection, _NEXT_SEQ, (tenant, conversation_id))  # locks the row
            if not numbered:
                return None
            params = (
                uuid4(),
                tenant,
                conversation_id,
                numbered[0][0],
                data.role.value,
                data.agent_id,
                data.content,
                principal.user_id,
                source.task_id if source else None,
                source.step_id if source else None,
                key,
            )
            stored = _one(_rows(connection, _INSERT_MESSAGE, params))
            if stored is None:
                raise _corrupt()
            message = _build(Message, _MESSAGE_COLUMNS, stored, tenant)
            _insert_event(
                connection,
                principal,
                conversation_id,
                ConversationEventType.MESSAGE_ADDED,
                message.id,
                source.task_id if source else None,
            )
            if attach is not None:
                attach(connection, message, True)  # a failure here rolls the message back too
            return message, True

        result: tuple[Message, bool] | None = self._run(principal, work)
        return result

    def append_event(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        type: ConversationEventType,  # noqa: A002
        *,
        message_id: UUID | None = None,
        task_id: UUID | None = None,
        data: dict[str, Any] | None = None,
        dedupe_key: str | None = None,
        fence: ClaimFence | None = None,
    ) -> ConversationEvent | None:
        tenant = principal.tenant.tenant_id
        params = (
            type.value,
            message_id,
            task_id,
            principal.user_id,
            Jsonb(data or {}),
            dedupe_key,
            tenant,
            conversation_id,
        )

        def work(connection: Connection) -> Row | None:
            _hold(connection, tenant, fence)
            stored = _one(_rows(connection, _APPEND_EVENT, params))
            if stored is None and dedupe_key is not None:  # a concurrent or earlier writer won
                stored = _one(
                    _rows(connection, _EVENT_BY_KEY, (tenant, conversation_id, dedupe_key))
                )
            return stored

        found: Row | None = self._run(principal, work)
        return _build(ConversationEvent, _EVENT_COLUMNS, found, tenant) if found else None

    def list_events(
        self,
        principal: TenantPrincipal,
        *,
        conversation_id: UUID | None,
        after_seq: int = 0,
        limit: int = 100,
        task_id: UUID | None = None,
    ) -> list[ConversationEvent]:
        tenant = principal.tenant.tenant_id
        where = f"tenant_id = %s AND seq > %s AND {_VISIBLE}"
        params: list[Any] = [tenant, after_seq]
        if conversation_id is not None:
            where += " AND conversation_id = %s"
            params.append(conversation_id)
        if task_id is not None:
            where += " AND task_id = %s"
            params.append(task_id)
        sql = f"SELECT {EVENT} FROM nexoro.conversation_events WHERE {where} ORDER BY seq LIMIT %s"
        args = (*params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_build(ConversationEvent, _EVENT_COLUMNS, r, tenant) for r in rows]

    def recent_messages(
        self, principal: TenantPrincipal, conversation_id: UUID, limit: int, before_seq: int | None
    ) -> list[Message]:
        tenant = principal.tenant.tenant_id
        where = "tenant_id = %s AND conversation_id = %s"
        params: list[Any] = [tenant, conversation_id]
        if before_seq is not None:
            where += " AND seq < %s"
            params.append(before_seq)
        sql = f"SELECT {MESSAGE} FROM nexoro.messages WHERE {where} ORDER BY seq DESC LIMIT %s"
        args = (*params, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_build(Message, _MESSAGE_COLUMNS, r, tenant) for r in reversed(rows)]

    def search_messages(
        self,
        principal: TenantPrincipal,
        subject_ref: str,
        query: str,
        limit: int,
        exclude_conversation: UUID | None,
    ) -> list[Message]:
        tenant = principal.tenant.tenant_id
        exclude = "" if exclude_conversation is None else " AND m.conversation_id <> %s"
        sql = (
            f"SELECT {_cols(_MESSAGE_COLUMNS, 'm')} FROM nexoro.messages AS m "
            "JOIN nexoro.conversations AS c ON c.id = m.conversation_id "
            "AND c.tenant_id = m.tenant_id, "
            "pg_catalog.websearch_to_tsquery('simple', %s) AS q "
            f"WHERE m.tenant_id = %s AND c.subject_ref = %s AND m.content_tsv @@ q{exclude} "
            "ORDER BY pg_catalog.ts_rank(m.content_tsv, q) DESC, m.created_at DESC LIMIT %s"
        )
        tail = () if exclude_conversation is None else (exclude_conversation,)
        args = (query, tenant, subject_ref, *tail, limit)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, sql, args))
        return [_build(Message, _MESSAGE_COLUMNS, r, tenant) for r in rows]

    def count_messages(
        self, principal: TenantPrincipal, conversation_id: UUID, ids: list[UUID]
    ) -> int:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _COUNT_MESSAGES, (tenant, conversation_id, ids))
        )
        return int(rows[0][0])

    def put_summary(
        self, principal: TenantPrincipal, conversation_id: UUID, data: SummaryCreate
    ) -> Summary | None:
        tenant = principal.tenant.tenant_id
        params = (conversation_id, tenant, data.content, data.source_message_ids, principal.user_id)
        rows: list[Row] = self._run(principal, lambda c: _rows(c, _PUT_SUMMARY, params))
        stored = _one(rows)
        return _build(Summary, _SUMMARY_COLUMNS, stored, tenant) if stored else None

    def get_summary(self, principal: TenantPrincipal, conversation_id: UUID) -> Summary | None:
        tenant = principal.tenant.tenant_id
        rows: list[Row] = self._run(
            principal, lambda c: _rows(c, _GET_SUMMARY, (tenant, conversation_id))
        )
        found = _one(rows)
        return _build(Summary, _SUMMARY_COLUMNS, found, tenant) if found else None
