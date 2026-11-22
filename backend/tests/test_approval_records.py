"""M-3 conditions M3 and L1: approval records validated in the decision path (exact key: value).

Product behaviour only, with synthetic records in ``tmp_path``: self-contained, so it also runs
inside the mutation runner's isolated backend copy. The repository's real ``docs/DECISIONS.md`` is
checked in ``test_approval_records_docs.py``. Synthetic approvals are passed as arguments only; the
policy stays empty and the R7 facts gate unset (correction 5).
"""

import dataclasses
from collections.abc import Mapping
from pathlib import Path

import pytest

import app.db.approval_records as records
from app.db import ddl_hook_policy as policy
from app.db.approval_records import (
    DECISIONS_PATH,
    REPOSITORY_ROOT,
    STATEMENT_KEYS,
    approval_record_problems,
    facts_values,
    function_values,
    policy_entries,
    record_blocks,
    trigger_values,
    validate,
    validated_policy,
)
from app.db.ddl_hook_policy import (
    ApprovalRecord,
    ApprovedFunction,
    ApprovedRole,
    ApprovedTrigger,
    RoleAttributes,
    RoleController,
    SupabaseFactsRecord,
)

SHA = "d" * 64
RECORD = ApprovalRecord("alex", "director", "2026-11-11", "hook-rls-auto-enable-1")
OWNER = ApprovedRole(
    name="postgres",
    attributes=RoleAttributes(False, True, True, False, True, True),
    inherit=True,
    inherited_roles=("pg_read_all_data",),
    set_reachable_roles=(),
    administered_roles=("victim",),
    session_administered_roles=("victim",),
    session_admin_via_superuser=(),
    controllers=(RoleController("supabase_admin", True, True, True, True, True, True, ()),),
)
FUNCTION = ApprovedFunction(
    schema="public", name="rls_auto_enable", identity_arguments="", kind="f",
    return_type="event_trigger", language="plpgsql", security_definer=False, owner=OWNER,
    acl_is_default=False, execute_acl=(("anon", False), ("postgres", True)),
    effective_executors=None, definition_sha256=SHA, record=RECORD,
)  # fmt: skip
FACTS_RECORD = ApprovalRecord("alex", "director", "2026-11-11", "supabase-facts-1")
FACTS = SupabaseFactsRecord(
    "2.9.4",
    ("supabase_admin",),
    ("supabase_admin",),
    tuple((r, True) for r in policy.DDL_EXECUTING_ROLES),
    tuple((r, r) for r in policy.DDL_EXECUTING_ROLES),
    FACTS_RECORD,
)
TRIGGER_RECORD = ApprovalRecord("alex", "director", "2026-11-11", "trigger-ensure-rls-1")
TRIGGER = ApprovedTrigger(
    "ensure_rls",
    "ddl_command_end",
    "O",
    ("CREATE TABLE",),
    OWNER,
    dataclasses.replace(FUNCTION, record=TRIGGER_RECORD),
    TRIGGER_RECORD,
)


def render(
    record: ApprovalRecord,
    values: Mapping[str, str],
    overrides: Mapping[str, str | None] | None = None,
    needs_hash: bool = True,
) -> str:
    lines: dict[str, str | None] = {
        "reviewed-by": record.reviewed_by,
        "approved-by": record.approved_by,
        "reviewed-on": record.reviewed_on,
        "evidence-source": "SQL editor, read-only transaction",
        "evidence-review": "read in full; calls pg_event_trigger_ddl_commands()",
        "properties-verified": "owner, ACL, controllers from raw catalog rows",
        **({"hash-comparison": "match"} if needs_hash else {}),
        **values,
        **(overrides or {}),
    }
    body = "\n".join(f"{k}: {v}" for k, v in lines.items() if v is not None)
    return f"#### Hook approval: {record.decisions_anchor}\n{body}\n"


def decisions(tmp_path: Path, text: str) -> Path:
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    path = docs / "DECISIONS.md"
    path.write_bytes(text.encode("utf-8"))  # exact bytes: no platform newline translation
    return path


