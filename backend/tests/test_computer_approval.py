# ruff: noqa: E501
"""S4-T17 (offline): click and type run only after an owner approves that exact action on that exact
screen. Scripted model, scripted screen, in-memory stores; no real desktop or model."""

import json
import logging
from typing import Any
from uuid import UUID

import pytest

from app.api.client.tasks import get_task_service
from app.connectors.models import ExecutionStatus
from app.core.security.contracts import TenantNotFoundError
from app.execution.runner import TaskRunner
from app.llm.contracts import ModelError, ModelRequest, ModelResponse
from app.skills.errors import ConflictError
from app.tasks.models import ApprovalDecision, ApprovalStatus, EventType, TaskCreate, TaskStatus
from tests.fake_environment import FakeEnvironmentBackend, screen_png
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_computer_environment import CLICK, MASTER, SHOT, TOOL_IDS, TYPE, Rig
from tests.test_computer_vision import SEE, click, said
from tests.test_connectors import MEMBER, OWNER, OWNER_B

pytestmark = pytest.mark.usefixtures("screen_reviewed")
SECRET = "TYPED-SECRET-4417"
TYPING = ("computer_type", {"text": SECRET})
OTHER_SCREEN = {"width": 800, "height": 600, "image": screen_png(800, 600)}


class Model:
    """Plays one list of moves per attempt; a callable in the list changes the world first."""

    name = "scripted"

    def __init__(self) -> None:
        self.moves: list[Any] = []
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        move = self.moves.pop(0) if self.moves else "done"
        if callable(move):
            move()
            move = self.moves.pop(0)
        return said(move) if isinstance(move, str) else said("", move)


class Desk:
    def __init__(self, max_attempts: int = 1) -> None:
        self.backend = FakeEnvironmentBackend(MASTER)
        self.rig = Rig(self.backend)
        self.model = Model()
        self.rig.runner = TaskRunner(
            self.rig.tasks, self.rig.executor, self.rig.sandbox, model=self.model
        )
        self.tasks = self.rig.tasks
        step = {"model": {"model": "vision", "prompt": "go", "max_turns": 6, "max_tokens": 100}}
        self.task = self.tasks.create(
            OWNER,
            TaskCreate(
                title="t",
                agent_id=self.rig.agent,
                tool_scope=TOOL_IDS,
                steps=[{"title": "s", "input": step}],
                max_attempts=max_attempts,
            ),
        )

    def run(self, *moves: Any) -> str:
        self.model.moves = list(moves)
        return self.rig.runner.run_once(MEMBER, "w1").outcome

    def approvals(self, status: ApprovalStatus | None = None) -> list[Any]:
        return self.tasks.list_approvals(OWNER, task_id=self.task.id, status=status)

    def decide(self, approve: bool = True, who: Any = OWNER, of: UUID | None = None) -> Any:
        [found] = (
            [a for a in self.approvals() if a.id == of]
            if of
            else self.approvals(ApprovalStatus.PENDING)
        )
        if not approve:
            body = ApprovalDecision(payload_digest=found.payload_digest)
            return self.tasks.reject(who, found.id, body)
        # The service refuses to approve computer actions, so the STORE is told directly. This keeps the
        # runner's single-use and same-screen checks tested for the day a screen review exists.
        done = self.tasks._repo.decide_approval(who, found.id, approve=True, reason=None)
        if done is None:
            raise ConflictError
        return done

    def acted(self) -> list[str]:
        return [a["tool"] for a in self.backend.executed if a["tool"] != SHOT]

    def status(self) -> TaskStatus:
        return self.tasks.get(OWNER, self.task.id).status

    def events(self) -> list[EventType]:
        return [
            e.type
            for e in self.tasks.events(OWNER, self.task.id)
            if e.type.value.startswith("approval.")
        ]


@pytest.mark.parametrize(("move", "tool"), [(click(10, 20), CLICK), (TYPING, TYPE)])
def test_an_action_waits_for_approval_then_runs_once(move: Any, tool: str) -> None:
    desk = Desk()
    assert desk.run(SEE, move) == "awaiting_approval" and desk.acted() == []
    [asked] = desk.approvals()
    assert (asked.tenant_id, asked.task_id, asked.agent_id, asked.tool_id) == (
        OWNER.tenant.tenant_id,
        desk.task.id,
        desk.rig.agent,
        tool,
    )
    shown = dict(asked.payload)
    screen = shown.pop("screen")
    [session] = desk.rig.sandbox.list_executions(OWNER, desk.task.id)
    assert shown.pop("session") == str(session.id)
    assert (shown, screen["width"], screen["height"], len(screen["sha256"])) == (
        move[1],
        640,
        480,
        64,
    )
    assert asked.status is ApprovalStatus.PENDING and asked.expires_at > asked.created_at
    assert screen_png(640, 480) not in asked.model_dump_json()
    desk.decide()
    assert desk.run() == "completed" and desk.acted() == [tool]
    assert desk.events() == [
        EventType.APPROVAL_REQUESTED,
        EventType.APPROVAL_APPROVED,
        EventType.APPROVAL_CONSUMED,
    ]
    executions = desk.rig.env.repo.list_executions(
        OWNER, tool_id=tool, agent_id=None, task_id=desk.task.id, connection_id=None, limit=10
    )
    assert sorted((e.status, e.error_code) for e in executions) == sorted(
        [(ExecutionStatus.DENIED, "approval_required"), (ExecutionStatus.SUCCEEDED, None)]
    )


