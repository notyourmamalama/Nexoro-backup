"""The live run of the execution controls, offline: the same code over a fake provider with the real
driver and the worker's real watcher. No call to E2B."""

import json
import secrets
import time
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from app.sandbox.live_gate import Ledger
from tests import test_screen_review_live_offline as desktop
from tests.live import test_e2b_controls_live as live
from tests.test_live_modes import ENV


class Slow(desktop.DesktopSdk):
    """A real machine is not there at once; the session's time starts when it is."""

    def create(self, **kw: Any) -> str:
        time.sleep(3)
        return super().create(**kw)


def run(tmp: Path, sdk: Any, *, limit: int = 3) -> list[str]:
    def running(_gate: Any, task: UUID) -> list[str]:
        """The provider's own list."""
        made = zip(sdk.drivers, sdk.created, strict=True)  # one after the other, so in step
        return [h for h, m in made if h not in sdk.killed and m["metadata"]["task"] == str(task)]

    checks = live.run_controls(
        desktop.GATE, Ledger(tmp / "ledger.json", limit=limit), secrets.token_bytes(32),
        limit_seconds=5.0, sdk=sdk, resolver=lambda host: ["93.184.216.34"], running=running,
        kill=lambda gate, box: sdk.killed.append(box), verify=lambda gate: None,
        base_env={}, out_dir=tmp,
    )  # fmt: skip
    return [c.name for c in checks if not c.ok]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.worker.WATCH_SECONDS", 0.5)
    monkeypatch.setattr(
        live, "SOON", 2.5
    )  # less than a slow start: counting from the wrong moment fails


def test_the_whole_run_passes_with_three_machines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sdk = Slow()
    assert run(tmp_path, sdk) == []
    assert len(sdk.created) == 3 and set(sdk.killed) == set(sdk.drivers)
    assert {made["timeout"] for made in sdk.created} == {desktop.GATE.sandbox_timeout}
    assert Ledger(tmp_path / "ledger.json").attempts() == 3
    assert not (tmp_path / "ledger.lock").exists()
    [folder] = tmp_path.glob("nexoro-controls-live-*")
    kept = (folder / "result.json").read_text(encoding="utf-8")
    assert len(json.loads(kept)["cases"]) == 3
    assert ENV["NEXORO_E2B_API_KEY"] not in kept + capsys.readouterr().out


def test_without_the_watcher_the_run_fails_and_every_machine_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.worker.WATCH_SECONDS", 3600)
    monkeypatch.setattr(live, "GIVE_UP", 2.0)
    sdk = desktop.DesktopSdk()
    failed = run(tmp_path, sdk)
    assert {name.split(":")[0] for name in failed} >= {"Stop", "Emergency stop", "Time limit"}
    assert len(sdk.created) == 3 and set(sdk.killed) == set(sdk.drivers)


def test_a_ledger_without_room_starts_no_machine(tmp_path: Path) -> None:
    sdk = desktop.DesktopSdk()
    with pytest.raises(pytest.fail.Exception, match="live_attempts_insufficient"):
        run(tmp_path, sdk, limit=2)
    assert sdk.created == []
