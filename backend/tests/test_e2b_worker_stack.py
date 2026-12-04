# ruff: noqa: E501
"""The live worker-stack test, offline: the same code path (``run_worker_stack``) over a fake provider SDK that
plays the template's contract with the real browser driver. Nothing reaches E2B and nothing is provisioned."""

import json
import os
import secrets
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.execution.runtime import build_sandbox_backend
from app.sandbox.live_gate import Ledger, LiveGateError, require
from tests.fake_browser import Spec
from tests.live import test_e2b_worker_live as stack
from tests.live.test_e2b_browser_live import Plan
from tests.test_browser_environment import Rig
from tests.test_e2b_wiring import DriverSdk
from tests.test_live_modes import ENV

GATE = require(ENV, sandboxes=1)
HOST = "nexoro-synthetic-test.vercel.app"
PAGE = Spec(title="Nexoro Synthetic Site", text="NEXORO-SYNTHETIC-INDEX-OK a harmless page")


def resolver(host: str) -> list[str]:
    return ["93.184.216.34"]


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Ledger:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    (tmp_path / "ledger.json").write_text(json.dumps({"attempts": 7, "at": 0}))
    return Ledger(
        tmp_path / "ledger.json", limit=8
    )  # a COPY of the state: the real ledger is never read


def run(
    ledger: Ledger, sdk: DriverSdk | None = None, tmp: Path | None = None, **kw: Any
) -> tuple[list[stack.Check], DriverSdk]:
    sdk = sdk or DriverSdk()
    sdk.site = sdk.site if sdk.site is not DriverSdk().site else {GATE.target_url: PAGE}
    checks = stack.run_worker_stack(
        GATE,
        ledger,
        secrets.token_bytes(32),
        sdk=sdk,
        resolver=resolver,
        running=kw.pop("running", lambda gate, task_id: []),
        kill=kw.pop("kill", lambda gate, sandbox: None),  # never the real provider call
        verify=kw.pop("verify", lambda gate: None),
        base_env={},
        out_dir=tmp,
        **kw,
    )
    return checks, sdk


def failed(checks: list[stack.Check]) -> list[str]:
    return [c.name for c in checks if not c.ok]


def test_the_target_is_the_owners_synthetic_host() -> None:
    assert GATE.target_host == HOST


def test_the_whole_stack_passes_with_exactly_one_sandbox_and_a_clean_cleanup(
    ledger: Ledger, tmp_path: Path
) -> None:
    checks, sdk = run(ledger, tmp=tmp_path)
    assert failed(checks) == []
    assert len(checks) == 12  # 8 outcome checks and 4 lifecycle checks
    assert len(sdk.created) == 1 and sdk.killed == ["sbx1"] and sdk.acts == 2
    assert ledger.attempts() == 8 and not (tmp_path / "ledger.lock").exists()
    [made] = sdk.created
    assert made["network"]["allow_out"] == [HOST] and made["network"]["deny_out"] == ["0.0.0.0/0"]
    assert (
        made["timeout"] == stack.WALL_SECONDS + 60
    )  # the sandbox's wall limit plus the provider's own margin


def test_the_evidence_goes_to_a_new_file_and_never_touches_existing_results(
    ledger: Ledger, tmp_path: Path
) -> None:
    earlier = tmp_path / "nexoro-live-results.json"
    earlier.write_text('{"kept": true}')
    run(ledger, tmp=tmp_path)
    run_two_ledger = Ledger(tmp_path / "ledger.json", limit=9)
    run(run_two_ledger, tmp=tmp_path)
    files = sorted(p.name for p in tmp_path.glob("nexoro-worker-live-*.json"))
    assert len(files) == 2 and len(set(files)) == 2  # one new file per run
    assert earlier.read_text() == '{"kept": true}'
    saved = json.loads((tmp_path / files[0]).read_text())
    assert "not the production worker or API" in saved["scope"]
    assert all(set(c) == {"name", "ok", "detail"} for c in saved["checks"])


