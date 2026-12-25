"""Per-environment DDL-hook policy (S8-T04): explicit env, isolated approvals, staging profile.

Synthetic evidence only (the shapes of ``tests/test_hook_policy_gen.py``). Nothing here approves
anything: the staging policy module is empty until a reviewed commit adds records.
"""

from typing import Any

import pytest

import app.db.bootstrap as bootstrap
import app.db.hook_gate as hook_gate
import app.db.hook_policy_gen as gen
from app.db import ddl_hook_policy as policy
from app.db import ddl_hook_policy_staging as staging_policy
from app.db.approval_records import validated_policy
from app.db.ddl_hook_policy import RLS_AUTO_ENABLE
from app.db.hook_evidence import TARGETS, EvidenceError, Target, import_evidence, replay_session
from app.db.inspection_checks import Finding
from tests.test_hook_gate import FakeConn, FakeEngine, RawConn, _sqlalchemy_like
from tests.test_hook_policy_gen import (
    STATEMENTS,
    evidence_files,
    governance,
)

STAGING = Target(
    "staging", frozenset({"issue_x"}), frozenset({RLS_AUTO_ENABLE}), "staging-", "staging"
)


def staging_files() -> tuple[bytes, bytes, bytes]:
    """The synthetic evidence as staging looks: no rls hook trigger, no rls function."""

    def mutate(a: dict[str, Any], b: dict[str, Any], defs: list[dict[str, Any]]) -> None:
        a["queries"]["event_triggers"] = {
            "count": 1,
            "rows": [
                r for r in a["queries"]["event_triggers"]["rows"] if r["trigger_name"] == "issue_x"
            ],
        }
        safe = [
            "search_path=pg_catalog, pg_temp"
        ]  # as staging's six now are: no disposition needed
        a["queries"]["event_triggers"]["rows"][0]["function_config"] = safe
        b["queries"]["extensions.set_x:details"]["rows"][0]["function_config"] = safe
        for kind in ("details", "executors"):
            b["queries"][f"public.rls_auto_enable:{kind}"] = {"count": 0, "rows": []}
        defs[:] = [d for d in defs if d["function_name"] != "rls_auto_enable"]

    return evidence_files(mutate)


# ---------------------------------------------------------------- the policy selector


def test_the_test_policy_is_unchanged_and_staging_has_its_own_entries() -> None:
    test = validated_policy()
    assert test == validated_policy("test")
    assert len(test.triggers) == 7 and test.function is not None
    assert len(test.dispositions) == 6
    staging = validated_policy("staging")
    assert {t.name for t in staging.triggers} == staging_policy.EXPECTED_TRIGGERS | {"ensure_rls"}
    assert all(t.record.decisions_anchor.startswith("staging-") for t in staging.triggers)
    assert staging.dispositions == ()  # staging needs none: its six pin a safe search_path
    assert {t.name for t in staging.triggers if t.optional_if_absent} == {"ensure_rls"}
    assert staging.facts == policy.SUPABASE_EVENT_TRIGGER_FACTS  # reused by reference
    assert staging.problems == ()


@pytest.mark.parametrize("env", ["prod", "dev", "", "Staging", None])
def test_an_unknown_environment_is_refused(env: Any) -> None:
    with pytest.raises(ValueError):
        validated_policy(env)


def test_the_staging_profile_is_the_six_hooks_without_the_rls_pair() -> None:
    assert len(staging_policy.EXPECTED_TRIGGERS) == 6
    assert "ensure_rls" not in staging_policy.EXPECTED_TRIGGERS
    assert TARGETS["staging"].optional_functions == {RLS_AUTO_ENABLE}
    assert TARGETS["test"].optional_functions == frozenset()  # test stays strict
    assert TARGETS["staging"].anchor_prefix == staging_policy.ANCHOR_PREFIX == "staging-"


# ---------------------------------------------------------------- the gate carries the env


