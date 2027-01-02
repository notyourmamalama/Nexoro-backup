"""Tenant-scoped memory storage. Every method takes the verified ``TenantPrincipal`` and can only
see that tenant's rows; no method reads across tenants. ``InMemoryRepository`` is for tests; the
real one is ``app.memory.postgres``. Both follow the same rules:

- messages are immutable and numbered 1, 2, 3... per conversation;
- an active, VERIFIED fact is unique per (category, subject, key): a second one is a conflict;
- correcting a fact archives the old record and links the new one (``supersedes``): history stays;
- deleting a conversation deletes its messages and summary (retention and erasure).
"""

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID, uuid4

from app.core.security.contracts import TenantPrincipal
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
    Verification,
    _Strict,
)
from app.skills.errors import ConflictError

Cursor = tuple[datetime, UUID]  # the last row of a page: the time it is ordered by, and its id


@dataclass(frozen=True)
class ClaimFence:
    """The claim a write must still hold: the running task, its worker and the attempt."""

    task_id: UUID
    worker: str
    attempt: int


class StaleClaimError(ConflictError):
    """The claim named by a ``ClaimFence`` is no longer held. Nothing was written."""


class NewMemory(_Strict):
    """Everything an INSERT needs. The service builds it; the repository never decides policy."""

    category: MemoryCategory
    subject_ref: str | None
    fact_key: str | None
    content: str
    source_kind: str
    source_ref: str | None
    verification: Verification
    confidence: int | None
    expires_at: datetime | None
    supersedes: UUID | None = None
    conflicts_with: UUID | None = None


class MemoryRepository(Protocol):
    def insert_memory(self, principal: TenantPrincipal, new: NewMemory) -> Memory: ...

    def insert_memory_fenced(
        self, principal: TenantPrincipal, new: NewMemory, fence: ClaimFence
    ) -> Memory | None:
        """Insert only while ``fence`` is still the task's live claim, checked in the SAME
        transaction as the insert with the task row locked. None: the claim is not held."""
        ...

    def active_by_key(
        self,
        principal: TenantPrincipal,
        category: MemoryCategory,
        subject_ref: str | None,
        fact_key: str,
    ) -> list[Memory]: ...

    def get_memory(self, principal: TenantPrincipal, memory_id: UUID) -> Memory | None: ...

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
        """The newest first. ``search`` finds any part of the text, or its words in any order."""
        ...

    def search_memories(
        self,
        principal: TenantPrincipal,
        category: MemoryCategory,
        subject_ref: str | None,
        query: str | None,
        limit: int,
    ) -> list[Memory]: ...

    def list_conflicts(
        self,
        principal: TenantPrincipal,
        category: MemoryCategory,
        subject_ref: str | None,
        limit: int,
    ) -> list[tuple[Memory, Memory]]: ...

    def archive_memory(
        self, principal: TenantPrincipal, memory_id: UUID, reason: str
    ) -> Memory | None: ...

    def replace_memory(
        self, principal: TenantPrincipal, old_id: UUID, new: NewMemory
    ) -> Memory | None: ...

    def delete_memory(self, principal: TenantPrincipal, memory_id: UUID) -> bool: ...

    def create_conversation(
        self, principal: TenantPrincipal, data: ConversationCreate
    ) -> Conversation: ...

    def get_conversation(
        self, principal: TenantPrincipal, conversation_id: UUID
    ) -> Conversation | None: ...

    def list_conversations(
        self,
        principal: TenantPrincipal,
        subject_ref: str | None,
        limit: int,
        *,
        search: str = "",
        before: Cursor | None = None,
    ) -> list[Conversation]:
        """The last used first, chats without a message left out. ``search`` looks in names (any
        part) and in messages (whole words); ``before`` is the last chat of the page read before."""
        ...

    def rename_conversation(
        self, principal: TenantPrincipal, conversation_id: UUID, title: str, *, unnamed_only: bool
    ) -> Conversation | None:
        """None: no such chat, or ``unnamed_only`` and it has a name."""
        ...

    def delete_conversation(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        erase: Callable[[Any], None] | None = None,
    ) -> bool:
        """``ConflictError`` while a task of the chat is not finished. ``erase`` removes what is
        stored outside the database; it runs in the same transaction, and a failure there keeps the
        chat."""
        ...

    def add_message(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        data: MessageCreate,
        source: MessageSource | None = None,
    ) -> Message | None: ...

    def add_message_ex(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        data: MessageCreate,
        source: MessageSource | None = None,
        fence: ClaimFence | None = None,
        attach: Callable[[Any, Message, bool], None] | None = None,
    ) -> tuple[Message, bool] | None:
        """Store the message and its ``message.added`` event in ONE transaction. ``attach``, when
        given, runs inside that same transaction with the message and whether it is new (the
        PostgreSQL repository passes its connection); whatever it raises rolls the message back, so
        it is never stored. With an
        idempotency key already used in the conversation: the stored message and ``False``, nothing
        written (``ConflictError`` if its role or content differ, for a client-supplied key; a
        replayed REPLY, which carries a task, is returned as it was stored). With a ``fence`` the
        task claim is checked in the same transaction first: ``StaleClaimError``, nothing written.
        None: no such conversation."""
        ...

    def append_event(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        type: ConversationEventType,  # noqa: A002 - the column name
        *,
        message_id: UUID | None = None,
        task_id: UUID | None = None,
        data: dict[str, Any] | None = None,
        dedupe_key: str | None = None,
        fence: ClaimFence | None = None,
    ) -> ConversationEvent | None:
        """None when the conversation does not exist in the tenant. With a ``dedupe_key`` already
        used in the conversation, the EXISTING event is returned and nothing is written. With a
        ``fence`` the claim is checked first (``StaleClaimError``)."""
        ...

    def list_events(
        self,
        principal: TenantPrincipal,
        *,
        conversation_id: UUID | None,
        after_seq: int = 0,
        limit: int = 100,
        task_id: UUID | None = None,
    ) -> list[ConversationEvent]:
        """Ascending by ``seq``, ``seq > after_seq``; the tenant feed when no conversation;
        ``task_id`` keeps only the events of that task."""
        ...

    def recent_messages(
        self, principal: TenantPrincipal, conversation_id: UUID, limit: int, before_seq: int | None
    ) -> list[Message]: ...

    def search_messages(
        self,
        principal: TenantPrincipal,
        subject_ref: str,
        query: str,
        limit: int,
        exclude_conversation: UUID | None,
    ) -> list[Message]: ...

    def count_messages(
        self, principal: TenantPrincipal, conversation_id: UUID, ids: list[UUID]
    ) -> int: ...

    def put_summary(
        self, principal: TenantPrincipal, conversation_id: UUID, data: SummaryCreate
    ) -> Summary | None: ...

    def get_summary(self, principal: TenantPrincipal, conversation_id: UUID) -> Summary | None: ...


