"""The live-run helper must never decide an approval or move a mailbox on its own."""

from pathlib import Path
from typing import Any

import pytest

from tools import s6_t07_live_setup as helper


class Owner:
    token = "t"
    skill: tuple[str, int] | None = None

    def __init__(self, gmail: int = 1) -> None:
        self.gmail, self.decided, self.set_up = gmail, [], []

    def connections(self) -> list[dict[str, Any]]:
        return [
            {"id": f"c{i}", "connector_id": "gmail", "status": "active"} for i in range(self.gmail)
        ]

    def setup(self, connection: str) -> None:
        self.set_up.append(connection)
        self.skill = ("s1", 1)

    def decide(self, item: Any, how: str) -> int:
        self.decided.append(how)
        return 409


def test_only_a_used_approval_is_ever_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    owner = Owner()
    for answer in ((200, {"consumed_at": None}), (404, {})):
        monkeypatch.setattr(helper, "call", lambda *a, answer=answer, **k: answer)
        with pytest.raises(helper.RefusedError):
            helper.repeat_check(owner, "a1")
    assert owner.decided == []
    monkeypatch.setattr(helper, "call", lambda *a, **k: (200, {"consumed_at": "2026-12-05"}))
    helper.repeat_check(owner, "a1")
    assert owner.decided == ["approve"]


def test_setup_runs_once_and_needs_exactly_one_gmail_account(tmp_path: Path) -> None:
    for count in (0, 2):
        with pytest.raises(helper.RefusedError):
            helper.setup(Owner(count), tmp_path, False)
    owner = Owner()
    helper.setup(owner, tmp_path, False)
    with pytest.raises(helper.RefusedError):
        helper.setup(owner, tmp_path, False)
    assert owner.set_up == ["c0"]
    helper.setup(owner, tmp_path, True)
    assert owner.set_up == ["c0", "c0"]
    (tmp_path / "send-claimed").touch()
    with pytest.raises(helper.RefusedError, match="already used"):
        helper.ask(owner, tmp_path, "send")
