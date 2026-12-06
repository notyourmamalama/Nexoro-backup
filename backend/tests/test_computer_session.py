# ruff: noqa: E501
"""S4-T17 (offline): the environment that showed the screen waits through the approval and runs the
approved action; a lost, expired or foreign session never does. Scripted model and environment."""

import pytest

from app.sandbox.models import SandboxStatus
from app.tasks.models import ApprovalStatus, EventType, TaskCreate, TaskStatus
from tests.test_computer_approval import OTHER_SCREEN, Desk
from tests.test_computer_environment import CLICK, SHOT, TOOL_IDS, desktop
from tests.test_computer_vision import SEE, click
from tests.test_connectors import MEMBER, OWNER, OWNER_B

pytestmark = pytest.mark.usefixtures("screen_reviewed")


def rows(desk: Desk) -> list[tuple[SandboxStatus, str | None, str]]:
    found = desk.rig.sandbox.list_executions(OWNER, desk.task.id)
    return [(r.status, r.outcome_code, r.cleanup) for r in sorted(found, key=lambda r: r.attempt)]


def paused() -> Desk:
    desk = Desk()
    assert desk.run(SEE, click(1, 1)) == "awaiting_approval"
    return desk


def test_the_same_environment_waits_and_runs_the_approved_action() -> None:
    desk = paused()
    [asked] = desk.approvals()
    [first] = desk.rig.sandbox.list_executions(OWNER, desk.task.id)
    assert asked.payload["session"] == str(first.id)
    assert desk.backend.live() == 1 and rows(desk) == [(SandboxStatus.RUNNING, None, "pending")]
    [env] = desk.backend._live.values()
    frames = env.frames
    desk.rig.runner.sweep(MEMBER)  # a waiting task: neither released nor treated as an orphan
    assert desk.backend.live() == 1
    desk.decide()
    desk.rig.runner.sweep(MEMBER)  # approved and queued: still kept
    assert desk.run(SEE, click(1, 1)) == "completed"
    assert desk.backend.provisioned == 1 and desk.acted() == [CLICK]
    assert env.frames > frames and desk.backend.live() == 0  # the same one, then destroyed
    assert rows(desk) == [
        (SandboxStatus.PAUSED, "session_resumed", "done"),
        (SandboxStatus.COMPLETED, None, "done"),
    ]


def test_a_scripted_click_resumes_against_the_kept_screen() -> None:
    rig = desktop()
    rig.tasks.create(
        OWNER,
        TaskCreate(
            title="t",
            agent_id=rig.agent,
            tool_scope=TOOL_IDS,
            steps=[
                {"title": "a", "input": rig.step(SHOT)},
                {"title": "b", "input": rig.step(CLICK, x=1, y=1)},
            ],
        ),
    )
    assert rig.runner.run_once(MEMBER, "w1").outcome == "awaiting_approval"
    [asked] = rig.env.task_repo.list_approvals(
        OWNER, status=ApprovalStatus.PENDING, task_id=None, limit=5
    )
    rig.env.task_repo.decide_approval(OWNER, asked.id, approve=True, reason=None)
    assert rig.runner.run_once(MEMBER, "w1").outcome == "completed"
    assert (
        rig.backend.provisioned == 1 and [a["tool"] for a in rig.backend.executed].count(CLICK) == 1
    )


@pytest.mark.parametrize("loss", ["expired", "process_restart", "capacity"])
def test_a_lost_session_fails_the_task_and_nothing_replaces_it(
    loss: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if loss == "capacity":
        monkeypatch.setattr("app.sandbox.service.MAX_PARKED", 0)
    desk = Desk()
    if loss == "expired":
        desk.rig.sandbox.park_seconds = -1
    desk.run(SEE, click(1, 1))
    if loss == "process_restart":
        desk.rig.sandbox._parked.clear()  # the memory that held it is gone
    approved = desk.decide()
    assert desk.run(SEE, click(1, 1)) == "failed"
    assert desk.tasks.get(OWNER, desk.task.id).error_code == "computer_session_lost"
    assert (
        desk.backend.provisioned == 1 and desk.acted() == [] and desk.model.moves
    )  # no model call
    assert [a.id for a in desk.approvals(ApprovalStatus.REVOKED)] == [approved.id]
    assert EventType.APPROVAL_REVOKED in desk.events()


def test_an_environment_that_died_while_waiting_never_runs_the_action() -> None:
    desk = paused()
    desk.backend._live.clear()  # the provider lost it; Nexoro does not know yet
    desk.decide()
    assert desk.run(SEE, click(1, 1)) in ("failed", "retrying")
    assert desk.acted() == [] and desk.backend.provisioned == 1


def test_another_tenant_cannot_reach_or_release_the_session() -> None:
    desk = paused()
    task = desk.tasks.get(OWNER, desk.task.id)
    assert desk.rig.sandbox.held_session(OWNER_B, task) is None
    assert desk.rig.sandbox.release_parked(OWNER_B, lambda _: False) == 0
    assert desk.rig.sandbox.held_session(OWNER, task) is not None and desk.backend.live() == 1


def test_a_changed_screen_in_the_same_session_needs_a_new_approval() -> None:
    desk = paused()
    old = desk.decide()
    desk.backend.screen_override = OTHER_SCREEN
    assert desk.run(SEE, click(1, 1)) == "awaiting_approval" and desk.acted() == []
    [new] = desk.approvals(ApprovalStatus.PENDING)
    assert new.payload["session"] == old.payload["session"]
    assert new.payload["screen"] != old.payload["screen"]
    assert [a.id for a in desk.approvals(ApprovalStatus.REVOKED)] == [old.id]
    assert desk.backend.provisioned == 1 and desk.backend.live() == 1


@pytest.mark.parametrize("why", ["rejected", "expired"])
def test_an_abandoned_session_is_released_once(why: str) -> None:
    desk = Desk()
    if why == "expired":
        desk.rig.sandbox.park_seconds = -1
    desk.run(SEE, click(1, 1))
    if why == "rejected":
        desk.decide(approve=False)
    desk.rig.runner.sweep(MEMBER)
    desk.rig.runner.sweep(MEMBER)
    assert desk.backend.live() == 0 and rows(desk) == [
        (SandboxStatus.PAUSED, "session_released", "done")
    ]
    if why == "rejected":
        assert desk.tasks.get(OWNER, desk.task.id).status is TaskStatus.FAILED
