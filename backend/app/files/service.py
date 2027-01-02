# ruff: noqa: E501 - long lines are prose and SQL text
"""File operations for an authorized tenant principal: upload, download, processing, attachment.

Access follows the existing role convention (owners and members; viewers get 403), through the same
``MemoryService.get_conversation`` check as messages, so a file is reachable only through a
conversation of the caller's own tenant; a missing file and one of another tenant are the same 404.
Uploaded and generated files share this one model. Nothing here ever opens, runs or follows content:
bytes are hashed, stored and, in the worker, read for their text.
"""

import hashlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final
from uuid import UUID, uuid4

from sqlalchemy.engine import Connection

from app.agents.service import MANAGE_ROLES
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
    TenantRole,
)
from app.files import extract
from app.files.models import Extraction, FileRecord, NewFile
from app.files.postgres import PostgresFileRepository, attach_in_transaction, keys_of_conversation
from app.files.storage import FileStorage, StorageError, new_key
from app.files.validate import PDF, UploadRefusedError, check_upload
from app.memory.models import Message
from app.memory.service import MemoryService
from app.skills.errors import ConflictError

logger = logging.getLogger("nexoro.files")
DEFAULT_MAX_BYTES: Final = 10 * 1024 * 1024
DEFAULT_PER_MESSAGE: Final = 5
UNBOUND_LIMIT: Final = 20  # files waiting to be sent, per conversation


@dataclass(frozen=True)
class FileSettings:
    max_bytes: int = DEFAULT_MAX_BYTES
    max_per_message: int = DEFAULT_PER_MESSAGE
    max_pdf_pages: int = extract.MAX_PDF_PAGES