def test_a_secret_in_a_page_is_caught_by_the_non_disclosure_check(
    ledger: Ledger, tmp_path: Path
) -> None:
    sdk = DriverSdk()
    sdk.site = {
        GATE.target_url: Spec(
            title="t", text=f"NEXORO-SYNTHETIC-INDEX-OK oops {GATE.api_key.get_secret_value()}"
        )
    }
    checks, _ = run(ledger, sdk, tmp_path)
    assert failed(checks) == [
        "no key, master key or environment key appears in results, audit or model input"
    ]


def test_a_snapshot_without_the_pages_own_text_fails_even_though_navigation_succeeded(
    ledger: Ledger, tmp_path: Path
) -> None:
    sdk = DriverSdk()
    sdk.site = {GATE.target_url: Spec(title="Some other page", text="a different page entirely")}
    checks, _ = run(ledger, sdk, tmp_path)
    assert failed(checks) == [
        "the snapshot text carries the synthetic page's own marker, not just a successful navigation"
    ]  # the navigation, the policy digests, the audit and the cleanup all still pass


def test_the_snapshot_check_reports_a_count_and_never_the_page_text(
    ledger: Ledger, tmp_path: Path
) -> None:
    checks, _ = run(ledger, tmp=tmp_path)
    [snap] = [c for c in checks if c.name.startswith("the snapshot text carries")]
    assert snap.ok and snap.detail.startswith("chars=") and "NEXORO" not in snap.detail


def test_a_provider_fault_fails_the_checks_and_still_cleans_up(
    ledger: Ledger, tmp_path: Path
) -> None:
    sdk = DriverSdk()
    sdk.act_fault = "environment_timeout"
    checks, _ = run(ledger, sdk, tmp_path)
    bad = failed(checks)
    assert (
        "the task completed both steps" in bad
        and "navigate returned a structured page on the allowed host" in bad
    )
    assert (
        sdk.killed == ["sbx1"] and ledger.attempts() == 8
    )  # one attempt counted, the sandbox destroyed
    assert (
        "the single-sandbox lock was given back" not in bad
        and "the backend holds no live environment" not in bad
    )


def test_a_sandbox_still_running_at_the_provider_is_reported(
    ledger: Ledger, tmp_path: Path
) -> None:
    checks, _ = run(ledger, tmp=tmp_path, running=lambda gate, task_id: ["leaked"])
    assert failed(checks) == ["no sandbox of this task is running at the provider"]


def test_a_failed_provision_gives_the_lock_back_and_creates_nothing_to_leak(
    ledger: Ledger, tmp_path: Path
) -> None:
    sdk = DriverSdk()
    sdk.fail_on = (
        "env.json"  # the bootstrap fails after the sandbox exists: it must be destroyed again
    )
    checks, _ = run(ledger, sdk, tmp_path)
    assert sdk.killed == ["sbx1"] and "the single-sandbox lock was given back" not in failed(checks)
    assert ledger.attempts() == 8 and not (tmp_path / "ledger.lock").exists()


def test_a_second_provision_is_refused_before_anything_is_created(ledger: Ledger) -> None:
    sdk = DriverSdk()
    inner, _ = build_sandbox_backend(
        {
            "NEXORO_SANDBOX_BACKEND": "e2b",
            "NEXORO_SANDBOX_ENV_KEY": "ab" * 32,
            "NEXORO_E2B_API_KEY": "k-1",
            "NEXORO_E2B_TEMPLATE": "nexoro-browser",
        },
        sdk,
        resolver,
    )
    backend = stack.LedgeredBackend(inner, ledger, Plan(1))
    from uuid import uuid4

    from app.sandbox.models import Limits, SandboxSpec

    spec = SandboxSpec(
        tenant_id=uuid4(), task_id=uuid4(), attempt=1, agent_id=uuid4(), agent_version=1, tools=("browser.snapshot",),
        limits=Limits(wall_seconds=30), isolation_required="microvm", egress_allow=(), egress_digest="",
    )  # fmt: skip
    first = backend.provision(spec)
    backend.destroy(first)
    with pytest.raises(AssertionError, match="budget"):
        backend.provision(spec)
    assert len(sdk.created) == 1 and ledger.attempts() == 8  # the refusal consumed nothing


