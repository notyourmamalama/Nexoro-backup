"""Generate hook approval artifacts from validated evidence, and dry-run T9 on them (offline).

    python -m app.db.hook_policy_gen dry-run  --stage-a A --stage-b B [--definitions D]
                                              [governance inputs]
    python -m app.db.hook_policy_gen generate --stage-a A --stage-b B --definitions D
                                              --out-dir DIR  <governance inputs>

Governance inputs (all of them, for ``generate``): ``--reviewed-by``, ``--approved-by``,
``--reviewed-on`` (ISO date), ``--statements FILE`` (per record: ``evidence-source``,
``evidence-review``, ``properties-verified``, written by the reviewer), and optionally
``--dispositions FILE`` (``trigger``, ``finding_type``, ``rationale`` per accepted finding) and
``--facts FILE`` (the R7 facts record values).

What it does. From the same validated evidence as ``hook_evidence`` (the four-way hash check of the
definitions is mandatory) it builds the observed triggers and functions, adds the people and
statements it was given, and writes two files into a NEW directory: the ``#### Hook approval:``
records for ``DECISIONS.md`` and the matching ``ddl_hook_policy.py`` entries. Before writing, it
validates the generated records with the real validator (``approval_records.validate``) in a
temporary repository; anything that would not validate is an error, and nothing is written.

What it never does. It invents no name, date, statement, rationale or fact: a missing, blank,
placeholder or inconsistent value is an error that lists every problem. It does not write
``DECISIONS.md`` or ``ddl_hook_policy.py``: adding them is a reviewed commit, which is the approval.
A disposition is generated only for a finding the real evaluator reports as ATTENTION on this
evidence, of an eligible type, never for ``public.rls_auto_enable``.

``dry-run`` reports what still blocks T9. Without complete governance inputs it evaluates the
current (empty) policy and lists every missing governance item as a blocker; with complete inputs
it also evaluates the generated policy as if it were committed. It never changes the real gate.
"""

import argparse
import json
import re
import tempfile
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any, Final

import app.db.inspection as inspection
from app.db import ddl_hook_policy as policy
from app.db import ddl_hook_policy_staging as staging_policy
from app.db.approval_records import (
    HASH_COMPARISON,
    STATEMENT_KEYS,
    ValidatedPolicy,
    disposition_values,
    facts_coverage_problems,
    facts_values,
    is_unfilled,
    trigger_values,
    validate,
    validated_policy,
)
from app.db.ddl_hook_policy import (
    ApprovalRecord,
    ApprovedFunction,
    ApprovedTrigger,
    FindingDisposition,
    SupabaseFactsRecord,
)
from app.db.hook_evidence import (
    EXPECTED_TRIGGERS,
    TARGETS,
    EvidenceError,
    ReplaySession,
    Target,
    replay_session,
    verify_definitions,
)
from app.db.hook_records import anchor_for, gather, observed_approved_trigger
from app.db.inspection import ReadOnlySession
from app.db.inspection_checks import (
    Finding,
    QueryResult,
    disposition_finding_name,
    evaluate_event_triggers,
)
from app.db.inspection_sql import Q_FUNCTION_DEPENDENCIES

FACTS_ANCHOR: Final = "supabase-facts"
DECISIONS_FILE: Final = "decisions_records.md"
POLICY_FILE: Final = "policy_entries.py.txt"
_UNINFORMATIVE: Final = frozenset({"unknown", "tbd", "todo", "n/a", "none", "?"})
_FACT_KEYS: Final = {
    "supautils_version",
    "event_trigger_owners",
    "ownership_transfer_by",
    "fires_for",
    "function_execution_roles",
}


