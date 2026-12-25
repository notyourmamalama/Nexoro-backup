"""Documentation integration for M-3 conditions M3 and L1: the repository's real ``DECISIONS.md``.

These tests read the repository's own decisions record (``<repo>/docs``, next to ``backend``). They
are deliberately separate from the self-contained behaviour tests in ``test_approval_records.py``
and are not used by mutation runs, which copy only ``backend``.
"""

from app.db.approval_records import DECISIONS_PATH, record_blocks, validated_policy


def test_the_repository_policy_validates_against_its_decisions_record() -> None:
    result = validated_policy()
    assert result.problems == ()
    assert len(result.triggers) == 7 and result.function is not None and result.facts is not None


def test_the_decisions_template_is_present_and_not_mistaken_for_a_record() -> None:
    text = DECISIONS_PATH.read_text(encoding="utf-8")
    assert "#### Hook approval: <anchor>" in text  # the template is present...
    assert "function-definition-sha256: <hex>" in text  # ...in the exact key: value format
    blocks, problems = record_blocks(text)
    assert (
        problems == [] and len(blocks) == 21
    )  # ...7 hooks, 6 dispositions, R7 facts; 7 staging- hooks
