"""The tool execution boundary: the ONLY place a credential is opened and a provider called.

``ToolExecutor.invoke`` runs one registered tool for one agent, after these checks, in this order.
A refusal never opens a credential and is recorded as ``denied`` with a fixed reason code:

1. the caller is an owner or member of the tenant (the verified principal);
2. the tool is registered (else 404) and the agent, connection and task exist in THIS tenant
   (else 404: another tenant's ids look like missing ones, so a connection can never be borrowed);
3. the agent is enabled and holds a GRANT on this very connection (deny by default, SEC-T6);
4. the named skill is pinned on the agent and its pinned version lists the tool in
   ``required_tools`` (a skill is data: nothing in it is ever executed);
5. the tool is enabled;
6. the connection is active, belongs to the tool's connector and holds every scope the tool needs;
7. a task is named, it is the agent's own and non-terminal, and (PIB-1) the tool is in the
   task's declared ``tool_scope``: the agent's effective permission is its standing grants
   INTERSECTED with that scope, deny by default, gone when the task ends;
8. the input validates against the tool's input schema.

Then the provider is called with a short-lived token, and the output must validate against the
output schema or it is withheld. The execution record keeps ids, status, a fixed error code,
duration, a digest of the input and the size of the output: never a payload, never a credential.
Logs carry the same fixed fields.

NOT built, deliberately: an HTTP route to invoke, a worker that runs tasks, any cross-tenant
identity. ``invoke`` is a service call that a future, separately approved worker identity can use;
today nothing calls it outside tests.
"""

import hashlib
import json
import logging
import math
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

import jsonschema

from app import telemetry
from app.agents.repository import AgentRepository
from app.agents.service import MANAGE_ROLES
from app.connectors.crypto import CredentialError
from app.connectors.models import (
    AgentToolAccess,
    Connection,
    ConnectionStatus,
    ExecutionStatus,
    InvokeRequest,
    InvokeResult,
    ToolDefinition,
    ToolRisk,
)
from app.connectors.provider import (
    REFRESH_REFUSALS,
    EnvironmentProvider,
    ProviderError,
    ToolRegistry,
)
from app.connectors.repository import ConnectorRepository, NewExecution
from app.connectors.service import ConnectionService
from app.core.security.contracts import (
    PermissionDeniedError,
    TenantNotFoundError,
    TenantPrincipal,
)
from app.core.security.service_identity import ServicePrincipal
from app.sandbox.context import ActiveSandboxes, SandboxContext, SandboxViolation
from app.sandbox.egress import EgressPolicyError
from app.sandbox.isolation import strongest
from app.skills.repository import SkillRepository
from app.tasks.models import TERMINAL, ApprovalStatus, Task, TaskStatus
from app.tasks.repository import MAX_ATTEMPTS_CAP, NewApproval, TaskRepository
from app.usage.service import UsageService, record_quietly

logger = logging.getLogger("nexoro.connectors")
# the provider said no to renewing access: shown to the customer as "reauthorisation required"
_TOOL_ID = re.compile(r"[a-z][a-z0-9_.-]{0,63}")  # an exact id: no wildcard can match


