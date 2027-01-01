"""S7-T08 (offline): a stop, the session's time limit and the emergency stop end an agent's machine
at once, whoever uses it. Scripted model and environment, the real API routes."""

import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from app.connectors.executor import SCREEN_APPROVAL_SECONDS
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.sandbox.service import SESSION_SECONDS
from app.tasks.models import ApprovalStatus, Task, TaskCancel, TaskCreate, TaskStatus
from app.worker import Worker
from tests.rbac_support import TENANT_A
from tests.test_computer_approval import Desk as Plain
from tests.test_computer_environment import TOOL_IDS
from tests.test_computer_vision import SEE, click
from tests.test_connectors import OWNER
from tests.test_takeover import CLICK, Desk

pytestmark = pytest.mark.usefixtures("screen_reviewed")
STOPS = ["cancel", "agent", "everything"]


@pytest.fixture
def desk() -> Iterator[Desk]:
    made = Desk()
    yield made
    made.server.stop()


def stop(desk: Desk, how: str) -> None:
    repo: Any = desk.tasks._repo
    if how == "cancel":
        desk.tasks.cancel(OWNER, desk.id, TaskCancel())
    elif how == "agent":
        repo.stop_agent(TENANT_A, desk.desk.rig.agent)
    else:
        repo.halted = True


def clock_of(desk: Desk) -> Callable[[float], None]:
    """Moves the worker's clock and the records' clock together."""
    now = [time.monotonic()]
    desk.box._clock = lambda: now[0]

    def later(seconds: float) -> None:
        now[0] += seconds
        desk.desk.rig.env.clock.advance(seconds=seconds)

    return later


def ended(desk: Desk) -> Task:
    return desk.tasks.get(OWNER, desk.id)


# ---------------------------------------------------------------------------- stops


@pytest.mark.parametrize("how", ["agent", "everything"])
def test_the_emergency_stop_binds_a_person_at_once(desk: Desk, how: str) -> None:
    desk.paused()
    assert desk.post("control").status_code == 200
    stop(desk, how)
    before = desk.history()
    for what, body in (("control/action", CLICK), ("resume", None), ("control", None)):
        assert desk.post(what, body).status_code == 409
    assert desk.desk.acted() == [] and desk.history() == before  # nothing done, nothing recorded


def test_members_may_stop_a_task_and_viewers_may_not(desk: Desk) -> None:
    desk.paused()
    assert desk.post("cancel", user="viewer_a").status_code == 403
    assert desk.desk.rig.runner.end_due() == 0
    assert desk.post("cancel", user="member_a").json()["status"] == "cancelled"
    assert desk.desk.rig.runner.end_due() == 1


@pytest.mark.parametrize("how", STOPS)
def test_a_stop_deletes_the_machine_while_the_model_still_answers(desk: Desk, how: str) -> None:
    runner, left = desk.desk.rig.runner, []

    def during() -> None:
        assert runner.end_due() == 0 and desk.desk.backend.live() == 1  # nothing to stop yet
        stop(desk, how)
        left.append((runner.end_due(), desk.desk.backend.live(), runner.end_due()))

    outcome = desk.desk.run(SEE, during, click(1, 1))
    assert left == [(1, 0, 0)]  # once
    assert outcome == ("lost_claim" if how == "cancel" else "stopped")
    assert desk.desk.acted() == [] and desk.desk.approvals() == []
    if how == "everything":
        assert (ended(desk).status, ended(desk).error_code) == (
            TaskStatus.FAILED, "execution_stopped",
        )  # fmt: skip


