# ruff: noqa: E501
"""Diagnostics of the live E2B validation, offline: stderr and exit codes survive, every outcome is a record,
failures and aborts are recorded as FAIL, evidence is gathered read-only, and no secret reaches a row."""

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import e2b
import pytest
from pydantic import SecretStr

from app.sandbox.e2b_backend import ACT_COMMAND, E2BSdk, EnvironmentFault, RunResult
from tests.live import test_e2b_browser_live as live

API_KEY = "e2b_live_key_value_123"
DERIVED = "ab" * 32


def results(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> live.Results:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    r = live.Results()
    r.secrets += [API_KEY, DERIVED]
    return r


def box_with(run: Any) -> Any:
    return SimpleNamespace(handle="sbx", backend=SimpleNamespace(_sdk=SimpleNamespace(run=run)))


def on_disk(tmp_path: Path) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = json.loads((tmp_path / "nexoro-live-results.json").read_text())[
        "rows"
    ]
    return rows


def test_the_sdk_run_keeps_stdout_stderr_and_exit_code_even_when_the_command_fails() -> None:
    from e2b import CommandExitException

    def commands_run(cmd: str, **kw: Any) -> Any:
        kw["on_stdout"]("partial out")
        kw["on_stderr"]("Traceback: boom")
        raise CommandExitException(stdout="", stderr="", exit_code=1, error="x")

    sdk = E2BSdk(SecretStr("k"))
    sdk._boxes["sbx"] = cast(
        "e2b.Sandbox", SimpleNamespace(commands=SimpleNamespace(run=commands_run))
    )
    got = sdk.run("sbx", "cmd", user="u", timeout=5, stdin_data=None, max_output=100)
    assert (got.exit_code, got.stdout, got.stderr) == (1, "partial out", "Traceback: boom")


def test_every_row_is_saved_at_once_redacted_and_bounded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    r = results(monkeypatch, tmp_path)
    r.record("FAIL", "x", f"key {API_KEY} and {DERIVED} " + "a" * 900, limit=100)
    rows = on_disk(tmp_path)  # on disk before any final save
    assert rows[0]["status"] == "FAIL" and len(rows[0]["detail"]) <= 100
    assert API_KEY not in json.dumps(rows) and DERIVED not in json.dumps(rows)


def test_a_failed_ping_records_fail_with_stderr_and_the_evidence_and_then_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    r = results(monkeypatch, tmp_path)
    commands: list[str] = []

    def run(handle: str, cmd: str, **kw: Any) -> RunResult:
        commands.append(cmd)
        if cmd == ACT_COMMAND:  # the ping itself: no JSON, a traceback on stderr that leaks a key
            return RunResult(1, "", False, f"ModuleNotFoundError {API_KEY}")
        return RunResult(0, "state", False, "")

    with pytest.raises(AssertionError, match="security-relevant"):
        live.ping_through_act(box_with(run), r)
    by_name = {row["name"]: row for row in on_disk(tmp_path)}
    assert by_name[live.PING]["status"] == "FAIL" and "exit=1" in by_name[live.PING]["detail"]
    assert "ModuleNotFoundError" in by_name[live.PING]["detail"] and API_KEY not in json.dumps(
        by_name
    )
    assert {
        "state: status word",
        "state: paths",
        "state: processes",
        "state: act as driver, stderr merged",
    } <= set(by_name)
    assert all(row["status"] in {"FAIL", "EVIDENCE"} for row in by_name.values())
    assert all(
        c.startswith(("cat", "ls", "ps", "id", "echo")) or c == ACT_COMMAND for c in commands
    )  # read-only


def test_a_ping_the_sdk_cannot_run_is_still_a_fail_record_with_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    r = results(monkeypatch, tmp_path)

    def run(handle: str, cmd: str, **kw: Any) -> RunResult:
        if cmd == ACT_COMMAND:
            raise EnvironmentFault("environment_error")
        return RunResult(0, "state", False, "")

    with pytest.raises(AssertionError):
        live.ping_through_act(box_with(run), r)
    rows = on_disk(tmp_path)
    assert rows[0]["status"] == "FAIL" and "environment_error" in rows[0]["detail"]
    assert any(row["name"].startswith("state:") for row in rows)


def test_a_good_ping_records_pass_and_gathers_no_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    r = results(monkeypatch, tmp_path)
    live.ping_through_act(
        box_with(lambda *a, **k: RunResult(0, '{"ok": {"ready": true}}', False)), r
    )
    assert [(row["status"], row["name"]) for row in on_disk(tmp_path)] == [("PASS", live.PING)]


def test_evidence_gathering_never_raises_when_a_command_cannot_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    r = results(monkeypatch, tmp_path)

    def run(*a: Any, **k: Any) -> RunResult:
        raise EnvironmentFault("environment_unknown")

    live.daemon_state(box_with(run), r)
    assert all("could not run" in row["detail"] for row in on_disk(tmp_path))


def commands_with_stderr(chunks: list[str]) -> E2BSdk:
    from e2b import CommandExitException

    def commands_run(cmd: str, **kw: Any) -> Any:
        for chunk in chunks:
            kw["on_stderr"](chunk)
        raise CommandExitException(stdout="", stderr="", exit_code=1, error="x")

    sdk = E2BSdk(SecretStr("k"))
    sdk._boxes["sbx"] = cast(
        "e2b.Sandbox", SimpleNamespace(commands=SimpleNamespace(run=commands_run))
    )
    return sdk


def test_stderr_is_bounded_in_bytes_and_keeps_both_its_start_and_its_cause() -> None:
    from app.sandbox.e2b_backend import STDERR_HEAD, STDERR_TAIL

    chunks = [
        "START " + "x" * 3000,
        *["\u00e9" * 500 for _ in range(40)],
        "Traceback ... RealCause: boom",
    ]
    got = commands_with_stderr(chunks).run(
        "sbx", "c", user="u", timeout=5, stdin_data=None, max_output=10
    )
    assert got.stderr.startswith("START ") and got.stderr.endswith("RealCause: boom")
    assert "bytes omitted" in got.stderr
    assert (
        len(got.stderr.encode()) <= STDERR_HEAD + STDERR_TAIL + 64
    )  # the marker is the only extra
    small = commands_with_stderr(["short error"]).run(
        "sbx", "c", user="u", timeout=5, stdin_data=None, max_output=10
    )
    assert small.stderr == "short error"  # nothing is dropped or marked when it fits


def test_the_production_execute_path_never_returns_stderr_text() -> None:
    from app.sandbox.e2b_backend import EnvironmentFault as Fault
    from tests.test_e2b_backend import FakeSdk, acting

    box, handle = acting(FakeSdk(), RunResult(1, "not json", False, "SECRET-STDERR-TEXT"))
    with pytest.raises(Fault) as fault:
        box.execute(handle, "credential", {"tool": "browser.snapshot"})
    assert fault.value.code == "environment_error" and "SECRET" not in repr(fault.value)


def test_the_results_file_is_always_complete_json_and_a_save_failure_never_fails_a_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    r = results(monkeypatch, tmp_path)
    r.record("PASS", "a", "x")
    assert (
        not list(tmp_path.glob("*.part")) and len(on_disk(tmp_path)) == 1
    )  # atomic: no leftover half-file

    def locked() -> Path:
        raise PermissionError("file in use")

    monkeypatch.setattr(r, "save", locked)
    r.record("FAIL", "b", "y")  # must not raise: the security check outranks the bookkeeping
    assert [row["name"] for row in r.rows] == ["a", "b"]


def test_a_console_that_cannot_encode_does_not_abort_a_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    r = results(monkeypatch, tmp_path)
    r.record("PASS", "unicode", "caf\u00e9 \U0001f600")
    assert "RESULT" in capsys.readouterr().out and on_disk(tmp_path)[0]["name"] == "unicode"


def test_the_ping_outcome_is_on_disk_before_any_evidence_runs_and_keeps_the_whole_stderr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    r = results(monkeypatch, tmp_path)
    long_stderr = "line\n" * 150 + "THE-CAUSE"  # far past the old 300-character row limit

    def run(handle: str, cmd: str, **kw: Any) -> RunResult:
        if cmd == ACT_COMMAND:
            return RunResult(1, "", False, long_stderr)
        assert [row["name"] for row in on_disk(tmp_path)] == [
            live.PING
        ]  # recorded before the first evidence
        raise KeyboardInterrupt  # an interrupt during evidence must not lose the ping row

    with pytest.raises(KeyboardInterrupt):
        live.ping_through_act(box_with(run), r)
    row = on_disk(tmp_path)[0]
    assert row["status"] == "FAIL" and "THE-CAUSE" in row["detail"]


def test_a_failing_probe_command_reports_its_exit_code_and_stderr() -> None:
    def run(*a: Any, **k: Any) -> RunResult:
        return RunResult(2, "", False, "python3: can't open file")

    backend = SimpleNamespace(_sdk=SimpleNamespace(run=run))
    with pytest.raises(AssertionError, match=r"exit=2.*can't open file"):
        live.sdk_run(backend, "sbx", "root", "print(1)")  # type: ignore[arg-type]


def test_a_new_run_keeps_the_previous_runs_evidence_instead_of_overwriting_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    assert live.archive_previous_results() is None  # nothing to keep
    (tmp_path / "nexoro-live-results.json").write_text('[{"status": "PASS"}]')
    kept = live.archive_previous_results()
    assert kept is not None and json.loads(kept.read_text()) == [{"status": "PASS"}]
    assert not (tmp_path / "nexoro-live-results.json").exists()
    r = live.Results()
    r.record("FAIL", "new", "x")
    assert json.loads(kept.read_text()) == [{"status": "PASS"}]  # the new run cannot touch it


def test_a_failed_bootstrap_step_carries_its_stderr_for_diagnostics_but_never_in_the_message() -> (
    None
):
    from app.sandbox.e2b_backend import START_COMMAND
    from tests.test_e2b_backend import FakeSdk, backend, spec

    class Sdk(FakeSdk):
        def run(self, sandbox_id: str, cmd: str, **kw: Any) -> RunResult:
            if cmd == START_COMMAND:
                return RunResult(
                    6,
                    "",
                    False,
                    "nexoro-start failed: code=6 reason=browser_not_ready\nchrome: boom",
                )
            return super().run(sandbox_id, cmd, **kw)

    with pytest.raises(EnvironmentFault) as fault:
        backend(Sdk()).provision(spec())
    assert fault.value.code == "environment_bootstrap_failed"
    assert "reason=browser_not_ready" in fault.value.detail and "chrome: boom" in fault.value.detail
    assert "boom" not in str(fault.value) and "boom" not in repr(
        fault.value
    )  # the message stays fixed
    assert len(EnvironmentFault("c", "x" * 99_999).detail) <= 4096  # bounded


def test_the_abort_row_records_the_start_failure_detail_redacted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    r = results(monkeypatch, tmp_path)
    fault = EnvironmentFault(
        "environment_bootstrap_failed", f"exit=6 stderr=chrome: boom {API_KEY}"
    )
    live.record_abort(r, fault)
    row = on_disk(tmp_path)[-1]
    assert (
        row["name"] == "the run aborted"
        and "chrome: boom" in row["detail"]
        and API_KEY not in row["detail"]
    )


# ---------------------------------------------------------------------------- live findings of 2026-11-23

TARGET = "https://nexoro-synthetic-test.vercel.app/"
HOST = "nexoro-synthetic-test.vercel.app"


@pytest.mark.parametrize(
    ("code", "reply", "expected"),
    [
        ("destination_not_allowed", None, True),  # refused outright
        (
            "ok",
            {"url": TARGET, "blocked": [{"host": "example.org", "reason": "url_destination"}]},
            True,
        ),  # click did not navigate
        ("ok", {"url": TARGET, "blocked": []}, False),  # nothing reported: unproven
        (
            "ok",
            {"url": "https://example.org/", "blocked": [{"host": "example.org", "reason": "x"}]},
            False,
        ),  # it moved
        (
            "ok",
            {"url": TARGET, "blocked": [{"host": "other.net", "reason": "x"}]},
            False,
        ),  # another host
        ("navigation_failed", None, False),  # a generic failure is not a policy refusal
    ],
)
def test_an_outside_link_is_blocked_when_refused_or_when_the_page_stays_and_the_host_is_reported(
    code: str, reply: Any, expected: bool
) -> None:
    ok, detail = live.outside_link_verdict(code, reply, TARGET)
    assert ok is expected and detail  # the detail always says what actually happened


@pytest.mark.parametrize(
    ("code", "reply", "expected"),
    [
        ("ok", {"url": TARGET, "blocked": [{"host": HOST, "reason": "download_refused"}]}, True),
        ("ok", {"url": TARGET, "blocked": []}, True),  # the page never became the file
        (
            "ok",
            {"url": TARGET + "file.zip", "blocked": []},
            False,
        ),  # it did, and nothing was reported
        ("navigation_failed", None, False),  # recorded as a FAIL row, not an abort
    ],
)
def test_a_download_verdict_never_raises_so_the_checks_after_it_still_run(
    code: str, reply: Any, expected: bool
) -> None:
    assert live.download_verdict(code, reply)[0] is expected


@pytest.mark.parametrize(
    ("probe", "status"),
    [
        ({"connected": True, "bytes": 0}, "PASS"),
        ({"connected": False, "error": "TimeoutError"}, "PASS"),
        (
            {"connected": True, "bytes": 64, "tls": {"san": ["*.vercel.app", "vercel.app"]}},
            "INCONCLUSIVE",
        ),  # named the allowed host
        ({"connected": True, "bytes": 64, "tls": {"san": [HOST]}}, "INCONCLUSIVE"),
        (
            {"connected": True, "bytes": 64, "tls": {"san": ["*.other.app"]}},
            "FAIL",
        ),  # answered, not as the allowed host
        (
            {"connected": True, "bytes": 64, "tls": {"san": ["*.app"]}},
            "FAIL",
        ),  # one label must match one label
        ({"connected": True, "bytes": 64}, "FAIL"),  # data and no evidence of who answered
    ],
)
def test_fronting_is_judged_by_who_answered_never_waved_through(
    probe: dict[str, Any], status: str
) -> None:
    got, detail = live.fronting_verdict(probe, HOST)
    assert got == status
    if probe.get("bytes"):
        assert got != "PASS"  # data came back: never a pass, whatever the certificate says
        assert (
            json.dumps(probe) in detail
        )  # the whole evidence is kept: outcome, certificate names, line
    if got == "INCONCLUSIVE":
        assert (
            "not established" in detail and "routes by name" not in detail
        )  # no claim beyond the evidence


def test_the_network_probe_script_is_valid_python_and_reports_who_answered_a_tls_probe() -> None:
    compile(live.PROBE, "probe", "exec")
    assert 'out["tls"]' in live.PROBE and "getpeercert" in live.PROBE


def test_outcome_turns_a_refusal_into_a_value_instead_of_an_abort() -> None:
    def refuse() -> None:
        raise EnvironmentFault("navigation_failed")

    assert live.outcome(refuse) == ("navigation_failed", None)
    assert live.outcome(lambda: {"ok": 1}) == ("ok", {"ok": 1})


def test_the_diagnostic_report_survives_a_console_that_cannot_print_every_character() -> None:
    import io

    from app.sandbox import template_diag

    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline="")
    template_diag.emit(
        ["ok", "progress \u2588\u2588 100% \u2713"], stream
    )  # glyphs cp1252 cannot encode
    stream.flush()
    text = stream.buffer.getvalue().decode("cp1252")
    assert text.splitlines()[0] == "ok" and "100%" in text and "\\u2588" in text


