# ruff: noqa: E501
"""The live run's timeline (events), offline: structure, ordering, the last good event before a failure,
timeouts, cleanup, several sandboxes, redaction and survival of diagnostic or process failures."""

import json
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

from tests.live import test_e2b_browser_live as live
from tests.test_live_modes import World, planned, stub_sandboxes


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    return World(monkeypatch, tmp_path)


@pytest.fixture
def results(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> live.Results:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    return planned(2)


def on_disk(r: live.Results) -> list[dict[str, Any]]:
    return [json.loads(line) for line in r.events_path().read_text().splitlines()]


def kinds(r: live.Results, check: str) -> list[str]:
    return [e["type"] for e in r.events if e["check"] == check]


def test_a_normal_stage_has_started_then_completed_with_a_duration_run_id_and_utc_time(
    results: live.Results,
) -> None:
    live.stage(results, "root page", lambda: results.record("PASS", "ok"))
    started, done = [e for e in results.events if e["check"] == "root page"]
    assert (started["type"], done["type"]) == ("STARTED", "COMPLETED") and done["outcome"] == "PASS"
    assert done["seconds"] >= 0 and started["run"] == done["run"] == results.run_id
    assert started["ts"].endswith("+00:00")  # UTC
    assert (
        on_disk(results) == results.events
    )  # the append-only file and the report carry the same timeline
    assert (
        results.report()["events"] == results.events
        and results.report()["run_id"] == results.run_id
    )


def test_a_failure_keeps_the_last_good_event_before_it(results: live.Results) -> None:
    live.stage(results, "root page", lambda: results.record("PASS", "ok"))

    def boom() -> None:
        raise RuntimeError("provider said no")

    live.stage(results, "credentials", boom)
    failed = next(
        e for e in results.events if e["type"] == "FAILED" and e["check"] == "credentials"
    )
    assert failed["outcome"] == "ERROR" and "provider said no" in failed["detail"]
    assert failed["after"]["check"] == "root page" and failed["after"]["type"] == "COMPLETED"


def test_a_timeout_is_a_timeout_event_and_a_failed_check_without_exception_is_failed(
    results: live.Results,
) -> None:
    def slow() -> None:
        raise TimeoutError("limit")

    live.stage(results, "root page", slow)
    live.stage(results, "credentials", lambda: results.record("FAIL", "bad"))
    assert (
        kinds(results, "root page")[-1] == "TIMEOUT"
        and kinds(results, "credentials")[-1] == "FAILED"
    )


def test_a_blocked_stage_and_unreached_stages_are_skipped_events_with_the_reason(
    results: live.Results,
) -> None:
    live.stage(results, "cookie", lambda: results.record("FAIL", "no cookie"))
    live.stage(results, "second sandbox: cookie isolation", lambda: None, needs=("cookie",))
    blocked = results.events[-1]
    assert (
        blocked["type"] == "SKIPPED"
        and blocked["outcome"] == "NOT_TESTED"
        and "cookie" in blocked["detail"]
    )
    results.finalize("the run aborted: X")
    assert any(
        e["type"] == "SKIPPED" and e["check"] == "root page" and "aborted" in e["detail"]
        for e in results.events
    )


def test_a_cleanup_failure_is_recorded_and_the_original_failure_is_kept(
    results: live.Results,
) -> None:
    def boom() -> None:
        raise RuntimeError("the action")

    def cleanup() -> None:
        raise OSError("cleanup broke")

    live.stage(results, "root page", boom, cleanup=cleanup)
    cleanup_event = next(e for e in results.events if e["type"] == "CLEANUP")
    assert cleanup_event["outcome"] == "failed" and cleanup_event["detail"] == "OSError"
    final = results.events[-1]
    assert final["type"] == "FAILED" and "the action" in final["detail"]


def test_a_long_stage_emits_heartbeats_without_changing_its_result(results: live.Results) -> None:
    live.stage(results, "root page", lambda: time.sleep(0.15), heartbeat=0.03)
    beats = [e for e in results.events if e["type"] == "HEARTBEAT"]
    assert len(beats) >= 2 and all(e["check"] == "root page" for e in beats)
    assert results.status_of("root page") == "PASS"
    names = [e["type"] for e in results.events if e["check"] == "root page"]
    assert (
        names[0] == "STARTED" and names[-1] == "COMPLETED"
    )  # the thread stopped before the verdict


def test_the_events_of_two_sandboxes_carry_their_own_identifiers(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_sandboxes(monkeypatch)
    r = live.Results()
    plan = live.Plan(2)
    one = live.Box(world.cfg, world.ledger, b"m" * 32, r, plan)
    one.provision()
    first_id = one.handle
    one.destroy_and_confirm("one")
    two = live.Box(world.cfg, world.ledger, b"m" * 32, r, plan)
    two.provision()
    second_id = two.handle
    two.destroy_and_confirm("two")
    ids = [e["sandbox"] for e in r.events]
    assert first_id in ids and second_id in ids and first_id != second_id
    provision_events = [e for e in r.events if e["check"] == "provision"]
    assert [e["type"] for e in provision_events] == ["STARTED", "PROVIDER", "COMPLETED"] * 2
    cleanup = [e for e in r.events if e["type"] == "CLEANUP"]
    assert [e["outcome"] for e in cleanup] == ["destroy requested", "confirmed gone"] * 2


def test_a_refused_provision_is_a_failed_event_and_the_lock_is_still_released(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = live.Results()
    box = live.Box(world.cfg, world.ledger, b"m" * 32, r, live.Plan(1))

    def refuse(spec: Any) -> str:
        raise TimeoutError("provision timed out")

    monkeypatch.setattr(box.backend, "provision", refuse)
    with pytest.raises(TimeoutError):
        box.provision()
    assert [e["type"] for e in r.events if e["check"] == "provision"] == ["STARTED", "TIMEOUT"]
    assert not (world.tmp / "ledger.lock").exists()


def test_provider_state_changes_are_recorded_once_each(results: live.Results) -> None:
    from datetime import UTC, datetime, timedelta

    now = datetime(2026, 1, 1, tzinfo=UTC)
    clock = [now]
    ends = now + timedelta(seconds=20)
    polls = iter([True, True, False])

    class FakeBox:
        def running_at_provider(self) -> bool:
            return next(polls)

    box: Any = FakeBox()

    def sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)

    live.await_provider_kill(
        box, ends, results, sleep=lambda s: sleep(s + 10), now=lambda: clock[0]
    )
    states = [e["outcome"] for e in results.events if e["type"] == "PROVIDER"]
    assert states == ["running", "gone"]


def test_secrets_tokens_and_cookies_never_reach_the_timeline_or_its_file(
    results: live.Results,
) -> None:
    results.secrets.append("SUPERSECRETKEYVALUE")
    results.event(
        "FAILED",
        "x",
        outcome="Err",
        detail="boom SUPERSECRETKEYVALUE api_key=abc123 Authorization: Bearer tok999 Cookie: nexoro_probe=deadbeef token=zzz",
    )
    text = (
        json.dumps(results.events)
        + results.events_path().read_text()
        + json.dumps(results.report())
    )
    for leaked in ("SUPERSECRETKEYVALUE", "abc123", "tok999", "deadbeef", "zzz"):
        assert leaked not in text, leaked
    assert "[redacted]" in text


def test_a_failing_event_log_never_masks_the_real_failure(
    results: live.Results, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "open", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))

    def boom() -> None:
        raise RuntimeError("the real failure")

    live.stage(results, "root page", boom)  # must not raise the OSError, nor lose the verdict
    assert (
        results.status_of("root page") == "ERROR"
        and "the real failure" in results.checks["root page"]["reason"]
    )
    assert results.event_errors > 0


def test_the_timeline_survives_an_interrupt_on_disk(results: live.Results) -> None:
    live.stage(results, "root page", lambda: results.record("PASS", "ok"))

    def stop() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        live.stage(results, "credentials", stop)
    on_file = on_disk(results)
    assert on_file[-1]["type"] == "FAILED" and on_file[-1]["check"] == "credentials"
    assert "interrupted by KeyboardInterrupt" in on_file[-1]["detail"]
    assert {"STARTED", "COMPLETED"} <= {e["type"] for e in on_file if e["check"] == "root page"}


def test_a_full_run_leaves_a_run_started_and_completed_timeline(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_sandboxes(monkeypatch)
    r = live.Results()
    live.run_plan(world.cfg, world.ledger, r, live.Plan(2))
    run_events = [e for e in r.events if e["check"] == "run"]
    assert [e["type"] for e in run_events] == ["STARTED", "COMPLETED"]
    # The stubbed sandboxes never run the second-sandbox isolation checks or BRW-T2, so the run is
    # honestly incomplete; the timeline must say exactly what the report says.
    assert r.report()["validation_complete"] is False
    assert run_events[-1]["outcome"] == "complete=False"
    assert r.event_errors == 0
    assert all(e["type"] in live.EVENT_TYPES for e in r.events)


def test_an_aborted_run_records_one_failed_run_event_and_skips_what_was_not_reached(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def first(gate: Any, ledger: Any, master: bytes, r: Any, plan: Any) -> str:
        live.stage(r, "root page", lambda: r.record("PASS", "ok"))
        raise ZeroDivisionError("orchestration bug")

    monkeypatch.setattr(live, "first_sandbox", first)
    r = live.Results()
    with pytest.raises(ZeroDivisionError):
        live.run_plan(world.cfg, world.ledger, r, live.Plan(1))
    failed = [e for e in r.events if e["type"] == "FAILED" and e["check"] == "run"]
    assert (
        len(failed) == 1
        and failed[0]["outcome"] == "ZeroDivisionError"
        and failed[0]["after"]["check"] == "root page"
    )
    assert any(e["type"] == "SKIPPED" and e["check"] == "credentials" for e in r.events)
    assert on_disk(r)[-1]["type"] == "SKIPPED"
