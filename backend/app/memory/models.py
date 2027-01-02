"""Memory records, conversations, messages, summaries and the structured context bundle.

Design rules that the models encode:

- A fact is an INDIVIDUAL record with provenance (``source_kind``, ``source_ref``), a verification
  status and an optional confidence. A summary is a separate convenience object that points at the
  messages it was made from and is never a fact (``verified`` is always ``False``).
- ``subject_ref`` is an opaque, tenant-scoped string chosen by the integrator (a customer number, a
  user id, a task id). There is no customer table to depend on; nothing here resolves the reference.
- Content an AI inferred (``agent_inferred``) can never be created or corrected as ``verified``.
- Nothing carries a tenant id in a request: the tenant always comes from the verified principal.
"""

import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.files.models import FileOut
from app.workspace_names import WorkspaceName

SUBJECT_PATTERN = r"^[A-Za-z0-9._:@-]{1,128}$"
MAX_METADATA_BYTES = 4_000
MAX_CONTENT = 4_000
MAX_MESSAGE = 16_000

IdempotencyKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,128}$")]
SubjectRef = Annotated[str, StringConstraints(pattern=SUBJECT_PATTERN)]
FactKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,99}$")]
Content = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_CONTENT)
]
SourceRef = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Query = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


def _plain_json_object(value: dict[str, Any]) -> dict[str, Any]:
    try:
        size = len(json.dumps(value, separators=(",", ":"), allow_nan=False))
    except (TypeError, ValueError):
        raise ValueError("metadata must be plain JSON") from None
    if size > MAX_METADATA_BYTES:
        raise ValueError(f"metadata is limited to {MAX_METADATA_BYTES} bytes")
    return value


Metadata = Annotated[dict[str, Any], AfterValidator(_plain_json_object)]


class MemoryCategory(StrEnum):
    BUSINESS = "business"  # policies, pricing, services, hours, preferences: no subject
    CUSTOMER = "customer"  # facts about one subject
    TASK = "task"  # progress and decisions of one task; ``subject_ref`` is the task reference


class SourceKind(StrEnum):
    USER_STATED = "user_stated"  # a person with authority said or entered it
    IMPORTED = "imported"  # loaded from a system of record
    CONVERSATION = "conversation"  # taken from a message, not yet confirmed
    AGENT_INFERRED = "agent_inferred"  # an AI's assumption


