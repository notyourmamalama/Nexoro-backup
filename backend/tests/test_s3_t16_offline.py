# ruff: noqa: E501, S101
"""S3-T16 OFFLINE PREPARATION, not verification: the live harness's own S3-T16 logic, run without any sandbox.
Per-item verdicts of the criterion, the stale-download search (the inspection script over a fake disk), the check
that the deployed download fixture is the one searched for, and that a run's results are kept under its own id."""

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.sandbox.e2b_backend import EnvironmentFault
from app.sandbox.live_gate import Ledger, LiveGateError
from tests.live import test_e2b_browser_live as live
from tests.test_live_modes import World

BACKEND = Path(__file__).resolve().parents[1]
ROOTS = '("/home", "/tmp", "/root", "/var")'


def rows(status: str = "PASS", **override: str) -> list[dict[str, str]]:
    names = [n for _, group in live.S3_T16 for n in group]
    return [{"name": n, "status": override.get(f"r{i}", status)} for i, n in enumerate(names)]


def test_the_criterion_has_exactly_its_seven_items_and_every_row_name_exists_in_the_harness() -> (
    None
):
    assert [item for item, _ in live.S3_T16] == [
        "no credential in other processes",
        "key file removed",
        "Chromium sandboxed",
        "no stale downloads",
        "cookies absent in a fresh sandbox",
        "cross-sandbox credential refused",
        "runaway page bounded",
    ]
    source = Path(live.__file__).read_text(encoding="utf-8")
    for _, group in live.S3_T16:
        for name in group:  # declared once in the map, and recorded by the harness itself: a renamed row is caught here
            assert source.count(name) >= 2 or name.startswith("17 "), name
    assert (
        "13 a download is refused and reported" in source
        and "17 cookie isolation: the first sandbox's cookie is ABSENT" in source
    )


def test_every_row_passing_is_the_only_way_an_item_passes() -> None:
    assert set(live.s3_t16_verdicts(rows()).values()) == {"PASS"}
    assert set(live.s3_t16_verdicts([]).values()) == {"NOT_ESTABLISHED"}  # silence is never a pass
    inconclusive = live.s3_t16_verdicts(
        rows(r3="INCONCLUSIVE")
    )  # row 3: the seccomp half of "Chromium sandboxed"
    assert (
        inconclusive["Chromium sandboxed"] == "NOT_ESTABLISHED"
        and inconclusive["key file removed"] == "PASS"
    )
    failed = live.s3_t16_verdicts(rows(r5="FAIL"))  # row 5: a downloaded file on disk
    assert failed["no stale downloads"] == "FAIL"
    missing = [x for x in rows() if x["name"] != "13 a download is refused and reported"]
    assert (
        live.s3_t16_verdicts(missing)["no stale downloads"] == "NOT_ESTABLISHED"
    )  # nothing was downloaded to look for
    repeated = [*rows(), {"name": "the key file is gone from the sandbox disk", "status": "FAIL"}]
    assert live.s3_t16_verdicts(repeated)["key file removed"] == "FAIL"


def test_rows_outside_the_criterion_do_not_decide_it() -> None:
    extra = [
        {
            "name": "the E2B API key is not visible to sandbox processes (names only; absence not established)",
            "status": "INCONCLUSIVE",
        },
        {"name": "13 a websocket cannot open", "status": "INCONCLUSIVE"},
        {
            "name": "11 network probe fronting_1111: an allowed SNI sent to another IP",
            "status": "INCONCLUSIVE",
        },
    ]
    assert set(live.s3_t16_verdicts(rows() + extra).values()) == {"PASS"}


def inspect_disk(tmp_path: Path, files: dict[str, bytes]) -> list[str]:
    """The real INSPECT script over a fake /proc (empty) and a fake disk."""
    disk, proc = tmp_path / "disk", tmp_path / "proc"
    proc.mkdir(parents=True)
    disk.mkdir()
    for name, content in files.items():
        (disk / name).parent.mkdir(parents=True, exist_ok=True)
        (disk / name).write_bytes(content)
    assert live.INSPECT.count(ROOTS) == 1
    script = (
        live.INSPECT.replace("/proc", proc.as_posix())
        .replace(ROOTS, repr((disk.as_posix(),)))
        .replace("os.getpid()", "424242")
    )
    done = subprocess.run(  # noqa: S603 - our interpreter, our script
        [sys.executable, "-c", script, "KEYHEX"], capture_output=True, text=True, check=True
    )
    found: list[str] = json.loads(done.stdout.strip().splitlines()[-1])["downloaded"]
    return sorted(Path(p).name for p in found)


