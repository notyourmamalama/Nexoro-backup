"""S4-T17 (offline): the owner sees the waiting screen, approves exactly that click, and it runs in
the same session. The real API route, client and worker listener over a loopback socket; scripted
model and environment. The real guard is in force: no ``screen_reviewed`` fixture here."""

import base64
import logging
import time
from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from app.api.client.tasks import get_screen_client, get_task_service
from app.db.errors import DatabaseConfigError
from app.sandbox import service as sandbox_service
from app.sandbox.environment import issue
from app.sandbox.screen_view import (
    _LOOK,
    _WATCH,
    KEY_VARIABLE,
    LISTEN_VARIABLE,
    MAX_REQUEST,
    PATH,
    URL_VARIABLE,
    ScreenClient,
    ScreenServer,
    ScreenUnavailable,
    client_from_environ,
    server_from_environ,
)
from app.tasks.models import ApprovalDecision, ApprovalStatus, TaskStatus
from tests.fake_environment import screen_png
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_computer_approval import OTHER_SCREEN, TYPING, Desk
from tests.test_computer_environment import CLICK, SHOT, TYPE
from tests.test_computer_vision import SEE, click
from tests.test_connectors import MEMBER, OWNER

KEY = bytes(range(32, 64))
MOVE = click(10, 20)
PNG = base64.b64decode(screen_png(640, 480))


class Shown:
    """A paused task, the worker's listener and an API that can reach it."""

    def __init__(self, move: Any = MOVE) -> None:
        self.move = move
        self.desk = desk = Desk()
        desk.rig.executor._screen_review = desk.tasks._screen_review = True
        assert desk.run(SEE, move) == "awaiting_approval"
        [self.asked] = desk.approvals(ApprovalStatus.PENDING)
        self.server = ScreenServer(KEY, ("127.0.0.1", 0), desk.rig.sandbox.view)
        self.url = f"http://127.0.0.1:{self.server.start()}"
        self.client = ScreenClient(KEY, self.url)
        overrides = desk.rig.env.w.app.dependency_overrides
        overrides[get_task_service] = lambda: desk.tasks
        overrides[get_screen_client] = lambda: self.client

    def get(self, user: str | None = "owner_a", tenant: UUID = TENANT_A) -> Any:
        return self.desk.rig.env.send("GET", tenant, f"/approvals/{self.asked.id}/screen", user)

    def ask(self, **over: Any) -> bytes:
        who = {
            "tenant": self.asked.tenant_id,
            "agent": self.asked.agent_id,
            "task": self.asked.task_id,
            "session": self.asked.payload["session"],
        }
        return self.client.picture(**{**who, **over})

    def token(self, key: bytes | None = None, **over: Any) -> str:
        claims = {
            "tenant": self.asked.tenant_id, "agent": self.asked.agent_id,
            "task": self.asked.task_id, "attempt": 0, "env": self.asked.payload["session"],
            "action": _LOOK, "now": time.time(),
        }  # fmt: skip
        return issue(key or self.client._link.signing, **{**claims, **over})


@pytest.fixture
def show(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Shown]]:
    monkeypatch.setattr(sandbox_service, "VIEW_SECONDS", 0)
    made: list[Shown] = []

    def build(*args: Any) -> Shown:
        made.append(Shown(*args))
        return made[-1]

    yield build
    for shown in made:
        shown.server.stop()


@pytest.mark.parametrize(("move", "tool"), [(click(10, 20), CLICK), (TYPING, TYPE)])
def test_the_owner_sees_the_screen_approves_and_the_action_runs_once(
    show: Callable[..., Shown], move: Any, tool: str
) -> None:
    shown = show(move)
    seen = shown.get()
    assert (seen.status_code, seen.content) == (200, PNG)
    assert seen.headers["content-type"] == "image/png"
    assert seen.headers["cache-control"] == "no-store"
    desk, body = shown.desk, {"payload_digest": shown.asked.payload_digest}
    done = desk.rig.env.send(
        "POST", TENANT_A, f"/approvals/{shown.asked.id}/approve", "owner_a", body
    )
    assert done.status_code == 200 and done.json()["status"] == "approved"
    assert desk.run(SEE, move) == "completed" and desk.acted() == [tool]
    assert desk.backend.provisioned == 1 and desk.backend.live() == 0
    assert shown.get().status_code == 409  # decided: there is nothing left to look at


def test_looking_changes_nothing(show: Callable[..., Shown]) -> None:
    shown = show()
    desk = shown.desk
    [parked] = desk.rig.sandbox._parked.values()
    before = (desk.approvals(), desk.tasks.events(OWNER, desk.task.id), parked.deadline)
    assert shown.get().status_code == shown.get().status_code == 200
    after = (desk.approvals(), desk.tasks.events(OWNER, desk.task.id), parked.deadline)
    assert after == before and desk.acted() == []
    assert desk.status() is TaskStatus.AWAITING_APPROVAL