def check(tmp_path: Path, text: str, function: ApprovedFunction | None = FUNCTION,
          facts: SupabaseFactsRecord | None = None,
          triggers: tuple[ApprovedTrigger, ...] = ()) -> records.ValidatedPolicy:  # fmt: skip
    return validate(triggers, function, facts, decisions(tmp_path, text), tmp_path)


VALID = render(RECORD, function_values(FUNCTION))


# ---------------------------------------------------------------- policy and file location


def test_the_real_policy_is_exactly_the_validated_reviewed_state() -> None:
    result = validated_policy()
    assert result.problems == ()
    # nothing in the policy file was dropped by the validator
    assert result.triggers == policy.APPROVED_EVENT_TRIGGERS and len(result.triggers) == 7
    assert result.function == policy.APPROVED_RLS_AUTO_ENABLE is not None
    assert result.facts == policy.SUPABASE_EVENT_TRIGGER_FACTS is not None
    assert len(policy.APPROVED_FINDING_DISPOSITIONS) == 6
    for entry in policy.APPROVED_EVENT_TRIGGERS:
        assert entry.record.reviewed_by != entry.record.approved_by
        assert "AI-assisted" in entry.record.reviewed_by  # no human review is claimed


def test_decisions_path_is_derived_from_the_module_location() -> None:
    expected = Path(records.__file__).resolve().parents[3] / "docs" / "DECISIONS.md"
    assert DECISIONS_PATH == expected
    assert REPOSITORY_ROOT == Path(records.__file__).resolve().parents[3]


