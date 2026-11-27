"""Task intake for the three operating modes, over the existing ``TaskService.create``:

- independent: ``agent_id`` names one agent; the task runs on that agent alone (its pinned version,
  tier, skills and scope) and nothing orchestrates it.
- coordinated: no ``agent_id``; the task goes to the tenant's coordinator (Lead) agent, which may
  delegate through the delegation module.
- hybrid: both kinds side by side in one tenant; each task records one owner (``agent_id``).

Tenant, enabled and published checks are those of ``TaskService.create``; an agent outside the
caller's tenant is "not found" there."""

from uuid import UUID

from app.core.security.contracts import TenantPrincipal
from app.execution.delegation import DelegationPolicy
from app.tasks.models import Step, Task, TaskCreate
from app.tasks.service import TaskService


class IntakeError(Exception):
    """A fixed, safe reason the task was not accepted."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def submit_task(
    tasks: TaskService,
    policy: DelegationPolicy,
    principal: TenantPrincipal,
    title: str,
    instructions: str,
    agent_id: UUID | None = None,
    coordinator_id: UUID | None = None,
    tool_scope: list[str] | None = None,
) -> Task:
    """``agent_id``: an independent task for that agent. Otherwise a team task for
    ``coordinator_id``, or for the tenant's only coordinator (several coordinators are several
    teams: name one)."""
    if agent_id is not None and coordinator_id is not None:
        raise IntakeError("agent_or_coordinator")
    if agent_id is None:
        leads = {UUID(w["id"]) for w in tasks.workforce(principal, coordinators=True)}
        if coordinator_id is not None:
            if coordinator_id not in leads:
                raise IntakeError("not_a_coordinator")
            agent_id = coordinator_id
        elif len(leads) == 1:
            (agent_id,) = leads
        else:
            raise IntakeError("no_coordinator" if not leads else "ambiguous_coordinator")
    alias = policy.tier_aliases.get(tasks.agent_tier(principal, agent_id))
    if alias is None:
        raise IntakeError("tier_unconfigured")
    team = tasks.is_coordinator(principal, agent_id)  # a task given to a Lead IS a team task
    return tasks.create(
        principal,
        TaskCreate(
            title=title,
            description=instructions[:2000],
            agent_id=agent_id,
            tool_scope=tool_scope or [],  # deny by default: only tools named here may run
            input={"intake": "team" if team else "direct"},
            steps=[{"title": "work", "input": {"model": {"model": alias, "prompt": instructions}}}],
        ),
    )


def mode_of(task: Task, steps: list[Step]) -> str:
    """How a task ran: ``delegated`` (a specialist's child), ``consolidation``, ``coordinated`` (it
    delegated), or ``direct`` (one agent, no orchestration)."""
    if "delegation" in task.input:
        return "delegated"
    if "synthesis_of" in task.input:
        return "consolidation"
    if any(s.output and "delegation" in s.output for s in steps):
        return "coordinated"
    return "direct"
