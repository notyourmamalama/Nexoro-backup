# ruff: noqa: F811
# F811: shared helpers are imported from sibling test modules, then used by name.
"""Each ``is_unfilled`` check is independently necessary (offline).

Every case below is a record that is complete and valid EXCEPT for one unfilled placeholder, so
removing the one validation that guards that field is the only way the record could be accepted.
That makes each check individually mutation-testable (``tools/mutation/stage_1_2c.py``).
"""

import dataclasses
from pathlib import Path

import pytest

from app.db.approval_records import ValidatedPolicy, is_unfilled, trigger_values, validate
from app.db.ddl_hook_policy import ApprovalRecord, ApprovedTrigger
from tests.test_approval_records import TRIGGER, TRIGGER_RECORD, decisions, render
from tests.test_finding_dispositions import RECORDED, validated

PLACEHOLDER = "<UNFILLED: to be written by a person>"


def _trigger_with(record: ApprovalRecord) -> ApprovedTrigger:
    return dataclasses.replace(
        TRIGGER, record=record, function=dataclasses.replace(TRIGGER.function, record=record)
    )


def _check(
    tmp_path: Path, record: ApprovalRecord, overrides: dict[str, str | None] | None = None
) -> tuple[ApprovedTrigger, ValidatedPolicy]:
    trigger = _trigger_with(record)
    text = render(record, trigger_values(trigger), overrides)
    return trigger, validate((trigger,), None, None, decisions(tmp_path, text), tmp_path)


def test_a_fully_filled_record_is_accepted(tmp_path: Path) -> None:
    """Control: the baseline for every other case in this file."""
    trigger, result = _check(tmp_path, TRIGGER_RECORD)
    assert result.problems == () and result.triggers == (trigger,)


@pytest.mark.parametrize("value", ["<anything>", "  <x", "UNFILLED", "left unfilled by mistake"])
def test_the_detector_flags_placeholders(value: str) -> None:
    assert is_unfilled(value)


@pytest.mark.parametrize("value", ["alex", "read in full on 2026-11-12", "a < b is checked"])
def test_the_detector_does_not_flag_written_text(value: str) -> None:
    assert not is_unfilled(value)


@pytest.mark.parametrize("who", ["reviewer", "approver"])
def test_a_placeholder_reviewer_or_approver_alone_blocks(tmp_path: Path, who: str) -> None:
    record = dataclasses.replace(
        TRIGGER_RECORD,
        **({"reviewed_by": PLACEHOLDER} if who == "reviewer" else {"approved_by": PLACEHOLDER}),
    )
    trigger, result = _check(tmp_path, record)
    assert result.triggers == ()
    assert "reviewer or approver is an unfilled placeholder" in " ".join(result.problems)


@pytest.mark.parametrize("key", ["evidence-source", "evidence-review", "properties-verified"])
def test_a_placeholder_statement_alone_blocks(tmp_path: Path, key: str) -> None:
    trigger, result = _check(tmp_path, TRIGGER_RECORD, {key: PLACEHOLDER})
    assert result.triggers == ()
    assert f"{key} is an unfilled placeholder" in " ".join(result.problems)


def test_a_placeholder_rationale_alone_blocks(tmp_path: Path) -> None:
    ok = validated(tmp_path, (RECORDED,))
    assert ok.dispositions == (RECORDED,)  # control: the same record with a written rationale
    placeholder = dataclasses.replace(RECORDED, rationale="<UNFILLED: rationale to be written>")
    result = validated(tmp_path, (placeholder,))
    assert result.dispositions == ()
    assert "rationale is an unfilled placeholder" in " ".join(result.problems)