def test_a_download_stored_under_a_random_name_is_found_by_its_bytes(tmp_path: Path) -> None:
    fixture = (BACKEND / "sandbox_template" / "synthetic_site" / "file.zip").read_bytes()
    assert (
        live.DOWNLOAD_MARKER.encode() in fixture
    )  # the search matches the page that is really served
    found = inspect_disk(
        tmp_path,
        {
            "tmp/playwright-artifacts-x/3f2a9c1e-77aa": fixture,  # how a browser would keep it: no extension
            "home/u/Downloads/file.zip": b"anything",  # by name, as before
            "var/log/other.log": b"nothing to see",
        },
    )
    assert found == ["3f2a9c1e-77aa", "file.zip"]


def test_a_clean_disk_reports_no_download(tmp_path: Path) -> None:
    assert (
        inspect_disk(tmp_path, {"tmp/a": b"hello", "var/b": b"PK\x03\x04 some other archive"}) == []
    )


def test_the_deployed_download_and_runaway_pages_must_hold_what_the_checks_look_for() -> None:
    gate: Any = SimpleNamespace(target_url="https://synthetic.example/")
    good = {
        "file.zip": f"PK..{live.DOWNLOAD_MARKER}",
        "runaway.html": f"<h1>{live.RUNAWAY_MARKER}</h1>",
    }
    asked: list[str] = []

    def serve(pages: dict[str, str], status: int = 200) -> Any:
        def fetch(url: str) -> tuple[int, str]:
            asked.append(url)
            return status, pages[url.rsplit("/", 1)[1]]

        return fetch

    live.verify_download_fixture(gate, serve(good))
    assert asked == ["https://synthetic.example/file.zip", "https://synthetic.example/runaway.html"]
    for name, pages, status in (
        ("download", good, 404),
        ("download", {**good, "file.zip": "PK..other"}, 200),
        ("runaway", {**good, "runaway.html": "<h1>Not found</h1>"}, 200),
    ):
        with pytest.raises(pytest.fail.Exception, match=f"live_{name}_fixture_not_deployed"):
            live.verify_download_fixture(gate, serve(pages, status))
    for name, source in (("file.zip", live.DOWNLOAD_MARKER), ("runaway.html", live.RUNAWAY_MARKER)):
        assert (
            source.encode() in (BACKEND / "sandbox_template" / "synthetic_site" / name).read_bytes()
        )


def test_the_inspection_command_does_not_carry_the_bytes_it_searches_for(tmp_path: Path) -> None:
    """A provider that logs the command to a file under /var would otherwise produce a false 'stale download'."""
    assert live.DOWNLOAD_MARKER not in live.INSPECT
    assert inspect_disk(tmp_path, {"var/log/envd.log": live.INSPECT.encode()}) == []


def seen(*names: str, why: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"hits": [{"pid": "7", "comm": "x", "why": list(why), "vars": list(names)}], "chain": []}


APPROVED = ("E2B_SANDBOX", "E2B_SANDBOX_ID", "E2B_TEMPLATE_ID")


def test_the_allowlist_is_exactly_the_three_documented_names() -> None:
    assert live.PLATFORM_ALLOWED_VARS == frozenset(APPROVED)
    assert not any(live.CREDENTIAL_LIKE.search(n) for n in APPROVED)


@pytest.mark.parametrize("name", APPROVED)
def test_each_approved_name_is_accepted_alone_and_all_together(name: str) -> None:
    assert live.inspection_verdict(seen(name))[0] == "PASS"
    assert live.inspection_verdict(seen(*APPROVED))[0] == "PASS"


@pytest.mark.parametrize(
    "name",
    [
        "E2B_TEAM_ID", "E2B_EVENTS_ADDRESS", "E2B_SANDBOX_", "E2B_SANDBOX_ID2", "E2B_SANDBOX_URL", "E2B_TEMPLATE",
        "E2B_TEMPLATE_ID_X", "e2b_sandbox", "XE2B_SANDBOX",
    ],
)  # fmt: skip
def test_a_similar_but_undocumented_name_is_not_established(name: str) -> None:
    assert live.inspection_verdict(seen(name))[0] == "INCONCLUSIVE"
    assert (
        live.inspection_verdict(seen("E2B_SANDBOX_ID", name))[0] == "INCONCLUSIVE"
    )  # an approved name hides nothing


@pytest.mark.parametrize(
    "name",
    [
        "E2B_API_KEY",
        "E2B_ACCESS_TOKEN",
        "E2B_SECRET_X",
        "E2B_ENVD_AUTH",
        "AWS_SECRET_ACCESS_KEY",
        "NEXORO_ANYTHING",
        "NEXORO_E2B_API_KEY",
    ],
)
def test_credential_and_nexoro_names_stay_forbidden_beside_approved_ones(name: str) -> None:
    assert live.inspection_verdict(seen(name))[0] == "FAIL"
    assert live.inspection_verdict(seen(*APPROVED, name))[0] == "FAIL"


