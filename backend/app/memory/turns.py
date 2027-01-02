# ruff: noqa: E501 - long lines are prose and SQL text
"""Conversational turns: a message in a conversation that has an agent becomes a task whose model
step answers it, and the answer is stored back as an ``agent`` message exactly once.

- ``send_turn`` stores the message (idempotent on its key), then creates ONE task through the
  ordinary ``TaskService`` (idempotent on ``turn:<message id>``) and records ``turn.requested``. The
  task never gets a tool: ``tool_scope`` is always empty, so a customer's text cannot reach one.
- ``record_reply`` / ``record_failure`` are what the task runner calls. The reply carries the key
  ``reply:<task>:<step>``, so a retried or resumed step stores nothing twice, and
  ``turn.replied`` is written once per reply even if an earlier call stopped between the message
  and its event.
- Events hold ids and small scalars only, never message content.
"""

import re
from collections.abc import Mapping
from uuid import UUID

from pydantic import ValidationError

from app.core.security.contracts import TenantNotFoundError, TenantPrincipal
from app.files.models import FileOut, file_out
from app.files.service import FileService
from app.memory.models import (
    MAX_MESSAGE,
    ConversationEvent,
    ConversationEventType,
    MessageCreate,
    MessageRole,
    MessageSource,
    TurnCreate,
    TurnOut,
)
from app.memory.repository import ClaimFence
from app.memory.service import MemoryService, message_out
from app.skills.errors import ConflictError
from app.tasks.models import StepCreate, Task, TaskCreate
from app.tasks.service import TaskService

MAX_PROMPT = 20_000  # ModelStepSpec.prompt


