# ruff: noqa: E501
"""The live screen-watching test, offline: the same code over a fake provider with the real driver. No call to E2B."""

import json
import secrets
from pathlib import Path
from typing import Any

import pytest

from app.sandbox import service as sandbox_service
from app.sandbox.driver_runtime.config import SCREEN_HEIGHT, SCREEN_WIDTH
from app.sandbox.e2b_backend import EnvironmentFault, RunResult
from app.sandbox.live_gate import MARKER, Ledger
from tests.browser_agent_world import HIDDEN
from tests.fake_browser import El, Spec
from tests.live import test_e2b_live_screen_live as live
from tests.rbac_support import TENANT_A
from tests.test_live_modes import ENV
from tests.test_screen_review_live_offline import GATE, SECOND, DesktopSdk

assert (SCREEN_WIDTH, SCREEN_HEIGHT) == (1024, 768)  # the scripted pictures have this size


class Sdk(DesktopSdk):
    def __init__(self) -> None:
        super().__init__()
        self.site = {
            GATE.target_url: Spec(title="Index", text=MARKER, elements=[El("Next page", target=SECOND)]),
            SECOND: Spec(title="Second", text=HIDDEN),
        }  # fmt: skip


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "EVERY", 0.6)
    monkeypatch.setattr(sandbox_service, "GLIMPSE_SECONDS", 0.4)


def run(tmp: Path, sdk: Any, limit: int = 1) -> list[str]:
    checks = live.run_watch(
        GATE, Ledger(tmp / "ledger.json", limit=limit), secrets.token_bytes(32),
        sdk=sdk, resolver=lambda host: ["93.184.216.34"], running=lambda gate, task: [],
        kill=lambda gate, box: None, verify=lambda gate: None, base_env={}, out_dir=tmp,
    )  # fmt: skip
    return [c.name for c in checks if not c.ok]


def test_the_whole_run_passes_with_one_machine(tmp_path: Path) -> None:
    sdk = Sdk()
    assert run(tmp_path, sdk) == []
    assert len(sdk.created) == 1 and set(sdk.killed) == set(sdk.drivers)
    assert Ledger(tmp_path / "ledger.json").attempts() == 1
    assert not (tmp_path / "ledger.lock").exists()
    [folder] = tmp_path.glob("nexoro-watch-live-*")
    first, second = (
        (folder / name).read_bytes() for name in ("1-first-page.png", "2-second-page.png")
    )
    assert first != second
    kept = (folder / "result.json").read_text(encoding="utf-8")
    assert ENV["NEXORO_E2B_API_KEY"] not in kept
    assert len(json.loads(kept)["seconds_per_picture"]) == 2 * live.PICTURES


def test_a_screen_that_cannot_be_shown_fails_the_run_and_the_machine_goes(tmp_path: Path) -> None:
    class Blind(Sdk):
        def run(self, sandbox_id: str, cmd: str, **kw: Any) -> RunResult:
            if "computer.screenshot" in (kw["stdin_data"] or ""):
                raise EnvironmentFault("environment_failed")
            return super().run(sandbox_id, cmd, **kw)

    sdk = Blind()
    with pytest.raises(AssertionError, match="screen_unavailable"):
        run(tmp_path, sdk)
    assert len(sdk.created) == 1 and set(sdk.killed) == set(sdk.drivers)
    assert not (tmp_path / "ledger.lock").exists()


def test_a_leak_to_another_client_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = live.Watchers.ask

    def leaky(self: Any, user: str | None, tenant: Any = TENANT_A) -> Any:
        return ask(self, "owner_a" if user == "outsider" else user)

    monkeypatch.setattr(live.Watchers, "ask", leaky)
    failed = run(tmp_path, Sdk())
    assert any(name.startswith("another client, a reader") for name in failed)


def test_a_used_up_ledger_starts_no_machine(tmp_path: Path) -> None:
    sdk = Sdk()
    with pytest.raises(pytest.fail.Exception, match="live_attempts_insufficient"):
        run(tmp_path, sdk, limit=0)
    assert sdk.created == []