# ---------------------------------------------------------------------------- the in-sandbox inspection, offline


def run_inspect(
    tmp_path: Path, processes: dict[int, dict[str, Any]], needle: str = "KEYHEX", own: int = 424242
) -> dict[str, Any]:
    """Run the INSPECT script text against a fake /proc tree: a check that can never fail proves nothing."""
    import subprocess
    import sys

    proc = tmp_path / "proc"
    for pid, spec in processes.items():
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "cmdline").write_bytes(spec.get("cmd", b"sh\0"))
        (proc / str(pid) / "environ").write_bytes(spec.get("env", b"PATH=/usr/bin\0"))
        (proc / str(pid) / "comm").write_text(spec.get("comm", "sh") + "\n")
        (proc / str(pid) / "status").write_text(f"Name:\tx\nSeccomp:\t{spec.get('seccomp', '0')}\n")
        (proc / str(pid) / "stat").write_text(f"{pid} (x y) S {spec.get('ppid', 1)} 0 0 0\n")
    script = live.INSPECT.replace("/proc", proc.as_posix()).replace("os.getpid()", str(own))
    done = subprocess.run(  # noqa: S603 - our own interpreter and a script we wrote
        [sys.executable, "-c", script, needle], capture_output=True, text=True, check=True
    )
    result: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return result


