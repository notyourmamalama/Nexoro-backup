# ruff: noqa: F811
# F811: shared helpers/fixtures are imported from sibling test modules, then used by name.
"""Hook record capture (offline): safe, deterministic, validator-compatible, never an approval."""

import ast
import json
import types
from pathlib import Path
from typing import Any

import psycopg
import pytest

import app.db.hook_records as hook_records
from app.db.approval_records import (
    is_unfilled,
    parse_record,
    record_blocks,
    trigger_values,
    validate,
)
from app.db.ddl_hook_policy import ApprovalRecord
from app.db.inspection import InspectionError, ReadOnlySession, inspect_event_triggers
from app.db.inspection_sql import (
    INSPECTION_QUERIES,
    Q_DATABASE_OWNER,
    Q_EVENT_TRIGGERS,
    Q_FUNCTION_DETAILS,
    Q_FUNCTION_EFFECTIVE_EXECUTE,
    Q_MEMBERSHIP_EDGES,
    Q_ROLE_CAPABILITIES,
    Q_ROLE_SNAPSHOT,
    Q_SESSION,
    SAVEPOINT_STATEMENTS,
)
from tests.test_approval_records import decisions
from tests.test_hook_gate import SESSION_ROW, RawConn
from tests.test_inspection import (  # noqa: F401 - offline fixture and fakes shared with that module
    Connector,
    _offline,
    backend_dir,
)
from tests.test_inspection_event_triggers import (
    SHA_A,
    ctx,
    details,
    evidence,
    executor_rows,
    function_approval,
    trigger,
    trigger_approval,
)

HUMAN_KEYS = [k for k, _ in hook_records.HUMAN_FIELDS]


def answers_for(**overrides: Any) -> dict[str, Any]:
    ev = evidence()
    return {
        Q_SESSION: [SESSION_ROW],
        Q_EVENT_TRIGGERS: [trigger()],
        Q_FUNCTION_DETAILS: [details()],
        Q_FUNCTION_EFFECTIVE_EXECUTE: executor_rows(["postgres"]),
        Q_ROLE_SNAPSHOT: ev.roles,
        Q_MEMBERSHIP_EDGES: ev.edges,
        Q_DATABASE_OWNER: ev.database_owner,
        Q_ROLE_CAPABILITIES: ev.capabilities,
        **overrides,
    }


def session_for(**overrides: Any) -> ReadOnlySession:
    session = ReadOnlySession(RawConn(answers_for(**overrides)))
    session.info = dict(SESSION_ROW)
    return session


def captured(**overrides: Any) -> hook_records.Capture:
    return hook_records.capture(session_for(**overrides))


def text_of(result: hook_records.Capture) -> str:
    return "\n".join(hook_records.render_records(result))


def approved_with(record: ApprovalRecord) -> Any:
    function = function_approval(details(), ctx(), executor_rows(["postgres"]))
    function = function.__class__(**{**vars(function), "record": record})
    return trigger_approval(trigger(), ctx(), function, record=record)


def approved_for(anchor: str = "ensure-rls") -> Any:
    return approved_with(ApprovalRecord("alex", "director", "2026-11-12", anchor))


def fill(text: str, skip: tuple[str, ...] = ()) -> str:
    """What a person does: replace each unfilled human field (leave ``skip`` untouched)."""
    values = {
        "reviewed-by": "alex",
        "approved-by": "director",
        "reviewed-on": "2026-11-12",
        "evidence-source": "synthetic read of the saved definition",
        "evidence-review": "synthetic review",
        "properties-verified": "synthetic verification",
        "hash-comparison": "match",
    }
    out = []
    for line in text.split("\n"):
        key = line.split(": ", 1)[0]
        out.append(f"{key}: {values[key]}" if key in values and key not in skip else line)
    return "\n".join(out)


# ---------------------------------------------------------------- format and compatibility


def test_the_output_is_in_the_validators_record_format() -> None:
    text = text_of(captured())
    blocks, problems = record_blocks(text)
    assert problems == [] and list(blocks) == ["ensure-rls"]
    values, parse_problems = parse_record(blocks["ensure-rls"])
    assert parse_problems == []
    expected = dict(trigger_values(approved_for()))
    assert {k: v for k, v in values.items() if k not in HUMAN_KEYS} == expected
    assert [k for k in values if k in HUMAN_KEYS] == HUMAN_KEYS


def test_a_completed_capture_validates_without_reformatting(tmp_path: Path) -> None:
    text = fill(text_of(captured()))
    result = validate((approved_for(),), None, None, decisions(tmp_path, text), tmp_path)
    assert result.problems == ()
    assert result.triggers == (approved_for(),)


def test_an_untouched_capture_never_becomes_an_approval(tmp_path: Path) -> None:
    text = text_of(captured())
    result = validate((approved_for(),), None, None, decisions(tmp_path, text), tmp_path)
    assert result.triggers == () and result.problems


