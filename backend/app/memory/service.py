"""Memory, conversation and context operations for an authorized tenant principal.

One service for every agent. Access depends on the verified principal (tenant and role), never on
which agent asks, so no agent has a private view of the data:

- every member reads BUSINESS memory;
- owners and members (``MANAGE_ROLES``) read and write everything else (customer and task memory,
  conversations, messages, summaries) and retrieve full context;
- only owners erase (delete) memories and conversations;
- a missing record and a record of another tenant are the same answer (404).

Facts are never silently replaced. A new VERIFIED fact for a key that already has a verified one
needs an explicit correction (``replaces`` or the correct endpoint); an UNVERIFIED claim, whatever
its source, can never replace or hide a verified fact: it is stored beside it, flagged as a
conflict, and reported separately instead of being served as a fact.
"""

from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from app.agents.repository import AgentRepository
from app.agents.service import MANAGE_ROLES
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
)
from app.core.security.infrastructure import InfrastructureUnavailableError
from app.memory.models import (
    ConflictOut,
    ContextBundle,
    ContextRequest,
    Conversation,
    ConversationCreate,
    ConversationEvent,
    ConversationEventOut,
    ConversationEventType,
    ConversationOut,
    Memory,
    MemoryCategory,
    MemoryCorrect,
    MemoryCreate,
    MemoryOut,
    MemoryStatus,
    Message,
    MessageCreate,
    MessageOut,
    MessageSource,
    Summary,
    SummaryCreate,
    SummaryOut,
    Verification,
)
from app.memory.names import chat_name
from app.memory.repository import (
    ClaimFence,
    Cursor,
    MemoryRepository,
    NewMemory,
    StaleClaimError,
)
from app.skills.errors import ConflictError, InvalidReferenceError

# ---------------------------------------------------------------------------- output views


def memory_out(memory: Memory) -> MemoryOut:
    return MemoryOut.model_validate(memory.model_dump(exclude={"tenant_id", "created_by"}))


def message_out(message: Message) -> MessageOut:
    return MessageOut.model_validate(message.model_dump(exclude={"tenant_id", "created_by"}))


def conversation_out(conversation: Conversation) -> ConversationOut:
    return ConversationOut.model_validate(
        conversation.model_dump(exclude={"tenant_id", "created_by", "updated_at"})
    )


def event_out(event: ConversationEvent) -> ConversationEventOut:
    return ConversationEventOut.model_validate(event.model_dump(exclude={"tenant_id"}))


def summary_out(summary: Summary) -> SummaryOut:
    return SummaryOut.model_validate(summary.model_dump(exclude={"tenant_id", "created_by"}))


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