class GenerationError(RuntimeError):
    """Nothing was generated. ``problems`` lists every reason; they name fields, never values."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = list(problems)


@dataclass(frozen=True)
class Governance:
    reviewed_by: str = ""
    approved_by: str = ""
    reviewed_on: str = ""
    statements: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    dispositions: Sequence[Mapping[str, str]] = ()
    facts: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class Generated:
    records: str
    policy: str
    anchors: tuple[str, ...]


# ---------------------------------------------------------------- strict input checks


def _text_problem(label: str, value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return f"{label} is missing or blank"
    if is_unfilled(value) or value.strip().lower() in _UNINFORMATIVE:
        return f"{label} is a placeholder"
    if "\n" in value or "\r" in value or value != value.strip():
        return f"{label} must be one trimmed line"
    return None


def identity_problems(gov: Governance) -> list[str]:
    problems = [
        p
        for p in (
            _text_problem("reviewer", gov.reviewed_by),
            _text_problem("approver", gov.approved_by),
        )
        if p
    ]
    if not problems and gov.reviewed_by.lower() == gov.approved_by.lower():
        problems.append("approver must be a different person from the reviewer")
    try:
        date.fromisoformat(gov.reviewed_on)
    except ValueError:
        problems.append("review date is missing or not an ISO date")
    return problems


def statement_problems(
    statements: Mapping[str, Mapping[str, str]], anchors: Sequence[str]
) -> list[str]:
    problems: list[str] = []
    for anchor in sorted(set(statements) - set(anchors)):
        problems.append(f"statements for an unknown record: {anchor}")
    for anchor in anchors:
        given = statements.get(anchor)
        if not isinstance(given, Mapping):
            problems.append(f"{anchor}: statements missing")
            continue
        if set(given) != set(STATEMENT_KEYS):
            problems.append(f"{anchor}: statements must be exactly {', '.join(STATEMENT_KEYS)}")
            continue
        problems += [p for k in STATEMENT_KEYS if (p := _text_problem(f"{anchor}: {k}", given[k]))]
    return problems


def facts_problems(facts: Mapping[str, Any]) -> list[str]:
    if set(facts) != _FACT_KEYS:
        return [f"facts must be exactly {', '.join(sorted(_FACT_KEYS))}"]
    problems = [
        p for p in [_text_problem("facts: supautils_version", facts["supautils_version"])] if p
    ]
    for key in ("event_trigger_owners", "ownership_transfer_by"):
        value = facts[key]
        if not (
            isinstance(value, list)
            and value
            and all(isinstance(v, str) and v.strip() for v in value)
        ):
            problems.append(f"facts: {key} must be a non-empty list of role names")
    fires, runs = facts["fires_for"], facts["function_execution_roles"]
    if not (isinstance(fires, dict) and all(isinstance(v, bool) for v in fires.values())):
        problems.append("facts: fires_for must map each DDL-executing role to true or false")
    if not (isinstance(runs, dict) and all(isinstance(v, str) and v for v in runs.values())):
        problems.append("facts: function_execution_roles must map each role to a role name")
    return problems


def _facts_record(facts: Mapping[str, Any], record: ApprovalRecord) -> SupabaseFactsRecord:
    return SupabaseFactsRecord(
        supautils_version=str(facts["supautils_version"]),
        event_trigger_owners=tuple(facts["event_trigger_owners"]),
        ownership_transfer_by=tuple(facts["ownership_transfer_by"]),
        fires_for=tuple(sorted((r, bool(v)) for r, v in facts["fires_for"].items())),
        function_execution_roles=tuple(
            sorted((r, str(v)) for r, v in facts["function_execution_roles"].items())
        ),
        record=record,
    )


def disposition_anchor(trigger: str, finding_type: str) -> str:
    return f"disposition-{anchor_for(trigger)}-{re.sub(r'[^a-z0-9]+', '-', finding_type.lower())}"


# ---------------------------------------------------------------- build


def _observed(
    session: ReplaySession, record_for: Any
) -> tuple[list[ApprovedTrigger], Any, list[str]]:
    gathered = gather(session)
    if isinstance(gathered, str):
        return [], None, [gathered]
    triggers: list[ApprovedTrigger] = []
    problems: list[str] = []
    for row in gathered.rows:
        name = str(row.get("trigger_name"))
        outcome = observed_approved_trigger(
            row, gathered.details, gathered.executors, gathered.roles, record_for(name)
        )
        if isinstance(outcome, str):
            problems.append(f"{name}: {outcome}")
        else:
            triggers.append(outcome)
    anchors = [anchor_for(t.name) for t in triggers]
    if len(set(anchors)) != len(anchors):
        problems.append("two triggers map to one record anchor")
    return triggers, gathered, problems


def _carried(
    target: Target, observed: Sequence[ApprovedTrigger], record_for: Any
) -> list[ApprovedTrigger]:
    """Optional hooks the evidence does not show: the test project's reviewed entry, re-anchored.

    The entry says only "if this hook is present it must match this reviewed text"; it never claims
    the evidence saw it. Without it an absent ``public.rls_auto_enable`` is ATTENTION, not INFO.
    """
    if not target.optional_functions:
        return []
    present = {t.name for t in observed}
    carried: list[ApprovedTrigger] = []
    for entry in policy.APPROVED_EVENT_TRIGGERS:
        if entry.optional_if_absent and entry.name not in present:
            record = record_for(entry.name)
            carried.append(
                replace(entry, record=record, function=replace(entry.function, record=record))
            )
    return carried


def _record_text(
    anchor: str, gov: Governance, values: Mapping[str, str], hash_check: bool
) -> list[str]:
    given = gov.statements[anchor]
    lines = [
        f"#### Hook approval: {anchor}",
        f"reviewed-by: {gov.reviewed_by}",
        f"approved-by: {gov.approved_by}",
        f"reviewed-on: {gov.reviewed_on}",
        *(f"{k}: {given[k]}" for k in STATEMENT_KEYS),
    ]
    if hash_check:  # set only by this tool, after the four-way hash comparison passed
        lines.append(f"{HASH_COMPARISON[0]}: {HASH_COMPARISON[1]}")
    lines += [f"{k}: {v}" for k, v in values.items()]
    return [*lines, ""]


def _policy_text(
    triggers: Sequence[ApprovedTrigger],
    function: ApprovedFunction,
    facts: SupabaseFactsRecord | None,
    dispositions: Sequence[FindingDisposition],
    target: Target = TARGETS["test"],
) -> str:
    def block(items: Sequence[object]) -> str:
        return "(\n" + "".join(f"    {item!r},\n" for item in items) + ")"

    module = "ddl_hook_policy.py" if target.name == "test" else "ddl_hook_policy_staging.py"
    # Staging reuses the test facts record by reference, so its module keeps its own facts line.
    facts_line = f"SUPABASE_EVENT_TRIGGER_FACTS = {facts!r}\n" if target.name == "test" else ""
    return (
        "# Generated by app.db.hook_policy_gen. NOT applied: adding these lines to\n"
        f"# {module} in a reviewed commit is the approval.\n"
        f"APPROVED_EVENT_TRIGGERS = {block(triggers)}\n"
        f"APPROVED_RLS_AUTO_ENABLE = {function!r}\n"
        f"{facts_line}"
        f"APPROVED_FINDING_DISPOSITIONS = {block(dispositions)}\n"
    )


def generate(
    stage_a: bytes,
    stage_b: bytes,
    definitions: bytes,
    gov: Governance,
    expected: Collection[str] = EXPECTED_TRIGGERS,
    target: Target = TARGETS["test"],
) -> Generated:
    """Validated artifacts, or ``GenerationError`` listing every problem. Writes nothing."""
    optional = target.optional_functions
    try:
        verify_definitions(definitions, stage_a, stage_b, expected, optional)
        session = replay_session(stage_a, stage_b, expected, optional)
    except EvidenceError as exc:
        raise GenerationError([f"evidence: {exc}"]) from None
    problems = identity_problems(gov)
    record_for = lambda name: ApprovalRecord(  # noqa: E731 - tiny, used once per trigger
        gov.reviewed_by, gov.approved_by, gov.reviewed_on, target.anchor_prefix + anchor_for(name)
    )
    triggers, gathered, observed_problems = _observed(session, record_for)
    triggers += _carried(target, triggers, record_for)
    problems += observed_problems
    function = next(
        (
            t.function
            for t in triggers
            if (t.function.schema, t.function.name) == policy.RLS_AUTO_ENABLE
        ),
        None,
    )
    if function is None and not observed_problems:
        problems.append("no trigger uses public.rls_auto_enable")
    if target.name != "test" and (gov.facts is not None or gov.dispositions):
        problems.append(
            f"{target.name}: facts (reused from the test record) and dispositions are not generated"
        )
    facts: SupabaseFactsRecord | None = None
    if gov.facts is not None and target.name == "test":
        problems += facts_problems(gov.facts)
        if not problems:
            facts = _facts_record(
                gov.facts,
                ApprovalRecord(gov.reviewed_by, gov.approved_by, gov.reviewed_on, FACTS_ANCHOR),
            )
            problems += facts_coverage_problems(facts)
    wanted = _requested_dispositions(gov)
    problems += wanted[1]
    anchors = [t.record.decisions_anchor for t in triggers]
    anchors += [disposition_anchor(d["trigger"], d["finding_type"]) for d in wanted[0]]
    anchors += [FACTS_ANCHOR] if gov.facts is not None else []
    problems += statement_problems(gov.statements, anchors)
    dispositions: list[FindingDisposition] = []
    if function is not None and gathered is not None and not wanted[1]:
        dispositions, more = _build_dispositions(
            triggers, function, facts, gathered, wanted[0], gov
        )
        problems += more  # reported together with every other problem
    if problems or function is None or gathered is None:
        raise GenerationError(problems or ["nothing to generate"])
    lines: list[str] = []
    for t in triggers:
        lines += _record_text(t.record.decisions_anchor, gov, trigger_values(t), True)
    for d in dispositions:
        lines += _record_text(d.record.decisions_anchor, gov, disposition_values(d), True)
    if facts is not None:
        lines += _record_text(FACTS_ANCHOR, gov, facts_values(facts), False)
    text = "\n".join(lines)
    check = _validate_candidate(text, triggers, function, facts, dispositions)
    if check:
        raise GenerationError([f"generated records do not validate: {p}" for p in check])
    return Generated(
        text, _policy_text(triggers, function, facts, dispositions, target), tuple(anchors)
    )


def _requested_dispositions(gov: Governance) -> tuple[list[Mapping[str, str]], list[str]]:
    problems: list[str] = []
    seen: set[tuple[str, str]] = set()
    for item in gov.dispositions:
        if not isinstance(item, Mapping) or set(item) != {"trigger", "finding_type", "rationale"}:
            problems.append("each disposition must be exactly trigger, finding_type, rationale")
            continue
        key = (str(item["trigger"]), str(item["finding_type"]))
        label = f"disposition {key[0]} / {key[1]}"
        if key in seen:
            problems.append(f"{label}: duplicate")
        seen.add(key)
        if (p := _text_problem(f"{label}: rationale", item["rationale"])) is not None:
            problems.append(p)
        elif len(item["rationale"]) < 20:
            problems.append(f"{label}: rationale is too short")
        if key[1] not in policy.ACCEPTABLE_FINDING_TYPES:
            problems.append(f"{label}: this finding type can never be accepted")
    return list(gov.dispositions) if not problems else [], problems


def _evaluate(gathered: Any, validated: ValidatedPolicy) -> list[Finding]:
    return evaluate_event_triggers(
        gathered.rows,
        gathered.version,
        None,
        gathered.details,
        gathered.executors,
        gathered.roles,
        validated=validated,
    )


def _build_dispositions(
    triggers: Sequence[ApprovedTrigger],
    function: ApprovedFunction,
    facts: SupabaseFactsRecord | None,
    gathered: Any,
    wanted: Sequence[Mapping[str, str]],
    gov: Governance,
) -> tuple[list[FindingDisposition], list[str]]:
    findings = {
        f.name: f
        for f in _evaluate(gathered, ValidatedPolicy(tuple(triggers), function, facts, (), True))
    }
    built: list[FindingDisposition] = []
    problems: list[str] = []
    by_name = {t.name: t for t in triggers}
    for item in wanted:
        trig = by_name.get(item["trigger"])
        if trig is None or (trig.function.schema, trig.function.name) == policy.RLS_AUTO_ENABLE:
            problems.append(
                f"disposition {item['trigger']}: not an eligible hook (rls_auto_enable never)"
            )
            continue
        d = FindingDisposition(
            disposition=policy.ACCEPTED_RISK,
            trigger=trig.name,
            function_schema=trig.function.schema,
            function_name=trig.function.name,
            function_sha256=trig.function.definition_sha256,
            finding_type=item["finding_type"],
            finding_detail="",
            rationale=item["rationale"],
            record=ApprovalRecord(
                gov.reviewed_by,
                gov.approved_by,
                gov.reviewed_on,
                disposition_anchor(trig.name, item["finding_type"]),
            ),
        )
        finding = findings.get(disposition_finding_name(d))
        if finding is None or finding.status != "ATTENTION":
            problems.append(
                f"disposition {trig.name} / {item['finding_type']}: "
                "no such ATTENTION finding on this evidence"
            )
            continue
        built.append(FindingDisposition(**{**d.__dict__, "finding_detail": finding.detail}))
    return built, problems


def _validate_candidate(
    text: str,
    triggers: Sequence[ApprovedTrigger],
    function: ApprovedFunction,
    facts: SupabaseFactsRecord | None,
    dispositions: Sequence[FindingDisposition],
) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="nexoro-policy-gen-") as tmp:
        docs = Path(tmp) / "docs"
        docs.mkdir()
        (docs / "DECISIONS.md").write_bytes(text.encode("utf-8"))
        result = validate(triggers, function, facts, docs / "DECISIONS.md", Path(tmp), dispositions)
    problems = list(result.problems)
    if len(result.triggers) != len(triggers) or result.function is None:
        problems.append("not every trigger or the rls_auto_enable function validated")
    if facts is not None and result.facts is None:
        problems.append("the facts record did not validate")
    if len(result.dispositions) != len(dispositions):
        problems.append("not every disposition validated")
    return problems


# ---------------------------------------------------------------- dry run


class _DryRunSession(ReplaySession):
    """The replay plus an empty ``pg_depend`` answer (informational only, never captured)."""

    def query(self, sql: str, params: Sequence[Any] | None = None) -> QueryResult:
        if sql is Q_FUNCTION_DEPENDENCIES:
            return []
        return super().query(sql, params)


def _t9_summary(session: ReadOnlySession, validated: ValidatedPolicy) -> list[str]:
    original = getattr(inspection, "validated_policy")  # noqa: B009
    setattr(inspection, "validated_policy", lambda env="test": validated)  # noqa: B010
    try:
        findings = inspection.inspect_event_triggers(session)
    finally:
        setattr(inspection, "validated_policy", original)  # noqa: B010
    summary = next(f for f in findings if f.section == "ddl-hooks")
    blocking = [
        f for f in findings if f.status in ("ATTENTION", "UNKNOWN") and f.section != "ddl-hooks"
    ]
    lines = [f"T9 summary: {summary.status}: {summary.detail.split(';')[0]}"]
    lines += [
        f"  {f.status}: {f.name.split(': ', 1)[-1][:90]} ({f.name.split(' function ')[0][:40]})"
        for f in blocking
    ]
    return lines


def dry_run(
    stage_a: bytes,
    stage_b: bytes,
    definitions: bytes | None,
    gov: Governance,
    expected: Collection[str] = EXPECTED_TRIGGERS,
    target: Target = TARGETS["test"],
) -> list[str]:
    """What still blocks T9. Unresolved governance items are reported as blockers, never filled."""
    out: list[str] = []
    try:
        session = replay_session(stage_a, stage_b, expected, target.optional_functions)
        if definitions is not None:
            verify_definitions(definitions, stage_a, stage_b, expected, target.optional_functions)
    except EvidenceError as exc:
        return [f"BLOCKER evidence: {exc}"]
    blockers = [f"governance: {p}" for p in identity_problems(gov)]
    record_for = lambda n: ApprovalRecord(  # noqa: E731 - tiny, used for the anchors only
        "", "", "", target.anchor_prefix + anchor_for(n)
    )
    drafts, gathered, observed = _observed(session, record_for)
    drafts += _carried(target, drafts, record_for)
    blockers += [f"evidence: {p}" for p in observed]
    anchors = [t.record.decisions_anchor for t in drafts]
    anchors += [
        disposition_anchor(d["trigger"], d["finding_type"])
        for d in gov.dispositions
        if isinstance(d, Mapping) and {"trigger", "finding_type"} <= set(d)
    ]
    anchors += [FACTS_ANCHOR] if gov.facts is not None else []
    blockers += [f"governance: {p}" for p in statement_problems(gov.statements, anchors)]
    if definitions is None:
        blockers.append(
            "evidence: the definitions were not supplied, so the hash comparison is not shown"
        )
    if target.name == "test":  # staging reuses the test project's R7 facts record by reference
        if gov.facts is None:
            blockers.append(
                "governance: the R7 facts record is not supplied (rule A: record the four Nexoro "
                "roles from documented supautils behavior, with a mandatory post-apply check)"
            )
        else:
            blockers += [f"governance: {p}" for p in facts_problems(gov.facts)]
    if gathered is not None:
        attention = [
            f
            for f in _evaluate(gathered, ValidatedPolicy((), None, None, (), False))
            if f.status == "ATTENTION"
        ]
        invoker = sorted(
            {
                f.name.split(" function ")[0]
                for f in attention
                if f.name.endswith("invoker search_path")
            }
        )
        undisposed = [
            t
            for t in invoker
            if not any(
                str(d.get("trigger")) in t for d in gov.dispositions if isinstance(d, Mapping)
            )
        ]
        blockers += [
            f"governance: finding not accepted (stays blocking): {t}, invoker search_path"
            for t in undisposed
        ]
    blockers.append(
        "process: policy entries and DECISIONS.md records are added by a reviewed "
        "commit (none exist now)"
    )
    out += [
        "BLOCKERS (unresolved):",
        *[f"  - {b}" for b in blockers],
        "",
        "Current policy (empty) on this evidence:",
    ]
    out += _t9_summary(_DryRunSession(session._a, session._b), validated_policy(target.name))  # type: ignore[arg-type]
    if not blockers[:-1] and definitions is not None:
        try:
            made = generate(stage_a, stage_b, definitions, gov, expected, target)
        except GenerationError as exc:
            return [*out, "", *[f"BLOCKER generation: {p}" for p in exc.problems]]
        out += ["", f"Generated {len(made.anchors)} record(s) validate. As if committed:"]
        candidate = _candidate_policy(stage_a, stage_b, gov, made, target)
        out += _t9_summary(_DryRunSession(session._a, session._b), candidate)
    return out


def _candidate_policy(
    stage_a: bytes,
    stage_b: bytes,
    gov: Governance,
    made: Generated,
    target: Target = TARGETS["test"],
) -> ValidatedPolicy:
    namespace: dict[str, Any] = {
        name: getattr(policy, name) for name in dir(policy) if not name.startswith("_")
    }
    exec(made.policy, namespace)  # noqa: S102 - our own generated, repr-based text
    return ValidatedPolicy(
        tuple(namespace["APPROVED_EVENT_TRIGGERS"]),
        namespace["APPROVED_RLS_AUTO_ENABLE"],
        namespace["SUPABASE_EVENT_TRIGGER_FACTS"]
        if target.name == "test"
        else staging_policy.SUPABASE_EVENT_TRIGGER_FACTS,
        (),
        True,
        tuple(namespace["APPROVED_FINDING_DISPOSITIONS"]),
    )


# ---------------------------------------------------------------- command line


def _json(path: str | None) -> Any:
    if path is None:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise GenerationError([f"input file unreadable or not JSON: {Path(path).name}"]) from None


def _read(path: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except OSError:
        raise GenerationError([f"input file unreadable: {Path(path).name}"]) from None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.db.hook_policy_gen", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("dry-run", "generate"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--stage-a", required=True)
        cmd.add_argument("--stage-b", required=True)
        cmd.add_argument("--definitions", required=name == "generate")
        for flag in (
            "--reviewed-by",
            "--approved-by",
            "--reviewed-on",
            "--statements",
            "--dispositions",
            "--facts",
        ):
            cmd.add_argument(flag, default=None)
        if name == "generate":
            cmd.add_argument("--out-dir", required=True)
    for cmd in sub.choices.values():
        cmd.add_argument("--target", choices=sorted(TARGETS), default="test")
    return parser


def _governance(args: argparse.Namespace) -> Governance:
    statements = _json(args.statements) or {}
    dispositions = _json(args.dispositions) or []
    facts = _json(args.facts)
    if (
        not isinstance(statements, dict)
        or not isinstance(dispositions, list)
        or not (facts is None or isinstance(facts, dict))
    ):
        raise GenerationError(
            ["statements and facts must be JSON objects, dispositions a JSON list"]
        )
    return Governance(
        args.reviewed_by or "",
        args.approved_by or "",
        args.reviewed_on or "",
        statements,
        dispositions,
        facts,
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        gov = _governance(args)
        target = TARGETS[args.target]
        a, b = _read(args.stage_a), _read(args.stage_b)
        definitions = _read(args.definitions) if args.definitions else None
        if args.command == "dry-run":
            for line in dry_run(a, b, definitions, gov, target.expected, target):
                print(line)
            return 0
        assert definitions is not None  # required by the parser  # noqa: S101
        out = Path(args.out_dir)
        targets = [out / DECISIONS_FILE, out / POLICY_FILE]
        if any(t.exists() for t in targets):
            raise GenerationError(["the output files already exist; nothing is overwritten"])
        made = generate(a, b, definitions, gov, target.expected, target)
        out.mkdir(parents=True, exist_ok=True)
        targets[0].write_text(made.records, encoding="utf-8", newline="\n")
        targets[1].write_text(made.policy, encoding="utf-8", newline="\n")
    except GenerationError as exc:
        print("REFUSED: nothing was generated.")
        for problem in exc.problems:
            print(f"  - {problem}")
        return 2
    print(
        f"Generated {len(made.anchors)} validated record(s) in {out}: "
        f"{DECISIONS_FILE}, {POLICY_FILE}"
    )
    print("Not applied: neither DECISIONS.md nor the hook policy module was changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
