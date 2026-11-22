# ruff: noqa: F811
# F811: shared helpers/fixtures are imported from sibling test modules, then used by name.
"""Hook evidence by administrator export and offline replay (offline): export, import, refusal.

The "administrator" is simulated by serialising the same fake catalog answers the live capture tests
use, exactly as the exported SELECT would return them, so the round trip compares like with like.
"""

import ast
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import app.db.hook_evidence as hook_evidence
import app.db.hook_records as hook_records
from app.db.approval_records import validate
from app.db.hook_evidence import (
    EXPECTED_TRIGGERS,
    STAGE_A,
    EvidenceError,
    ReplaySession,
    bind,
    export_stage_a,
    export_stage_b,
    export_violations,
    import_evidence,
    parse_evidence,
    verify_definitions,
)
from app.db.inspection_checks import QueryResult, Unavailable
from app.db.inspection_sql import (
    Q_EVENT_TRIGGERS,
    Q_FUNCTION_DETAILS,
    Q_FUNCTION_EFFECTIVE_EXECUTE,
    Q_ROLE_CAPABILITIES,
    Q_SESSION,
)
from tests.test_approval_records import decisions
from tests.test_hook_records import answers_for, approved_for, session_for, text_of
from tests.test_inspection_event_triggers import SHA_B, details, trigger

ONE = frozenset({"ensure_rls"})


def stage_a_doc(answers: dict[str, Any] | None = None) -> dict[str, Any]:
    data = answers or answers_for()
    return {
        "format": 1,
        "stage": "a",
        "queries": {name: {"count": len(data[sql]), "rows": data[sql]} for name, sql in STAGE_A},
    }


def stage_b_doc(answers: dict[str, Any] | None = None) -> dict[str, Any]:
    data = answers or answers_for()
    key = "public.rls_auto_enable"
    return {
        "format": 1,
        "stage": "b",
        "queries": {
            "session": {"count": 1, "rows": data[Q_SESSION]},
            f"{key}:details": {
                "count": len(data[Q_FUNCTION_DETAILS]),
                "rows": data[Q_FUNCTION_DETAILS],
            },
            f"{key}:executors": {
                "count": len(data[Q_FUNCTION_EFFECTIVE_EXECUTE]),
                "rows": data[Q_FUNCTION_EFFECTIVE_EXECUTE],
            },
        },
    }


def dump(doc: dict[str, Any]) -> bytes:
    return json.dumps(doc).encode("utf-8")


def imported(
    a: dict[str, Any] | None = None, b: dict[str, Any] | None = None, expected: Any = ONE
) -> hook_records.Capture:
    return import_evidence(dump(a or stage_a_doc()), dump(b or stage_b_doc()), expected)


def without_source(text: str) -> str:
    return "\n".join(ln for ln in text.split("\n") if not ln.startswith("- evidence source:"))


# ---------------------------------------------------------------- export


def test_stage_a_wraps_every_fixed_query_verbatim_and_obeys_the_read_only_rules() -> None:
    sql = export_stage_a()
    for _, fixed in STAGE_A:
        assert fixed in sql
    assert export_violations(sql) == []
    assert sql.startswith("SELECT ") and ";" not in sql and "%" not in sql
    assert sql.count("AS evidence") == 1
    assert "'format', 1, 'stage', 'a'" in sql


def test_stage_b_binds_only_validated_names_and_covers_each_function() -> None:
    sql = export_stage_b(dump(stage_a_doc()), ONE)
    assert bind(Q_FUNCTION_DETAILS, ("public", "rls_auto_enable")) in sql
    assert bind(Q_FUNCTION_EFFECTIVE_EXECUTE, ("public", "rls_auto_enable")) in sql
    assert "'public.rls_auto_enable:details'" in sql and "'public.rls_auto_enable:executors'" in sql
    assert "'stage', 'b'" in sql
    assert export_violations(sql) == []
    assert "%s" not in sql


@pytest.mark.parametrize("name", ["Public", "a;b", "x'y", "a b", "", "a-b", "x" * 0 + "1a"])
def test_bind_refuses_names_that_are_not_plain_lower_case_identifiers(name: str) -> None:
    with pytest.raises(EvidenceError):
        bind(Q_FUNCTION_DETAILS, ("public", name))


