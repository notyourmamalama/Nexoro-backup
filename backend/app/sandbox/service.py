# ruff: noqa: E501
"""Sandbox sessions, and the manager that OWNS their whole lifecycle.

``SandboxManager.run`` is the one place a sandbox is opened, used and closed. The runner hands it the
claimed task and a body; the manager

1. validates the claimed task and agent version from STORED records,
2. opens the sandbox with the live claim (fenced in the same transaction as the audit insert),
3. creates the task-bound ``SandboxContext`` and registers it as the only active one for that task,
4. runs the body,
5. ALWAYS closes: the context is deactivated, the backend environment destroyed, and the outcome
   recorded, whatever the body did (including an exception),
6. returns the body's own result, so the execution outcome and the audit row agree.

The session handed to the body is a capability gateway, not a handle to the system: it carries no
credential or repository, and every tool call goes through ``ToolExecutor`` with its context, which
the executor validates independently (see ``context``). The deadline is the smaller of the wall limit
and 90 percent of the task lease, so an execution cannot outlive the claim that authorises it.

One exception to 5: a session that has observed a screen and pauses for an approval, or that a person
paused, is PARKED, not
destroyed, so the approved action runs against the same environment. Its record stays ``running``;
its context is deactivated, so nothing can act on it while parked. The resumed attempt of the same
tenant and task takes it over; ``release_parked`` destroys it once it expires or the task stops
waiting. Meanwhile ``view`` can look at its screen for the approver, and nothing else. shortcut: held in this process's memory, so another process or a restart cannot resume it
(the task then fails); a durable registry needs a migration.

Audit persistence is best effort once the sandbox is open: if the closing record cannot be saved the
failure is counted and the task outcome is unchanged. The open record is a precondition (no open
record, no execution), but nothing here can promise a row exists if the database fails afterwards.

A whole session lasts ``SESSION_SECONDS`` at most, every wait included. ``end_due``, called every few
seconds from another thread, deletes the machine of a session whose time is over or whose task was
stopped, working or parked. An action or model call under way then finds its machine gone; the worker
records how the task ended."""

import base64
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from app import telemetry
from app.agents.service import MANAGE_ROLES
from app.connectors.executor import SCREEN_APPROVAL_SECONDS, ToolExecutor
from app.connectors.models import InvokeRequest, InvokeResult
from app.core.security.contracts import PermissionDeniedError, TenantNotFoundError, TenantPrincipal
from app.core.security.infrastructure import InfrastructureUnavailableError
from app.memory.repository import ClaimFence, StaleClaimError
from app.sandbox.backend import PingableBackend, RecoverableBackend, SandboxBackend
from app.sandbox.context import (
    ActiveSandboxes,
    LimitError,
    SandboxConfigurationError,
    SandboxContext,
    SandboxViolation,
)
from app.sandbox.desktop import DesktopRepository, check, needs_desktop
from app.sandbox.egress import EgressPolicy, parse_hosts, resolve_policy
from app.sandbox.environment import Environment, EnvironmentBackend
from app.sandbox.isolation import IsolationUnavailableError, meets
from app.sandbox.models import Limits, SandboxExecution, SandboxSpec, SandboxStatus
from app.sandbox.repository import NewSandbox, SandboxClose, SandboxRepository
from app.sandbox.screen_view import ScreenUnavailable
from app.skills.errors import ConflictError
from app.tasks.models import Task

LEASE_SHARE = 0.9  # the deadline is at most this share of the task lease
PARK_SECONDS = SCREEN_APPROVAL_SECONDS  # a session waits as long as its approval can be given
SESSION_SECONDS = 1500  # one machine in all; the provider deletes it after 30 minutes
VIEW_SECONDS = 2  # at least, between two looks at one waiting screen
GLIMPSE_SECONDS = 2  # how long one picture serves everyone who watches a working agent
HEALTH_SECONDS = 30  # between two health checks of a desktop that waits for a person
MAX_PARKED = 5  # per process; beyond it a paused session is destroyed
ACT_SECONDS = 10  # how long a person's action waits for a picture that is being taken
PAUSES = ("awaiting_approval", "paused")  # outcomes that keep the session

__all__ = ["LimitError", "SandboxManager", "SandboxOpenError", "SandboxSession", "list_executions"]