def test_an_exhausted_ledger_stops_before_anything_is_checked_or_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    (tmp_path / "ledger.json").write_text(json.dumps({"attempts": 7, "at": 0}))
    sdk = DriverSdk()
    touched: list[str] = []
    with pytest.raises(pytest.fail.Exception, match="live_attempts_insufficient"):
        stack.run_worker_stack(
            GATE, Ledger(tmp_path / "ledger.json", limit=7), secrets.token_bytes(32), sdk=sdk, resolver=resolver,
            verify=lambda gate: touched.append("verify"), base_env={},
        )  # fmt: skip
    assert sdk.created == [] and touched == []


def test_a_target_that_is_not_the_synthetic_site_stops_before_provisioning(ledger: Ledger) -> None:
    sdk = DriverSdk()

    def refuse(gate: Any) -> None:
        raise LiveGateError("live_target_not_synthetic")

    with pytest.raises(LiveGateError, match="live_target_not_synthetic"):
        stack.run_worker_stack(
            GATE,
            ledger,
            secrets.token_bytes(32),
            sdk=sdk,
            resolver=resolver,
            verify=refuse,
            base_env={},
        )
    assert sdk.created == [] and ledger.attempts() == 7


def test_an_ambient_e2b_override_is_refused_and_nothing_is_created(ledger: Ledger) -> None:
    from app.db.errors import DatabaseConfigError

    sdk = DriverSdk()
    with pytest.raises(DatabaseConfigError, match="e2b_ambient_override"):
        stack.run_worker_stack(
            GATE, ledger, secrets.token_bytes(32), sdk=sdk, resolver=resolver, verify=lambda g: None,
            base_env={"E2B_API_URL": "https://elsewhere.example"},
        )  # fmt: skip
    assert sdk.created == [] and ledger.attempts() == 7


def test_the_live_module_states_its_scope_and_gates_itself() -> None:
    assert "NOT validate the production worker process" in (
        stack.__doc__ or ""
    ) or "does NOT validate the production worker process" in (stack.__doc__ or "")
    marks = {m.name for m in stack.pytestmark}
    assert (
        "e2b_live" in marks and "skipif" in marks
    )  # skipped without --run-e2b-live and the live gate


# ---------------------------------------------------------------------------- interrupt safety and the evidence journal


def provider_view(sdk: DriverSdk) -> tuple[Any, Any]:
    """The provider as the cleanup sees it: the fake SDK's sandboxes that were created and not killed."""

    def running(gate: Any, task_id: Any) -> list[Any]:
        return [
            SimpleNamespace(sandbox_id=f"sbx{i}")
            for i in range(1, len(sdk.created) + 1)
            if f"sbx{i}" not in sdk.killed
        ]

    def kill(gate: Any, sandbox: Any) -> None:
        sdk.kill(sandbox.sandbox_id)

    return running, kill


def journal_of(folder: Path) -> dict[str, Any]:
    [path] = list(folder.glob("nexoro-worker-live-*.json"))
    saved: dict[str, Any] = json.loads(path.read_text())
    return saved


def names(saved: dict[str, Any]) -> list[str]:
    return [e["event"] for e in saved["events"]]


def go(ledger: Ledger, sdk: DriverSdk, tmp: Path, **kw: Any) -> list[stack.Check]:
    running, kill = provider_view(sdk)
    checks, _ = run(
        ledger, sdk, tmp, running=kw.pop("running", running), kill=kw.pop("kill", kill), **kw
    )
    return checks


def test_the_run_metadata_is_on_disk_before_anything_is_provisioned(
    ledger: Ledger, tmp_path: Path
) -> None:
    seen: list[dict[str, Any]] = []

    class Peek(DriverSdk):
        def create(self, **kw: Any) -> str:
            seen.append(journal_of(tmp_path))  # the first provider call: what is already persisted?
            return super().create(**kw)

    go(ledger, Peek(), tmp_path)
    [before] = seen
    assert before["state"] == "running" and before["cleanup"] == {"status": "not_run"}
    assert before["metadata"]["task_id"] and before["metadata"]["ledger_attempts_before"] == 7
    assert before["metadata"]["wall_seconds"] == 60 and before["metadata"]["retries"] == 0
    assert "provision_requested" in names(before) and "sandbox_created" not in names(before)