def test_nobody_else_sees_it(show: Callable[..., Shown], caplog: pytest.LogCaptureFixture) -> None:
    shown = show()
    taken = len(shown.desk.backend.executed)
    with caplog.at_level(logging.DEBUG):
        assert shown.get("member_a").status_code == 403
        assert shown.get("viewer_a").status_code == 403
        assert shown.get(None).status_code == 401
        assert shown.get("outsider").status_code in (403, 404)
        assert shown.get("owner_a", TENANT_B).status_code in (403, 404)
        assert len(shown.desk.backend.executed) == taken  # no picture was even taken
        assert shown.get().status_code == 200
    assert screen_png(640, 480)[:40] not in caplog.text


def test_the_one_whose_call_it_is_does_not_see_it(show: Callable[..., Shown]) -> None:
    shown = show()
    rows = shown.desk.rig.env.task_repo._approvals
    rows[(shown.asked.tenant_id, shown.asked.id)] = shown.asked.model_copy(
        update={"requested_by": OWNER.user_id}
    )
    assert shown.get().status_code == 403


def test_a_changed_or_lost_screen_is_not_shown(show: Callable[..., Shown]) -> None:
    shown = show()
    shown.desk.backend.screen_override = OTHER_SCREEN
    changed = shown.get()
    assert (changed.status_code, changed.json()) == (409, {"detail": "screen_changed"})
    shown.desk.backend._live.clear()  # the machine died; nobody has noticed yet
    assert shown.get().status_code == 503
    [parked] = shown.desk.rig.sandbox._parked.values()
    parked.deadline = 0.0
    assert (shown.get().status_code, shown.get().json()["detail"]) == (410, "session_lost")
    shown.server.stop()
    assert shown.get().json() == {"detail": "screen_unavailable"}


