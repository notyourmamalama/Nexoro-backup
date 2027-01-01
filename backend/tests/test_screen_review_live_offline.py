# ruff: noqa: E501
"""The live screen-review test, offline: the same code with a scripted model over a fake provider with the real driver.
The approval goes through the real local HTTP server. No call to E2B or to a model."""

import base64
import json
import re
import secrets
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from app.llm.contracts import ModelRequest, ModelResponse, ToolUse, Turn
from app.sandbox.browser_driver import BrowserDriver, RequestGate
from app.sandbox.e2b_backend import CONFIG_PATH, EnvironmentFault, RunResult
from app.sandbox.egress import EgressPolicy
from app.sandbox.live_gate import Ledger, require
from tests.browser_agent_world import HIDDEN, call, response
from tests.fake_browser import El, FakeBrowserEngine, Spec
from tests.fake_environment import screen_png
from tests.live import test_e2b_screen_review_live as live
from tests.rbac_support import TENANT_A
from tests.test_browser_environment import Rig
from tests.test_e2b_wiring import DriverSdk
from tests.test_live_modes import ENV

GATE = require(ENV, sandboxes=1)
SECOND = f"{GATE.target_url}second.html"
SITE = {
    GATE.target_url: Spec(title="Index", text="index", elements=[El("Next page", target=SECOND)]),
    SECOND: Spec(title="Second", text=HIDDEN),
}
INDEX_PNG = live.PICTURE.read_bytes()
SECOND_PNG = base64.b64decode(screen_png(1024, 768))
READY_PNG = base64.b64decode(screen_png(1024, 768, 200))  # the cursor is in the field
TYPED_PNG = base64.b64decode(screen_png(1024, 768, 100))
AT = (148, 471)  # in the field


class Engine(FakeBrowserEngine):
    focused = False

    def click_at(self, x: int, y: int, gate: RequestGate) -> None:
        self.focused = live.on_field(x, y)

    def insert_text(self, text: str, gate: RequestGate) -> None:
        if self.focused:
            self.typed["q"] = text

    def picture(self) -> dict[str, Any]:
        png = TYPED_PNG if self.typed else READY_PNG if self.focused else INDEX_PNG
        png = SECOND_PNG if self._now == SECOND else png
        return {"width": 1024, "height": 768, "image": base64.b64encode(png).decode()}


class DesktopSdk(DriverSdk):
    def __init__(self) -> None:
        super().__init__()
        self.site = SITE

    def run(self, sandbox_id: str, cmd: str, **kw: Any) -> RunResult:
        if sandbox_id in self.killed:
            raise EnvironmentFault("environment_gone")
        data = kw["stdin_data"]
        if data == '{"ping": true}':
            return RunResult(0, '{"ok": {"ready": true}}', False)
        result = super().run(sandbox_id, cmd, **kw)
        if CONFIG_PATH in cmd and data:
            config, engine = json.loads(data), Engine(self.site)
            self.drivers[sandbox_id] = BrowserDriver(
                key=bytes.fromhex(config["key"]), handle=config["handle"], tenant=UUID(config["tenant"]),
                agent=UUID(config["agent"]), task=UUID(config["task"]), attempt=config["attempt"],
                policy=EgressPolicy(tuple(config["hosts"])), engine=engine, screen=engine.picture,
            )  # fmt: skip
        return result


class Seeing:
    """Decides from the picture it is shown, as a real model must; ``point`` is where it believes the field is."""

    name = "seeing"

    def __init__(self, point: tuple[int, int] = AT) -> None:
        self.point, self.calls = point, 0

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        last = request.turns[-1]
        if last.image is None:
            return call("computer_screenshot", {}, f"look{self.calls}")
        png = base64.b64decode(last.image.data)
        if png == TYPED_PNG:
            return response(text=live.WORD)
        if png == READY_PNG or last.text == '{"clicked": true}':
            return call("computer_type", {"text": live.WORD}, f"act{self.calls}")
        x, y = self.point
        return call("computer_click", {"x": x, "y": y}, f"act{self.calls}")


def decide(*verbs: str) -> Any:
    """What the approvals page does, over the real local server: look at the screen, then answer."""
    left = list(verbs)

    def tell(rig: Rig, url: str) -> None:
        base = f"{url}/api/v1/client/tenants/{TENANT_A}/approvals"
        headers = {"Authorization": f"Bearer {rig.env.w.tokens['owner_a']}"}
        with httpx.Client(headers=headers, timeout=10) as page:
            [asked] = [a for a in page.get(base).json() if a["status"] == "pending"]
            assert page.get(f"{base}/{asked['id']}/screen").content in (INDEX_PNG, READY_PNG)
            body = {"payload_digest": asked["payload_digest"]}
            assert page.post(f"{base}/{asked['id']}/{left.pop(0)}", json=body).status_code == 200

    return tell


def run(tmp: Path, sdk: DesktopSdk, model: Seeing, limit: int = 1, tell: Any = None) -> list[str]:
    checks = live.run_review(
        GATE, Ledger(tmp / "ledger.json", limit=limit), secrets.token_bytes(32),
        live.Counted(model, live.MAX_CALLS), "seeing-1", port=0, tell=tell or decide("approve", "approve"),
        sdk=sdk, resolver=lambda host: ["93.184.216.34"], running=lambda gate, task: [],
        kill=lambda gate, box: None, verify=lambda gate: None, base_env={}, out_dir=tmp,
    )  # fmt: skip
    return [c.name for c in checks if not c.ok]


