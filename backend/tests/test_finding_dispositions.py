# ruff: noqa: F811
# F811: shared fixtures/helpers are imported from sibling test modules, then used by name.
"""Per-finding dispositions for the DDL-hook gate (offline): default BLOCK, exact acceptance only.

Records are synthetic and passed as arguments; the real policy stays empty (checked in
``test_approval_records.py`` and ``test_inspection_event_triggers.py``). Findings come from the real
evaluators, so acceptance is judged on real evaluator output, never on hand-written statuses alone.
"""

import dataclasses
from pathlib import Path
from typing import Any

import pytest

import app.db.inspection as inspection
from app.db import ddl_hook_policy as policy
from app.db.approval_records import (
    ValidatedPolicy,
    disposition_values,
    trigger_values,
    validate,
)
from app.db.ddl_hook_policy import ApprovalRecord, FindingDisposition
from app.db.inspection_checks import (
    DDL_HOOKS_SECTION,
    EVENT_TRIGGER_SECTION,
    Finding,
    apply_dispositions,
    ddl_hooks_summary,
    disposition_finding_name,
    evaluate_approval_records,
    evaluate_event_triggers,
)
from tests.test_approval_records import (
    FUNCTION as RECORD_FUNCTION,
)
from tests.test_approval_records import (
    TRIGGER as RECORD_TRIGGER,
)
from tests.test_approval_records import (
    TRIGGER_RECORD,
    decisions,
    render,
)
from tests.test_hook_gate import SESSION_ROW, RawConn
from tests.test_inspection_event_triggers import FACTS as EVENT_FACTS
from tests.test_inspection_event_triggers import (
    PG17,
    PINNED,
    SHA_A,
    SHA_B,
    _roles,
    by_name,
    ctx,
    details,
    executor_rows,
    function_approval,
    rls,
    trigger,
    trigger_approval,
)

XKEY = ("extensions", "set_x")
XNAME = "trigger issue_x function extensions.set_x"
FINDING = f"{XNAME}: invoker search_path"
DISPOSITION_RECORD = ApprovalRecord("alex", "director", "2026-11-12", "disposition-x-1")
RATIONALE = "platform hook, source read in full: no unqualified relation reference"


def x_trigger_row(**overrides: Any) -> dict[str, Any]:
    return trigger(
        trigger_name="issue_x",
        function_schema="extensions",
        function_name="set_x",
        function_config=['search_path=""'],
        **overrides,
    )


def x_function_row(**overrides: Any) -> dict[str, Any]:
    return details(
        schema_name="extensions",
        function_name="set_x",
        function_config=['search_path=""'],
        **overrides,
    )


def x_events(
    *, approved: bool = True, sha: str = SHA_A, extra_rows: list[dict[str, Any]] | None = None
) -> list[Finding]:
    row = x_function_row(definition_sha256=sha)
    function = function_approval(x_function_row(), ctx(), executor_rows(["postgres"]))
    approvals = (trigger_approval(x_trigger_row(), ctx(), function),) if approved else ()
    return evaluate_event_triggers(
        [x_trigger_row(definition_sha256=sha), *(extra_rows or [])],
        PG17,
        None,
        {XKEY: [row]},
        {XKEY: executor_rows(["postgres"])},
        ctx(),
        validated=ValidatedPolicy(approvals, None, EVENT_FACTS, (), True),
    )


def whole_result(events: list[Finding]) -> list[Finding]:
    """The four summary sections, all otherwise clean, around the given event-trigger findings."""
    rls_function = function_approval(details(), ctx(), executor_rows(["postgres"]))
    return [
        *events,
        *rls(triggers=[trigger()], approved=rls_function, pinned=PINNED),
        *_roles(),
        *evaluate_approval_records(ValidatedPolicy((), None, None, (), True)),
    ]


def disposition(**overrides: Any) -> FindingDisposition:
    fields: dict[str, Any] = {
        "disposition": policy.ACCEPTED_RISK,
        "trigger": "issue_x",
        "function_schema": "extensions",
        "function_name": "set_x",
        "function_sha256": SHA_A,
        "finding_type": "invoker search_path",
        "finding_detail": by_name(x_events(), FINDING).detail,
        "rationale": RATIONALE,
        "record": DISPOSITION_RECORD,
    }
    fields.update(overrides)
    return FindingDisposition(**fields)


def summary(findings: list[Finding]) -> str:
    return ddl_hooks_summary(findings).status


# ---------------------------------------------------------------- applying dispositions


def test_the_real_policy_disposes_only_the_six_invoker_search_path_findings() -> None:
    real = policy.APPROVED_FINDING_DISPOSITIONS
    assert len(real) == 6 and {d.finding_type for d in real} == {"invoker search_path"}
    assert "ensure_rls" not in {d.trigger for d in real}  # rls_auto_enable is never accepted
    assert by_name(x_events(), FINDING).status == "ATTENTION"