def test_the_wrapper_check_still_rejects_anything_beyond_the_json_builders() -> None:
    sql = export_stage_a()
    assert export_violations(
        sql.replace("AS evidence", ", pg_catalog.set_config('a','b',false) AS evidence")
    )
    assert export_violations(sql + "; SELECT 1")
    assert export_violations(sql.replace("SELECT ", "UPDATE ", 1))
    assert export_violations(sql.replace("pg_catalog.to_jsonb(", "pg_sleep(", 1))


def test_stage_b_is_built_only_from_valid_stage_a_evidence() -> None:
    bad = stage_a_doc()
    bad["queries"]["event_triggers"]["rows"][0]["function_name"] = "Rls_Auto"
    with pytest.raises(EvidenceError):
        export_stage_b(dump(bad), ONE)
    with pytest.raises(EvidenceError):
        export_stage_b(b"not json", ONE)


# ---------------------------------------------------------------- import and round trip


def test_the_replay_gives_exactly_the_live_capture() -> None:
    live = hook_records.capture(session_for())
    replayed = imported()
    assert without_source(text_of(replayed)) == without_source(text_of(live))
    assert replayed.records == live.records and replayed.unresolved == live.unresolved
    assert replayed.source == hook_records.SOURCE_SUPPLIED


def test_seven_triggers_round_trip_with_the_default_expectation() -> None:
    rows = [trigger(trigger_name=name) for name in sorted(EXPECTED_TRIGGERS)]
    answers = answers_for(**{Q_EVENT_TRIGGERS: rows})
    result = import_evidence(dump(stage_a_doc(answers)), dump(stage_b_doc(answers)))
    assert [r.trigger for r in result.records] == sorted(EXPECTED_TRIGGERS)
    live = hook_records.capture(session_for(**{Q_EVENT_TRIGGERS: rows}))
    assert without_source(text_of(result)) == without_source(text_of(live))


def test_imported_evidence_is_never_an_approval(tmp_path: Path) -> None:
    result = imported()
    text = text_of(result)
    assert "administrator-supplied export" in text and "declared, not machine-verified" in text
    document = json.loads(hook_records.render_json(result))
    assert document["approval"] is False and document["target"] == "nexoro-test (declared)"
    assert document["source"] == hook_records.SOURCE_SUPPLIED
    outcome = validate((approved_for(),), None, None, decisions(tmp_path, text), tmp_path)
    assert outcome.triggers == () and outcome.problems  # placeholders refuse it


# ---------------------------------------------------------------- fail closed: stage A


def _del(doc: dict[str, Any], key: str) -> None:
    del doc["queries"][key]


STAGE_A_REFUSALS: dict[str, Callable[[dict[str, Any]], object]] = {
    "missing query": lambda d: _del(d, "role_snapshot"),
    "extra query": lambda d: d["queries"].update({"settings": {"count": 0, "rows": []}}),
    "count too high": lambda d: d["queries"]["role_snapshot"].update(count=999),
    "truncated rows": lambda d: d["queries"]["role_snapshot"]["rows"].pop(),
    "format 2": lambda d: d.update(format=2),
    "format true": lambda d: d.update(format=True),
    "wrong stage": lambda d: d.update(stage="b"),
    "extra top-level key": lambda d: d.update(note="x"),
    "rows differ in columns": lambda d: d["queries"]["role_snapshot"]["rows"][0].update(extra=1),
    "nested object": lambda d: d["queries"]["role_snapshot"]["rows"][0].update(x={"a": 1}),
    "float": lambda d: d["queries"]["role_snapshot"]["rows"][0].update(x=1.5),
    "wrong role": lambda d: d["queries"]["session"]["rows"][0].update(user_name="anon"),
    "wrong database": lambda d: d["queries"]["session"]["rows"][0].update(database_name="x"),
    "no version": lambda d: d["queries"]["session"]["rows"][0].update(server_version_num="17.0"),
    "two session rows": lambda d: d["queries"]["session"].update(
        count=2, rows=d["queries"]["session"]["rows"] * 2
    ),
    "unnamed trigger": lambda d: d["queries"]["event_triggers"]["rows"][0].update(
        trigger_name=None
    ),
    "unexpected trigger": lambda d: d["queries"]["event_triggers"].update(
        count=2,
        rows=[*d["queries"]["event_triggers"]["rows"], {**trigger(trigger_name="extra_hook")}],
    ),
    "trigger twice": lambda d: d["queries"]["event_triggers"].update(
        count=2, rows=d["queries"]["event_triggers"]["rows"] * 2
    ),
    "missing trigger": lambda d: d["queries"]["event_triggers"].update(count=0, rows=[]),
    "function name not plain": lambda d: d["queries"]["event_triggers"]["rows"][0].update(
        function_name="Rls"
    ),
    "function missing": lambda d: d["queries"]["event_triggers"]["rows"][0].update(
        function_name=None
    ),
}