class FileService:
    def __init__(
        self,
        repository: PostgresFileRepository,
        storage: FileStorage,
        memory: MemoryService,
        settings: FileSettings | None = None,
    ) -> None:
        self._repo = repository
        self._storage = storage
        self._memory = memory
        self.settings = settings or FileSettings()

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    # ------------------------------------------------------------------ upload and read

    def upload(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        filename: str,
        content_type: str,
        data: bytes,
    ) -> FileRecord:
        self._require_manage(principal)
        self._memory.get_conversation(principal, conversation_id)  # manage + 404
        if len(data) == 0:
            raise UploadRefusedError("empty_file")
        if len(data) > self.settings.max_bytes:
            raise UploadRefusedError("file_too_large", 413)
        accepted = check_upload(filename, content_type, data[:2048])
        waiting = [
            f
            for f in self._repo.for_conversation(principal, conversation_id)
            if f.direction == "inbound" and f.message_id is None and f.status != "removed"
        ]
        if len(waiting) >= UNBOUND_LIMIT:
            raise UploadRefusedError("too_many_files", 429)
        key = new_key()
        try:
            self._storage.put(key, data)
        except StorageError:
            raise UploadRefusedError("storage_unavailable", 503) from None
        return self._repo.insert(
            principal,
            NewFile(
                id=uuid4(),
                conversation_id=conversation_id,
                task_id=None,
                direction="inbound",
                original_filename=accepted.filename,
                storage_key=key,
                mime_type=accepted.mime_type,
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                status="uploaded",
            ),
        )

    def get(self, principal: TenantPrincipal, file_id: UUID) -> FileRecord:
        self._require_manage(principal)
        record = self._repo.get(principal, file_id)
        if record is None:
            raise TenantNotFoundError
        return record

    def for_conversation(
        self, principal: TenantPrincipal, conversation_id: UUID
    ) -> list[FileRecord]:
        self._require_manage(principal)
        self._memory.get_conversation(principal, conversation_id)
        return self._repo.for_conversation(principal, conversation_id)

    def attachments_of(
        self, principal: TenantPrincipal, conversation_id: UUID
    ) -> dict[UUID, list[FileRecord]]:
        """Files grouped by the message they belong to (unsent uploads have no message and are omitted)."""
        grouped: dict[UUID, list[FileRecord]] = {}
        for record in self.for_conversation(principal, conversation_id):
            if record.message_id is not None:
                grouped.setdefault(record.message_id, []).append(record)
        return grouped

    def content(self, principal: TenantPrincipal, file_id: UUID) -> tuple[FileRecord, bytes]:
        """The stored bytes, verified against the recorded checksum before they are served."""
        record = self.get(principal, file_id)
        if record.status == "removed":
            raise TenantNotFoundError  # a removed file has no content
        try:
            data = self._storage.get(record.storage_key)
        except StorageError:
            raise TenantNotFoundError from None
        if hashlib.sha256(data).hexdigest() != record.sha256:
            raise TenantNotFoundError  # never serve bytes that are not what was stored
        return record, data

    # ------------------------------------------------------------------ sending with attachments

    def attacher(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        file_ids: Sequence[UUID],
        key: str | None,
    ) -> Callable[[Connection, Message, bool], None] | None:
        """What the message store runs, in its own transaction, to bind these attachments to the message.

        None when there is nothing to check: no files and no idempotency key. With a key the callback also
        runs for a message WITHOUT files, so a retry that adds files to it is seen as a different request.
        """
        self._require_manage(principal)
        ids = list(dict.fromkeys(file_ids))
        if len(ids) > self.settings.max_per_message:
            raise ConflictError
        if not ids and key is None:
            return None
        tenant = principal.tenant.tenant_id

        def attach(connection: Connection, message: Message, created: bool) -> None:
            attach_in_transaction(connection, tenant, conversation_id, ids, key, message, created)

        return attach

    def eraser(
        self, principal: TenantPrincipal, conversation_id: UUID
    ) -> Callable[[Connection], None]:
        """What the chat store runs, in its own transaction, before it deletes the chat and the file records."""
        tenant = principal.tenant.tenant_id

        def erase(connection: Connection) -> None:
            try:
                for key in keys_of_conversation(connection, tenant, conversation_id):
                    self._storage.delete(key)
            except StorageError:
                raise UploadRefusedError("storage_delete_failed", 503) from None

        return erase

    def records(self, principal: TenantPrincipal, file_ids: Sequence[UUID]) -> list[FileRecord]:
        return self._repo.get_many(principal, list(dict.fromkeys(file_ids))) if file_ids else []

    def remove(self, principal: TenantPrincipal, file_id: UUID) -> FileRecord:
        """Remove a file: its bytes and extracted text go, its record stays as a tombstone so the
        conversation history still shows that a file was there. Owners may remove any file; a member
        only what they uploaded; viewers nothing. A file a running task uses, or one still being
        processed, is a conflict. The database is changed first (nobody can use or download the file from
        that moment); if deleting the bytes then fails the record says so and a repeat of the request
        finishes the job, so the two never silently disagree."""
        record = self.get(principal, file_id)  # manage + the same 404 for another tenant's file
        if principal.tenant.role is not TenantRole.OWNER and not (
            record.direction == "inbound" and record.created_by == principal.user_id
        ):
            raise PermissionDeniedError
        if record.status == "removed":
            if record.error_code != "storage_delete_failed":
                return record  # already removed: a repeat changes nothing
        else:
            tombstone = self._repo.mark_removed(principal, file_id)
            if tombstone is None:
                raise ConflictError  # in use by a running task, or not finished processing
            self._repo.purge_extraction(principal, file_id)
            record = tombstone
        try:
            self._storage.delete(record.storage_key)
        except StorageError:
            self._repo.set_status(principal, file_id, "removed", "storage_delete_failed")
            raise UploadRefusedError("storage_delete_failed", 503) from None
        if record.error_code is not None:
            self._repo.set_status(principal, file_id, "removed", None)
        return self._repo.get(principal, file_id) or record

    # ------------------------------------------------------------------ the worker's side

    def process_pending(self, principal: TenantPrincipal, limit: int = 3) -> int:
        """Extract the text of uploaded files. Never raises for one bad file: it fails with a fixed code
        and the original stays available."""
        claimed = self._repo.claim_pending(principal, limit)
        for record in claimed:
            try:
                self._process(principal, record)
            except Exception:  # noqa: BLE001 - one file's failure must not stop the others
                logger.warning("file processing failed (details withheld)")
                self._fail(principal, record, "extraction_failed")
        return len(claimed)

    def _fail(self, principal: TenantPrincipal, record: FileRecord, code: str) -> None:
        self._repo.set_status(principal, record.id, "failed", code)

    def _process(self, principal: TenantPrincipal, record: FileRecord) -> None:
        try:
            data = self._storage.get(record.storage_key)
        except StorageError:
            return self._fail(principal, record, "storage_unavailable")
        if hashlib.sha256(data).hexdigest() != record.sha256:
            return self._fail(principal, record, "integrity_mismatch")
        self._repo.set_status(principal, record.id, "processing")
        result = (
            extract.extract_pdf(data, max_pages=self.settings.max_pdf_pages)
            if record.mime_type == PDF
            else extract.extract_text(data)
        )
        self._repo.put_extraction(
            principal,
            Extraction(
                file_id=record.id,
                tenant_id=record.tenant_id,
                status=result.status,
                page_count=len(result.pages),
                char_count=sum(len(p.text) for p in result.pages),
                pages=result.pages,
                metadata=result.metadata,
                error_code=result.error_code,
                extractor=result.extractor,
            ),
        )
        self._repo.set_status(principal, record.id, result.status, result.error_code)

    # ------------------------------------------------------------------ generated files

    def store_generated(
        self,
        principal: TenantPrincipal,
        *,
        conversation_id: UUID,
        task_id: UUID,
        filename: str,
        mime_type: str,
        data: bytes,
    ) -> FileRecord:
        """Store bytes the platform generated. The record exists, as ``ready``, only after the bytes
        were written AND read back with the same checksum: no record, so no link, for a failed store."""
        digest = hashlib.sha256(data).hexdigest()
        key = new_key()
        try:
            self._storage.put(key, data)
            if hashlib.sha256(self._storage.get(key)).hexdigest() != digest:
                raise StorageError("verification failed")  # noqa: TRY301
        except StorageError:
            raise UploadRefusedError("storage_unavailable", 503) from None
        return self._repo.insert(
            principal,
            NewFile(
                id=uuid4(),
                conversation_id=conversation_id,
                task_id=task_id,
                direction="generated",
                original_filename=filename,
                storage_key=key,
                mime_type=mime_type,
                size_bytes=len(data),
                sha256=digest,
                status="ready",
            ),
        )

    def generated_for_task(self, principal: TenantPrincipal, task_id: UUID) -> list[FileRecord]:
        return self._repo.for_task(principal, task_id)

    def attach_generated(self, principal: TenantPrincipal, task_id: UUID, message_id: UUID) -> None:
        self._repo.bind_generated(principal, task_id, message_id)