_WORD = re.compile(r"\w+")


def _matches(query: str | None, text: str) -> bool:
    # shortcut: word-for-word AND matching, enough to test the flow; PostgreSQL full text search
    # (stemming, ranking) is the real behaviour in ``app.memory.postgres``.
    if query is None:
        return True
    words = set(_WORD.findall(text.lower()))
    return any(all(w in words for w in _WORD.findall(part)) for part in query.lower().split(" or "))


class InMemoryRepository:
    def __init__(
        self,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        claim_check: Callable[[TenantPrincipal, ClaimFence], bool] | None = None,
    ) -> None:
        self._clock = clock
        self._claim_check = claim_check
        self._lock = threading.Lock()
        self._memories: dict[tuple[UUID, UUID], Memory] = {}
        self._conversations: dict[tuple[UUID, UUID], Conversation] = {}
        self._messages: dict[tuple[UUID, UUID], list[Message]] = {}  # (tenant, conversation)
        self._summaries: dict[tuple[UUID, UUID], Summary] = {}
        self._events: list[ConversationEvent] = []  # one global sequence, like the identity column
        self._next_seq = 1
        self._event_keys: dict[tuple[UUID, UUID, str], ConversationEvent] = {}
        self._keys: dict[tuple[UUID, UUID, str], Message] = {}  # idempotency keys

    # ------------------------------------------------------------------ memories

    def _live(self, memory: Memory) -> bool:
        return memory.expires_at is None or memory.expires_at > self._clock()

    def insert_memory_fenced(
        self, principal: TenantPrincipal, new: NewMemory, fence: ClaimFence
    ) -> Memory | None:
        # shortcut: the test double checks the claim at the moment of the insert under its own lock;
        # it cannot lock the task store, so only the PostgreSQL repository is truly atomic. With no
        # checker installed it fails closed.
        with self._lock:
            if self._claim_check is None or not self._claim_check(principal, fence):
                return None
            return self.insert_memory(principal, new)

    def insert_memory(self, principal: TenantPrincipal, new: NewMemory) -> Memory:
        tenant, now = principal.tenant.tenant_id, self._clock()
        if new.verification is Verification.VERIFIED and new.fact_key is not None:
            for other in self.active_by_key(principal, new.category, new.subject_ref, new.fact_key):
                if other.verification is Verification.VERIFIED:
                    raise ConflictError  # the unique index of the real table
        memory = Memory(
            id=uuid4(),
            tenant_id=tenant,
            created_by=principal.user_id,
            created_at=now,
            updated_at=now,
            status=MemoryStatus.ACTIVE,
            archived_at=None,
            archived_reason=None,
            **new.model_dump(),
        )
        self._memories[(tenant, memory.id)] = memory
        return memory

    def active_by_key(
        self,
        principal: TenantPrincipal,
        category: MemoryCategory,
        subject_ref: str | None,
        fact_key: str,
    ) -> list[Memory]:
        tenant = principal.tenant.tenant_id
        return [
            m
            for (t, _), m in self._memories.items()
            if t == tenant
            and m.status is MemoryStatus.ACTIVE
            and (m.category, m.subject_ref, m.fact_key) == (category, subject_ref, fact_key)
        ]

    def get_memory(self, principal: TenantPrincipal, memory_id: UUID) -> Memory | None:
        return self._memories.get((principal.tenant.tenant_id, memory_id))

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
        rows = [
            m
            for (t, _), m in self._memories.items()
            if t == tenant
            and (category is None or m.category is category)
            and (subject_ref is None or m.subject_ref == subject_ref)
            and (status is None or m.status is status)
            and (include_expired or m.status is MemoryStatus.ARCHIVED or self._live(m))
            and (document is None or (m.source_ref or "").startswith(f"knowledge:{document}:v"))
            and (not search or search.lower() in m.content.lower() or _matches(search, m.content))
            and (before is None or (m.created_at, m.id) < before)
        ]
        return sorted(rows, key=lambda m: (m.created_at, m.id), reverse=True)[:limit]

    def search_memories(
        self,
        principal: TenantPrincipal,
        category: MemoryCategory,
        subject_ref: str | None,
        query: str | None,
        limit: int,
    ) -> list[Memory]:
        rows = [
            m
            for m in self.list_memories(
                principal,
                category=category,
                subject_ref=subject_ref,
                status=MemoryStatus.ACTIVE,
                include_expired=False,
                limit=10_000,
            )
            if m.subject_ref == subject_ref
            and m.conflicts_with is None  # an unverified disagreement is reported, not served
            and _matches(query, m.content)
        ]
        rows.sort(key=lambda m: m.verification is Verification.VERIFIED, reverse=True)  # stable
        return rows[:limit]

    def list_conflicts(
        self,
        principal: TenantPrincipal,
        category: MemoryCategory,
        subject_ref: str | None,
        limit: int,
    ) -> list[tuple[Memory, Memory]]:
        out: list[tuple[Memory, Memory]] = []
        for claim in self.list_memories(
            principal,
            category=category,
            subject_ref=subject_ref,
            status=MemoryStatus.ACTIVE,
            include_expired=False,
            limit=10_000,
        ):
            if claim.subject_ref != subject_ref or claim.conflicts_with is None:
                continue
            established = self.get_memory(principal, claim.conflicts_with)
            if established is not None and established.status is MemoryStatus.ACTIVE:
                out.append((claim, established))
        return out[:limit]

    def archive_memory(
        self, principal: TenantPrincipal, memory_id: UUID, reason: str
    ) -> Memory | None:
        key = (principal.tenant.tenant_id, memory_id)
        current = self._memories.get(key)
        if current is None or current.status is not MemoryStatus.ACTIVE:
            return None
        now = self._clock()
        archived = current.model_copy(
            update={
                "status": MemoryStatus.ARCHIVED,
                "archived_at": now,
                "archived_reason": reason,
                "updated_at": now,
            }
        )
        self._memories[key] = archived
        return archived

    def replace_memory(
        self, principal: TenantPrincipal, old_id: UUID, new: NewMemory
    ) -> Memory | None:
        snapshot = dict(self._memories)
        if self.archive_memory(principal, old_id, "superseded") is None:
            return None
        try:
            return self.insert_memory(principal, new.model_copy(update={"supersedes": old_id}))
        except ConflictError:
            self._memories = snapshot  # one transaction: all or nothing
            raise

    def delete_memory(self, principal: TenantPrincipal, memory_id: UUID) -> bool:
        return self._memories.pop((principal.tenant.tenant_id, memory_id), None) is not None

    # ------------------------------------------------------------------ conversations

    def create_conversation(
        self, principal: TenantPrincipal, data: ConversationCreate
    ) -> Conversation:
        tenant, now = principal.tenant.tenant_id, self._clock()
        conversation = Conversation(
            id=uuid4(),
            tenant_id=tenant,
            agent_id=data.agent_id,
            subject_ref=data.subject_ref,
            title=data.title,
            metadata=data.metadata,
            message_count=0,
            created_by=principal.user_id,
            created_at=now,
            updated_at=now,
            last_message_at=None,
        )
        with self._lock:
            self._conversations[(tenant, conversation.id)] = conversation
            self._messages[(tenant, conversation.id)] = []
            self._add_event(principal, conversation.id, ConversationEventType.CREATED)
        return conversation

    def get_conversation(
        self, principal: TenantPrincipal, conversation_id: UUID
    ) -> Conversation | None:
        return self._conversations.get((principal.tenant.tenant_id, conversation_id))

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
        rows = [
            c
            for (t, _), c in self._conversations.items()
            if t == tenant
            and (subject_ref is None or c.subject_ref == subject_ref)
            and (
                not search
                or search.lower() in (c.title or "").lower()
                or any(_matches(search, m.content) for m in self._messages[(t, c.id)])
            )
        ]
        used = {c.id: (c.last_message_at, c.id) for c in rows if c.last_message_at is not None}
        rows = [c for c in rows if c.id in used and (before is None or used[c.id] < before)]
        return sorted(rows, key=lambda c: used[c.id], reverse=True)[:limit]

    def rename_conversation(
        self, principal: TenantPrincipal, conversation_id: UUID, title: str, *, unnamed_only: bool
    ) -> Conversation | None:
        key = (principal.tenant.tenant_id, conversation_id)
        with self._lock:
            found = self._conversations.get(key)
            if found is None or (unnamed_only and found.title is not None):
                return None
            self._conversations[key] = found.model_copy(update={"title": title})
            return self._conversations[key]

    def delete_conversation(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        erase: Callable[[Any], None] | None = None,
    ) -> bool:
        if erase is not None:
            raise NotImplementedError("stored files need the PostgreSQL repository")
        key = (principal.tenant.tenant_id, conversation_id)
        with self._lock:
            self._messages.pop(key, None)
            self._summaries.pop(key, None)
            self._events = [e for e in self._events if (e.tenant_id, e.conversation_id) != key]
            self._keys = {k: m for k, m in self._keys.items() if k[:2] != key}
            self._event_keys = {k: e for k, e in self._event_keys.items() if k[:2] != key}
            return self._conversations.pop(key, None) is not None

    def add_message(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        data: MessageCreate,
        source: MessageSource | None = None,
    ) -> Message | None:
        stored = self.add_message_ex(principal, conversation_id, data, source)
        return None if stored is None else stored[0]

    def _add_event(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        type: ConversationEventType,  # noqa: A002
        message_id: UUID | None = None,
        task_id: UUID | None = None,
        data: dict[str, Any] | None = None,
    ) -> ConversationEvent:
        event = ConversationEvent(
            seq=self._next_seq,
            tenant_id=principal.tenant.tenant_id,
            conversation_id=conversation_id,
            type=type,
            message_id=message_id,
            task_id=task_id,
            actor_id=principal.user_id,
            data=dict(data or {}),
            created_at=self._clock(),
        )
        self._next_seq += 1
        self._events.append(event)
        return event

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
        with self._lock:
            self._hold(principal, fence)
            if (tenant, conversation_id) not in self._conversations:
                return None
            if dedupe_key is not None and (tenant, conversation_id, dedupe_key) in self._event_keys:
                return self._event_keys[(tenant, conversation_id, dedupe_key)]
            event = self._add_event(principal, conversation_id, type, message_id, task_id, data)
            if dedupe_key is not None:
                self._event_keys[(tenant, conversation_id, dedupe_key)] = event
            return event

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
        with self._lock:
            rows = [
                e
                for e in self._events
                if e.tenant_id == tenant
                and e.seq > after_seq
                and (conversation_id is None or e.conversation_id == conversation_id)
                and (task_id is None or e.task_id == task_id)
            ]
        return rows[:limit]

    def add_message_ex(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        data: MessageCreate,
        source: MessageSource | None = None,
        fence: ClaimFence | None = None,
        attach: Callable[[Any, Message, bool], None] | None = None,
    ) -> tuple[Message, bool] | None:
        if attach is not None:
            raise NotImplementedError("attachments need the PostgreSQL repository")
        with self._lock:
            self._hold(principal, fence)
            return self._add_message(principal, conversation_id, data, source)

    def _hold(self, principal: TenantPrincipal, fence: ClaimFence | None) -> None:
        # shortcut: like ``insert_memory_fenced``, the claim is checked under this lock but the task
        # store cannot be locked; only PostgreSQL is truly atomic. With no checker it fails closed.
        if fence is not None and (
            self._claim_check is None or not self._claim_check(principal, fence)
        ):
            raise StaleClaimError

    def _add_message(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        data: MessageCreate,
        source: MessageSource | None,
    ) -> tuple[Message, bool] | None:
        key = (principal.tenant.tenant_id, conversation_id)
        conversation = self._conversations.get(key)
        if conversation is None:
            return None
        if data.idempotency_key is not None:
            earlier = self._keys.get((*key, data.idempotency_key))
            if earlier is not None:
                if earlier.task_id is None and (earlier.role, earlier.content) != (
                    data.role,
                    data.content,
                ):
                    raise ConflictError  # the key was used for a different message
                return earlier, False  # a stored reply stands, whatever a retry produced
        now = self._clock()
        message = Message(
            id=uuid4(),
            tenant_id=key[0],
            conversation_id=conversation_id,
            seq=conversation.message_count + 1,
            role=data.role,
            agent_id=data.agent_id,
            content=data.content,
            created_by=principal.user_id,
            created_at=now,
            task_id=source.task_id if source else None,
            step_id=source.step_id if source else None,
        )
        self._messages[key].append(message)
        if data.idempotency_key is not None:
            self._keys[(*key, data.idempotency_key)] = message
        self._conversations[key] = conversation.model_copy(
            update={"message_count": message.seq, "last_message_at": now, "updated_at": now}
        )
        self._add_event(
            principal,
            conversation_id,
            ConversationEventType.MESSAGE_ADDED,
            message_id=message.id,
            task_id=source.task_id if source else None,
        )
        return message, True

    def recent_messages(
        self, principal: TenantPrincipal, conversation_id: UUID, limit: int, before_seq: int | None
    ) -> list[Message]:
        rows = self._messages.get((principal.tenant.tenant_id, conversation_id), [])
        rows = [m for m in rows if before_seq is None or m.seq < before_seq]
        return rows[-limit:]

    def search_messages(
        self,
        principal: TenantPrincipal,
        subject_ref: str,
        query: str,
        limit: int,
        exclude_conversation: UUID | None,
    ) -> list[Message]:
        tenant = principal.tenant.tenant_id
        hits = [
            m
            for (t, cid), messages in self._messages.items()
            if t == tenant
            and cid != exclude_conversation
            and self._conversations[(t, cid)].subject_ref == subject_ref
            for m in messages
            if _matches(query, m.content)
        ]
        return sorted(hits, key=lambda m: (m.created_at, m.seq), reverse=True)[:limit]

    def count_messages(
        self, principal: TenantPrincipal, conversation_id: UUID, ids: list[UUID]
    ) -> int:
        wanted = set(ids)
        rows = self._messages.get((principal.tenant.tenant_id, conversation_id), [])
        return sum(1 for m in rows if m.id in wanted)

    def put_summary(
        self, principal: TenantPrincipal, conversation_id: UUID, data: SummaryCreate
    ) -> Summary | None:
        key = (principal.tenant.tenant_id, conversation_id)
        if key not in self._conversations:
            return None
        now, previous = self._clock(), self._summaries.get(key)
        summary = Summary(
            conversation_id=conversation_id,
            tenant_id=key[0],
            content=data.content,
            source_message_ids=data.source_message_ids,
            revision=(previous.revision + 1) if previous else 1,
            created_by=principal.user_id,
            created_at=previous.created_at if previous else now,
            updated_at=now,
        )
        self._summaries[key] = summary
        return summary

    def get_summary(self, principal: TenantPrincipal, conversation_id: UUID) -> Summary | None:
        return self._summaries.get((principal.tenant.tenant_id, conversation_id))
