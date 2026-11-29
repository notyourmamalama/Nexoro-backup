# ruff: noqa: E501 - long lines are prose and SQL text
"""File records, extractions and what the API returns (migration ``fl1_0001``).

``FileRecord`` is the stored row (it carries the storage key, which is never sent to a client);
``FileOut`` is the public view: an id, a safe name, a size, a status.
"""

from datetime import datetime
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

FileStatus = Literal[
    "uploaded", "validating", "processing", "ready", "partial", "failed", "unsupported", "removed"
]
Direction = Literal["inbound", "generated"]
# ``ready``: every page was read. ``partial``: usable, but known to be incomplete (the reason is the
# file's error_code). Both are readable by the Lead; only ``ready`` claims the whole document.
READABLE: Final = frozenset({"ready", "partial"})
FINAL_STATUSES: Final = frozenset({"ready", "partial", "failed", "unsupported"})

# What the customer reads for a failed or unsupported file. The code is the stable part.
ERROR_TEXT: Final = {
    "malformed_pdf": "This PDF could not be opened: it looks damaged or is not a real PDF.",
    "encrypted_pdf": "This PDF is password-protected, so it cannot be read.",
    "no_text_layer": (
        "This PDF has no extractable text (it may be a scan). Reading scanned documents "
        "is not supported yet."
    ),
    "empty_document": "This file contains no readable text.",
    "invalid_encoding": "This text file is not valid UTF-8 text.",
    "integrity_mismatch": "The stored file no longer matches what was uploaded.",
    "storage_unavailable": "The stored file could not be read. Please upload it again.",
    "extraction_failed": "The text could not be extracted from this file.",
    "too_large_text": "This file holds more text than can be analysed.",
    # why a file is only PARTLY read (status partial)
    "repaired_structure": "This PDF is damaged and had to be repaired to be read, so some of its content may be missing.",
    "pages_unreadable": "Some pages of this PDF could not be read; their content is missing.",
    "page_limit": "This document is longer than the supported limit, so only its first pages were read.",
    "text_limit": "This document holds more text than can be analysed, so only its first pages were read.",
    "time_limit": "Reading this document took too long, so only its first pages were read.",
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FileRecord(_Model):
    id: UUID
    tenant_id: UUID
    conversation_id: UUID
    message_id: UUID | None
    task_id: UUID | None
    created_by: UUID
    direction: Direction
    original_filename: str
    storage_key: str
    mime_type: str
    size_bytes: int
    sha256: str
    status: FileStatus
    error_code: str | None
    created_at: datetime
    updated_at: datetime


class FileOut(_Model):
    id: UUID
    conversation_id: UUID
    message_id: UUID | None
    task_id: UUID | None
    direction: Direction
    filename: str
    mime_type: str
    size_bytes: int
    status: FileStatus
    error_code: str | None
    status_text: str | None  # the customer-facing reason when failed or unsupported
    created_at: datetime


def file_out(record: FileRecord) -> FileOut:
    return FileOut(
        id=record.id,
        conversation_id=record.conversation_id,
        message_id=record.message_id,
        task_id=record.task_id,
        direction=record.direction,
        filename=record.original_filename,
        mime_type=record.mime_type,
        size_bytes=record.size_bytes,
        status=record.status,
        error_code=record.error_code,
        status_text=(
            ERROR_TEXT.get(record.error_code or "", None)
            if record.status in ("failed", "unsupported", "partial")
            else "This file was removed."
            if record.status == "removed"
            else None
        ),
        created_at=record.created_at,
    )


class NewFile(_Model):
    id: UUID
    conversation_id: UUID
    task_id: UUID | None
    direction: Direction
    original_filename: str
    storage_key: str
    mime_type: str
    size_bytes: int
    sha256: str
    status: FileStatus


class Page(_Model):
    page: int  # the ORIGINAL page number (PDF) or section number (text)
    text: str


class Extraction(_Model):
    file_id: UUID
    tenant_id: UUID
    status: Literal["ready", "partial", "failed", "unsupported"]
    page_count: int
    char_count: int
    pages: list[Page]
    metadata: dict[str, Any]
    error_code: str | None
    extractor: str
