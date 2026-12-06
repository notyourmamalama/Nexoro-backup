# ruff: noqa: E501, F401, F811, SLF001
"""S5-T11 end-to-end on a real PostgreSQL 17 (skipped unless NEXORO_IT_PG_BIN is set), in the order staff meet it: stop
everything while a task runs, new claims and inbound events are refused or held, the running task stops at its next
boundary, resume, the held events proceed, and the narrower stops keep their precedence. Real staff functions, task
engine, runner, inbound router and database; only the model is scripted. No network."""

from typing import Any

import pytest

from app.comms.models import EventStatus
from app.execution.runner import TaskRunner
from app.tasks.repository import AGENT_STOPPED, EXECUTION_STOPPED, TENANT_SUSPENDED
from tests.pg_support import principal_of, rows, scalar
from tests.test_pg_agent_stop import Staff as AgentStaff
from tests.test_pg_global_stop import PROPOSAL, resumed_afterwards, status  # noqa: F401 - the flag is platform-wide
from tests.test_pg_global_stop import Staff as GlobalStaff
from tests.test_pg_inbound import World
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401 - fixtures
from tests.test_pg_tenant_stop import Staff as TenantStaff

pytestmark = pytest.mark.pgreal


def event_state(w: World, event_id: Any) -> tuple[Any, ...]:
    return rows(w.stack.cluster, "SELECT status, attempts, task_id IS NOT NULL FROM nexoro.channel_events WHERE id = %s", [event_id])[0]  # fmt: skip


def test_the_whole_stop_sequence_end_to_end(stack: Stack) -> None:
    w = World(stack)
    me, glob = principal_of(w.owner), GlobalStaff(stack.cluster)
    other = stack.member()  # a second workspace, untouched by anything but the global stop
    running = stack.task(w.owner, w.agent, steps=(PROPOSAL, PROPOSAL, PROPOSAL))
    queued = stack.task(other, stack.agent(other), steps=(PROPOSAL,))
    e1, e2 = w.event("evt-1"), w.event("evt-2")
    runner = TaskRunner(stack.tasks, stack.executor, stack.sandbox, usage=stack.usage)
    real, calls, seen = runner._run_step, [], {}

    def stop_everything_after_the_first_step(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            assert (
                glob.stop(True, "e2e: stop everything") == "ok"
            )  # 1. staff activate the global stop mid-task
            seen["claims"] = (
                stack.claim(w.owner, "x"),
                stack.claim(other, "x"),
            )  # 2. new claims are refused everywhere
            seen["inbound"] = w.router.process(w.service, e1)  # 3. inbound is held...
            seen["sweep"] = w.router.sweep(w.service)

    runner._run_step = stop_everything_after_the_first_step  # type: ignore[method-assign]
    report = runner.run_once(me, "w1")
    assert seen["claims"] == (None, None)
    assert (
        seen["inbound"].reason == EXECUTION_STOPPED
        and seen["inbound"].status is EventStatus.RECEIVED
        and seen["sweep"] == []
    )
    assert (report.outcome, report.error_code) == ("stopped", EXECUTION_STOPPED) and len(
        calls
    ) == 1  # 4. running work stopped at the boundary
    assert status(stack.cluster, running.id) == ("failed", EXECUTION_STOPPED)
    assert status(stack.cluster, queued.id) == ("queued", None) and w.connector_tasks() == []
    assert event_state(w, e1) == ("received", 0, False) and event_state(w, e2) == (
        "received",
        0,
        False,
    )  # nothing used or lost

    runner._run_step = real  # type: ignore[method-assign]
    assert glob.stop(False, "e2e: resume") == "ok"  # 5. staff resume
    assert w.router.process(w.service, e1).status is EventStatus.ROUTED  # 6. held events proceed
    assert [r.status for r in w.router.sweep(w.service)] == [EventStatus.ROUTED]
    assert len(w.connector_tasks()) == 2 and event_state(w, e2)[0] == "routed"
    assert stack.claim(other, "w9") is not None  # claims work again
    assert status(stack.cluster, running.id) == (
        "failed",
        EXECUTION_STOPPED,
    )  # the stopped task is not retried

    # 7. the narrower stops keep their precedence, in order: all > client > agent
    agent_staff, tenant_staff, t = (
        AgentStaff(stack.cluster),
        TenantStaff(stack.cluster),
        w.owner.tenant,
    )
    e3 = w.event("evt-3")
    w.event("evt-4"), w.event("evt-5")  # two more held events
    assert agent_staff.stop(t, w.agent, True, "e2e agent") == "ok"
    assert stack.tasks.stop_reason(me, w.agent) == AGENT_STOPPED
    assert (
        w.router.process(w.service, e3).reason == AGENT_STOPPED
        and event_state(w, e3)[0] == "received"
    )
    assert tenant_staff.set(t, "suspended", "e2e client") == "ok"
    assert w.router.process(w.service, e3).reason == TENANT_SUSPENDED
    assert glob.stop(True, "e2e: all again") == "ok"
    assert (
        stack.tasks.stop_reason(me, w.agent) == EXECUTION_STOPPED
        and w.router.process(w.service, e3).reason == EXECUTION_STOPPED
    )
    assert glob.stop(False, "e2e: all clear") == "ok"
    assert (
        stack.tasks.stop_reason(me, w.agent) == TENANT_SUSPENDED
    )  # lifting the wider stop reveals the next one
    assert tenant_staff.set(t, "active", "e2e client clear") == "ok"
    assert (
        stack.tasks.stop_reason(me, w.agent) == AGENT_STOPPED
        and w.router.process(w.service, e3).reason == AGENT_STOPPED
    )
    assert agent_staff.stop(t, w.agent, False, "e2e agent clear") == "ok"
    assert stack.tasks.stop_reason(me, w.agent) is None
    assert [r.status for r in w.router.sweep(w.service)] == [EventStatus.ROUTED] * 3 and len(
        w.connector_tasks()
    ) == 5
