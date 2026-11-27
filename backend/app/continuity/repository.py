"""Append-only handover storage, tenant scoped. ``InMemoryRepository`` is for tests; the real one is
``app.continuity.postgres``."""

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from app.continuity.models import Handover, HandoverState
from app.core.security.contracts import TenantPrincipal


@dataclass(frozen=True)
class NewHandover:
    task_id: UUID
    attempt: int
    agent_id: UUID | None
    agent_version: int | None
    source: Literal["derived", "recorded"]
    state: HandoverState


class HandoverRepository(Protocol):
    def insert(self, principal: TenantPrincipal, new: NewHandover) -> Handover: ...

    def latest(self, principal: TenantPrincipal, task_id: UUID) -> Handover | None: ...

    def list(self, principal: TenantPrincipal, task_id: UUID, limit: int) -> list[Handover]:
        """Newest first."""
        ...


class InMemoryRepository:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._rows: list[Handover] = []
        self._clock = clock
        self._lock = threading.Lock()

    def insert(self, principal: TenantPrincipal, new: NewHandover) -> Handover:
        with self._lock:
            row = Handover(
                seq=len(self._rows) + 1, tenant_id=principal.tenant.tenant_id, task_id=new.task_id,
                attempt=new.attempt, agent_id=new.agent_id, agent_version=new.agent_version,
                source=new.source, state=new.state, created_by=principal.user_id,
                created_at=self._clock(),
            )  # fmt: skip
            self._rows.append(row)
            return row

    def latest(self, principal: TenantPrincipal, task_id: UUID) -> Handover | None:
        found = self.list(principal, task_id, 1)
        return found[0] if found else None

    def list(self, principal: TenantPrincipal, task_id: UUID, limit: int) -> list[Handover]:
        tenant = principal.tenant.tenant_id
        rows = [r for r in self._rows if r.tenant_id == tenant and r.task_id == task_id]
        return sorted(rows, key=lambda r: r.seq, reverse=True)[:limit]