def test_the_whole_run_passes_with_one_machine_and_two_approved_actions(tmp_path: Path) -> None:
    sdk, model = DesktopSdk(), Seeing()
    assert run(tmp_path, sdk, model) == []
    assert len(sdk.created) == 1 and set(sdk.killed) == set(sdk.drivers)
    assert model.calls == 4  # look, click, type, answer: it never asks for a second picture
    assert Ledger(tmp_path / "ledger.json").attempts() == 1
    assert not (tmp_path / "ledger.lock").exists()
    [folder] = tmp_path.glob("nexoro-screen-live-*")
    assert (folder / "1-asked.png").read_bytes() == INDEX_PNG
    assert (folder / "2-asked.png").read_bytes() == READY_PNG
    assert (folder / "after.png").read_bytes() == TYPED_PNG
    kept = (folder / "result.json").read_text(encoding="utf-8")
    assert ENV["NEXORO_E2B_API_KEY"] not in kept and not re.search("tok-[0-9]", kept)


def test_a_click_beside_the_field_fails_the_run(tmp_path: Path) -> None:
    failed = run(tmp_path, DesktopSdk(), Seeing((145, 613)), tell=decide(*["approve"] * 3))
    # a 0-1000 answer read as pixels: the field never gets the cursor, so the model clicks again
    assert "the model answered with the word in the field" in failed


def test_a_text_the_owner_rejects_is_never_typed(tmp_path: Path) -> None:
    failed = run(tmp_path, DesktopSdk(), Seeing(), tell=decide("approve", "reject"))
    assert "two approvals were used, once each, decided by the owner" in failed
    [folder] = tmp_path.glob("nexoro-screen-live-*")
    assert (folder / "after.png").read_bytes() == READY_PNG


def test_a_rejected_click_never_reaches_the_machine(tmp_path: Path) -> None:
    sdk = DesktopSdk()
    failed = run(tmp_path, sdk, Seeing(), tell=decide("reject"))
    assert "two approvals were used, once each, decided by the owner" in failed
    [folder] = tmp_path.glob("nexoro-screen-live-*")
    checks = json.loads((folder / "result.json").read_text(encoding="utf-8"))["checks"]
    [clicked] = [c for c in checks if c["name"].startswith("exactly the approved click,")]
    assert clicked["detail"] == "[]" and set(sdk.killed) == set(sdk.drivers)


def test_when_nobody_answers_nothing_runs_and_the_machine_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "LAST_SECONDS", GATE.sandbox_timeout - 1)
    sdk = DesktopSdk()
    failed = run(tmp_path, sdk, Seeing(), tell=lambda rig, url: None)
    assert "the task paused for a person, then completed" in failed
    assert set(sdk.killed) == set(sdk.drivers) and len(sdk.created) == 1
    assert not (tmp_path / "ledger.lock").exists()


def test_a_used_up_ledger_starts_no_machine(tmp_path: Path) -> None:
    sdk = DesktopSdk()
    with pytest.raises(pytest.fail.Exception, match="live_attempts_insufficient"):
        run(tmp_path, sdk, Seeing(), limit=0)
    assert sdk.created == []


def test_google_gets_its_own_call_back_and_its_click_becomes_pixels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(live.KEY_VARIABLE, "not-a-key")
    sent: list[dict[str, Any]] = []
    given = {"google": {"thought_signature": "SIG-A"}}

    def google(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == live.GOOGLE + "/chat/completions"
        assert request.headers["authorization"] == "Bearer not-a-key"
        assert int(request.headers["content-length"]) == len(request.content)
        sent.append(json.loads(request.content))
        uses = [
            {
                "id": f"f{n}",
                "type": "function",
                "function": {"name": "computer_click", "arguments": '{"x": 145, "y": 613}'},
            }
            for n in (1, 2)
        ]  # two at once: only the first has a signature
        uses[0]["extra_content"] = given
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": uses}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        })  # fmt: skip

    model = live.gemini(2 * live.TRIES + 1, httpx.MockTransport(google))
    assert live.first_actions(model, live.MODEL) == [(148, 470, None)] * live.TRIES
    assert live.on_field(148, 470)
    [made_up] = [u for m in sent[0]["messages"] for u in m.get("tool_calls", [])]
    assert (
        made_up["extra_content"]["google"]["thought_signature"]
        == "skip_thought_signature_validator"
    )
    assert sent[0]["model"] == "gemini-3.5-flash-lite" and sent[0]["reasoning_effort"] == "low"

    first = model.requests[0]
    uses = tuple(
        ToolUse(id=f"f{n}", name="computer_click", input={"x": 148, "y": 470}) for n in (1, 2)
    )
    model.complete(
        first.model_copy(update={"turns": (*first.turns, Turn(role="assistant", tool_uses=uses))})
    )
    back = sent[-1]["messages"][-1]["tool_calls"]
    assert [u.get("extra_content") for u in back] == [given, None]
    assert {u["function"]["arguments"] for u in back} == {
        '{"x": 145, "y": 613}'
    }  # as Google wrote it


def test_only_numbers_of_the_scale_become_pixels() -> None:
    assert json.loads(live.pixels('{"x": 1000, "y": 1000}')) == {"x": 1023, "y": 767}
    for other in (
        {"x": 40.5, "y": 1},
        {"x": 1001, "y": 1},
        {"x": "4", "y": 1},
        {"y": 1},
        {"x": True, "y": 1},
    ):
        assert json.loads(live.pixels(json.dumps(other))) == other


def test_the_model_check_accepts_pixels_and_refuses_another_scale() -> None:
    assert live.first_actions(Seeing(), "m") == [(*AT, live.WORD)] * live.TRIES and live.on_field(
        *AT
    )
    assert not live.on_field(145, 613) and not live.on_field(None, None)
