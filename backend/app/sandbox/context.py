# ruff: noqa: E501
"""The task-bound execution context and the registry that makes it unforgeable.

A ``SandboxContext`` is created ONLY by ``SandboxManager`` when it opens a sandbox for a claimed
attempt, and it is bound to one tenant, one task, one agent and its pinned version, one worker and
attempt (the claim), one unique execution id (the audit row), a tool set, limits and a deadline. It
is not a bearer token that can be copied elsewhere: ``ActiveSandboxes`` holds the live contexts, and
the ``ToolExecutor`` accepts a context only if that very object is registered there and still active.
A context built by anyone else, one that was closed or has expired, and one presented for another
tenant, task, agent, tool or claim is refused.

No cryptography is needed for this: everything lives in one process, so object identity against a
registry that only the manager writes is the whole proof."""

import json
import math
import threading
from collections.abc import Callable
from typing import Any
from uuid import UUID

from app.core.security.contracts import PermissionDeniedError
from app.sandbox.egress import EgressPolicy
from app.sandbox.models import Limits


class LimitError(Exception):
    """A resource limit or the capability set stopped the execution. ``code`` is fixed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class SandboxViolation(PermissionDeniedError):  # noqa: N818 - a security signal, not a plain error
    """A tool call that is not inside a valid, active, matching sandbox. ``code`` is fixed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class SandboxConfigurationError(Exception):
    """The sandbox boundary is missing, disabled or not what this mode requires. Fail closed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class SandboxContext:
    """Identities, tool set, limits, deadline and the running counters of one sandboxed attempt."""

    __slots__ = (
        "execution_id", "tenant_id", "task_id", "agent_id", "agent_version", "worker", "attempt",
        "tools", "limits", "deadline", "calls", "denied", "output_bytes", "steps", "active", "_clock",
        "environment", "egress", "egress_source", "screen", "session_id",
        "glimpse", "watching", "pausing", "kept", "acted", "ends", "cut",
    )  # fmt: skip

    def __init__(
        self,
        *,
        execution_id: UUID,
        tenant_id: UUID,
        task_id: UUID,
        agent_id: UUID,
        agent_version: int,
        worker: str,
        attempt: int,
        tools: frozenset[str],
        limits: Limits,
        deadline: float,
        clock: Callable[[], float],
        environment: Any = None,
        egress: EgressPolicy | None = None,
        egress_source: UUID | None = None,
        ends: float = math.inf,
    ) -> None:
        self.ends = ends  # of the whole session, every wait included; no approval extends it
        self.cut = False  # its machine was deleted early: a stop, or the session's time is over
        self.egress = egress  # fixed when the sandbox opened; never taken from a call
        self.egress_source = egress_source  # the one connection the policy came from
        self.environment = environment  # an ``Environment`` when the backend can be acted upon
        self.screen: tuple[int, int, str] | None = None  # width, height, hash last observed
        self.execution_id = execution_id
        self.session_id = execution_id  # the environment's identity: kept across an approval pause
        self.tenant_id = tenant_id
        self.task_id = task_id
        self.agent_id = agent_id
        self.agent_version = agent_version
        self.worker = worker
        self.attempt = attempt
        self.tools = tools
        self.limits = limits
        self.deadline = deadline
        self._clock = clock
        self.glimpse: bytes | None = None  # the newest picture for people who watch (S7-T03)
        self.watching = threading.Lock()  # held while one is taken
        self.pausing: UUID | None = None  # who asked for a pause: the agent starts nothing more
        self.kept: Any = None  # what a paused step goes on with, in this process only (S7-T07)
        self.acted = (
            0  # approved screen actions the running conversation knows it has done (S7-T04)
        )
        self.calls = self.denied = self.output_bytes = self.steps = 0
        self.active = True

    def __repr__(self) -> str:  # nothing sensitive to show, and nothing is shown
        return f"<SandboxContext {self.execution_id} {'active' if self.active else 'closed'}>"

    def expired(self) -> bool:
        return self._clock() >= self.deadline

    def seconds_left(self) -> float:
        """Of the whole session (S7-T08)."""
        return max(0.0, self.ends - self._clock())

    def require_live(self) -> None:
        if self.active and not self.seconds_left():
            raise LimitError("session_time_limit")
        if not self.active or self.cut:
            raise SandboxViolation("sandbox_inactive")
        if self.expired():
            raise LimitError("sandbox_timeout")

    def begin_step(self) -> None:
        self.require_live()
        if self.steps >= self.limits.max_steps:
            raise LimitError("sandbox_step_limit")
        self.steps += 1

    def authorize_call(self, *, tenant_id: UUID, task_id: UUID | None, agent_id: UUID) -> None:
        """Called by the executor before any tool call is processed. Identity mismatches are
        violations (never the right context); the deadline and the call budget are limits. The tool
        set is enforced by the executor's own scope check, so a refusal is an audited denied
        execution. Counts the call when it is allowed."""
        if (tenant_id, task_id, agent_id) != (self.tenant_id, self.task_id, self.agent_id):
            raise SandboxViolation("sandbox_mismatch")
        self.require_live()
        if self.calls >= self.limits.max_tool_calls:
            raise LimitError("sandbox_tool_limit")
        self.calls += 1

    def account_result(self, output: dict[str, Any] | None, denied: bool) -> None:
        if denied:
            self.denied += 1
        if output is not None:
            size = len(json.dumps(output, default=str))
            self.output_bytes += size
            if size > self.limits.max_output_bytes:
                raise LimitError("sandbox_output_limit")  # the oversized result is withheld


class ActiveSandboxes:
    """The live contexts. Written only by ``SandboxManager``; read by ``ToolExecutor``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._live: dict[UUID, SandboxContext] = {}

    def register(self, context: SandboxContext) -> None:
        """One live context per task. A NEWER attempt (a worker took the task over) revokes the older
        context, so a stale worker is cut off at the executor; the same or an older attempt cannot
        register (no nested or duplicate sandbox)."""
        with self._lock:
            same = [
                c
                for c in self._live.values()
                if (c.tenant_id, c.task_id) == (context.tenant_id, context.task_id)
            ]
            if any(c.attempt >= context.attempt for c in same):
                raise SandboxViolation("sandbox_already_active")
            for old in same:
                old.active = False  # revoked: the executor refuses it from now on
                self._live.pop(old.execution_id, None)
            self._live[context.execution_id] = context

    def release(self, context: SandboxContext) -> None:
        with self._lock:
            context.active = False
            self._live.pop(context.execution_id, None)

    def of_task(self, tenant_id: UUID, task_id: UUID) -> SandboxContext | None:
        with self._lock:
            for context in self._live.values():
                if (context.tenant_id, context.task_id) == (tenant_id, task_id):
                    return context
        return None

    def require(self, context: SandboxContext | None) -> SandboxContext:
        """The registered, active context itself, or a violation."""
        if context is None:
            raise SandboxViolation("sandbox_required")
        with self._lock:
            registered = self._live.get(context.execution_id)
        if registered is None or registered is not context or not context.active:
            raise SandboxViolation("sandbox_inactive")
        return context

    def count(self) -> int:
        with self._lock:
            return len(self._live)