def test_default_is_block_even_for_a_fully_approved_hook() -> None:
    result = whole_result(x_events())
    assert summary(result) == "ATTENTION"
    assert summary(apply_dispositions(result, ())) == "ATTENTION"


def test_an_exactly_matching_record_accepts_only_that_finding() -> None:
    result = apply_dispositions(whole_result(x_events()), (disposition(),))
    accepted = by_name(result, FINDING)
    assert accepted.status == "INFO"
    assert accepted.detail.startswith("ACCEPTED_RISK (disposition-x-1; reviewed by alex")
    assert summary(result) == "OK"


def test_acceptance_needs_an_approved_trigger_and_function() -> None:
    result = apply_dispositions(whole_result(x_events(approved=False)), (disposition(),))
    assert by_name(result, FINDING).status == "ATTENTION"
    assert summary(result) != "OK"


def test_a_changed_function_hash_makes_the_record_stale() -> None:
    """The hook now carries another hash: the function approval differs and nothing is accepted."""
    result = apply_dispositions(whole_result(x_events(sha=SHA_B)), (disposition(),))
    assert by_name(result, FINDING).status == "ATTENTION"
    assert by_name(result, f"{XNAME}: approval").status == "ATTENTION"
    assert summary(result) == "ATTENTION"


def test_apply_alone_does_not_check_the_recorded_hash_validation_does() -> None:
    result = apply_dispositions(whole_result(x_events()), (disposition(function_sha256=SHA_B),))
    # The finding text and approvals still match, so apply_dispositions alone accepts it; the hash
    # check is made against the approved function when the record is validated (next tests).
    assert by_name(result, FINDING).status == "INFO"


def test_a_changed_finding_text_is_not_accepted() -> None:
    changed = disposition(finding_detail="function SET clause: some other problem")
    result = apply_dispositions(whole_result(x_events()), (changed,))
    assert by_name(result, FINDING).status == "ATTENTION"
    stale = [f for f in result if f.name == f"disposition {FINDING}"]
    assert [f.status for f in stale] == ["UNKNOWN"]
    assert summary(result) == "ATTENTION"


def test_a_record_with_no_current_finding_is_stale_and_blocks() -> None:
    """The finding vanished (for example the hook changed): the leftover record blocks."""
    clean = [f for f in whole_result(x_events()) if f.name != FINDING]
    result = apply_dispositions(clean, (disposition(),))
    stale = [f for f in result if f.name == f"disposition {FINDING}"]
    assert [f.status for f in stale] == ["UNKNOWN"]
    assert summary(result) == "UNKNOWN"


def test_a_new_finding_on_another_hook_is_not_covered() -> None:
    other = {**x_trigger_row(), "trigger_name": "issue_y", "function_name": "set_y"}
    result = apply_dispositions(
        whole_result(x_events(extra_rows=[other])),
        (disposition(),),
    )
    assert by_name(result, FINDING).status == "INFO"
    assert summary(result) != "OK"  # issue_y is unapproved and unknown to every record


def test_other_finding_types_of_the_same_hook_still_block() -> None:
    extra = Finding(
        EVENT_TRIGGER_SECTION, f"{XNAME}: SECURITY DEFINER search_path", "ATTENTION", "x"
    )
    result = apply_dispositions([*whole_result(x_events()), extra], (disposition(),))
    assert by_name(result, FINDING).status == "INFO"
    assert by_name(result, f"{XNAME}: SECURITY DEFINER search_path").status == "ATTENTION"
    assert summary(result) == "ATTENTION"


@pytest.mark.parametrize(
    "overrides",
    [
        {"trigger": "*"},
        {"function_name": "*"},
        {"finding_type": "*"},
        {"finding_type": "EXECUTE"},
        {"finding_type": "SECURITY DEFINER search_path"},
        {"finding_type": "approval"},
    ],
)
def test_no_wildcard_and_no_other_finding_type_can_be_accepted(overrides: dict[str, str]) -> None:
    result = apply_dispositions(whole_result(x_events()), (disposition(**overrides),))
    assert by_name(result, FINDING).status == "ATTENTION"
    assert summary(result) != "OK"


def test_a_duplicated_finding_name_is_never_accepted() -> None:
    result = whole_result(x_events())
    twin = by_name(result, FINDING)
    doubled = apply_dispositions([*result, twin], (disposition(),))
    assert [f.status for f in doubled if f.name == FINDING] == ["ATTENTION", "ATTENTION"]


def test_a_block_disposition_never_accepts_even_if_passed_directly() -> None:
    blocked = disposition(disposition=policy.BLOCK)
    result = apply_dispositions(whole_result(x_events()), (blocked,))
    assert by_name(result, FINDING).status == "ATTENTION"


