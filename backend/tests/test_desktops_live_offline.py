# ruff: noqa: E501
"""The live two-agent desktop test, offline: the same code over a fake provider with the real driver. No E2B call."""

import base64
import json
import secrets
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from app.sandbox.browser_driver import BrowserDriver, RawPage
from app.sandbox.e2b_backend import CONFIG_PATH, EnvironmentFault, RunResult
from app.sandbox.egress import EgressPolicy
from app.sandbox.live_gate import MARKER, Ledger, require
from tests.fake_browser import FakeBrowserEngine, Spec
from tests.fake_environment import screen_png
from tests.live import test_e2b_desktops_live as live
from tests.test_e2b_wiring import DriverSdk
from tests.test_live_modes import ENV

GATE = require(ENV, sandboxes=3)
SITE = {
    GATE.target_url: Spec(title="Index", text=f"{MARKER} index"),
    f"{GATE.target_url}second.html": Spec(title="Second", text="the second page"),
}


class Engine(FakeBrowserEngine):
    """A browser that has just started shows an empty page, as the real one does."""

    def snapshot(self) -> RawPage:
        return super().snapshot() if self._now else RawPage("about:blank", "", "")


class DesktopSdk(DriverSdk):
    """Every machine has its own screen; ``shared`` plays the fault this test exists for."""

    def __init__(self, shared: bool = False) -> None:
        super().__init__()
        self.site, self.shared = SITE, shared

    def run(self, sandbox_id: str, cmd: str, **kw: Any) -> RunResult:
        if sandbox_id in self.killed:
            raise EnvironmentFault("environment_gone")
        data = kw["stdin_data"]
        if data == '{"ping": true}':
            return RunResult(0, '{"ok": {"ready": true}}', False)
        result = super().run(sandbox_id, cmd, **kw)
        if CONFIG_PATH in cmd and data:
            config = json.loads(data)
            assert config["desktop"] is True
            png = base64.b64decode(screen_png(1024, 768))
            image = base64.b64encode(png + (b"" if self.shared else sandbox_id.encode())).decode()
            self.drivers[sandbox_id] = BrowserDriver(
                key=bytes.fromhex(config["key"]), handle=config["handle"], tenant=UUID(config["tenant"]),
                agent=UUID(config["agent"]), task=UUID(config["task"]), attempt=config["attempt"],
                policy=EgressPolicy(tuple(config["hosts"])), engine=Engine(self.site),
                screen=lambda: {"width": 1024, "height": 768, "image": image},
            )  # fmt: skip
        return result


def run(tmp: Path, sdk: DesktopSdk, limit: int = 3) -> list[str]:
    checks = live.run_desktops(
        GATE, Ledger(tmp / "ledger.json", limit=limit), secrets.token_bytes(32), sdk=sdk,
        resolver=lambda host: ["93.184.216.34"], running=lambda gate, task: [],
        kill=lambda gate, box: None, verify=lambda gate: None, base_env={}, out_dir=tmp,
    )  # fmt: skip
    return [c.name for c in checks if not c.ok]


def test_the_whole_run_passes_with_three_machines_and_saves_the_pictures(tmp_path: Path) -> None:
    sdk = DesktopSdk()
    assert run(tmp_path, sdk) == []
    assert len(sdk.created) == 3 and len(set(sdk.killed)) == 3
    assert {made["timeout"] for made in sdk.created} == {GATE.sandbox_timeout}  # the gate's bound
    assert Ledger(tmp_path / "ledger.json").attempts() == 3
    assert not (tmp_path / "ledger.lock").exists()
    [folder] = tmp_path.glob("nexoro-desktops-live-*")
    assert len(list(folder.glob("*.png"))) == 3 and (folder / "result.json").exists()


def test_a_shared_screen_fails_the_run(tmp_path: Path) -> None:
    assert run(tmp_path, DesktopSdk(shared=True)) == [
        "every picture shows a whole screen, and no two are the same"
    ]


def test_a_ledger_without_room_starts_no_machine(tmp_path: Path) -> None:
    sdk = DesktopSdk()
    with pytest.raises(pytest.fail.Exception, match="live_attempts_insufficient"):
        run(tmp_path, sdk, limit=2)
    assert sdk.created == []


def test_an_action_that_fails_leaves_no_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "MEET_SECONDS", 1)
    sdk = DesktopSdk()
    sdk.act_fault = "environment_timeout"
    assert "all three tasks completed" in run(tmp_path, sdk)
    assert len(sdk.created) == 2 and len(set(sdk.killed)) == 2
    assert not (tmp_path / "ledger.lock").exists()