@pytest.mark.parametrize("case", sorted(STAGE_A_REFUSALS))
def test_stage_a_refusals(case: str) -> None:
    # rows are shared with the fixtures: work on a deep copy so cases stay independent
    doc: dict[str, Any] = json.loads(json.dumps(stage_a_doc()))
    STAGE_A_REFUSALS[case](doc)
    with pytest.raises(EvidenceError):
        imported(a=doc)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{",
        b"[]",
        b"\xff\xfe",
        b'{"format":1,"format":1,"stage":"a","queries":{}}',
        b'{"format":NaN,"stage":"a","queries":{}}',
        b'{"format":Infinity,"stage":"a","queries":{}}',
        b"x" * (hook_evidence.MAX_BYTES + 1),
    ],
)
def test_malformed_input_is_refused_with_a_value_free_message(raw: bytes) -> None:
    with pytest.raises(EvidenceError) as excinfo:
        parse_evidence(raw, "a", {"session"})
    assert "secret" not in str(excinfo.value)


def test_a_duplicate_key_anywhere_in_the_json_is_refused() -> None:
    text = json.dumps(stage_a_doc())
    doubled = text.replace('"count": 1,', '"count": 1, "count": 1,', 1)
    assert doubled != text
    with pytest.raises(EvidenceError, match="duplicate"):
        import_evidence(doubled.encode(), dump(stage_b_doc()), ONE)


def test_an_unexpected_trigger_set_is_refused_by_default() -> None:
    with pytest.raises(EvidenceError, match="missing"):
        import_evidence(dump(stage_a_doc()), dump(stage_b_doc()))  # only 1 of the 7 expected


# ---------------------------------------------------------------- fail closed: stage B, snapshots


def _b(change: Any) -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(json.dumps(stage_b_doc()))
    change(doc)
    return doc


STAGE_B_REFUSALS: dict[str, Callable[[dict[str, Any]], object]] = {
    "missing function": lambda d: d["queries"].pop("public.rls_auto_enable:executors"),
    "extra function": lambda d: d["queries"].update(
        {"public.other:details": {"count": 0, "rows": []}}
    ),
    "two detail rows": lambda d: d["queries"]["public.rls_auto_enable:details"].update(
        count=2, rows=d["queries"]["public.rls_auto_enable:details"]["rows"] * 2
    ),
    "no detail row": lambda d: d["queries"]["public.rls_auto_enable:details"].update(
        count=0, rows=[]
    ),
    "wrong stage": lambda d: d.update(stage="a"),
    "other server version": lambda d: d["queries"]["session"]["rows"][0].update(
        server_version_num="160004"
    ),
    "other database": lambda d: d["queries"]["session"]["rows"][0].update(database_name="x"),
    "count mismatch": lambda d: d["queries"]["public.rls_auto_enable:executors"].update(count=1),
}


@pytest.mark.parametrize("case", sorted(STAGE_B_REFUSALS))
def test_stage_b_refusals(case: str) -> None:
    with pytest.raises(EvidenceError):
        imported(b=_b(STAGE_B_REFUSALS[case]))


def test_a_hook_function_that_changed_between_the_stages_is_not_drafted() -> None:
    """Inconsistent snapshots: stage B sees another hash than stage A's trigger row."""
    answers = answers_for(**{Q_FUNCTION_DETAILS: [details(definition_sha256=SHA_B)]})
    result = import_evidence(dump(stage_a_doc()), dump(stage_b_doc(answers)), ONE)
    assert result.records == []
    assert any("not confirmed" in reason for _, reason in result.unresolved)


