# ruff: noqa: E501
"""The live validation's run modes, offline: sandbox 1 alone (ONE provision) and the full two-sandbox plan.
The provider is a fake SDK; the real Box, Plan, Ledger, run_plan and Results run unchanged."""

import functools
import json
import shutil
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.sandbox.e2b_backend import E2BBackend, E2BSettings, RunResult
from app.sandbox.live_gate import (
    FIRST_ONLY_ENV,
    PLAN_SANDBOXES,
    Ledger,
    LiveGateError,
    planned_sandboxes,
    require,
)
from tests.live import test_e2b_browser_live as live
from tests.test_e2b_backend import FakeSdk

ENV = {
    "NEXORO_E2B_API_KEY": "fake-key-not-real",
    "NEXORO_E2B_TEMPLATE": "nexoro-browser",
    "NEXORO_LIVE_E2B_APPROVED": "yes",
    "NEXORO_LIVE_DEPS_APPROVED": "yes",
    "NEXORO_LIVE_CAP_SET_BY_OWNER": "yes",
    "NEXORO_LIVE_TARGET_OWNER_CONFIRMED": "yes",
    "NEXORO_LIVE_SPEND_CAP_USD": "5",
    "NEXORO_LIVE_MAX_PROVISIONS": "3",
    "NEXORO_LIVE_SANDBOX_TIMEOUT": "300",
    "NEXORO_LIVE_TARGET_URL": "https://nexoro-synthetic-test.vercel.app/",
}