def test_one_look_at_a_time_and_not_too_often(
    show: Callable[..., Shown], monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = show()
    [parked] = shown.desk.rig.sandbox._parked.values()
    with parked.viewing:
        assert shown.get().status_code == 429
    monkeypatch.setattr(sandbox_service, "VIEW_SECONDS", 2)
    assert [shown.get().status_code for _ in range(2)] == [200, 429]


@pytest.mark.parametrize("wrong", ["tenant", "task", "session"])
def test_the_worker_shows_only_the_session_it_was_asked_for(
    show: Callable[..., Shown], wrong: str
) -> None:
    shown = show()
    other = str(uuid4()) if wrong == "session" else uuid4()
    with pytest.raises(ScreenUnavailable) as refused:
        shown.ask(**{wrong: other})
    assert refused.value.code == "session_lost"


def test_a_forged_expired_repeated_or_malformed_request_gets_nothing(
    show: Callable[..., Shown],
) -> None:
    shown = show()
    good = shown.token()

    def post(content: str, path: str = PATH) -> tuple[int, bytes]:
        reply = httpx.post(shown.url + path, content=content, trust_env=False)
        return reply.status_code, reply.content

    status, body = post(good)
    assert status == 200 and PNG[:8] not in body  # encrypted for whoever holds the key
    for bad in (
        good,  # a second use
        shown.token(key=bytes(32)),
        shown.token(now=time.time() - 60),
        shown.token(action={"tool": SHOT}),  # signed for something else
        shown.token(env="not-a-session"),
        "nonsense",
        "",
    ):
        assert post(bad) == (403, b"")
    for unread in ((shown.token(), "/other"), ("x" * (MAX_REQUEST + 1),)):
        # refused without reading it: the system may cut the connection before the 404 is read
        try:
            assert post(*unread) == (404, b"")
        except httpx.TransportError:
            pass


def test_an_answer_to_another_request_or_from_another_key_is_refused() -> None:
    token = {"tenant": uuid4(), "agent": uuid4(), "task": uuid4(), "session": str(uuid4())}
    replies: list[bytes] = []

    def client(key: bytes, answer: Callable[[ScreenClient, str], bytes]) -> ScreenClient:
        def handle(request: httpx.Request) -> httpx.Response:
            body = answer(ScreenClient(key, "http://worker"), request.content.decode())
            replies.append(body)
            return httpx.Response(200, content=body)

        return ScreenClient(KEY, "http://worker", httpx.MockTransport(handle))

    honest = client(KEY, lambda c, sent: c._link.seal(PNG, token["tenant"], sent))
    assert honest.picture(**token) == PNG
    for liar in (
        client(KEY, lambda c, sent: replies[0]),  # an old, once valid answer
        client(bytes(32), lambda c, sent: c._link.seal(PNG, token["tenant"], sent)),
        client(KEY, lambda c, sent: PNG),
    ):
        with pytest.raises(ScreenUnavailable):
            liar.picture(**token)


def test_without_a_screen_view_nothing_is_shown_or_approved(show: Callable[..., Shown]) -> None:
    shown = show()
    app = shown.desk.rig.env.w.app
    app.dependency_overrides[get_screen_client] = lambda: None
    assert shown.get().status_code == 503
    shown.desk.tasks._screen_review = False
    body = ApprovalDecision(payload_digest=shown.asked.payload_digest).model_dump()
    path = f"/approvals/{shown.asked.id}/approve"
    assert shown.desk.rig.env.send("POST", TENANT_A, path, "owner_a", body).status_code == 409


def test_a_computer_approval_lives_as_long_as_its_session(show: Callable[..., Shown]) -> None:
    asked = show().asked
    assert (asked.expires_at - asked.created_at).total_seconds() == sandbox_service.PARK_SECONDS


@pytest.mark.parametrize("text", ["user\tpass", "abc\u202etxt.exe", "a\u200bb", ""])
def test_text_that_cannot_be_read_as_typed_is_never_put_to_a_person(text: str) -> None:
    desk = Desk()
    desk.run(SEE, ("computer_type", {"text": text}), "done")
    assert desk.approvals() == [] and desk.acted() == []


def test_the_settings_are_all_or_nothing() -> None:
    def look(*who: UUID) -> bytes:
        return PNG

    key = KEY.hex()
    assert client_from_environ({}) is None and server_from_environ({}, look) is None
    assert client_from_environ({KEY_VARIABLE: key, URL_VARIABLE: "http://worker:8090"})
    assert server_from_environ({KEY_VARIABLE: key, LISTEN_VARIABLE: "127.0.0.1:8090"}, look)
    for bad in (
        {KEY_VARIABLE: key},
        {URL_VARIABLE: "http://worker:8090"},
        {KEY_VARIABLE: "zz", URL_VARIABLE: "http://worker:8090"},
        {KEY_VARIABLE: "00" * 16, URL_VARIABLE: "http://worker:8090"},
        {KEY_VARIABLE: key, URL_VARIABLE: "worker:8090"},
    ):
        with pytest.raises(DatabaseConfigError) as refused:
            client_from_environ(bad)
        assert key not in str(refused.value)
    for listen in ("8090", "127.0.0.1:", "127.0.0.1:99999"):
        with pytest.raises(DatabaseConfigError):
            server_from_environ({KEY_VARIABLE: key, LISTEN_VARIABLE: listen}, look)


def test_a_rejected_action_ends_the_look(show: Callable[..., Shown]) -> None:
    shown = show()
    shown.desk.decide(approve=False)
    shown.desk.rig.runner.sweep(MEMBER)
    assert shown.get().status_code == 409
    with pytest.raises(ScreenUnavailable):
        shown.ask()


def test_the_worker_and_the_api_are_wired_to_it_only_when_it_is_set_up(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app import worker
    from app.execution.runtime import build_runtime
    from tests.test_worker_runtime import unreachable_engine, wiring_env

    off = build_runtime(wiring_env(), unreachable_engine())
    assert off.screens is None
    assert not off.dispatcher._runner._executor._screen_review
    listen = {KEY_VARIABLE: KEY.hex(), LISTEN_VARIABLE: "127.0.0.1:8090"}
    built = build_runtime(wiring_env(**listen), unreachable_engine())
    assert built.screens is not None and built.dispatcher._runner._executor._screen_review
    who = {"tenant": uuid4(), "agent": uuid4(), "task": uuid4(), "attempt": 0, "env": str(uuid4())}
    token = issue(built.screens._link.signing, action=_LOOK, now=time.time(), **who)  # type: ignore[arg-type]
    assert built.screens.answer(token) == (410, b"")  # reached the manager: no such session
    token = issue(built.screens._link.signing, action=_WATCH, now=time.time(), **who)  # type: ignore[arg-type]
    assert built.screens.answer(token) == (410, b"")  # the same for a live look (S7-T03)

    # the listener runs exactly while the worker does
    built.screens._address = ("127.0.0.1", 0)
    started: list[int] = []
    start = built.screens.start
    monkeypatch.setattr(built.screens, "start", lambda: started.append(start()))
    monkeypatch.setattr(worker, "_install_signals", lambda w: None)

    def run(self: Any) -> int:
        url = f"http://127.0.0.1:{started[0]}{PATH}"
        return httpx.post(url, content="x", trust_env=False).status_code

    monkeypatch.setattr(worker.Worker, "run", run)
    assert worker.main([], built) == 403
    with pytest.raises(httpx.ConnectError):
        run(None)

    def busy() -> int:
        raise OSError("10.0.0.1 in use")

    monkeypatch.setattr(built.screens, "start", busy)
    assert worker.main([], built) == 2 and "10.0.0.1" not in capsys.readouterr().err
