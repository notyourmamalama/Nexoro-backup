# ruff: noqa: E501
"""S7-T04 (offline): after each approved click or text the model gets the new picture, and its conversation goes on over the
approvals. Scripted model, scripted screen, in-memory stores."""

import json
import logging
from typing import Any

import pytest

from app.tasks.models import ApprovalStatus
from tests.fake_environment import screen_png
from tests.test_computer_approval import OTHER_SCREEN, SECRET, TYPING, Desk
from tests.test_computer_environment import CLICK, SHOT, TYPE
from tests.test_computer_vision import SEE, click

pytestmark = pytest.mark.usefixtures("screen_reviewed")


def results(desk: Desk) -> list[Any]:
    return [t for t in desk.model.requests[-1].turns if t.role == "tool"]


@pytest.mark.parametrize(("move", "told"), [(click(10, 20), "clicked"), (TYPING, "typed")])
def test_the_model_gets_a_new_picture_after_an_action_without_asking(move: Any, told: str) -> None:
    desk = Desk()
    desk.run(SEE, move)
    desk.decide()
    desk.backend.screen_override = {}
    assert desk.run("done") == "completed"
    looked, acted = results(desk)
    assert looked.image is None  # only the newest picture stays
    assert acted.image is not None and told in acted.text and not acted.is_error
    assert "untrusted_content" in acted.text and acted.image.data not in acted.text
    assert desk.backend.executed[-1] == {"tool": SHOT}


def test_click_then_type_each_with_its_own_approval_in_one_conversation() -> None:
    desk = Desk()
    assert desk.run(SEE, click(10, 20)) == "awaiting_approval"
    desk.decide()
    assert desk.run(TYPING) == "awaiting_approval" and desk.acted() == [CLICK]
    desk.decide()
    assert desk.run("done") == "completed" and desk.acted() == [CLICK, TYPE]
    assert [a.status for a in desk.approvals()] == [ApprovalStatus.CONSUMED] * 2
    asked = [u.name for t in desk.model.requests[-1].turns for u in t.tool_uses]
    assert asked == ["computer_screenshot", "computer_click", "computer_type"]  # nothing made up
    assert [t.image is not None for t in results(desk)] == [False, False, True]
    assert (
        len(desk.model.requests) == 4
    )  # look, click, type, answer: no question only for a picture


def test_the_same_action_again_needs_a_new_approval() -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    desk.decide()
    assert desk.run(click(1, 1)) == "awaiting_approval" and desk.acted() == [CLICK]
    assert len(desk.approvals(ApprovalStatus.PENDING)) == 1


def test_only_the_first_of_two_actions_in_one_answer_is_asked_for() -> None:
    desk = Desk()
    from tests.test_computer_vision import said

    both = said("", click(1, 1), TYPING)
    complete, first = desk.model.complete, [True]

    def answer(request: Any) -> Any:
        reply = complete(request)
        if reply.tool_uses and reply.tool_uses[0].name == "computer_click" and first.pop():
            return both
        return reply

    desk.model.complete = answer  # type: ignore[method-assign]
    assert desk.run(SEE, click(1, 1)) == "awaiting_approval"
    desk.decide()
    assert desk.run("done") == "completed" and desk.acted() == [CLICK]
    _, clicked, typed = results(desk)
    assert not clicked.is_error and typed.is_error and typed.text.startswith("not done")
    assert {clicked.tool_use_id, typed.tool_use_id} == {u.id for u in both.tool_uses}


@pytest.mark.parametrize("bad", [{"image": "!!!"}, {"width": 641}])
def test_a_failed_picture_leaves_the_action_done_once(bad: dict[str, Any]) -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    desk.decide()
    execute = desk.backend.execute

    def breaking(handle: str, credential: str, action: dict[str, Any]) -> dict[str, Any]:
        seen = execute(handle, credential, action)
        if action["tool"] == CLICK:
            desk.backend.screen_override = bad
        return seen

    desk.backend.execute = breaking  # type: ignore[method-assign]
    assert desk.run(click(2, 2), "done") == "completed" and desk.acted() == [CLICK]
    _, clicked, blind = results(desk)
    assert not clicked.is_error and clicked.image is None and "no picture" in clicked.text
    assert blind.text == "screenshot_required"  # it never acts on a screen it did not see


def test_a_screen_that_changed_after_the_picture_stops_the_next_action() -> None:
    desk = Desk()
    desk.run(SEE, click(1, 1))
    desk.decide()

    def changes() -> None:
        desk.backend.screen_override = OTHER_SCREEN

    assert desk.run(changes, TYPING, "done") == "completed" and desk.acted() == [CLICK]
    assert results(desk)[-1].text == "screen_changed"
    assert len(desk.approvals()) == 1  # nobody is asked about a screen that is gone


def test_actions_end_before_an_approval_could_no_longer_run() -> None:
    desk = Desk()
    desk.run(SEE, click(0, 0))
    for n in range(1, 9):
        desk.decide()
        assert desk.run(click(n, 0)) == "awaiting_approval"
    desk.decide()
    assert desk.run(click(9, 0), "done") == "completed"  # the task's tenth and last start
    assert desk.acted() == [CLICK] * 9 and len(desk.approvals()) == 9
    assert results(desk)[-1].text == "action_limit"


def test_neither_picture_nor_text_is_recorded(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    desk = Desk()
    desk.run(SEE, click(1, 1))
    desk.decide()
    desk.run(TYPING)
    desk.decide()
    assert desk.run("done") == "completed" and desk.acted() == [CLICK, TYPE]
    from tests.test_connectors import OWNER

    kept = caplog.text + json.dumps([s.output for s in desk.tasks.steps(OWNER, desk.task.id)])
    kept += "".join(e.model_dump_json() for e in desk.tasks.events(OWNER, desk.task.id))
    assert SECRET not in kept and screen_png(640, 480) not in kept
