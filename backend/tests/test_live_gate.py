# ruff: noqa: E501, S603, S108
"""The gate in front of every real E2B action. Offline: each missing or invalid precondition stops the
run with a fixed code, the spend bound is computed and enforced, the ledger caps provisioning attempts and
allows one live sandbox at a time, ordinary pytest never runs the live test, the target must prove it is
the synthetic site, and the API key never appears."""

import inspect
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from app.sandbox import live_gate
from app.sandbox.e2b_backend import E2BBackend, E2BSettings
from app.sandbox.live_gate import (
    FINGERPRINT,
    MARGIN,
    MARKER,
    MAX_PROVISIONS,
    PLAN_SANDBOXES,
    RATE_PER_SECOND_USD,
    Ledger,
    LiveGateError,
    live_spec,
    readiness,
    require,
    verify_target,
)
from tests.test_e2b_backend import MASTER, FakeSdk

GOOD = {
    "NEXORO_E2B_API_KEY": "key-not-real-123", "NEXORO_E2B_TEMPLATE": "nexoro-browser-1",
    "NEXORO_LIVE_E2B_APPROVED": "yes", "NEXORO_LIVE_DEPS_APPROVED": "yes", "NEXORO_LIVE_CAP_SET_BY_OWNER": "yes",
    "NEXORO_LIVE_TARGET_OWNER_CONFIRMED": "yes", "NEXORO_LIVE_SPEND_CAP_USD": "1.00",
    "NEXORO_LIVE_MAX_PROVISIONS": "3", "NEXORO_LIVE_SANDBOX_TIMEOUT": "300",
    "NEXORO_LIVE_TARGET_URL": "https://synthetic.nexoro-test.example/",
}  # fmt: skip


def without(name: str) -> dict[str, str]:
    return {k: v for k, v in GOOD.items() if k != name}


def code(environ: dict[str, str], **kw: Any) -> str:
    with pytest.raises(LiveGateError) as refused:
        require(environ, **kw)
    return refused.value.code


def test_a_complete_configuration_passes_and_hides_the_key() -> None:
    config = require(GOOD, sandboxes=PLAN_SANDBOXES)
    assert (
        config.target_host == "synthetic.nexoro-test.example"
        and config.max_provisions == 3
        and config.template == "nexoro-browser-1"
    )
    assert "key-not-real" not in repr(config) and "key-not-real" not in str(config.api_key)
    assert config.sandbox_bound_usd == pytest.approx(3 * 300 * RATE_PER_SECOND_USD)
    assert (
        config.plan_bound_usd == pytest.approx(2 * 300 * RATE_PER_SECOND_USD)
        and config.worst_case_usd == config.sandbox_bound_usd
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("NEXORO_E2B_API_KEY", "live_api_key_missing"),
        ("NEXORO_LIVE_E2B_APPROVED", "live_not_approved"),
        ("NEXORO_LIVE_DEPS_APPROVED", "live_not_approved"),
        ("NEXORO_LIVE_CAP_SET_BY_OWNER", "live_account_cap_unconfirmed"),
        ("NEXORO_LIVE_TARGET_OWNER_CONFIRMED", "live_target_not_confirmed_synthetic"),
        ("NEXORO_LIVE_SPEND_CAP_USD", "live_limits_invalid"),
        ("NEXORO_LIVE_MAX_PROVISIONS", "live_limits_invalid"),
        ("NEXORO_LIVE_TARGET_URL", "live_target_invalid"),
        ("NEXORO_E2B_TEMPLATE", "live_template_missing"),
    ],
)
def test_each_missing_precondition_stops_the_run_with_its_own_code(
    name: str, expected: str
) -> None:
    assert code(without(name)) == expected


