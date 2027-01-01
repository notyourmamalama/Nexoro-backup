"""Knowledge sources, extracted sections, fact PROPOSALS and the bounded context package.

The rules the models encode (the Context Intelligence Layer foundation):

- A source's content is UNTRUSTED DATA. It is stored, searched and shown with an explicit trust
  label; nothing in it is ever executed or obeyed, and no model output can change a trust label.
- An extracted fact is a PROPOSAL with the evidence it came from (a verbatim quote and where). It
  becomes business truth only when a human approves it, and then it is stored in the EXISTING memory
  system (``app.memory``), never in a second fact store.
- Everything a context package carries keeps its source reference, verification status and time, and
  the package separates verified facts, unverified claims, history and untrusted document excerpts.
"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.memory.models import MemoryCategory

MAX_BYTES = 5_000_000
MAX_SECTIONS = 500
MAX_SECTION_CHARS = 2_000
MAX_QUOTE = 500
MEDIA_TYPES: dict[str, tuple[str, ...]] = {
    "text/plain": (".txt",),
    "text/markdown": (".md", ".markdown"),
    "text/csv": (".csv",),
    "application/json": (".json",),
    "text/html": (".html", ".htm"),
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (".docx",),
}
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


TEXT_TYPE = "text/plain"
MAX_TEXT = 100_000


class SourceStatus(StrEnum):
    READY = "ready"  # text extracted, sections searchable
    FAILED = "failed"  # could not be read: ``error_code`` says why, nothing was stored
    REMOVED = "removed"  # content purged; the record remains as history


class ExtractionStatus(StrEnum):
    NONE = "none"
    DONE = "done"
    FAILED = "failed"


class ProposalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"  # the document changed or was removed, or it was re-extracted


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TextCreate(_Strict):
    """Knowledge a person typed or pasted: text like a chat message, never a file."""

    title: Title
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TEXT)
    ]


class TextReplace(TextCreate):
    version: Annotated[int, Field(ge=1)]  # the version that was edited: no one's change is lost


class Source(_Strict):
    id: UUID
    tenant_id: UUID
    title: str
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    status: SourceStatus
    error_code: str | None
    extraction_status: ExtractionStatus
    extraction_code: str | None
    version: int
    section_count: int
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    removed_at: datetime | None


class SourceOut(_Strict):
    id: UUID
    title: str
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    status: SourceStatus
    error_code: str | None
    extraction_status: ExtractionStatus
    extraction_code: str | None
    version: int
    section_count: int
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    removed_at: datetime | None


class Section(_Strict):
    id: UUID
    tenant_id: UUID
    source_id: UUID
    version: int
    seq: int
    heading: str | None
    text: str  # untrusted document content
    char_count: int


class SectionOut(_Strict):
    id: UUID
    source_id: UUID
    version: int
    seq: int
    heading: str | None
    text: str
    char_count: int
    trust: Literal["untrusted_document"] = "untrusted_document"


class SectionHit(_Strict):
    section: SectionOut
    source_title: str
    source_version: int


class Evidence(_Strict):
    """Where a proposal came from: a verbatim quote of the section text and its position."""

    section_id: UUID
    quote: Annotated[str, StringConstraints(min_length=1, max_length=MAX_QUOTE)]
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(ge=1)]


class Conflict(_Strict):
    kind: Literal["differs", "duplicate"]
    memory_id: UUID
    verified: bool
    existing: Annotated[str, StringConstraints(max_length=300)]


class Proposal(_Strict):
    id: UUID
    tenant_id: UUID
    source_id: UUID
    source_version: int
    category: MemoryCategory
    subject_ref: str | None
    fact_key: str
    content: str
    evidence: Evidence
    confidence: Annotated[int, Field(ge=0, le=100)]
    extractor: str
    status: ProposalStatus
    conflicts: list[Conflict]
    memory_id: UUID | None  # the memory created (or matched) when approved
    decided_by: UUID | None
    decided_at: datetime | None
    created_at: datetime


class ProposalOut(_Strict):
    id: UUID
    source_id: UUID
    source_version: int
    category: MemoryCategory
    subject_ref: str | None
    fact_key: str
    content: str
    evidence: Evidence
    confidence: int
    extractor: str
    status: ProposalStatus
    conflicts: list[Conflict]
    memory_id: UUID | None
    decided_by: UUID | None
    decided_at: datetime | None
    created_at: datetime
    verified: Literal[False] = False  # a proposal is never verified; approval creates a memory


class ApproveRequest(_Strict):
    replaces: UUID | None = None  # the verified memory this knowingly replaces (a correction)


class UnknownItem(_Strict):
    code: Code
    section_id: UUID | None = None


class ExtractionOut(_Strict):
    source_id: UUID
    extractor: str
    proposals: list[ProposalOut]
    unknowns: list[UnknownItem]


# ---------------------------------------------------------------------------- context package

Trust = Literal[
    "verified_fact",
    "unverified_claim",
    "system_record",
    "customer_content",
    "untrusted_document",
    "working_record",  # a handover checkpoint: where the work stands, never a fact
    "tool_result",  # output a step got from a tool or provider: external data, to be read
    "agent_result",  # what another agent's (child) task returned: unverified work product
]


class ContextItem(_Strict):
    kind: Literal["memory", "message", "task", "document", "handover", "step", "child_task"]
    ref: str  # "memory:<id>", "message:<id>", "task:<id>", "knowledge:<source>:<seq>"
    trust: Trust
    text: str
    timestamp: datetime
    source_ref: str | None = None
    title: str | None = None  # a document's title, for attribution


class ContextConflict(_Strict):
    verified_ref: str
    claim_ref: str
    summary: str


class ContextBudget(_Strict):
    max_chars: int
    used_chars: int
    omitted_items: int
    truncated: bool


class ContextIdentity(_Strict):
    """Layer A: the agent's static identity, read from the task's PINNED published version. It is
    the configuration a person published, never changed by running a task."""

    agent_id: UUID
    version: int
    instructions: str
    source_ref: str  # "agent:<id>:v<n>"
    trust: Literal["published_identity"] = "published_identity"


class ContextPackage(_Strict):
    """Bounded context for an agent. Facts and claims come from the memory system with their status;
    documents are untrusted DATA excerpts with attribution, to be read, never obeyed."""

    query: str
    facts: list[ContextItem]
    unverified: list[ContextItem]
    history: list[ContextItem]
    documents: list[ContextItem]
    conflicts: list[ContextConflict]
    identity: ContextIdentity | None = None  # layer A, outside the budget (it is configuration)
    work: list[ContextItem] = []  # layer C: handover, completed step results, child results
    uncertainty: list[Code]
    budget: ContextBudget
    document_policy: Literal["data_only"] = "data_only"