def test_no_fallback_to_a_decisions_file_in_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decisions(tmp_path, VALID)  # a valid record, but in the wrong place
    (tmp_path / "DECISIONS.md").write_bytes(VALID.encode("utf-8"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(policy, "APPROVED_RLS_AUTO_ENABLE", FUNCTION)
    result = validated_policy()  # reads only the repository's own docs/DECISIONS.md
    assert result.function is None
    assert result.problems and result.configured


# ---------------------------------------------------------------- reading the file (M3)


def test_a_complete_record_is_accepted(tmp_path: Path) -> None:
    result = check(tmp_path, VALID)
    assert result.function == FUNCTION and result.problems == ()


def test_crlf_line_endings_are_accepted_but_values_stay_exact(tmp_path: Path) -> None:
    assert check(tmp_path, VALID.replace("\n", "\r\n")).function == FUNCTION
    stray = VALID.replace("function-kind: f\n", "function-kind: f\r\r\n")
    assert check(tmp_path, stray).function is None


def test_unused_policy_never_reads_the_file(tmp_path: Path) -> None:
    result = validate((), None, None, tmp_path / "missing.md", tmp_path)
    assert result == records.ValidatedPolicy((), None, None, (), False)


def test_missing_file_ignores_every_approval(tmp_path: Path) -> None:
    result = validate((TRIGGER,), FUNCTION, FACTS, tmp_path / "docs" / "DECISIONS.md", tmp_path)
    assert (result.triggers, result.function, result.facts) == ((), None, None)
    assert "not readable" in result.problems[0]


def test_file_outside_the_repository_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "DECISIONS.md").write_bytes(VALID.encode("utf-8"))
    repo = tmp_path / "repo"
    repo.mkdir()
    result = validate((), FUNCTION, None, repo / ".." / "outside" / "DECISIONS.md", repo)
    assert result.function is None
    assert "outside the repository" in result.problems[0]


def test_directory_and_invalid_utf8_are_refused(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "DECISIONS.md").mkdir()
    result = validate((), FUNCTION, None, tmp_path / "docs" / "DECISIONS.md", tmp_path)
    assert result.function is None and "not a regular file" in result.problems[0]
    other = tmp_path / "other"
    other.mkdir()
    (other / "DECISIONS.md").write_bytes(b"\xff\xfe")
    result = validate((), FUNCTION, None, other / "DECISIONS.md", tmp_path)
    assert result.function is None and "UTF-8" in result.problems[0]


# ---------------------------------------------------------------- exact key: value records (L1)


def test_a_copied_fingerprint_alone_is_not_enough(tmp_path: Path) -> None:
    text = f"#### Hook approval: {RECORD.decisions_anchor}\nfunction-definition-sha256: {SHA}\n"
    result = check(tmp_path, text)
    assert result.function is None and result.problems


@pytest.mark.parametrize("key", [*STATEMENT_KEYS, "hash-comparison", "reviewed-by", "approved-by",
                                 "reviewed-on", *function_values(FUNCTION)])  # fmt: skip
def test_every_key_is_required(tmp_path: Path, key: str) -> None:
    result = check(tmp_path, render(RECORD, function_values(FUNCTION), {key: None}))
    assert result.function is None
    assert any(f"lacks {key}" in p for p in result.problems), result.problems


@pytest.mark.parametrize("key", ["hash-comparison", *function_values(FUNCTION)])
def test_every_bound_value_must_match_exactly(tmp_path: Path, key: str) -> None:
    result = check(tmp_path, render(RECORD, function_values(FUNCTION), {key: "something else"}))
    assert result.function is None
    assert any(f"value differs for {key}" in p for p in result.problems)


def test_substrings_no_longer_satisfy_a_value(tmp_path: Path) -> None:
    acl = function_values(FUNCTION)["function-execute-acl"]
    assert acl == "anon, postgres(grantable)"
    text = render(
        RECORD,
        function_values(FUNCTION),
        {"function-execute-acl": "anonymous, postgres(grantable)"},
    )
    assert check(tmp_path, text).function is None


@pytest.mark.parametrize(
    ("key", "superstring"),
    [
        ("function-execute-acl", "anon, postgres(grantable), authenticated"),
        ("function-definition-sha256", SHA + "00"),
        ("function-owner", "postgres_shadow"),
    ],
)
def test_a_value_containing_the_expected_value_is_refused(
    tmp_path: Path, key: str, superstring: str
) -> None:
    """L1: the recorded value must equal the bound value; extra text around it never passes."""
    expected = function_values(FUNCTION)[key]
    assert expected in superstring and expected != superstring
    result = check(tmp_path, render(RECORD, function_values(FUNCTION), {key: superstring}))
    assert result.function is None
    assert any(f"value differs for {key}" in p for p in result.problems), result.problems


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ("surprise: value", "unexpected keys: surprise"),
        ("reviewed-by: alex", "duplicate key reviewed-by"),
        ("- a free-form bullet", "not a key: value pair"),
        ("Reviewed by: alex", "not a key: value pair"),
    ],
)
def test_unknown_duplicate_and_free_form_lines_are_refused(
    tmp_path: Path, extra: str, reason: str
) -> None:
    result = check(tmp_path, VALID + extra + "\n")
    assert result.function is None
    assert any(reason in p for p in result.problems), result.problems


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        (ApprovalRecord("director", "Director ", "2026-11-11", "a"), "must differ"),
        (ApprovalRecord("", "director", "2026-11-11", "a"), "reviewer and approver required"),
        (ApprovalRecord("alex", "director", "11/11/2026", "a"), "ISO date"),
        (ApprovalRecord("alex", "director", "2026-11-11", "Bad Anchor"), "invalid anchor"),
        (ApprovalRecord("alex", "director", "2026-11-11", "missing"), "no DECISIONS.md record"),
    ],
)
def test_record_metadata_rules(tmp_path: Path, record: ApprovalRecord, reason: str) -> None:
    function = dataclasses.replace(FUNCTION, record=record)
    text = "" if reason == "no DECISIONS.md record" else render(record, function_values(function))
    result = check(tmp_path, text, function=function)
    assert result.function is None
    assert any(reason in p for p in result.problems), result.problems


