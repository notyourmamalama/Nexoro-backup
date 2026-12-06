# ruff: noqa: E501, F811
"""S5-T11 slice 2 (offline): a staff-stopped AGENT is refused new claims and its running task stops at the next safe
boundary with its own outcome, while the tenant stop keeps precedence. Real task engine, executor and runner over
in-memory stores; ``stop_agent`` stands in for ``nexoro_admin.set_agent_stop`` (PostgreSQL: ``test_pg_agent_stop``)."""

from app.tasks.models import StepStatus, TaskStatus
from app.tasks.repository import AGENT_STOPPED, LEASE_EXPIRED, TENANT_SUSPENDED
from tests.test_connectors import OWNER
from tests.test_task_runner import HOOKS, TWO_STEPS, Rig, rig  # noqa: F401 - fixture

TENANT = OWNER.tenant.tenant_id


def stop(rig: Rig) -> None:
    rig.env.task_repo.stop_agent(TENANT, rig.agent)


def test_a_stopped_agents_task_is_not_claimed_and_a_resume_allows_it(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig))
    stop(rig)
    assert rig.run().outcome == "idle"
    assert rig.tasks.get(OWNER, task.id).status is TaskStatus.QUEUED
    assert len(rig.env.gmail_calls()) == 0
    rig.env.task_repo.stopped_agents.clear()
    assert rig.run().outcome == "completed"


def test_a_running_task_stops_with_its_own_outcome_and_no_further_call(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig))
    HOOKS.append(lambda: stop(rig))  # staff stop the agent while step 1's call is in flight
    report = rig.run()
    HOOKS.clear()
    assert (report.outcome, report.error_code) == ("stopped", AGENT_STOPPED)
    assert len(rig.env.gmail_calls()) == 1  # the call in flight was not recalled; no second one
    after = rig.tasks.get(OWNER, task.id)
    assert (after.status, after.error_code) == (TaskStatus.FAILED, AGENT_STOPPED)
    assert after.error_code not in (LEASE_EXPIRED, TENANT_SUSPENDED) and after.claimed_by is None
    assert [s.status for s in rig.tasks.steps(OWNER, task.id)] == [StepStatus.CANCELLED] * 2
    rig.env.task_repo.stopped_agents.clear()
    assert rig.run().outcome == "idle"  # not retried by itself after the resume


def test_the_tenant_stop_wins_when_both_apply(rig: Rig) -> None:
    rig.task(TWO_STEPS(rig))
    HOOKS.append(lambda: (stop(rig), rig.env.task_repo.suspend(TENANT)))
    report = rig.run()
    HOOKS.clear()
    assert (report.outcome, report.error_code) == ("stopped", TENANT_SUSPENDED)


def test_the_executor_refuses_a_stopped_agent_even_if_the_worker_has_not_noticed(rig: Rig) -> None:
    """The row says stopped but no worker check has fired yet: the tool call itself is denied, nothing is sent."""
    task = rig.task(TWO_STEPS(rig))
    row = rig.env.agents._rows[(TENANT, rig.agent)]  # noqa: SLF001
    rig.env.agents._rows[(TENANT, rig.agent)] = row.model_copy(update={"staff_stopped": True})  # noqa: SLF001
    rig.run()
    assert len(rig.env.gmail_calls()) == 0
    assert rig.tasks.get(OWNER, task.id).status is TaskStatus.FAILED
    assert rig.tasks.get(OWNER, task.id).error_code == "agent_stopped"
