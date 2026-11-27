"""Targeted security mutation runner for Nexoro (standard library only; see README.md).

Each mutation re-introduces one guarded flaw into a TEMPORARY COPY of ``backend/`` and runs the
tests named for it. The repository itself is never modified.

    python tools/mutation/run.py                    # all stages
    python tools/mutation/run.py --stage 1.2c       # one stage (1.1, 1.2a, 1.2b, 1.2c, 1.2d)
    python tools/mutation/run.py --only "M1 "       # label prefix filter

Verdicts (from pytest's JUnit report, not the exit code alone):
- CAUGHT: tests executed and at least one failed on an assertion (``assert`` / ``AssertionError`` /
  pytest ``Failed``, e.g. DID NOT RAISE). Mutations labelled ``[fail-closed import]`` are CAUGHT
  when the mutated module refuses to import with the expected safety message.
- SURVIVED: tests executed and all passed.
- INVALID: collection error, import error, an error (not a failure) in a test, or a failure caused
  by an unexpected exception: the mutation was not judged by a test.
- TIMEOUT / INFRASTRUCTURE / NOT APPLIED: as named.

Baseline (review finding M-2): before any mutation, every distinct test selection runs once on an
UNMODIFIED copy. It must exit 0 with at least one executed test and no failure or error. If it does
not, every mutation using that selection is INFRASTRUCTURE ("baseline failing") and is not run, so
pre-existing failures, timeouts or environment problems can never be counted as detections.
"""

import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from types import ModuleType

Edit = tuple[str, str, str]  # (relative file, old text, new text) - first occurrence
Mutation = tuple[str, list[Edit], str]  # (label, edits, pytest arguments)

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]
STAGES = {
    "1.1": "stage_1_1.py",
    "1.2a": "stage_1_2a.py",
    "1.2b": "stage_1_2b.py",
    "1.2c": "stage_1_2c.py",
    "1.2d": "stage_1_2d.py",
}
COPY_DIRS = ("app", "tests", "alembic", "certs")
COPY_FILES = ("alembic.ini", "pyproject.toml", ".env.example")
ASSERTION_PREFIXES = ("assert", "AssertionError", "Failed")
FAIL_CLOSED = "[fail-closed import]"
FAIL_CLOSED_MESSAGE = "violates the read-only safety rules"
TIMEOUT_SECONDS = 600


def load_stage(stage: str) -> list[Mutation]:
    path = HERE / STAGES[stage]
    spec = importlib.util.spec_from_file_location(f"nexoro_mutations_{stage}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path.name}")
    module: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    mutations: list[Mutation] = module.MUTATIONS
    return mutations


def apply_edits(root: Path, edits: list[Edit]) -> str | None:
    """Apply edits under ``root``; return a reason if an edit could not be applied and confirmed."""
    for rel, old, new in edits:
        target = root / rel
        text = target.read_text(encoding="utf-8")
        if old not in text:
            return f"pattern missing in {rel}"
        expected = text.replace(old, new, 1)
        target.write_text(expected, encoding="utf-8")
        after = target.read_text(encoding="utf-8")
        # Confirm by the exact expected result. This also covers insertions, where ``new`` contains
        # ``old`` and the occurrence count of ``old`` therefore does not drop.
        if after != expected or after == text:
            return f"write not confirmed in {rel}"
    return None


def classify(
    returncode: int, output: str, junit: Path, *, expect_fail_closed: bool = False
) -> tuple[str, str]:
    """(verdict, evidence) for one pytest run of a mutated copy."""
    if expect_fail_closed:
        if returncode != 0 and FAIL_CLOSED_MESSAGE in output:
            return "CAUGHT", "module refused to import (fail-closed)"
        return "SURVIVED", f"module imported (exit {returncode})"
    if returncode in (3, 4):
        return "INFRASTRUCTURE", f"pytest internal/usage error (exit {returncode})"
    if returncode == 5:
        return "INFRASTRUCTURE", "no tests collected (exit 5)"
    if not junit.is_file():
        return "INFRASTRUCTURE", f"no JUnit report (exit {returncode})"
    # Trusted input: the report our own pytest subprocess just wrote into our private temp dir.
    root = ET.parse(junit).getroot()  # noqa: S314
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    cases = suite.findall("testcase") if suite is not None else []
    executed = [c for c in cases if c.find("skipped") is None]
    failures = [f for c in executed for f in c.findall("failure")]
    errors = [e for c in cases for e in c.findall("error")]
    collection = [c for c in cases if not c.get("classname") and c.find("error") is not None]
    if returncode == 2 or "error during collection" in output or collection:
        kind = (
            "import error"
            if ("ImportError" in output or "ModuleNotFoundError" in output)
            else ("collection error")
        )
        return "INVALID", f"{kind} (exit {returncode})"
    if returncode == 0:
        return "SURVIVED", f"{len(executed)} test(s) executed, all passed"
    if errors and not failures:
        return "INVALID", f"test error, not an assertion failure ({len(errors)} error(s))"
    assertion = [
        f for f in failures if (f.get("message") or "").lstrip().startswith(ASSERTION_PREFIXES)
    ]
    if returncode == 1 and executed and assertion:
        first = (assertion[0].get("message") or "").splitlines()[0][:70]
        return "CAUGHT", f"{len(executed)} test(s) executed; assertion failure: {first}"
    if failures:
        first = (failures[0].get("message") or "").splitlines()[0][:70]
        return "INVALID", f"failure was an unexpected exception, not an assertion: {first}"
    return "INFRASTRUCTURE", f"unclassified result (exit {returncode})"


