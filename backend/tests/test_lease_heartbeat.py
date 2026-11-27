# ruff: noqa: E501
"""The task-lease heartbeat (offline): the timing rules, the heartbeat thread, and the runner keeping a
claim alive through a long call and writing nothing once the claim is gone. In-memory stores only."""

import threading
import time
from typing import Any

import pytest

from app.execution.lease import LeaseHeartbeat, validate_timing
from app.execution.runner import TaskRunner
from app.skills.errors import ConflictError
from app.tasks.models import StepStatus, TaskStatus
from tests.test_connectors import OWNER
from tests.test_task_runner import HOOKS, TWO_STEPS, Rig


def settle(check: Any, seconds: float = 3.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return bool(check())


# ---------------------------------------------------------------------------- timing rules


@pytest.mark.parametrize(
    ("lease", "beat", "ok"),
    [
        (60, 15, True),
        (60, 20, True),
        (6, 2, True),
        (60, 21, False),
        (5, 1, False),
        (3601, 15, False),
        (60, 0, False),
    ],
)
def test_the_lease_and_heartbeat_are_validated_together(
    lease: float, beat: float, ok: bool
) -> None:
    if ok:
        validate_timing(lease, beat)
    else:
        with pytest.raises(ValueError):
            validate_timing(lease, beat)


def test_a_runner_refuses_a_heartbeat_slower_than_a_third_of_the_lease() -> None:
    rig = Rig()
    with pytest.raises(ValueError):
        TaskRunner(rig.tasks, rig.executor, rig.sandbox, lease_seconds=60, heartbeat_seconds=30)


# ---------------------------------------------------------------------------- the heartbeat thread


def test_a_live_claim_keeps_being_renewed_and_never_reads_as_lost() -> None:
    beats: list[int] = []

    def renew() -> bool:
        beats.append(1)
        return True

    with LeaseHeartbeat(renew, lease_seconds=0.4, interval=0.02) as beat:
        assert settle(lambda: len(beats) >= 5)
        time.sleep(0.5)  # longer than the lease: only renewals keep it alive
        assert not beat.lost
        beat.require()


def test_a_refused_renewal_means_the_claim_is_lost_at_once() -> None:
    with LeaseHeartbeat(lambda: False, lease_seconds=60, interval=0.01) as beat:
        assert settle(lambda: beat.lost)
        with pytest.raises(ConflictError):
            beat.require()


def test_a_database_that_comes_back_in_time_costs_nothing() -> None:
    calls: list[int] = []

    def renew() -> bool:
        calls.append(1)
        if len(calls) <= 3:
            raise OSError("down")
        return True

    with LeaseHeartbeat(renew, lease_seconds=2, interval=0.02) as beat:
        assert settle(lambda: len(calls) >= 6)
        assert not beat.lost


def test_a_database_that_stays_away_loses_the_claim_at_the_deadline_not_before() -> None:
    def down() -> bool:
        raise OSError("down")

    with LeaseHeartbeat(down, lease_seconds=0.3, interval=0.02) as beat:
        time.sleep(0.1)
        assert not beat.lost  # the last good renewal still covers it
        assert settle(lambda: beat.lost)


def test_a_renewal_stuck_in_the_database_still_ends_in_lost() -> None:
    stuck = threading.Event()
    with LeaseHeartbeat(lambda: stuck.wait(30), lease_seconds=0.3, interval=0.01) as beat:
        assert settle(lambda: beat.lost)  # read from the clock, not from the blocked thread
        stuck.set()


# ---------------------------------------------------------------------------- the runner


def beating(rig: Rig) -> TaskRunner:
    return TaskRunner(
        rig.tasks, rig.executor, rig.sandbox, lease_seconds=60, heartbeat_seconds=0.02
    )


def test_work_longer_than_the_lease_is_never_claimed_twice() -> None:
    rig = Rig()
    rig.runner = beating(rig)
    task = rig.task(TWO_STEPS(rig))
    seen: list[Any] = []

    def long_call() -> None:
        HOOKS.clear()  # once
        for _ in range(3):  # 150 fake seconds, two and a half leases
            rig.env.clock.advance(seconds=50)
            time.sleep(0.15)  # the heartbeat renews against the advanced clock
            seen.append(rig.tasks.claim(OWNER, "w2"))  # a rival sweeps and looks for work

    HOOKS.append(long_call)
    report = rig.run("w1")
    assert (report.outcome, report.attempt, report.steps_run) == ("completed", 1, 2)
    assert seen == [None, None, None]
    done = rig.tasks.get(OWNER, task.id)
    assert (done.status, done.attempts) == (TaskStatus.COMPLETED, 1)


def test_a_worker_that_cannot_renew_records_nothing_more(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig()
    rig.runner = beating(rig)
    task = rig.task(TWO_STEPS(rig))

    def lose_the_claim() -> None:
        HOOKS.clear()
        monkeypatch.setattr(rig.env.task_repo, "renew_lease", lambda *a, **k: False)
        time.sleep(0.3)  # the heartbeat notices while the call is still blocked

    HOOKS.append(lose_the_claim)
    report = rig.run("w1")
    assert (report.outcome, report.steps_run) == ("lost_claim", 0)
    after = rig.tasks.get(OWNER, task.id)
    assert after.status is TaskStatus.RUNNING  # w1 neither completed nor failed it
    assert all(
        s.output is None and s.status is not StepStatus.COMPLETED
        for s in rig.tasks.steps(OWNER, task.id)
    )
    assert "task.completed" not in rig.events(task.id)


def test_the_in_memory_renewal_is_fenced_like_every_other_write() -> None:
    rig = Rig()
    task = rig.task(TWO_STEPS(rig))
    first = rig.tasks.claim(OWNER, "w1", 60)
    assert first is not None and first.id == task.id
    repo = rig.env.task_repo
    args = {"attempt": 1, "lease_seconds": 60}
    assert repo.renew_lease(OWNER, task.id, worker="w1", **args) is True
    assert repo.renew_lease(OWNER, task.id, worker="other", **args) is False  # not the holder
    assert repo.renew_lease(OWNER, task.id, worker="w1", attempt=2, lease_seconds=60) is False
    rig.env.clock.advance(seconds=61)
    assert repo.renew_lease(OWNER, task.id, worker="w1", **args) is False  # expired: never revived
    second = rig.tasks.claim(OWNER, "w2", 60)  # sweeps w1's lapsed claim and takes over
    assert second is not None and second.attempts == 2
    assert repo.renew_lease(OWNER, task.id, worker="w1", **args) is False  # stale generation
    assert repo.renew_lease(OWNER, task.id, worker="w2", attempt=2, lease_seconds=60) is True