@pytest.mark.parametrize(
    "name",
    [
        "NEXORO_LIVE_E2B_APPROVED",
        "NEXORO_LIVE_DEPS_APPROVED",
        "NEXORO_LIVE_CAP_SET_BY_OWNER",
        "NEXORO_LIVE_TARGET_OWNER_CONFIRMED",
    ],
)
@pytest.mark.parametrize("value", ["no", "", "true", "1", "YES please"])
def test_every_confirmation_is_exactly_yes(name: str, value: str) -> None:
    assert code({**GOOD, name: value}) in (
        "live_not_approved",
        "live_account_cap_unconfirmed",
        "live_target_not_confirmed_synthetic",
    )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("NEXORO_LIVE_SPEND_CAP_USD", "0"), ("NEXORO_LIVE_SPEND_CAP_USD", "-1"), ("NEXORO_LIVE_SPEND_CAP_USD", "lots"),
        ("NEXORO_LIVE_MAX_PROVISIONS", "0"), ("NEXORO_LIVE_MAX_PROVISIONS", "19"), ("NEXORO_LIVE_MAX_PROVISIONS", "two"),
        ("NEXORO_LIVE_SANDBOX_TIMEOUT", "30"), ("NEXORO_LIVE_SANDBOX_TIMEOUT", "89"), ("NEXORO_LIVE_SANDBOX_TIMEOUT", "601"), ("NEXORO_LIVE_SANDBOX_TIMEOUT", "x"),
        ("NEXORO_LIVE_BUILD_ALLOWANCE_USD", "-1"), ("NEXORO_LIVE_BUILD_ALLOWANCE_USD", "much"),
    ],
)  # fmt: skip
def test_limits_outside_the_allowed_range_are_refused(name: str, value: str) -> None:
    assert code({**GOOD, name: value}) == "live_limits_invalid"


def test_the_cap_must_cover_the_worst_case_the_gate_can_compute() -> None:
    worst = 3 * 300 * RATE_PER_SECOND_USD
    assert (
        code({**GOOD, "NEXORO_LIVE_SPEND_CAP_USD": str(worst * 0.99)})
        == "live_cap_below_worst_case"
    )
    require({**GOOD, "NEXORO_LIVE_SPEND_CAP_USD": str(worst * 1.01)})
    two = {
        **GOOD,
        "NEXORO_LIVE_MAX_PROVISIONS": "2",
        "NEXORO_LIVE_SPEND_CAP_USD": str(2 * 300 * RATE_PER_SECOND_USD * 1.01),
    }
    assert require(two, sandboxes=PLAN_SANDBOXES).max_provisions == 2


def test_the_cap_must_also_cover_the_build_allowance_and_a_build_needs_one() -> None:
    sandboxes = 3 * 300 * RATE_PER_SECOND_USD
    env = {
        **GOOD,
        "NEXORO_LIVE_SPEND_CAP_USD": str(sandboxes + 0.5),
        "NEXORO_LIVE_BUILD_ALLOWANCE_USD": "0.4",
    }
    assert require(env).worst_case_usd == pytest.approx(
        sandboxes + 0.4
    )  # sandboxes AND the build, summed
    assert code({**env, "NEXORO_LIVE_BUILD_ALLOWANCE_USD": "0.6"}) == "live_cap_below_worst_case"
    build = {**env, "NEXORO_LIVE_BUILD_APPROVED": "yes"}
    assert require(build, build=True).build_allowance_usd == 0.4
    assert (
        code({k: v for k, v in build.items() if k != "NEXORO_LIVE_BUILD_ALLOWANCE_USD"}, build=True)
        == "live_build_allowance_missing"
    )
    assert code(env, build=True) == "live_build_not_approved"


def test_the_two_sandbox_plan_needs_at_least_two_attempts() -> None:
    one = {**GOOD, "NEXORO_LIVE_MAX_PROVISIONS": "1"}
    require(one)  # a single-sandbox use is fine...
    assert (
        code(one, sandboxes=PLAN_SANDBOXES) == "live_attempts_insufficient"
    )  # ...the two-sandbox plan is not


@pytest.mark.parametrize(
    "url",
    [
        "http://synthetic.nexoro-test.example/",
        "https://127.0.0.1/",
        "https://synthetic.nexoro-test.example/deep/path",
        "https://user@synthetic.nexoro-test.example/",
        "https://localhost/",
        "https://api.anthropic.com/",
        "https://x.supabase.co/",
        "synthetic.nexoro-test.example",
        "https://synthetic.nexoro-test.example:8443/",
    ],
)
def test_the_target_is_one_exact_public_https_site_root(url: str) -> None:
    assert code({**GOOD, "NEXORO_LIVE_TARGET_URL": url}) == "live_target_invalid"


