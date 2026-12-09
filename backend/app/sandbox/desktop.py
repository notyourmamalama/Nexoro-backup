# ruff: noqa: E501
"""One graphical desktop bound to one agent (S7-T01, migration ``dk1_0001``).

The database keeps the guarantees: at most one live desktop per agent, and only that agent's own task can be
attached. This module is the lifecycle on top: ensure, attach (one task at a time), release with reset, health
check, shutdown. It talks to a ``DesktopBackend`` and never to a provider SDK; the only backend here is a fake.
Nothing in it is live: no real desktop, display or provider call exists yet."""

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from app.core.security.contracts import TenantPrincipal
from app.skills.errors import ConflictError

MAX_MISSES = 2  # health checks missed in a row before the desktop is replaced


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
    """A provider step failed or the cap was reached. Carries a fixed code, never provider text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class DesktopBackend(Protocol):
    name: str

    def provision(self, tenant_id: UUID, agent_id: UUID) -> str: ...
    def ping(self, handle: str) -> bool: ...
    def reset(self, handle: str) -> None: ...
    def destroy(self, handle: str) -> None:
        """Safe to call twice."""
        ...

    def destroy_agent(self, tenant_id: UUID, agent_id: UUID) -> int:
        """Recovery: destroy every desktop of this agent that any process made. Returns how many."""
        ...


class DesktopRepository(Protocol):
    def create(self, principal: TenantPrincipal, agent_id: UUID, backend: str) -> Desktop:
        """ConflictError when the agent already has a live desktop."""
        ...

    def get_live(self, principal: TenantPrincipal, agent_id: UUID) -> Desktop | None: ...
    def list_live(self, principal: TenantPrincipal) -> list[Desktop]: ...

    def max_desktops(self, principal: TenantPrincipal) -> int | None:
        """The client's plan limit (``tenant_entitlements.max_desktops``); None: no limit."""
        ...

    def move(
        self,
        principal: TenantPrincipal,
        desktop_id: UUID,
        expect: tuple[DesktopState, ...],
        to: DesktopState,
        *,
        task_id: UUID | None = None,
        reason: str | None = None,
    ) -> Desktop | None:
        """Compare-and-set: only a desktop in one of ``expect`` moves. None: it was not."""
        ...

    def health(self, principal: TenantPrincipal, desktop_id: UUID, ok: bool) -> Desktop | None: ...


class InMemoryDesktops:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._rows: dict[UUID, Desktop] = {}
        self.limits: dict[
            UUID, int | None
        ] = {}  # tenant -> max_desktops, as the entitlements would say

    def max_desktops(self, principal: TenantPrincipal) -> int | None:
        return self.limits.get(principal.tenant.tenant_id)

    def create(self, principal: TenantPrincipal, agent_id: UUID, backend: str) -> Desktop:
        tenant = principal.tenant.tenant_id
        with self._lock:
            if any(
                r.tenant_id == tenant and r.agent_id == agent_id and r.state not in ENDED
                for r in self._rows.values()
            ):
                raise ConflictError
            row = Desktop(
                id=uuid4(), tenant_id=tenant, agent_id=agent_id, backend=backend, state=DesktopState.PROVISIONING,
                attached_task_id=None, created_at=self._clock(), last_health_at=None, health_misses=0,
                closed_at=None, close_reason=None, created_by=principal.user_id,
            )  # fmt: skip
            self._rows[row.id] = row
            return row

    def get_live(self, principal: TenantPrincipal, agent_id: UUID) -> Desktop | None:
        return next((r for r in self.list_live(principal) if r.agent_id == agent_id), None)

    def list_live(self, principal: TenantPrincipal) -> list[Desktop]:
        tenant = principal.tenant.tenant_id
        return [r for r in self._rows.values() if r.tenant_id == tenant and r.state not in ENDED]

    def move(self, principal, desktop_id, expect, to, *, task_id=None, reason=None):  # type: ignore[no-untyped-def]
        with self._lock:
            row = self._rows.get(desktop_id)
            if (
                row is None
                or row.tenant_id != principal.tenant.tenant_id
                or row.state not in expect
            ):
                return None
            ended = to in ENDED
            moved = row.model_copy(update={
                "state": to, "attached_task_id": task_id if to is DesktopState.BUSY else None,
                "closed_at": self._clock() if ended else None, "close_reason": reason if ended else row.close_reason,
            })  # fmt: skip
            self._rows[desktop_id] = moved
            return moved

    def health(self, principal: TenantPrincipal, desktop_id: UUID, ok: bool) -> Desktop | None:
        with self._lock:
            row = self._rows.get(desktop_id)
            if row is None or row.tenant_id != principal.tenant.tenant_id or row.state in ENDED:
                return None
            update = (
                {"health_misses": 0, "last_health_at": self._clock()}
                if ok
                else {"health_misses": row.health_misses + 1}
            )
            self._rows[desktop_id] = row.model_copy(update=update)
            return self._rows[desktop_id]


