# ruff: noqa: E501, S101
"""S4-T21, offline: the scheduled mailbox step for a viewer-only service identity. It pulls each active Agent Identity
mailbox through ``pull_for_service`` (at most once per interval, never twice at once) and runs the planner in
service mode. The real channel service, planner, task service and channel repository are used; the provider is a
scripted transport (no mailbox, no model, no send).

The planner's availability check runs through the read-only ``agent_tools_for_service``; if a deployment denies it,
planning fails CLOSED (nothing is marked, nothing is planned) and the step reports ``refused``."""

import threading
from typing import Any
from uuid import uuid4

import pytest

from app.comms.automation import MailboxAutomation
from app.comms.inbound import InboundRouter
from app.comms.models import EventStatus, NewChannel
from app.comms.worker import InboundWorker
from app.core.security.contracts import PermissionDeniedError
from app.core.security.service_identity import ServiceTarget
from app.skills.errors import UpstreamError
from tests.inbound_support import SERVICE_A
from tests.rbac_support import TENANT_A
from tests.test_agentidentity import AID, MAIL, MESSAGE
from tests.test_connectors import OWNER
from tests.test_draft_planner import ALIASES, other, planner, rig, tasks_of, the_event


@pytest.fixture
def m() -> AID:
    return AID()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def svc(m: AID) -> Any:
    return m.directory.service(TENANT_A, SERVICE_A)  # a VIEWER, as ServiceIdentities requires


def automation(
    m: AID, clock: Clock, service: Any = None, pull_seconds: float = 60.0
) -> MailboxAutomation:
    return MailboxAutomation(
        m.chan_repo, service or m.channels, planner(m), pull_seconds=pull_seconds, clock=clock
    )


def messages(m: AID, *items: dict[str, Any]) -> None:
    m.script(f"{MAIL}/messages", {"items": list(items) or [MESSAGE], "next_cursor": None})


def pulls(m: AID) -> int:
    return len(m.requests("/messages", "GET"))


def events(m: AID, box: Any) -> list[Any]:
    return m.channels.events(OWNER, box.id)


# ---------------------------------------------------------------- the pull schedule (works for a viewer today)


def test_a_scheduled_step_pulls_the_mailbox_with_no_manual_sync(m: AID) -> None:
    _, _, box = rig(m)
    messages(m)
    result = automation(m, Clock()).run(svc(m))  # no sync call anywhere in this test
    assert (result.pulled, result.stored, result.failed) == (1, 1, 0)
    assert [e.status for e in events(m, box)] == [EventStatus.ROUTED] and pulls(
        m
    ) == 1  # pulled AND planned
    assert result.planned == 1 and len(tasks_of(m)) == 1


def test_the_mailbox_is_pulled_at_most_once_per_interval_and_again_when_it_is_due(m: AID) -> None:
    _, _, box = rig(m)
    messages(m)
    clock = Clock()
    auto = automation(m, clock, pull_seconds=60)
    auto.run(svc(m))
    clock.now += 59
    assert auto.run(svc(m)).pulled == 0 and pulls(m) == 1  # not due: no provider request
    clock.now += 2
    assert auto.run(svc(m)).pulled == 1 and pulls(m) == 2
    assert len(events(m, box)) == 1  # the same email again stores nothing new


def test_new_mail_arriving_later_is_stored_on_the_next_due_step(m: AID) -> None:
    _, _, box = rig(m)
    clock = Clock()
    auto = automation(m, clock)
    messages(m)
    auto.run(svc(m))
    messages(m, MESSAGE, other(2))
    clock.now += 61
    assert auto.run(svc(m)).stored == 1 and len(events(m, box)) == 2


def test_two_overlapping_steps_never_pull_one_mailbox_at_once(m: AID) -> None:
    _, _, box = rig(m)
    inside, release = threading.Event(), threading.Event()
    real = m.channels

    class Slow:
        calls = 0

        def pull_for_service(
            self, service: Any, channel_id: Any, limit: int = 50
        ) -> dict[str, int]:
            Slow.calls += 1
            inside.set()
            release.wait(5)
            return real.pull_for_service(service, channel_id, limit)

    messages(m)
    clock = Clock()
    auto = automation(m, clock, service=Slow(), pull_seconds=0.001)
    first: list[Any] = []
    service = svc(m)
    t = threading.Thread(target=lambda: first.append(auto.run(service)))
    t.start()
    assert inside.wait(5)
    clock.now += 10  # due again, but the first pull is still running
    second = auto.run(service)
    release.set()
    t.join(5)
    assert Slow.calls == 1 and second.pulled == 0 and first[0].pulled == 1
    assert pulls(m) == 1 and len(events(m, box)) == 1