def test_an_incomplete_role_snapshot_is_not_drafted() -> None:
    answers = answers_for(**{Q_ROLE_CAPABILITIES: []})
    result = import_evidence(dump(stage_a_doc(answers)), dump(stage_b_doc()), ONE)
    assert result.records == [] and result.unresolved


def test_a_hostile_value_is_unresolved_exactly_as_in_the_live_capture() -> None:
    answers = answers_for(**{Q_EVENT_TRIGGERS: [trigger(tags=["CREATE TABLE\nreviewed-by: x"])]})
    result = import_evidence(dump(stage_a_doc(answers)), dump(stage_b_doc()), ONE)
    assert result.records == []
    assert "reviewed-by: x" not in text_of(result)


# ---------------------------------------------------------------- replay session and module hygiene


def _rows(result: QueryResult) -> list[Any]:
    assert not isinstance(result, Unavailable)
    return list(result)


def test_the_replay_session_answers_only_the_exported_queries() -> None:
    a = parse_evidence(dump(stage_a_doc()), "a", hook_evidence.STAGE_A_NAMES)
    b = parse_evidence(
        dump(stage_b_doc()),
        "b",
        {"session", "public.rls_auto_enable:details", "public.rls_auto_enable:executors"},
    )
    session = ReplaySession(a, b)
    [row] = _rows(session.query(Q_SESSION))
    assert row["user_name"] == "postgres"
    assert len(_rows(session.query(Q_FUNCTION_DETAILS, ("public", "rls_auto_enable")))) == 1
    with pytest.raises(EvidenceError):
        session.query(Q_FUNCTION_DETAILS, ("public", "unknown_fn"))
    with pytest.raises(EvidenceError):
        session.query("SELECT 1")
    with pytest.raises(EvidenceError):
        session.query(Q_FUNCTION_DETAILS)


