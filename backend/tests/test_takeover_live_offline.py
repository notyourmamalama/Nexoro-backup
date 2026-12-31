"""The live takeover run, offline: the same code over a fake provider with the real driver. The
owner is a script that uses the real local API. No call to E2B, no web app."""

import contextlib
import json
import secrets
import socket
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.sandbox.browser_driver import RequestGate
from app.sandbox.live_gate import Ledger
from tests import test_screen_review_live_offline as desktop
from tests.live import test_e2b_takeover_live as live
from tests.rbac_support import TENANT_A
from tests.test_live_modes import ENV

TYPED = "a private word 5521"
ALL: tuple[dict[str, Any], ...] = (
    {"do": "click", "x": 5, "y": 6},
    {"do": "type", "text": TYPED},
    {"do": "key", "key": "Enter"},
    {"do": "scroll", "direction": "down"},
)


class Engine(desktop.Engine):
    def insert_text(self, text: str, gate: RequestGate) -> None:
        self.typed["e"] = text

    def press(self, key: str, gate: RequestGate) -> None:
        self._load(desktop.SECOND, gate)

    def scroll(self, pixels: int, gate: RequestGate) -> None:
        return None


@pytest.fixture(autouse=True)
def engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop, "Engine", Engine)


def run(tmp: Path, sdk: Any, *actions: dict[str, Any], limit: int = 1) -> list[str]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    @contextlib.contextmanager
    def owner(token: str) -> Iterator[Callable[[], None]]:
        base = f"http://127.0.0.1:{port}/api/v1/client/tenants/{TENANT_A}/tasks"
        web = httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=20)

        def until(what: Callable[[], bool]) -> None:
            for _ in range(200):
                if what():
                    return
                time.sleep(0.05)

        def use() -> None:
            task = f"{base}/{web.get(base).json()[0]['id']}"
            until(lambda: web.post(f"{task}/pause").status_code == 202)
            until(lambda: web.post(f"{task}/control").status_code == 200)
            time.sleep(0.6)  # the others are refused meanwhile
            for action in actions:
                assert web.post(f"{task}/control/action", json=action).status_code == 200
            web.post(f"{task}/resume")

        person = threading.Thread(target=use, daemon=True)
        yield person.start
        person.join(20)

    checks = live.run_takeover(
        desktop.GATE, Ledger(tmp / "ledger.json", limit=limit), secrets.token_bytes(32),
        serve=owner, ports=(port,), sdk=sdk, resolver=lambda host: ["93.184.216.34"],
        running=lambda gate, task: [], kill=lambda gate, box: None, verify=lambda gate: None,
        base_env={}, out_dir=tmp,
    )  # fmt: skip
    return [c.name for c in checks if not c.ok]


def test_the_whole_run_passes_with_one_machine(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sdk = desktop.DesktopSdk()
    assert run(tmp_path, sdk, *ALL) == []
    assert len(sdk.created) == 1 and set(sdk.killed) == set(sdk.drivers)
    assert not (tmp_path / "ledger.lock").exists()
    [folder] = tmp_path.glob("nexoro-takeover-live-*")
    kept = (folder / "result.json").read_text(encoding="utf-8")
    assert len(json.loads(kept)["seconds_per_action"]) == 4
    said = kept + capsys.readouterr().out
    assert TYPED not in said and ENV["NEXORO_E2B_API_KEY"] not in said


def test_a_person_who_does_nothing_fails_the_run_and_the_machine_goes(tmp_path: Path) -> None:
    sdk = desktop.DesktopSdk()
    failed = run(tmp_path, sdk)
    assert any(name.startswith("a click, a text") for name in failed)
    assert len(sdk.created) == 1 and set(sdk.killed) == set(sdk.drivers)


def test_a_used_up_ledger_or_a_busy_port_starts_no_machine(tmp_path: Path) -> None:
    sdk = desktop.DesktopSdk()
    with pytest.raises(pytest.fail.Exception, match="live_attempts_insufficient"):
        run(tmp_path, sdk, limit=0)
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        with pytest.raises(pytest.fail.Exception, match="is in use"):
            live.free(busy.getsockname()[1])
    assert sdk.created == []