class ResourceDenied(Exception):  # noqa: N818 - a refusal, carried as a fixed code
    """A resource guard refuses the call. ``code`` is recorded as the denial reason."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# Tools whose provider call is journaled when the task is for an inbound email: the attempt is
# written down BEFORE the provider is asked and its outcome after, so a retry, a crash or a restart
# can never create a second provider object (a draft) for the same email (``app.comms.drafts``).
JOURNALED_TOOLS = frozenset({"agentidentity.create_draft"})


def _unreviewable(tool_id: str) -> bool:
    """A ``computer.*`` tool that changes something. Unless a person can see the screen it acts on
    (``ToolExecutor(screen_review=True)``, S4-T17), no approval, old or new, lets it run. The
    screenshot only observes."""
    return tool_id.startswith("computer.") and tool_id != "computer.screenshot"


@dataclass(frozen=True, slots=True)
class JournalOpening:
    """``call`` (send ``args``), ``replay`` (return ``output``, no provider call) or ``refuse``."""

    action: Literal["call", "replay", "refuse"]
    args: dict[str, Any] | None = None
    output: dict[str, Any] | None = None
    code: str | None = None
    claim: Any = None  # the in-process proof the provider boundary demands


class ToolJournal(Protocol):
    def open(
        self, principal: TenantPrincipal, task: Task, agent_id: UUID, args: dict[str, Any]
    ) -> JournalOpening: ...

    def done(self, principal: TenantPrincipal, task: Task, output: dict[str, Any]) -> bool: ...

    def failed(
        self, principal: TenantPrincipal, task: Task, code: str, *, definite: bool
    ) -> None: ...


DRAFT_CLAIM_KEY = "__draft_claim__"  # = ``agentidentity.DRAFT_CLAIM_KEY`` (no import: generic here)


def _names_inbound_event(task: Task | None) -> bool:
    inbound = task.input.get("inbound") if task is not None else None
    return isinstance(inbound, dict) and "event_id" in inbound


# A connector may own resources an agent is authorized for one by one (an agent's own mailbox). Its
# guard runs after the generic checks and BEFORE any approval or credential: it returns the input
# with the resolved resource filled in, or raises ``ResourceDenied``.
ResourceGuard = Callable[
    [TenantPrincipal, UUID, Connection, ToolDefinition, dict[str, Any]], dict[str, Any]
]


def _valid(schema: dict[str, Any], instance: object) -> bool:
    validator = jsonschema.Draft202012Validator(schema)
    return next(iter(validator.iter_errors(instance)), None) is None


SCREEN_APPROVAL_SECONDS = 900  # an approval bound to a screen: a waiting desktop costs money
MIN_DECISION_SECONDS = 60  # with less of the session left, nobody is asked any more
DEFAULT_APPROVAL_TTL_SECONDS = 86_400  # unresolved in SECURITY_PLAN ("approval expiry durations")


# Tools that send a message. Once an approval for one is used, no further one is asked for
# unless the record proves nothing left: an unclear result or a worker crash may have delivered it.
SEND_ONCE_TOOLS = frozenset(
    {
        "gmail.send_message",
        "agentmail.send_message",
        "agentmail.reply_message",
        "agentidentity.send_message",
        "slack.send_message",
    }
)
# Error codes that prove the provider never accepted the message.
DEFINITELY_NOT_SENT = frozenset(
    {
        "approval_rejected", "approval_required", "approval_unavailable", "approval_expired",
        "rate_limited", "credential_unavailable", "invalid_input", "bad_request", "unauthorized",
        "forbidden", "not_found", "not_configured", "unknown_tool", "provider_missing",
        "agent_disabled", "agent_stopped", "agent_inactive", "connection_not_granted",
        "connection_unusable",
        "insufficient_scopes", "skill_not_assigned", "task_mismatch", "task_scope_invalid",
        "task_scope_missing", "tool_disabled", "tool_not_required_by_skill",
        "tool_outside_task_scope", "resource_check_failed", "channel_required", "no_channel",
        "send_not_permitted", "mailboxes_not_enabled",
    }
)  # fmt: skip


def approval_digest(
    tool: ToolDefinition, agent_id: UUID, connection_id: UUID, task_id: UUID, payload: object
) -> str:
    """AGT-C2: bind tool and version, agent, connection, task AND the exact payload."""
    parts = [tool.id, tool.version, str(agent_id), str(connection_id), str(task_id), payload]
    return _digest(parts)


def _digest(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


class ToolExecutor:
    def __init__(
        self,
        repository: ConnectorRepository,
        registry: ToolRegistry,
        connections: ConnectionService,
        agents: AgentRepository,
        skills: SkillRepository,
        tasks: TaskRepository | None = None,
        timer: Callable[[], float] = time.perf_counter,
        approval_ttl_seconds: int = DEFAULT_APPROVAL_TTL_SECONDS,
        usage: UsageService | None = None,
        sandboxes: ActiveSandboxes | None = None,
        resource_guards: Mapping[str, ResourceGuard] | None = None,
        journal: ToolJournal | None = None,
        screen_review: bool = False,
    ) -> None:
        self._screen_review = screen_review  # the approver can see the waiting screen
        self._journal = journal
        self._guards = dict(resource_guards or {})
        self._usage = usage
        self.sandboxes = sandboxes
        self._approval_ttl = approval_ttl_seconds
        self._repo = repository
        self._registry = registry
        self._connections = connections
        self._agents = agents
        self._skills = skills
        self._tasks = tasks
        self._timer = timer

    def tool_definition(self, tool_id: str) -> ToolDefinition | None:
        """The registered definition, for describing a tool to a model."""
        return self._registry.tool(tool_id)

    # ------------------------------------------------------------------ what an agent may use

    def agent_tools(self, principal: TenantPrincipal, agent_id: UUID) -> list[AgentToolAccess]:
        """For every tool a skill pinned on the agent names: usable today, and if not, why not."""
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError
        return self._tool_access(principal, agent_id, apply_expiry=True)

    def agent_tools_for_service(
        self, service: ServicePrincipal, agent_id: UUID
    ) -> list[AgentToolAccess]:
        """S4-T21, READ-ONLY: the same answer as ``agent_tools`` for a verified service identity of
        the agent's own tenant (the scheduled draft planner decides whether an email can be
        planned). It lists ids and reasons only, writes nothing (a due expiry makes a connection
        not live; it is not persisted here), and grants no authority: running a tool still goes
        through every check of ``invoke``."""
        if not isinstance(service, ServicePrincipal):
            raise TypeError("a verified service identity is required")
        return self._tool_access(service.principal, agent_id, apply_expiry=False)

    def _tool_access(
        self, principal: TenantPrincipal, agent_id: UUID, *, apply_expiry: bool
    ) -> list[AgentToolAccess]:
        if self._agents.get(principal, agent_id) is None:
            raise TenantNotFoundError
        listed = self._repo.list_connections(
            principal, status=ConnectionStatus.ACTIVE, connector_id=None, limit=200
        )
        live = (
            [
                c
                for c in (
                    self._connections.refresh_status(principal, x)  # an expiry now due is applied
                    for x in listed
                )
                if c.status is ConnectionStatus.ACTIVE
            ]
            if apply_expiry
            else [c for c in listed if self._connections.is_live(c)]
        )
        granted = {
            g.connection_id
            for g in self._repo.list_grants(principal, connection_id=None, agent_id=agent_id)
        }
        out: list[AgentToolAccess] = []
        for assigned in self._skills.list_assignments(principal, agent_id):
            for ref in assigned.skill.required_tools:
                tool = self._registry.tool(ref.name)
                matching: list[Connection] = []
                if tool is None:
                    reason = "tool_not_registered"
                elif not tool.enabled:
                    reason = "tool_disabled"
                else:
                    same = [c for c in live if c.connector_id == tool.connector_id]
                    mine = [c for c in same if c.id in granted]  # no grant, no use
                    matching = [c for c in mine if set(tool.required_scopes) <= set(c.scopes)]
                    reason = (
                        "ok"
                        if matching
                        else "insufficient_scopes"
                        if mine
                        else "connection_not_granted"
                        if same
                        else "no_connection"
                    )
                out.append(
                    AgentToolAccess(
                        tool_id=ref.name,
                        skill_id=assigned.skill_id,
                        skill_version=assigned.skill.version,
                        available=reason == "ok",
                        reason=reason,
                        connection_ids=[c.id for c in matching],
                    )
                )
        return out

    # ------------------------------------------------------------------ invoke

    @property
    def enforcing(self) -> bool:
        """True when this executor only runs tool calls that carry a valid, active sandbox context.
        An executor built without a registry is a unit-test double and is never accepted by the
        production wiring (see ``SandboxManager.assert_ready``)."""
        return self.sandboxes is not None

    def required_isolation(self, tool_ids: Iterable[str]) -> str:
        """The strongest isolation any tool in ``tool_ids`` demands (``logical`` when none)."""
        return strongest(t.isolation for i in tool_ids if (t := self._registry.tool(i)) is not None)

    def needs_egress(self, tool_ids: Iterable[str]) -> bool:
        return any(t.egress for i in tool_ids if (t := self._registry.tool(i)) is not None)

    def egress_source(
        self, principal: TenantPrincipal, task: Task
    ) -> tuple[UUID, str | None] | None:
        """(connection, its ``allowed_domains`` text) for the ONE active connection of a networked
        connector that this task's agent is granted; None when there is none. Two or more is
        ambiguous about whose domain list applies, so it raises: fail closed, never pick one."""
        if task.agent_id is None:
            return None
        connectors = {
            t.connector_id
            for i in task.tool_scope
            if (t := self._registry.tool(i)) is not None and t.egress
        }
        live = self._repo.list_connections(
            principal, status=ConnectionStatus.ACTIVE, connector_id=None, limit=200
        )
        granted = {
            g.connection_id
            for g in self._repo.list_grants(principal, connection_id=None, agent_id=task.agent_id)
        }
        mine = [c for c in live if c.connector_id in connectors and c.id in granted]
        if len(mine) > 1:
            raise EgressPolicyError("egress_connection_ambiguous")
        return (mine[0].id, mine[0].metadata.get("allowed_domains")) if mine else None

    def _admit(
        self, principal: TenantPrincipal, request: InvokeRequest, context: SandboxContext | None
    ) -> SandboxContext | None:
        """Independent of the runner: the context must be the registered, active one (when this
        executor enforces), and the call must match its tenant, task, agent, tool set and budget."""
        if self.sandboxes is not None:
            context = self.sandboxes.require(context)
        if context is not None:
            context.authorize_call(
                tenant_id=principal.tenant.tenant_id,
                task_id=request.task_id,
                agent_id=request.agent_id,
            )
        return context

    @staticmethod
    def _claim_held(task: Task | None, context: SandboxContext) -> None:
        if (
            task is None
            or task.status is not TaskStatus.RUNNING
            or task.claimed_by != context.worker
            or task.attempts != context.attempt
            or task.agent_version != context.agent_version
        ):
            raise SandboxViolation("claim_not_held")  # the claim or the pinned version moved

    def invoke(
        self,
        principal: TenantPrincipal,
        request: InvokeRequest,
        context: SandboxContext | None = None,
    ) -> InvokeResult:
        """One tool call through every control (see the module docstring). Instrumented: a span per
        call (child of the step span when one is open) and low-cardinality metrics, carrying ids,
        statuses and fixed codes only, never the input, the output or a credential."""
        context = self._admit(principal, request, context)
        with telemetry.span(
            "nexoro.tool.invoke",
            tenant_id=principal.tenant.tenant_id,
            task_id=request.task_id,
            step_id=request.step_id,
            agent_id=request.agent_id,
            connection_id=request.connection_id,
            tool_id=request.tool_id,
        ) as sp:
            result = self._invoke(principal, request, context)
            record = result.execution
            sp.set("execution_id", record.id)
            sp.set("status", record.status)
            sp.set("approval_id", result.approval_id)
            sp.set("tool_version", record.tool_version)
            if record.error_code is not None:
                sp.set("error_code", record.error_code)
                if record.status is ExecutionStatus.FAILED:
                    sp.error(record.error_code)
            tool = self._registry.tool(record.tool_id)
            record_quietly(  # optional accounting: never changes how the call ended
                self._usage,
                "record_tool_execution",
                principal,
                record,
                tool.connector_id if tool else None,
            )
            risk = tool.risk if tool else None
            telemetry.count(
                "nexoro.tool.invocations",
                tool_id=record.tool_id,
                outcome=record.status,
                error_code=record.error_code,
                risk=risk,
            )
            telemetry.observe(
                "nexoro.tool.duration_ms",
                record.duration_ms,
                tool_id=record.tool_id,
                outcome=record.status,
            )
            telemetry.log(
                "tool.invoked",
                tenant_id=principal.tenant.tenant_id,
                task_id=request.task_id,
                agent_id=request.agent_id,
                execution_id=record.id,
                tool_id=record.tool_id,
                outcome=record.status,
                error_code=record.error_code,
            )
            if context is not None:
                context.account_result(result.output, record.status is ExecutionStatus.DENIED)
            return result

    def _invoke(
        self, principal: TenantPrincipal, request: InvokeRequest, context: SandboxContext | None
    ) -> InvokeResult:
        if principal.tenant.role not in MANAGE_ROLES:
            raise PermissionDeniedError
        tool = self._registry.tool(request.tool_id)
        agent = self._agents.get(principal, request.agent_id)
        connection = self._repo.get_connection(principal, request.connection_id)
        if connection is not None:  # an expiry that has come due is applied first
            connection = self._connections.refresh_status(principal, connection)
        task = (
            self._tasks.get_task(principal, request.task_id)
            if self._tasks and request.task_id
            else None
        )
        if (
            tool is None
            or agent is None
            or connection is None
            or (request.task_id and task is None)
        ):
            raise TenantNotFoundError
        if context is not None:
            self._claim_held(task, context)
        started = self._timer()

        def record(
            status: ExecutionStatus,
            code: str | None = None,
            *,
            skill: tuple[UUID, int] | None = None,
            output: dict[str, Any] | None = None,
            approval_id: UUID | None = None,
        ) -> InvokeResult:
            size = len(json.dumps(output, default=str)) if output is not None else None
            execution = self._repo.insert_execution(
                principal,
                NewExecution(
                    id=uuid4(),
                    tool_id=tool.id,
                    tool_version=tool.version,
                    connection_id=connection.id,
                    agent_id=agent.id,
                    skill_id=skill[0] if skill else None,
                    skill_version=skill[1] if skill else None,
                    task_id=request.task_id,
                    status=status,
                    error_code=code,
                    duration_ms=int((self._timer() - started) * 1000),
                    input_digest=_digest(request.input),
                    output_bytes=size,
                ),
            )
            logger.info(
                "tool execution tool=%s status=%s code=%s ms=%d",
                tool.id,
                status.value,
                code,
                execution.duration_ms,
            )
            return InvokeResult(
                execution=execution,
                output=output if status is ExecutionStatus.SUCCEEDED else None,
                approval_id=approval_id,
            )

        denial = self._denial(
            principal, request, tool, connection, agent.enabled, task, context, agent.staff_stopped
        )
        if denial is not None:
            return record(ExecutionStatus.DENIED, denial[0], skill=denial[1])
        pinned = self._pinned(principal, request)
        if pinned is None:  # unreachable after _denial; kept so the types and the refusal agree
            return record(ExecutionStatus.DENIED, "skill_not_assigned")
        if not _valid(tool.input_schema, request.input):
            return record(ExecutionStatus.FAILED, "invalid_input", skill=pinned)
        provider = self._registry.provider(tool.connector_id)
        if provider is None:
            return record(ExecutionStatus.FAILED, "provider_missing", skill=pinned)
        guard = self._guards.get(tool.id) or self._guards.get(tool.connector_id)
        if guard is not None:  # the resource (an inbox) must be THIS agent's; fixed into the input
            try:
                resolved = guard(principal, request.agent_id, connection, tool, dict(request.input))
            except ResourceDenied as denied:
                return record(ExecutionStatus.DENIED, denied.code, skill=pinned)
            except Exception:  # a guard bug fails closed, with a fixed code
                return record(ExecutionStatus.DENIED, "resource_check_failed", skill=pinned)
            request = request.model_copy(update={"input": resolved})
        facts: dict[str, Any] | None = None  # what else the approval is bound to
        approval_facts = getattr(provider, "approval_facts", None)
        if approval_facts is not None:  # a screen action: re-checked now, just before it may run
            try:
                found = approval_facts(context, tool.id, request.input)
            except ProviderError as error:
                return record(ExecutionStatus.FAILED, error.code, skill=pinned)
            if found is not None:
                facts, changed = found
                self._revoke_stale(principal, request, tool, facts)
                if changed:
                    return record(ExecutionStatus.FAILED, "screen_changed", skill=pinned)
                if self._forgotten_actions(principal, request, context):
                    return record(ExecutionStatus.DENIED, "already_acted", skill=pinned)
        if tool.risk is ToolRisk.SENSITIVE or _unreviewable(tool.id):  # PIB-5, before credentials
            last = context is not None and context.attempt >= MAX_ATTEMPTS_CAP
            gate = self._approval_gate(
                principal, request, tool, facts, last_start=last, context=context
            )
            if gate is not None:
                return record(ExecutionStatus.DENIED, gate[0], skill=pinned, approval_id=gate[1])
            if facts is not None and context is not None:
                context.acted += 1  # counted once its approval is spent, whatever comes of it
        journaled = tool.id in JOURNALED_TOOLS
        claim: Any = None
        if journaled:
            if self._journal is None:  # no ledger: a draft could be duplicated
                return record(ExecutionStatus.DENIED, "journal_unavailable", skill=pinned)
            if task is None or not _names_inbound_event(task):  # a draft answers ONE inbound email
                return record(ExecutionStatus.DENIED, "draft_requires_inbound_event", skill=pinned)
            opening = self._journal.open(principal, task, agent.id, dict(request.input))
            if opening.action == "refuse":
                return record(
                    ExecutionStatus.DENIED, opening.code or "journal_refused", skill=pinned
                )
            if opening.action == "replay" and opening.output is not None:
                return record(ExecutionStatus.SUCCEEDED, skill=pinned, output=opening.output)
            request = request.model_copy(update={"input": opening.args or {}})
            claim = opening.claim

        def close(code: str, *, definite: bool) -> None:
            if journaled and self._journal is not None and task is not None:
                try:
                    self._journal.failed(principal, task, code, definite=definite)
                except (
                    Exception
                ):  # the row stays ``creating``: refused later, never retried blindly
                    logger.warning("draft journal could not record a failure (details withheld)")

        try:
            if isinstance(provider, EnvironmentProvider):
                if context is None:
                    raise ProviderError("environment_required")
                output = provider.execute_in_environment(context, tool.id, request.input)
            else:
                try:
                    token = self._connections.access_token(principal, connection)
                except ProviderError as error:  # only the token refresh can raise this
                    if error.code not in REFRESH_REFUSALS:
                        raise
                    close("refresh_refused", definite=True)  # no tool request was ever sent
                    return record(ExecutionStatus.FAILED, "refresh_refused", skill=pinned)
                call_input = (
                    {**request.input, DRAFT_CLAIM_KEY: claim} if journaled else request.input
                )  # the claim rides outside the recorded input (and is never sent)
                output = provider.execute(tool.id, call_input, token)
        except CredentialError:
            close("credential_unavailable", definite=True)  # no request was ever sent
            return record(ExecutionStatus.FAILED, "credential_unavailable", skill=pinned)
        except ProviderError as error:
            sure = getattr(provider, "failure_is_definite", None)
            close(error.code, definite=bool(sure(error)) if sure is not None else False)
            return record(ExecutionStatus.FAILED, error.code, skill=pinned)
        except Exception:  # a provider bug must not leak: record a fixed code and move on
            close("provider_error", definite=False)  # whether the provider acted is unknown
            return record(ExecutionStatus.FAILED, "provider_error", skill=pinned)
        if not _valid(tool.output_schema, output):
            close("invalid_output", definite=False)  # an answer we cannot read: it may exist
            return record(ExecutionStatus.FAILED, "invalid_output", skill=pinned)  # data withheld
        if journaled and self._journal is not None and task is not None:
            try:
                stored = self._journal.done(principal, task, output)
            except Exception:
                stored = False
            if not stored:  # the draft exists but its id is not stored: never report success
                logger.warning("draft journal could not record the result (details withheld)")
                return record(
                    ExecutionStatus.FAILED, "draft_record_failed", skill=pinned
                )  # row stays uncertain
        return record(ExecutionStatus.SUCCEEDED, skill=pinned, output=output)

    # ------------------------------------------------------------------ approvals (PIB-5)

    def _revoke_stale(
        self,
        principal: TenantPrincipal,
        request: InvokeRequest,
        tool: ToolDefinition,
        facts: dict[str, Any],
    ) -> None:
        """An approval given for another session or screen than the one there now is withdrawn."""
        if self._tasks is None or request.task_id is None:
            return
        for approval in self._tasks.list_approvals(
            principal, status=ApprovalStatus.APPROVED, task_id=request.task_id, limit=100
        ):
            if approval.tool_id.startswith(f"{tool.connector_id}.") and any(
                approval.payload.get(k) != v for k, v in facts.items()
            ):
                self._tasks.revoke_approval(principal, approval.id)

    def revoke_lost_sessions(
        self, principal: TenantPrincipal, task_id: UUID, held: UUID | None
    ) -> bool:
        """An approval bound to a session that is no longer held can never run: withdraw it and
        say so. Called before an environment is opened, so none replaces the lost one."""
        if self._tasks is None:
            return False
        lost = [
            a
            for a in self._tasks.list_approvals(
                principal, status=ApprovalStatus.APPROVED, task_id=task_id, limit=100
            )
            if "session" in a.payload and a.payload["session"] != str(held)
        ]
        for approval in lost:
            self._tasks.revoke_approval(principal, approval.id)
        return bool(lost)

    def _forgotten_actions(
        self, principal: TenantPrincipal, request: InvokeRequest, context: SandboxContext | None
    ) -> bool:
        """A retried step starts over and would repeat a screen action it already performed. It may
        act only while its conversation knows every action approved and done in this step."""
        if self._tasks is None or request.task_id is None:
            return False
        used = self._tasks.list_approvals(
            principal, status=ApprovalStatus.CONSUMED, task_id=request.task_id, limit=100
        )
        done = sum(a.step_id == request.step_id and "screen" in a.payload for a in used)
        return done > (context.acted if context is not None else 0)

    def _approval_gate(
        self,
        principal: TenantPrincipal,
        request: InvokeRequest,
        tool: ToolDefinition,
        facts: dict[str, Any] | None = None,
        *,
        last_start: bool = False,
        context: SandboxContext | None = None,
    ) -> tuple[str, UUID | None] | None:
        """None only when a human-approved approval of EXACTLY this call was just consumed (single
        use, atomically). Otherwise the fixed reason, and the approval that was asked for."""
        if self._tasks is None or request.task_id is None:
            return "approval_unavailable", None  # fail closed: nowhere to record or find one
        payload = {**request.input, **(facts or {})}  # exactly what the person is shown
        digest = approval_digest(
            tool, request.agent_id, request.connection_id, request.task_id, payload
        )
        blocked = _unreviewable(tool.id) and not (self._screen_review and facts is not None)
        for _ in range(2):  # a decision can land between our consume and our request
            if (
                not blocked
                and self._tasks.consume_approval(principal, request.task_id, digest) is not None
            ):
                return None
            if tool.id in SEND_ONCE_TOOLS:
                spent = self._spent_send(principal, request.task_id, tool.id, digest)
                if spent is not None:
                    return spent, None
            if facts is not None and last_start:
                return "action_limit", None  # the task cannot start again to do it: ask nobody
            left = context.seconds_left() if context is not None else math.inf
            if facts is not None and left < MIN_DECISION_SECONDS:
                return "session_time_limit", None  # nobody could decide in the time left
            asked = self._tasks.request_approval(
                principal,
                request.task_id,
                NewApproval(
                    step_id=request.step_id,
                    agent_id=request.agent_id,
                    tool_id=tool.id,
                    tool_version=tool.version,
                    connection_id=request.connection_id,
                    payload=payload,
                    payload_digest=digest,
                    ttl_seconds=self._approval_ttl
                    if facts is None
                    else round(min(self._approval_ttl, SCREEN_APPROVAL_SECONDS, left)),
                ),
            )
            if asked is None:
                return "approval_unavailable", None
            approval = asked[0]
            if asked[1]:
                telemetry.count("nexoro.approvals.requested", tool_id=tool.id, risk=tool.risk)
            if approval.status is ApprovalStatus.REJECTED:
                return "approval_rejected", approval.id
            if approval.status is ApprovalStatus.PENDING:
                return "approval_required", approval.id
            if blocked:  # approved earlier: it is never consumed, so it never runs
                return "screen_review_unavailable", None
        return "approval_required", approval.id

    def _spent_send(
        self, principal: TenantPrincipal, task_id: UUID, tool_id: str, digest: str
    ) -> str | None:
        """Why this task may not ask to send again; None when every used approval is accounted."""
        if self._tasks is None:
            return "approval_unavailable"
        used = [
            a
            for a in self._tasks.list_approvals(
                principal, status=ApprovalStatus.CONSUMED, task_id=task_id, limit=200
            )
            if a.tool_id == tool_id
        ]
        if not used:
            return None
        records = self._repo.list_executions(
            principal,
            tool_id=tool_id,
            agent_id=None,
            task_id=task_id,
            connection_id=None,
            limit=200,
        )
        sent = sum(r.status is ExecutionStatus.SUCCEEDED for r in records)
        not_sent = sum(
            r.status is ExecutionStatus.FAILED and r.error_code in DEFINITELY_NOT_SENT
            for r in records
        )
        if len(used) > sent + not_sent:
            return "outcome_unknown"  # a used approval with no proven result: a person must check
        # shortcut: records carry no payload digest, so a refusal of another email also counts here;
        # store the approval id on the execution record if one task ever sends many emails.
        if sum(a.payload_digest == digest for a in used) > not_sent:
            return "already_sent"
        return None

    # ------------------------------------------------------------------ helpers

    def _pinned(
        self, principal: TenantPrincipal, request: InvokeRequest
    ) -> tuple[UUID, int] | None:
        for assigned in self._skills.list_assignments(principal, request.agent_id):
            if assigned.skill_id == request.skill_id:
                return assigned.skill_id, assigned.skill.version
        return None

    def _denial(
        self,
        principal: TenantPrincipal,
        request: InvokeRequest,
        tool: ToolDefinition,
        connection: Connection,
        agent_enabled: bool,
        task: Any,
        context: SandboxContext | None = None,
        agent_stopped: bool = False,
    ) -> tuple[str, tuple[UUID, int] | None] | None:
        """(reason code, the skill pin if one is proven) for the first failed check, or None."""
        if (
            agent_stopped
        ):  # staff stop (S5-T11): its own code, checked before the client's own switch
            return "agent_stopped", None
        if not agent_enabled:
            return "agent_disabled", None
        grants = self._repo.list_grants(
            principal, connection_id=connection.id, agent_id=request.agent_id
        )
        if not grants:  # same tenant and enough scopes is not enough: the agent must be granted
            return "connection_not_granted", None
        pinned = self._pinned(principal, request)
        if pinned is None:
            return "skill_not_assigned", None
        required = {
            ref.name
            for a in self._skills.list_assignments(principal, request.agent_id)
            if a.skill_id == request.skill_id
            for ref in a.skill.required_tools
        }
        if tool.id not in required:
            return "tool_not_required_by_skill", pinned
        if not tool.enabled:
            return "tool_disabled", pinned
        if (
            connection.status is not ConnectionStatus.ACTIVE
            or connection.connector_id != tool.connector_id
        ):
            return "connection_unusable", pinned
        if not set(tool.required_scopes) <= set(connection.scopes):
            return "insufficient_scopes", pinned
        if task is not None and (task.agent_id != request.agent_id or task.status in TERMINAL):
            return "task_mismatch", pinned
        # PIB-1: the standing grant above is necessary, not sufficient. The current task must
        # itself declare this tool; no task, an empty or a malformed scope all fail closed.
        if task is None or not task.tool_scope:
            return "task_scope_missing", pinned
        if not all(_TOOL_ID.fullmatch(entry) for entry in task.tool_scope):
            return "task_scope_invalid", pinned
        if tool.id not in task.tool_scope:
            return "tool_outside_task_scope", pinned
        if context is not None and tool.id not in context.tools:
            return "tool_outside_task_scope", pinned  # the sandbox's own capability set agrees
        if tool.egress and context is not None and context.egress_source != connection.id:
            return "connection_not_bound", pinned  # the policy belongs to one connection
        return None
