# ruff: noqa: E501
"""The SDK boundary is typed with the SDK's own types, so mypy rejects what 2.64.0 documents as invalid:
callbacks on a background command (output reaches the code only through ``wait``)."""

import sys
from pathlib import Path

import pytest
from mypy import api

BAD = """
from e2b import Sandbox

def bad(box: Sandbox) -> None:
    box.commands.run("x", background=True, stdin=True, on_stdout=print)
"""
GOOD = """
from e2b import Sandbox

def good(box: Sandbox) -> None:
    handle = box.commands.run("x", background=True, stdin=True)
    handle.wait(on_stdout=print, on_stderr=print)
"""
UNTYPED = """
from pydantic import SecretStr
from app.sandbox.e2b_backend import E2BSdk

E2BSdk(SecretStr("k"))._boxes["x"] = object()
"""


def check(tmp_path: Path, source: str, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("MYPYPATH", str(Path(__file__).resolve().parents[1]))
    snippet = tmp_path / "snippet.py"
    snippet.write_text(source)
    out, _, _ = api.run(
        [
            "--config-file",
            "",
            "--no-incremental",
            "--python-executable",
            sys.executable,
            str(snippet),
        ]
    )
    return out


def test_mypy_rejects_callbacks_on_a_background_run_and_accepts_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "snippet.py:5" in check(
        tmp_path, BAD, monkeypatch
    )  # the exact bug that lost every reply
    assert "error" not in check(tmp_path, GOOD, monkeypatch)


def test_the_backends_box_table_is_typed_so_a_stub_cannot_slip_in_unnoticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "Incompatible types in assignment" in check(tmp_path, UNTYPED, monkeypatch)