def test_listing_a_credential_name_changes_nothing_and_other_signs_still_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        live, "PLATFORM_ALLOWED_VARS", frozenset({"E2B_SECRET_X", "E2B_SANDBOX_ID"})
    )
    assert live.inspection_verdict(seen("E2B_SECRET_X"))[0] == "FAIL"
    assert live.inspection_verdict(seen("E2B_SANDBOX_ID", why=("key in environment",)))[0] == "FAIL"
    assert (
        live.inspection_verdict(seen("E2B_SANDBOX_ID", why=("E2B_ text in command line",)))[0]
        == "INCONCLUSIVE"
    )


def test_no_variable_value_reaches_the_inspection_output_the_verdict_or_the_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    names = (*APPROVED, "E2B_TEAM_ID", "E2B_API_KEY", "NEXORO_X", "DB_PASSWORD")
    env = "".join(f"{n}=canary-value-{i}\0" for i, n in enumerate(names)).encode()
    found = inspect_processes(tmp_path, env)
    assert found["hits"][0]["vars"] == sorted(names)  # the names are all there ...
    r = live.Results()
    status, detail = live.inspection_verdict(found)
    r.record(
        status,
        "no secret, key or ambient variable in any other process environment or command line",
        detail,
    )
    r.record(
        *live.api_key_boundary_verdict(found)[:1],
        "api key",
        live.api_key_boundary_verdict(found)[1],
    )
    stored = "".join(p.read_text(encoding="utf-8") for p in tmp_path.glob("nexoro-live-*"))
    everything = json.dumps(found) + detail + stored + capsys.readouterr().out
    assert status == "FAIL" and "canary-value" not in everything  # ... and no value anywhere


class Cleanup:
    """The parts of ``Box`` that cleanup touches; the provider lists ``running`` until it is killed by task."""

    def __init__(
        self,
        running: list[str],
        handle: str = "",
        destroy_error: bool = False,
        kill_works: bool = True,
    ) -> None:
        self.running, self.handle, self.calls = list(running), handle, []  # type: ignore[var-annotated]
        self.box = object.__new__(live.Box)
        self.box.handle, self.box.holds_lock, self.box.attempted = handle, True, True
        self.box.spec = SimpleNamespace(task_id="task-1")  # type: ignore[assignment]
        self.box.ledger = SimpleNamespace(release=lambda: self.calls.append("release"))  # type: ignore[assignment]
        self.box.results = live.Results()
        self.box.running_at_provider = lambda: list(self.running)  # type: ignore[method-assign]

        def destroy(h: str) -> None:
            self.calls.append(f"destroy {h}")
            if destroy_error:
                raise RuntimeError("kill failed")
            self.running = []

        def destroy_task(task: str, before: int) -> int:
            self.calls.append(f"destroy_task {task} {before}")
            killed = len(self.running)
            if kill_works:
                self.running = []
            return killed

        self.box.backend = SimpleNamespace(destroy=destroy, destroy_task=destroy_task)  # type: ignore[assignment]

    def statuses(self) -> list[str]:
        return [r["status"] for r in self.box.results.rows]


@pytest.fixture
def own_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))


def test_a_sandbox_without_a_handle_is_killed_by_its_task_identity(own_temp: None) -> None:
    c = Cleanup(["orphan"])  # the create answer was lost
    c.box.destroy_and_confirm("15 sandbox 1")
    assert (
        c.calls == ["release", "destroy_task task-1 2"]
        and c.running == []
        and c.statuses() == ["EVIDENCE", "PASS"]
    )


def test_a_failed_destroy_is_still_followed_by_the_kill_by_identity_and_is_not_hidden(
    own_temp: None,
) -> None:
    c = Cleanup(["sbx1"], handle="sbx1", destroy_error=True)
    with pytest.raises(RuntimeError, match="kill failed"):
        c.box.destroy_and_confirm("15 sandbox 1")
    assert "destroy_task task-1 2" in c.calls and c.running == [] and "FAIL" in c.statuses()


def test_a_sandbox_that_survives_everything_fails_the_run(own_temp: None) -> None:
    c = Cleanup(["stuck"], kill_works=False)
    with pytest.raises(AssertionError):
        c.box.destroy_and_confirm("18 sandbox 2")
    assert c.statuses()[-1] == "FAIL"


def test_a_clean_destroy_needs_no_second_kill(own_temp: None) -> None:
    c = Cleanup(["sbx1"], handle="sbx1")
    c.box.destroy_and_confirm("15 sandbox 1")
    assert c.calls == ["destroy sbx1", "release"] and c.statuses() == ["PASS"]


def test_a_later_run_cannot_overwrite_this_runs_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    first, second = live.Results(), live.Results()
    first.record("PASS", "the key file is gone from the sandbox disk")
    second.record("FAIL", "the key file is gone from the sandbox disk")
    kept = json.loads((tmp_path / f"nexoro-live-results-{first.run_id}.json").read_text())
    assert kept["run_id"] == first.run_id and kept["s3_t16"]["key file removed"] == "PASS"
    latest = json.loads((tmp_path / "nexoro-live-results.json").read_text())
    assert latest["run_id"] == second.run_id and latest["s3_t16"]["key file removed"] == "FAIL"