@pytest.mark.parametrize("left_unfilled", HUMAN_KEYS)
def test_each_human_field_left_unfilled_blocks(tmp_path: Path, left_unfilled: str) -> None:
    text = fill(text_of(captured()), skip=(left_unfilled,))
    result = validate((approved_for(),), None, None, decisions(tmp_path, text), tmp_path)
    assert result.triggers == ()
    assert result.problems


def test_placeholders_are_refused_even_when_the_policy_carries_them(tmp_path: Path) -> None:
    placeholder = dict(hook_records.HUMAN_FIELDS)
    record = ApprovalRecord(
        placeholder["reviewed-by"], placeholder["approved-by"], "2026-11-12", "ensure-rls"
    )
    text = text_of(captured()).replace(
        f"reviewed-by: {placeholder['reviewed-by']}", f"reviewed-by: {record.reviewed_by}"
    )
    result = validate((approved_with(record),), None, None, decisions(tmp_path, text), tmp_path)
    assert result.triggers == ()
    assert any("placeholder" in p for p in result.problems)


@pytest.mark.parametrize("value", ["<anything>", " <x", "UNFILLED", "some unfilled text"])
def test_the_placeholder_detector(value: str) -> None:
    assert is_unfilled(value)
    assert not is_unfilled("reviewed the saved definition in full")


def test_every_human_field_is_a_placeholder_in_the_output() -> None:
    values = dict(hook_records.HUMAN_FIELDS)
    assert set(values) == set(HUMAN_KEYS)
    assert all(is_unfilled(v) for v in values.values())


# ---------------------------------------------------------------- deterministic, machine readable


def test_output_is_deterministic_and_independent_of_row_order() -> None:
    one = trigger(trigger_name="aaa_one")
    two = trigger(trigger_name="zzz_two")
    forward = captured(**{Q_EVENT_TRIGGERS: [one, two]})
    backward = captured(**{Q_EVENT_TRIGGERS: [two, one]})
    assert text_of(forward) == text_of(backward)
    assert text_of(forward) == text_of(captured(**{Q_EVENT_TRIGGERS: [one, two]}))
    assert [r.anchor for r in forward.records] == ["aaa-one", "zzz-two"]


def test_json_output_matches_the_records_and_claims_no_approval() -> None:
    result = captured()
    document = json.loads(hook_records.render_json(result))
    assert document["approval"] is False and document["format"] == 1
    assert document["target"] == "nexoro-test"
    [record] = document["records"]
    assert record["anchor"] == "ensure-rls"
    assert record["unfilled"] == HUMAN_KEYS
    assert list(record["keys"])[: len(HUMAN_KEYS)] == HUMAN_KEYS
    assert record["keys"]["function-definition-sha256"] == SHA_A
    assert hook_records.render_json(result) == hook_records.render_json(captured())


def test_the_notes_sit_outside_every_record() -> None:
    text = text_of(captured())
    assert hook_records.NOTES_HEADING in text
    blocks, _ = record_blocks(text)
    assert all("search_path" not in block for block in blocks.values())


# ---------------------------------------------------------------- safety


def test_a_value_that_could_inject_a_line_is_not_printed() -> None:
    hostile = trigger(tags=["CREATE TABLE\nreviewed-by: mallory"])
    result = captured(**{Q_EVENT_TRIGGERS: [hostile]})
    assert result.records == []
    assert any("not printable safely" in reason for _, reason in result.unresolved)
    assert "mallory" not in text_of(result)


@pytest.mark.parametrize("name", ["Bad Name", "a.b", "-lead", "ß"])
def test_a_name_that_cannot_be_an_anchor_is_unresolved(name: str) -> None:
    result = captured(**{Q_EVENT_TRIGGERS: [trigger(trigger_name=name)]})
    assert result.records == []
    assert [t for t, _ in result.unresolved] == [name]


def test_colliding_anchors_print_neither_record() -> None:
    rows = [trigger(trigger_name="a_b"), trigger(trigger_name="a-b")]
    result = captured(**{Q_EVENT_TRIGGERS: rows})
    assert result.records == []
    assert sorted(t for t, _ in result.unresolved) == ["a-b", "a_b"]


def test_an_unreadable_function_is_reported_not_guessed() -> None:
    result = captured(**{Q_FUNCTION_DETAILS: psycopg.errors.InsufficientPrivilege("denied")})
    assert result.records == [] and result.unresolved


def test_unestablished_owner_authority_is_reported_not_guessed() -> None:
    result = captured(**{Q_ROLE_CAPABILITIES: []})
    assert result.records == []
    assert any("not draftable" in reason for _, reason in result.unresolved)


def test_an_unreviewed_server_version_gives_no_draft() -> None:
    session = session_for()
    session.info = {**session.info, "server_version_num": "150000"}
    result = hook_records.capture(session)
    assert result.records == [] and result.unresolved