def test_duplicate_record_anchors_drop_every_approval(tmp_path: Path) -> None:
    result = check(tmp_path, VALID + VALID)
    assert result.function is None
    assert "duplicate approval record" in result.problems[0]


def test_fenced_templates_and_fenced_records_are_not_records(tmp_path: Path) -> None:
    template = "```text\n#### Hook approval: <anchor>\nreviewed-by: <name>\n```\n"
    assert record_blocks(template) == ({}, [])
    fenced = "```text\n" + VALID + "```\n"
    result = check(tmp_path, fenced)
    assert result.function is None
    assert any("no DECISIONS.md record" in p for p in result.problems)
    assert check(tmp_path, template + VALID).function == FUNCTION


# ---------------------------------------------------------------- per-entry dropping and R7


def test_an_invalid_function_record_drops_only_that_approval(tmp_path: Path) -> None:
    facts_text = render(FACTS_RECORD, facts_values(FACTS), needs_hash=False)
    broken = render(RECORD, function_values(FUNCTION), {"function-definition-sha256": "0" * 64})
    result = check(tmp_path, broken + facts_text, facts=FACTS)
    assert result.function is None
    assert result.facts == FACTS


def test_an_invalid_facts_record_keeps_the_gate_unset(tmp_path: Path) -> None:
    broken = render(FACTS_RECORD, facts_values(FACTS), {"fires-for": "postgres=false"},
                    needs_hash=False)  # fmt: skip
    result = check(tmp_path, VALID + broken, facts=FACTS)
    assert result.facts is None and result.function == FUNCTION
    assert any("fires-for" in p for p in result.problems)


@pytest.mark.parametrize(
    "facts",
    [
        dataclasses.replace(FACTS, fires_for=(("postgres", True),)),  # only the bootstrap role
        dataclasses.replace(FACTS, function_execution_roles=(("postgres", "postgres"),)),
        dataclasses.replace(FACTS, fires_for=(*FACTS.fires_for, ("postgres", False))),
        dataclasses.replace(FACTS, fires_for=(*FACTS.fires_for[1:], ("anon", True))),
    ],
)
def test_facts_must_cover_every_ddl_executing_role_exactly(
    tmp_path: Path, facts: SupabaseFactsRecord
) -> None:
    """N3: a record valid for its own values still fails unless every DDL role is covered."""
    text = VALID + render(FACTS_RECORD, facts_values(facts), needs_hash=False)
    result = check(tmp_path, text, facts=facts)
    assert result.facts is None and result.function == FUNCTION
    assert any("DDL-executing roles" in p for p in result.problems), result.problems


def test_complete_facts_open_the_gate(tmp_path: Path) -> None:
    text = VALID + render(FACTS_RECORD, facts_values(FACTS), needs_hash=False)
    assert check(tmp_path, text, facts=FACTS).facts == FACTS


def test_a_trigger_needs_its_own_and_its_functions_record(tmp_path: Path) -> None:
    text = render(TRIGGER_RECORD, trigger_values(TRIGGER))  # one record covers both entries
    assert check(tmp_path, text, function=None, triggers=(TRIGGER,)).triggers == (TRIGGER,)
    broken = render(TRIGGER_RECORD, trigger_values(TRIGGER), {"trigger-owner": "anon"})
    assert check(tmp_path, broken, function=None, triggers=(TRIGGER,)).triggers == ()


def test_entries_sharing_an_anchor_must_agree(tmp_path: Path) -> None:
    other = dataclasses.replace(TRIGGER_RECORD, approved_by="someone-else")
    trigger = dataclasses.replace(
        TRIGGER, function=dataclasses.replace(TRIGGER.function, record=other)
    )
    result = check(tmp_path, render(TRIGGER_RECORD, trigger_values(trigger)), function=None,
                   triggers=(trigger,))  # fmt: skip
    assert result.triggers == ()
    assert any("disagree" in p for p in approval_record_problems(
        policy_entries((trigger,), None, None), render(TRIGGER_RECORD, trigger_values(trigger))
    ))  # fmt: skip