@pytest.mark.parametrize("how", STOPS)
def test_a_stop_in_the_middle_of_an_action_keeps_its_own_outcome(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    backend, execute = desk.desk.backend, desk.desk.backend.execute

    def cut(*args: Any) -> Any:
        stop(desk, how)
        desk.desk.rig.runner.end_due()
        return execute(*args)  # the machine is gone: the environment refuses

    monkeypatch.setattr(backend, "execute", cut)
    outcome = desk.desk.run(SEE, "done")
    assert outcome == ("lost_claim" if how == "cancel" else "stopped") and backend.live() == 0
    code = {"cancel": None, "agent": "agent_stopped", "everything": "execution_stopped"}[how]
    assert ended(desk).error_code == code


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("why", ["paused", "approval"])
def test_a_waiting_machine_goes_without_the_workers_next_round(
    desk: Desk, how: str, why: str
) -> None:
    if why == "paused":
        desk.paused()
    else:
        assert desk.desk.run(SEE, click(1, 1)) == "awaiting_approval"
    runner = desk.desk.rig.runner
    assert runner.end_due() == 0 and desk.desk.backend.live() == 1
    stop(desk, how)
    assert runner.end_due() == 1 and desk.desk.backend.live() == 0
    assert runner.end_due() == 0


def test_a_stop_ends_only_its_own_task(desk: Desk) -> None:
    inner = desk.desk
    assert inner.run(SEE, click(1, 1)) == "awaiting_approval"
    step = {"model": {"model": "vision", "prompt": "go", "max_turns": 6, "max_tokens": 100}}
    steps = [{"title": "s", "input": step}]
    other = TaskCreate(title="o", agent_id=inner.rig.agent, tool_scope=TOOL_IDS, steps=steps)
    inner.tasks.create(OWNER, other)
    assert inner.run(SEE, click(1, 1)) == "awaiting_approval" and inner.backend.live() == 2
    stop(desk, "cancel")
    assert inner.rig.runner.end_due() == 1 and inner.backend.live() == 1


def test_an_outage_deletes_nothing_until_the_time_is_over(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = desk.desk.rig.runner

    def down(*_: Any) -> Any:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)

    later = clock_of(desk)
    desk.paused()
    monkeypatch.setattr(desk.tasks, "get", down)
    assert runner.end_due() == 0 and desk.desk.backend.live() == 1
    later(SCREEN_APPROVAL_SECONDS)
    assert runner.end_due() == 1 and desk.desk.backend.live() == 0


def test_a_client_the_database_refuses_keeps_no_machine(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*_: Any) -> Any:
        raise InfrastructureUnavailableError(InfrastructureReason.PRINCIPAL_REJECTED)

    desk.paused()
    monkeypatch.setattr(desk.tasks, "get", refused)
    assert desk.desk.rig.runner.end_due() == 1 and desk.desk.backend.live() == 0


# ---------------------------------------------------------------------------- the time limit


def test_the_time_limit_counts_over_every_approval(desk: Desk) -> None:
    inner, later = desk.desk, clock_of(desk)
    assert inner.run(SEE, click(1, 1)) == "awaiting_approval"
    for turn, wait in enumerate((600, 600), start=2):
        later(wait)
        inner.decide()
        assert inner.run(click(1, turn)) == "awaiting_approval"
    [asked] = inner.approvals(ApprovalStatus.PENDING)
    left = (asked.expires_at - asked.created_at).total_seconds()
    assert left == SESSION_SECONDS - 1200  # not 15 minutes: the session ends before that
    later(290)
    inner.decide()
    assert inner.run(click(1, 9)) == "failed"  # ten seconds left: nobody is asked any more
    assert len(inner.acted()) == 3 and len(inner.approvals()) == 3
    assert ended(desk).error_code == "session_time_limit"
    assert inner.backend.provisioned == 1 and inner.backend.live() == 0


def test_time_over_in_the_middle_of_an_action_is_final(monkeypatch: pytest.MonkeyPatch) -> None:
    plain = Plain(max_attempts=3)
    now, execute = [time.monotonic()], plain.backend.execute
    plain.rig.sandbox._clock = lambda: now[0]

    def cut(*args: Any) -> Any:
        now[0] += SESSION_SECONDS
        assert plain.rig.runner.end_due() == 1
        return execute(*args)

    monkeypatch.setattr(plain.backend, "execute", cut)
    assert plain.run(SEE, "done") == "failed" and plain.backend.live() == 0
    assert plain.tasks.get(OWNER, plain.task.id).error_code == "session_time_limit"


def test_a_pause_lasts_no_longer_than_the_session(desk: Desk) -> None:
    later = clock_of(desk)
    assert desk.desk.run(SEE, click(1, 1)) == "awaiting_approval"
    later(800)
    desk.desk.decide()

    def during() -> None:
        later(200)
        desk.pause()

    assert desk.desk.run(during, "dropped") == "paused"
    task = ended(desk)
    assert task.available_at is not None
    left = (task.available_at - desk.desk.rig.env.clock.now()).total_seconds()
    assert left == SESSION_SECONDS - 1000
    later(left)
    assert desk.desk.rig.runner.end_due() == 1 and desk.desk.backend.live() == 0


# ---------------------------------------------------------------------------- the worker's watcher


def test_the_worker_watches_while_it_is_busy_and_survives_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.worker.WATCH_SECONDS", 0.01)
    looks, enough = [0], threading.Event()

    def look() -> None:
        looks[0] += 1
        if looks[0] == 1:
            raise RuntimeError("not this time")
        if looks[0] >= 3:
            enough.set()

    class Busy:
        def run_pass(self, should_stop: Any) -> list[Any]:
            assert enough.wait(5)  # one long run; the watcher goes on meanwhile
            worker.stop()
            return []

    worker = Worker(Busy(), 0.01, watch=look)  # type: ignore[arg-type]
    assert worker.run() == 0 and looks[0] >= 3
    seen = looks[0]
    time.sleep(0.05)
    assert looks[0] == seen  # it ends with the worker