class Verification(StrEnum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"


class MemoryStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class MessageRole(StrEnum):
    CUSTOMER = "customer"
    STAFF = "staff"
    AGENT = "agent"
    SYSTEM = "system"


class ConversationEventType(StrEnum):
    CREATED = "conversation.created"
    MESSAGE_ADDED = "message.added"
    TURN_REQUESTED = "turn.requested"  # a task was created to answer a message
    TURN_REPLIED = "turn.replied"  # the agent's reply message was stored
    TURN_FAILED = "turn.failed"  # the task answering the turn ended failed


class _Strict(BaseModel):
    # Unknown fields are refused: a body can never smuggle in ``tenant_id``, ``id`` or a status.
    model_config = ConfigDict(extra="forbid", frozen=True)


def _check_provenance(source: SourceKind, verification: Verification | None) -> Verification:
    """Unset means verified only for a person's own statement or a system import."""
    if verification is None:
        return (
            Verification.VERIFIED
            if source in (SourceKind.USER_STATED, SourceKind.IMPORTED)
            else Verification.UNVERIFIED
        )
    if source is SourceKind.AGENT_INFERRED and verification is Verification.VERIFIED:
        raise ValueError("an agent's inference cannot be recorded as verified")
    return verification


def _in_the_future(value: datetime | None) -> datetime | None:
    if value is not None and (value.tzinfo is None or value <= datetime.now(UTC)):
        raise ValueError("expires_at must be a timezone-aware time in the future")
    return value


class MemoryContent(_Strict):
    content: Content
    source_kind: SourceKind
    source_ref: SourceRef | None = None
    verification: Verification | None = None  # None: derived from the source
    confidence: Annotated[int, Field(ge=0, le=100)] | None = None
    expires_at: Annotated[datetime | None, AfterValidator(_in_the_future)] = None

    @model_validator(mode="after")
    def _provenance(self) -> Self:
        object.__setattr__(
            self, "verification", _check_provenance(self.source_kind, self.verification)
        )
        return self


class MemoryCreate(MemoryContent):
    category: MemoryCategory
    subject_ref: SubjectRef | None = None
    fact_key: FactKey | None = None  # facts with the same key about the same subject can conflict
    replaces: UUID | None = None  # explicit correction of a verified fact (see the service)

    @model_validator(mode="after")
    def _subject(self) -> Self:
        if self.category is MemoryCategory.BUSINESS and self.subject_ref is not None:
            raise ValueError("business memory has no subject")
        if self.category is not MemoryCategory.BUSINESS and self.subject_ref is None:
            raise ValueError("customer and task memory need a subject_ref")
        return self


class MemoryCorrect(MemoryContent):
    """A correction: the same fact, new content. The old record is archived, not overwritten."""


class Memory(_Strict):
    id: UUID
    tenant_id: UUID
    category: MemoryCategory
    subject_ref: str | None
    fact_key: str | None
    content: str
    source_kind: SourceKind
    source_ref: str | None
    verification: Verification
    confidence: int | None
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None
    status: MemoryStatus
    archived_at: datetime | None
    archived_reason: str | None
    supersedes: UUID | None
    conflicts_with: UUID | None  # an unverified claim that disagrees with this active fact


class MemoryOut(_Strict):
    id: UUID
    category: MemoryCategory
    subject_ref: str | None
    fact_key: str | None
    content: str
    source_kind: SourceKind
    source_ref: str | None
    verification: Verification
    confidence: int | None
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None
    status: MemoryStatus
    archived_at: datetime | None
    archived_reason: str | None
    supersedes: UUID | None
    conflicts_with: UUID | None


# ------------------------------------------------------------------------------ conversations


class ConversationCreate(_Strict):
    agent_id: UUID | None = None
    subject_ref: SubjectRef | None = None
    title: Title | None = None
    metadata: Metadata = {}


class ConversationRename(_Strict):
    title: WorkspaceName  # the same rule: 1 to 80 characters, none of them hidden


class Conversation(_Strict):
    id: UUID
    tenant_id: UUID
    agent_id: UUID | None
    subject_ref: str | None
    title: str | None
    metadata: dict[str, Any]
    message_count: int
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    last_message_at: datetime | None


class ConversationOut(_Strict):
    id: UUID
    agent_id: UUID | None
    subject_ref: str | None
    title: str | None
    metadata: dict[str, Any]
    message_count: int
    created_at: datetime
    last_message_at: datetime | None


class MessageCreate(_Strict):
    role: MessageRole
    content: Annotated[str, StringConstraints(min_length=1, max_length=MAX_MESSAGE)]
    agent_id: UUID | None = None  # the agent that wrote it, for role=agent
    idempotency_key: IdempotencyKey | None = None  # a retry with the same key stores nothing new

    @field_validator("content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("a message cannot be blank")
        return value  # the original text is kept exactly as sent


class Message(_Strict):
    id: UUID
    tenant_id: UUID
    conversation_id: UUID
    seq: int
    role: MessageRole
    agent_id: UUID | None
    content: str
    created_by: UUID
    created_at: datetime
    task_id: UUID | None = None  # provenance of an agent reply
    step_id: UUID | None = None


class MessageOut(_Strict):
    attachments: list[FileOut] = []
    id: UUID
    conversation_id: UUID
    seq: int
    role: MessageRole
    agent_id: UUID | None
    content: str
    created_at: datetime
    task_id: UUID | None = None
    step_id: UUID | None = None


class MessageSource(_Strict):
    """The task step an agent's reply came from."""

    task_id: UUID
    step_id: UUID


class TurnCreate(_Strict):
    attachment_ids: Annotated[list[UUID], Field(max_length=10)] = []
    content: Annotated[str, StringConstraints(min_length=1, max_length=MAX_MESSAGE)]
    role: Literal["customer", "staff"] = "staff"
    idempotency_key: IdempotencyKey | None = None

    @field_validator("content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("a message cannot be blank")
        return value


class TurnOut(_Strict):
    message: MessageOut
    task_id: UUID | None
    replayed: bool


class ConversationEvent(_Strict):
    seq: int
    tenant_id: UUID
    conversation_id: UUID
    type: ConversationEventType
    message_id: UUID | None
    task_id: UUID | None
    actor_id: UUID | None
    data: dict[str, Any]
    created_at: datetime


class ConversationEventOut(_Strict):
    seq: int
    conversation_id: UUID
    type: ConversationEventType
    message_id: UUID | None
    task_id: UUID | None
    actor_id: UUID | None
    data: dict[str, Any]
    created_at: datetime


MAX_SUMMARY_SOURCES = 200


class SummaryCreate(_Strict):
    """A summary written by the caller (a person or an agent) from specific messages."""

    content: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_CONTENT)
    ]
    source_message_ids: Annotated[list[UUID], Field(min_length=1, max_length=MAX_SUMMARY_SOURCES)]

    @field_validator("source_message_ids")
    @classmethod
    def _distinct(cls, ids: list[UUID]) -> list[UUID]:
        if len(set(ids)) != len(ids):
            raise ValueError("source_message_ids must be distinct")
        return ids


class Summary(_Strict):
    conversation_id: UUID
    tenant_id: UUID
    content: str
    source_message_ids: list[UUID]
    revision: int
    created_by: UUID
    created_at: datetime
    updated_at: datetime


class SummaryOut(_Strict):
    """A convenience view. It is never a fact: ``verified`` is always false and the originals it
    points at remain the source of truth."""

    kind: Literal["summary"] = "summary"
    verified: Literal[False] = False
    conversation_id: UUID
    content: str
    source_message_ids: list[UUID]
    revision: int
    created_at: datetime
    updated_at: datetime


# ------------------------------------------------------------------------------ context


class ContextRequest(_Strict):
    agent_id: UUID | None = (
        None  # must exist in the tenant; access never depends on which agent asks
    )
    conversation_id: UUID | None = None
    subject_ref: SubjectRef | None = None
    query: Query | None = None
    recent_limit: Annotated[int, Field(ge=1, le=50)] = 10
    memory_limit: Annotated[int, Field(ge=1, le=50)] = 10
    history_limit: Annotated[int, Field(ge=0, le=20)] = 5


class ConflictOut(_Strict):
    """An unverified claim that disagrees with an active fact. Neither is chosen for the caller."""

    claim: MemoryOut
    established: MemoryOut


class ContextBundle(_Strict):
    """Structured context, one list per kind, each item with its provenance. Nothing is merged
    into prose; the caller decides what to put in a prompt."""

    recent_messages: list[MessageOut]
    business_memories: list[MemoryOut]
    customer_memories: list[MemoryOut]
    relevant_messages: list[MessageOut]
    conflicts: list[ConflictOut]
    summary: SummaryOut | None
