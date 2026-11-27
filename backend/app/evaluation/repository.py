"""Tenant-scoped, append-only evaluation storage. ``InMemoryRepository`` is for tests;
``app.evaluation.postgres`` is the real one (``ev1_0001``). There is no update and no delete."""

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from app.core.security.contracts import TenantPrincipal
from app.evaluation.models import Evaluation, Verdict
from app.skills.errors import ConflictError


class EvaluationRepository(Protocol):
    def insert(self, principal: TenantPrincipal, new: Evaluation) -> Evaluation:
        """ConflictError when (task, profile, configuration) already has a stored evaluation."""
        ...

    def find(
        self, principal: TenantPrincipal, task_id: UUID, profile: str, config_digest: str
    ) -> Evaluation | None: ...

    def get(self, principal: TenantPrincipal, evaluation_id: UUID) -> Evaluation | None: ...

    def list(
        self,
        principal: TenantPrincipal,
        *,
        task_id: UUID | None,
        agent_id: UUID | None,
        verdict: Verdict | None,
        limit: int,
    ) -> list[Evaluation]: ...


class InMemoryRepository:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._rows: dict[tuple[UUID, UUID], Evaluation] = {}

    def insert(self, principal: TenantPrincipal, new: Evaluation) -> Evaluation:
        tenant = principal.tenant.tenant_id
        stored = new.model_copy(
            update={
                "id": uuid4(),
                "tenant_id": tenant,  # the caller's, never the model's
                "created_by": principal.user_id,
                "created_at": self._clock(),
            }
        )
        with self._lock:
            if any(
                e.tenant_id == tenant
                and (e.task_id, e.profile, e.config_digest)
                == (stored.task_id, stored.profile, stored.config_digest)
                for e in self._rows.values()
            ):
                raise ConflictError  # the unique index in PostgreSQL
            self._rows[(tenant, stored.id)] = stored
        return stored

    def find(
        self, principal: TenantPrincipal, task_id: UUID, profile: str, config_digest: str
    ) -> Evaluation | None:
        tenant = principal.tenant.tenant_id
        return next(
            (
                e
                for e in self._rows.values()
                if e.tenant_id == tenant
                and (e.task_id, e.profile, e.config_digest) == (task_id, profile, config_digest)
            ),
            None,
        )

    def get(self, principal: TenantPrincipal, evaluation_id: UUID) -> Evaluation | None:
        return self._rows.get((principal.tenant.tenant_id, evaluation_id))

    def list(
        self,
        principal: TenantPrincipal,
        *,
        task_id: UUID | None,
        agent_id: UUID | None,
        verdict: Verdict | None,
        limit: int,
    ) -> list[Evaluation]:
        tenant = principal.tenant.tenant_id
        rows = [
            e
            for e in self._rows.values()
            if e.tenant_id == tenant
            and (task_id is None or e.task_id == task_id)
            and (agent_id is None or e.agent_id == agent_id)
            and (verdict is None or e.verdict is verdict)
        ]
        rows.sort(key=lambda e: (e.created_at, str(e.id)), reverse=True)
        return rows[:limit]