PytestRun = tuple[int, str] | str  # (returncode, output) or an infrastructure reason


def _copy_backend(source: Path, dst: Path) -> str | None:
    """Copy the parts of ``backend/`` the tests need; return a reason on failure."""
    dst.mkdir()
    try:
        for name in COPY_DIRS:
            shutil.copytree(source / name, dst / name, ignore=shutil.ignore_patterns("__pycache__"))
        for name in COPY_FILES:
            shutil.copy2(source / name, dst / name)
        # The approval records are read from <repository>/docs/DECISIONS.md, next to the backend.
        decisions = source.parent / "docs" / "DECISIONS.md"
        if decisions.is_file():
            (dst.parent / "docs").mkdir(exist_ok=True)
            shutil.copy2(decisions, dst.parent / "docs" / "DECISIONS.md")
    except OSError as exc:
        return f"copy failed: {type(exc).__name__}"
    return None


def _run_pytest(root: Path, tests: str, junit: Path) -> PytestRun:
    try:
        run = subprocess.run(  # noqa: S603 - fixed interpreter and arguments, no shell
            [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
             "-p", "no:warnings", f"--junitxml={junit}", *tests.split()],
            cwd=root, capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return f"timeout: pytest exceeded {TIMEOUT_SECONDS} s"
    except OSError as exc:
        return f"could not start pytest: {type(exc).__name__}"
    return run.returncode, run.stdout + run.stderr


def baseline_verdict(returncode: int, junit: Path) -> tuple[bool, str]:
    """Pass only if pytest exited 0, at least one test executed, and none failed or errored."""
    if returncode != 0:
        return False, f"unmodified tests failed (exit {returncode})"
    if not junit.is_file():
        return False, "no JUnit report"
    # Trusted input: the report our own pytest subprocess just wrote into our private temp dir.
    root = ET.parse(junit).getroot()  # noqa: S314
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    cases = suite.findall("testcase") if suite is not None else []
    executed = [c for c in cases if c.find("skipped") is None]
    if any(c.find("failure") is not None or c.find("error") is not None for c in cases):
        return False, "failures or errors in the unmodified tests"
    if not executed:
        return False, "no test executed (all skipped or none collected)"
    return True, f"{len(executed)} test(s) passed unmodified"


def run_baseline(source: Path, tests: str) -> tuple[bool, str]:
    """Run ``tests`` on an UNMODIFIED copy; mutation verdicts are meaningful only if this passes."""
    with tempfile.TemporaryDirectory(prefix="nexoro-baseline-") as tmp:
        dst = Path(tmp) / "backend"
        reason = _copy_backend(source, dst)
        if reason is not None:
            return False, reason
        junit = Path(tmp) / "junit.xml"
        result = _run_pytest(dst, tests, junit)
        if isinstance(result, str):
            return False, result
        return baseline_verdict(result[0], junit)


def run_one(source: Path, mutation: Mutation, baseline: tuple[bool, str]) -> tuple[str, str]:
    """Run one mutation. A failing baseline means the tests cannot judge it: never CAUGHT."""
    label, edits, tests = mutation
    baseline_ok, baseline_detail = baseline
    if not baseline_ok:
        return "INFRASTRUCTURE", f"baseline failing: {baseline_detail}"
    with tempfile.TemporaryDirectory(prefix="nexoro-mutation-") as tmp:
        dst = Path(tmp) / "backend"
        reason = _copy_backend(source, dst)
        if reason is not None:
            return "INFRASTRUCTURE", reason
        reason = apply_edits(dst, edits)
        if reason is not None:
            return "NOT APPLIED", reason
        junit = Path(tmp) / "junit.xml"
        result = _run_pytest(dst, tests, junit)
        if isinstance(result, str):
            return ("TIMEOUT" if result.startswith("timeout") else "INFRASTRUCTURE"), result
        verdict, evidence = classify(
            result[0], result[1], junit, expect_fail_closed=FAIL_CLOSED in label
        )
        return verdict, f"applied; {evidence}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nexoro targeted security mutation runner")
    parser.add_argument("--stage", choices=(*STAGES, "all"), default="all")
    parser.add_argument("--only", default=None, help="run only mutations whose label starts so")
    parser.add_argument("--backend", type=Path, default=BACKEND)
    args = parser.parse_args(argv)
    stages = list(STAGES) if args.stage == "all" else [args.stage]
    selected = [
        (stage, mutation)
        for stage in stages
        for mutation in load_stage(stage)
        if not args.only or mutation[0].startswith(args.only)
    ]
    baselines: dict[str, tuple[bool, str]] = {}
    for _, (_, _, tests) in selected:
        if tests not in baselines:
            baselines[tests] = run_baseline(args.backend, tests)
    print("Baselines (unmodified source):")
    for tests, (ok, detail) in baselines.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {detail}  [{tests}]")
    results: list[tuple[str, str, str, str]] = []
    for stage, mutation in selected:
        verdict, evidence = run_one(args.backend, mutation, baselines[mutation[2]])
        results.append((stage, mutation[0], verdict, evidence))
    width = max((len(label) for _, label, _, _ in results), default=0)
    print("Mutations:")
    for stage, label, verdict, evidence in results:
        print(f"{stage:<5} {label:<{width}}  {verdict:<14}  {evidence}")
    passed = sum(ok for ok, _ in baselines.values())
    caught = sum(verdict == "CAUGHT" for _, _, verdict, _ in results)
    print(f"baselines {passed}/{len(baselines)} passed; {caught}/{len(results)} caught")
    return 0 if results and passed == len(baselines) and caught == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