def test_two_records_claiming_one_finding_accept_neither() -> None:
    twin = disposition(record=ApprovalRecord("alex", "director", "2026-11-12", "disposition-x-2"))
    result = apply_dispositions(whole_result(x_events()), (disposition(), twin))
    assert by_name(result, FINDING).status == "ATTENTION"
    assert summary(result) == "ATTENTION"


def test_public_rls_auto_enable_findings_always_block() -> None:
    row = trigger(function_config=['search_path=""'])  # ensure_rls -> public.rls_auto_enable
    fn = details(function_config=['search_path=""'])
    findings = evaluate_event_triggers(
        [row],
        PG17,
        None,
        {("public", "rls_auto_enable"): [fn]},
        {("public", "rls_auto_enable"): executor_rows(["postgres"])},
        ctx(),
        validated=ValidatedPolicy((), None, EVENT_FACTS, (), True),
    )
    name = "trigger ensure_rls function public.rls_auto_enable: invoker search_path"
    assert by_name(findings, name).status == "ATTENTION"
    rls_record = disposition(
        trigger="ensure_rls",
        function_schema="public",
        function_name="rls_auto_enable",
        finding_detail=by_name(findings, name).detail,
    )
    assert by_name(apply_dispositions(findings, (rls_record,)), name).status == "ATTENTION"


# ---------------------------------------------------------------- validating the records


X_FUNCTION = dataclasses.replace(
    RECORD_FUNCTION, schema="extensions", name="set_x", record=TRIGGER_RECORD
)
X_TRIGGER = dataclasses.replace(RECORD_TRIGGER, name="issue_x", function=X_FUNCTION)
RECORDED = FindingDisposition(
    policy.ACCEPTED_RISK,
    "issue_x",
    "extensions",
    "set_x",
    X_FUNCTION.definition_sha256,
    "invoker search_path",
    "function SET clause: search_path=(empty): pg_temp is not listed exactly once and last",
    RATIONALE,
    DISPOSITION_RECORD,
)


def validated(
    tmp_path: Path,
    dispositions: tuple[FindingDisposition, ...],
    *,
    triggers: tuple[Any, ...] = (X_TRIGGER,),
    overrides: dict[str, str | None] | None = None,
) -> ValidatedPolicy:
    anchors: dict[str, FindingDisposition] = {d.record.decisions_anchor: d for d in dispositions}
    text = render(TRIGGER_RECORD, trigger_values(X_TRIGGER)) + "\n"
    text += "\n".join(render(d.record, disposition_values(d), overrides) for d in anchors.values())
    return validate(triggers, None, None, decisions(tmp_path, text), tmp_path, dispositions)


def test_a_complete_record_validates(tmp_path: Path) -> None:
    result = validated(tmp_path, (RECORDED,))
    assert result.dispositions == (RECORDED,)
    assert result.problems == ()


def test_a_block_record_is_valid_but_accepts_nothing(tmp_path: Path) -> None:
    blocked = dataclasses.replace(RECORDED, disposition=policy.BLOCK)
    result = validated(tmp_path, (blocked,))
    assert result.dispositions == () and result.problems == ()


@pytest.mark.parametrize(
    "key",
    [
        "disposition",
        "disposition-trigger",
        "disposition-function",
        "disposition-function-sha256",
        "disposition-finding-type",
        "disposition-finding-detail",
        "disposition-rationale",
        "reviewed-by",
        "approved-by",
        "evidence-review",
    ],
)
def test_every_field_of_the_record_is_required(tmp_path: Path, key: str) -> None:
    result = validated(tmp_path, (RECORDED,), overrides={key: None})
    assert result.dispositions == ()
    assert result.problems


@pytest.mark.parametrize(
    "key",
    [
        "disposition-trigger",
        "disposition-function-sha256",
        "disposition-finding-detail",
        "disposition-rationale",
    ],
)
def test_a_record_that_differs_from_the_policy_is_refused(tmp_path: Path, key: str) -> None:
    result = validated(tmp_path, (RECORDED,), overrides={key: "something else"})
    assert result.dispositions == ()
    assert any("differs" in p for p in result.problems)


def test_a_missing_record_is_refused(tmp_path: Path) -> None:
    text = render(TRIGGER_RECORD, trigger_values(X_TRIGGER)) + "\n"
    result = validate((X_TRIGGER,), None, None, decisions(tmp_path, text), tmp_path, (RECORDED,))
    assert result.dispositions == ()
    assert any("no DECISIONS.md record disposition-x-1" in p for p in result.problems)


def test_reviewer_and_approver_must_differ(tmp_path: Path) -> None:
    same = dataclasses.replace(
        RECORDED, record=ApprovalRecord("alex", "Alex", "2026-11-12", "disposition-x-1")
    )
    assert validated(tmp_path, (same,)).dispositions == ()