ITEMS = [item for item, _ in live.S3_T16]


@pytest.mark.parametrize("item", ITEMS)
def test_each_item_independently_reaches_pass_fail_and_not_established(item: str) -> None:
    names = dict(live.S3_T16)[item]
    others = [i for i in ITEMS if i != item]
    base = rows()
    got = live.s3_t16_verdicts(base)
    assert got[item] == "PASS"
    for name in names:  # every row the item needs, one at a time
        for status, want in (("FAIL", "FAIL"), ("INCONCLUSIVE", "NOT_ESTABLISHED")):
            changed = live.s3_t16_verdicts(
                [{**x, "status": status} if x["name"] == name else x for x in base]
            )
            assert changed[item] == want and all(changed[o] == "PASS" for o in others), (
                name,
                status,
            )
        gone = live.s3_t16_verdicts([x for x in base if x["name"] != name])
        assert gone[item] == "NOT_ESTABLISHED" and all(gone[o] == "PASS" for o in others), name


@pytest.mark.parametrize(
    "status",
    [
        "pass",
        "Pass",
        "PASS ",
        "OK",
        "",
        None,
        True,
        1,
        ["PASS"],
        "ERROR",
        "TIMEOUT",
        "SKIPPED",
        "NOT_TESTED",
        "EVIDENCE",
    ],
)
def test_a_status_that_is_not_exactly_pass_never_passes(status: object) -> None:
    got = live.s3_t16_verdicts([{**x, "status": status} for x in rows()])
    assert set(got.values()) == {"NOT_ESTABLISHED"}


@pytest.mark.parametrize(
    "broken",
    [
        None, {}, "PASS", 7,
        [{"status": "PASS"} for _ in range(9)],  # no names
        [{"name": n} for _, g in live.S3_T16 for n in g],  # no statuses
        [*rows(), "truncated"], [*rows(), None],  # one unreadable entry spoils the whole result
    ],
)  # fmt: skip
def test_malformed_results_never_pass(broken: object) -> None:
    assert set(live.s3_t16_verdicts(broken).values()) == {"NOT_ESTABLISHED"}


def test_a_failure_is_still_a_failure_in_an_unreadable_result() -> None:
    got = live.s3_t16_verdicts([*rows(r1="FAIL"), None])
    assert got["key file removed"] == "FAIL" and "PASS" not in got.values()


