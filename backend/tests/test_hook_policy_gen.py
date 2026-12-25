"""Hook policy generator and T9 dry run (offline): strict inputs, validated output, no approvals.

Synthetic evidence only: one definer hook for ``public.rls_auto_enable`` and one invoker hook
with an empty ``search_path`` (the shape of the six real ones). Every governance value below is a
test value passed as an argument; nothing here is a real approval.
"""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

import app.db.hook_policy_gen as gen
import app.db.inspection as inspection
from app.db import ddl_hook_policy as policy
from app.db.approval_records import validate
from tests.test_hook_gate import SESSION_ROW
from tests.test_inspection_event_triggers import details, evidence, executor_rows, trigger

EXPECTED = frozenset({"ensure_rls", "issue_x"})
RLS_TEXT = "CREATE FUNCTION public.rls_auto_enable()\n RETURNS event_trigger\n SECURITY DEFINER\n"
X_TEXT = "CREATE FUNCTION extensions.set_x()\n RETURNS event_trigger\n SET search_path TO ''\n"
SESSION = dict(SESSION_ROW)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _rows() -> tuple[dict[str, Any], dict[str, Any]]:
    rls = trigger(
        security_definer=True,
        function_config=["search_path=pg_catalog, pg_temp"],
        definition_sha256=_sha(RLS_TEXT),
    )
    x = trigger(
        trigger_name="issue_x",
        function_schema="extensions",
        function_name="set_x",
        function_config=['search_path=""'],
        definition_sha256=_sha(X_TEXT),
        tags=None,
    )
    return rls, x


def _details() -> dict[str, dict[str, Any]]:
    return {
        "public.rls_auto_enable": details(
            security_definer=True,
            function_config=["search_path=pg_catalog, pg_temp"],
            definition_sha256=_sha(RLS_TEXT),
            definition_bytes=len(RLS_TEXT.encode()),
        ),
        "extensions.set_x": details(
            schema_name="extensions",
            function_name="set_x",
            function_config=['search_path=""'],
            definition_sha256=_sha(X_TEXT),
            definition_bytes=len(X_TEXT.encode()),
        ),
    }


def _block(rows: list[Any]) -> dict[str, Any]:
    return {"count": len(rows), "rows": rows}


def evidence_files(mutate: Any = None) -> tuple[bytes, bytes, bytes]:
    ev: Any = evidence()
    rls, x = _rows()
    a = {
        "format": 1,
        "stage": "a",
        "queries": {
            "session": _block([SESSION]),
            "event_triggers": _block([rls, x]),
            "role_snapshot": _block(ev.roles),
            "membership_edges": _block(ev.edges),
            "database_owner": _block(ev.database_owner),
            "role_capabilities": _block(ev.capabilities),
        },
    }
    queries: dict[str, Any] = {"session": _block([SESSION])}
    for key, row in _details().items():
        queries[f"{key}:details"] = _block([row])
        queries[f"{key}:executors"] = _block(executor_rows(["postgres"]))
    b = {"format": 1, "stage": "b", "queries": queries}
    texts = {"public.rls_auto_enable": RLS_TEXT, "extensions.set_x": X_TEXT}
    defs = [
        {
            "schema_name": k.split(".")[0],
            "function_name": k.split(".")[1],
            "sha256": _sha(t),
            "definition": t,
        }
        for k, t in texts.items()
    ]
    if mutate is not None:
        mutate(a, b, defs)
    return (json.dumps(a).encode(), json.dumps(b).encode(), json.dumps(defs).encode())


STATEMENTS = {
    anchor: {
        "evidence-source": "synthetic test read",
        "evidence-review": "synthetic test review",
        "properties-verified": "synthetic test verification",
    }
    for anchor in (
        "ensure-rls",
        "issue-x",
        "disposition-issue-x-invoker-search-path",
        "supabase-facts",
    )
}
DISPOSITION = {
    "trigger": "issue_x",
    "finding_type": "invoker search_path",
    "rationale": "synthetic rationale, long enough to be a real sentence",
}
FACTS = {
    "supautils_version": "synthetic-1.0",
    "event_trigger_owners": ["supabase_admin"],
    "ownership_transfer_by": ["supabase_admin"],
    "fires_for": {role: True for role in policy.DDL_EXECUTING_ROLES},
    "function_execution_roles": {role: role for role in policy.DDL_EXECUTING_ROLES},
}


def governance(**overrides: Any) -> gen.Governance:
    fields: dict[str, Any] = {
        "reviewed_by": "Test Reviewer",
        "approved_by": "Test Approver",
        "reviewed_on": "2026-11-14",
        "statements": STATEMENTS,
        "dispositions": [DISPOSITION],
        "facts": FACTS,
    }
    fields.update(overrides)
    return gen.Governance(**fields)