class World:
    """Everything the live test touches, replaced by local fakes (no network, no real ledger or results)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, attempts: int = 1) -> None:
        self.tmp = tmp_path
        self.sdk = FakeSdk()
        self.public: dict[str, Any] = {"allow_public_traffic": False}  # what the provider returns
        self.sdk.reply = RunResult(
            0, "", False
        )  # the live defect: the ping returns exit 0, empty output
        self.cfg = require(ENV, sandboxes=1)
        self.ledger = Ledger(tmp_path / "ledger.json", limit=3)
        (tmp_path / "ledger.json").write_text(json.dumps({"attempts": attempts, "at": 0}))
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        monkeypatch.setattr(live, "verify_target", lambda gate: None)
        monkeypatch.setattr(live, "verify_cookie_fixture", lambda gate: None)
        monkeypatch.setattr(live, "verify_download_fixture", lambda gate: None)
        monkeypatch.setattr(live, "verify_site_endpoints", lambda gate: None)
        monkeypatch.setattr(live, "LATE_SWEEP_SECONDS", 0)  # no waiting for a late sandbox offline
        monkeypatch.setattr(
            live,
            "make_backend",
            lambda gate, master: E2BBackend(
                E2BSettings(gate.api_key, gate.template, timeout_margin=60), master,
                sdk=self.sdk, resolver=lambda host: ["93.184.216.34"], environ={},
            ),
        )  # fmt: skip
        monkeypatch.setattr(live.Box, "provider_info", lambda box: self.info(box))
        monkeypatch.setattr(live.Box, "running_at_provider", lambda box: [])

    def info(self, box: Any) -> Any:
        start = datetime.now(UTC)
        return SimpleNamespace(
            started_at=start, end_at=start + timedelta(seconds=300),
            metadata={"task": str(box.spec.task_id), "attempt": "1", "policy": "p"},
            network={"allow_out": [box.gate.target_host], "deny_out": ["0.0.0.0/0"], "dns_servers": [], **self.public},
        )  # fmt: skip

    def attempts(self) -> int:
        return int(json.loads((self.tmp / "ledger.json").read_text())["attempts"])

    def rows(self) -> list[dict[str, str]]:
        found: list[dict[str, str]] = json.loads(
            (self.tmp / "nexoro-live-results.json").read_text()
        )["rows"]
        return found


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    return World(monkeypatch, tmp_path)


def run(world: World, plan: live.Plan) -> None:
    live.run_plan(world.cfg, world.ledger, live.Results(), plan)


# ---------------------------------------------------------------------------- mode selection


def test_the_mode_is_one_sandbox_only_when_asked_and_a_typo_never_selects_the_larger_plan() -> None:
    assert planned_sandboxes({}) == PLAN_SANDBOXES == 2
    assert planned_sandboxes({FIRST_ONLY_ENV: " YES "}) == 1
    for typo in ("true", "1", "y", "no", "first"):
        with pytest.raises(LiveGateError, match="live_first_sandbox_only_invalid"):
            planned_sandboxes({FIRST_ONLY_ENV: typo})


def test_the_live_gate_still_applies_to_the_single_sandbox_mode() -> None:
    with pytest.raises(LiveGateError, match="live_api_key_missing"):
        require({**ENV, "NEXORO_E2B_API_KEY": ""}, sandboxes=1)
    with pytest.raises(LiveGateError, match="live_account_cap_unconfirmed"):
        require({**ENV, "NEXORO_LIVE_CAP_SET_BY_OWNER": ""}, sandboxes=1)


# ---------------------------------------------------------------------------- one provision at most


def test_single_mode_provisions_exactly_one_sandbox_and_records_the_failure_evidence_and_cleanup(
    world: World,
) -> None:
    with pytest.raises(AssertionError, match="security-relevant"):
        run(world, live.Plan(1))
    assert len(world.sdk.created) == 1 and len(world.sdk.killed) == 1  # one provision, destroyed
    assert world.attempts() == 2  # 1 + exactly one more
    assert not (world.tmp / "ledger.lock").exists()  # the lock was released
    names = [row["name"] for row in world.rows()]
    assert names.index(live.PING) < names.index(
        "state: status word"
    )  # outcome first, then evidence
    assert {"state: paths", "state: processes", "state: act as driver, stderr merged"} <= set(names)
    assert any(
        n.startswith("15 sandbox 1: destroyed") for n in names
    )  # cleanup confirmed after the failure
    aborted = names.index("the run aborted")
    assert all(n.startswith("check ") for n in names[aborted + 1 :])  # then every unreached check
    assert len(names[aborted + 1 :]) == len(live.FIRST_STAGES)
    assert not any(n.startswith(("16", "17", "18")) for n in names)  # no second-sandbox check ran


def test_a_sandbox_1_failure_prevents_any_second_sandbox_even_in_the_full_plan(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def must_not_run(*a: Any, **k: Any) -> None:
        raise AssertionError("sandbox 2 started")

    monkeypatch.setattr(live, "second_sandbox", must_not_run)
    with pytest.raises(AssertionError, match="security-relevant"):
        run(world, live.Plan(2))
    assert len(world.sdk.created) == 1 and world.attempts() == 2


def test_the_plan_refuses_a_second_sandbox_before_it_touches_the_ledger_or_the_provider(
    world: World,
) -> None:
    plan = live.Plan(1)
    first = live.Box(world.cfg, world.ledger, b"m" * 32, live.Results(), plan)
    first.provision()
    first.destroy_and_confirm("one")
    second = live.Box(world.cfg, world.ledger, b"m" * 32, live.Results(), plan)
    with pytest.raises(AssertionError, match="budget"):
        second.provision()
    assert (
        len(world.sdk.created) == 1 and world.attempts() == 2
    )  # nothing was consumed by the refusal


def test_single_mode_cannot_start_without_ledger_room_and_creates_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    w = World(monkeypatch, tmp_path, attempts=3)
    with pytest.raises(pytest.fail.Exception, match="live_attempts_insufficient"):
        run(w, live.Plan(1))
    assert w.sdk.created == [] and w.attempts() == 3


# ---------------------------------------------------------------------------- full mode unchanged


def stub_sandboxes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def first(gate: Any, ledger: Any, master: bytes, r: Any, plan: Any) -> str:
        calls.append("first")
        for name in live.FIRST_STAGES:
            live.stage(r, name, lambda: None)
        return "handle-1"

    def second(gate: Any, ledger: Any, handle: str, master: bytes, r: Any, plan: Any) -> None:
        calls.append(f"second:{handle}")
        for name in live.SECOND_STAGES:
            live.stage(r, name, lambda: None)

    monkeypatch.setattr(live, "first_sandbox", first)
    monkeypatch.setattr(live, "second_sandbox", second)
    return calls


def test_the_full_plan_still_runs_both_sandboxes_in_order_and_records_its_not_tested_rows(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = stub_sandboxes(monkeypatch)
    run(world, live.Plan(2))
    assert calls == [
        "first"
    ]  # the first sandbox runs the second beside itself (test_s3_t16_offline)
    skipped = [row["name"] for row in world.rows() if row["status"] == "SKIPPED"]
    assert skipped == [live.BRW_T2]
    unreached = [row["name"] for row in world.rows() if row["status"] == "NOT_TESTED"]
    assert len(unreached) == 2 and all(
        "second sandbox" in n for n in unreached
    )  # the stub ran none: say so


def test_single_mode_runs_only_the_first_sandbox_and_says_the_second_was_not_tested(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = stub_sandboxes(monkeypatch)
    run(world, live.Plan(1))
    assert calls == ["first"]
    skipped = [row["name"] for row in world.rows() if row["status"] == "SKIPPED"]
    assert len(skipped) == 3 and any("second sandbox" in name for name in skipped)


def test_the_full_plan_needs_ledger_room_for_both_sandboxes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    w = World(
        monkeypatch, tmp_path, attempts=2
    )  # one left: enough for single mode, not for the full plan
    stub_sandboxes(monkeypatch)
    with pytest.raises(pytest.fail.Exception, match="live_attempts_insufficient"):
        run(w, live.Plan(2))
    run(w, live.Plan(1))  # the same ledger does allow single mode


# ---------------------------------------------------------------------------- defect found while building this


def test_a_refused_provision_never_deletes_the_lock_of_another_running_sandbox(
    world: World,
) -> None:
    (world.tmp / "ledger.lock").write_text(
        '{"pid": 4242}'
    )  # another process holds the single-sandbox lock
    with pytest.raises(LiveGateError, match="live_sandbox_already_running"):
        run(world, live.Plan(1))
    assert (world.tmp / "ledger.lock").exists()  # it was NOT released by the run that was refused
    assert world.sdk.created == [] and world.attempts() == 1


# ---------------------------------------------------------------------------- lock ownership


def test_only_the_instance_that_took_the_lock_can_release_it(tmp_path: Path) -> None:
    mine, other = Ledger(tmp_path / "l.json", 3), Ledger(tmp_path / "l.json", 3)
    mine.acquire()
    with pytest.raises(LiveGateError, match="live_sandbox_already_running"):
        other.acquire()  # refused ...
    other.release()  # ... and a refused run releasing must not delete the holder's lock
    assert (tmp_path / "l.lock").exists()
    mine.release()
    assert not (tmp_path / "l.lock").exists()
    other.acquire()  # and it is free again afterwards
    other.release()


def test_a_lock_replaced_by_hand_is_never_removed_by_the_run_that_lost_it(tmp_path: Path) -> None:
    first, second = Ledger(tmp_path / "l.json", 3), Ledger(tmp_path / "l.json", 3)
    first.acquire()
    (tmp_path / "l.lock").unlink()  # the owner removed a "stale" lock by hand ...
    second.acquire()  # ... and another run legitimately took it
    first.release()  # the first run finishes late: it must not delete the second run's lock
    assert (tmp_path / "l.lock").exists()
    second.release()
    assert not (tmp_path / "l.lock").exists()


def test_release_is_safe_twice_without_acquire_and_on_an_unreadable_lock(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "l.json", 3)
    ledger.release()  # never acquired
    ledger.acquire()
    ledger.release()
    ledger.release()  # twice
    (tmp_path / "l.lock").write_text("not json")  # someone else's, unreadable: not provably ours
    ledger.release()
    assert (tmp_path / "l.lock").exists()


def test_a_failure_while_counting_the_attempt_gives_the_lock_back_and_counts_nothing(
    tmp_path: Path,
) -> None:
    broken = tmp_path / "counter"
    broken.mkdir()  # the counter file cannot be written: a directory sits where it should be
    ledger = Ledger(broken, 3)
    with pytest.raises(OSError):  # noqa: PT011 - any OS-level write failure
        ledger.acquire()
    assert not (
        tmp_path / "counter.lock"
    ).exists()  # no orphan lock that would block every later run


def test_only_one_of_many_concurrent_runs_gets_the_lock_and_the_losers_cannot_free_it(
    tmp_path: Path,
) -> None:
    import threading

    ledgers = [Ledger(tmp_path / "l.json", 3) for _ in range(8)]
    barrier, won, refused = threading.Barrier(8), [], []

    def attempt(ledger: Ledger) -> None:
        barrier.wait()
        try:
            ledger.acquire()
            won.append(ledger)
        except LiveGateError:
            refused.append(ledger)

    threads = [threading.Thread(target=attempt, args=(ledger,)) for ledger in ledgers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(won) == 1 and len(refused) == 7
    assert won[0].attempts() == 1  # one attempt counted, not eight
    for loser in refused:
        loser.release()
    assert (tmp_path / "l.lock").exists()  # none of the losers could free it
    won[0].release()
    assert not (tmp_path / "l.lock").exists()


def test_the_lock_follows_the_box_through_a_provision_failure(world: World) -> None:
    from app.sandbox.e2b_backend import EnvironmentFault

    def failing_create(**kw: Any) -> str:
        raise EnvironmentFault("environment_provision_failed")

    world.sdk.create = failing_create  # type: ignore[method-assign]
    with pytest.raises(EnvironmentFault):
        run(world, live.Plan(1))
    assert not (world.tmp / "ledger.lock").exists() and world.attempts() == 2


def test_a_cleanup_failure_still_releases_the_lock_and_does_not_hide_the_ping_failure_row(
    world: World,
) -> None:
    world.sdk.kill_error = "environment_cleanup_failed"  # the provider refuses to kill
    with pytest.raises(Exception):  # noqa: B017, PT011 - the cleanup fault replaces the abort in flight
        run(world, live.Plan(1))
    assert not (world.tmp / "ledger.lock").exists()  # the lock was still released
    assert live.PING in [row["name"] for row in world.rows()]  # the evidence was on disk before it


def test_a_run_refused_because_another_holds_the_lock_leaves_it_to_its_owner(world: World) -> None:
    owner = Ledger(world.tmp / "ledger.json", 3)
    owner.acquire()  # another run, with its own ledger instance
    with pytest.raises(LiveGateError, match="live_sandbox_already_running"):
        run(world, live.Plan(1))
    assert (world.tmp / "ledger.lock").exists() and world.sdk.created == []
    owner.release()  # the owner's token still matches: only it can remove the lock
    assert not (world.tmp / "ledger.lock").exists()


# ---------------------------------------------------------------------------- provider read-back: public traffic


@pytest.mark.parametrize(
    ("network", "status"),
    [
        ({"allow_public_traffic": False}, "PASS"),
        ({"allow_public_traffic": True}, "FAIL"),
        ({}, "INCONCLUSIVE"),  # the key is missing
        ({"allow_public_traffic": None}, "INCONCLUSIVE"),
        ({"allow_public_traffic": 0}, "INCONCLUSIVE"),  # only an explicit False passes
        ({"allow_public_traffic": "false"}, "INCONCLUSIVE"),
        (None, "INCONCLUSIVE"),  # no configuration at all
        ("0.0.0.0/0 text", "INCONCLUSIVE"),  # an unexpected shape
        (
            SimpleNamespace(allow_public_traffic=False),
            "PASS",
        ),  # an object form is read the same way
        (SimpleNamespace(allow_public_traffic=True), "FAIL"),
    ],
)
def test_only_an_explicit_false_passes_and_a_missing_value_is_reported_as_unverified(
    network: Any, status: str
) -> None:
    got, detail = live.public_traffic_verdict(network)
    assert got == status
    if status == "INCONCLUSIVE":
        assert "UNVERIFIED" in detail  # never silently treated as a pass


def test_a_provider_that_reports_public_traffic_false_is_recorded_as_a_pass_before_the_ping(
    world: World,
) -> None:
    with pytest.raises(AssertionError, match="security-relevant"):  # the fake still fails the ping
        run(world, live.Plan(1))
    rows = {row["name"]: row["status"] for row in world.rows()}
    names = list(rows)
    assert rows[live.PUBLIC_TRAFFIC] == "PASS"
    assert names.index(live.PUBLIC_TRAFFIC) < names.index(live.PING)


def test_a_provider_that_reports_public_traffic_true_stops_the_run_before_anything_else_but_cleans_up(
    world: World,
) -> None:
    world.public = {"allow_public_traffic": True}
    with pytest.raises(AssertionError, match="allow_public_traffic"):
        run(world, live.Plan(1))
    rows = {row["name"]: row["status"] for row in world.rows()}
    assert rows[live.PUBLIC_TRAFFIC] == "FAIL"
    assert live.PING not in rows  # nothing after the failed check ran
    assert any(
        name.startswith("15 sandbox 1: destroyed") for name in rows
    )  # cleanup still confirmed
    assert len(world.sdk.created) == 1 and len(world.sdk.killed) == 1
    assert not (world.tmp / "ledger.lock").exists()


def test_a_provider_that_omits_the_value_is_reported_unverified_and_the_run_continues(
    world: World,
) -> None:
    world.public = {}
    with pytest.raises(
        AssertionError, match="security-relevant"
    ):  # the later (ping) failure, as before
        run(world, live.Plan(1))
    rows = {row["name"]: row for row in world.rows()}
    assert rows[live.PUBLIC_TRAFFIC]["status"] == "INCONCLUSIVE"
    assert "UNVERIFIED" in rows[live.PUBLIC_TRAFFIC]["detail"]
    assert live.PING in rows  # an unverified read-back does not burn the single provision


# ---------------------------------------------------------------------------- the abort row names the action


def stub_first_sandbox_failing_on(monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    """A first sandbox that provisions for real (fake SDK), then fails inside ``Box.act`` on ``tool``."""
    from app.sandbox.e2b_backend import EnvironmentFault

    def first(gate: Any, ledger: Any, master: bytes, r: Any, plan: Any) -> str:
        box = live.Box(gate, ledger, master, r, plan)
        box.provision()

        def act(action: dict[str, Any]) -> dict[str, Any]:
            if action["tool"] == tool:
                raise EnvironmentFault("navigation_timeout")
            return {"ok": True}

        box.env = SimpleNamespace(act=act)  # type: ignore[assignment]
        try:
            box.act({"tool": "browser.snapshot", "url": "https://secret.example/x"})
            box.act({"tool": tool, "ref": "r9", "text": "typed secret"})
            return box.handle
        finally:
            box.destroy_and_confirm("15 sandbox 1")

    monkeypatch.setattr(live, "first_sandbox", first)


def test_an_aborted_run_names_the_action_that_failed_and_still_cleans_up(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_first_sandbox_failing_on(monkeypatch, "browser.back")
    with pytest.raises(Exception, match="navigation_timeout"):  # noqa: B017, PT011
        run(world, live.Plan(1))
    abort = next(row for row in world.rows() if row["name"] == "the run aborted")
    assert "navigation_timeout" in abort["detail"] and "[during browser.back]" in abort["detail"]
    assert "secret" not in abort["detail"] and "r9" not in abort["detail"]  # the tool name only
    assert any(row["name"].startswith("15 sandbox 1: destroyed") for row in world.rows())
    assert not (world.tmp / "ledger.lock").exists() and len(world.sdk.killed) == 1


def test_a_refusal_the_test_catches_itself_is_never_blamed_for_a_later_unrelated_abort(
    world: World,
) -> None:
    """Seen live: the abort row said "[during browser.upload]" for a failure of the inspection check."""
    from app.sandbox.e2b_backend import EnvironmentFault

    def act(action: dict[str, Any]) -> dict[str, Any]:
        if action["tool"] == "browser.upload":
            raise EnvironmentFault("action_refused")
        return {"ok": True}

    r = live.Results()
    box = live.Box(world.cfg, world.ledger, b"m" * 32, r, live.Plan(1))
    box.provision()
    box.env = SimpleNamespace(act=act)  # type: ignore[assignment]
    assert (
        live.fault(lambda: box.act({"tool": "browser.upload"})) == "action_refused"
    )  # caught by the test
    live.record_abort(r, AssertionError("security-relevant check failed: the inspection"))
    abort = world.rows()[-1]
    assert abort["name"] == "the run aborted" and "[during" not in abort["detail"]
    box.destroy_and_confirm("one")


# ---------------------------------------------------------------------------- fault-isolated stages and accounting


def planned(plan_size: int = 1) -> live.Results:
    r = live.Results()
    live.plan_checks(r, live.Plan(plan_size))
    return r


def test_the_first_independent_stage_raising_does_not_stop_the_later_ones() -> None:
    r = planned(2)

    def boom() -> None:
        raise RuntimeError("provider hiccup")

    live.stage(r, "root page", boom)
    live.stage(r, "credentials", lambda: r.record("PASS", "later check"))
    assert r.status_of("root page") == "ERROR" and r.status_of("credentials") == "PASS"
    assert "stage 'root page' raised" in [x["name"] for x in r.rows]


def test_a_dependent_stage_is_not_run_without_its_prerequisite_and_says_why() -> None:
    r = planned(2)
    ran: list[str] = []
    live.stage(r, "cookie", lambda: r.record("FAIL", "cookie not set"))
    live.stage(r, "second sandbox: cookie isolation", lambda: ran.append("x"), needs=("cookie",))
    assert ran == [] and r.status_of("cookie") == "FAIL"
    dependent = r.checks["second sandbox: cookie isolation"]
    assert dependent["status"] == "NOT_TESTED" and "cookie" in dependent["reason"]
    assert not r.report()["validation_complete"]


def test_a_dependent_stage_runs_when_its_prerequisite_passed() -> None:
    r = planned(2)
    ran: list[str] = []
    live.stage(r, "cookie", lambda: r.record("PASS", "cookie set"))
    live.stage(r, "second sandbox: cookie isolation", lambda: ran.append("x"), needs=("cookie",))
    assert ran == ["x"]


def test_cleanup_runs_when_the_action_raises_and_its_own_failure_keeps_the_original_failure() -> (
    None
):
    r = planned(1)
    cleaned: list[str] = []

    def boom() -> None:
        raise RuntimeError("the action")

    def cleanup() -> None:
        cleaned.append("done")
        raise OSError("cleanup broke")

    live.stage(r, "root page", boom, cleanup=cleanup)
    assert cleaned == ["done"]
    names = {x["name"]: x for x in r.rows}
    assert "the action" in names["stage 'root page' raised"]["detail"]
    assert "cleanup broke" in names["stage 'root page' cleanup failed"]["detail"]
    assert (
        r.checks["root page"]["status"] == "ERROR"
        and "the action" in r.checks["root page"]["reason"]
    )


def test_a_cleanup_failure_after_a_clean_action_is_an_error_not_a_pass() -> None:
    r = planned(1)

    def cleanup() -> None:
        raise OSError("cleanup broke")

    live.stage(r, "root page", lambda: r.record("PASS", "x"), cleanup=cleanup)
    assert r.status_of("root page") == "ERROR"


def test_a_timeout_is_recorded_as_timeout_never_error_or_pass() -> None:
    r = planned(1)

    def slow() -> None:
        raise TimeoutError("took too long")

    live.stage(r, "root page", slow)
    assert r.status_of("root page") == "TIMEOUT" and r.rows[-1]["status"] == "TIMEOUT"
    assert not r.report()["validation_complete"]


def test_an_interrupt_ends_the_stage_as_error_and_propagates() -> None:
    r = planned(1)

    def stop() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        live.stage(r, "root page", stop)
    assert r.status_of("root page") == "ERROR" and r.current == ""


def test_every_manifest_entry_appears_exactly_once_and_the_counts_match() -> None:
    r = planned(1)
    live.stage(r, "root page", lambda: r.record("PASS", "a"))
    live.stage(r, "credentials", lambda: r.record("FAIL", "b"))
    live.stage(r, "interaction", lambda: r.record("INCONCLUSIVE", "c"))
    r.finalize("aborted")
    r.finalize("again")  # idempotent: no duplicate rows
    report = r.report()
    names = [c["name"] for c in report["checks"]]
    assert len(names) == len(set(names)) == report["total_planned"]
    assert set(names) == {*live.FIRST_STAGES, *live.SECOND_STAGES, live.BRW_T2}
    assert sum(report["summary"].values()) == report["total_planned"]
    assert sum(report["row_summary"].values()) == len(report["rows"])
    assert report["summary"]["PASS"] == 1 and report["summary"]["FAIL"] == 1
    assert report["summary"]["INCONCLUSIVE"] == 1
    assert (
        report["summary"]["SKIPPED"] == 3
    )  # the two second-sandbox checks and BRW-T2, all optional here
    assert report["summary"]["NOT_TESTED"] == len(live.FIRST_STAGES) - 3
    not_tested_rows = [x for x in r.rows if x["status"] == "NOT_TESTED"]
    assert len(not_tested_rows) == report["summary"]["NOT_TESTED"]


def test_validation_is_complete_only_when_every_required_check_ran_and_nothing_failed() -> None:
    r = planned(1)
    for name in live.FIRST_STAGES:
        live.stage(r, name, lambda: r.record("PASS", "ok"))
    r.finalize()
    report = r.report()
    assert (
        report["validation_complete"] and report["summary"]["SKIPPED"] == 3
    )  # optional skips never block it
    missing = planned(1)
    live.stage(missing, "root page", lambda: missing.record("PASS", "ok"))
    missing.finalize()
    assert not missing.report()["validation_complete"]  # a required check was never reached
    failed = planned(1)
    for name in live.FIRST_STAGES:
        live.stage(
            failed,
            name,
            functools.partial(failed.record, "FAIL" if name == "cookie" else "PASS", "row"),
        )
    assert not failed.report()["validation_complete"]


def test_a_skipped_optional_check_is_not_a_missing_required_one() -> None:
    r = planned(1)
    skipped = r.checks["second sandbox: cookie isolation"]
    assert skipped["status"] == "SKIPPED" and skipped["required"] is False and skipped["reason"]
    assert (
        r.checks["root page"]["required"] is True
        and r.checks["root page"]["status"] == "NOT_TESTED"
    )


def test_an_unexpected_orchestration_exception_still_writes_a_truthful_incomplete_report(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def first(gate: Any, ledger: Any, master: bytes, r: Any, plan: Any) -> str:
        live.stage(r, "root page", lambda: r.record("PASS", "root ok"))
        r.set_check("credentials", "RUNNING")  # the orchestration dies while a check is in flight
        raise ZeroDivisionError("orchestration bug")

    monkeypatch.setattr(live, "first_sandbox", first)
    with pytest.raises(ZeroDivisionError):
        run(world, live.Plan(1))
    saved = json.loads((world.tmp / "nexoro-live-results.json").read_text())
    by = {c["name"]: c for c in saved["checks"]}
    assert by["root page"]["status"] == "PASS"
    assert by["credentials"]["status"] == "ERROR"  # interrupted, not silently dropped
    assert (
        by["interaction"]["status"] == "NOT_TESTED"
        and "ZeroDivisionError" in by["interaction"]["reason"]
    )
    assert saved["validation_complete"] is False
    assert sum(saved["summary"].values()) == saved["total_planned"]


def test_every_stage_label_used_in_the_live_file_is_declared() -> None:
    import ast

    src = Path(live.__file__).read_text(encoding="utf-8")
    used = {
        n.args[1].value
        for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.Call)
        and getattr(n.func, "id", "") == "stage"
        and len(n.args) > 1
        and isinstance(n.args[1], ast.Constant)
    }
    assert used == set(live.FIRST_STAGES) | set(live.SECOND_STAGES)


class _Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


def _kill_box(gone_after: float, clock: _Clock, ends_at: datetime) -> Any:
    class B:
        def running_at_provider(self) -> bool:
            return (clock.t - ends_at).total_seconds() < gone_after

    return B()


def test_the_provider_kill_passes_when_the_sandbox_is_gone_after_its_end_time() -> None:
    clock = _Clock()
    ends = clock.t + timedelta(seconds=30)
    r = live.Results()
    live.await_provider_kill(_kill_box(5, clock, ends), ends, r, sleep=clock.sleep, now=clock.now)
    assert r.rows[-1]["status"] == "PASS"


def test_the_provider_kill_fails_when_the_sandbox_outlives_the_grace_period() -> None:
    clock = _Clock()
    ends = clock.t + timedelta(seconds=30)
    r = live.Results()
    live.await_provider_kill(
        _kill_box(10_000, clock, ends), ends, r, sleep=clock.sleep, now=clock.now
    )
    assert r.rows[-1]["status"] == "FAIL"


# ---------------------------------------------------------------------------- manifest reconciliation

REQUIRED_FIRST = [
    "root page", "credentials", "interaction", "redirects and links", "ip literals",
    "network probes and DNS", "browser policy", "process inspection", "cookie", "runaway page",
    "provider kill at timeout",
]  # fmt: skip
SECOND = ["second sandbox: cookie isolation", "second sandbox: cross-environment credential"]


def test_the_manifest_is_exactly_fourteen_unique_checks_with_the_declared_classification() -> None:
    assert list(live.FIRST_STAGES) == REQUIRED_FIRST and list(live.SECOND_STAGES) == SECOND
    full = planned(2).checks
    assert len(full) == 14 == len({*REQUIRED_FIRST, *SECOND, live.BRW_T2})
    assert [n for n, c in full.items() if not c["required"]] == [live.BRW_T2]
    assert all(c["status"] == "NOT_TESTED" for n, c in full.items() if c["required"])
    single = planned(1).checks
    assert len(single) == 14  # the same inventory in both modes
    assert sorted(n for n, c in single.items() if not c["required"]) == sorted(
        [*SECOND, live.BRW_T2]
    )
    assert {n: c["status"] for n, c in single.items() if not c["required"]} == dict.fromkeys(
        [*SECOND, live.BRW_T2], "SKIPPED"
    )
    assert all(c["reason"] for c in single.values())


def test_a_required_check_can_never_be_skipped() -> None:
    r = live.Results()
    with pytest.raises(ValueError, match="cannot be SKIPPED"):
        r.plan("x", "covers", status="SKIPPED")
    r.plan("y", "covers")
    with pytest.raises(ValueError, match="cannot be SKIPPED"):
        r.set_check("y", "SKIPPED", "to look complete")


def test_semantics_skipped_is_by_mode_not_tested_is_by_failure_inconclusive_is_executed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_sandboxes(monkeypatch)
    run(world, live.Plan(1))
    saved = json.loads((world.tmp / "nexoro-live-results.json").read_text())
    by = {c["name"]: c["status"] for c in saved["checks"]}
    assert sorted(n for n, s in by.items() if s == "SKIPPED") == sorted([*SECOND, live.BRW_T2])
    assert "NOT_TESTED" not in by.values() and saved["validation_complete"] is True
    r = planned(2)
    live.stage(r, "cookie", lambda: r.record("INCONCLUSIVE", "weak evidence"))
    assert r.status_of("cookie") == "INCONCLUSIVE"  # executed, not skipped and not untested
    live.stage(r, SECOND[0], lambda: None, needs=("cookie",))
    assert r.status_of(SECOND[0]) == "NOT_TESTED"  # required, prevented by a prerequisite


def test_the_results_file_counts_match_its_checks_and_rows_and_each_check_is_unique(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_sandboxes(monkeypatch)
    run(world, live.Plan(2))
    saved = json.loads((world.tmp / "nexoro-live-results.json").read_text())
    assert set(saved) == {
        "total_planned",
        "validation_complete",
        "summary",
        "row_summary",
        "checks",
        "rows",
        "run_id",
        "events_file",
        "event_errors",
        "events",
        "s3_t16",
        "s3_t16_verdict",
    }
    names = [c["name"] for c in saved["checks"]]
    assert len(names) == len(set(names)) == saved["total_planned"] == 14
    for status, count in saved["summary"].items():
        assert count == sum(1 for c in saved["checks"] if c["status"] == status)
    for status, count in saved["row_summary"].items():
        assert count == sum(1 for x in saved["rows"] if x["status"] == status)
    assert isinstance(saved["rows"], list) and all(
        {"status", "name", "detail"} <= set(x) for x in saved["rows"]
    )
    assert world.rows() == saved["rows"]


@pytest.mark.parametrize("bad", ["FAIL", "ERROR", "TIMEOUT", "NOT_TESTED", "RUNNING"])
def test_validation_complete_is_false_while_any_required_check_is_in_a_bad_state(bad: str) -> None:
    r = planned(1)
    for name in live.FIRST_STAGES:
        live.stage(r, name, lambda: r.record("PASS", "ok"))
    r.finalize()
    assert r.report()["validation_complete"] is True
    r.checks["cookie"]["status"] = bad
    assert r.report()["validation_complete"] is False
    r.checks["cookie"]["status"] = "PASS"
    r.checks[live.BRW_T2]["status"] = bad  # an optional check does not block completion
    assert r.report()["validation_complete"] is True


# ---------------------------------------------------------------------------- H6: cookie isolation fixture


class FakeBrowser:
    """The cookie semantics of sandbox_template/synthetic_site/cookie-*.html over one cookie jar per sandbox."""

    def __init__(self, jar: dict[str, str] | None = None, *, cookies_work: bool = True) -> None:
        self.jar: dict[str, str] = {} if jar is None else jar
        self.cookies_work = cookies_work
        self.page = ""
        self.fail_on: str | None = None

    def act(self, action: dict[str, Any]) -> dict[str, Any]:
        if action["tool"] == self.fail_on:
            raise RuntimeError("browser exploded")
        if action["tool"] == "browser.navigate":
            self.page = action["url"]
            return {"ok": True}
        url, _, query = self.page.partition("?")
        n = query.removeprefix("n=")
        if url.endswith("cookie-set.html"):
            if self.cookies_work:
                self.jar["nexoro_probe"] = n
            ok = self.jar.get("nexoro_probe") == n
            return {"text": f"NEXORO-COOKIE-WAS-SET {n}" if ok else "NEXORO-COOKIE-NOT-SET"}
        if self.cookies_work:
            self.jar["nexoro_ctl"] = n
        probe = self.jar.get("nexoro_probe")
        word = "PRESENT" if probe == n else "OTHER" if probe else "ABSENT"
        control = (
            f"NEXORO-CONTROL-OK {n}"
            if self.jar.get("nexoro_ctl") == n
            else "NEXORO-CONTROL-MISSING"
        )
        return {"text": f"NEXORO-COOKIE-{word} {n} {control}"}


REAL_VERIFY = live.verify_cookie_fixture  # captured before the World fixture stubs it
BASE = "https://synthetic.example/"


def run_cookie_stages(r: live.Results, first: FakeBrowser, second: FakeBrowser) -> None:
    live.stage(r, "cookie", lambda: live.cookie_established(r, first.act, BASE))
    live.stage(
        r,
        "second sandbox: cookie isolation",
        lambda: live.cookie_isolated(r, second.act, BASE),
        needs=("cookie",),
    )


def test_a_cookie_is_established_detected_and_absent_in_a_fresh_second_sandbox() -> None:
    r = planned(2)
    first = FakeBrowser()
    run_cookie_stages(r, first, FakeBrowser())  # a fresh jar
    assert first.jar["nexoro_probe"] == r.nonce  # the cookie really existed
    assert (
        r.status_of("cookie") == "PASS"
        and r.status_of("second sandbox: cookie isolation") == "PASS"
    )


def test_an_inherited_cookie_is_a_fail_not_a_pass() -> None:
    r = planned(2)
    shared: dict[str, str] = {}
    run_cookie_stages(r, FakeBrowser(shared), FakeBrowser(shared))
    assert r.status_of("second sandbox: cookie isolation") == "FAIL"


def test_a_cookie_that_could_not_be_set_never_yields_an_isolation_pass() -> None:
    r = planned(2)
    run_cookie_stages(r, FakeBrowser(cookies_work=False), FakeBrowser())
    assert r.status_of("cookie") == "FAIL"
    isolation = r.checks["second sandbox: cookie isolation"]
    assert isolation["status"] == "NOT_TESTED" and "cookie" in isolation["reason"]


def test_a_second_sandbox_whose_cookies_do_not_work_is_inconclusive_never_pass() -> None:
    r = planned(2)
    run_cookie_stages(r, FakeBrowser(), FakeBrowser(cookies_work=False))
    assert r.status_of("second sandbox: cookie isolation") == "INCONCLUSIVE"


def test_a_page_that_never_echoes_this_runs_nonce_cannot_pass() -> None:
    r = planned(2)
    first = FakeBrowser()
    live.stage(r, "cookie", lambda: live.cookie_established(r, first.act, BASE))

    class Stale(FakeBrowser):
        def act(self, action: dict[str, Any]) -> dict[str, Any]:
            return {
                "text": "NEXORO-COOKIE-ABSENT deadbeef00000000 NEXORO-CONTROL-OK deadbeef00000000"
            }

    stale = Stale()
    live.stage(
        r,
        "second sandbox: cookie isolation",
        lambda: live.cookie_isolated(r, stale.act, BASE),
        needs=("cookie",),
    )
    assert r.status_of("second sandbox: cookie isolation") == "INCONCLUSIVE"


def test_a_cookie_inspection_failure_is_an_error_and_blocks_the_isolation_check() -> None:
    r = planned(2)
    first = FakeBrowser()
    first.fail_on = "browser.snapshot"
    run_cookie_stages(r, first, FakeBrowser())
    assert r.status_of("cookie") == "ERROR"
    assert r.status_of("second sandbox: cookie isolation") == "NOT_TESTED"
    assert not r.report()["validation_complete"]


def test_the_rows_never_contain_page_text_or_the_cookie_value() -> None:
    r = planned(2)
    run_cookie_stages(r, FakeBrowser(), FakeBrowser())
    assert all(r.nonce not in x["detail"] and "NEXORO-COOKIE" not in x["detail"] for x in r.rows)


def test_the_fixture_pages_carry_exactly_the_markers_the_verdicts_look_for() -> None:
    site = Path(live.__file__).parents[2] / "sandbox_template" / "synthetic_site"
    set_page = (site / "cookie-set.html").read_text(encoding="utf-8")
    check_page = (site / "cookie-check.html").read_text(encoding="utf-8")
    for page in (set_page, check_page):
        assert live.COOKIE_FIXTURE in page and "location.search" in page
    assert "NEXORO-COOKIE-WAS-SET" in set_page and "NEXORO-COOKIE-NOT-SET" in set_page
    for marker in (
        "NEXORO-COOKIE-",
        "PRESENT",
        "ABSENT",
        "OTHER",
        "NEXORO-CONTROL-OK",
        "nexoro_ctl",
    ):
        assert marker in check_page


def test_the_cookie_fixture_is_checked_on_the_target_before_any_sandbox_exists(
    world: World,
) -> None:
    seen: list[str] = []

    def good(url: str) -> tuple[int, str]:
        seen.append(url)
        return 200, f"<head>{live.COOKIE_FIXTURE}</head>"

    REAL_VERIFY(world.cfg, good)
    assert seen == [
        world.cfg.target_url + page for page in live.COOKIE_PAGES
    ]  # only the owner's own target
    for bad in ((404, ""), (200, "<head>old page</head>")):

        def serve(url: str, bad: tuple[int, str] = bad) -> tuple[int, str]:
            return bad

        with pytest.raises(pytest.fail.Exception, match="live_cookie_fixture_not_deployed"):
            REAL_VERIFY(world.cfg, serve)

    def down(url: str) -> tuple[int, str]:
        raise OSError("offline")

    with pytest.raises(pytest.fail.Exception, match="live_cookie_fixture_unreachable"):
        REAL_VERIFY(world.cfg, down)
    assert world.sdk.created == []


# ---------------------------------------------------------------------------- H6: the fixture pages' own JavaScript, run for real

NODE = shutil.which("node")
SITE = Path(live.__file__).parents[2] / "sandbox_template" / "synthetic_site"
SHIM = r"""
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
const jar = new Map(Object.entries(input.jar));
const els = { state: { textContent: "no script ran" }, control: { textContent: "no script ran" } };
const document = {
  get cookie() { return [...jar].map(([k, v]) => k + "=" + v).join("; "); },
  set cookie(s) { const [kv] = s.split(";"); const i = kv.indexOf("="); jar.set(kv.slice(0, i), kv.slice(i + 1)); },
  getElementById: (id) => els[id],
};
const location = { search: input.search };
new Function("document", "location", "URLSearchParams", input.script)(document, location, URLSearchParams);
console.log(JSON.stringify({ state: els.state.textContent, control: els.control.textContent, jar: Object.fromEntries(jar) }));
"""


def run_page(page: str, search: str, jar: dict[str, str] | None = None) -> dict[str, Any]:
    import re
    import subprocess

    html = (SITE / page).read_text(encoding="utf-8")
    script = re.search(r"<script>(.*?)</script>", html, re.S)
    assert script is not None and NODE is not None
    done = subprocess.run(  # noqa: S603
        [NODE, "-e", SHIM],
        input=json.dumps({"script": script.group(1), "search": search, "jar": jar or {}}),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    out: dict[str, Any] = json.loads(done.stdout)
    return out


needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


@needs_node
def test_the_set_page_stores_the_nonce_and_reads_it_back_and_rejects_malformed_nonces() -> None:
    nonce = live.Results().nonce
    ok = run_page("cookie-set.html", f"?n={nonce}")
    assert ok["state"] == f"NEXORO-COOKIE-WAS-SET {nonce}" and ok["jar"] == {"nexoro_probe": nonce}
    for bad in (
        "",
        "?n=",
        "?n=short",
        "?n=has space12345",
        "?n=a;b=c12345678",
        "?n=" + "a" * 33,
        "?x=" + nonce,
    ):
        out = run_page("cookie-set.html", bad)
        assert out["state"] == "NEXORO-COOKIE-NOT-SET" and out["jar"] == {}, bad


@needs_node
def test_the_check_page_distinguishes_present_other_and_absent_and_proves_its_control() -> None:
    nonce = live.Results().nonce
    absent = run_page("cookie-check.html", f"?n={nonce}")
    assert absent["state"] == f"NEXORO-COOKIE-ABSENT {nonce}"
    assert absent["control"] == f"NEXORO-CONTROL-OK {nonce}"
    present = run_page("cookie-check.html", f"?n={nonce}", {"nexoro_probe": nonce})
    assert present["state"] == f"NEXORO-COOKIE-PRESENT {nonce}"
    other = run_page("cookie-check.html", f"?n={nonce}", {"nexoro_probe": "someoldvalue1"})
    assert other["state"].startswith("NEXORO-COOKIE-OTHER")
    invalid = run_page("cookie-check.html", "?n=bad")
    assert (
        invalid["state"].startswith("NEXORO-COOKIE-INVALID")
        and invalid["control"] == "NEXORO-CONTROL-MISSING"
    )
    assert "nexoro_ctl" not in invalid["jar"]  # no control cookie for a malformed nonce


@needs_node
def test_the_real_pages_drive_the_real_verdicts_end_to_end() -> None:
    """The verdict functions fed by the pages' real scripts, not by the Python model of them."""
    r = planned(2)
    jar_one: dict[str, str] = {}

    def act_for(jar: dict[str, str]) -> Any:
        state = {"page": ""}

        def act(action: dict[str, Any]) -> dict[str, Any]:
            if action["tool"] == "browser.navigate":
                state["page"] = action["url"]
                return {"ok": True}
            url, _, query = state["page"].partition("?")
            out = run_page(url.rsplit("/", 1)[1], "?" + query, jar)
            jar.clear()
            jar.update(out["jar"])
            return {"text": out["state"] + " " + out["control"]}

        return act

    live.stage(r, "cookie", lambda: live.cookie_established(r, act_for(jar_one), BASE))
    live.stage(
        r,
        "second sandbox: cookie isolation",
        lambda: live.cookie_isolated(r, act_for({}), BASE),
        needs=("cookie",),
    )
    assert (
        r.status_of("cookie") == "PASS"
        and r.status_of("second sandbox: cookie isolation") == "PASS"
    )
    shared = jar_one
    r2 = planned(2)
    live.stage(r2, "cookie", lambda: live.cookie_established(r2, act_for(shared), BASE))
    live.stage(
        r2,
        "second sandbox: cookie isolation",
        lambda: live.cookie_isolated(r2, act_for(shared), BASE),
        needs=("cookie",),
    )
    assert r2.status_of("second sandbox: cookie isolation") == "FAIL"


def test_nonces_are_random_unique_per_run_and_match_the_pages_accepted_format() -> None:
    import re

    nonces = {live.Results().nonce for _ in range(200)}
    assert len(nonces) == 200 and all(re.fullmatch(r"[0-9a-f]{16}", n) for n in nonces)


def test_the_fixture_preflight_runs_after_the_target_check_and_before_any_sandbox() -> None:
    import ast

    tree = ast.parse(Path(live.__file__).read_text(encoding="utf-8"))
    run_plan = next(
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "run_plan"
    )
    calls = [
        n.func.id
        for n in ast.walk(run_plan)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    ]
    order = [c for c in calls if c in {"verify_target", "verify_cookie_fixture", "first_sandbox"}]
    assert order == ["verify_target", "verify_cookie_fixture", "first_sandbox"]