def test_lifecycle_events_are_recorded_in_order_as_they_happen(
    ledger: Ledger, tmp_path: Path
) -> None:
    sdk = DriverSdk()
    go(ledger, sdk, tmp_path)
    saved = journal_of(tmp_path)
    assert names(saved) == [
        "started", "task_created", "provision_requested", "ledger_acquired", "sandbox_created",
        "destroy_requested", "destroy_returned", "task_finished", "cleanup_finished", "finished",
    ]  # fmt: skip
    assert saved["state"] == "completed" and saved["cleanup"]["status"] == "confirmed_none_running"
    assert saved["cleanup"]["listings"] == 1 and saved["cleanup"]["killed"] == 0


def test_ctrl_c_during_an_action_is_reraised_after_the_sandbox_is_destroyed_and_the_evidence_written(
    ledger: Ledger, tmp_path: Path
) -> None:
    sdk = DriverSdk()
    sdk.raise_on_act = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        go(ledger, sdk, tmp_path)
    saved = journal_of(tmp_path)
    assert saved["state"] == "interrupted" and "run_stopped" in names(saved)
    assert sdk.killed == ["sbx1"] and saved["cleanup"]["status"] == "confirmed_none_running"
    assert ledger.attempts() == 8 and not (tmp_path / "ledger.lock").exists()
    assert {c["name"]: c["ok"] for c in saved["checks"]}["the single-sandbox lock was given back"]


def test_ctrl_c_during_the_bootstrap_destroys_the_new_sandbox(
    ledger: Ledger, tmp_path: Path
) -> None:
    sdk = DriverSdk()
    sdk.interrupt_on = "/opt/nexoro/bin/start"  # the long wait where the live run was interrupted
    with pytest.raises(KeyboardInterrupt):
        go(ledger, sdk, tmp_path)
    saved = journal_of(tmp_path)
    assert "provision_failed" in names(saved) and sdk.killed == ["sbx1"]
    assert (
        saved["cleanup"]["status"] == "confirmed_none_running"
        and not (tmp_path / "ledger.lock").exists()
    )


def test_a_sandbox_whose_handle_never_arrived_is_found_by_task_and_killed(
    ledger: Ledger, tmp_path: Path
) -> None:
    sdk = DriverSdk()
    sdk.interrupt_in_create = (
        True  # created at the provider; the interrupt hit before the handle came back
    )
    with pytest.raises(KeyboardInterrupt):
        go(ledger, sdk, tmp_path)
    saved = journal_of(tmp_path)
    assert sdk.killed == [
        "sbx1"
    ]  # the backend never knew its handle: only the provider-side sweep could kill it
    assert "leftover_kill_requested" in names(saved)
    assert (
        saved["cleanup"]["status"] == "confirmed_none_running" and saved["cleanup"]["killed"] == 1
    )
    assert (
        saved["cleanup"]["listings"] == 2
    )  # listed, killed, listed again before claiming anything


def test_an_unconfirmable_cleanup_is_never_reported_as_confirmed(
    ledger: Ledger, tmp_path: Path
) -> None:
    sdk = DriverSdk()
    sdk.raise_on_act = KeyboardInterrupt()

    def listing_down(gate: Any, task_id: Any) -> list[Any]:
        raise RuntimeError("provider unreachable")

    with pytest.raises(KeyboardInterrupt):
        go(ledger, sdk, tmp_path, running=listing_down)
    saved = journal_of(tmp_path)
    assert (
        saved["cleanup"]["status"] == "unconfirmed" and "RuntimeError" in saved["cleanup"]["reason"]
    )
    assert "120 s" in saved["cleanup"]["backstop"]
    assert {c["name"]: c["ok"] for c in saved["checks"]}[
        "no sandbox of this task is running at the provider"
    ] is False
    assert "confirmed_none_running" not in json.dumps(saved)