def make(gov: gen.Governance, files: tuple[bytes, bytes, bytes] | None = None) -> gen.Generated:
    a, b, d = files or evidence_files()
    return gen.generate(a, b, d, gov, EXPECTED)


def problems_of(gov: gen.Governance, files: tuple[bytes, bytes, bytes] | None = None) -> list[str]:
    with pytest.raises(gen.GenerationError) as info:
        make(gov, files)
    return info.value.problems


# ---------------------------------------------------------------- valid generation


def test_complete_governance_generates_records_that_validate_and_a_round_trippable_policy(
    tmp_path: Path,
) -> None:
    made = make(governance())
    assert made.anchors == (
        "ensure-rls",
        "issue-x",
        "disposition-issue-x-invoker-search-path",
        "supabase-facts",
    )
    assert "hash-comparison: match" in made.records and "Test Reviewer" in made.records
    assert "UNFILLED" not in made.records and "<" not in made.records
    namespace = {n: getattr(policy, n) for n in dir(policy) if not n.startswith("_")}
    exec(made.policy, namespace)  # noqa: S102 - the generated, repr-based text under test
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "DECISIONS.md").write_text(made.records, encoding="utf-8")
    result = validate(
        namespace["APPROVED_EVENT_TRIGGERS"],
        namespace["APPROVED_RLS_AUTO_ENABLE"],
        namespace["SUPABASE_EVENT_TRIGGER_FACTS"],
        docs / "DECISIONS.md",
        tmp_path,
        namespace["APPROVED_FINDING_DISPOSITIONS"],
    )
    assert result.problems == ()
    assert len(result.triggers) == 2 and result.function is not None and result.facts is not None
    [disposition] = result.dispositions
    assert disposition.finding_detail.startswith("function SET clause: search_path=(empty)")
    assert disposition.function_sha256 == _sha(X_TEXT)


def test_generation_never_touches_the_real_policy_or_decisions() -> None:
    decisions = Path(__file__).resolve().parents[2] / "docs" / "DECISIONS.md"
    before = hashlib.sha256(decisions.read_bytes()).hexdigest()

    def state() -> tuple[object, ...]:
        return (
            policy.APPROVED_EVENT_TRIGGERS,
            policy.APPROVED_FINDING_DISPOSITIONS,
            policy.APPROVED_RLS_AUTO_ENABLE,
            policy.SUPABASE_EVENT_TRIGGER_FACTS,
        )

    first = state()
    make(governance())
    assert hashlib.sha256(decisions.read_bytes()).hexdigest() == before
    assert state() == first


def test_dispositions_and_facts_are_optional() -> None:
    only = {k: v for k, v in STATEMENTS.items() if k in ("ensure-rls", "issue-x")}
    made = make(governance(dispositions=[], facts=None, statements=only))
    assert made.anchors == ("ensure-rls", "issue-x") and "disposition-" not in made.records


# ---------------------------------------------------------------- identities


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"reviewed_by": ""}, "reviewer is missing"),
        ({"approved_by": "   "}, "approver is missing"),
        ({"reviewed_by": "<REVIEWER: a named person>"}, "reviewer is a placeholder"),
        ({"approved_by": "UNFILLED"}, "approver is a placeholder"),
        ({"reviewed_by": "unknown"}, "reviewer is a placeholder"),
        ({"approved_by": "tbd"}, "approver is a placeholder"),
        ({"approved_by": "test reviewer"}, "different person"),
        ({"reviewed_on": ""}, "review date"),
        ({"reviewed_on": "14/11/2026"}, "review date"),
        ({"reviewed_by": "a\nb"}, "one trimmed line"),
    ],
)
def test_missing_or_placeholder_identities_are_refused(
    overrides: dict[str, str], needle: str
) -> None:
    assert any(needle in p for p in problems_of(governance(**overrides)))


# ---------------------------------------------------------------- statements


def _without(anchor: str, key: str | None = None) -> dict[str, dict[str, str]]:
    copy = {a: dict(v) for a, v in STATEMENTS.items()}
    if key is None:
        del copy[anchor]
    else:
        del copy[anchor][key]
    return copy


