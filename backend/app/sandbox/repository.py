# ruff: noqa: E501
"""Tenant-scoped storage of sandbox executions. ``open`` is fenced on the task claim (checked in the
same transaction as the insert in PostgreSQL); ``close`` only ever updates a row that is still
running, so a closed execution is never rewritten."""

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID, uuid4

from app.core.security.contracts import TenantPrincipal
from app.memory.repository import ClaimFence
from app.sandbox.models import Limits, SandboxExecution, SandboxStatus
from app.skills.errors import ConflictError


@dataclass(frozen=True)
class NewSandbox:
    task_id: UUID
    attempt: int
    worker: str
    agent_id: UUID
    agent_version: int
    backend: str
    isolation: str
    limits: Limits


@dataclass(frozen=True)
class SandboxClose:
    status: SandboxStatus
    outcome_code: str | None
    wall_ms: int
    steps_run: int
    tool_calls: int
    denied_calls: int
    output_bytes: int
    cleanup: Literal["done", "failed"]


class SandboxRepository(Protocol):
    durable: bool  # False for a test double: never accepted as the production audit store

    def open(
        self, principal: TenantPrincipal, new: NewSandbox, fence: ClaimFence
    ) -> SandboxExecution | None:
        """Record a running execution, only while ``fence`` is the live claim. None: not held.
        ConflictError: this attempt already has one."""
        ...

    def close(
        self, principal: TenantPrincipal, sandbox_id: UUID, done: SandboxClose
    ) -> SandboxExecution | None:
        """Close a RUNNING execution. None: it is not running (already closed or unknown)."""
        ...

    def get(self, principal: TenantPrincipal, sandbox_id: UUID) -> SandboxExecution | None: ...

    def list_executions(
        self, principal: TenantPrincipal, task_id: UUID | None, limit: int
    ) -> list[SandboxExecution]:
        """Newest first."""
        ...

    def reap(self, principal: TenantPrincipal, opened_before: datetime) -> int:
        """Mark executions still running since before the cutoff as abandoned; returns how many."""
        ...

    def list_running(
        self, principal: TenantPrincipal, opened_before: datetime, limit: int
    ) -> list[SandboxExecution]:
        """Executions still ``running`` that were opened before the cutoff, oldest first."""
        ...


class InMemoryRepository:
    durable = False

    def __init__(
        self,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        claim_check: Callable[[TenantPrincipal, ClaimFence], bool] | None = None,
    ) -> None:
        self._clock = clock
        self._claim_check = claim_check
        self._lock = threading.Lock()
        self._rows: dict[tuple[UUID, UUID], SandboxExecution] = {}

    def open(
        self, principal: TenantPrincipal, new: NewSandbox, fence: ClaimFence
    ) -> SandboxExecution | None:
        tenant = principal.tenant.tenant_id
        with self._lock:
            # shortcut: the double checks the claim at insert time under its own lock; only the
            # PostgreSQL repository holds the task row locked. No checker: fail closed.
            if self._claim_check is None or not self._claim_check(principal, fence):
                return None
            if any(
                r.tenant_id == tenant and r.task_id == new.task_id and r.attempt == new.attempt
                for r in self._rows.values()
            ):
                raise ConflictError  # the unique (tenant, task, attempt) key
            row = SandboxExecution(
                id=uuid4(), tenant_id=tenant, task_id=new.task_id, attempt=new.attempt, worker=new.worker,
                agent_id=new.agent_id, agent_version=new.agent_version, backend=new.backend,
                isolation=new.isolation, limits=new.limits, status=SandboxStatus.RUNNING,
                outcome_code=None, opened_at=self._clock(), closed_at=None, wall_ms=0, steps_run=0,
                tool_calls=0, denied_calls=0, output_bytes=0, cleanup="pending", created_by=principal.user_id,
            )  # fmt: skip
            self._rows[(tenant, row.id)] = row
            return row

    def close(
        self, principal: TenantPrincipal, sandbox_id: UUID, done: SandboxClose
    ) -> SandboxExecution | None:
        key = (principal.tenant.tenant_id, sandbox_id)
        with self._lock:
            row = self._rows.get(key)
            if row is None or row.status is not SandboxStatus.RUNNING:
                return None
            closed = row.model_copy(
                update={
                    "status": done.status, "outcome_code": done.outcome_code, "closed_at": self._clock(),
                    "wall_ms": done.wall_ms, "steps_run": done.steps_run, "tool_calls": done.tool_calls,
                    "denied_calls": done.denied_calls, "output_bytes": done.output_bytes, "cleanup": done.cleanup,
                }
            )  # fmt: skip
            self._rows[key] = closed
            return closed

    def get(self, principal: TenantPrincipal, sandbox_id: UUID) -> SandboxExecution | None:
        return self._rows.get((principal.tenant.tenant_id, sandbox_id))

    def list_executions(
        self, principal: TenantPrincipal, task_id: UUID | None, limit: int
    ) -> list[SandboxExecution]:
        tenant = principal.tenant.tenant_id
        rows = [
            r
            for r in self._rows.values()
            if r.tenant_id == tenant and (task_id is None or r.task_id == task_id)
        ]
        return sorted(rows, key=lambda r: (r.opened_at, str(r.id)), reverse=True)[:limit]

    def list_running(
        self, principal: TenantPrincipal, opened_before: datetime, limit: int
    ) -> list[SandboxExecution]:
        tenant = principal.tenant.tenant_id
        rows = [
            r
            for r in self._rows.values()
            if r.tenant_id == tenant
            and r.status is SandboxStatus.RUNNING
            and r.opened_at < opened_before
        ]
        return sorted(rows, key=lambda r: (r.opened_at, str(r.id)))[:limit]

    def reap(self, principal: TenantPrincipal, opened_before: datetime) -> int:
        tenant, n = principal.tenant.tenant_id, 0
        with self._lock:
            for key, row in list(self._rows.items()):
                if (
                    key[0] == tenant
                    and row.status is SandboxStatus.RUNNING
                    and row.opened_at < opened_before
                ):
                    self._rows[key] = row.model_copy(
                        update={
                            "status": SandboxStatus.ABANDONED,
                            "closed_at": self._clock(),
                            "cleanup": "failed",
                        }
                    )
                    n += 1
        return n