class MemoryService:
    def __init__(
        self,
        repository: MemoryRepository,
        agents: AgentRepository,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repo = repository
        self._agents = agents
        self._clock = clock

    # ------------------------------------------------------------------ authorization

    @staticmethod
    def _can_manage(principal: TenantPrincipal) -> bool:
        return principal.tenant.role in MANAGE_ROLES

    def _require_manage(self, principal: TenantPrincipal) -> None:
        if not self._can_manage(principal):
            raise PermissionDeniedError

    @staticmethod
    def _require_owner(principal: TenantPrincipal) -> None:
        if principal.tenant.role is not TenantRole.OWNER:
            raise PermissionDeniedError

    def _require_agent(self, principal: TenantPrincipal, agent_id: UUID | None) -> None:
        if agent_id is not None and self._agents.get(principal, agent_id) is None:
            raise TenantNotFoundError

    # ------------------------------------------------------------------ memories

    def create_memory(
        self, principal: TenantPrincipal, data: MemoryCreate, fence: ClaimFence | None = None
    ) -> Memory:
        """With a ``fence`` the memory is written only while that task claim is still held, decided
        atomically with the insert; fenced writes are unverified claims, never verified facts."""
        self._require_manage(principal)
        verification = data.verification or Verification.UNVERIFIED  # set by the model validator
        if fence is not None and verification is Verification.VERIFIED:
            raise ValueError("a fenced write is always an unverified claim")
        new = NewMemory(
            category=data.category,
            subject_ref=data.subject_ref,
            fact_key=data.fact_key,
            content=data.content,
            source_kind=data.source_kind.value,
            source_ref=data.source_ref,
            verification=verification,
            confidence=data.confidence,
            expires_at=data.expires_at,
        )
        if data.fact_key is None:
            return self._insert(principal, new, fence)
        live = self._live_same_key(principal, data)
        verified = [m for m in live if m.verification is Verification.VERIFIED]
        if any(
            _same(m.content, data.content)
            and (m.verification == verification or m.verification is Verification.VERIFIED)
            for m in live
        ):
            raise ConflictError  # the same fact is already recorded
        if verification is Verification.VERIFIED:
            if verified:
                target = next((m for m in verified if m.id == data.replaces), None)
                if target is None:
                    raise ConflictError  # a verified fact exists: correcting it must be explicit
                return self._replace(principal, target, new, live)
            if live:  # only unverified claims: confirming one, or a fresh verified fact
                return self._replace(principal, live[0], new, live)
        elif live:
            # An unverified claim never replaces anything: keep it beside the established fact.
            target = verified[0] if verified else live[0]
            return self._insert(
                principal, new.model_copy(update={"conflicts_with": target.id}), fence
            )
        if data.replaces is not None:
            raise ConflictError
        return self._insert(principal, new, fence)

    def _insert(
        self, principal: TenantPrincipal, new: NewMemory, fence: ClaimFence | None
    ) -> Memory:
        if fence is None:
            return self._repo.insert_memory(principal, new)
        stored = self._repo.insert_memory_fenced(principal, new, fence)
        if stored is None:
            raise StaleClaimError  # the claim was lost: nothing was written
        return stored

    def _live_same_key(self, principal: TenantPrincipal, data: MemoryCreate) -> list[Memory]:
        """Active records with the same key. Expired ones are archived now (they would otherwise
        block a verified fact through the unique index)."""
        assert data.fact_key is not None  # noqa: S101 - callers check
        now, live = self._clock(), []
        for memory in self._repo.active_by_key(
            principal, data.category, data.subject_ref, data.fact_key
        ):
            if memory.expires_at is not None and memory.expires_at <= now:
                self._repo.archive_memory(principal, memory.id, "expired")
            else:
                live.append(memory)
        return live

    def _replace(
        self, principal: TenantPrincipal, old: Memory, new: NewMemory, live: list[Memory]
    ) -> Memory:
        replaced = self._repo.replace_memory(principal, old.id, new)
        if replaced is None:
            raise ConflictError  # it changed under us
        for other in live:  # unverified claims that disagreed with the old fact are now settled
            if other.id != old.id and other.verification is Verification.UNVERIFIED:
                self._repo.archive_memory(principal, other.id, "superseded")
        return replaced

    def correct_memory(
        self, principal: TenantPrincipal, memory_id: UUID, data: MemoryCorrect
    ) -> Memory:
        self._require_manage(principal)
        old = self._repo.get_memory(principal, memory_id)
        if old is None:
            raise TenantNotFoundError
        if old.status is not MemoryStatus.ACTIVE:
            raise ConflictError  # only a current record can be corrected
        verification = data.verification or Verification.UNVERIFIED
        if old.verification is Verification.VERIFIED and verification is Verification.UNVERIFIED:
            raise ConflictError  # an uncertain claim cannot replace a verified fact
        new = NewMemory(
            category=old.category,
            subject_ref=old.subject_ref,
            fact_key=old.fact_key,
            content=data.content,
            source_kind=data.source_kind.value,
            source_ref=data.source_ref,
            verification=verification,
            confidence=data.confidence,
            expires_at=data.expires_at,
        )
        replaced = self._repo.replace_memory(principal, memory_id, new)
        if replaced is None:
            raise ConflictError
        return replaced

    def archive_memory(self, principal: TenantPrincipal, memory_id: UUID) -> Memory:
        self._require_manage(principal)
        current = self._repo.get_memory(principal, memory_id)
        if current is None:
            raise TenantNotFoundError
        archived = self._repo.archive_memory(principal, memory_id, "archived")
        if archived is None:
            raise ConflictError  # already archived
        return archived

    def delete_memory(self, principal: TenantPrincipal, memory_id: UUID) -> None:
        self._require_owner(principal)
        if not self._repo.delete_memory(principal, memory_id):
            raise TenantNotFoundError

    def get_memory(self, principal: TenantPrincipal, memory_id: UUID) -> Memory:
        memory = self._repo.get_memory(principal, memory_id)
        if memory is None or (
            memory.category is not MemoryCategory.BUSINESS and not self._can_manage(principal)
        ):
            raise TenantNotFoundError  # a viewer cannot tell that a customer memory exists
        return memory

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
        if not self._can_manage(principal):
            if category is not MemoryCategory.BUSINESS:
                raise PermissionDeniedError  # viewers list business memory only, by asking for it
        return self._repo.list_memories(
            principal,
            category=category,
            subject_ref=subject_ref,
            status=status,
            include_expired=include_expired,
            limit=limit,
            document=document,
            search=search,
            before=before,
        )

    # ------------------------------------------------------------------ conversations

    def create_conversation(
        self, principal: TenantPrincipal, data: ConversationCreate
    ) -> Conversation:
        """The title is usually the first message: ``chat_name`` makes a name of it."""
        self._require_manage(principal)
        self._require_agent(principal, data.agent_id)
        title = chat_name(data.title) if data.title else None
        return self._repo.create_conversation(principal, data.model_copy(update={"title": title}))

    def get_conversation(self, principal: TenantPrincipal, conversation_id: UUID) -> Conversation:
        self._require_manage(principal)
        conversation = self._repo.get_conversation(principal, conversation_id)
        if conversation is None:
            raise TenantNotFoundError
        return conversation

    def list_conversations(
        self,
        principal: TenantPrincipal,
        subject_ref: str | None,
        limit: int,
        *,
        search: str = "",
        before: Cursor | None = None,
    ) -> list[Conversation]:
        self._require_manage(principal)
        return self._repo.list_conversations(
            principal, subject_ref, limit, search=search, before=before
        )

    def rename_conversation(
        self, principal: TenantPrincipal, conversation_id: UUID, title: str
    ) -> Conversation:
        self._require_manage(principal)
        renamed = self._repo.rename_conversation(
            principal, conversation_id, title, unnamed_only=False
        )
        if renamed is None:
            raise TenantNotFoundError
        return renamed

    def name_from_message(
        self, principal: TenantPrincipal, conversation_id: UUID, content: str
    ) -> None:
        """Names a chat that has no name. The message is stored already, so a failure here does not
        concern its sender."""
        self._require_manage(principal)
        name = chat_name(content)
        if name is not None:
            with suppress(InfrastructureUnavailableError):  # also while ch1_0001 is not applied
                self._repo.rename_conversation(principal, conversation_id, name, unnamed_only=True)

    def delete_conversation(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        erase: Callable[[Any], None] | None = None,
    ) -> None:
        self._require_owner(principal)
        if not self._repo.delete_conversation(principal, conversation_id, erase):
            raise TenantNotFoundError

    def add_message(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        data: MessageCreate,
        source: MessageSource | None = None,
    ) -> Message:
        return self.add_message_ex(principal, conversation_id, data, source)[0]

    def add_message_ex(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        data: MessageCreate,
        source: MessageSource | None = None,
        fence: ClaimFence | None = None,
        attach: Callable[[Any, Message, bool], None] | None = None,
    ) -> tuple[Message, bool]:
        """The message and whether it was created (False: an idempotent replay). ``attach`` runs in
        the same transaction that stores the message (see ``MemoryRepository.add_message_ex``)."""
        self._require_manage(principal)
        self._require_agent(principal, data.agent_id)
        if data.agent_id is not None and data.role.value != "agent":
            raise InvalidReferenceError  # only an agent's message names an agent
        stored = self._repo.add_message_ex(principal, conversation_id, data, source, fence, attach)
        if stored is None:
            raise TenantNotFoundError
        return stored

    def messages(
        self, principal: TenantPrincipal, conversation_id: UUID, limit: int, before_seq: int | None
    ) -> list[Message]:
        self.get_conversation(principal, conversation_id)  # authorization and existence
        return self._repo.recent_messages(principal, conversation_id, limit, before_seq)

    # ------------------------------------------------------------------ events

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
    ) -> ConversationEvent:
        self._require_manage(principal)
        event = self._repo.append_event(
            principal,
            conversation_id,
            type,
            message_id=message_id,
            task_id=task_id,
            data=data,
            dedupe_key=dedupe_key,
            fence=fence,
        )
        if event is None:
            raise TenantNotFoundError
        return event

    def list_events(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID | None,
        after_seq: int = 0,
        limit: int = 100,
        task_id: UUID | None = None,
    ) -> list[ConversationEvent]:
        """The conversation's events (404 unless it is the tenant's) or the tenant feed."""
        self._require_manage(principal)
        if conversation_id is not None:
            self.get_conversation(principal, conversation_id)
        return self._repo.list_events(
            principal,
            conversation_id=conversation_id,
            after_seq=max(after_seq, 0),
            limit=min(max(limit, 1), 500),
            task_id=task_id,
        )

    # ------------------------------------------------------------------ summaries

    def put_summary(
        self, principal: TenantPrincipal, conversation_id: UUID, data: SummaryCreate
    ) -> Summary:
        """Write or REGENERATE the conversation's summary. The text is the caller's; the server
        checks that every message it cites exists in this conversation and keeps the citations."""
        self.get_conversation(principal, conversation_id)
        if self._repo.count_messages(principal, conversation_id, data.source_message_ids) != len(
            data.source_message_ids
        ):
            raise InvalidReferenceError
        summary = self._repo.put_summary(principal, conversation_id, data)
        if summary is None:
            raise TenantNotFoundError
        return summary

    def get_summary(self, principal: TenantPrincipal, conversation_id: UUID) -> Summary:
        self.get_conversation(principal, conversation_id)
        summary = self._repo.get_summary(principal, conversation_id)
        if summary is None:
            raise TenantNotFoundError
        return summary

    # ------------------------------------------------------------------ context

    def context(self, principal: TenantPrincipal, request: ContextRequest) -> ContextBundle:
        """Structured context for an agent working for this principal. Lists, not prose: each item
        keeps its provenance, conflicts are reported apart, summaries are marked as non-facts."""
        self._require_agent(principal, request.agent_id)
        limit = request.memory_limit
        business = self._repo.search_memories(
            principal, MemoryCategory.BUSINESS, None, request.query, limit
        )
        conflicts = self._repo.list_conflicts(principal, MemoryCategory.BUSINESS, None, limit)
        customer: list[Memory] = []
        recent: list[Message] = []
        relevant: list[Message] = []
        summary: Summary | None = None
        if self._can_manage(principal):
            subject = request.subject_ref
            if request.conversation_id is not None:
                conversation = self.get_conversation(principal, request.conversation_id)
                if subject is not None and conversation.subject_ref != subject:
                    raise TenantNotFoundError  # another subject's conversation is not found
                subject = conversation.subject_ref
                recent = self._repo.recent_messages(
                    principal, conversation.id, request.recent_limit, None
                )
                summary = self._repo.get_summary(principal, conversation.id)
            if subject is not None:
                customer = self._repo.search_memories(
                    principal, MemoryCategory.CUSTOMER, subject, request.query, limit
                )
                conflicts += self._repo.list_conflicts(
                    principal, MemoryCategory.CUSTOMER, subject, limit
                )
                if request.query is not None and request.history_limit > 0:
                    seen = {m.id for m in recent}
                    relevant = [
                        m
                        for m in self._repo.search_messages(
                            principal,
                            subject,
                            request.query,
                            request.history_limit,
                            request.conversation_id,
                        )
                        if m.id not in seen
                    ]
        return ContextBundle(
            recent_messages=[message_out(m) for m in recent],
            business_memories=[memory_out(m) for m in business],
            customer_memories=[memory_out(m) for m in customer],
            relevant_messages=[message_out(m) for m in relevant],
            conflicts=[
                ConflictOut(claim=memory_out(c), established=memory_out(e)) for c, e in conflicts
            ],
            summary=summary_out(summary) if summary else None,
        )
