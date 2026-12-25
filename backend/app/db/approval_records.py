"""Hook approval records (finding M-3, conditions M3 and L1): validated in the decision path.

Every approval in ``app.db.ddl_hook_policy`` (event triggers, ``public.rls_auto_enable``) and the
Supabase facts record (R7) counts only when ``docs/DECISIONS.md`` holds a matching structured
record under ``#### Hook approval: <anchor>``. The inspection calls ``validated_policy`` itself, so
nothing depends on a developer running a documentation test:

- the file is ``DECISIONS_PATH``, derived from this module's location (never the working directory
  or the environment), must resolve inside the repository, and has no fallback;
- a missing, unreadable, outside-the-repository or non-UTF-8 file drops every approval;
- an invalid, incomplete or mismatched record drops that approval (a trigger also when its
  function's record is invalid); an invalid facts record leaves the R7 gate unset;
- records are exact ``key: value`` lines: every bound value is repeated under its own key and
  compared exactly (no substring matching); unknown, duplicate and free-form lines are refused.

The check cannot prove that the reviewer was independent: that remains procedural (RR-3).
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Final, Literal

from app.core.env_files import BACKEND_DIR
from app.db import ddl_hook_policy as policy
from app.db import ddl_hook_policy_staging as staging_policy
from app.db.ddl_hook_policy import (
    ACCEPTABLE_FINDING_TYPES,
    ACCEPTED_RISK,
    DISPOSITION_VALUES,
    SECURITY_ATTRIBUTES,
    ApprovalRecord,
    ApprovedFunction,
    ApprovedRole,
    ApprovedTrigger,
    FindingDisposition,
    RoleController,
    SupabaseFactsRecord,
)

REPOSITORY_ROOT = BACKEND_DIR.parent
DECISIONS_PATH = REPOSITORY_ROOT / "docs" / "DECISIONS.md"

_HEADING = re.compile(r"^#### Hook approval: (?P<anchor>\S+)[ \t]*$", re.MULTILINE)
_ANCHOR = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_FENCE = re.compile(r"^```.*?^```[ \t]*$", re.MULTILINE | re.DOTALL)
_KEY_LINE = re.compile(r"(?P<key>[a-z][a-z0-9-]*): (?P<value>\S(?:.*\S)?)")
# Procedural statements every record makes (free text, but required and non-empty).
STATEMENT_KEYS = ("evidence-source", "evidence-review", "properties-verified")
HASH_COMPARISON = ("hash-comparison", "match")

Entry = tuple[str, ApprovalRecord, Mapping[str, str], bool]  # label, record, values, needs hash


def _items(values: Sequence[str]) -> str:
    return ", ".join(values) if values else "none"


def _optional(values: Sequence[str] | None) -> str:
    return "all" if values is None else _items(values)


def _flag(value: bool) -> str:
    return "true" if value else "false"


def _controller(c: RoleController) -> str:
    flags = [
        name
        for name in (
            "superuser",
            "createrole",
            "can_set",
            "has_privileges",
            "can_administer",
            "admin_via_membership",
        )
        if getattr(c, name)
    ]
    via = f" via {'+'.join(c.via_superuser)}" if c.via_superuser else ""
    return f"{c.role}({'+'.join(flags) or 'none'}{via})"


def role_values(prefix: str, role: ApprovedRole) -> dict[str, str]:
    held = [a for a in SECURITY_ATTRIBUTES if getattr(role.attributes, a)]
    return {
        prefix: role.name,
        f"{prefix}-attributes": _items(held),
        f"{prefix}-inherit": _flag(role.inherit),
        f"{prefix}-inherited": _optional(role.inherited_roles),
        f"{prefix}-set-reachable": _optional(role.set_reachable_roles),
        f"{prefix}-administered": _optional(role.administered_roles),
        f"{prefix}-session-administered": _optional(role.session_administered_roles),
        f"{prefix}-session-admin-via-superuser": _items(role.session_admin_via_superuser),
        f"{prefix}-controllers": _items([_controller(c) for c in role.controllers]),
    }


def function_values(function: ApprovedFunction) -> dict[str, str]:
    acl = [f"{g}(grantable)" if grantable else g for g, grantable in function.execute_acl]
    executors = (
        "not applicable"
        if function.effective_executors is None
        else _items(function.effective_executors)
    )
    return {
        "function": f"{function.schema}.{function.name}({function.identity_arguments})",
        "function-kind": function.kind,
        "function-return-type": function.return_type,
        "function-language": function.language,
        "function-security-definer": _flag(function.security_definer),
        "function-definition-sha256": function.definition_sha256,
        "function-acl-default": _flag(function.acl_is_default),
        "function-execute-acl": _items(acl),
        "function-effective-executors": executors,
        **role_values("function-owner", function.owner),
    }


def trigger_values(trigger: ApprovedTrigger) -> dict[str, str]:
    return {
        "trigger": trigger.name,
        "trigger-event": trigger.event,
        "trigger-enabled": trigger.enabled,
        "trigger-tags": "all" if trigger.tags is None else _items(trigger.tags),
        **role_values("trigger-owner", trigger.owner),
        **function_values(trigger.function),
    }


def facts_values(facts: SupabaseFactsRecord) -> dict[str, str]:
    return {
        "supautils-version": facts.supautils_version,
        "event-trigger-owners": _items(facts.event_trigger_owners),
        "ownership-transfer-by": _items(facts.ownership_transfer_by),
        "fires-for": _items([f"{r}={_flag(fires)}" for r, fires in sorted(facts.fires_for)]),
        "function-execution-roles": _items(
            [f"{r}->{runs_as}" for r, runs_as in sorted(facts.function_execution_roles)]
        ),
    }


def facts_coverage_problems(facts: SupabaseFactsRecord) -> list[str]:
    """N3: facts must cover every DDL-executing role exactly once (else the gate stays unset)."""
    expected = sorted(policy.DDL_EXECUTING_ROLES)
    problems = []
    for name, roles in (
        ("fires_for", [r for r, _ in facts.fires_for]),
        ("function_execution_roles", [r for r, _ in facts.function_execution_roles]),
    ):
        if sorted(roles) != expected:
            problems.append(f"{name} must cover exactly the DDL-executing roles")
    return problems


def disposition_label(d: FindingDisposition) -> str:
    return f"disposition {d.trigger} {d.finding_type}"


def disposition_values(d: FindingDisposition) -> dict[str, str]:
    return {
        "disposition": d.disposition,
        "disposition-trigger": d.trigger,
        "disposition-function": f"{d.function_schema}.{d.function_name}",
        "disposition-function-sha256": d.function_sha256,
        "disposition-finding-type": d.finding_type,
        "disposition-finding-detail": d.finding_detail,
        "disposition-rationale": d.rationale,
    }


def policy_entries(
    triggers: Sequence[ApprovedTrigger],
    function: ApprovedFunction | None,
    facts: SupabaseFactsRecord | None,
    dispositions: Sequence[FindingDisposition] = (),
) -> list[Entry]:
    entries: list[Entry] = []
    for d in dispositions:
        entries.append((disposition_label(d), d.record, disposition_values(d), True))
    for t in triggers:
        entries.append((f"trigger {t.name}", t.record, trigger_values(t), True))
        entries.append(
            (f"trigger {t.name} function", t.function.record, function_values(t.function), True)
        )
    if function is not None:
        entries.append(("public.rls_auto_enable", function.record, function_values(function), True))
    if facts is not None:
        entries.append(("Supabase event-trigger facts", facts.record, facts_values(facts), False))
    return entries


def record_blocks(decisions_text: str) -> tuple[dict[str, str], list[str]]:
    """Record blocks by anchor (fenced code, such as the template, is ignored), and problems."""
    text = _FENCE.sub("", decisions_text)
    headings = list(_HEADING.finditer(text))
    blocks: dict[str, str] = {}
    problems: list[str] = []
    for index, match in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        following = re.search(r"^#{1,4} ", text[match.end() : end], re.MULTILINE)
        body_end = match.end() + following.start() if following else end
        anchor = match.group("anchor")
        if anchor in blocks:
            problems.append(f"duplicate approval record {anchor}")
        blocks[anchor] = text[match.end() : body_end]
    return blocks, problems


def parse_record(block: str) -> tuple[dict[str, str], list[str]]:
    """Exact ``key: value`` lines; any other non-empty line or a repeated key is a problem."""
    values: dict[str, str] = {}
    problems: list[str] = []
    for line in block.split("\n"):  # LF only: a stray carriage return stays in its line
        if not line.strip():
            continue
        match = _KEY_LINE.fullmatch(line)
        if match is None:
            problems.append("line is not a key: value pair")
            continue
        key = match.group("key")
        if key in values:
            problems.append(f"duplicate key {key}")
        values[key] = match.group("value")
    return values, problems


UNFILLED_MARKER = "<"


def is_unfilled(value: str) -> bool:
    """True for a captured-but-not-completed field (``<...>`` or the word UNFILLED).

    ``app.db.hook_records`` prints every human field this way. A value like that is never a review:
    the validator refuses it wherever a person must have written something.
    """
    return value.strip().startswith(UNFILLED_MARKER) or "unfilled" in value.lower()


def _record_problems(record: ApprovalRecord) -> list[str]:
    problems = []
    if is_unfilled(record.reviewed_by) or is_unfilled(record.approved_by):
        problems.append("reviewer or approver is an unfilled placeholder")
    if not record.reviewed_by.strip() or not record.approved_by.strip():
        problems.append("reviewer and approver required")
    elif record.reviewed_by.strip().lower() == record.approved_by.strip().lower():
        problems.append("approver must differ from the reviewer")
    try:
        date.fromisoformat(record.reviewed_on)
    except ValueError:
        problems.append("reviewed_on is not an ISO date")
    if not _ANCHOR.fullmatch(record.decisions_anchor):
        problems.append("invalid anchor")
    return problems


def record_problems(
    entries: Sequence[Entry], decisions_text: str
) -> tuple[list[str], dict[str, list[str]]]:
    """(problems affecting every entry, problems per entry label)."""
    blocks, global_problems = record_blocks(decisions_text)
    per_entry: dict[str, list[str]] = {label: _record_problems(r) for label, r, _, _ in entries}
    by_anchor: dict[str, list[Entry]] = {}
    for entry in entries:
        if not per_entry[entry[0]]:
            by_anchor.setdefault(entry[1].decisions_anchor, []).append(entry)
    for anchor, group in by_anchor.items():
        labels = [label for label, _, _, _ in group]
        problems: list[str] = []
        if len({record for _, record, _, _ in group}) != 1:
            problems.append("entries sharing a record disagree on reviewer, approver or date")
        record = group[0][1]
        expected = {
            "reviewed-by": record.reviewed_by,
            "approved-by": record.approved_by,
            "reviewed-on": record.reviewed_on,
        }
        if any(needs_hash for _, _, _, needs_hash in group):
            expected[HASH_COMPARISON[0]] = HASH_COMPARISON[1]
        for _, _, values, _ in group:
            for key, value in values.items():
                if expected.setdefault(key, value) != value:
                    problems.append(f"entries sharing a record disagree on {key}")
        block = blocks.get(anchor)
        if block is None:
            problems.append(f"no DECISIONS.md record {anchor}")
        else:
            found, parse_problems = parse_record(block)
            problems += parse_problems
            for key in STATEMENT_KEYS:
                if not found.get(key):
                    problems.append(f"record lacks {key}")
                elif is_unfilled(found[key]):
                    problems.append(f"{key} is an unfilled placeholder")
            unknown = sorted(set(found) - set(expected) - set(STATEMENT_KEYS))
            if unknown:
                problems.append(f"record has unexpected keys: {', '.join(unknown)}")
            for key, value in expected.items():
                if key not in found:
                    problems.append(f"record lacks {key}")
                elif found[key] != value:
                    problems.append(f"record value differs for {key}")
        for label in labels:
            per_entry[label] += problems
    return global_problems, per_entry


def approval_record_problems(entries: Sequence[Entry], decisions_text: str) -> list[str]:
    """Every problem, flattened as ``label: problem`` (empty when every entry is valid)."""
    global_problems, per_entry = record_problems(entries, decisions_text)
    return global_problems + [f"{label}: {p}" for label, ps in per_entry.items() for p in ps]


@dataclass(frozen=True)
class ValidatedPolicy:
    """The approvals and facts backed by valid records; ``problems`` explains everything dropped."""

    triggers: tuple[ApprovedTrigger, ...]
    function: ApprovedFunction | None
    facts: SupabaseFactsRecord | None
    problems: tuple[str, ...]
    configured: bool
    # Only ACCEPTED_RISK dispositions that passed every check; empty unless genuinely reviewed.
    dispositions: tuple[FindingDisposition, ...] = ()


NOT_CONFIGURED = ValidatedPolicy((), None, None, (), False)

_SHA256 = re.compile(r"[0-9a-f]{64}")
MIN_RATIONALE_LENGTH = 20


def _disposition_field_problems(d: FindingDisposition) -> list[str]:
    problems = []
    if d.disposition not in DISPOSITION_VALUES:
        problems.append("unknown disposition value")
    if d.finding_type not in ACCEPTABLE_FINDING_TYPES:
        problems.append("this finding type can never be accepted")
    if (d.function_schema, d.function_name) == policy.RLS_AUTO_ENABLE:
        problems.append("public.rls_auto_enable findings stay blocking")
    if not _SHA256.fullmatch(d.function_sha256):
        problems.append("function hash is not a sha256")
    for field, value in (
        ("trigger", d.trigger),
        ("function schema", d.function_schema),
        ("function name", d.function_name),
        ("finding detail", d.finding_detail),
    ):
        if not value.strip() or value != value.strip() or "\n" in value:
            problems.append(f"{field} missing or not a single trimmed line")
    rationale = d.rationale
    if len(rationale.strip()) < MIN_RATIONALE_LENGTH or "\n" in rationale:
        problems.append("rationale missing, too short or not a single line")
    if is_unfilled(rationale):
        problems.append("rationale is an unfilled placeholder")
    return problems


def _disposition_target_problems(
    d: FindingDisposition, triggers: Sequence[ApprovedTrigger]
) -> list[str]:
    """The disposition must name a validly approved hook function with this exact hash."""
    match = next((t for t in triggers if t.name == d.trigger), None)
    if match is None:
        return ["no validly approved event trigger of this name"]
    function = match.function
    if (function.schema, function.name) != (d.function_schema, d.function_name):
        return ["the approved trigger uses a different function"]
    if function.definition_sha256 != d.function_sha256:
        return ["function hash differs from the approved function (stale)"]
    if function.security_definer:
        return ["only an invoker function can carry this finding type"]
    return []


def validated_dispositions(
    dispositions: Sequence[FindingDisposition],
    per_entry: Mapping[str, list[str]],
    valid_triggers: Sequence[ApprovedTrigger],
    duplicates: Sequence[str],
) -> tuple[tuple[FindingDisposition, ...], list[str]]:
    """The ACCEPTED_RISK dispositions with a valid record, fields and approved target."""
    kept: list[FindingDisposition] = []
    problems = [f"{label}: duplicate disposition, all copies ignored" for label in duplicates]
    for d in dispositions:
        label = disposition_label(d)
        if label in duplicates:
            continue
        found = [
            *per_entry.get(label, ["no record entry"]),
            *_disposition_field_problems(d),
            *_disposition_target_problems(d, valid_triggers),
        ]
        if found:
            problems += [f"{label}: {p}" for p in found]
        elif d.disposition == ACCEPTED_RISK:
            kept.append(d)
    return tuple(kept), problems


def read_decisions(path: Path, repository_root: Path) -> tuple[str | None, str | None]:
    """(text, problem): the file must resolve inside the repository and be UTF-8. No fallback."""
    try:
        root = repository_root.resolve(strict=True)
        resolved = path.resolve(strict=True)
    except OSError:
        return None, "DECISIONS.md not readable"
    if not resolved.is_relative_to(root):
        return None, "DECISIONS.md resolves outside the repository"
    if not resolved.is_file():
        return None, "DECISIONS.md is not a regular file"
    try:
        # Line endings only (a Windows checkout may store CRLF); values are still compared exactly.
        return resolved.read_bytes().decode("utf-8").replace("\r\n", "\n"), None
    except OSError:
        return None, "DECISIONS.md not readable"
    except UnicodeDecodeError:
        return None, "DECISIONS.md is not valid UTF-8"


def validate(
    triggers: Sequence[ApprovedTrigger],
    function: ApprovedFunction | None,
    facts: SupabaseFactsRecord | None,
    decisions_path: Path,
    repository_root: Path,
    dispositions: Sequence[FindingDisposition] = (),
) -> ValidatedPolicy:
    """Keep only approvals and facts whose records are valid; never read the file when unused."""
    labels = [disposition_label(d) for d in dispositions]
    duplicates = sorted({label for label in labels if labels.count(label) > 1})
    usable = [d for d in dispositions if disposition_label(d) not in duplicates]
    entries = policy_entries(triggers, function, facts, usable)
    if not entries and not duplicates:
        return ValidatedPolicy((), None, None, (), False)
    text, problem = read_decisions(decisions_path, repository_root)
    if text is None:
        return ValidatedPolicy((), None, None, (f"{problem}: every approval ignored",), True)
    global_problems, per_entry = record_problems(entries, text)
    problems = approval_record_problems(entries, text)
    if facts is not None:
        coverage = facts_coverage_problems(facts)
        per_entry["Supabase event-trigger facts"] += coverage
        problems += [f"Supabase event-trigger facts: {p}" for p in coverage]
    if global_problems:
        return ValidatedPolicy((), None, None, tuple(problems), True)
    valid_triggers = tuple(
        t
        for t in triggers
        if not per_entry[f"trigger {t.name}"] and not per_entry[f"trigger {t.name} function"]
    )
    valid_function = (
        function if function is not None and not per_entry["public.rls_auto_enable"] else None
    )
    valid_facts = (
        facts if facts is not None and not per_entry["Supabase event-trigger facts"] else None
    )
    accepted, disposition_problems = validated_dispositions(
        dispositions, per_entry, valid_triggers, duplicates
    )
    # The per-entry record problems of dispositions were already listed above; keep only the new.
    problems += [p for p in disposition_problems if p not in problems]
    return ValidatedPolicy(
        valid_triggers, valid_function, valid_facts, tuple(problems), True, accepted
    )


PolicyEnv = Literal["test", "staging"]
POLICY_ENVS: Final[tuple[str, ...]] = ("test", "staging")


def validated_policy(env: PolicyEnv = "test") -> ValidatedPolicy:
    """The environment's policy, validated against the repository's own ``docs/DECISIONS.md``.

    ``env`` is explicit and never inferred; any other value is refused. Each environment has its
    own approvals and its own ``staging-`` record anchors; the default stays ``test``.
    """
    module: ModuleType
    if env == "test":
        module = policy
    elif env == "staging":
        module = staging_policy
    else:
        raise ValueError(f"unknown hook policy environment: {env!r}")
    return validate(
        module.APPROVED_EVENT_TRIGGERS,
        module.APPROVED_RLS_AUTO_ENABLE,
        module.SUPABASE_EVENT_TRIGGER_FACTS,
        DECISIONS_PATH,
        REPOSITORY_ROOT,
        module.APPROVED_FINDING_DISPOSITIONS,
    )