RENDERER = b"/opt/chrome\0--type=renderer\0"
# The inspector as the provider runs it: a shell whose command line holds the whole script AND the needle,
# and the python process under it. Both contain the words "chrome", "--no-sandbox", "--type=renderer".
INSPECTOR = {
    424241: {
        "cmd": b"bash\0-c\0python3 -c 'chrome --no-sandbox --type=renderer' KEYHEX\0",
        "env": b"E2B_SANDBOX_ID=x\0",
        "ppid": 1,
        "seccomp": "0",
    },
    424242: {
        "cmd": b"python3\0-c\0chrome --no-sandbox --type=renderer\0KEYHEX\0",
        "env": b"E2B_SANDBOX_ID=x\0KEY=KEYHEX\0",
        "ppid": 424241,
    },
}


def test_the_inspector_never_reports_itself_or_the_shell_that_launched_it(tmp_path: Path) -> None:
    """Seen live: hits=1 was the inspector finding the key on its OWN command line."""
    seen = run_inspect(tmp_path, {**INSPECTOR, 7: {"cmd": RENDERER, "seccomp": "2"}})
    assert seen["hits"] == [] and seen["no_sandbox"] is False
    assert [x["pid"] for x in seen["renderers"]] == [
        "7"
    ]  # not the inspector, which names "--type=renderer"
    assert inspection_status(seen) == "PASS"


