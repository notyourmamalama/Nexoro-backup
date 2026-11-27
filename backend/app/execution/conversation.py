"""What the runner needs from conversation persistence (implemented by ``app.memory.turns``).

Kept as a Protocol here so the runner depends on no conversation storage. Both calls are idempotent:
a retried step or attempt never stores a second reply."""

from typing import Protocol
from uuid import UUID

from app.core.security.contracts import TenantPrincipal
from app.tasks.models import Task


class ConversationRecorder(Protocol):
    def record_reply(
        self, principal: TenantPrincipal, task: Task, step_id: UUID, text: str
    ) -> None: ...

    def record_failure(self, principal: TenantPrincipal, task: Task, code: str) -> None: ...
