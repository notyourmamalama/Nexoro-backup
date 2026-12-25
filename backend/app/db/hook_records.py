"""Capture the observed event-trigger state of nexoro-test as record DRAFTS (only nexoro-test).

    python -m app.db.hook_records --env test                 # records, ready for DECISIONS.md
    python -m app.db.hook_records --env test --format json   # the same, machine-readable

Output is the exact format ``app.db.approval_records`` validates: ``#### Hook approval: <anchor>``
and one ``key: value`` line per bound value, rendered by the same functions the validator uses, so
nothing has to be reformatted between capture and validation. The same read-only SELECTs as
``app.db.inspection`` are used; the output is deterministic (triggers sorted by name, fixed key
order, no timestamps) and holds only role and catalog names, flags and SHA-256 fingerprints.

What this is not: an approval. Every field a person must write (reviewer, approver, date, the three
statements and ``hash-comparison``) is printed as an unfilled placeholder, and the validator
refuses an unfilled placeholder in all of them (``approval_records.is_unfilled``). Nothing in the
application reads this tool's output; a record exists only when a person edits the text into
``DECISIONS.md`` AND a reviewed commit adds the matching entry to ``ddl_hook_policy.py``.
Observed values that cannot be printed safely (control characters, edge whitespace, a leading
``<``) or anchors that collide are reported as unresolved instead of printed, so a hostile catalog
name cannot inject a line.
"""

import argparse
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import psycopg

from app.core.env_files import BACKEND_DIR, EnvFileMissingError
from app.db.approval_records import UNFILLED_MARKER, trigger_values
from app.db.ddl_hook_policy import (
    RLS_AUTO_ENABLE,
    ROLE_SEMANTICS_REVIEWED_MAJORS,
    ApprovalRecord,
    ApprovedTrigger,
)
from app.db.errors import DatabaseConfigError, TestIsolationError
from app.db.guard import require_test_database
from app.db.inspection import (
    ONLY_TARGET,
    Connect,
    InspectionError,
    ReadOnlySession,
    _quiet_driver_logs,
    connection_kwargs,
    read_only_session,
)
from app.db.inspection_checks import (
    QueryResult,
    RoleContext,
    RoleEvidence,
    Row,
    Unavailable,
    evaluate_hook_roles,
    observed_function,
    observed_trigger,
    parse_search_path,
    server_major,
)
from app.db.inspection_sql import (
    Q_DATABASE_OWNER,
    Q_EVENT_TRIGGERS,
    Q_FUNCTION_DETAILS,
    Q_FUNCTION_EFFECTIVE_EXECUTE,
    Q_MEMBERSHIP_EDGES,
    Q_ROLE_CAPABILITIES,
    Q_ROLE_SNAPSHOT,
)
from app.db.names import BOOTSTRAP_ROLE
from app.db.tls_probe import check_probe_environment

FORMATS: Final = ("records", "json")
JSON_FORMAT_VERSION: Final = 1
HEADING: Final = "#### Hook approval: "
NOTES_HEADING: Final = "## Capture notes (not part of any record)"
_ANCHOR = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

# The fields only a person can write, in the order the record lists them.
HUMAN_FIELDS: Final = (
    ("reviewed-by", f"{UNFILLED_MARKER}UNFILLED: reviewer, a named person>"),
    ("approved-by", f"{UNFILLED_MARKER}UNFILLED: approver, a different named person>"),
    ("reviewed-on", f"{UNFILLED_MARKER}UNFILLED: review date, YYYY-MM-DD>"),
    ("evidence-source", f"{UNFILLED_MARKER}UNFILLED: where the definition and rows were read>"),
    ("evidence-review", f"{UNFILLED_MARKER}UNFILLED: behaviour and called objects>"),
    ("properties-verified", f"{UNFILLED_MARKER}UNFILLED: properties checked against raw rows>"),
    ("hash-comparison", f"{UNFILLED_MARKER}UNFILLED: 'match' only after the three-way comparison>"),
)
BANNER: Final = (
    "<!-- DRAFT capture from nexoro-test. Not an approval: every UNFILLED field is for a person "
    "and the validator refuses any that remain. -->"
)


@dataclass(frozen=True)
class DraftRecord:
    anchor: str
    trigger: str
    keys: tuple[tuple[str, str], ...]  # human fields first, then the observed values


SOURCE_LIVE: Final = "live read-only session on nexoro-test"
SOURCE_SUPPLIED: Final = (
    "administrator-supplied export (the project is declared, not machine-verified)"
)


@dataclass
class Capture:
    records: list[DraftRecord] = field(default_factory=list)
    unresolved: list[tuple[str, str]] = field(default_factory=list)  # (trigger, reason)
    notes: list[str] = field(default_factory=list)
    source: str = SOURCE_LIVE