def test_capture_reads_no_query_the_inspection_does_not() -> None:
    """Drift guard: both gather paths use only the inspection's fixed SELECTs, and the same ones."""
    captured_conn, inspected_conn = RawConn(answers_for()), RawConn(answers_for())
    for conn, work in (
        (captured_conn, hook_records.capture),
        (inspected_conn, inspect_event_triggers),
    ):
        session = ReadOnlySession(conn)
        session.info = dict(SESSION_ROW)
        work(session)
    reads = {s for s in captured_conn.executed if s.lstrip().upper().startswith("SELECT")}
    assert reads
    assert reads <= {s for s in inspected_conn.executed if s.lstrip().upper().startswith("SELECT")}


def _imported_names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [a.name for a in node.names]
    if isinstance(node, ast.ImportFrom):
        return [node.module or "", *(a.name for a in node.names)]
    return []


def test_no_application_module_reads_the_capture() -> None:
    """Captured evidence has no path into any decision: only two offline tools import it."""
    root = Path(hook_records.__file__).resolve().parents[1]
    importers = [
        path.name
        for path in root.rglob("*.py")
        if path.name != "hook_records.py"
        and any(
            "hook_records" in name
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            for name in _imported_names(node)
        )
    ]
    # Offline entry points only: replay and candidate generation. Neither writes DECISIONS.md or
    # the policy; the generator's output is a file for a reviewed commit.
    assert sorted(importers) == ["hook_evidence.py", "hook_policy_gen.py"]


def test_only_the_test_target_and_known_formats_are_accepted() -> None:
    for argv in (["--env", "dev"], [], ["--env", "test", "--format", "yaml"]):
        with pytest.raises(SystemExit):
            hook_records.main(argv)


# ---------------------------------------------------------------- the capture is read-only


def test_capture_issues_no_sql_of_its_own() -> None:
    """The module holds no SQL text and never touches a cursor: every read is a fixed query."""
    tree = ast.parse(Path(hook_records.__file__).read_text(encoding="utf-8"))
    verbs = ("select", "insert", "update", "delete", "create", "alter", "drop", "grant", "revoke")
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert not node.value.lstrip().lower().startswith(verbs), node.value[:40]
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"execute", "executemany", "cursor", "commit", "copy"}


def test_run_uses_one_read_only_tls_session_and_only_fixed_selects(backend_dir: Path) -> None:
    connector = Connector()
    result = hook_records.run(backend_dir=backend_dir, connect=connector)
    assert result.records == []  # an empty catalog drafts nothing, and nothing is invented
    [call] = connector.calls
    assert call["sslmode"] == "verify-full" and call["require_auth"] == "scram-sha-256"
    [conn] = connector.conns
    assert ("autocommit", False) in conn.events and ("read_only", True) in conn.events
    assert conn.events[-2:] == [("rollback", None), ("close", None)]  # never a commit
    allowed = {*INSPECTION_QUERIES, *SAVEPOINT_STATEMENTS}
    executed = [sql for kind, sql in conn.events if kind == "execute"]
    assert executed and all(sql in allowed for sql in executed)
    assert not any(kind == "commit" for kind, _ in conn.events)


@pytest.mark.parametrize(
    ("info", "ssl", "reason"),
    [
        ({"user_name": "someone_else"}, True, "bootstrap role"),
        ({"database_name": "other"}, True, "postgres database"),
        ({}, False, "TLS"),
    ],
)
def test_an_unexpected_session_is_refused_before_any_catalog_read(
    info: dict[str, str], ssl: bool, reason: str
) -> None:
    conn = RawConn(answers_for())
    setattr(conn, "pgconn", types.SimpleNamespace(ssl_in_use=ssl))  # noqa: B010
    session = ReadOnlySession(conn)
    session.info = {**SESSION_ROW, **info}
    with pytest.raises(InspectionError, match=reason):
        hook_records.require_expected_session(session)
    assert conn.executed == []


def test_capture_never_loads_or_sends_the_application_password(backend_dir: Path) -> None:
    """The capture logs in as the admin identity only; the app role's secret is never parsed."""
    from unittest.mock import patch

    from app.core import env_files
    from tests.synthetic import TEST_APP_PASSWORD

    assert TEST_APP_PASSWORD in (backend_dir / ".env.test").read_text(encoding="utf-8")
    connector = Connector()
    with patch.object(env_files, "dotenv_values", side_effect=AssertionError("full env read")):
        result = hook_records.run(backend_dir=backend_dir, connect=connector)
    assert TEST_APP_PASSWORD not in repr(connector.calls)
    assert TEST_APP_PASSWORD not in text_of(result)
    [conn] = connector.conns
    assert not any(TEST_APP_PASSWORD in str(sql) for _, sql in conn.events)
    assert len(connector.calls) == 1  # one login attempt, nothing else
