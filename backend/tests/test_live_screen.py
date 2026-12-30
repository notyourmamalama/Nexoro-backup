"""S7-T03 (offline): people of the workspace watch a working agent's screen. The real API
route, client and worker listener over a loopback socket; scripted model and environment."""

import base64
import logging
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from app.api.client.tasks import get_screen_client, get_task_service
from app.core.security.contracts import TenantNotFoundError
from app.sandbox import service as sandbox_service
from app.sandbox.environment import issue
from app.sandbox.screen_view import (
    _LOOK,
    _WATCH,
    PATH,
    ScreenClient,
    ScreenServer,
    ScreenUnavailable,
)
from tests.fake_environment import screen_png
from tests.rbac_support import TENANT_A, TENANT_B
from tests.test_computer_approval import Desk
from tests.test_computer_environment import SHOT
from tests.test_computer_vision import SEE, click
from tests.test_connectors import OWNER, OWNER_B

KEY = bytes(range(32, 64))
PNG = base64.b64decode(screen_png(640, 480))


class Live:
    """A desktop task; ``during`` runs in the middle of it, between two moves of the agent."""

    def __init__(self) -> None:
        self.desk = desk = Desk()
        desk.rig.executor._screen_review = desk.tasks._screen_review = True
        box = desk.rig.sandbox
        self.server = ScreenServer(KEY, ("127.0.0.1", 0), box.view, box.watch)
        self.url = f"http://127.0.0.1:{self.server.start()}"
        self.client = ScreenClient(KEY, self.url)
        overrides = desk.rig.env.w.app.dependency_overrides
        overrides[get_task_service] = lambda: desk.tasks
        overrides[get_screen_client] = lambda: self.client

    def during(self, look: Callable[[], None], *first: Any, then: Any = "done") -> str:
        failed: list[BaseException] = []

        def move() -> None:
            try:
                look()
            except BaseException as error:  # noqa: BLE001 - the runner would swallow it
                failed.append(error)

        outcome = self.desk.run(*first, move, then)
        if failed:
            raise failed[0]
        return outcome

    def get(self, user: str | None = "owner_a", tenant: UUID = TENANT_A) -> Any:
        return self.desk.rig.env.send("GET", tenant, f"/tasks/{self.desk.task.id}/screen", user)

    def taken(self) -> int:
        return len(self.desk.backend.executed)

    def context(self) -> Any:
        found = self.desk.rig.sandbox.registry.of_task(TENANT_A, self.desk.task.id)
        assert found is not None
        return found

    def token(self, action: dict[str, Any], env: str, **over: Any) -> str:
        who = {"tenant": TENANT_A, "agent": uuid4(), "task": self.desk.task.id, "attempt": 0}
        return issue(
            over.pop("key", self.client._link.signing), action=action, env=env,
            **{**who, "now": time.time(), **over},
        )  # fmt: skip


@pytest.fixture
def live() -> Iterator[Live]:
    made = Live()
    yield made
    made.server.stop()


def test_the_team_sees_the_working_screen(live: Live, caplog: pytest.LogCaptureFixture) -> None:
    def look() -> None:
        before = live.desk.tasks.events(OWNER, live.desk.task.id)
        for user in ("owner_a", "member_a"):
            seen = live.get(user)
            assert (seen.status_code, seen.content) == (200, PNG)
            assert seen.headers["content-type"] == "image/png"
            assert seen.headers["cache-control"] == "no-store"
        assert live.taken() == 1  # both were served by one picture
        assert live.desk.tasks.events(OWNER, live.desk.task.id) == before

    with caplog.at_level(logging.DEBUG):
        assert live.during(look) == "completed"
    assert screen_png(640, 480)[:40] not in caplog.text


def test_nobody_else_sees_it(live: Live) -> None:
    def look() -> None:
        assert live.get("viewer_a").status_code == 403
        assert live.get(None).status_code == 401
        assert live.get("outsider").status_code in (403, 404)
        assert live.get("owner_a", TENANT_B).status_code in (403, 404)
        with pytest.raises(TenantNotFoundError):  # the owner of another workspace, in their own
            live.desk.tasks.watched(OWNER_B, live.desk.task.id)
        assert live.taken() == 0  # no picture was even taken

    assert live.during(look) == "completed"


def test_only_a_running_desktop_task_can_be_watched(live: Live) -> None:
    assert live.get().status_code == 409  # not started
    assert live.desk.run(SEE, click(10, 20)) == "awaiting_approval"
    assert live.get().status_code == 409  # its screen is shown on the approval
    with pytest.raises(ScreenUnavailable):
        live.client.live(tenant=TENANT_A, agent=uuid4(), task=live.desk.task.id)
    live.desk.decide(approve=False)
    assert live.get().status_code == 409