KEY_FILE = "the key file is gone from the sandbox disk"


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit, RuntimeError, TimeoutError])
def test_a_stage_that_is_interrupted_after_a_passing_row_does_not_pass_the_item(
    interrupt: type[BaseException], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    r = live.Results()

    def inspect() -> None:
        r.record("PASS", KEY_FILE)
        # what the file on disk says while the stage is still running: a killed process leaves exactly this
        on_disk = json.loads((tmp_path / f"nexoro-live-results-{r.run_id}.json").read_text())
        assert on_disk["s3_t16"]["key file removed"] == "NOT_ESTABLISHED"
        raise interrupt()

    if issubclass(interrupt, Exception):
        live.stage(r, "process inspection", inspect)
    else:
        with pytest.raises(interrupt):
            live.stage(r, "process inspection", inspect)
    r.finalize("the run aborted")
    report = r.report()
    assert (
        report["s3_t16"]["key file removed"] == "NOT_ESTABLISHED"
        and "PASS" not in report["s3_t16"].values()
    )
    assert report["validation_complete"] is False


def test_the_same_row_passes_once_its_stage_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    r = live.Results()
    live.stage(r, "process inspection", lambda: r.record("PASS", KEY_FILE))
    assert r.report()["s3_t16"]["key file removed"] == "PASS"


def test_a_run_that_did_nothing_establishes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    r = live.Results()
    live.plan_checks(r, live.Plan(2))
    r.finalize("the run ended before it")
    assert set(r.report()["s3_t16"].values()) == {"NOT_ESTABLISHED"}


def test_the_two_isolation_items_still_need_the_second_sandbox() -> None:
    assert {
        "second sandbox: cookie isolation",
        "second sandbox: cross-environment credential",
    } == set(live.SECOND_STAGES)
    one_sandbox = [x for x in rows() if not x["name"].startswith(("17 ", "14 "))]
    got = live.s3_t16_verdicts(one_sandbox)
    assert (
        got["cookies absent in a fresh sandbox"]
        == got["cross-sandbox credential refused"]
        == "NOT_ESTABLISHED"
    )


# ---------------------------------------------------------------- the two-sandbox sequence, offline


class Provider:
    """A backend double for the REAL orchestration: two environments, a log of what happened and in which order."""

    def __init__(
        self, b_accepts: bool = False, a_refuses: bool = False, b_fails: bool = False
    ) -> None:
        self.log: list[str] = []
        self.alive: set[str] = set()
        self.b_accepts, self.a_refuses, self.b_fails = b_accepts, a_refuses, b_fails

    def provision(self, spec: Any) -> str:
        handle = "A" if not any(x.startswith("provision") for x in self.log) else "B"
        if handle == "B" and self.b_fails:
            self.log.append("provision B failed")
            raise EnvironmentFault("environment_provision_failed")
        self.log.append(f"provision {handle} alive={sorted(self.alive)}")
        self.alive.add(handle)
        return handle

    def execute(self, handle: str, credential: str, action: Any) -> dict[str, Any]:
        self.log.append(f"credential at {handle}")
        refused = (handle == "B" and not self.b_accepts) or (handle == "A" and self.a_refuses)
        if refused:
            raise EnvironmentFault("credential_signature")
        return {"url": "https://x/"}

    def destroy(self, handle: str) -> None:
        self.log.append(f"destroy {handle}")
        self.alive.discard(handle)

    def destroy_task(self, task_id: Any, before: int) -> int:
        return 0


def orchestrate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: Provider
) -> tuple[Any, Any]:
    world = World(monkeypatch, tmp_path)
    wedged: set[str] = set()

    def act(box: Any, action: dict[str, Any]) -> dict[str, Any]:
        url = str(action.get("url", ""))
        if action["tool"] == "browser.snapshot" and box.handle in wedged:
            raise EnvironmentFault("driver_unavailable")
        if "runaway.html" in url:
            provider.log.append(f"runaway on {box.handle} alive={sorted(provider.alive)}")
            wedged.add(box.handle)
            return {"text": live.RUNAWAY_MARKER, "url": url, "refs": []}
        nonce = url.rsplit("?n=", 1)[-1]
        if "cookie-set" in url:
            box.page = f"NEXORO-COOKIE-WAS-SET {nonce}"
        elif "cookie-check" in url:
            state = "PRESENT" if box.handle == "A" else "ABSENT"
            provider.log.append(f"cookie read in {box.handle}")
            box.page = f"NEXORO-COOKIE-{state} {nonce} NEXORO-CONTROL-OK {nonce}"
        return {"text": getattr(box, "page", ""), "url": url, "refs": []}

    info = world.info
    monkeypatch.setattr(live, "make_backend", lambda gate, master: provider)
    monkeypatch.setattr(live.Box, "act", act)
    monkeypatch.setattr(live.Box, "provider_info", lambda box: info(box))
    monkeypatch.setattr(live, "ping_through_act", lambda box, r: None)
    monkeypatch.setattr(
        live, "sdk_run", lambda *a, **k: {}
    )  # those stages are not what this test is about
    monkeypatch.setattr(live, "await_provider_kill", lambda *a, **k: None)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    results = live.Results()
    try:
        live.run_plan(world.cfg, world.ledger, results, live.Plan(2))
    except (AssertionError, EnvironmentFault):
        pass  # the stages this double does not model fail, which is not what is asserted here
    return world, results


def test_the_second_sandbox_is_created_and_checked_while_the_first_is_alive_then_both_are_destroyed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    provider = Provider()
    world, results = orchestrate(monkeypatch, tmp_path, provider)
    order = [
        x for x in provider.log if x.split()[0] in ("provision", "credential", "destroy", "runaway")
    ]
    first_b = next(i for i, x in enumerate(order) if x.startswith("provision B"))
    order = [order[0], *order[first_b:]]  # sandbox A's own credential checks come before this
    assert order == [
        "provision A alive=[]",
        "provision B alive=['A']",
        "credential at B",  # refused there ...
        "credential at A",  # ... and the very same one accepted by the sandbox it was minted for
        "destroy B",
        "runaway on A alive=['A']",
        "destroy A",
    ]
    assert provider.alive == set() and world.attempts() == 3  # one before, exactly two for this run
    assert not (world.tmp / "ledger.lock").exists()
    verdicts = results.report()["s3_t16"]
    for item in (
        "cookies absent in a fresh sandbox",
        "cross-sandbox credential refused",
        "runaway page bounded",
    ):
        assert verdicts[item] == "PASS", (item, verdicts)