def test_the_module_cannot_connect_read_files_by_itself_or_write() -> None:
    tree = ast.parse(Path(hook_evidence.__file__).read_text(encoding="utf-8"))
    imported_names = {
        name
        for node in ast.walk(tree)
        for name in (
            [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else ([node.module or ""] if isinstance(node, ast.ImportFrom) else [])
        )
    }
    assert not any(
        n.split(".")[0] in {"psycopg", "sqlalchemy", "socket", "os"} for n in imported_names
    )
    assert not any(
        "env_files" in n or ".engine" in n or n.endswith(".guard") for n in imported_names
    )
    calls = {
        node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    }
    assert calls.isdisjoint({"write_text", "write_bytes", "open", "connect", "execute", "cursor"})


# ---------------------------------------------------------------- command line


def test_cli_export_and_import(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert hook_evidence.main(["export-a"]) == 0
    assert capsys.readouterr().out.startswith("SELECT pg_catalog.jsonb_build_object(")
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_bytes(dump(stage_a_doc()))
    b.write_bytes(dump(stage_b_doc()))
    # The default expectation is the seven known triggers: one is not enough, so nothing is drafted.
    assert hook_evidence.main(["export-b", "--stage-a", str(a)]) == 2
    assert capsys.readouterr().out.startswith("ERROR: event_triggers: missing")
    assert hook_evidence.main(["import", "--stage-a", str(a), "--stage-b", str(b)]) == 2
    capsys.readouterr()
    rows = [trigger(trigger_name=name) for name in sorted(EXPECTED_TRIGGERS)]
    answers = answers_for(**{Q_EVENT_TRIGGERS: rows})
    a.write_bytes(dump(stage_a_doc(answers)))
    b.write_bytes(dump(stage_b_doc(answers)))
    assert hook_evidence.main(["export-b", "--stage-a", str(a)]) == 0
    assert "'stage', 'b'" in capsys.readouterr().out
    assert hook_evidence.main(["import", "--stage-a", str(a), "--stage-b", str(b)]) == 0
    out = capsys.readouterr().out
    assert out.count("#### Hook approval:") == 7 and "UNFILLED" in out
    assert (
        hook_evidence.main(["import", "--stage-a", str(a), "--stage-b", str(b), "--format", "json"])
        == 0
    )
    assert json.loads(capsys.readouterr().out)["approval"] is False
    assert (
        hook_evidence.main(["import", "--stage-a", str(tmp_path / "none"), "--stage-b", str(b)])
        == 2
    )
    assert "could not be read" in capsys.readouterr().out


# ---------------------------------------------------------------- full definitions


TEXT = "CREATE FUNCTION public.rls_auto_enable()\n RETURNS event_trigger\n AS $f$ BEGIN END $f$\n"
TEXT_SHA = hashlib.sha256(TEXT.encode()).hexdigest()


def _definition_docs() -> tuple[bytes, bytes]:
    row = details(definition_sha256=TEXT_SHA, definition_bytes=len(TEXT.encode()))
    answers = answers_for(
        **{Q_FUNCTION_DETAILS: [row], Q_EVENT_TRIGGERS: [trigger(definition_sha256=TEXT_SHA)]}
    )
    return dump(stage_a_doc(answers)), dump(stage_b_doc(answers))


def _definitions(**changes: Any) -> bytes:
    row = {
        "schema_name": "public",
        "function_name": "rls_auto_enable",
        "sha256": TEXT_SHA,
        "definition": TEXT,
        **changes,
    }
    return json.dumps([row]).encode()


def test_definitions_verified_four_ways_are_returned_verbatim() -> None:
    a, b = _definition_docs()
    assert verify_definitions(_definitions(), a, b, ONE) == [("public.rls_auto_enable", TEXT)]


@pytest.mark.parametrize(
    "changes",
    [
        {"definition": TEXT.replace("\n", "\r\n")},  # altered text, hash no longer fits
        {"definition": TEXT + " "},
        {"sha256": "b" * 64},  # supplied hash disagrees with the text
        {"sha256": TEXT_SHA.upper()},
        {"definition": ""},
        {"function_name": "other"},  # missing and unexpected function
    ],
)
def test_definition_refusals(changes: dict[str, Any]) -> None:
    a, b = _definition_docs()
    with pytest.raises(EvidenceError):
        verify_definitions(_definitions(**changes), a, b, ONE)


def test_a_text_that_does_not_match_stage_a_or_b_is_refused() -> None:
    other = "CREATE FUNCTION x() ..."
    sha = hashlib.sha256(other.encode()).hexdigest()
    a, b = _definition_docs()  # stage A/B carry the hash of TEXT, not of ``other``
    with pytest.raises(EvidenceError, match="stage A"):
        verify_definitions(_definitions(definition=other, sha256=sha), a, b, ONE)


@pytest.mark.parametrize("raw", [b"{}", b'[{"x":1}]', b"[1]", b"not json", b"[]"])
def test_malformed_definitions_are_refused(raw: bytes) -> None:
    a, b = _definition_docs()
    with pytest.raises(EvidenceError):
        verify_definitions(raw, a, b, ONE)


def test_a_duplicate_function_row_is_refused() -> None:
    a, b = _definition_docs()
    twice = json.dumps(json.loads(_definitions()) * 2).encode()
    with pytest.raises(EvidenceError, match="twice"):
        verify_definitions(twice, a, b, ONE)


def test_a_stage_b_size_mismatch_is_refused() -> None:
    row = details(definition_sha256=TEXT_SHA, definition_bytes=1)
    answers = answers_for(
        **{Q_FUNCTION_DETAILS: [row], Q_EVENT_TRIGGERS: [trigger(definition_sha256=TEXT_SHA)]}
    )
    with pytest.raises(EvidenceError, match="size"):
        verify_definitions(
            _definitions(), dump(stage_a_doc(answers)), dump(stage_b_doc(answers)), ONE
        )


def test_the_definitions_sql_is_one_read_only_select_with_the_canonical_hash() -> None:
    sql = hook_evidence.DEFINITIONS_SQL
    assert export_violations(sql) == []
    assert sql.startswith("SELECT ") and ";" not in sql
    assert (
        "pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.pg_get_functiondef(p.oid), 'UTF8'))"
        in sql
    )