class FakeDesktopBackend:
    """Stands in for a provider: handles are random, a desktop can be made unhealthy or fail to reset."""

    name = "fake"

    def __init__(self) -> None:
        self.live: dict[str, tuple[UUID, UUID]] = {}
        self.dirty: set[str] = set()
        self.unhealthy: set[str] = set()
        self.fail_reset = False
        self.fail_provision = False
        self.kills: list[str] = []

    def provision(self, tenant_id: UUID, agent_id: UUID) -> str:
        if self.fail_provision:
            raise RuntimeError("provider down")
        handle = uuid4().hex
        self.live[handle] = (tenant_id, agent_id)
        return handle

    def ping(self, handle: str) -> bool:
        return handle in self.live and handle not in self.unhealthy

    def reset(self, handle: str) -> None:
        if self.fail_reset:
            raise RuntimeError("reset failed")
        self.dirty.discard(handle)

    def destroy(self, handle: str) -> None:
        if self.live.pop(handle, None) is not None:
            self.kills.append(handle)

    def destroy_agent(self, tenant_id: UUID, agent_id: UUID) -> int:
        found = [h for h, who in self.live.items() if who == (tenant_id, agent_id)]
        for handle in found:
            self.destroy(handle)
        return len(found)


class DesktopManager:
    """The cap is the lower of ``max_live`` (the platform) and the client's plan limit ``max_desktops``."""

    def __init__(
        self,
        repo: DesktopRepository,
        backend: DesktopBackend,
        *,
        max_live: int = 20,
        idle: timedelta = timedelta(minutes=5),
        max_age: timedelta = timedelta(hours=4),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repo, self._backend, self._max = repo, backend, max_live
        self._idle, self._max_age, self._clock = idle, max_age, clock
        self._idle_since: dict[
            UUID, datetime
        ] = {}  # per process; a desktop first seen here starts its grace now
        self._handles: dict[UUID, str] = {}
        self._lock = threading.Lock()

    def ensure(self, principal: TenantPrincipal, agent_id: UUID) -> Desktop:
        """The agent's live desktop, making one if there is none."""
        if (live := self._repo.get_live(principal, agent_id)) is not None:
            return live
        client = self._repo.max_desktops(principal)
        cap = self._max if client is None else min(self._max, client)
        if len(self._repo.list_live(principal)) >= cap:
            raise DesktopError("desktop_cap_reached")
        try:
            row = self._repo.create(principal, agent_id, self._backend.name)
        except ConflictError:  # another worker made it first: use theirs
            found = self._repo.get_live(principal, agent_id)
            if found is None:
                raise
            return found
        try:
            handle = self._backend.provision(principal.tenant.tenant_id, agent_id)
        except Exception:
            self._repo.move(
                principal,
                row.id,
                (DesktopState.PROVISIONING,),
                DesktopState.FAILED,
                reason="provision_failed",
            )
            raise DesktopError("provision_failed") from None
        with self._lock:
            self._handles[row.id] = handle
        ready = self._repo.move(principal, row.id, (DesktopState.PROVISIONING,), DesktopState.READY)
        if ready is None:  # ended while we provisioned
            self._destroy(row.id, principal.tenant.tenant_id, agent_id)
            raise DesktopError("provision_failed")
        return ready

    def attach(self, principal: TenantPrincipal, desktop: Desktop, task_id: UUID) -> Desktop | None:
        """None: the desktop is busy or not ready, so the task waits. The database refuses another agent's task."""
        return self._repo.move(
            principal, desktop.id, (DesktopState.READY,), DesktopState.BUSY, task_id=task_id
        )

    def release(self, principal: TenantPrincipal, desktop: Desktop) -> Desktop | None:
        """Clean the desktop for the next task; if cleaning fails or is in doubt, destroy it instead."""
        moved = self._repo.move(principal, desktop.id, (DesktopState.BUSY,), DesktopState.RESETTING)
        if moved is None:
            return None
        handle = self._handles.get(desktop.id)
        try:
            if handle is None:
                raise DesktopError("handle_lost")
            self._backend.reset(handle)
        except Exception:
            self.shutdown(principal, desktop.agent_id, "reset_failed")
            return None
        return self._repo.move(principal, desktop.id, (DesktopState.RESETTING,), DesktopState.READY)

    def check(self, principal: TenantPrincipal, desktop: Desktop) -> Desktop | None:
        """One health check; two misses in a row end the desktop (the caller may then ``ensure`` a new one)."""
        handle = self._handles.get(desktop.id)
        ok = handle is not None and self._backend.ping(handle)
        row = self._repo.health(principal, desktop.id, ok)
        if row is not None and row.health_misses >= MAX_MISSES:
            self._end(principal, desktop.agent_id, "health_failed", DesktopState.FAILED)
            return None
        return row

    def shutdown(self, principal: TenantPrincipal, agent_id: UUID, reason: str) -> bool:
        """Every end path: agent stopped, tenant suspended, global stop, idle, lifetime. Idempotent."""
        return self._end(principal, agent_id, reason, DesktopState.CLOSED)

    def sweep(
        self, principal: TenantPrincipal, stopped: Callable[[UUID], str | None] = lambda _a: None
    ) -> int:
        """Run periodically by the worker. Ends desktops whose agent is stopped or disabled (``stopped`` returns the
        reason, e.g. agent_stopped, tenant_suspended, execution_stopped), that outlived ``max_age``, or that sat
        ready and unused for ``idle``. Returns how many ended."""
        now, ended = self._clock(), 0
        for d in self._repo.list_live(principal):
            reason = stopped(d.agent_id)
            if reason is None and now - d.created_at > self._max_age:
                reason = "max_lifetime"
            if d.state is DesktopState.READY:
                since = self._idle_since.setdefault(d.id, now)
                if reason is None and now - since > self._idle:
                    reason = "idle"
            else:
                self._idle_since.pop(d.id, None)
            if reason is not None and self.shutdown(principal, d.agent_id, reason):
                self._idle_since.pop(d.id, None)
                ended += 1
        return ended

    def shutdown_tenant(self, principal: TenantPrincipal, reason: str) -> int:
        return sum(
            self.shutdown(principal, d.agent_id, reason) for d in self._repo.list_live(principal)
        )

    def _end(
        self, principal: TenantPrincipal, agent_id: UUID, reason: str, final: DesktopState
    ) -> bool:
        tenant = principal.tenant.tenant_id
        row = self._repo.get_live(principal, agent_id)
        if row is None:
            self._backend.destroy_agent(tenant, agent_id)  # recovery: a dead worker's orphan
            return False
        live = (
            DesktopState.PROVISIONING,
            DesktopState.READY,
            DesktopState.BUSY,
            DesktopState.RESETTING,
        )
        self._repo.move(principal, row.id, live, DesktopState.CLOSING)
        self._destroy(row.id, tenant, agent_id)
        self._repo.move(principal, row.id, (DesktopState.CLOSING,), final, reason=reason)
        return True

    def _destroy(self, desktop_id: UUID, tenant: UUID, agent_id: UUID) -> None:
        handle = self._handles.pop(desktop_id, None)
        if handle is not None:
            self._backend.destroy(handle)
        self._backend.destroy_agent(tenant, agent_id)  # also finds a desktop another process made