@pytest.mark.parametrize(
    ("statements", "needle"),
    [
        (_without("ensure-rls"), "ensure-rls: statements missing"),
        (_without("issue-x", "evidence-review"), "issue-x: statements must be exactly"),
        (_without("disposition-issue-x-invoker-search-path"), "statements missing"),
        (_without("supabase-facts"), "supabase-facts: statements missing"),
        (
            {**STATEMENTS, "ghost": STATEMENTS["issue-x"]},
            "statements for an unknown record: ghost",
        ),
        (
            {**STATEMENTS, "issue-x": {**STATEMENTS["issue-x"], "evidence-source": "<TO WRITE>"}},
            "evidence-source is a placeholder",
        ),
        (
            {**STATEMENTS, "issue-x": {**STATEMENTS["issue-x"], "evidence-review": "a\nb"}},
            "one trimmed line",
        ),
        (
            {**STATEMENTS, "issue-x": {**STATEMENTS["issue-x"], "properties-verified": "n/a"}},
            "is a placeholder",
        ),
        ({**STATEMENTS, "issue-x": {**STATEMENTS["issue-x"], "extra": "x"}}, "must be exactly"),
    ],
)
def test_missing_or_unwritten_statements_are_refused(statements: Any, needle: str) -> None:
    assert any(needle in p for p in problems_of(governance(statements=statements)))


def test_every_problem_is_reported_at_once_and_nothing_is_generated() -> None:
    found = problems_of(governance(reviewed_by="", statements={}))
    assert len(found) >= 5 and any("reviewer" in p for p in found)


# ---------------------------------------------------------------- dispositions


@pytest.mark.parametrize(
    ("item", "needle"),
    [
        ({**DISPOSITION, "rationale": ""}, "rationale is missing"),
        ({**DISPOSITION, "rationale": "too short"}, "too short"),
        ({**DISPOSITION, "rationale": "<UNFILLED: rationale to be written>"}, "placeholder"),
        (
            {**DISPOSITION, "rationale": "line one of the rationale\nline two of it"},
            "one trimmed line",
        ),
        ({"trigger": "issue_x", "finding_type": "invoker search_path"}, "exactly trigger"),
        ({**DISPOSITION, "extra": "x"}, "exactly trigger"),
        ({**DISPOSITION, "finding_type": "EXECUTE"}, "can never be accepted"),
        ({**DISPOSITION, "finding_type": "*"}, "can never be accepted"),
    ],
)
def test_incomplete_or_ineligible_dispositions_are_refused(item: Any, needle: str) -> None:
    assert any(needle in p for p in problems_of(governance(dispositions=[item])))


def test_a_duplicate_disposition_is_refused() -> None:
    assert any(
        "duplicate" in p for p in problems_of(governance(dispositions=[DISPOSITION, DISPOSITION]))
    )


def test_a_disposition_for_the_rls_hook_or_an_unknown_hook_is_refused() -> None:
    for item in (
        {**DISPOSITION, "trigger": "ensure_rls"},  # no such finding, and rls_auto_enable never
        {**DISPOSITION, "trigger": "ghost"},
    ):
        found = problems_of(governance(dispositions=[item]))
        assert found, item


def test_a_disposition_without_a_matching_attention_finding_is_refused() -> None:
    """ensure_rls has no ATTENTION invoker finding (it is a pinned definer): nothing to accept."""
    found = problems_of(governance(dispositions=[{**DISPOSITION, "trigger": "ensure_rls"}]))
    assert any("not an eligible hook" in p or "no such ATTENTION finding" in p for p in found)


# ---------------------------------------------------------------- facts


@pytest.mark.parametrize(
    "facts",
    [
        {k: v for k, v in FACTS.items() if k != "fires_for"},
        {**FACTS, "supautils_version": "UNKNOWN"},
        {**FACTS, "supautils_version": ""},
        {**FACTS, "event_trigger_owners": []},
        {**FACTS, "fires_for": {"postgres": True}},
        {**FACTS, "fires_for": {r: "yes" for r in policy.DDL_EXECUTING_ROLES}},
        {**FACTS, "function_execution_roles": {"postgres": "postgres"}},
        {**FACTS, "extra": 1},
    ],
)
def test_incomplete_facts_are_refused(facts: Any) -> None:
    assert problems_of(governance(facts=facts))


# ---------------------------------------------------------------- evidence


def test_the_hash_comparison_is_mandatory_and_mismatched_definitions_are_refused() -> None:
    def tamper(a: Any, b: Any, defs: list[dict[str, str]]) -> None:
        defs[1]["definition"] += " "

    assert any("evidence" in p for p in problems_of(governance(), evidence_files(tamper)))


def test_unexpected_evidence_is_refused() -> None:
    a, b, d = evidence_files()
    with pytest.raises(gen.GenerationError):
        gen.generate(a, b, d, governance(), frozenset({"ensure_rls"}))  # issue_x is unexpected


# ---------------------------------------------------------------- command line


def _write(tmp_path: Path, name: str, content: Any) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(content), encoding="utf-8")
    return str(path)