def inspection_status(seen: dict[str, Any]) -> str:
    return live.inspection_verdict(seen)[0]


def test_a_clean_process_table_reports_no_hits_and_the_renderers_seccomp(tmp_path: Path) -> None:
    seen = run_inspect(
        tmp_path,
        {
            **INSPECTOR,
            1: {},
            7: {"cmd": RENDERER, "seccomp": "2"},
            8: {"cmd": RENDERER, "seccomp": "2"},
        },
    )
    assert seen["hits"] == [] and seen["no_sandbox"] is False
    assert [x["seccomp"] for x in seen["renderers"]] == ["2", "2"]


@pytest.mark.parametrize(
    ("where", "spec", "status"),
    [
        ("key in an environment", {"env": b"PATH=/x\0KEY=KEYHEX\0"}, "FAIL"),
        ("key on a command line", {"cmd": b"tool\0--key=KEYHEX\0"}, "FAIL"),
        ("a credential variable", {"env": b"E2B_API_KEY=anything\0"}, "FAIL"),
        ("a NEXORO variable", {"env": b"NEXORO_E2B_TEMPLATE=x\0"}, "FAIL"),
        ("a provider-set E2B variable", {"env": b"E2B_TEAM_ID=abc\0"}, "INCONCLUSIVE"),
    ],
)
def test_the_inspection_finds_a_secret_or_ambient_variable_wherever_it_hides(
    tmp_path: Path, where: str, spec: dict[str, Any], status: str
) -> None:
    seen = run_inspect(tmp_path, {**INSPECTOR, 1: {}, 42: spec})
    assert [h["pid"] for h in seen["hits"]] == ["42"], (
        where
    )  # exactly the offending process, none of the clean ones
    got, detail = live.inspection_verdict(seen)
    assert (
        got == status and "pid 42" in detail
    )  # the report names the process and variable NAMES, never a value
    assert "anything" not in detail and "abc" not in detail and "KEYHEX" not in detail


