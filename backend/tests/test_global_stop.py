# ruff: noqa: E501, F811
"""S5-T11 slice 3 (offline): ALL execution stopped by staff. Claims are refused everywhere, a running task stops at the next
safe boundary and ends for good with its own code, a lapsed lease settles with that code instead of a retry, and the stop
order is all execution, then tenant, then agent. ``halted`` stands in for ``platform_controls`` (SQL: ``test_pg_global_stop``)."""

from app.tasks.models import StepStatus, TaskStatus
from app.tasks.repository import AGENT_STOPPED, EXECUTION_STOPPED, LEASE_EXPIRED, TENANT_SUSPENDED
from tests.test_connectors import OWNER
from tests.test_task_runner import HOOKS, TWO_STEPS, Rig, rig  # noqa: F401 - fixture

TENANT = OWNER.tenant.tenant_id


def test_nothing_is_claimed_while_all_execution_is_stopped_and_the_resume_allows_it(
    rig: Rig,
) -> None:
    task = rig.task(TWO_STEPS(rig))
    rig.env.task_repo.halted = True
    assert rig.run().outcome == "idle" and rig.tasks.claim(OWNER, "w9") is None
    assert (
        rig.tasks.get(OWNER, task.id).status is TaskStatus.QUEUED
        and len(rig.env.gmail_calls()) == 0
    )
    rig.env.task_repo.halted = False
    assert rig.run().outcome == "completed"


def test_a_running_task_stops_at_the_boundary_ends_for_good_and_is_not_retried(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig))
    HOOKS.append(
        lambda: setattr(rig.env.task_repo, "halted", True)
    )  # staff stop everything mid-call
    report = rig.run()
    HOOKS.clear()
    assert (report.outcome, report.error_code) == ("stopped", EXECUTION_STOPPED)
    assert len(rig.env.gmail_calls()) == 1  # the call in flight was not recalled; no second call
    after = rig.tasks.get(OWNER, task.id)
    assert (after.status, after.error_code, after.claimed_by) == (
        TaskStatus.FAILED,
        EXECUTION_STOPPED,
        None,
    )
    assert after.error_code not in (LEASE_EXPIRED, TENANT_SUSPENDED, AGENT_STOPPED)
    assert [s.status for s in rig.tasks.steps(OWNER, task.id)][-1] is not StepStatus.COMPLETED
    rig.env.task_repo.halted = False
    assert rig.run().outcome == "idle"  # failed is final: nothing restarts it by itself


def test_a_lapsed_lease_while_stopped_ends_for_good_with_the_stop_code(rig: Rig) -> None:
    rig.task(TWO_STEPS(rig))
    claimed = rig.tasks.claim(OWNER, "w1", 5)
    assert claimed is not None
    rig.env.task_repo.halted = True
    rig.env.clock.advance(seconds=30)  # the lease runs out while the stop is on
    assert rig.tasks.settle_expired(OWNER) == 1
    after = rig.tasks.get(OWNER, claimed.id)
    assert (after.status, after.error_code) == (
        TaskStatus.FAILED,
        EXECUTION_STOPPED,
    )  # attempts remain, still final


def test_the_same_lapse_without_the_stop_is_still_a_normal_retry(rig: Rig) -> None:
    rig.task(TWO_STEPS(rig))
    claimed = rig.tasks.claim(OWNER, "w1", 5)
    assert claimed is not None
    rig.env.clock.advance(seconds=30)
    assert rig.tasks.settle_expired(OWNER) == 1
    after = rig.tasks.get(OWNER, claimed.id)
    assert (after.status, after.error_code) == (TaskStatus.RETRYING, LEASE_EXPIRED)


def test_the_stop_order_is_all_execution_then_the_tenant_then_the_agent(rig: Rig) -> None:
    repo = rig.env.task_repo
    assert rig.tasks.stop_reason(OWNER, rig.agent) is None
    repo.stopped_agents.add(rig.agent)
    assert rig.tasks.stop_reason(OWNER, rig.agent) == AGENT_STOPPED
    repo.suspended.add(TENANT)
    assert rig.tasks.stop_reason(OWNER, rig.agent) == TENANT_SUSPENDED
    repo.halted = True
    assert rig.tasks.stop_reason(OWNER, rig.agent) == EXECUTION_STOPPED
    assert rig.tasks.stop_reason(OWNER) == EXECUTION_STOPPED


def test_a_lease_that_ran_out_during_the_stop_stays_final_even_if_the_stop_is_lifted_before_it_is_settled(
    rig: Rig,
) -> None:
    rig.task(TWO_STEPS(rig))
    claimed = rig.tasks.claim(OWNER, "w1", 5)
    assert claimed is not None
    rig.env.task_repo.halted = True  # renewals are refused from here on
    rig.env.clock.advance(seconds=30)  # the lease runs out during the stop
    rig.env.task_repo.halted = False  # lifted BEFORE anything settled the lapse
    assert rig.tasks.settle_expired(OWNER) == 1
    after = rig.tasks.get(OWNER, claimed.id)
    assert (after.status, after.error_code) == (
        TaskStatus.FAILED,
        EXECUTION_STOPPED,
    )  # never retrying / lease_expired


def test_a_lease_that_ran_out_before_the_stop_or_after_the_resume_is_an_ordinary_lapse(
    rig: Rig,
) -> None:
    rig.task(TWO_STEPS(rig))
    early = rig.tasks.claim(OWNER, "w1", 5)
    assert early is not None
    rig.env.clock.advance(seconds=30)  # ran out BEFORE the stop
    rig.env.task_repo.halted = True
    rig.env.clock.advance(seconds=10)
    rig.env.task_repo.halted = False
    assert rig.tasks.settle_expired(OWNER) == 1
    assert (rig.tasks.get(OWNER, early.id).status, rig.tasks.get(OWNER, early.id).error_code) == (
        TaskStatus.RETRYING,
        LEASE_EXPIRED,
    )
    late = rig.tasks.claim(OWNER, "w2", 5)  # a new claim made after the resume, lapsing after it
    assert late is not None
    rig.env.clock.advance(seconds=30)
    assert rig.tasks.settle_expired(OWNER) == 1
    assert rig.tasks.get(OWNER, late.id).error_code == LEASE_EXPIRED