def test_the_approved_action_runs_even_if_the_model_would_now_choose_another_point() -> None:
    """A real model rarely names the same pixel twice, so the worker does what was approved, itself."""
    desk = Desk()
    desk.run(SEE, click(10, 20))
    desk.decide()
    asked_before = len(desk.model.requests)
    assert desk.run("pressed it") == "completed"
    assert [a for a in desk.backend.executed if a["tool"] == CLICK] == [
        {"tool": CLICK, "x": 10, "y": 20}
    ]
    [request] = desk.model.requests[asked_before:]  # one more question, not a new start
    look, seen, act, result = request.turns[1:]
    assert [u.name for u in look.tool_uses] == ["computer_screenshot"] and not seen.is_error
    assert [(u.name, u.input) for u in act.tool_uses] == [("computer_click", {"x": 10, "y": 20})]
    assert not result.is_error and request.turns[2].image is None  # that screen is history now
    assert (look.tool_uses[0].id, act.tool_uses[0].id) == (seen.tool_use_id, result.tool_use_id)
    [approval] = desk.approvals()
    assert approval.status is ApprovalStatus.CONSUMED


def test_a_resumed_model_is_shown_the_new_screen_when_it_changed() -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    desk.decide()
    desk.backend.screen_override = OTHER_SCREEN
    assert desk.run("I see another page") == "completed" and desk.acted() == []
    seen = desk.model.requests[-1].turns[-1]
    assert seen.image is not None and seen.image.width == OTHER_SCREEN["width"]


@pytest.mark.parametrize("move", [click(10, 20), TYPING])
def test_no_http_route_approves_a_computer_action_but_an_owner_can_reject_it(move: Any) -> None:
    desk = Desk()
    desk.run(SEE, move)
    [asked] = desk.approvals(ApprovalStatus.PENDING)
    env = desk.rig.env
    env.w.app.dependency_overrides[get_task_service] = lambda: desk.tasks
    body = {"payload_digest": asked.payload_digest}
    path = f"/approvals/{asked.id}"

    def post(what: str, user: str, tenant: UUID = TENANT_A) -> int:
        return env.send("POST", tenant, f"{path}/{what}", user, body).status_code

    assert post("approve", "owner_a") == 409
    assert post("approve", "member_a") == 403
    assert post("approve", "outsider", TENANT_B) != 200
    assert post("reject", "member_a") == 403
    with pytest.raises(TenantNotFoundError):
        desk.tasks.approve(OWNER_B, asked.id, ApprovalDecision(**body))
    # the reply review is the only other way to approve a call, and it takes a reply id, not this
    assert (
        env.send("POST", TENANT_A, f"/replies/{asked.id}/approve", "owner_a", body).status_code
        >= 400
    )
    assert [a.status for a in desk.approvals()] == [ApprovalStatus.PENDING]
    assert desk.events() == [EventType.APPROVAL_REQUESTED] and desk.acted() == []

    assert post("reject", "owner_a") == 200
    [done] = desk.approvals()
    assert done.status is ApprovalStatus.REJECTED and done.decided_by == OWNER.user_id
    [event] = [
        e for e in desk.tasks.events(OWNER, desk.task.id) if e.type is EventType.APPROVAL_REJECTED
    ]
    assert event.actor_id == OWNER.user_id
    assert desk.run(SEE, move) == "idle" and desk.acted() == []


@pytest.mark.parametrize("move", [click(10, 20), TYPING])
@pytest.mark.parametrize("from_inbox", [False, True])
def test_the_service_itself_refuses_to_approve_a_computer_action(
    move: Any, from_inbox: bool
) -> None:
    desk = Desk()
    desk.run(SEE, move)
    [asked] = desk.approvals()
    body = ApprovalDecision(payload_digest=asked.payload_digest)
    with pytest.raises(ConflictError):
        desk.tasks.approve(OWNER, asked.id, body, from_inbox=from_inbox)
    assert desk.approvals() == [asked] and desk.status() is TaskStatus.AWAITING_APPROVAL
    assert desk.events() == [EventType.APPROVAL_REQUESTED] and desk.acted() == []
    assert desk.run(SEE, move) == "idle" and desk.acted() == []


def test_the_known_approve_routes_are_the_only_ones() -> None:
    """Every HTTP approve route. A new one that bypasses ``TaskService`` would bypass the computer block."""
    paths = Desk().rig.env.w.app.openapi()["paths"]
    assert sorted(p.split("{tenant_id}")[-1] for p in paths if p.endswith("/approve")) == [
        "/approvals/{approval_id}/approve",
        "/knowledge/proposals/{proposal_id}/approve",  # not a tool approval
        "/replies/{reply_id}/approve",  # only ever a send tool
    ]


