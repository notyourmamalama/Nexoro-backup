# ruff: noqa: E501
"""The template build's evidence and its single-attempt guarantee (offline: the SDK call is a fake)."""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import e2b
import pytest

from app.sandbox import live_gate, template
from app.sandbox.driver_runtime import smoke

KEY = "e2b_live_key_value_123"
ENV = {
    "NEXORO_E2B_API_KEY": KEY,
    "NEXORO_E2B_TEMPLATE": "nexoro-browser",
    "NEXORO_LIVE_E2B_APPROVED": "yes",
    "NEXORO_LIVE_DEPS_APPROVED": "yes",
    "NEXORO_LIVE_CAP_SET_BY_OWNER": "yes",
    "NEXORO_LIVE_TARGET_OWNER_CONFIRMED": "yes",
    "NEXORO_LIVE_SPEND_CAP_USD": "5",
    "NEXORO_LIVE_MAX_PROVISIONS": "4",
    "NEXORO_LIVE_SANDBOX_TIMEOUT": "300",
    "NEXORO_LIVE_TARGET_URL": "https://nexoro-synthetic-test.vercel.app/",
    "NEXORO_LIVE_BUILD_APPROVED": "yes",
    "NEXORO_LIVE_BUILD_ALLOWANCE_USD": "1",
}


class Calls:
    def __init__(self) -> None:
        self.builds: list[dict[str, Any]] = []
        self.logs = ["Build started", "[3] pip install ...", "Build finished"]
        self.fail: Exception | None = None


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    seen = Calls()
    monkeypatch.setattr(live_gate, "verify_target", lambda gate: None)

    def fake_build(definition: Any, name: str, **kw: Any) -> Any:
        seen.builds.append({"name": name, **kw})
        for message in seen.logs:
            if kw["on_build_logs"]:
                kw["on_build_logs"](
                    SimpleNamespace(
                        timestamp=datetime.now(UTC), level="info", message=message + f" {KEY}"
                    )
                )
        if seen.fail:
            raise seen.fail
        return SimpleNamespace(template_id="tpl-1", build_id="build-1")

    monkeypatch.setattr(e2b.Template, "build", staticmethod(fake_build))
    return seen


def rows(directory: Path) -> list[dict[str, Any]]:
    (file,) = list(directory.glob("build-*.jsonl"))
    return [json.loads(line) for line in file.read_text().splitlines()]


def test_a_build_leaves_ordered_redacted_evidence_with_its_ids_and_runs_exactly_once(
    tmp_path: Path, calls: Calls
) -> None:
    info = template.build(
        "nexoro-browser", environ=ENV, workdir=tmp_path / "w", evidence_dir=tmp_path / "ev"
    )
    assert (info.template_id, info.build_id) == ("tpl-1", "build-1")
    assert len(calls.builds) == 1  # one submission, no retry
    written = rows(tmp_path / "ev")
    assert [r["event"] for r in written] == ["submitted", "log", "log", "log", "finished"]
    assert written[0]["name"] == "nexoro-browser" and written[0]["memory_mb"] == template.MEMORY_MB
    assert [r["message"].split(" ")[0] for r in written[1:4]] == ["Build", "[3]", "Build"]
    assert written[-1]["template_id"] == "tpl-1" and written[-1]["build_id"] == "build-1"
    assert all("at" in r for r in written) and all("time" in r for r in written[1:4])  # timestamps
    assert KEY not in json.dumps(written) and "[redacted]" in written[1]["message"]


def test_a_failed_build_is_recorded_and_is_not_retried(tmp_path: Path, calls: Calls) -> None:
    calls.fail = e2b.BuildException("failed to run command: exit status 1")
    with pytest.raises(e2b.BuildException):
        template.build(
            "nexoro-browser", environ=ENV, workdir=tmp_path / "w", evidence_dir=tmp_path / "ev"
        )
    assert len(calls.builds) == 1  # the failure did not trigger a second build
    last = rows(tmp_path / "ev")[-1]
    assert (
        last["event"] == "failed"
        and last["error_type"] == "BuildException"
        and "exit status 1" in last["message"]
    )