class TurnService:
    def __init__(
        self,
        memory: MemoryService,
        tasks: TaskService | None = None,
        files: FileService | None = None,
    ) -> None:
        self._memory = memory
        self._tasks = tasks
        self._files = files

    # ------------------------------------------------------------------ the request side

    def send_turn(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        data: TurnCreate,
        tier_aliases: Mapping[str, str] | None,
    ) -> TurnOut:
        conversation = self._memory.get_conversation(principal, conversation_id)  # manage + 404
        key = data.idempotency_key
        if data.attachment_ids and self._files is None:
            raise ConflictError  # attachments cannot be accepted without the file service
        # The attachments are bound by the message store INSIDE the transaction that stores the message,
        # so the message and its files commit together or not at all (a conflict leaves nothing behind).
        attach = (
            self._files.attacher(principal, conversation_id, data.attachment_ids, key)
            if self._files is not None
            else None
        )
        message, created = self._memory.add_message_ex(
            principal,
            conversation_id,
            MessageCreate(
                role=MessageRole(data.role),
                content=data.content,
                idempotency_key=data.idempotency_key,
            ),
            attach=attach,
        )
        if created and message.seq == 1 and conversation.title is None:
            self._memory.name_from_message(principal, conversation_id, message.content)
        attached: list[FileOut] = []
        if data.attachment_ids and self._files is not None:
            attached = [file_out(r) for r in self._files.records(principal, data.attachment_ids)]
        task_id: UUID | None = None
        task: Task | None = None
        if not created and self._tasks is not None:  # the task of the first request, as it was made
            task = self._tasks.find_by_idempotency_key(principal, f"turn:{message.id}")
        alias = None if task else self._alias(principal, conversation.agent_id, tier_aliases)
        if task is None and alias is not None and conversation.agent_id is not None:
            assert self._tasks is not None  # noqa: S101 - _alias is None without it
            task = self._tasks.create(
                principal,
                _reply_task(
                    conversation.agent_id,
                    conversation_id,
                    conversation.subject_ref,
                    message.id,
                    message.content,
                    alias,
                    list(data.attachment_ids),
                ),
            )
        if task is not None:
            task_id = task.id
            self._event(
                principal,
                conversation_id,
                ConversationEventType.TURN_REQUESTED,
                message_id=message.id,
                task_id=task.id,
            )
        out = message_out(message).model_copy(update={"attachments": attached})
        return TurnOut(message=out, task_id=task_id, replayed=not created)

    def _alias(
        self, principal: TenantPrincipal, agent_id: UUID | None, aliases: Mapping[str, str] | None
    ) -> str | None:
        if agent_id is None or self._tasks is None or not aliases:
            return None
        try:
            tier = self._tasks.agent_tier(principal, agent_id)
        except (ConflictError, TenantNotFoundError):
            return None  # disabled, unpublished or gone: the message is kept, nothing answers it
        return aliases.get(tier)

    # ------------------------------------------------------------------ the runner side

    def record_reply(
        self, principal: TenantPrincipal, task: Task, step_id: UUID, text: str
    ) -> None:
        """Store the agent's answer once. Safe to call again for the same step."""
        if task.conversation_id is None or not text.strip():
            return
        if task.claimed_by is None:
            raise ConflictError  # a reply is only written by the worker holding the claim
        fence = ClaimFence(task_id=task.id, worker=task.claimed_by, attempt=task.attempts)
        try:
            message, _ = self._memory.add_message_ex(
                principal,
                task.conversation_id,
                MessageCreate(
                    role=MessageRole.AGENT,
                    content=text[:MAX_MESSAGE],
                    agent_id=task.agent_id,
                    idempotency_key=f"reply:{task.id}:{step_id}",
                ),
                MessageSource(task_id=task.id, step_id=step_id),
                fence,
            )
            if self._files is not None:  # a report this task generated belongs to its reply
                self._files.attach_generated(principal, task.id, message.id)
            # exactly once whether the message is new or an earlier call stopped before its event
            self._event(
                principal,
                task.conversation_id,
                ConversationEventType.TURN_REPLIED,
                message_id=message.id,
                task_id=task.id,
                fence=fence,
            )
        except TenantNotFoundError:
            return  # the conversation was erased meanwhile: nowhere to answer

    def record_failure(self, principal: TenantPrincipal, task: Task, code: str) -> None:
        """``turn.failed`` once per (task, code)."""
        if task.conversation_id is None:
            return
        try:
            self._event(
                principal,
                task.conversation_id,
                ConversationEventType.TURN_FAILED,
                message_id=None,
                task_id=task.id,
                code=code[:64],
            )
        except TenantNotFoundError:
            return

    def _event(
        self,
        principal: TenantPrincipal,
        conversation_id: UUID,
        type: ConversationEventType,  # noqa: A002
        *,
        message_id: UUID | None,
        task_id: UUID,
        code: str | None = None,
        fence: ClaimFence | None = None,
    ) -> None:
        """Append the event, at most once per (type, task, message, code): the key is enforced by a
        unique index, so concurrent callers share one row."""
        safe = re.sub(r"[^A-Za-z0-9._:-]", "_", code) if code else "-"
        self._memory.append_event(
            principal,
            conversation_id,
            type,
            message_id=message_id,
            task_id=task_id,
            data=None if code is None else {"code": code},
            dedupe_key=f"{type.value}:{task_id}:{message_id or '-'}:{safe}",
            fence=fence,
        )

    # ------------------------------------------------------------------ the feed

    def events(
        self, principal: TenantPrincipal, conversation_id: UUID | None, after_seq: int, limit: int
    ) -> list[ConversationEvent]:
        return self._memory.list_events(principal, conversation_id, after_seq, limit)


def _reply_task(
    agent_id: UUID,
    conversation_id: UUID,
    subject_ref: str | None,
    message_id: UUID,
    content: str,
    alias: str,
    attachments: list[UUID] | None = None,
) -> TaskCreate:
    """The task that answers one message. Its request must be identical on every replay, so the
    prompt is cut deterministically when the encoded step would exceed the payload limit."""
    prompt = content[:MAX_PROMPT]
    title = "Reply: " + " ".join(content.split())[:60]
    while True:
        try:
            return TaskCreate(
                title=title,
                input={"documents": {"files": [str(i) for i in attachments]}}
                if attachments
                else {},
                agent_id=agent_id,
                conversation_id=conversation_id,
                subject_ref=subject_ref,
                tool_scope=[],
                idempotency_key=f"turn:{message_id}",
                steps=[
                    StepCreate(title="reply", input={"model": {"model": alias, "prompt": prompt}})
                ],
            )
        except ValidationError:
            if len(prompt) <= 1:
                raise
            prompt = prompt[: len(prompt) // 2]