def test_a_rejected_action_never_runs() -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    desk.decide(approve=False)
    assert desk.run(SEE, click(1, 1)) == "idle"
    assert desk.status() is TaskStatus.FAILED and desk.acted() == []
    assert desk.events() == [EventType.APPROVAL_REQUESTED, EventType.APPROVAL_REJECTED]


@pytest.mark.parametrize("approved_first", [False, True])
def test_an_expired_approval_never_runs(approved_first: bool) -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    [asked] = desk.approvals()
    if approved_first:
        desk.decide()
    desk.rig.env.clock.advance(days=8)
    if not approved_first:
        with pytest.raises(ConflictError):
            desk.decide(of=asked.id)
    desk.run(SEE, click(1, 1))
    assert desk.acted() == []
    assert desk.approvals(ApprovalStatus.EXPIRED)[0].id == asked.id
    assert (
        EventType.APPROVAL_EXPIRED in desk.events()
        and EventType.APPROVAL_CONSUMED not in desk.events()
    )


def test_a_changed_screen_withdraws_the_approval_and_asks_again() -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    old = desk.decide()
    desk.backend.screen_override = OTHER_SCREEN
    assert desk.run(SEE, click(1, 1)) == "awaiting_approval" and desk.acted() == []
    [new] = desk.approvals(ApprovalStatus.PENDING)
    assert new.payload["screen"] != old.payload["screen"]
    assert [a.id for a in desk.approvals(ApprovalStatus.REVOKED)] == [old.id]
    assert EventType.APPROVAL_REVOKED in desk.events()


def test_a_screen_that_changes_between_the_last_look_and_the_action_stops_it() -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    old = desk.decide()
    execute = desk.backend.execute

    def changing(handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        seen = execute(handle, credential, action)
        desk.backend.screen_override = OTHER_SCREEN  # right after the look, before the action
        return seen

    desk.backend.execute = changing  # type: ignore[method-assign]
    assert desk.run() == "completed"  # the model is told, and stops
    assert desk.model.requests[-1].turns[-1].text == "screen_changed"
    assert desk.acted() == [] and [a.id for a in desk.approvals(ApprovalStatus.REVOKED)] == [old.id]


@pytest.mark.parametrize("other", [click(2, 1), TYPING])
def test_an_approval_for_one_action_does_not_authorise_another(other: Any) -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    desk.decide()
    assert desk.run(SEE, other) == "completed"
    assert [a for a in desk.backend.executed if a["tool"] != SHOT] == [
        {"tool": CLICK, "x": 1, "y": 1}
    ]  # what was approved, and nothing the model asked for afterwards
    assert desk.model.requests[-1].turns[-1].text == "one_action_per_step"
    assert len(desk.approvals()) == 1


def test_repeats_cannot_run_an_action_twice() -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    approved = desk.decide()
    with pytest.raises(ConflictError):
        desk.decide(of=approved.id)  # a second submission of the decision
    assert desk.run(SEE, click(1, 1), click(1, 1), click(2, 2)) == "completed"
    assert desk.acted() == [CLICK]
    assert [t.text for t in desk.model.requests[-1].turns if t.is_error] == [
        "one_action_per_step"
    ] * 3
    assert len(desk.approvals()) == 1 and desk.run() == "idle"


def test_another_tenant_cannot_see_or_decide_the_approval() -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    [asked] = desk.approvals()
    assert desk.tasks.list_approvals(OWNER_B) == []
    for act in (desk.tasks.approve, desk.tasks.reject):
        with pytest.raises(TenantNotFoundError):
            act(OWNER_B, asked.id, ApprovalDecision(payload_digest=asked.payload_digest))
    assert desk.approvals()[0].status is ApprovalStatus.PENDING and desk.acted() == []


def test_typed_text_and_the_image_reach_no_log_event_or_step(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    desk = Desk()
    desk.run(SEE, TYPING)
    desk.decide()
    desk.run(SEE, TYPING)
    kept = caplog.text + json.dumps([s.output for s in desk.tasks.steps(OWNER, desk.task.id)])
    kept += "".join(e.model_dump_json() for e in desk.tasks.events(OWNER, desk.task.id))
    assert SECRET not in kept and screen_png(640, 480) not in kept


def test_a_retried_step_does_not_repeat_the_action() -> None:
    desk = Desk(max_attempts=2)
    desk.run(SEE, click(1, 1))
    desk.decide()

    def outage() -> None:
        raise ModelError("provider_unavailable", retryable=True)

    assert desk.run(SEE, click(1, 1), outage) == "retrying" and desk.acted() == [CLICK]
    desk.rig.env.clock.advance(seconds=3600)
    assert desk.run(SEE, click(1, 1)) == "completed"
    assert desk.acted() == [CLICK]
    assert desk.model.requests[-1].turns[-1].text == "one_action_per_step"