def test_without_an_evidence_directory_the_build_is_unchanged(tmp_path: Path, calls: Calls) -> None:
    template.build("nexoro-browser", environ=ENV, workdir=tmp_path / "w")
    assert calls.builds[0]["on_build_logs"] is None and not (tmp_path / "ev").exists()


def test_the_gate_still_refuses_before_any_evidence_or_sdk_call(
    tmp_path: Path, calls: Calls
) -> None:
    with pytest.raises(live_gate.LiveGateError, match="live_build_not_approved"):
        template.build(
            "n",
            environ={**ENV, "NEXORO_LIVE_BUILD_APPROVED": ""},
            workdir=tmp_path,
            evidence_dir=tmp_path / "ev",
        )
    assert calls.builds == [] and not (tmp_path / "ev").exists()


def test_evidence_files_are_new_every_time_and_a_write_failure_never_fails_the_build(
    tmp_path: Path,
) -> None:
    first = template.BuildEvidence(tmp_path)
    second = template.BuildEvidence(tmp_path)
    assert first.path != second.path  # nothing is ever overwritten
    with pytest.raises(FileExistsError):
        open(first.path, "x")  # noqa: SIM115 - the same refusal the writer itself relies on
    first.close()
    first.write(event="after_close")  # a closed or failing file is swallowed, not raised
    second.close()


def test_the_stall_handler_records_the_abandonment_and_leaves_the_build_to_template_diag(
    tmp_path: Path,
) -> None:
    ev = template.BuildEvidence(tmp_path)
    ev.write(event="submitted")
    ev.close()
    exits: list[int] = []
    said: list[str] = []
    template.stall_handler(tmp_path, exits.append, said.append)()
    assert exits == [3] and "template_diag" in said[0]
    assert rows(tmp_path)[-1]["event"] == "stalled"
    assert template.BUILD_DEADLINE_SECONDS == 1800  # bounded: 20x the previous build time


def test_the_smoke_watchdog_ends_a_hang_with_a_named_step(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    codes: list[int] = []
    monkeypatch.setattr(os, "_exit", codes.append)
    smoke._die()
    assert codes == [2] and "step=watchdog" in capsys.readouterr().err
    assert smoke.HANG_SECONDS > 100  # longer than every bounded step of the test itself


def test_the_evidence_redacts_a_secret_even_if_it_has_quotes_and_newlines(tmp_path: Path) -> None:
    """Seen live: json.dumps escapes such a secret, so replacing it in the encoded line never matched."""
    secret = 'line one\nline "two"'
    evidence = template.BuildEvidence(tmp_path, (secret,))
    evidence.write(
        event="failed", message=f"Invalid header value '{secret}'", nested={"again": [secret]}
    )
    evidence.close()
    (file,) = list(tmp_path.glob("build-*.jsonl"))
    text = file.read_text()
    assert "line one" not in text and "two" not in text and text.count("[redacted]") == 2


def test_the_failure_summary_is_one_bounded_line_without_the_key() -> None:
    key = "e2b_" + "ab12" * 8
    summary = template.failure_summary(
        RuntimeError(f"Invalid header value '{key}' " + "x" * 1000), key
    )
    assert (
        key not in summary
        and "[redacted]" in summary
        and summary.startswith("RuntimeError: ")
        and len(summary) < 330
    )


def run_module(module: str, key: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NEXORO_", "E2B_"))}
    env["NEXORO_E2B_API_KEY"] = key
    return subprocess.run(  # noqa: S603 - our own interpreter and module
        [sys.executable, "-m", module, "nexoro-browser"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )  # noqa: S603 - our own interpreter and module


@pytest.mark.parametrize("module", ["app.sandbox.template", "app.sandbox.template_diag"])
def test_a_malformed_key_is_refused_by_the_entry_points_with_no_traceback_and_no_echo(
    module: str,
) -> None:
    marker = "SECRETMARKER"
    done = run_module(module, f"$env:NEXORO_E2B_API_KEY = (Get-Clipboard -Raw)\n{marker}")
    output = done.stdout + done.stderr
    assert done.returncode == 2 and "refused" in output and "Traceback" not in output
    assert marker not in output and "Get-Clipboard" not in output
