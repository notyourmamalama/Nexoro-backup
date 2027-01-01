"""S7-T06, S7-T07 and S7-T09 (offline): a person pauses a working agent, an owner uses its computer
and hands it back, and the history says who did what. The real API routes, client and worker
listener over a loopback socket; scripted model and environment."""

import json
import logging
import threading
import time
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from app.core.security.contracts import PermissionDeniedError, TenantRole
from app.sandbox.browser_driver import DriverRefusal
from app.sandbox.context import SandboxViolation
from app.sandbox.screen_view import _LOOK, _WATCH, PATH, ScreenServer, ScreenUnavailable
from app.skills.errors import ConflictError
from app.tasks.models import MAX_ATTEMPTS, ControlAction, EventType, TaskStatus
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_computer_environment import SHOT
from tests.test_computer_vision import SEE, click, said
from tests.test_connectors import MEMBER, MEMBER_A, OWNER, OWNER_B, VIEWER, principal
from tests.test_live_screen import KEY, PNG, Live

TYPED = "TYPED-BY-A-PERSON-88"
OWNER_2 = principal(TENANT_A, TenantRole.OWNER, UUID("00000000-0000-4000-8000-0000000000a2"))
CLICK = {"do": "click", "x": 5, "y": 6}


class Desk(Live):
    """A desktop task, the API and the worker's listener, with the takeover switched on."""

    def __init__(self) -> None:
        super().__init__()
        self.server.stop()
        box = self.desk.rig.sandbox
        self.server = ScreenServer(
            KEY, ("127.0.0.1", 0), box.view, box.watch, box.ask_pause, box.control
        )
        self.url = f"http://127.0.0.1:{self.server.start()}"
        self.client._url = self.url + PATH
        self.tasks, self.box, self.id = self.desk.tasks, box, self.desk.task.id

    def post(self, what: str, body: Any = None, user: str | None = "owner_a") -> Any:
        path = f"/tasks/{self.id}/{what}"
        return self.desk.rig.env.send("POST", TENANT_A, path, user, body)

    def pause(self) -> None:
        assert self.post("pause", user="member_a").status_code == 202

    def paused(self, *before: Any) -> None:
        """The agent has looked at its screen, and a member has paused it."""
        assert self.desk.run(*(before or (SEE,)), self.pause, "dropped") == "paused"

    def state(self) -> Any:
        path = f"/tasks/{self.id}/control"
        return self.desk.rig.env.send("GET", TENANT_A, path, "member_a").json()

    def history(self) -> list[tuple[EventType, UUID | None, dict[str, Any]]]:
        kinds = ("task.paused", "task.resumed", "control.")
        return [
            (e.type, e.actor_id, e.data)
            for e in self.tasks.events(OWNER, self.id)
            if e.type.value.startswith(kinds)
        ]


@pytest.fixture
def desk() -> Iterator[Desk]:
    made = Desk()
    yield made
    made.server.stop()


# ---------------------------------------------------------------------------- the whole way