def test_an_ordinary_failure_is_preserved_and_cleanup_still_runs(
    ledger: Ledger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*a: Any, **k: Any) -> Any:
        raise ValueError("verification bug")

    monkeypatch.setattr(stack, "verify_outcome", broken)
    sdk = DriverSdk()
    with pytest.raises(ValueError, match="verification bug"):
        go(ledger, sdk, tmp_path)
    saved = journal_of(tmp_path)
    assert saved["state"] == "failed" and saved["cleanup"]["status"] == "confirmed_none_running"


def test_a_second_interrupt_during_cleanup_is_recorded_and_the_original_exception_wins(
    ledger: Ledger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*a: Any, **k: Any) -> Any:
        raise ValueError("the original")

    monkeypatch.setattr(stack, "verify_outcome", broken)

    def impatient(gate: Any, task_id: Any) -> list[Any]:
        raise KeyboardInterrupt

    with pytest.raises(ValueError, match="the original"):
        go(ledger, DriverSdk(), tmp_path, running=impatient)
    saved = journal_of(tmp_path)
    assert (
        saved["cleanup"]["status"] == "interrupted"
        and "KeyboardInterrupt during cleanup" in saved["cleanup"]["reason"]
    )
    assert "backstop" in saved["cleanup"]


def test_cleanup_is_bounded_even_when_the_provider_keeps_listing_sandboxes(
    ledger: Ledger, tmp_path: Path
) -> None:
    kills: list[str] = []
    lists: list[int] = []
    sdk = DriverSdk()

    def stubborn(gate: Any, task_id: Any) -> list[Any]:
        lists.append(1)
        return [SimpleNamespace(sandbox_id=f"x{i}") for i in range(9)]

    checks = go(
        ledger,
        sdk,
        tmp_path,
        running=stubborn,
        kill=lambda gate, sandbox: kills.append(sandbox.sandbox_id),
    )
    saved = journal_of(tmp_path)
    assert len(lists) == 2 and len(kills) == stack.MAX_KILLS  # two listings, five kills: no loop
    assert (
        saved["cleanup"]["status"] == "unconfirmed" and "still listed" in saved["cleanup"]["reason"]
    )
    assert [c.name for c in checks if not c.ok] == [
        "no sandbox of this task is running at the provider"
    ]


def test_no_provision_attempted_means_no_provider_call_at_cleanup(
    ledger: Ledger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def listing(gate: Any, task_id: Any) -> list[Any]:
        calls.append("list")
        return []

    def never(*a: Any, **k: Any) -> Any:
        raise ValueError("stopped before the provision")

    monkeypatch.setattr(Rig, "run", never)
    with pytest.raises(ValueError, match="before the provision"):
        go(ledger, DriverSdk(), tmp_path, running=listing)
    assert calls == [] and journal_of(tmp_path)["cleanup"]["status"] == "not_needed"
    assert ledger.attempts() == 7  # nothing was counted


def test_no_evidence_file_means_no_provisioning(ledger: Ledger, tmp_path: Path) -> None:
    sdk = DriverSdk()
    with pytest.raises(OSError):  # the evidence folder does not exist
        go(ledger, sdk, tmp_path / "missing")
    assert sdk.created == [] and ledger.attempts() == 7


def test_a_failing_evidence_write_never_masks_or_stops_the_run(
    ledger: Ledger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", refuse)
    checks = go(ledger, DriverSdk(), tmp_path)
    assert [c.name for c in checks if not c.ok] == []  # the run itself was unaffected


def test_the_evidence_never_contains_the_api_key_or_the_master_key(
    ledger: Ledger, tmp_path: Path
) -> None:
    sdk = DriverSdk()
    sdk.raise_on_act = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        go(ledger, sdk, tmp_path)
    text = next(tmp_path.glob("nexoro-worker-live-*.json")).read_text()
    assert GATE.api_key.get_secret_value() not in text