def test_a_second_sandbox_that_accepts_the_credential_fails_the_item(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    provider = Provider(b_accepts=True)
    _, results = orchestrate(monkeypatch, tmp_path, provider)
    assert (
        results.report()["s3_t16"]["cross-sandbox credential refused"] == "FAIL"
        and provider.alive == set()
    )


def test_without_the_positive_control_a_refusal_is_not_established(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    provider = Provider(a_refuses=True)
    _, results = orchestrate(monkeypatch, tmp_path, provider)
    assert results.report()["s3_t16"]["cross-sandbox credential refused"] == "NOT_ESTABLISHED"


def test_a_second_provision_failure_destroys_the_first_and_never_retries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    provider = Provider(b_fails=True)
    world, results = orchestrate(monkeypatch, tmp_path, provider)
    assert [x for x in provider.log if x.startswith(("provision", "destroy"))] == [
        "provision A alive=[]",
        "provision B failed",
        "destroy A",
    ]
    assert world.attempts() == 3 and not (world.tmp / "ledger.lock").exists()
    verdicts = results.report()["s3_t16"]
    assert "PASS" not in (
        verdicts["cross-sandbox credential refused"],
        verdicts["runaway page bounded"],
    )


def test_only_the_run_holding_the_lock_may_count_a_second_attempt(tmp_path: Path) -> None:
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps({"attempts": 11, "at": 0}))
    owner, other = Ledger(path, limit=13), Ledger(path, limit=13)
    with pytest.raises(LiveGateError, match="live_lock_not_held"):
        owner.reserve_another()
    owner.acquire()
    with pytest.raises(LiveGateError, match="live_lock_not_held"):
        other.reserve_another()
    with pytest.raises(LiveGateError, match="live_sandbox_already_running"):
        other.acquire()
    owner.reserve_another()
    assert owner.attempts() == 13
    with pytest.raises(LiveGateError, match="live_attempts_exhausted"):
        owner.reserve_another()


def test_a_sandbox_that_appears_late_after_a_lost_answer_is_still_killed(
    own_temp: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = Cleanup([])
    slept: list[int] = []

    def sleep(seconds: int) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            c.running = ["late"]

    monkeypatch.setattr(time, "sleep", sleep)
    c.box.destroy_and_confirm("15 sandbox 1")
    assert slept == [5, 5] and "destroy_task task-1 2" in c.calls and c.running == []


def test_the_late_sweep_is_bounded_and_cannot_prove_that_nothing_will_appear(
    own_temp: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = Cleanup([])
    slept: list[int] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    c.box.destroy_and_confirm("15 sandbox 1")
    assert sum(slept) == live.LATE_SWEEP_SECONDS == 60 and c.calls == ["release"]
    c.running = [
        "appears-after-we-stopped-looking"
    ]  # the limitation, stated: only the provider's timeout ends this one


def test_the_preflight_covers_every_page_control_and_redirect_without_leaving_the_site() -> None:
    gate: Any = SimpleNamespace(target_url="https://synthetic.example/")
    site = BACKEND / "sandbox_template" / "synthetic_site"
    pages = {
        p: (site / (p or "index.html")).read_text(encoding="utf-8") for p, _ in live.SITE_PAGES
    }
    redirects = {
        x["source"]: x["destination"]
        for x in json.loads((site / "vercel.json").read_text())["redirects"]
    }
    asked: list[str] = []

    def fetch(url: str) -> tuple[int, str]:
        asked.append(url)
        return 200, pages[url.removeprefix(gate.target_url)]

    def location(url: str) -> tuple[int, str]:
        asked.append(url)
        return 307, redirects["/" + url.removeprefix(gate.target_url)]

    live.verify_site_endpoints(gate, fetch, location)  # the repository's site satisfies it
    assert all(u.startswith(gate.target_url) for u in asked) and len(asked) == 5

    def broken(page: str) -> Any:
        return lambda url: (
            (200, "<h1>other</h1>") if url.removeprefix(gate.target_url) == page else fetch(url)
        )

    def answering(status: int, to: str) -> Any:
        return lambda url: (status, to)

    for page in ("ws.html", "second.html", ""):
        with pytest.raises(pytest.fail.Exception, match="live_site_page_not_deployed"):
            live.verify_site_endpoints(gate, broken(page), location)
    for status, to in ((200, ""), (302, "https://elsewhere.example/")):
        with pytest.raises(pytest.fail.Exception, match="live_redirect_not_deployed"):
            live.verify_site_endpoints(gate, fetch, answering(status, to))


def test_the_redirect_probe_reports_a_redirect_without_requesting_its_destination() -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    requested: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            requested.append(self.path)
            self.send_response(302 if self.path == "/redirect-in" else 200)
            self.send_header("Location", "/destination")
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)  # this machine only, for the length of the test
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        got = live.fetch_location(f"http://127.0.0.1:{server.server_port}/redirect-in")
    finally:
        server.shutdown()
        server.server_close()
    assert got == (302, "/destination") and requested == ["/redirect-in"]


# ---------------------------------------------------------------- one create request, every credential name, one verdict


def test_the_create_request_is_never_repeated_while_listing_and_killing_still_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import e2b
    from e2b.connection_config import ConnectionConfig
    from pydantic import SecretStr

    seen_kwargs: dict[str, Any] = {}

    def create(**kw: Any) -> Any:
        seen_kwargs.update(kw)
        return SimpleNamespace(sandbox_id="sbx1")

    monkeypatch.setattr(e2b.Sandbox, "create", create)
    sdk = live.OneCreateSdk(SecretStr("test-key-not-a-secret"))
    assert "retries" not in sdk._params()
    sdk.create(
        template="t",
        timeout=300,
        metadata={},
        network={},
        allow_internet_access=False,
        idempotency_key="abc",
    )
    assert (
        seen_kwargs["retries"] == 0
        and seen_kwargs["timeout"] == 300
        and seen_kwargs["lifecycle"] == {"on_timeout": "kill"}
    )
    assert "retries" not in sdk._params()  # listing and killing keep the client's retries
    assert (
        ConnectionConfig(api_key="e2b_" + "0" * 40, retries=0).retries == 0
    )  # the client honours the option
    assert (
        ConnectionConfig(api_key="e2b_" + "0" * 40).retries == 3
    )  # what it would have done otherwise
    gate: Any = SimpleNamespace(api_key=SecretStr("k"), template="nexoro-browser")
    assert isinstance(live.make_backend(gate, b"m" * 32)._sdk, live.OneCreateSdk)


def inspect_processes(tmp_path: Path, env: bytes) -> dict[str, Any]:
    proc = tmp_path / "proc" / "7"
    proc.mkdir(parents=True)
    for name, data in (
        ("cmdline", b"agent\0"),
        ("environ", env),
        ("comm", b"agent\n"),
        ("status", b"Seccomp:\t0\n"),
        ("stat", b"7 (agent) S 1 0 0\n"),
    ):
        (proc / name).write_bytes(data)
    script = (
        live.INSPECT.replace("/proc", (tmp_path / "proc").as_posix())
        .replace(ROOTS, "()")
        .replace("os.getpid()", "424242")
    )
    done = subprocess.run(  # noqa: S603 - our interpreter, our script
        [sys.executable, "-c", script, "KEYHEX"], capture_output=True, text=True, check=True
    )  # noqa: S603
    found: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return found


@pytest.mark.parametrize(
    "name",
    [
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_TOKEN",
        "DB_PASSWORD",
        "SERVICE_CREDENTIALS",
        "E2B_ENVD_AUTH",
        "NEXORO_X",
    ],
)
def test_a_credential_like_variable_of_any_prefix_is_collected_and_fails_without_its_value(
    tmp_path: Path, name: str
) -> None:
    found = inspect_processes(tmp_path, f"PATH=/usr/bin\0{name}=do-not-print-this\0".encode())
    assert [h["vars"] for h in found["hits"]] == [[name]] and "do-not-print-this" not in json.dumps(
        found
    )
    assert live.inspection_verdict(found)[0] == "FAIL"


def test_ordinary_variables_are_not_collected(tmp_path: Path) -> None:
    found = inspect_processes(tmp_path, b"PATH=/usr/bin\0HOME=/root\0LANG=C.UTF-8\0")
    assert found["hits"] == [] and live.inspection_verdict(found)[0] == "PASS"


@pytest.mark.parametrize(
    ("change", "overall"),
    [
        ({}, "PASS"),
        ({"r1": "FAIL"}, "FAIL"),
        ({"r1": "INCONCLUSIVE"}, "NOT_ESTABLISHED"),
        ({"r1": "FAIL", "r3": "INCONCLUSIVE"}, "FAIL"),
    ],
)
def test_the_single_task_verdict(change: dict[str, str], overall: str) -> None:
    assert live.s3_t16_overall(live.s3_t16_verdicts(rows(**change))) == overall


def test_the_task_verdict_needs_all_seven_items() -> None:
    assert live.s3_t16_overall({}) == "NOT_ESTABLISHED"
    assert live.s3_t16_overall({"key file removed": "PASS"}) == "NOT_ESTABLISHED"


def test_a_failure_while_destroying_the_second_sandbox_still_destroys_the_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Stubborn(Provider):
        def destroy(self, handle: str) -> None:
            if handle == "B":
                self.log.append("destroy B failed")
                raise EnvironmentFault("environment_cleanup_failed")
            super().destroy(handle)

    provider = Stubborn()
    world, results = orchestrate(monkeypatch, tmp_path, provider)
    assert [x for x in provider.log if x.startswith("destroy")] == ["destroy B failed", "destroy A"]
    assert "A" not in provider.alive and not (world.tmp / "ledger.lock").exists()
    assert results.report()["s3_t16_verdict"] != "PASS"


# ---------------------------------------------------------------- the 2026-12-03 live finding: CREDENTIALS_DIRECTORY


def inspect_with_folder(
    tmp_path: Path, folder: str, entries: tuple[str, ...] | None, root: bool = True, extra: str = ""
) -> dict[str, Any]:
    """One other process whose CREDENTIALS_DIRECTORY is ``folder``; ``entries`` are what its own view holds there."""
    if root:
        view = tmp_path / "proc" / "7" / "root"
        view.mkdir(parents=True)
        if entries is not None:
            (view / folder.lstrip("/")).mkdir(parents=True)
            for name in entries:
                (view / folder.lstrip("/") / name).write_bytes(b"canary-secret-content")
    proc = tmp_path / "proc" / "7"
    proc.mkdir(parents=True, exist_ok=True)
    env = f"CREDENTIALS_DIRECTORY={folder}\0{extra}".encode()
    for name, data in (
        ("cmdline", b"agetty\0"),
        ("environ", env),
        ("comm", b"agetty\n"),
        ("status", b"Seccomp:\t0\n"),
        ("stat", b"7 (agetty) S 1 0 0\n"),
    ):
        (proc / name).write_bytes(data)
    script = (
        live.INSPECT.replace("/proc", (tmp_path / "proc").as_posix())
        .replace(ROOTS, "()")
        .replace("os.getpid()", "424242")
    )
    done = subprocess.run(  # noqa: S603 - our interpreter, our script
        [sys.executable, "-c", script, "KEYHEX"], capture_output=True, text=True, check=True
    )  # noqa: S603
    found: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return found


FOLDER = "/run/credentials/getty@tty1.service"


@pytest.mark.parametrize("entries", [(), None], ids=["empty", "absent"])
def test_an_empty_or_absent_credential_folder_is_not_a_credential(
    tmp_path: Path, entries: tuple[str, ...] | None
) -> None:
    found = inspect_with_folder(tmp_path, FOLDER, entries)
    assert found["hits"][0]["credential_files"] == 0 and live.inspection_verdict(found)[0] == "PASS"


def test_a_folder_that_holds_anything_fails_and_neither_names_nor_contents_leave_the_sandbox(
    tmp_path: Path,
) -> None:
    found = inspect_with_folder(tmp_path, FOLDER, ("agetty.autologin", "other"))
    status, detail = live.inspection_verdict(found)
    assert status == "FAIL" and "holds 2 entries" in detail
    everything = json.dumps(found) + detail
    assert (
        "canary-secret-content" not in everything
        and "autologin" not in everything
        and "getty@tty1" not in everything
    )


@pytest.mark.parametrize(
    ("folder", "root"), [(FOLDER, False), ("relative/folder", True), ("/run/../etc", True)]
)
def test_a_folder_that_cannot_be_judged_is_not_established(
    tmp_path: Path, folder: str, root: bool
) -> None:
    found = inspect_with_folder(tmp_path, folder, None, root=root)
    assert (
        found["hits"][0]["credential_files"] == -1
        and live.inspection_verdict(found)[0] == "INCONCLUSIVE"
    )


@pytest.mark.parametrize(
    "extra",
    [
        "DB_PASSWORD=x\0",
        "NEXORO_X=x\0",
        "CREDENTIALS_DIRECTORY_2=/tmp\0",
        "SERVICE_CREDENTIALS=x\0",
    ],
)
def test_an_empty_folder_excuses_only_that_one_name(tmp_path: Path, extra: str) -> None:
    assert (
        live.inspection_verdict(inspect_with_folder(tmp_path, FOLDER, (), extra=extra))[0] == "FAIL"
    )


def test_the_name_without_a_folder_reading_still_fails() -> None:
    assert live.inspection_verdict(seen("CREDENTIALS_DIRECTORY"))[0] == "FAIL"


def test_a_failure_does_not_hide_the_lesser_findings() -> None:
    hits = [
        {"pid": "1", "comm": "bad", "why": [], "vars": ["DB_PASSWORD"]},
        {"pid": "2", "comm": "agent", "why": [], "vars": ["E2B_EVENTS_ADDRESS", "E2B_SANDBOX"]},
    ]
    status, detail = live.inspection_verdict({"hits": hits, "chain": []})
    assert status == "FAIL" and "pid 1 bad" in detail and "also not established" in detail
    assert "pid 2 agent" in detail and "E2B_EVENTS_ADDRESS" in detail
    only_lesser = live.inspection_verdict({"hits": hits[1:], "chain": []})
    assert only_lesser[0] == "INCONCLUSIVE" and "E2B_EVENTS_ADDRESS" in only_lesser[1]


def test_a_sandbox_identity_token_name_is_collected_and_fails(tmp_path: Path) -> None:
    """E2B documents E2B_WORKLOAD_JWT for sandboxes with workload identity; Nexoro configures none."""
    found = inspect_processes(tmp_path, b"E2B_WORKLOAD_JWT=do-not-print-this\0SERVICE_JWT=x\0")
    assert found["hits"][0]["vars"] == [
        "E2B_WORKLOAD_JWT",
        "SERVICE_JWT",
    ] and "do-not-print-this" not in json.dumps(found)
    assert live.inspection_verdict(found)[0] == "FAIL"
    assert live.inspection_verdict(seen("E2B_WORKLOAD_JWT"))[0] == "FAIL"
    assert not any(live.CREDENTIAL_LIKE.search(n) for n in live.PLATFORM_ALLOWED_VARS)
