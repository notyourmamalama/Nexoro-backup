"""S7-T05 (offline): what an agent did on its computer is kept with the task: pictures of key
moments and its own actions, never the text it typed. Real runner and API routes, scripted model."""

import base64
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest

import app.tasks.evidence as evidence
from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.db.errors import DatabaseConfigError
from app.tasks.evidence import InMemoryEvidence, describe, evidence_enabled, hourly, page_of
from app.tasks.models import EventType
from tests.fake_environment import screen_png
from tests.rbac_support import TENANT_A, TENANT_C
from tests.test_computer_approval import SECRET, TYPING
from tests.test_computer_environment import SHOT
from tests.test_computer_vision import SEE, click
from tests.test_connectors import OWNER, OWNER_B
from tests.test_takeover import CLICK, Desk

pytestmark = pytest.mark.usefixtures("screen_reviewed")
WAITS = "awaiting_approval"


class Kept(Desk):
    def __init__(self) -> None:
        super().__init__()
        self.env = self.desk.rig.env
        self.store = InMemoryEvidence(self.tasks._repo)  # type: ignore[arg-type]
        self.desk.rig.runner._evidence = self.store
        self.app = self.env.w.app
        self.app.state.evidence = self.store

    def act(self, *moves: Any) -> None:
        """The agent's moves up to its first click or text, which the owner approves."""
        assert self.desk.run(*moves) == WAITS
        self.desk.decide()
        assert self.desk.run("done") == "completed"

    def moments(self) -> list[str]:
        return [p.moment for p in self.store.pictures(OWNER, self.id)]

    def did(self) -> list[dict[str, Any]]:
        events = self.tasks.events(OWNER, self.id)
        return [e.data for e in events if e.type is EventType.AGENT_ACTION]

    def get(  # type: ignore[override]
        self, user: str = "owner_a", tenant: Any = TENANT_A, picture: Any = None
    ) -> Any:
        path = f"/tasks/{self.id}/pictures" + (f"/{picture}" if picture else "")
        return self.env.send("GET", tenant, path, user)

    def remove(self, user: str = "owner_a", tenant: Any = TENANT_A) -> int:
        sent = self.env.send("DELETE", tenant, f"/tasks/{self.id}/pictures", user)
        return int(sent.status_code)


@pytest.fixture
def desk() -> Iterator[Kept]:
    made = Kept()
    yield made
    made.server.stop()


# ------------------------------------------------------------------------ what is kept


def test_the_question_the_result_and_the_last_screen_are_kept(desk: Kept) -> None:
    assert desk.desk.run(SEE, SEE, click(3, 4)) == WAITS
    assert desk.moments() == ["asked"]  # the first look gave way to the newer one
    desk.desk.decide()
    assert desk.desk.run(SEE, "done") == "completed"
    assert desk.moments() == ["asked", "after", "seen"]
    assert desk.did() == [{"do": "click", "x": "3", "y": "4"}]


def test_the_typed_text_is_never_kept(desk: Kept) -> None:
    desk.act(SEE, TYPING)
    assert desk.did() == [{"do": "type", "characters": str(len(SECRET))}]
    assert SECRET not in repr(desk.tasks.events(OWNER, desk.id))


@pytest.mark.parametrize(
    "url, shown",
    [
        ("https://u:pw@example.com:8443/search?q=SECRET#SECRET", "example.com/search"),
        ("https://example.com", "example.com"),
        ("about:blank", None),
        ("https://[bad", None),
        (None, None),
    ],
)
def test_an_address_is_kept_without_its_secrets(url: Any, shown: str | None) -> None:
    assert page_of(url) == shown


def test_browser_work_is_described_without_text() -> None:
    at = {"url": "https://example.com/a?b=c"}
    assert describe("browser.navigate", {"url": "https://x.test"}, at) == {
        "do": "open", "page": "example.com/a",
    }  # fmt: skip
    typed = describe("browser.type", {"ref": "e1", "text": SECRET}, at)
    assert typed == {"do": "fill", "characters": len(SECRET), "page": "example.com/a"}
    assert describe("browser.snapshot", {}, at) == describe(SHOT, {}, {}) == {}


def test_a_person_at_the_computer_makes_no_picture(desk: Kept) -> None:
    desk.paused()
    before = desk.store.pictures(OWNER, desk.id)
    assert desk.post("control").status_code == 200
    assert desk.post("control/action", CLICK).status_code == 200
    assert desk.store.pictures(OWNER, desk.id) == before and desk.did() == []


def test_switched_off_keeps_nothing(desk: Kept) -> None:
    desk.desk.rig.runner._evidence = None
    desk.act(SEE, click(1, 1))
    assert desk.moments() == [] and desk.did() == []
    desk.app.state.evidence = None
    assert desk.get().status_code == desk.remove() == 404


def test_the_switch() -> None:
    assert not evidence_enabled({}) and not evidence_enabled({evidence.SWITCH: "off"})
    assert evidence_enabled({evidence.SWITCH: " ON "})
    with pytest.raises(DatabaseConfigError, match=evidence.SWITCH):
        evidence_enabled({evidence.SWITCH: "yes"})