def _name(value: object) -> str | None:
    if isinstance(value, str) and value and not value.startswith("unknown (OID="):
        return value
    return None


def anchor_for(trigger_name: str) -> str:
    return trigger_name.lower().replace("_", "-")


def unsafe_value(value: str) -> str | None:
    """Why ``value`` cannot be one record line, or None. Fail closed on anything unusual."""
    if not value or value != value.strip():
        return "empty value or edge whitespace"
    if not all(ch.isprintable() for ch in value):
        return "control or non-printable character"
    if value.startswith(UNFILLED_MARKER):
        return "begins with the placeholder marker"
    return None


def observed_approved_trigger(
    row: Row,
    details: Mapping[tuple[str, str], QueryResult],
    executors: Mapping[tuple[str, str], QueryResult],
    roles: RoleContext,
    record: ApprovalRecord,
) -> ApprovedTrigger | str:
    """The trigger and its function exactly as observed, in the approval shape; else the reason."""
    key = (str(row.get("function_schema")), str(row.get("function_name")))
    found = details.get(key)
    if found is None or isinstance(found, Unavailable) or len(found) != 1:
        return "the trigger's function could not be read uniquely"
    function = observed_function(found[0], executors.get(key), roles, record)
    if isinstance(function, str):
        return f"function not draftable: {function}"
    trigger = observed_trigger(row, found, function, roles, record)
    if isinstance(trigger, str):
        return f"trigger not draftable: {trigger}"
    return trigger


def _draft(
    row: Row,
    details: Mapping[tuple[str, str], QueryResult],
    executors: Mapping[tuple[str, str], QueryResult],
    roles: RoleContext,
    notes: list[str],
) -> DraftRecord | str:
    """The draft for one trigger, or the reason there is none."""
    label = row.get("trigger_name")
    if not isinstance(label, str) or not label:
        return "trigger name missing"
    anchor = anchor_for(label)
    if not _ANCHOR.fullmatch(anchor):
        return "name cannot form a valid record anchor"
    trigger = observed_approved_trigger(
        row, details, executors, roles, ApprovalRecord("", "", "", anchor)
    )
    if isinstance(trigger, str):
        return trigger
    observed = tuple(trigger_values(trigger).items())
    for k, v in observed:
        problem = unsafe_value(v)
        if problem is not None:
            return f"value of {k} not printable safely: {problem}"
    try:
        path = parse_search_path(row.get("function_config"))  # identity-checked against details
        setting = "none" if path is None else ", ".join(path) or "(empty)"
    except ValueError:
        setting = "not evaluable"
    notes.append(f"{label}: function SET search_path = {setting}")
    return DraftRecord(anchor, label, (*HUMAN_FIELDS, *observed))


@dataclass(frozen=True)
class Gathered:
    """Everything the interpretation needs from one session (live or replayed)."""

    version: object
    rows: list[Row]
    details: dict[tuple[str, str], QueryResult]
    executors: dict[tuple[str, str], QueryResult]
    roles: RoleContext
    notes: list[str]


def gather(session: ReadOnlySession) -> Gathered | str:
    """Read the fixed queries once and build the role context; or the reason it cannot."""
    version = session.info.get("server_version_num")
    if server_major(version) not in ROLE_SEMANTICS_REVIEWED_MAJORS:
        return "this server version's role semantics were not reviewed"
    triggers = session.query(Q_EVENT_TRIGGERS)
    if isinstance(triggers, Unavailable):
        return f"event triggers not readable (sqlstate={triggers.sqlstate})"
    rows = sorted(triggers, key=lambda r: str(r.get("trigger_name")))
    functions = {RLS_AUTO_ENABLE}
    owners: set[str] = set()
    for row in rows:
        schema, name = _name(row.get("function_schema")), _name(row.get("function_name"))
        if schema and name:
            functions.add((schema, name))
        if owner := _name(row.get("trigger_owner")):
            owners.add(owner)
    details = {f: session.query(Q_FUNCTION_DETAILS, f) for f in sorted(functions)}
    executors = {f: session.query(Q_FUNCTION_EFFECTIVE_EXECUTE, f) for f in sorted(functions)}
    for found in details.values():
        if not isinstance(found, Unavailable):
            owners |= {o for o in (_name(r.get("owner")) for r in found) if o}
    evidence = RoleEvidence(
        roles=session.query(Q_ROLE_SNAPSHOT),
        edges=session.query(Q_MEMBERSHIP_EDGES),
        database_owner=session.query(Q_DATABASE_OWNER),
        capabilities=session.query(Q_ROLE_CAPABILITIES),
    )
    role_findings, roles = evaluate_hook_roles(evidence, version, sorted(owners))
    notes = [
        f"{f.name}: {f.status}: {f.detail}" for f in role_findings if f.name == "role snapshot"
    ]
    return Gathered(version, rows, details, executors, roles, notes)


