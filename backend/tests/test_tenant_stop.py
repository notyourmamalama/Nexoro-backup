# ruff: noqa: E501, F811
"""S5-T11 slice 1 (offline): a suspended tenant is refused new claims and a running task stops at the next
safe boundary with its own outcome. Real task engine, executor and runner over in-memory stores. The in-memory
``suspend`` stands in for ``nexoro_admin.set_tenant_status`` (the PostgreSQL behaviour is in ``test_pg_tenant_stop``)."""

from typing import Any
from uuid import uuid4

from app.tasks.models import StepStatus, TaskStatus
from app.tasks.repository import LEASE_EXPIRED, TENANT_SUSPENDED
from tests.test_connectors import OWNER
from tests.test_escalation import World, say
from tests.test_task_runner import HOOKS, TWO_STEPS, Rig, rig  # noqa: F401 - fixture

TENANT = OWNER.tenant.tenant_id


def suspend(rig: Rig) -> None:
    rig.env.task_repo.suspend(TENANT)


def resume(rig: Rig) -> None:
    rig.env.task_repo.suspended.clear()


def after_start_step(rig: Rig, then: Any) -> None:
    """Run ``then`` once, right after the first step is marked started (between the step boundary and its work)."""
    start, fired = rig.tasks.start_step, []

    def hooked(*a: Any, **k: Any) -> Any:
        out = start(*a, **k)
        if not fired:
            fired.append(1)
            then()
        return out

    rig.tasks.start_step = hooked  # type: ignore[method-assign]


def test_a_suspended_tenant_is_refused_a_new_claim_and_a_resume_allows_it(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig))
    suspend(rig)
    assert rig.run().outcome == "idle"  # nothing claimed, nothing run
    assert rig.tasks.get(OWNER, task.id).status is TaskStatus.QUEUED
    assert len(rig.env.gmail_calls()) == 0
    resume(rig)
    assert rig.run().outcome == "completed"


def test_a_running_task_stops_with_its_own_outcome_and_no_further_call(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig))
    HOOKS.append(lambda: suspend(rig))  # staff suspend while step 1's call is in flight
    report = rig.run()
    HOOKS.clear()
    assert (report.outcome, report.error_code) == ("stopped", TENANT_SUSPENDED)
    assert (
        len(rig.env.gmail_calls()) == 1
    )  # the call in flight was not recalled; no second one was made
    after = rig.tasks.get(OWNER, task.id)
    assert (after.status, after.error_code) == (TaskStatus.FAILED, TENANT_SUSPENDED)
    assert after.error_code != LEASE_EXPIRED and after.claimed_by is None
    assert [s.status for s in rig.tasks.steps(OWNER, task.id)] == [StepStatus.CANCELLED] * 2
    assert all(
        s.output is None for s in rig.tasks.steps(OWNER, task.id)
    )  # the late result was refused


def test_the_stopped_task_is_not_retried_by_itself_after_a_resume(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig))
    HOOKS.append(lambda: suspend(rig))
    assert rig.run().outcome == "stopped"
    HOOKS.clear()
    resume(rig)
    assert (
        rig.run().outcome == "idle"
    )  # a person starts it again; nothing re-sends the interrupted call
    assert rig.tasks.get(OWNER, task.id).status is TaskStatus.FAILED
    assert len(rig.env.gmail_calls()) == 1


def test_a_stop_before_a_tool_call_makes_no_call(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig))
    after_start_step(
        rig, lambda: suspend(rig)
    )  # after the step boundary, before the tool is dispatched
    report = rig.run()
    assert (report.outcome, report.error_code) == ("stopped", TENANT_SUSPENDED)
    assert len(rig.env.gmail_calls()) == 0
    assert rig.tasks.get(OWNER, task.id).error_code == TENANT_SUSPENDED


def test_a_stop_before_a_model_turn_makes_no_model_call() -> None:
    w = World(nano=[say("hi")])
    task = w.task(w.nano_agent, "nano")
    after_start_step(w.rig, lambda: w.rig.env.task_repo.suspend(TENANT))
    report = w.run()
    assert (report.outcome, report.error_code) == ("stopped", TENANT_SUSPENDED)
    assert w.providers["p-nano"].requests == []  # the model was never asked
    assert w.rig.tasks.get(OWNER, task.id).error_code == TENANT_SUSPENDED


def test_a_heartbeat_renewal_fails_for_a_suspended_tenant(rig: Rig) -> None:
    task = rig.task(TWO_STEPS(rig))
    assert rig.tasks.claim(OWNER, "w1", 60) is not None
    assert rig.tasks.renew_lease(OWNER, task.id, attempt=1, worker="w1", lease_seconds=60)
    suspend(rig)
    assert not rig.tasks.renew_lease(OWNER, task.id, attempt=1, worker="w1", lease_seconds=60)
    assert rig.tasks.get(OWNER, task.id).error_code == TENANT_SUSPENDED  # never a lapsed lease


def test_a_suspend_ends_only_running_tasks_and_queued_ones_survive_the_resume(rig: Rig) -> None:
    ids = {rig.task(TWO_STEPS(rig)).id, rig.task(TWO_STEPS(rig)).id}
    claimed = rig.tasks.claim(OWNER, "w1", 60)  # the queue order of two equal tasks is not fixed
    assert claimed is not None
    (queued,) = ids - {claimed.id}
    suspend(rig)
    assert rig.tasks.get(OWNER, claimed.id).status is TaskStatus.FAILED
    assert rig.tasks.get(OWNER, queued).status is TaskStatus.QUEUED
    resume(rig)
    assert rig.run().outcome == "completed"
    assert rig.tasks.get(OWNER, queued).status is TaskStatus.COMPLETED


def test_a_stop_in_another_tenant_changes_nothing_here(rig: Rig) -> None:
    rig.env.task_repo.suspend(uuid4())
    rig.task(TWO_STEPS(rig))
    assert rig.run().outcome == "completed"
