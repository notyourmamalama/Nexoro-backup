# ruff: noqa: E501
"""One graphical desktop bound to one agent (S7-T01, migration ``dk1_0001``).

A desktop is the machine a task with ``computer.*`` tools runs on. ``SandboxManager`` creates and destroys the
machine; the row here says whose it is: written before the machine exists and closed when it is gone. The database
keeps the guarantees: at most one live desktop per agent, and only that agent's own task can be attached.

There is no cleaning between tasks: every task gets a NEW machine, so nothing of the last one (cookies, files,
clipboard) can survive. While its agent has another task on a desktop, a task waits in the queue (the claim).
shortcut: no desktop is kept warm between tasks, so each task waits for a machine to start; keep one only if that
start proves too slow live."""

import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from app.core.security.contracts import TenantPrincipal

MAX_MISSES = 2  # health checks missed in a row before the desktop is given up
MAX_PER_CLIENT = 20  # the platform's own ceiling; the client's plan (``max_desktops``) may be lower
BUSY, CAP_REACHED, NOT_ENABLED = "desktop_busy", "desktop_cap_reached", "desktops_not_enabled"


def needs_desktop(tools: Iterable[str]) -> bool:
    return any(tool.startswith("computer.") for tool in tools)


class DesktopState(StrEnum):
    PROVISIONING = "provisioning"
    READY = "ready"
    BUSY = "busy"
    RESETTING = "resetting"
    CLOSING = "closing"
    CLOSED = "closed"
    FAILED = "failed"


ENDED = (DesktopState.CLOSED, DesktopState.FAILED)


class Desktop(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: UUID
    tenant_id: UUID
    agent_id: UUID
    backend: str
    state: DesktopState
    attached_task_id: UUID | None
    created_at: datetime
    last_health_at: datetime | None
    health_misses: int
    closed_at: datetime | None
    close_reason: str | None
    created_by: UUID


class DesktopError(Exception):
    """The agent cannot have a desktop now. Carries a fixed code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class DesktopRepository(Protocol):
    def open(
        self, principal: TenantPrincipal, agent_id: UUID, task_id: UUID, backend: str
    ) -> Desktop:
        """The agent's desktop, attached to its task, in one transaction. A row left by an earlier attempt of
        the same task is closed first. DesktopError: the agent's desktop is taken, or the plan has no room.
        ConflictError: the task is not this agent's."""
        ...

    def list_live(self, principal: TenantPrincipal) -> list[Desktop]: ...

    def close(
        self, principal: TenantPrincipal, task_id: UUID, reason: str, *, failed: bool = False
    ) -> bool:
        """End the live desktop attached to ``task_id``. False: there is none."""
        ...

    def health(self, principal: TenantPrincipal, task_id: UUID, ok: bool) -> int | None:
        """Record one check; the misses in a row. None: the task has no live desktop."""
        ...


def check(repo: DesktopRepository, principal: TenantPrincipal, task_id: UUID, ok: bool) -> bool:
    """One health check. False: too many misses in a row, and the desktop is ended."""
    misses = repo.health(principal, task_id, ok)
    if misses is None or misses < MAX_MISSES:
        return True
    repo.close(principal, task_id, "health_failed", failed=True)
    return False


class InMemoryDesktops:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.rows: dict[UUID, Desktop] = {}
        self.limits: dict[UUID, int | None] = {}  # tenant -> max_desktops, as the plan would say

    def list_live(self, principal: TenantPrincipal) -> list[Desktop]:
        tenant = principal.tenant.tenant_id
        return [r for r in self.rows.values() if r.tenant_id == tenant and r.state not in ENDED]

    def open(
        self, principal: TenantPrincipal, agent_id: UUID, task_id: UUID, backend: str
    ) -> Desktop:
        self.close(principal, task_id, "replaced")
        with self._lock:
            live = self.list_live(principal)
            require_room(self.limits.get(principal.tenant.tenant_id), len(live))
            if any(r.agent_id == agent_id for r in live):
                raise DesktopError(BUSY)
            row = Desktop(
                id=uuid4(), tenant_id=principal.tenant.tenant_id, agent_id=agent_id, backend=backend,
                state=DesktopState.BUSY, attached_task_id=task_id, created_at=self._clock(), last_health_at=None,
                health_misses=0, closed_at=None, close_reason=None, created_by=principal.user_id,
            )  # fmt: skip
            self.rows[row.id] = row
            return row

    def _attached(self, principal: TenantPrincipal, task_id: UUID) -> Desktop | None:
        return next((r for r in self.list_live(principal) if r.attached_task_id == task_id), None)

    def close(
        self, principal: TenantPrincipal, task_id: UUID, reason: str, *, failed: bool = False
    ) -> bool:
        with self._lock:
            row = self._attached(principal, task_id)
            if row is None:
                return False
            self.rows[row.id] = row.model_copy(
                update={
                    "state": DesktopState.FAILED if failed else DesktopState.CLOSED,
                    "attached_task_id": None, "closed_at": self._clock(), "close_reason": reason,
                }
            )  # fmt: skip
            return True

    def health(self, principal: TenantPrincipal, task_id: UUID, ok: bool) -> int | None:
        with self._lock:
            row = self._attached(principal, task_id)
            if row is None:
                return None
            misses = 0 if ok else row.health_misses + 1
            seen = self._clock() if ok else row.last_health_at
            self.rows[row.id] = row.model_copy(
                update={"health_misses": misses, "last_health_at": seen}
            )
            return misses


def require_room(plan: int | None, live: int) -> None:
    if plan == 0:
        raise DesktopError(NOT_ENABLED)
    if live >= (MAX_PER_CLIENT if plan is None else min(plan, MAX_PER_CLIENT)):
        raise DesktopError(CAP_REACHED)