def test_a_short_rationale_is_refused(tmp_path: Path) -> None:
    assert validated(tmp_path, (dataclasses.replace(RECORDED, rationale="ok"),)).dispositions == ()


def test_a_hash_that_is_not_the_approved_function_is_stale(tmp_path: Path) -> None:
    stale = dataclasses.replace(RECORDED, function_sha256="e" * 64)
    result = validated(tmp_path, (stale,))
    assert result.dispositions == ()
    assert any("stale" in p for p in result.problems)


def test_a_malformed_hash_is_refused(tmp_path: Path) -> None:
    assert validated(tmp_path, (dataclasses.replace(RECORDED, function_sha256="A" * 64),))


@pytest.mark.parametrize("trigger_name", ["other_hook", "*"])
def test_the_hook_must_be_an_approved_trigger(tmp_path: Path, trigger_name: str) -> None:
    result = validated(tmp_path, (dataclasses.replace(RECORDED, trigger=trigger_name),))
    assert result.dispositions == ()
    assert result.problems


def test_no_approved_trigger_means_no_acceptance(tmp_path: Path) -> None:
    assert validated(tmp_path, (RECORDED,), triggers=()).dispositions == ()


@pytest.mark.parametrize("finding_type", ["EXECUTE", "SECURITY DEFINER search_path", "*", ""])
def test_unknown_or_ineligible_finding_types_are_refused(tmp_path: Path, finding_type: str) -> None:
    result = validated(tmp_path, (dataclasses.replace(RECORDED, finding_type=finding_type),))
    assert result.dispositions == ()
    assert any("never be accepted" in p for p in result.problems)


def test_duplicate_records_drop_every_copy(tmp_path: Path) -> None:
    result = validated(tmp_path, (RECORDED, RECORDED))
    assert result.dispositions == ()
    assert any("duplicate disposition" in p for p in result.problems)


def test_a_second_record_for_the_same_finding_drops_both(tmp_path: Path) -> None:
    second = dataclasses.replace(
        RECORDED, record=ApprovalRecord("alex", "director", "2026-11-12", "disposition-x-2")
    )
    assert validated(tmp_path, (RECORDED, second)).dispositions == ()


def test_the_rls_auto_enable_function_can_never_be_accepted(tmp_path: Path) -> None:
    rls_function = dataclasses.replace(
        RECORD_FUNCTION, schema="public", name="rls_auto_enable", record=TRIGGER_RECORD
    )
    rls_trigger = dataclasses.replace(RECORD_TRIGGER, name="ensure_rls", function=rls_function)
    record = dataclasses.replace(
        RECORDED,
        trigger="ensure_rls",
        function_schema="public",
        function_name="rls_auto_enable",
    )
    text = render(TRIGGER_RECORD, trigger_values(rls_trigger)) + "\n"
    text += render(record.record, disposition_values(record))
    result = validate((rls_trigger,), None, None, decisions(tmp_path, text), tmp_path, (record,))
    assert result.dispositions == ()
    assert any("stay blocking" in p for p in result.problems)


def test_a_security_definer_function_cannot_carry_the_invoker_finding(tmp_path: Path) -> None:
    definer = dataclasses.replace(X_FUNCTION, security_definer=True, effective_executors=())
    trig = dataclasses.replace(X_TRIGGER, function=definer)
    text = render(TRIGGER_RECORD, trigger_values(trig)) + "\n"
    text += render(RECORDED.record, disposition_values(RECORDED))
    result = validate((trig,), None, None, decisions(tmp_path, text), tmp_path, (RECORDED,))
    assert result.dispositions == ()


def test_problems_surface_as_blocking_unknowns(tmp_path: Path) -> None:
    result = validated(tmp_path, (RECORDED, RECORDED))
    findings = evaluate_approval_records(result)
    assert {f.status for f in findings} == {"UNKNOWN"}


# ---------------------------------------------------------------- the T9 path


def test_the_inspection_applies_dispositions_to_its_own_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A record that matches nothing the connection returned becomes a blocking UNKNOWN."""
    monkeypatch.setattr(
        inspection,
        "validated_policy",
        lambda env="test": ValidatedPolicy((), None, None, (), True, (RECORDED,)),
    )
    session = inspection.ReadOnlySession(RawConn())
    session.info = dict(SESSION_ROW)
    findings = inspection.inspect_event_triggers(session)
    stale = [f for f in findings if f.name == f"disposition {disposition_finding_name(RECORDED)}"]
    assert [f.status for f in stale] == ["UNKNOWN"]
    assert [f for f in findings if f.section == DDL_HOOKS_SECTION][0].status != "OK"