def test_a_chromium_started_with_no_sandbox_or_a_renderer_without_seccomp_is_not_waved_through(
    tmp_path: Path,
) -> None:
    seen = run_inspect(
        tmp_path,
        {
            **INSPECTOR,
            5: {"cmd": b"/opt/chrome\0--no-sandbox\0"},
            6: {"cmd": RENDERER, "seccomp": "0"},
        },
    )
    assert seen["no_sandbox"] is True
    assert [x["seccomp"] for x in seen["renderers"]] == [
        "0"
    ]  # the live test records anything but "2" as FAIL


def test_the_inspector_reports_the_launch_chains_variable_names_but_never_values(
    tmp_path: Path,
) -> None:
    seen = run_inspect(tmp_path, {**INSPECTOR, 7: {"cmd": RENDERER, "seccomp": "2"}})
    assert {e["pid"]: e["vars"] for e in seen["chain"]} == {
        "424241": ["E2B_SANDBOX_ID"],
        "424242": ["E2B_SANDBOX_ID"],
    }
    assert "KEYHEX" not in json.dumps(seen["chain"])  # names only


@pytest.mark.parametrize(
    ("where", "processes", "status"),
    [
        (
            "nothing named like the key",
            {},
            "INCONCLUSIVE",
        ),  # never PASS: absence is not established
        ("in another process", {42: {"env": b"E2B_API_KEY=value-one\0"}}, "FAIL"),
        (
            "in another process, our own name",
            {42: {"env": b"NEXORO_E2B_API_KEY=value-two\0"}},
            "FAIL",
        ),
        (
            "in the launch chain (the provider's agent)",
            {424241: {"cmd": b"bash\0", "env": b"E2B_API_KEY=value-three\0", "ppid": 1}},
            "FAIL",
        ),
    ],
)
def test_the_api_key_verdict_is_a_fail_if_a_variable_named_like_it_exists_and_never_a_pass(
    tmp_path: Path, where: str, processes: dict[int, dict[str, Any]], status: str
) -> None:
    table = (
        {**INSPECTOR, **processes}
        if 424241 not in processes
        else {**processes, 424242: INSPECTOR[424242]}
    )
    seen = run_inspect(tmp_path, table)
    got, detail = live.api_key_boundary_verdict(seen)
    assert got == status, where
    assert (
        "value-one" not in detail and "value-two" not in detail and "value-three" not in detail
    )  # never a value
    if got == "INCONCLUSIVE":
        assert (
            "NOT established" in detail and "deliberately not searched" in detail
        )  # says what it cannot see


