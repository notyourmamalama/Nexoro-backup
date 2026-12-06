# ruff: noqa: E501, F811
"""S5-T11 slice 3 (offline): the inbound gate. While staff have stopped all execution, the tenant, or the agent a
channel is assigned to, an inbound event is HELD: stored as it was, no task, no attempt used, no failure, and it is routed
after the resume. Real router, worker and task engine over in-memory stores (the real SQL is in ``test_pg_global_stop``)."""

import pytest

from app.comms.inbound import HELD
from app.comms.models import EventStatus
from app.tasks.repository import AGENT_STOPPED, EXECUTION_STOPPED, TENANT_SUSPENDED
from tests.rbac_support import TENANT_A
from tests.test_agentmail import Mail
from tests.test_connectors import OWNER
from tests.test_inbound_routing import Flow, f, m  # noqa: F401 - fixtures
from tests.test_inbound_worker import Rig as WorkerRig


def stop_agent(f: Flow) -> None:
    row = f.m.agents._rows[(TENANT_A, f.agent)]  # noqa: SLF001
    f.m.agents._rows[(TENANT_A, f.agent)] = row.model_copy(update={"staff_stopped": True})  # noqa: SLF001
    f.m.task_repo.stopped_agents.add(f.agent)


def clear(f: Flow) -> None:
    repo = f.m.task_repo
    repo.halted = False
    repo.suspended.clear()
    repo.stopped_agents.clear()
    row = f.m.agents._rows[(TENANT_A, f.agent)]  # noqa: SLF001
    f.m.agents._rows[(TENANT_A, f.agent)] = row.model_copy(update={"staff_stopped": False})  # noqa: SLF001


STOPS = {
    EXECUTION_STOPPED: lambda f: setattr(f.m.task_repo, "halted", True),
    TENANT_SUSPENDED: lambda f: f.m.task_repo.suspended.add(TENANT_A),
    AGENT_STOPPED: stop_agent,
}


@pytest.mark.parametrize("why", sorted(STOPS))
def test_a_held_event_is_untouched_and_is_routed_after_the_resume(f: Flow, why: str) -> None:
    stored = f.deliver()
    STOPS[why](f)
    held = f.router.process(f.service, stored.event_id)
    assert held.reason == why and held.reason in HELD and held.task_id is None
    assert f.tasks() == []
    event = f.m.chan_repo.get_event(f.service.principal, stored.event_id)
    assert event is not None and (event.status, event.attempts, event.error_code) == (
        EventStatus.RECEIVED,
        0,
        None,
    )
    for _ in range(3):  # holding is not a failure: no attempt is used however long the stop lasts
        f.router.process(f.service, stored.event_id)
    event = f.m.chan_repo.get_event(f.service.principal, stored.event_id)
    assert event is not None and (event.status, event.attempts) == (EventStatus.RECEIVED, 0)
    clear(f)
    routed = f.router.process(f.service, stored.event_id)
    assert routed.status is EventStatus.ROUTED and len(f.tasks()) == 1


@pytest.mark.parametrize("why", sorted(STOPS))
def test_a_sweep_leases_nothing_while_held_and_the_resume_takes_effect_at_once(
    f: Flow, why: str
) -> None:
    f.deliver()
    STOPS[why](f)
    assert all(
        r.reason == why for r in f.router.sweep(f.service)
    )  # nothing routed (an agent hold leases, then releases)
    assert f.tasks() == [] and f.m.chan_repo.pending_events(f.service.principal, 10) != []
    clear(f)
    assert [r.status for r in f.router.sweep(f.service)] == [
        EventStatus.ROUTED
    ]  # no lease is left to lapse first


def test_the_agent_stop_holds_only_that_agents_channel(f: Flow, m: Mail) -> None:
    other = m.agent(name="other")
    m.inbox("o@agentmail.to")
    m.channels.provision(OWNER, f.connection.id, "o", "O", agent_id=other)
    stop_agent(f)
    held = f.deliver("held")
    free = f.deliver("free", inbox="o@agentmail.to")
    assert f.router.process(f.service, held.event_id).reason == AGENT_STOPPED
    assert f.router.process(f.service, free.event_id).status is EventStatus.ROUTED
    assert [t.agent_id for t in f.tasks()] == [other]


def test_the_worker_does_nothing_for_a_held_tenant_and_does_not_rest_it() -> None:
    rig = WorkerRig(Mail())
    rig.deliver(2)
    rig.m.task_repo.halted = True
    [held] = rig.worker.run_pass()
    assert (held.outcome, held.reason) == ("held", EXECUTION_STOPPED) and held.results == []
    assert [e.status for e in rig.m.chan_repo.pending_events(rig.service.principal, 10)] == [
        EventStatus.RECEIVED
    ] * 2
    rig.m.task_repo.halted = False
    [done] = rig.worker.run_pass()  # not resting: the resume works on the very next pass
    assert done.outcome == "swept" and [r.status for r in done.results] == [EventStatus.ROUTED] * 2