def test_the_gate_evaluates_the_environment_it_was_given(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    ok = Finding(hook_gate.DDL_HOOKS_SECTION, "bootstrap DDL hooks", "OK", "fine")

    def fake(session: Any, env: str = "test") -> list[Finding]:
        seen.append(env)
        return [ok]

    monkeypatch.setattr(hook_gate, "inspect_event_triggers", fake)
    assert hook_gate.hook_gate_refusal(_sqlalchemy_like(RawConn())) is None
    assert hook_gate.hook_gate_refusal(_sqlalchemy_like(RawConn()), "staging") is None
    assert seen == ["test", "staging"]


def test_the_transaction_runner_hands_its_environment_to_the_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(bootstrap, "hook_gate_refusal", lambda conn, env="test": seen.append(env))
    for env in ("staging", None):
        args: tuple[Any, ...] = (FakeEngine(FakeConn({})), lambda c: None, [])
        if env:
            bootstrap._run_in_transaction(*args, env)  # type: ignore[arg-type]
        else:
            bootstrap._run_in_transaction(*args)  # type: ignore[arg-type]
    assert seen == ["staging", "test"]


# ---------------------------------------------------------------- the evidence profile


def test_staging_evidence_with_an_absent_rls_function_imports_only_under_the_staging_profile() -> (
    None
):
    a, b, _ = staging_files()
    result = import_evidence(a, b, STAGING.expected, STAGING.optional_functions)
    assert [r.trigger for r in result.records] == ["issue_x"] and result.unresolved == []
    with pytest.raises(EvidenceError):  # the test profile still demands the function
        import_evidence(a, b, STAGING.expected)


def test_staging_still_refuses_an_unexpected_or_missing_hook() -> None:
    a, b, _ = staging_files()
    with pytest.raises(EvidenceError, match="unexpected"):
        replay_session(a, b, frozenset(), STAGING.optional_functions)
    with pytest.raises(EvidenceError, match="missing"):
        replay_session(a, b, STAGING.expected | {"another_hook"}, STAGING.optional_functions)


def test_a_present_rls_function_is_not_waved_through_by_the_staging_profile() -> None:
    a, b, _ = evidence_files()  # the test-shaped evidence: rls trigger and function present
    with pytest.raises(EvidenceError, match="unexpected"):
        import_evidence(a, b, STAGING.expected, STAGING.optional_functions)


# ---------------------------------------------------------------- the generator profile


def staging_statements() -> dict[str, dict[str, str]]:
    return {anchor: STATEMENTS["issue-x"] for anchor in ("staging-issue-x", "staging-ensure-rls")}


def test_the_generator_uses_staging_anchors_and_never_writes_facts_or_dispositions() -> None:
    a, b, d = staging_files()
    gov = governance(statements=staging_statements(), dispositions=[], facts=None)
    made = gen.generate(a, b, d, gov, STAGING.expected, STAGING)
    assert made.anchors == ("staging-issue-x", "staging-ensure-rls")
    assert "#### Hook approval: staging-issue-x" in made.records
    assert "#### Hook approval: staging-ensure-rls" in made.records  # carried, optional, absent
    assert "SUPABASE_EVENT_TRIGGER_FACTS" not in made.policy
    assert "ddl_hook_policy_staging.py" in made.policy


def test_with_the_carried_optional_entry_the_staging_gate_would_pass() -> None:
    a, b, d = staging_files()
    gov = governance(statements=staging_statements(), dispositions=[], facts=None)
    out = gen.dry_run(a, b, d, gov, STAGING.expected, STAGING)
    assert [line for line in out if line.startswith("T9 summary")][-1].startswith("T9 summary: OK")
    # and without the carried entry an absent rls_auto_enable would still block
    assert any("T9 summary: ATTENTION" in line for line in out)  # the "current policy" block


def test_the_generator_refuses_staging_facts_and_dispositions() -> None:
    a, b, d = staging_files()
    for gov in (
        governance(statements=staging_statements(), dispositions=[], facts=governance().facts),
        governance(statements=staging_statements()),  # carries the test disposition
    ):
        with pytest.raises(gen.GenerationError) as info:
            gen.generate(a, b, d, gov, STAGING.expected, STAGING)
        assert any("not generated" in p for p in info.value.problems)


def test_the_test_generator_still_requires_the_rls_function() -> None:
    a, b, d = staging_files()
    with pytest.raises(gen.GenerationError):
        gen.generate(a, b, d, governance(), frozenset({"issue_x"}))