def test_the_target_must_prove_it_is_the_synthetic_site_before_any_sandbox_exists() -> None:
    config = require(GOOD)
    good = f"<html><head>{FINGERPRINT}</head><body>{MARKER}</body></html>"
    verify_target(config, lambda url: (200, good))
    for reply in (
        (200, "<html>a customer's real site</html>"),
        (200, MARKER),
        (200, FINGERPRINT),
        (404, good),
        (500, good),
    ):
        with pytest.raises(LiveGateError) as refused:
            verify_target(config, lambda url, r=reply: r)  # type: ignore[misc]
        assert refused.value.code == "live_target_not_synthetic"

    def down(url: str) -> tuple[int, str]:
        raise OSError("secret network detail")

    with pytest.raises(LiveGateError) as unreachable:
        verify_target(config, down)
    assert unreachable.value.code == "live_target_unreachable" and "secret" not in str(
        unreachable.value
    )


def test_the_real_synthetic_site_files_satisfy_the_fingerprint_the_gate_demands() -> None:
    index = (
        Path(live_gate.__file__).resolve().parents[2]
        / "sandbox_template"
        / "synthetic_site"
        / "index.html"
    ).read_text(encoding="utf-8")
    assert FINGERPRINT in index and MARKER in index


def test_the_provider_timeout_the_backend_derives_is_exactly_the_configured_one() -> None:
    config = require({**GOOD, "NEXORO_LIVE_SANDBOX_TIMEOUT": "150"})
    spec = live_spec(config, ("browser.navigate",))
    assert spec.limits.wall_seconds == 150 - MARGIN and spec.egress_allow == (
        "synthetic.nexoro-test.example",
    )
    sdk = FakeSdk()
    E2BBackend(
        E2BSettings(config.api_key, "t", timeout_margin=MARGIN),
        MASTER,
        sdk=sdk,
        resolver=lambda host: ["93.184.216.34"],
        environ={},
    ).provision(spec)
    assert (
        sdk.created[0]["timeout"] == 150
    )  # what the provider is told: the hard limit the cost bound assumes


def test_the_ledger_allows_three_attempts_in_total_and_one_sandbox_at_a_time(
    tmp_path: Path,
) -> None:
    ledger = Ledger(tmp_path / "ledger.json", 3)
    assert ledger.attempts() == 0 and ledger.remaining() == 3
    ledger.acquire()
    with pytest.raises(LiveGateError) as busy:
        ledger.acquire()  # the first is still running: never two at once
    assert busy.value.code == "live_sandbox_already_running" and ledger.attempts() == 1
    ledger.release()
    ledger.acquire()
    ledger.release()
    ledger.acquire()
    ledger.release()
    with pytest.raises(LiveGateError) as spent:
        ledger.acquire()
    assert (
        spent.value.code == "live_attempts_exhausted"
        and ledger.attempts() == 3
        and ledger.remaining() == 0
    )
    assert Ledger(tmp_path / "ledger.json", 3).attempts() == 3  # a new process sees the same count
    ledger.release()


def test_a_refused_acquire_does_not_consume_an_attempt(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.json", 1)
    ledger.acquire()
    ledger.release()
    with pytest.raises(LiveGateError):
        ledger.acquire()
    assert ledger.attempts() == 1


def test_the_ledger_location_is_fixed_and_cannot_be_redirected_by_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEXORO_LIVE_LEDGER", "/tmp/elsewhere.json")  # noqa: S108
    assert Ledger()._path == live_gate.LEDGER_PATH and live_gate.LEDGER_PATH.parent == Path.home()
    assert MAX_PROVISIONS == 18 and "LEDGER" not in "".join(live_gate.VARIABLES)


def test_the_gate_reads_only_the_environment_it_is_given_never_a_dotenv_file() -> None:
    source = inspect.getsource(live_gate)
    assert (
        "dotenv" not in source
        and "load_dotenv" not in source
        and ".env" not in source.replace("os.environ", "")
    )


def test_the_readiness_report_names_states_never_values() -> None:
    rows = readiness(GOOD)
    text = "\n".join(f"{a}: {b}" for a, b in rows)
    assert (
        "key-not-real" not in text
        and "synthetic.nexoro-test" not in text
        and "nexoro-browser-1" not in text
    )
    assert ("e2b SDK pinned 2.64.0", "READY") in rows and (
        "Template.build accepts our call",
        "READY",
    ) in rows
    states = dict(rows)
    assert (
        states["gate: live validation"].startswith("READY")
        and states["gate: template build"] == "live_build_not_approved"
    )
    assert dict(readiness({}))["gate: live validation"] == "live_api_key_missing"


def test_ordinary_pytest_never_runs_the_live_test_even_with_every_variable_set(
    tmp_path: Path,
) -> None:
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "USERPROFILE", "HOME")
    }
    env.update(
        GOOD
    )  # a COMPLETE gate, so only the explicit flag stands between pytest and the provider
    root = Path(live_gate.__file__).resolve().parents[2]
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/live/test_e2b_browser_live.py", "-q", "-p", "no:cacheprovider", "-rs"],
        cwd=root, env=env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    assert (
        "1 skipped" in done.stdout and "--run-e2b-live" in done.stdout and done.returncode == 0
    ), done.stdout[-800:]
    assert "key-not-real" not in done.stdout + done.stderr