def test_only_active_agent_identity_mailboxes_are_pulled(m: AID) -> None:
    connection, _, box = rig(m)
    m.chan_repo.insert_channel(
        OWNER,
        NewChannel(uuid4(), connection.id, box.kind, "agentmail", "ext-1", "a@agentmail.to", True),
    )  # router-owned
    messages(m)
    result = automation(m, Clock()).run(svc(m))
    assert (
        result.pulled == 1 and pulls(m) == 1
    )  # the other provider's channel is never pulled by this schedule


def test_a_failed_pull_waits_for_the_interval_and_does_not_hammer_the_mailbox(m: AID) -> None:
    rig(m)

    class Down:
        calls = 0

        def pull_for_service(
            self, service: Any, channel_id: Any, limit: int = 50
        ) -> dict[str, int]:
            Down.calls += 1
            raise UpstreamError

    clock = Clock()
    auto = automation(m, clock, service=Down())
    assert auto.run(svc(m)).failed == 1
    clock.now += 5
    auto.run(svc(m))
    assert Down.calls == 1 and pulls(m) == 0


# ---------------------------------------------------------------- planning: fails CLOSED for a viewer today


def test_a_denied_service_read_fails_closed_reports_refused_and_marks_no_email(
    m: AID, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, box = rig(m, grant=False)
    messages(m)

    def denied(*_: Any) -> Any:
        raise PermissionDeniedError

    monkeypatch.setattr(m.executor, "agent_tools_for_service", denied)
    clock = Clock()
    auto = automation(m, clock, pull_seconds=1)
    service = svc(m)
    for _ in range(8):  # more passes than the planner's attempt limit
        clock.now += 2
        assert auto.run(service).refused is True  # reported, not hidden
    event = the_event(m, box)
    assert (event.status, event.attempts, event.error_code) == (EventStatus.RECEIVED, 0, None)
    assert tasks_of(m) == []


def test_a_scheduled_step_pulls_and_plans_the_new_email_with_no_manual_sync(m: AID) -> None:
    _, _, box = rig(m)
    messages(m)
    result = automation(m, Clock()).run(svc(m))
    [task] = tasks_of(m)
    assert (
        result.planned == 1
        and task.agent_id is None
        and the_event(m, box).status is EventStatus.ROUTED
    )


def test_a_blocked_event_is_redriven_on_the_schedule_after_its_backoff(m: AID) -> None:
    connection, agent, box = rig(m, grant=False)
    messages(m)
    clock = Clock()
    auto = automation(m, clock, pull_seconds=3600)
    service = svc(m)
    assert auto.run(service).sweep.blocked == 1 and tasks_of(m) == []
    m.repo.add_grant(OWNER, connection.id, agent)
    assert auto.run(service).sweep.routed == 0  # respects the backoff
    m.clock.advance(seconds=31)
    assert auto.run(service).sweep.routed == 1 and len(tasks_of(m)) == 1


# ---------------------------------------------------------------- the worker hook


def test_the_inbound_worker_runs_the_step_for_each_service_tenant_and_reports_it(m: AID) -> None:
    _, _, box = rig(m)
    messages(m)
    router = InboundRouter(m.chan_repo, m.agents, m.tasks, ALIASES)
    m.directory.service(TENANT_A, SERVICE_A)
    worker = InboundWorker(
        m.directory.identities([ServiceTarget(TENANT_A, SERVICE_A)]),
        router,
        worker="w1",
        mailbox=automation(m, Clock()),
    )
    [sweep] = worker.run_pass()
    assert (sweep.outcome, sweep.pulled) == ("swept", 1) and len(events(m, box)) == 1
    [again] = worker.run_pass()
    assert again.pulled == 0 and len(events(m, box)) == 1  # idempotent and rate limited
