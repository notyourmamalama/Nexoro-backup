"""The live run of S7-T05, offline: the same code over a fake provider with the real driver. The
approval and the look go through the real local HTTP server. No call to E2B."""

import json
import secrets
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.sandbox.browser_driver import RequestGate
from app.sandbox.e2b_backend import EnvironmentFault
from app.sandbox.live_gate import Ledger
from app.tasks.evidence import InMemoryEvidence
from tests import test_screen_review_live_offline as desktop
from tests.live import test_e2b_evidence_live as live
from tests.test_browser_environment import Rig
from tests.test_live_modes import ENV


class Engine(desktop.Engine):
    def click_at(self, x: int, y: int, gate: RequestGate) -> None:
        if 8 <= x <= 73 and 115 <= y <= 131:  # "Next page" on ``live.PICTURE``, measured
            self._now = desktop.SECOND


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop, "Engine", Engine)
    monkeypatch.setattr(desktop, "INDEX_PNG", live.PICTURE.read_bytes())
    monkeypatch.setattr(live, "LOOK_SECONDS", 2)


def look(rig: Rig, task: str) -> None:
    """What the task page does on "Show pictures"."""
    headers = {"Authorization": f"Bearer {rig.env.w.tokens['owner_a']}", "Origin": live.WEB}
    with httpx.Client(headers=headers, timeout=10) as page:
        for picture in page.get(f"{task}/pictures").json()["pictures"]:
            assert page.get(f"{task}/pictures/{picture['id']}").content.startswith(b"\x89PNG")


def run(tmp: Path, sdk: Any, *, limit: int = 1, **kw: Any) -> set[str]:
    checks = live.run_evidence(
        desktop.GATE, Ledger(tmp / "ledger.json", limit=limit), secrets.token_bytes(32), port=0,
        **{"approve": desktop.decide("approve"), "look": look, **kw}, sdk=sdk,
        resolver=lambda host: ["93.184.216.34"], running=lambda gate, task: [],
        kill=lambda gate, box: None, verify=lambda gate: None, base_env={}, out_dir=tmp,
    )  # fmt: skip
    return {c.name for c in checks if not c.ok}


def test_the_whole_run_passes_with_one_machine(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sdk = desktop.DesktopSdk()
    assert run(tmp_path, sdk) == set()
    assert len(sdk.created) == 1 and set(sdk.killed) == set(sdk.drivers)
    assert Ledger(tmp_path / "ledger.json").attempts() == 1
    assert not (tmp_path / "ledger.lock").exists()
    [folder] = tmp_path.glob("nexoro-evidence-live-*")
    assert (folder / "1-asked.png").read_bytes() == desktop.INDEX_PNG
    assert (folder / "2-after.png").read_bytes() == desktop.SECOND_PNG
    assert (folder / "3-seen.png").read_bytes() == desktop.SECOND_PNG
    kept = (folder / "result.json").read_text(encoding="utf-8")
    assert len(json.loads(kept)["checks"]) == 10
    assert ENV["NEXORO_E2B_API_KEY"] not in kept + capsys.readouterr().out


def test_a_page_nobody_opens_fails_the_run(tmp_path: Path) -> None:
    failed = run(tmp_path, desktop.DesktopSdk(), look=live.nobody)
    assert failed == {"the owner's page loaded every picture"}


def test_pictures_that_are_not_kept_fail_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(InMemoryEvidence, "see", lambda *_: False)
    sdk = desktop.DesktopSdk()
    failed = run(tmp_path, sdk)
    assert "three key moments are kept: the question, after the click, the last look" in failed
    assert set(sdk.killed) == set(sdk.drivers) and len(sdk.created) == 1


def test_a_rejected_or_unanswered_click_never_runs_and_the_machine_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "LAST_SECONDS", desktop.GATE.sandbox_timeout - 2)
    for n, answer in enumerate((desktop.decide("reject"), live.nobody)):
        sdk, tmp = desktop.DesktopSdk(), tmp_path / str(n)
        tmp.mkdir()
        failed = run(tmp, sdk, approve=answer)
        assert any(name.startswith("the task waited for the owner") for name in failed)
        [folder] = tmp.glob("nexoro-evidence-live-*")
        checks = json.loads((folder / "result.json").read_text(encoding="utf-8"))["checks"]
        assert checks[0]["detail"].endswith("[]")
        assert set(sdk.killed) == set(sdk.drivers) and not (tmp / "ledger.lock").exists()


def test_a_first_step_that_fails_says_which_one_and_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live on 2027-01-01 the page never opened, and nothing was kept that said why."""

    def slow(*_: Any) -> None:
        raise EnvironmentFault("environment_timeout")

    monkeypatch.setattr(live.E2BBackend, "execute", slow)
    sdk = desktop.DesktopSdk()
    assert run(tmp_path, sdk)
    [folder] = tmp_path.glob("nexoro-evidence-live-*")
    steps = json.loads((folder / "result.json").read_text(encoding="utf-8"))["machine_steps"]
    assert [(s["step"], s["went"]) for s in steps] == [
        ("start", "ok"),
        ("browser.navigate", "environment_timeout"),
    ]
    assert set(sdk.killed) == set(sdk.drivers)


def test_a_used_up_ledger_starts_no_machine(tmp_path: Path) -> None:
    sdk = desktop.DesktopSdk()
    with pytest.raises(pytest.fail.Exception, match="live_attempts_insufficient"):
        run(tmp_path, sdk, limit=0)
    assert sdk.created == []