@pytest.mark.parametrize("broken", [("see",), ("see", "asked", "act")])
def test_a_failed_save_never_stops_the_agent_and_is_said(
    desk: Kept,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    broken: tuple[str, ...],
) -> None:
    def full(*_: Any, **__: Any) -> bool:
        raise InfrastructureUnavailableError(InfrastructureReason.DATABASE)

    for name in broken:
        monkeypatch.setattr(desk.store, name, full)
    desk.act(SEE, click(1, 1))
    assert desk.moments() == [] and len(desk.desk.acted()) == 1
    assert ({"do": "no_picture"} in desk.did()) == ("act" not in broken)
    assert "could not be kept" in caplog.text


def test_a_worker_that_lost_the_task_keeps_nothing(desk: Kept) -> None:
    task = desk.tasks.get(OWNER, desk.id)
    png = base64.b64decode(screen_png(640, 480))
    assert not desk.store.see(OWNER, task, "w1", png, (640, 480))
    assert not desk.store.act(OWNER, task, "w1", do="click")
    assert desk.moments() == [] and desk.did() == []


# ---------------------------------------------------------------------------- limits


def fill(desk: Kept, count: int, each: int = 10) -> None:
    def during() -> None:
        task = desk.tasks.get(OWNER, desk.id)
        for n in range(count):
            assert desk.store.act(OWNER, task, "w1", do="click", x=n, y=0)
            assert desk.store.see(OWNER, task, "w1", bytes([n % 256]) * each, (1, 1))

    assert desk.desk.run(during, "done") == "completed"


def test_a_long_task_keeps_its_first_and_newest_pictures(desk: Kept) -> None:
    fill(desk, 50)
    numbers = [p.number for p in desk.store.pictures(OWNER, desk.id)]
    assert numbers == [*range(1, 11), *range(41, 51)]
    body = desk.get().json()
    assert (len(body["pictures"]), body["missing"], body["keep_days"]) == (20, 30, 14)


def test_a_full_client_loses_its_oldest(desk: Kept, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evidence, "MAX_CLIENT_BYTES", 35)
    fill(desk, 5)
    assert [p.number for p in desk.store.pictures(OWNER, desk.id)] == [3, 4, 5]


def test_after_fourteen_days_nobody_sees_them_and_they_are_deleted(desk: Kept) -> None:
    desk.act(SEE, click(1, 1))
    [first, *_] = desk.get().json()["pictures"]
    desk.env.clock.advance(seconds=timedelta(days=13, hours=23).total_seconds())
    assert desk.store.purge() == 0 and desk.get(picture=first["id"]).status_code == 200
    desk.env.clock.advance(seconds=3601)
    assert desk.get().json()["pictures"] == []
    assert desk.get(picture=first["id"]).status_code == 404
    assert desk.store.purge() == 2 and desk.store._rows == {}
    assert desk.did()  # what it did stays


def test_the_clean_up_runs_hourly_and_survives_an_outage(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now, runs = [0.0], []

    def purge() -> None:
        runs.append(now[0])
        raise RuntimeError

    look = hourly(purge, quiet=False, clock=lambda: now[0])
    for now[0] in (0.0, 1.0, 3599.0, 3600.0, 3601.0):
        look()
    assert runs == [0.0, 3600.0] and caplog.text.count("could not be deleted") == 2
    caplog.clear()
    hourly(purge, quiet=True)()
    assert caplog.text == ""


# ----------------------------------------------------------------------- who may see


def test_who_may_see_and_who_may_delete(desk: Kept) -> None:
    desk.act(SEE, click(1, 1))
    listed = desk.get("member_a").json()["pictures"]
    assert [p["moment"] for p in listed] == ["asked", "after"]
    one = listed[0]["id"]
    shown = desk.get("member_a", picture=one)
    assert shown.content.startswith(b"\x89PNG") and shown.headers["content-type"] == "image/png"
    assert shown.headers["cache-control"] == "no-store"
    for picture in (None, one):
        assert desk.get("viewer_a", picture=picture).status_code == 403
        assert desk.get("outsider", TENANT_A, picture).status_code == 404
        assert desk.get("outsider", TENANT_C, picture).status_code == 404  # an owner, elsewhere
    assert desk.get(picture=uuid4()).status_code == desk.get(picture="x").status_code == 404
    assert desk.remove("member_a") == desk.remove("viewer_a") == 403
    assert desk.remove("outsider") == desk.remove("outsider", TENANT_C) == 404
    assert desk.store.pictures(OWNER_B, desk.id) == []
    assert len(desk.get().json()["pictures"]) == 2


def test_an_owner_deletes_them_early_and_the_history_says_so(desk: Kept) -> None:
    desk.act(SEE, click(1, 1))
    assert desk.remove() == 204 and desk.get().json()["pictures"] == []
    assert desk.remove() == 204  # nothing left: nothing more to record
    gone = [e for e in desk.tasks.events(OWNER, desk.id) if e.type is EventType.PICTURES_DELETED]
    assert [(e.actor_id, e.data) for e in gone] == [(OWNER.user_id, {"count": "2"})]
