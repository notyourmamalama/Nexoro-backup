"""The committed mutation runner (tools/mutation): verdict classification and specification health.

Offline and fast: no mutation is executed here. The full mutation run is a separate, slower command.
"""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

BACKEND = Path(__file__).resolve().parents[1]
RUNNER = BACKEND / "tools" / "mutation" / "run.py"


def _runner() -> ModuleType:
    spec = importlib.util.spec_from_file_location("nexoro_mutation_runner", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run = _runner()


def _junit(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "junit.xml"
    path.write_text(f'<testsuites><testsuite name="pytest">{body}</testsuite></testsuites>',
                    encoding="utf-8")  # fmt: skip
    return path


PASSED = '<testcase classname="tests.t" name="a"/>'
ASSERTION = (
    '<testcase classname="tests.t" name="b"><failure message="AssertionError: x"/></testcase>'
)
DID_NOT_RAISE = (
    '<testcase classname="tests.t" name="c"><failure message="Failed: DID NOT RAISE"/></testcase>'
)
UNEXPECTED = '<testcase classname="tests.t" name="d"><failure message="KeyError: k"/></testcase>'
TEST_ERROR = '<testcase classname="tests.t" name="e"><error message="fixture error"/></testcase>'
COLLECTION = (
    '<testcase classname="" name="tests.t"><error message="collection failure"/></testcase>'
)


@pytest.mark.parametrize(
    ("returncode", "output", "body", "verdict"),
    [
        (1, "", PASSED + ASSERTION, "CAUGHT"),
        (1, "", DID_NOT_RAISE, "CAUGHT"),
        (0, "", PASSED, "SURVIVED"),
        (1, "", UNEXPECTED, "INVALID"),
        (1, "", TEST_ERROR, "INVALID"),
        (2, "error during collection", COLLECTION, "INVALID"),
        (2, "ModuleNotFoundError: x", COLLECTION, "INVALID"),
        (5, "", "", "INFRASTRUCTURE"),
        (3, "", "", "INFRASTRUCTURE"),
        (4, "", "", "INFRASTRUCTURE"),
    ],
)
def test_verdicts_come_from_the_junit_report(
    tmp_path: Path, returncode: int, output: str, body: str, verdict: str
) -> None:
    assert run.classify(returncode, output, _junit(tmp_path, body))[0] == verdict


def test_import_errors_are_named_and_missing_reports_are_infrastructure(tmp_path: Path) -> None:
    assert "import error" in run.classify(2, "ImportError: y", _junit(tmp_path, COLLECTION))[1]
    assert run.classify(1, "", tmp_path / "absent.xml")[0] == "INFRASTRUCTURE"


def test_fail_closed_import_mutations(tmp_path: Path) -> None:
    junit = tmp_path / "absent.xml"
    caught = run.classify(2, "RuntimeError: violates the read-only safety rules", junit,
                          expect_fail_closed=True)  # fmt: skip
    assert caught[0] == "CAUGHT"
    assert run.classify(0, "", junit, expect_fail_closed=True)[0] == "SURVIVED"
    assert run.classify(2, "SyntaxError", junit, expect_fail_closed=True)[0] == "SURVIVED"


def test_edits_must_apply_and_be_confirmed(tmp_path: Path) -> None:
    (tmp_path / "f.py").write_text("a = 1\na = 1\n", encoding="utf-8")
    assert run.apply_edits(tmp_path, [("f.py", "a = 1", "a = 2")]) is None
    assert (tmp_path / "f.py").read_text(encoding="utf-8") == "a = 2\na = 1\n"
    assert run.apply_edits(tmp_path, [("f.py", "missing", "x")]) == "pattern missing in f.py"


def test_insertion_edits_are_applied_and_recognised(tmp_path: Path) -> None:
    """An insertion keeps ``old`` inside ``new``; it must still be applied and confirmed."""
    (tmp_path / "f.py").write_text('ALLOW = (\n    "a",\n)\n', encoding="utf-8")
    edit = ("f.py", '    "a",\n', '    "a",\n    "b",\n')
    assert run.apply_edits(tmp_path, [edit]) is None
    assert (tmp_path / "f.py").read_text(encoding="utf-8") == 'ALLOW = (\n    "a",\n    "b",\n)\n'


def test_no_op_edits_are_not_confirmed(tmp_path: Path) -> None:
    (tmp_path / "f.py").write_text("a = 1\n", encoding="utf-8")
    assert run.apply_edits(tmp_path, [("f.py", "a = 1", "a = 1")]) == "write not confirmed in f.py"


@pytest.mark.parametrize("stage", ["1.1", "1.2a", "1.2b", "1.2c"])
def test_specifications_are_well_formed_and_still_apply(stage: str) -> None:
    """Every pattern must exist in today's code, so no mutation silently becomes NOT APPLIED."""
    mutations = run.load_stage(stage)
    labels = [label for label, _, _ in mutations]
    assert len(labels) == len(set(labels)), "duplicate labels"
    for label, edits, tests in mutations:
        assert edits and tests.strip(), label
        for rel, old, new in edits:
            assert old != new, label
            assert old in (BACKEND / rel).read_text(encoding="utf-8"), f"{label}: pattern missing"
        for target in tests.split():
            assert (BACKEND / target.split("::")[0]).is_file(), f"{label}: {target}"


def _mutated_sources(mutation: tuple[str, list[tuple[str, str, str]], str]) -> dict[str, str]:
    sources: dict[str, str] = {}
    for rel, old, new in mutation[1]:
        text = sources.get(rel, (BACKEND / rel).read_text(encoding="utf-8"))
        assert old in text, f"{mutation[0]}: pattern missing in {rel}"
        sources[rel] = text.replace(old, new, 1)  # same first-occurrence rule as run.apply_edits
    return sources


@pytest.mark.parametrize("stage", ["1.1", "1.2a", "1.2b", "1.2c"])
def test_mutated_python_sources_still_compile(stage: str) -> None:
    """A mutation that breaks syntax would be judged by an import error, not by a test."""
    for mutation in run.load_stage(stage):
        for rel, text in _mutated_sources(mutation).items():
            if rel.endswith(".py"):
                compile(text, rel, "exec")


def test_unreviewed_version_mutation_reaches_an_observable_ok_without_crashing() -> None:
    """The version-gate mutation must yield an OK verdict (caught by assertion), not a KeyError."""
    (mutation,) = [
        m for m in run.load_stage("1.2b") if m[0] == "M-3 unreviewed major version accepted"
    ]
    source = _mutated_sources(mutation)["app/db/inspection_checks.py"]
    namespace: dict[str, object] = {"__name__": "mutated_inspection_checks"}
    exec(compile(source, "app/db/inspection_checks.py", "exec"), namespace)  # noqa: S102
    evaluate = namespace["evaluate_event_triggers"]
    assert callable(evaluate)
    for version in ("150010", "160004", "180000"):
        findings = evaluate([], version, None)
        version_line = next(f for f in findings if f.name == "server version")
        assert version_line.status == "OK", version  # the regression the suite must detect


def test_expected_mutation_counts() -> None:
    assert [len(run.load_stage(s)) for s in ("1.1", "1.2a", "1.2b", "1.2c")] == [13, 51, 161, 23]
    retired = "L-3 SCRAM-only check does not set require_auth"  # superseded (L-3 Phase 2)
    assert retired not in {label for label, _, _ in run.load_stage("1.2b")}


# ---- M-2: baseline on the unmodified source ----


def _fake_copy(source: Path, dst: Path) -> None:
    dst.mkdir()
    (dst / "f.py").write_text("a = 1\n", encoding="utf-8")


@pytest.mark.parametrize(
    ("returncode", "body", "ok", "detail"),
    [
        (0, PASSED, True, "1 test(s) passed unmodified"),
        (0, '<testcase classname="tests.t" name="s"><skipped message="x"/></testcase>', False,
         "no test executed"),
        (1, ASSERTION, False, "unmodified tests failed"),
        (0, TEST_ERROR, False, "failures or errors"),
        (5, "", False, "unmodified tests failed (exit 5)"),
    ],
)  # fmt: skip
def test_baseline_passes_only_when_tests_ran_and_passed(
    tmp_path: Path, returncode: int, body: str, ok: bool, detail: str
) -> None:
    verdict = run.baseline_verdict(returncode, _junit(tmp_path, body))
    assert verdict[0] is ok and detail in verdict[1]
    assert run.baseline_verdict(0, tmp_path / "absent.xml") == (False, "no JUnit report")


def test_failing_baseline_is_infrastructure_and_mutation_is_never_applied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*_: object) -> None:
        raise AssertionError("must not run")

    monkeypatch.setattr(run, "_copy_backend", forbidden)
    monkeypatch.setattr(run, "apply_edits", forbidden)
    monkeypatch.setattr(run, "_run_pytest", forbidden)
    mutation = ("m", [("f.py", "a = 1", "a = 2")], "tests/t.py")
    verdict = run.run_one(BACKEND, mutation, (False, "unmodified tests failed (exit 1)"))
    assert verdict == ("INFRASTRUCTURE", "baseline failing: unmodified tests failed (exit 1)")


@pytest.mark.parametrize(
    ("result", "verdict"),
    [("timeout: pytest exceeded 600 s", "TIMEOUT"), ("could not start pytest: OSError",
                                                     "INFRASTRUCTURE")],
)  # fmt: skip
def test_mutation_timeouts_and_start_failures_are_not_caught(
    monkeypatch: pytest.MonkeyPatch, result: str, verdict: str
) -> None:
    monkeypatch.setattr(run, "_copy_backend", _fake_copy)
    monkeypatch.setattr(run, "_run_pytest", lambda *_: result)
    mutation = ("m", [("f.py", "a = 1", "a = 2")], "tests/t.py")
    assert run.run_one(BACKEND, mutation, (True, "ok")) == (verdict, result)


@pytest.mark.parametrize("result", ["timeout: pytest exceeded 600 s", "could not start pytest: X"])
def test_baseline_timeouts_and_start_failures_fail_the_baseline(
    monkeypatch: pytest.MonkeyPatch, result: str
) -> None:
    monkeypatch.setattr(run, "_copy_backend", _fake_copy)
    monkeypatch.setattr(run, "_run_pytest", lambda *_: result)
    assert run.run_baseline(BACKEND, "tests/t.py") == (False, result)


def test_main_runs_one_baseline_per_selection_and_fails_on_a_bad_baseline(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mutations = [
        ("a", [("f.py", "x", "y")], "tests/good.py"),
        ("b", [("f.py", "x", "z")], "tests/good.py"),
        ("c", [("f.py", "x", "w")], "tests/bad.py"),
    ]
    calls: list[str] = []

    def baseline(source: Path, tests: str) -> tuple[bool, str]:
        calls.append(tests)
        return (tests == "tests/good.py", "fake")

    def mutate(source: Path, mutation: object, base: tuple[bool, str]) -> tuple[str, str]:
        return ("CAUGHT", "fake") if base[0] else ("INFRASTRUCTURE", "baseline failing: fake")

    monkeypatch.setattr(run, "load_stage", lambda stage: mutations)
    monkeypatch.setattr(run, "run_baseline", baseline)
    monkeypatch.setattr(run, "run_one", mutate)
    assert run.main(["--stage", "1.1"]) == 1
    assert calls == ["tests/good.py", "tests/bad.py"]  # once per distinct selection
    out = capsys.readouterr().out
    assert "FAIL  fake  [tests/bad.py]" in out
    assert "baselines 1/2 passed; 2/3 caught" in out