def test_a_task_without_a_desktop_has_no_screen(live: Live) -> None:
    repo = live.desk.tasks._repo

    def look() -> None:
        task = live.desk.tasks.get(OWNER, live.desk.task.id)
        browser_only = task.model_copy(update={"tool_scope": ["browser.navigate"]})
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(repo, "get_task", lambda *_: browser_only)
            assert live.get().status_code == 409

    assert live.during(look) == "completed"


def test_the_agent_goes_first(live: Live) -> None:
    def look() -> None:
        environment = live.context().environment
        with environment._acting:
            busy = live.get()
            assert (busy.status_code, busy.json()["detail"]) == (429, "too_soon")
        with live.context().watching:
            assert live.get().status_code == 429  # one picture at a time
        assert live.taken() == 0
        assert live.get().status_code == 200

    assert live.during(look) == "completed"


def test_the_agent_waits_for_a_picture_that_has_begun(live: Live) -> None:
    began, finish, order = threading.Event(), threading.Event(), []
    execute = live.desk.backend.execute

    def slow(*args: Any) -> Any:
        began.set()
        assert finish.wait(5)
        order.append("picture")
        return execute(*args)

    def look() -> None:
        environment = live.context().environment
        live.desk.backend.execute = slow  # type: ignore[assignment, method-assign]
        watcher = threading.Thread(target=environment.glimpse)
        watcher.start()
        assert began.wait(5)
        live.desk.backend.execute = execute  # type: ignore[method-assign]

        def act() -> None:
            environment.act({"tool": SHOT})
            order.append("agent")

        agent = threading.Thread(target=act)
        agent.start()
        agent.join(0.2)
        assert agent.is_alive()
        finish.set()
        watcher.join(5)
        agent.join(5)

    assert live.during(look) == "completed" and order == ["picture", "agent"]


def test_watching_is_never_the_agents_own_look(live: Live) -> None:
    def look() -> None:
        assert live.get().status_code == 200
        assert live.context().screen is None

    assert live.during(look, then=click(10, 20)) == "completed"  # refused, not put to a person
    assert live.desk.model.requests[-1].turns[-1].text == "screenshot_required"
    assert live.desk.approvals() == [] and live.desk.acted() == []


def test_a_picture_is_forgotten(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_service, "GLIMPSE_SECONDS", 0.05)

    def look() -> None:
        assert live.get().status_code == 200
        until = time.monotonic() + 5
        while live.context().glimpse is not None and time.monotonic() < until:
            time.sleep(0.01)
        assert live.context().glimpse is None
        assert live.get().status_code == 200 and live.taken() == 2

    assert live.during(look) == "completed"


def test_a_lost_machine_or_worker_shows_nothing(live: Live) -> None:
    def look() -> None:
        live.desk.backend._live.clear()
        assert live.get().status_code == 503
        live.server.stop()
        assert live.get().json() == {"detail": "screen_unavailable"}

    live.during(look)


def test_each_question_is_signed_for_itself(live: Live) -> None:
    def post(token: str) -> tuple[int, bytes]:
        reply = httpx.post(live.url + PATH, content=token, trust_env=False)
        return reply.status_code, reply.content

    def look() -> None:
        session = str(live.context().session_id)
        good = live.token(_WATCH, "")
        status, body = post(good)
        assert status == 200 and PNG[:8] not in body  # encrypted
        # an approval look at the working screen: it is not waiting for anyone
        assert post(live.token(_LOOK, session)) == (410, b"")
        for bad in (
            good,  # a second use
            live.token(_WATCH, "", key=bytes(32)),
            live.token(_WATCH, "", now=time.time() - 60),
            live.token({"tool": SHOT}, ""),
            live.token(_LOOK, ""),
        ):
            assert post(bad) == (403, b"")
        for other in ({"tenant": TENANT_B}, {"task": uuid4()}):
            assert post(live.token(_WATCH, "", **other)) == (410, b"")

    assert live.during(look) == "completed"
    # and the reverse: a live look at a waiting screen
    waiting = Live()
    try:
        assert waiting.desk.run(SEE, click(10, 20)) == "awaiting_approval"
        [asked] = waiting.desk.approvals()
        reply = httpx.post(
            waiting.url + PATH,
            content=waiting.token(_WATCH, asked.payload["session"]),
            trust_env=False,
        )
        assert reply.status_code == 410
    finally:
        waiting.server.stop()


def test_without_a_screen_view_there_is_nothing_to_watch(live: Live) -> None:
    app = live.desk.rig.env.w.app

    def look() -> None:
        app.dependency_overrides[get_screen_client] = lambda: None
        off = live.get()
        assert (off.status_code, off.json()) == (404, {"detail": "screen_view_off"})

    assert live.during(look) == "completed"