class SandboxOpenError(Exception):
    """The sandbox could not be opened; the body never ran. ``cause`` says why."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(type(cause).__name__)
        self.cause = cause


def _status_for(outcome: str, code: str | None) -> SandboxStatus:
    if outcome == "completed":
        return SandboxStatus.COMPLETED
    if outcome in PAUSES:
        return SandboxStatus.PAUSED
    if outcome == "lost_claim":
        return SandboxStatus.LOST_CLAIM
    timed_out = code in ("sandbox_timeout", "session_time_limit")
    return SandboxStatus.TIMED_OUT if timed_out else SandboxStatus.FAILED


@dataclass
class _Parked:
    handle: str
    environment: Environment
    session_id: UUID
    screen: tuple[int, int, str] | None  # what the agent last saw; None after a person's pause
    agent: tuple[UUID, int]
    tools: frozenset[str]
    policy: str
    deadline: float  # of this wait
    ends: float  # of the whole session
    principal: TenantPrincipal  # the worker identity that held it, for ``end_due``
    row: UUID  # the execution record that still counts this environment as running
    counts: dict[str, int]
    checked: float  # when the desktop last had a health check
    viewed: float = float("-inf")  # when a person last looked at the screen
    viewing: threading.Lock = field(default_factory=threading.Lock)  # held during such a look
    paused: bool = False  # by a person, who may use it; else it waits for an approval, untouched
    kept: Any = None  # what the paused step goes on with
    glimpse: bytes | None = None  # the newest picture for people who watch
    resuming: bool = False  # the worker is about to take it over: ``end_due`` leaves it alone


class SandboxSession:
    def __init__(
        self,
        *,
        context: SandboxContext,
        execution: SandboxExecution,
        principal: TenantPrincipal,
        executor: ToolExecutor,
        backend: SandboxBackend,
        handle: str,
        repository: SandboxRepository,
        registry: ActiveSandboxes,
        clock: Callable[[], float],
        started: float,
        park: Callable[["SandboxSession", bool], bool],
        free: Callable[[TenantPrincipal, UUID, Iterable[str], str], None],
    ) -> None:
        self._park, self._free = park, free
        self.id = execution.id
        self.isolation = execution.isolation
        self.context = context
        self._principal = principal
        self._executor = executor
        self._backend = backend
        self._handle = handle
        self._repo = repository
        self._registry = registry
        self._clock = clock
        self._started = started
        self._closed = self._gone = False
        self._ending = threading.Lock()

    def __repr__(self) -> str:  # nothing sensitive to show, and nothing is shown
        return f"<SandboxSession {self.id} {'closed' if self._closed else 'open'}>"

    @property
    def active(self) -> bool:
        return not self._closed and self.context.active

    def require_active(self) -> None:
        """A runtime check that work is really happening inside a live sandbox."""
        if not self.active:
            raise SandboxViolation("sandbox_inactive")
        self.context.require_live()

    def begin_step(self) -> None:
        self.require_active()
        self.context.begin_step()

    def invoke(
        self,
        *,
        tool: str,
        connection_id: UUID,
        skill_id: UUID,
        step_id: UUID,
        input: dict[str, Any],
    ) -> InvokeResult:
        """One tool call. Identities come from the context, never from the caller; the executor
        validates the context and applies the capability, budget and output limits itself."""
        self.require_active()
        ctx = self.context
        request = InvokeRequest(
            tool_id=tool, connection_id=connection_id, agent_id=ctx.agent_id, skill_id=skill_id,
            task_id=ctx.task_id, step_id=step_id, input=input,
        )  # fmt: skip
        return self._executor.invoke(self._principal, request, ctx)

    # ------------------------------------------------------------------ lifecycle (manager-owned)

    def _close(self, outcome: str, code: str | None = None) -> SandboxExecution | None:
        """End the execution: deactivate the context, destroy the environment, record how it went.
        Idempotent; never raises. Called by the manager only."""
        with self._ending:  # a deletion by ``_cut`` ends first
            if self._closed:
                return None
            self._closed = True
        self._registry.release(self.context)
        if not self.context.cut and outcome in PAUSES and self._park(self, outcome == "paused"):
            return None
        cleanup: Any = "done"
        try:
            if not self._gone:
                self._backend.destroy(self._handle)
        except Exception:  # noqa: BLE001 - recorded as a failed cleanup, not propagated
            cleanup = "failed"
            telemetry.count("nexoro.sandbox.cleanup_failed", backend=self._backend.name)
        status = _status_for(outcome, code)
        ctx = self.context
        self._free(self._principal, ctx.task_id, ctx.tools, cleanup)
        try:
            saved = self._repo.close(
                self._principal, self.id,
                SandboxClose(
                    status=status, outcome_code=code, wall_ms=int((self._clock() - self._started) * 1000),
                    steps_run=ctx.steps, tool_calls=ctx.calls, denied_calls=ctx.denied,
                    output_bytes=ctx.output_bytes, cleanup=cleanup,
                ),
            )  # fmt: skip
        except (
            InfrastructureUnavailableError,
            ConflictError,
            PermissionDeniedError,
            TenantNotFoundError,
        ):
            telemetry.count("nexoro.sandbox.audit_failed")
            return None
        telemetry.count("nexoro.sandbox.closed", status=status.value, cleanup=cleanup)
        return saved

    def _cut(self) -> bool:
        """Delete the machine now, from another thread, whatever the worker is doing with it. The
        worker still closes the session and records the outcome. False: nothing was left to do, or
        the provider refused and the next look tries again."""
        with self._ending:
            if self._closed or self._gone:
                return False
            self.context.cut = True  # first: no further action, even if the deletion fails
            try:
                self._backend.destroy(self._handle)
            except Exception:  # noqa: BLE001
                telemetry.count("nexoro.sandbox.cleanup_failed", backend=self._backend.name)
                return False
            self._gone = True
        telemetry.count("nexoro.sandbox.cut", backend=self._backend.name)
        return True


def list_executions(
    repository: SandboxRepository, principal: TenantPrincipal, task_id: UUID | None, limit: int = 50
) -> list[SandboxExecution]:
    """The audit history (owners and members); the API reads it through this."""
    if principal.tenant.role not in MANAGE_ROLES:
        raise PermissionDeniedError
    return repository.list_executions(principal, task_id, limit)


class SandboxManager:
    def __init__(
        self,
        repository: SandboxRepository,
        executor: ToolExecutor,
        backend: SandboxBackend,
        limits: Limits | None = None,
        clock: Callable[[], float] = time.monotonic,
        registry: ActiveSandboxes | None = None,
        enabled: bool = True,
        environment_key: bytes | None = None,
        platform_egress: Iterable[str] = (),
        park_seconds: float = PARK_SECONDS,
        desktops: DesktopRepository | None = None,
    ) -> None:
        self._desktops = desktops
        self._platform_egress = parse_hosts(platform_egress)  # malformed: refuse to start
        self._environment_key = environment_key  # the master key; an environment never holds it
        self._repo = repository
        self._executor = executor
        self._backend = backend
        self._limits = limits or Limits()
        self._clock = clock
        self.registry = registry if registry is not None else ActiveSandboxes()
        self.enabled = enabled
        self.park_seconds = park_seconds
        self._parked: dict[tuple[UUID, UUID], _Parked] = {}  # (tenant, task)
        self._parking = threading.Lock()
        self._working: list[SandboxSession] = []  # open ones, for ``end_due``

    @staticmethod
    def _require_manage(principal: TenantPrincipal) -> None:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError

    # ------------------------------------------------------------------ configuration checks

    @property
    def production_capable(self) -> bool:
        """Only a production-profile backend with a durable audit store qualifies: a test double or a
        local profile is never accepted as the production security boundary."""
        return bool(self._backend.profile == "production" and getattr(self._repo, "durable", False))

    def assert_ready(self, executor: ToolExecutor, *, production: bool) -> None:
        """Raise ``SandboxConfigurationError`` unless the boundary is complete: enabled, the
        executor is this manager's own and enforces contexts from this manager's registry, and (for
        production) the backend and audit store are production-grade."""
        if not self.enabled:
            raise SandboxConfigurationError("sandbox_disabled")
        if (
            executor is not self._executor
            or not executor.enforcing
            or executor.sandboxes is not self.registry
        ):
            raise SandboxConfigurationError("executor_not_enforcing")
        if production and not self.production_capable:
            raise SandboxConfigurationError("sandbox_not_production_capable")

    # ------------------------------------------------------------------ parked sessions

    def _park(self, session: SandboxSession, paused: bool) -> bool:
        context = session.context
        environment = context.environment
        if environment is None or (context.screen is None and not paused):
            return False  # no screen state to keep: the ordinary destroy
        key = (context.tenant_id, context.task_id)
        with self._parking:
            if len(self._parked) >= MAX_PARKED or key in self._parked:
                return False
            self._parked[key] = _Parked(
                handle=session._handle, environment=environment, session_id=context.session_id,
                screen=None if paused else context.screen, paused=paused, kept=context.kept,
                agent=(context.agent_id, context.agent_version),
                tools=context.tools, policy=context.egress.digest if context.egress else "",
                deadline=min(self._clock() + self.park_seconds, context.ends), ends=context.ends,
                principal=session._principal, row=session.id, checked=self._clock(),
                counts={
                    "steps_run": context.steps, "tool_calls": context.calls,
                    "denied_calls": context.denied, "output_bytes": context.output_bytes,
                },
            )  # fmt: skip
        telemetry.count("nexoro.sandbox.parked", backend=self._backend.name)
        return True

    def held_session(self, principal: TenantPrincipal, task: Task) -> UUID | None:
        """The id of the live session kept for exactly this tenant, task, agent version and tool
        set, or None. An expired or non-matching one is destroyed here."""
        self._require_manage(principal)
        with self._parking:
            parked = self._parked.get((principal.tenant.tenant_id, task.id))
            if parked is None:
                return None
            parked.resuming = True  # if it vanished now, ``open`` would make a new machine
        if (
            self._clock() >= parked.deadline
            or parked.agent != (task.agent_id, task.agent_version)
            or parked.tools != frozenset(task.tool_scope)
        ):
            self._discard(principal, task.id, "session_expired")
            return None
        return parked.session_id

    def _discard(
        self, principal: TenantPrincipal, task_id: UUID, code: str, only: _Parked | None = None
    ) -> bool:
        """With ``only``: exactly that session, and not while the worker is taking it over."""
        key = (principal.tenant.tenant_id, task_id)
        with self._parking:
            parked = self._parked.get(key)
            if parked is None or (only and (parked is not only or only.resuming)):
                return False
            del self._parked[key]
        cleanup: Literal["done", "failed"] = "done"
        try:
            self._backend.destroy(parked.handle)
        except Exception:  # noqa: BLE001 - recorded as a failed cleanup
            cleanup = "failed"
            telemetry.count("nexoro.sandbox.cleanup_failed", backend=self._backend.name)
        self._free(principal, task_id, parked.tools, cleanup)
        self._close_parked(principal, parked, code, cleanup)
        return True

    def _close_parked(
        self,
        principal: TenantPrincipal,
        parked: _Parked,
        code: str,
        cleanup: Literal["done", "failed"],
    ) -> None:
        try:
            self._repo.close(
                principal,
                parked.row,
                SandboxClose(
                    status=SandboxStatus.PAUSED, outcome_code=code, wall_ms=0, cleanup=cleanup,
                    **parked.counts,
                ),
            )  # fmt: skip
        except Exception:  # noqa: BLE001 - as for any closing record: best effort
            telemetry.count("nexoro.sandbox.audit_failed")

    def view(self, tenant_id: UUID, task_id: UUID, session_id: UUID) -> bytes:
        """The screen (PNG) of exactly this waiting session, for the person who decides (S4-T17). It
        changes nothing: not the session, its deadline or its approval. Nothing is kept. The caller
        (``screen_view``) has proven who asks."""
        key = (tenant_id, task_id)
        parked = self._parked.get(key)
        if parked is None or parked.session_id != session_id:
            raise ScreenUnavailable("session_lost")
        if not parked.viewing.acquire(blocking=False):
            raise ScreenUnavailable("too_soon")
        try:
            now = self._clock()
            if self._parked.get(key) is not parked or now >= parked.deadline:
                raise ScreenUnavailable("session_lost")  # resumed or released meanwhile
            if now - parked.viewed < VIEW_SECONDS:
                raise ScreenUnavailable("too_soon")
            parked.viewed = now
            return base64.b64decode(parked.environment.look()["image"], validate=True)
        finally:
            parked.viewing.release()

    def watch(self, tenant_id: UUID, task_id: UUID) -> bytes:
        """The screen (PNG) of this task's desktop, for people who watch the agent work (S7-T03) or
        see it paused (S7-T07). It changes nothing and never counts as the agent's own look
        (``context.screen``). The caller has proven who asks."""
        parked = self._paused(tenant_id, task_id)
        if parked is not None:
            return self._glimpse(parked, parked.viewing, parked.environment.look)
        context = self.registry.of_task(tenant_id, task_id)
        if context is None or context.environment is None or not needs_desktop(context.tools):
            raise ScreenUnavailable("session_lost")
        return self._glimpse(context, context.watching, context.environment.glimpse)

    @staticmethod
    def _glimpse(
        of: "_Parked | SandboxContext",
        lock: threading.Lock,
        take: Callable[[], dict[str, Any] | None],
    ) -> bytes:
        """One picture serves everyone for ``GLIMPSE_SECONDS`` and is then forgotten."""
        if not lock.acquire(blocking=False):
            raise ScreenUnavailable("too_soon")
        try:
            picture = of.glimpse
            if picture is None:
                taken = take()
                if taken is None:  # the agent is acting: it goes first
                    raise ScreenUnavailable("too_soon")
                picture = base64.b64decode(taken["image"], validate=True)
                of.glimpse = picture
                forget = threading.Timer(GLIMPSE_SECONDS, setattr, (of, "glimpse", None))
                forget.daemon = True
                forget.start()
            return picture
        finally:
            lock.release()

    # ------------------------------------------------------------------ a person takes over (S7-T06)

    def _paused(self, tenant_id: UUID, task_id: UUID) -> _Parked | None:
        """The session a person paused, inside its time. Never one that waits for an approval."""
        parked = self._parked.get((tenant_id, task_id))
        usable = parked is not None and parked.paused and self._clock() < parked.deadline
        return parked if usable else None

    def ask_pause(self, tenant_id: UUID, task_id: UUID, by: UUID) -> None:
        """The agent of this running task starts nothing more; the runner then pauses the task. The
        caller (``screen_view``) has proven who asks."""
        context = self.registry.of_task(tenant_id, task_id)
        if context is None or context.environment is None or not needs_desktop(context.tools):
            raise ScreenUnavailable("session_lost")
        if len(self._parked) >= MAX_PARKED:  # its machine could not be kept
            raise ScreenUnavailable("too_many_paused")
        context.pausing = by

    def control(self, tenant_id: UUID, task_id: UUID, action: dict[str, Any]) -> bytes:
        """One action of the person who holds this paused task's computer, and the screen (PNG) after
        it. The caller has proven the person; the API has recorded the action."""
        parked = self._paused(tenant_id, task_id)
        if parked is None:
            raise ScreenUnavailable("session_lost")
        if not parked.viewing.acquire(timeout=ACT_SECONDS):
            raise ScreenUnavailable("too_soon")
        try:
            if self._paused(tenant_id, task_id) is not parked:
                raise ScreenUnavailable("session_lost")  # handed back while this waited
            parked.glimpse = None
            try:
                parked.environment.use(action)
            except Exception as error:
                code = getattr(error, "code", None)  # the environment's refusal code is fixed
                raise ScreenUnavailable(
                    code if isinstance(code, str) else "screen_unavailable"
                ) from None
            return base64.b64decode(parked.environment.look()["image"], validate=True)
        finally:
            parked.viewing.release()

    def release_parked(self, principal: TenantPrincipal, waiting: Callable[[UUID], bool]) -> int:
        """Destroy this tenant's parked sessions that expired or whose task no longer waits.
        ``waiting`` must answer True when unsure (the deadline still applies)."""
        self._require_manage(principal)
        tenant, now = principal.tenant.tenant_id, self._clock()
        due = [
            task_id
            for (owner, task_id), parked in list(self._parked.items())
            if owner == tenant and (now >= parked.deadline or not waiting(task_id))
        ]
        released = sum(self._discard(principal, task_id, "session_released") for task_id in due)
        return released + self._check_parked(principal)

    def end_due(self, stopped: Callable[[TenantPrincipal, UUID], bool]) -> int:
        """Delete every machine here, working or parked, whose session's time is over or whose task
        ``stopped`` says must end (S7-T08); return how many. ``stopped`` must answer False when
        unsure: the time limit still applies. Safe to call from another thread."""

        def end(due: Callable[[TenantPrincipal, UUID, float], bool]) -> int:
            waiting = list(self._parked.items())
            ended = sum(
                self._discard(p.principal, task_id, "session_released", p)
                for (_, task_id), p in waiting
                if due(p.principal, task_id, p.deadline)
            )
            return ended + sum(
                s._cut()
                for s in self._working
                if not s._closed
                and s.context.environment is not None
                and due(s._principal, s.context.task_id, s.context.ends)
            )

        # the clock first: it needs no database, which may be slow or away
        return end(lambda _p, _t, ends: self._clock() >= ends) + end(lambda p, t, _e: stopped(p, t))

    def _check_parked(self, principal: TenantPrincipal) -> int:
        """Health checks of the desktops that wait for a person (a working one proves itself with every
        action). One that stopped answering is destroyed; its task then ends as a lost session."""
        if self._desktops is None or not isinstance(self._backend, PingableBackend):
            return 0
        lost = 0
        for (owner, task_id), parked in list(self._parked.items()):
            now = self._clock()
            if owner != principal.tenant.tenant_id or now - parked.checked < HEALTH_SECONDS:
                continue
            parked.checked = now
            if not check(self._desktops, principal, task_id, self._backend.ping(parked.handle)):
                lost += self._discard(principal, task_id, "session_lost")
        return lost

    def drop_tenant(self, tenant_id: UUID) -> int:
        """The tenant can no longer be served (suspended): destroy the machines that wait for one of its
        people. Its database context may be refused too, so no record is touched here: ``recover_orphans``
        settles them once the tenant is served again."""
        with self._parking:
            keys = [key for key in self._parked if key[0] == tenant_id]
            handles = [self._parked.pop(key).handle for key in keys]
        for handle in handles:
            try:
                self._backend.destroy(handle)
            except Exception:  # noqa: BLE001 - the provider's own timeout is the backstop
                telemetry.count("nexoro.sandbox.cleanup_failed", backend=self._backend.name)
        return len(handles)

    # ------------------------------------------------------------------ the agent's desktop

    def _free(
        self, principal: TenantPrincipal, task_id: UUID, tools: Iterable[str], cleanup: str
    ) -> None:
        """The machine is gone (or could not be destroyed): the agent may have a new desktop. Best effort:
        ``_sweep_desktops`` frees what this could not."""
        if self._desktops is None or not needs_desktop(tools):
            return
        failed = cleanup != "done"
        try:
            self._desktops.close(
                principal, task_id, "cleanup_failed" if failed else "task_ended", failed=failed
            )
        except Exception:  # noqa: BLE001
            telemetry.count("nexoro.desktop.release_failed")

    def _sweep_desktops(self, principal: TenantPrincipal, now: datetime) -> None:
        """End desktops whose task no longer has a running sandbox record (a worker died in between)."""
        if self._desktops is None or not (live := self._desktops.list_live(principal)):
            return
        # read AFTER the desktops: a record is always written before its desktop
        running = self._repo.list_running(principal, now + timedelta(minutes=5), 1000)
        if len(running) >= 1000:
            return  # not the whole list: ending a desktop on it could end a working one
        busy = {row.task_id for row in running}
        for desktop in live:
            if desktop.attached_task_id is not None and desktop.attached_task_id not in busy:
                self._desktops.close(
                    principal, desktop.attached_task_id, "worker_lost", failed=True
                )

    # ------------------------------------------------------------------ lifecycle

    def run[T](
        self,
        principal: TenantPrincipal,
        task: Task,
        worker: str,
        lease_seconds: int,
        body: Callable[[SandboxSession], T],
        outcome_of: Callable[[T], tuple[str, str | None]],
    ) -> T:
        """Open the sandbox, run ``body`` inside it and always close it. ``SandboxOpenError`` means
        the body never ran. Whatever the body does, the environment is destroyed and the outcome
        recorded; an exception from the body is re-raised after the close."""
        try:
            session = self.open(principal, task, worker, lease_seconds)
        except Exception as error:
            raise SandboxOpenError(error) from error
        outcome: tuple[str, str | None] = ("failed", "internal_error")
        try:
            result = body(session)
            outcome = outcome_of(result)
            return result
        finally:
            session._close(*outcome)

    def open(
        self, principal: TenantPrincipal, task: Task, worker: str, lease_seconds: int
    ) -> SandboxSession:
        """Open the sandbox for the claimed attempt, or raise. StaleClaimError: the claim is no
        longer this worker's. ConflictError: no pinned agent version, or the attempt already has one.
        Whatever fails after the environment exists destroys it again."""
        self._require_manage(principal)
        if not self.enabled:
            raise SandboxConfigurationError("sandbox_disabled")
        if task.tenant_id != principal.tenant.tenant_id:
            raise TenantNotFoundError
        if task.agent_id is None or task.agent_version is None:
            raise ConflictError  # no agent identity, no execution
        required = self._executor.required_isolation(task.tool_scope)
        if not meets(
            self._backend.isolation, required
        ):  # never a weaker boundary: nothing is provisioned
            telemetry.count(
                "nexoro.sandbox.isolation_refused",
                required=required,
                actual=self._backend.isolation,
            )
            raise IsolationUnavailableError(required, self._backend.isolation)
        self.recover_earlier_attempts(
            principal, task
        )  # an expired earlier attempt must not leak its environment
        policy, source = self._egress(principal, task)  # fail closed: a bad policy opens nothing
        limits = self._limits.model_copy(
            update={
                "wall_seconds": max(
                    1, min(self._limits.wall_seconds, int(lease_seconds * LEASE_SHARE))
                )
            }
        )
        spec = SandboxSpec(
            tenant_id=task.tenant_id, task_id=task.id, attempt=task.attempts, agent_id=task.agent_id,
            agent_version=task.agent_version, tools=tuple(task.tool_scope), limits=limits,
            isolation_required=required,
            egress_allow=policy.hosts if policy else (), egress_digest=policy.digest if policy else "",
            desktop=needs_desktop(task.tool_scope),
        )  # fmt: skip
        # The audit record comes FIRST: no row, no provider call. A crash after this line leaves a row that
        # another process can find and clean up (``recover_orphans``); a lost claim provisions nothing.
        stored = self._repo.open(
            principal,
            NewSandbox(
                task_id=task.id, attempt=task.attempts, worker=worker, agent_id=task.agent_id,
                agent_version=task.agent_version, backend=self._backend.name,
                isolation=self._backend.isolation, limits=limits,
            ),
            ClaimFence(task_id=task.id, worker=worker, attempt=task.attempts),
        )  # fmt: skip
        if stored is None:
            raise StaleClaimError
        handle: str | None = None
        with self._parking:
            parked = self._parked.pop((task.tenant_id, task.id), None)
        try:
            if parked is not None:
                handle = parked.handle  # the same environment: nothing new is created
                with parked.viewing:  # a look that already began ends first; no other can begin
                    pass
                if parked.policy != spec.egress_digest:
                    raise ConflictError  # opened under another network policy: never reused
            else:
                if self._desktops is not None and spec.desktop:  # whose it is, before it exists
                    self._desktops.open(principal, task.agent_id, task.id, self._backend.name)
                handle = self._backend.provision(spec)
            started = self._clock()
            context = SandboxContext(
                execution_id=stored.id, tenant_id=task.tenant_id, task_id=task.id, agent_id=task.agent_id,
                agent_version=task.agent_version, worker=worker, attempt=task.attempts,
                tools=frozenset(spec.tools), limits=limits, deadline=started + limits.wall_seconds, clock=self._clock,
                egress=policy, egress_source=source,
                ends=parked.ends if parked is not None else started + SESSION_SECONDS,
            )  # fmt: skip
            if parked is not None:
                parked.environment.rebind(context.require_live)
                context.environment = parked.environment
                context.session_id, context.screen = parked.session_id, parked.screen
                context.kept = parked.kept
            elif self._environment_key is not None and isinstance(
                self._backend, EnvironmentBackend
            ):
                context.environment = Environment(
                    self._backend, handle, self._environment_key, tenant=task.tenant_id,
                    agent=task.agent_id, task=task.id, attempt=task.attempts, live=context.require_live,
                    policy=policy.digest if policy else "",
                )  # fmt: skip
            self.registry.register(context)
        except BaseException:
            cleanup = self._cleanup_failed_open(handle, task)  # never leaves an environment behind
            self._free(principal, task.id, task.tool_scope, cleanup)
            if parked is not None:
                self._close_parked(principal, parked, "session_released", cleanup)
            self._repo.close(
                principal,
                stored.id,
                SandboxClose(
                    status=SandboxStatus.FAILED,
                    outcome_code="sandbox_open_failed",
                    wall_ms=0,
                    steps_run=0,
                    tool_calls=0,
                    denied_calls=0,
                    output_bytes=0,
                    cleanup=cleanup,
                ),
            )
            raise
        if parked is not None:  # handed over: the new record now owns the environment
            self._close_parked(principal, parked, "session_resumed", "done")
        telemetry.count(
            "nexoro.sandbox.opened", backend=self._backend.name, isolation=self._backend.isolation
        )
        session = SandboxSession(
            context=context, execution=stored, principal=principal, executor=self._executor,
            backend=self._backend, handle=handle, repository=self._repo, registry=self.registry,
            clock=self._clock, started=started, park=self._park, free=self._free,
        )  # fmt: skip
        with self._parking:
            self._working = [s for s in self._working if not s._closed] + [session]
        return session

    def _egress(
        self, principal: TenantPrincipal, task: Task
    ) -> tuple[EgressPolicy | None, UUID | None]:
        """(policy, the connection it came from) when a tool in scope reaches the network, else (None, None).
        No granted connection, or an empty list, is deny-all; ambiguity or a malformed list raises."""
        if not self._executor.needs_egress(task.tool_scope):
            return None, None
        found = self._executor.egress_source(principal, task)
        if found is None:
            return EgressPolicy(), None
        return resolve_policy(found[1], self._platform_egress), found[0]

    def _cleanup_failed_open(self, handle: str | None, task: Task) -> Literal["done", "failed"]:
        """Destroy what a failed open may have left. With a handle: that environment. Without one (the provider
        call itself failed or was interrupted, so a sandbox may exist that we never heard about): everything
        of this task up to this attempt, found by identity. ``failed`` whenever it could not be done."""
        try:
            if handle is not None:
                self._backend.destroy(handle)
            elif isinstance(self._backend, RecoverableBackend):
                self._backend.destroy_task(task.id, task.attempts + 1)
            return "done"
        except Exception:  # noqa: BLE001 - recorded as a failed cleanup; the open error is the one raised
            telemetry.count("nexoro.sandbox.cleanup_failed", backend=self._backend.name)
            return "failed"

    def _abandon(
        self,
        principal: TenantPrincipal,
        rows: list[SandboxExecution],
        attempts_before: dict[UUID, int],
    ) -> int:
        """Destroy the environments of ``rows`` (found by task identity, not by a handle in memory) and close
        each still-running row as ABANDONED, ``cleanup`` ``done`` only when the destroy succeeded."""
        closed = 0
        failed_tasks: set[UUID] = set()
        for task_id, before in attempts_before.items():
            try:
                if isinstance(self._backend, RecoverableBackend):
                    self._backend.destroy_task(task_id, before)
                else:
                    failed_tasks.add(
                        task_id
                    )  # this backend cannot be asked: say so, never claim done
            except Exception:  # noqa: BLE001 - the row records the failure
                failed_tasks.add(task_id)
                telemetry.count("nexoro.sandbox.cleanup_failed", backend=self._backend.name)
        for row in rows:
            saved = self._repo.close(
                principal,
                row.id,
                SandboxClose(
                    status=SandboxStatus.ABANDONED, outcome_code="worker_lost", wall_ms=0,
                    steps_run=row.steps_run, tool_calls=row.tool_calls, denied_calls=row.denied_calls,
                    output_bytes=row.output_bytes,
                    cleanup="failed" if row.task_id in failed_tasks else "done",
                ),
            )  # fmt: skip
            closed += saved is not None
        if closed:
            telemetry.count("nexoro.sandbox.recovered", n=closed)
        return closed

    def recover_earlier_attempts(self, principal: TenantPrincipal, task: Task) -> int:
        """The attempt that held this task before is gone (its lease lapsed): destroy its environment and close
        its record. Safe because only the current claim holder can act (every call checks the live claim), so
        the old worker cannot use what it left. Best effort: it never blocks the new attempt."""
        try:
            held = {p.row for p in list(self._parked.values())}  # waiting, not lost
            rows = [
                r
                for r in self._repo.list_executions(principal, task.id, 50)
                if r.status is SandboxStatus.RUNNING
                and r.attempt < task.attempts
                and r.id not in held
            ]
            return self._abandon(principal, rows, {task.id: task.attempts}) if rows else 0
        except Exception:  # noqa: BLE001
            telemetry.count("nexoro.sandbox.recovery_failed")
            return 0

    def recover_orphans(
        self,
        principal: TenantPrincipal,
        task_is_live: Callable[[UUID, int], bool],
        older_than_seconds: float = 60.0,
        limit: int = 50,
        now: datetime | None = None,
    ) -> int:
        """Executions still ``running`` whose task attempt is no longer the live one (a worker died and nothing
        re-claimed the task): destroy and close them. ``task_is_live`` must answer True when unsure."""
        self._require_manage(principal)
        cutoff = (now or datetime.now(UTC)) - timedelta(seconds=older_than_seconds)
        held = {p.row for p in list(self._parked.values())}  # ``release_parked`` owns these
        orphans = [
            r
            for r in self._repo.list_running(principal, cutoff, limit)
            if r.id not in held and not task_is_live(r.task_id, r.attempt)
        ]
        by_task = {
            r.task_id: max(x.attempt for x in orphans if x.task_id == r.task_id) + 1
            for r in orphans
        }
        closed = self._abandon(principal, orphans, by_task) if orphans else 0
        self._sweep_desktops(principal, now or datetime.now(UTC))
        return closed

    def reap(self, principal: TenantPrincipal, opened_before: datetime) -> int:
        """Mark executions that were never closed (a crashed worker) as abandoned."""
        self._require_manage(principal)
        return self._repo.reap(principal, opened_before)

    def list_executions(
        self, principal: TenantPrincipal, task_id: UUID | None, limit: int = 50
    ) -> list[SandboxExecution]:
        return list_executions(self._repo, principal, task_id, limit)