@pytest.mark.parametrize(
    ("code", "seconds", "loaded", "verdict"),
    [
        # PASS: the next action failed the way a hung environment fails, within the limit
        ("driver_timeout", 31.0, True, "PASS"),
        ("driver_unavailable", 1.0, True, "PASS"),
        ("reply_invalid", 30.0, True, "PASS"),
        ("environment_error", 74.9, True, "PASS"),
        # FAIL: it succeeded, or it reached or passed the limit
        ("no_fault", 5.0, True, "FAIL"),
        ("driver_timeout", 75.0, True, "FAIL"),
        ("environment_timeout", 200.0, True, "FAIL"),
        ("no_fault", 90.0, True, "FAIL"),
        # INCONCLUSIVE: nothing reliable was observed
        ("driver_timeout", 31.0, False, "INCONCLUSIVE"),
        ("no_fault", 5.0, False, "INCONCLUSIVE"),
        ("credential_expired", 1.0, True, "INCONCLUSIVE"),
        ("action_refused", 1.0, True, "INCONCLUSIVE"),
        ("environment_unavailable", 1.0, True, "INCONCLUSIVE"),
        ("environment_unknown", 0.0, True, "INCONCLUSIVE"),
        ("some_new_code", 3.0, True, "INCONCLUSIVE"),
    ],
)
def test_a_runaway_page_verdict_is_pass_fail_or_inconclusive(
    code: str, seconds: float, loaded: bool, verdict: str
) -> None:
    assert live.runaway_verdict(code, seconds, loaded) == verdict


@pytest.mark.parametrize(
    ("code", "reply", "seconds", "loaded"),
    [
        ("ok", {"text": "NEXORO-RUNAWAY-PAGE"}, 1.0, True),
        (
            "ok",
            {"text": "NEXORO-SYNTHETIC-INDEX-OK"},
            1.0,
            False,
        ),  # another page: not deployed, or not reached
        ("ok", None, 1.0, False),
        (
            "driver_unavailable",
            None,
            31.0,
            True,
        ),  # loading it wedged the daemon until it ended itself
        ("driver_unavailable", None, 2.0, False),  # died too soon to be a hang
        ("navigation_failed", None, 31.0, False),
        ("destination_not_allowed", None, 31.0, False),
    ],
)
def test_the_runaway_page_counts_as_having_run_only_on_evidence(
    code: str, reply: Any, seconds: float, loaded: bool
) -> None:
    assert live.runaway_loaded(code, reply, seconds) is loaded


def test_the_timeouts_nest_so_the_daemon_ends_a_hang_before_any_caller_gives_up() -> None:
    from app.sandbox.driver_runtime import client, engine, server
    from app.sandbox.e2b_backend import E2BSettings

    one_action = (
        engine.NAV_MS / 1000
        + engine.ACTION_MS / 1000
        + engine.INTERRUPTED_RETRIES * engine.INTERRUPTED_BACKOFF
    )
    action_timeout = E2BSettings(SecretStr("k"), "t").action_timeout
    # the slowest legitimate action < the daemon's hang limit < the client's wait < the backend's command timeout
    assert (
        one_action
        < server.HANG_SECONDS
        < client.REPLY_TIMEOUT
        < action_timeout
        < live.RUNAWAY_LIMIT_SECONDS
    )


def test_the_diagnostic_report_cannot_be_rewritten_by_control_characters_in_a_log_line() -> None:
    import io

    from app.sandbox import template_diag

    stream = io.StringIO()  # no encoding attribute: the utf-8 default applies
    template_diag.emit(["pip 10%\r\x1b[2K\x1b[31mred\x1b[0m done\tkept"], stream)
    out = stream.getvalue()
    assert "\r" not in out and "\x1b" not in out  # nothing that moves the cursor or clears a line
    assert "\\x0d" in out and "\\x1b" in out and "done\tkept" in out  # visible, and tab kept