def _argv(tmp_path: Path, command: str, **extra: str | None) -> list[str]:
    a, b, d = evidence_files()
    for name, data in (("a.json", a), ("b.json", b), ("d.json", d)):
        (tmp_path / name).write_bytes(data)
    argv = [
        command,
        "--stage-a",
        str(tmp_path / "a.json"),
        "--stage-b",
        str(tmp_path / "b.json"),
        "--definitions",
        str(tmp_path / "d.json"),
    ]
    for flag, value in extra.items():
        if value is not None:
            argv += [f"--{flag.replace('_', '-')}", value]
    return argv


def _use_synthetic_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI reads the test profile; give it the synthetic hook set of this module's evidence."""
    synthetic = gen.Target("test", EXPECTED, frozenset(), "", "nexoro-test")
    monkeypatch.setitem(gen.TARGETS, "test", synthetic)


def test_the_cli_refuses_without_identities_and_creates_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_synthetic_profile(monkeypatch)
    out = tmp_path / "out"
    code = gen.main(_argv(tmp_path, "generate", out_dir=str(out)))
    assert code == 2 and not out.exists()
    printed = capsys.readouterr().out
    assert (
        printed.startswith("REFUSED: nothing was generated.") and "reviewer is missing" in printed
    )


def test_the_cli_writes_two_files_and_never_overwrites(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_synthetic_profile(monkeypatch)
    out = tmp_path / "out"
    argv = _argv(
        tmp_path,
        "generate",
        out_dir=str(out),
        reviewed_by="Test Reviewer",
        approved_by="Test Approver",
        reviewed_on="2026-11-14",
        statements=_write(tmp_path, "s.json", STATEMENTS),
        dispositions=_write(tmp_path, "disp.json", [DISPOSITION]),
        facts=_write(tmp_path, "f.json", FACTS),
    )
    assert gen.main(argv) == 0
    assert sorted(p.name for p in out.iterdir()) == [gen.DECISIONS_FILE, gen.POLICY_FILE]
    first = (out / gen.DECISIONS_FILE).read_bytes()
    assert b"\xef\xbb\xbf" not in first[:3] and b"\r" not in first
    assert "Not applied" in capsys.readouterr().out
    assert gen.main(argv) == 2  # the files exist: refused, and not overwritten
    assert (out / gen.DECISIONS_FILE).read_bytes() == first


def test_generate_requires_definitions() -> None:
    with pytest.raises(SystemExit):
        gen._parser().parse_args(["generate", "--stage-a", "a", "--stage-b", "b", "--out-dir", "o"])


# ---------------------------------------------------------------- dry run


def test_the_dry_run_lists_every_unresolved_governance_item_as_a_blocker() -> None:
    a, b, d = evidence_files()
    report = "\n".join(gen.dry_run(a, b, d, gen.Governance(), EXPECTED))
    for needle in (
        "reviewer is missing",
        "approver is missing",
        "review date",
        "ensure-rls: statements missing",
        "issue-x: statements missing",
        "R7 facts record is not supplied",
        "finding not accepted (stays blocking): trigger issue_x, invoker search_path",
        "added by a reviewed commit",
    ):
        assert needle in report, needle
    assert "T9 summary: ATTENTION: BLOCKED" in report
    assert "cleared" not in report.lower()


def test_the_dry_run_never_replaces_the_real_policy_lookup() -> None:
    original = getattr(inspection, "validated_policy")  # noqa: B009
    a, b, d = evidence_files()
    gen.dry_run(a, b, d, governance(), EXPECTED)
    assert getattr(inspection, "validated_policy") is original  # noqa: B009

    def boom(session: Any) -> Any:
        raise RuntimeError("evaluation failed")

    real = inspection.inspect_event_triggers
    setattr(inspection, "inspect_event_triggers", boom)  # noqa: B010
    try:
        with pytest.raises(RuntimeError):
            gen.dry_run(a, b, d, governance(), EXPECTED)
    finally:
        setattr(inspection, "inspect_event_triggers", real)  # noqa: B010
    restored = getattr(inspection, "validated_policy") is original  # noqa: B009
    assert restored


def test_the_dry_run_evaluates_the_generated_policy_as_if_committed() -> None:
    a, b, d = evidence_files()
    report = gen.dry_run(a, b, d, governance(), EXPECTED)
    text = "\n".join(report)
    assert "validate. As if committed:" in text
    assert report[0] == "BLOCKERS (unresolved):"
    assert "process: policy entries and DECISIONS.md records are added by a reviewed commit" in text
    assert "reviewer is missing" not in text and "statements missing" not in text


def test_the_dry_run_with_a_changed_function_hash_blocks() -> None:
    def tamper(a: Any, b: Any, defs: list[dict[str, str]]) -> None:
        defs[0]["definition"] += " "

    a, b, d = evidence_files(tamper)
    assert gen.dry_run(a, b, d, governance(), EXPECTED)[0].startswith("BLOCKER evidence:")