def test_the_api_key_is_never_a_process_argument_or_in_the_template_build_call() -> None:
    from app.sandbox import template

    source = inspect.getsource(template)
    assert (
        "sys.argv" in source and "NEXORO_E2B_API_KEY" not in source
    )  # the name is read by the gate, never here
    assert (
        "api_key=gate.api_key.get_secret_value()" in source
    )  # passed to the SDK as a parameter, never on a command line


def test_the_raised_limit_of_eighteen_leaves_exactly_three_provisions_after_fifteen_attempts(
    tmp_path: Path,
) -> None:
    counter = tmp_path / "ledger.json"
    counter.write_text(
        json.dumps({"attempts": 15, "at": 0})
    )  # a copy of the real state: the real file is untouched
    ledger = Ledger(counter)  # the DEFAULT limit, the constant under test
    assert MAX_PROVISIONS == 18 and ledger.attempts() == 15 and ledger.remaining() == 3
    for expected in (16, 17, 18):  # the three additional provisions
        ledger.acquire()
        assert ledger.attempts() == expected
        ledger.release()
    assert ledger.remaining() == 0
    with pytest.raises(LiveGateError, match="live_attempts_exhausted"):
        ledger.acquire()  # a nineteenth is refused, and nothing is counted for it
    assert ledger.attempts() == 18 and not (tmp_path / "ledger.lock").exists()


def test_the_gate_accepts_eighteen_provisions_and_refuses_nineteen() -> None:
    assert require({**GOOD, "NEXORO_LIVE_MAX_PROVISIONS": "18"}).max_provisions == 18
    with pytest.raises(LiveGateError, match="live_limits_invalid"):
        require({**GOOD, "NEXORO_LIVE_MAX_PROVISIONS": "19"})


# Seen live (2026-11-24): the key variable held a pasted PowerShell command. It was "set", the HTTP layer
# refused it AND quoted it in its error text. A value that is not key-shaped is refused up front, never echoed.
PASTED = '$env:NEXORO_E2B_API_KEY = (Get-Clipboard -Raw).Trim()\n\nif ($env:NEXORO_E2B_API_KEY) {\n    "loaded"\n}'


@pytest.mark.parametrize(
    "value",
    [
        PASTED,
        "e2b key with spaces 12345",
        "e2b_abc\ndef12345",
        "short",
        "x" * 300,
        "e2b_caf\u00e9_123456789",
    ],
)
def test_a_value_that_is_not_shaped_like_a_key_is_refused_without_being_echoed(value: str) -> None:
    with pytest.raises(LiveGateError) as refused:
        require({**GOOD, "NEXORO_E2B_API_KEY": value}, sandboxes=1)
    assert refused.value.code == "live_api_key_malformed"
    assert "Clipboard" not in str(refused.value) and value[:12] not in str(refused.value)


@pytest.mark.parametrize(
    "value", ["e2b_" + "a1b2c3d4" * 5, "  e2b_" + "0f" * 20 + "  ", "A1b2-C3d4_E5f6.G7h8"]
)
def test_ordinary_key_shapes_are_accepted(value: str) -> None:
    assert (
        require({**GOOD, "NEXORO_E2B_API_KEY": value}, sandboxes=1).api_key.get_secret_value()
        == value.strip()
    )


def test_the_readiness_report_calls_a_malformed_key_malformed_and_never_shows_it() -> None:
    rows = dict(readiness({**GOOD, "NEXORO_E2B_API_KEY": PASTED}))
    assert rows["NEXORO_E2B_API_KEY"] == "MALFORMED" and "Clipboard" not in "".join(rows.values())
    assert dict(readiness(GOOD))["NEXORO_E2B_API_KEY"] == "set"