def capture(session: ReadOnlySession, source: str = SOURCE_LIVE) -> Capture:
    """One draft per event trigger, sorted by name; anything undraftable is listed as unresolved.

    ``session`` may be a live read-only session or a replay of an administrator-supplied export
    (``app.db.hook_evidence``): the interpretation is this one function either way.
    """
    result = Capture(source=source)
    gathered = gather(session)
    if isinstance(gathered, str):
        result.unresolved.append(("*", gathered))
        return result
    rows, details, executors, roles = (
        gathered.rows,
        gathered.details,
        gathered.executors,
        gathered.roles,
    )
    result.notes += gathered.notes
    drafts: list[DraftRecord] = []
    for row in rows:
        outcome = _draft(row, details, executors, roles, result.notes)
        if isinstance(outcome, str):
            result.unresolved.append((str(row.get("trigger_name")), outcome))
        else:
            drafts.append(outcome)
    counts: dict[str, int] = {}
    for draft in drafts:
        counts[draft.anchor] = counts.get(draft.anchor, 0) + 1
    for draft in drafts:
        if counts[draft.anchor] > 1:  # two names map to one anchor: print neither
            result.unresolved.append((draft.trigger, "anchor collides with another trigger"))
        else:
            result.records.append(draft)
    return result


def render_records(result: Capture) -> list[str]:
    """The records exactly as ``DECISIONS.md`` holds them, then notes under a closing heading."""
    lines = [BANNER, ""]
    for draft in result.records:
        lines.append(f"{HEADING}{draft.anchor}")
        lines += [f"{k}: {v}" for k, v in draft.keys]
        lines.append("")
    lines.append(NOTES_HEADING)
    lines.append(f"- evidence source: {result.source}")
    lines += [f"- UNRESOLVED {trigger}: {reason}" for trigger, reason in result.unresolved]
    lines += [f"- {note}" for note in result.notes]
    return lines


def render_json(result: Capture, target: str = "nexoro-test") -> str:
    document = {
        "format": JSON_FORMAT_VERSION,
        "target": target if result.source == SOURCE_LIVE else f"{target} (declared)",
        "source": result.source,
        "approval": False,
        "records": [
            {
                "anchor": d.anchor,
                "trigger": d.trigger,
                "keys": dict(d.keys),
                "unfilled": [k for k, _ in HUMAN_FIELDS],
            }
            for d in result.records
        ],
        "unresolved": [{"trigger": t, "reason": r} for t, r in result.unresolved],
        "notes": result.notes,
    }
    return json.dumps(document, indent=2, ensure_ascii=True)


def require_expected_session(session: ReadOnlySession) -> None:
    """Refuse to capture from a connection that is not the expected one.

    ``read_only_session`` already proved the transaction is read-only and REPEATABLE READ and the
    connection arguments enforce verify-full and SCRAM. Here: the role must be the bootstrap role
    (the one whose view the approvals describe), the database ``postgres``, and TLS must be in use.
    """
    if session.info.get("user_name") != BOOTSTRAP_ROLE:
        raise InspectionError("Refusing: the session is not the bootstrap role")
    if session.info.get("database_name") != "postgres":
        raise InspectionError("Refusing: the session is not on the postgres database")
    if not session.ssl_in_use:
        raise InspectionError("Refusing: the connection is not using TLS")


def run(*, backend_dir: Path | None = None, connect: Connect | None = None) -> Capture:
    """One read-only look at nexoro-test. There is no parameter that selects another target."""
    check_probe_environment()
    bdir = backend_dir or BACKEND_DIR
    settings = require_test_database(bdir)  # Part C guard: nexoro-test or refusal
    connect_fn = connect or psycopg.connect
    failure: str | None = None
    result = Capture()
    try:
        with (
            _quiet_driver_logs(),
            read_only_session(connect_fn, connection_kwargs(settings, bdir)) as session,
        ):
            require_expected_session(session)
            result = capture(session)
    except psycopg.Error as exc:
        failure = exc.sqlstate or type(exc).__name__
    if failure is not None:
        raise InspectionError(f"Capture failed ({failure}); the transaction was rolled back")
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.db.hook_records",
        description="Print DRAFT hook approval records for nexoro-test (approves nothing).",
        allow_abbrev=False,
    )
    parser.add_argument("--env", required=True, choices=(ONLY_TARGET,))
    parser.add_argument("--format", choices=FORMATS, default="records")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = run()
    except (InspectionError, DatabaseConfigError, TestIsolationError, EnvFileMissingError) as exc:
        print(f"ERROR: {exc}")
        return 2
    if args.format == "json":
        print(render_json(result))
    else:
        for line in render_records(result):
            print(line)
    return 0 if not result.unresolved else 1


if __name__ == "__main__":
    raise SystemExit(main())
