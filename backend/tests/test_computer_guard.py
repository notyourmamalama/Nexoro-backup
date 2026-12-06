# ruff: noqa: E501
"""No computer action runs without a screen review (none exists yet), even with an approval already
stored as approved. These tests use the real guard; the S4-T17 mechanics tests switch it off with the
``screen_reviewed`` fixture. Scripted model and screen, in-memory stores."""

from typing import Any

import pytest

from app.connectors.computer import ACTIONS, SCREENSHOT, TOOLS
from app.connectors.executor import _unreviewable
from app.connectors.models import ExecutionStatus, InvokeRequest
from app.sandbox.context import SandboxViolation
from app.tasks.models import ApprovalDecision, ApprovalStatus, EventType, TaskCreate, TaskStatus
from tests.test_computer_approval import TYPING, Desk
from tests.test_computer_environment import CLICK, SHOT, TOOL_IDS, TYPE, desktop
from tests.test_computer_vision import SEE, click
from tests.test_connectors import MEMBER, OWNER


def test_every_computer_tool_but_the_screenshot_is_held_back() -> None:
    assert [t.id for t in TOOLS if _unreviewable(t.id)] == list(ACTIONS)
    assert not _unreviewable(SCREENSHOT) and _unreviewable("computer.drag")


@pytest.mark.parametrize(("move", "tool"), [(click(10, 20), CLICK), (TYPING, TYPE)])
def test_an_action_already_approved_never_runs(move: Any, tool: str) -> None:
    desk = Desk()
    assert desk.run(SEE, move) == "awaiting_approval"
    approved = desk.decide()  # written to the store, as a record from before the block would be
    assert approved.status is ApprovalStatus.APPROVED
    assert desk.run(SEE, move) == "failed" and desk.acted() == []
    assert desk.tasks.get(OWNER, desk.task.id).error_code == "screen_review_unavailable"
    assert EventType.APPROVAL_CONSUMED not in desk.events()
    assert desk.run(SEE, move) == "idle" and desk.acted() == []
    assert desk.backend.live() == 0
    executions = desk.rig.env.repo.list_executions(
        OWNER, tool_id=tool, agent_id=None, task_id=desk.task.id, connection_id=None, limit=10
    )
    assert ExecutionStatus.SUCCEEDED not in [e.status for e in executions]
    assert "screen_review_unavailable" in [e.error_code for e in executions]


def test_a_scripted_step_with_an_approved_record_never_runs() -> None:
    rig = desktop()
    steps = [
        {"title": "a", "input": rig.step(SHOT)},
        {"title": "b", "input": rig.step(CLICK, x=1, y=1)},
    ]
    rig.tasks.create(
        OWNER, TaskCreate(title="t", agent_id=rig.agent, tool_scope=TOOL_IDS, steps=steps)
    )
    assert rig.runner.run_once(MEMBER, "w1").outcome == "awaiting_approval"
    [asked] = rig.env.task_repo.list_approvals(
        OWNER, status=ApprovalStatus.PENDING, task_id=None, limit=5
    )
    rig.env.task_repo.decide_approval(OWNER, asked.id, approve=True, reason=None)
    assert rig.runner.run_once(MEMBER, "w2").outcome == "failed"
    assert CLICK not in [a["tool"] for a in rig.backend.executed]


def test_a_pending_action_can_still_be_rejected() -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    [asked] = desk.approvals()
    done = desk.tasks.reject(OWNER, asked.id, ApprovalDecision(payload_digest=asked.payload_digest))
    assert done.status is ApprovalStatus.REJECTED and done.decided_by == OWNER.user_id
    assert desk.status() is TaskStatus.FAILED and desk.acted() == []


@pytest.mark.parametrize("approved", [False, True])
def test_the_executor_itself_refuses_a_pending_or_approved_action(approved: bool) -> None:
    rig = desktop()
    steps = [
        {"title": "a", "input": rig.step(SHOT)},
        {"title": "b", "input": rig.step(CLICK, x=1, y=1)},
    ]
    task = rig.tasks.create(
        OWNER, TaskCreate(title="t", agent_id=rig.agent, tool_scope=TOOL_IDS, steps=steps)
    )
    assert rig.runner.run_once(MEMBER, "w1").outcome == "awaiting_approval"
    store = rig.env.task_repo
    [asked] = store.list_approvals(OWNER, status=None, task_id=task.id, limit=5)
    if approved:
        store.decide_approval(OWNER, asked.id, approve=True, reason=None)
    else:  # nothing moves while it waits
        assert rig.runner.run_once(MEMBER, "w2").outcome == "idle"
    ran = list(rig.backend.executed)
    request = InvokeRequest(
        agent_id=asked.agent_id,
        skill_id=rig.skill,
        connection_id=asked.connection_id,
        tool_id=CLICK,
        input={"x": 1, "y": 1},
        task_id=task.id,
        step_id=asked.step_id,
    )
    with pytest.raises(SandboxViolation):  # outside a sandbox: refused before anything else
        rig.executor.invoke(OWNER, request)
    # the gate alone, given exactly what was approved: the digest matches and it still says no
    facts = {k: asked.payload[k] for k in ("session", "screen")}
    tool = rig.executor.tool_definition(CLICK)
    assert rig.executor._approval_gate(OWNER, request, tool, facts) == (
        ("screen_review_unavailable", None) if approved else ("approval_required", asked.id)
    )
    [after] = store.list_approvals(OWNER, status=None, task_id=task.id, limit=5)
    assert after.status is (ApprovalStatus.APPROVED if approved else ApprovalStatus.PENDING)
    assert rig.backend.executed == ran and CLICK not in [a["tool"] for a in ran]