def test_take_over_in_the_middle_and_hand_back(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        desk.paused()
        assert desk.desk.status() is TaskStatus.PAUSED and desk.desk.backend.live() == 1
        assert desk.box.registry.count() == 0  # the agent's own session is closed
        kept = desk.box._parked[(TENANT_A, desk.id)].environment
        with pytest.raises(SandboxViolation):  # so its own way in refuses
            kept.act({"tool": SHOT})
        assert desk.get("member_a").content == PNG  # and everyone still sees the screen
        assert desk.state()["controller"] is None

        assert desk.post("control").json()["controller"] == str(OWNER.user_id)
        assert desk.post("control").status_code == 200  # the same owner opens the page again
        done = [CLICK, {"do": "type", "text": TYPED}, {"do": "key", "key": "Enter"}]
        for action in (*done, {"do": "scroll", "direction": "down"}):
            reply = desk.post("control/action", action)
            assert (reply.status_code, reply.content) == (200, PNG)
            assert reply.headers["cache-control"] == "no-store"
        assert desk.desk.acted() == [
            "computer.click", "computer.type", "computer.key", "computer.scroll",
        ]  # fmt: skip

        assert desk.post("resume").json() == {
            "status": "queued", "until": None, "controller": None,
        }  # fmt: skip
        assert desk.post("control/action", CLICK).status_code == 409  # it is not theirs any more
        assert desk.desk.run("done") == "completed"
    assert desk.desk.backend.provisioned == 1 and desk.desk.backend.live() == 0
    owner = OWNER.user_id
    assert desk.history() == [
        (EventType.PAUSED, MEMBER.user_id, {"requested_by": str(MEMBER_A)}),
        (EventType.CONTROL_TAKEN, owner, {}),
        (EventType.CONTROL_ACTION, owner, {"do": "click", "x": "5", "y": "6"}),
        (EventType.CONTROL_ACTION, owner, {"do": "type", "characters": str(len(TYPED))}),
        (EventType.CONTROL_ACTION, owner, {"do": "key", "key": "Enter"}),
        (EventType.CONTROL_ACTION, owner, {"do": "scroll", "direction": "down"}),
        (EventType.CONTROL_RETURNED, owner, {}),
        (EventType.RESUMED, owner, {}),
    ]
    assert TYPED not in caplog.text


def test_the_agent_goes_on_where_it_was_and_must_look_again(desk: Desk) -> None:
    desk.paused()
    before = desk.desk.model.requests[-1].turns
    assert desk.post("resume", user="member_a").status_code == 200
    assert desk.desk.run(click(10, 20), "done") == "completed"
    after = desk.desk.model.requests[-2].turns
    # the same conversation, one note from Nexoro, and no old picture; nothing was done twice
    assert [t.text for t in after[:-1]] == [t.text for t in before]
    assert after[-1].role == "user" and "paused" in after[-1].text
    assert before[-1].image is not None and all(t.image is None for t in after)
    assert [a["tool"] for a in desk.desk.backend.executed] == [SHOT]
    # a click on what it remembers is refused before anyone is asked to approve it
    assert desk.desk.model.requests[-1].turns[-1].text == "screenshot_required"
    [step] = desk.tasks.steps(OWNER, desk.id)
    assert step.output is not None
    assert [c["tool_id"] for c in step.output["tool_calls"]] == [SHOT]  # from before the pause


def test_an_action_already_chosen_is_not_done(desk: Desk) -> None:
    backend, model = desk.desk.backend, desk.desk.model
    look, answer = backend.execute, model.complete

    def pause_meanwhile(*args: Any) -> Any:
        backend.execute = look  # type: ignore[method-assign]
        desk.pause()
        return look(*args)

    def two_looks(request: Any) -> Any:
        model.complete = answer  # type: ignore[method-assign]
        return said("", SEE, SEE)

    backend.execute, model.complete = pause_meanwhile, two_looks  # type: ignore[method-assign, assignment]
    assert desk.desk.run() == "paused" and len(backend.executed) == 1
    desk.post("resume")
    assert desk.desk.run("done") == "completed" and len(backend.executed) == 1
    told = [t.text for t in model.requests[-1].turns]
    assert any(t.startswith("not done: a person paused you") for t in told)


def test_two_pauses_in_one_task(desk: Desk) -> None:
    desk.paused()
    desk.post("control")
    desk.post("resume")
    desk.paused(SEE)
    assert desk.state()["controller"] is None  # the earlier control ended with the hand-back
    desk.post("resume")
    assert desk.desk.run("done") == "completed"
    [step] = desk.tasks.steps(OWNER, desk.id)
    assert step.output is not None and len(step.output["tool_calls"]) == 2


# ---------------------------------------------------------------------------- who may do what


def test_who_may_pause_take_and_return(desk: Desk) -> None:
    def refused() -> None:
        assert desk.post("pause", user="viewer_a").status_code == 403
        assert desk.post("pause", user=None).status_code == 401
        assert desk.post("pause", user="outsider").status_code in (403, 404)
        assert desk.post("control").status_code == 409  # the agent works: nobody gets in
        assert desk.post("control/action", CLICK).status_code == 409
        assert desk.post("resume").status_code == 409
        desk.pause()

    assert desk.desk.run(refused, "dropped") == "paused"
    for who in ("member_a", "viewer_a"):
        assert desk.post("control", user=who).status_code == 403
        assert desk.post("control/action", CLICK, user=who).status_code == 403
    with pytest.raises(PermissionDeniedError):
        desk.tasks.resume(VIEWER, desk.id)
    for stranger in (desk.tasks.take_control, desk.tasks.resume, desk.tasks.pausable):
        with pytest.raises(Exception, match="") as error:
            stranger(OWNER_B, desk.id)
        assert type(error.value).__name__ == "TenantNotFoundError"
    assert desk.post("control/action", CLICK).status_code == 409  # not taken yet
    assert desk.desk.acted() == [] and len(desk.history()) == 1


def test_one_person_at_a_time(desk: Desk) -> None:
    desk.paused()
    assert desk.post("control").status_code == 200
    with pytest.raises(ConflictError):
        desk.tasks.take_control(OWNER_2, desk.id)
    with pytest.raises(ConflictError):
        desk.tasks.record_control(OWNER_2, desk.id, do="click")
    for other in (OWNER_2, MEMBER):  # nobody gives back what somebody else holds
        with pytest.raises(ConflictError):
            desk.tasks.resume(other, desk.id)
    assert desk.post("resume").status_code == 200


def test_a_pause_just_before_an_approved_action_keeps_conversation_and_approval(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    inner = desk.desk
    assert inner.run(SEE, click(10, 20)) == "awaiting_approval"
    inner.decide()
    start = desk.tasks.start_step

    def paused_meanwhile(*args: Any, **kw: Any) -> Any:
        desk.pause()
        return start(*args, **kw)

    with monkeypatch.context() as patched:
        patched.setattr(desk.tasks, "start_step", paused_meanwhile)
        assert inner.run() == "paused" and inner.acted() == []
    assert desk.post("resume", user="member_a").status_code == 200
    assert inner.run(SEE, click(10, 20), "done") == "completed"
    assert inner.acted() == ["computer.click"] and len(inner.approvals()) == 1  # not asked twice
    told = [t.text for t in inner.model.requests[-1].turns if t.is_error]
    assert told == ["screenshot_required"]  # someone may have used the computer: it looked again


def test_a_task_that_waits_for_an_approval_is_left_alone(desk: Desk) -> None:
    assert desk.desk.run(SEE, click(10, 20)) == "awaiting_approval"
    for what, body in (("pause", None), ("control", None), ("control/action", CLICK)):
        assert desk.post(what, body).status_code == 409
    with pytest.raises(ScreenUnavailable, match="session_lost"):  # nor on the worker itself
        desk.box.control(TENANT_A, desk.id, {"tool": "computer.click", "x": 1, "y": 1})
    assert desk.desk.acted() == []


# ---------------------------------------------------------------------------- what may be done


@pytest.mark.parametrize(
    "body",
    [
        {"do": "click", "x": 5},
        {"do": "click", "x": 5, "y": 6, "text": "both"},
        {"do": "type", "text": ""},
        {"do": "type", "text": "a\tb"},
        {"do": "type", "text": "x" * 1001},
        {"do": "key", "key": "F12"},
        {"do": "scroll", "direction": "left"},
        {"do": "navigate", "text": "https://example.com"},
    ],
)
def test_anything_else_is_refused_and_not_recorded(desk: Desk, body: dict[str, Any]) -> None:
    desk.paused()
    desk.post("control")
    assert desk.post("control/action", body).status_code == 422
    assert len(desk.history()) == 2 and desk.desk.acted() == []


@pytest.mark.parametrize(
    ("code", "status", "shown"),
    [
        ("password_field_refused", 422, "password_field_refused"),
        ("browser_unavailable", 503, "browser_unavailable"),
        ("Not a CODE", 503, "screen_unavailable"),
    ],
)
def test_what_the_computer_refuses_is_said(desk: Desk, code: str, status: int, shown: str) -> None:
    desk.paused()
    desk.post("control")

    def refuse(*_: Any) -> Any:
        raise DriverRefusal(code)

    desk.desk.backend.execute = refuse  # type: ignore[method-assign, assignment]
    reply = desk.post("control/action", {"do": "type", "text": "x"})
    assert (reply.status_code, reply.json()) == (status, {"detail": shown})


def test_a_long_text_in_any_alphabet_gets_through(desk: Desk) -> None:
    desk.paused()
    desk.post("control")
    text = "\N{GRINNING FACE}" * 1000
    assert desk.post("control/action", {"do": "type", "text": text}).status_code == 200
    assert desk.desk.backend.executed[-2]["text"] == text


# ---------------------------------------------------------------------------- when it goes wrong


def test_nobody_hands_it_back(desk: Desk) -> None:
    desk.paused()
    desk.post("control")
    until = desk.state()["until"]
    assert until is not None
    desk.desk.rig.env.clock.advance(seconds=901)
    now = time.monotonic() + 901
    desk.box._clock = lambda: now
    assert desk.post("control/action", CLICK).status_code == 409
    assert desk.post("resume").status_code == 409
    assert desk.desk.run() == "idle"  # any worker pass ends it
    ended = desk.tasks.get(OWNER, desk.id)
    assert (ended.status, ended.error_code) == (TaskStatus.FAILED, "pause_expired")
    desk.desk.rig.runner.sweep(MEMBER)
    assert desk.desk.backend.live() == 0 and desk.desk.acted() == []


def test_a_stopped_task_deletes_the_machine(desk: Desk) -> None:
    desk.paused()
    desk.desk.rig.runner.sweep(MEMBER)
    assert desk.desk.backend.live() == 1  # a paused one is kept
    assert desk.post("cancel", {}).status_code == 200
    assert desk.post("control").status_code == 409
    desk.desk.rig.runner.sweep(MEMBER)
    assert desk.desk.backend.live() == 0


def test_staff_stop_the_agent_meanwhile(desk: Desk) -> None:
    desk.paused()
    desk.tasks._repo.stop_agent(TENANT_A, desk.desk.rig.agent)  # type: ignore[attr-defined]
    desk.desk.rig.runner.sweep(MEMBER)
    assert desk.desk.backend.live() == 0
    desk.post("control")
    assert desk.post("control/action", CLICK).status_code == 410


def test_a_restarted_worker_fails_the_task_instead_of_starting_over(desk: Desk) -> None:
    desk.paused()
    desk.box._parked.clear()  # its memory is gone
    desk.post("resume")
    assert desk.desk.run("done") == "failed"
    assert desk.tasks.get(OWNER, desk.id).error_code == "computer_session_lost"
    assert desk.desk.backend.provisioned == 1


def test_a_pause_that_could_not_keep_its_machine_is_refused(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.sandbox.service.MAX_PARKED", 0)

    def ask() -> None:
        reply = desk.post("pause")
        assert (reply.status_code, reply.json()) == (409, {"detail": "too_many_paused"})

    assert desk.desk.run(ask, "done") == "completed"


def test_the_last_attempt_cannot_be_paused(desk: Desk) -> None:
    def ask() -> None:
        task = desk.tasks.get(OWNER, desk.id)
        desk.tasks._repo._put(  # type: ignore[attr-defined]
            task, attempts=MAX_ATTEMPTS, max_attempts=MAX_ATTEMPTS
        )
        assert desk.post("pause").status_code == 409
        desk.tasks._repo._put(task)  # type: ignore[attr-defined]

    assert desk.desk.run(ask, "done") == "completed"


def test_the_agent_starts_only_after_a_click_under_way_has_ended(desk: Desk) -> None:
    desk.paused()
    desk.post("control")
    began, finish, order = threading.Event(), threading.Event(), []
    execute = desk.desk.backend.execute

    def slow(handle: str, credential: str, action: dict[str, Any]) -> Any:
        if action["tool"] == "computer.click":
            began.set()
            assert finish.wait(5)
        done = execute(handle, credential, action)
        order.append(action["tool"])
        return done

    desk.desk.backend.execute = slow  # type: ignore[method-assign]
    person = threading.Thread(target=desk.post, args=("control/action", CLICK))
    person.start()
    assert began.wait(5)
    desk.post("resume")
    agent = threading.Thread(target=desk.desk.run, args=(SEE, "done"))
    agent.start()
    agent.join(0.3)
    assert agent.is_alive() and order == []
    finish.set()
    person.join(5)
    agent.join(5)
    assert order == ["computer.click", SHOT, SHOT]  # the click, its picture, the agent's look
    assert desk.desk.status() is TaskStatus.COMPLETED


# ---------------------------------------------------------------------------- the signed request


def test_a_request_is_good_for_one_person_one_action_and_one_use(desk: Desk) -> None:
    desk.paused()
    click_it = {"action": {"tool": "computer.click", "x": 1, "y": 2}, "by": str(OWNER.user_id)}

    def send(question: Any, sealed_as: Any = None, **over: Any) -> int:
        token = desk.token(question, "", **over)
        tenant = over.get("tenant", TENANT_A)
        plain = json.dumps(sealed_as or question).encode()
        sealed = desk.client._link.seal(plain, tenant, token, "screen_control")
        content = token.encode() + b"\n" + sealed
        first = httpx.post(desk.url + PATH, content=content, trust_env=False)
        again = httpx.post(desk.url + PATH, content=content, trust_env=False)
        assert again.status_code == 403
        assert b"computer.click" not in content
        return first.status_code

    other_action = {**click_it, "action": {**click_it["action"], "x": 9}}  # type: ignore[dict-item]
    assert send(click_it, other_action) == 403
    assert send(click_it, {**click_it, "by": str(uuid4())}) == 403
    assert send(click_it, key=bytes(32)) == 403
    assert send(click_it, now=time.time() - 60) == 403
    assert send(_WATCH) == 403 and send(_LOOK) == 403  # a look is never sent this way
    assert send(click_it, tenant=TENANT_B) == 410 and send(click_it, task=uuid4()) == 410
    bare = desk.token(click_it, "")  # signed, but the action itself is missing
    assert httpx.post(desk.url + PATH, content=bare, trust_env=False).status_code == 403
    assert desk.desk.acted() == []
    assert send(click_it) == 200 and desk.desk.acted() == ["computer.click"]


def test_without_a_screen_view_there_is_no_control(desk: Desk) -> None:
    from app.api.client.tasks import get_screen_client

    overrides = desk.desk.rig.env.w.app.dependency_overrides
    installed = overrides[get_screen_client]

    def ask() -> None:
        overrides[get_screen_client] = lambda: None
        off = desk.post("pause")
        assert (off.status_code, off.json()) == (404, {"detail": "screen_view_off"})
        overrides[get_screen_client] = installed

    assert desk.desk.run(ask, "done") == "completed"


def test_the_history_never_holds_the_text() -> None:
    typed = ControlAction(do="type", text=TYPED)
    assert typed.recorded() == {"do": "type", "characters": len(TYPED)}
    assert typed.command() == {"tool": "computer.type", "text": TYPED}
