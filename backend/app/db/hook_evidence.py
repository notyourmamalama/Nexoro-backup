# ruff: noqa: S608
# S608: every interpolated value is a fixed inspection query or a validated label/name.
"""Hook evidence by administrator export and offline replay (no connection from this tool).

    python -m app.db.hook_evidence export-a                          # SQL for the administrator
    python -m app.db.hook_evidence export-b --stage-a a.json         # SQL, built from stage A
    python -m app.db.hook_evidence import --stage-a a.json --stage-b b.json [--format json]

Why. The capture in ``app.db.hook_records`` reads the catalog through a live session. Here the
same fixed read-only queries (``app.db.inspection_sql``, unchanged) are wrapped into one SELECT per
stage that returns the rows of every query as a single JSON text. The administrator runs it in the
Supabase SQL editor and saves the result cell; ``import`` replays those rows through
``hook_records.capture``, the one and only interpretation of the evidence: records, placeholders,
notes and exit codes are the live tool's.

Two stages because the per-function queries take parameters (schema, name) that come from the first
result. Stage B is generated from the validated stage A rows, with those names bound as quoted
literals only if they match ``^[a-z_][a-z0-9_]*$``.

Fail closed. The input is accepted only if all of this holds: size within the limit; strict JSON
(no duplicate keys, no NaN, no floats); exactly the expected top-level keys, stage and query names;
every query is ``{"count", "rows"}`` with ``count == len(rows)`` (so a truncated or edited paste is
caught); every row has the same keys and only plain values; one session row for the ``postgres``
role on database ``postgres``; exactly the expected seven event triggers, none twice; stage B covers
exactly the functions stage A names, each with one detail row, and its session row equals stage A's.
Any other problem (an inconsistent snapshot, a hook function whose hash differs between the stages,
an incomplete role snapshot) shows up as UNRESOLVED in the capture, never as a draft.

What this is not: approval. The output is ``hook_records`` output: every human field is an unfilled
placeholder that the validator refuses, and the notes say the evidence is administrator-supplied and
that the project is declared, not machine-verified. Nothing here reads credentials, opens a
connection, writes a file or reaches any decision.
"""

import argparse
import hashlib
import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from app.db import ddl_hook_policy_staging as staging_policy
from app.db.ddl_hook_policy import RLS_AUTO_ENABLE
from app.db.hook_records import (
    FORMATS,
    SOURCE_SUPPLIED,
    Capture,
    capture,
    render_json,
    render_records,
)
from app.db.inspection import ReadOnlySession
from app.db.inspection_checks import QueryResult
from app.db.inspection_sql import (
    Q_DATABASE_OWNER,
    Q_EVENT_TRIGGERS,
    Q_FUNCTION_DETAILS,
    Q_FUNCTION_EFFECTIVE_EXECUTE,
    Q_MEMBERSHIP_EDGES,
    Q_ROLE_CAPABILITIES,
    Q_ROLE_SNAPSHOT,
    Q_SESSION,
    query_violations,
)
from app.db.names import BOOTSTRAP_ROLE

EVIDENCE_FORMAT: Final = 1
MAX_BYTES: Final = 4 * 1024 * 1024
MAX_ROWS: Final = 5000
MAX_PAIRS: Final = 40  # jsonb_build_object takes at most 100 arguments

# The seven event triggers observed on nexoro-test on 2026-11-13 (DECISIONS.md, G1b). The evidence
# must contain exactly these: a missing or an extra hook is refused, not drafted.
EXPECTED_TRIGGERS: Final = frozenset(
    {
        "ensure_rls",
        "issue_graphql_placeholder",
        "issue_pg_cron_access",
        "issue_pg_graphql_access",
        "issue_pg_net_access",
        "pgrst_ddl_watch",
        "pgrst_drop_watch",
    }
)


@dataclass(frozen=True)
class Target:
    """Which project's hook set the evidence describes. Chosen explicitly, never inferred."""

    name: str
    expected: frozenset[str]
    # Functions that may legitimately be absent (zero stage B rows). One that IS present is checked
    # like any other, and without an approval it blocks.
    optional_functions: frozenset[tuple[str, str]]
    anchor_prefix: str
    label: str


TARGETS: Final[dict[str, Target]] = {
    "test": Target("test", EXPECTED_TRIGGERS, frozenset(), "", "nexoro-test"),
    "staging": Target(
        "staging",
        staging_policy.EXPECTED_TRIGGERS,
        frozenset({RLS_AUTO_ENABLE}),
        staging_policy.ANCHOR_PREFIX,
        "staging",
    ),
}

STAGE_A: Final = (
    ("session", Q_SESSION),
    ("event_triggers", Q_EVENT_TRIGGERS),
    ("role_snapshot", Q_ROLE_SNAPSHOT),
    ("membership_edges", Q_MEMBERSHIP_EDGES),
    ("database_owner", Q_DATABASE_OWNER),
    ("role_capabilities", Q_ROLE_CAPABILITIES),
)
STAGE_A_NAMES: Final = frozenset(name for name, _ in STAGE_A)
_BY_IDENTITY: Final = {id(sql): name for name, sql in STAGE_A}

# Functions the SELECT wrapper adds around the fixed queries. They only build JSON.
WRAPPER_FUNCTIONS: Final = (
    "pg_catalog.jsonb_build_object",
    "pg_catalog.jsonb_agg",
    "pg_catalog.to_jsonb",
    "pg_catalog.jsonb_array_length",
)
_NAME = re.compile(r"[a-z_][a-z0-9_]*")
_LABEL = re.compile(r"[a-z0-9_.:]+")
_SESSION_KEYS: Final = ("user_name", "database_name", "server_version_num")


class EvidenceError(RuntimeError):
    """The export or the supplied evidence was refused. Messages name fields, never row values."""


# ---------------------------------------------------------------- export


def export_violations(sql: str) -> list[str]:
    """The inspection rules applied to a wrapped statement (wrapper functions counted as ``count``).

    Everything the fixed queries are held to still holds for the whole text: one SELECT, no ``;``,
    no write or session-changing word, no comment or quoting trick, and no function that is neither
    allow-listed nor one of the four JSON builders above.
    """
    plain = sql
    for function in WRAPPER_FUNCTIONS:
        plain = plain.replace(f"{function}(", "pg_catalog.count(")
    return query_violations(plain)


def _pack(stage: str, parts: Sequence[tuple[str, str]]) -> str:
    if not parts or len(parts) > MAX_PAIRS:
        raise EvidenceError("unsupported number of queries")
    sources: list[str] = []
    entries: list[str] = []
    for index, (label, sql) in enumerate(parts, 1):
        if not _LABEL.fullmatch(label) or "%s" in sql:
            raise EvidenceError("query label or parameters not acceptable")
        sources.append(
            "(SELECT COALESCE(pg_catalog.jsonb_agg(pg_catalog.to_jsonb(q)), "
            f"'[]'::pg_catalog.jsonb) AS r FROM ({sql}) AS q) AS t{index}"
        )
        entries.append(
            f"'{label}', pg_catalog.jsonb_build_object('count', "
            f"pg_catalog.jsonb_array_length(t{index}.r), 'rows', t{index}.r)"
        )
    statement = (
        f"SELECT pg_catalog.jsonb_build_object('format', {EVIDENCE_FORMAT}, 'stage', '{stage}', "
        f"'queries', pg_catalog.jsonb_build_object({', '.join(entries)}))::pg_catalog.text "
        f"AS evidence FROM {', '.join(sources)}"
    )
    if export_violations(statement):
        raise EvidenceError("the generated statement violates the read-only rules")
    return statement


def bind(sql: str, params: Sequence[str]) -> str:
    """The fixed query with its ``%s`` placeholders replaced by quoted, validated names."""
    if sql.count("%s") != len(params) or not all(_NAME.fullmatch(p) for p in params):
        raise EvidenceError("a function name is not a plain lower-case identifier")
    for value in params:
        sql = sql.replace("%s", f"'{value}'", 1)
    return sql


def export_stage_a() -> str:
    return _pack("a", STAGE_A)


def required_functions(trigger_rows: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """The functions stage B must cover: every trigger's function plus ``rls_auto_enable``."""
    functions = {RLS_AUTO_ENABLE}
    for row in trigger_rows:
        schema, name = row.get("function_schema"), row.get("function_name")
        if not (isinstance(schema, str) and isinstance(name, str)):
            raise EvidenceError("a trigger has no visible function")
        if not (_NAME.fullmatch(schema) and _NAME.fullmatch(name)):
            raise EvidenceError("a trigger function name is not a plain lower-case identifier")
        functions.add((schema, name))
    return sorted(functions)


def stage_b_names(functions: Sequence[tuple[str, str]]) -> list[str]:
    return [
        "session",
        *(f"{s}.{n}:{kind}" for s, n in functions for kind in ("details", "executors")),
    ]


def export_stage_b(stage_a: bytes, expected: Collection[str] = EXPECTED_TRIGGERS) -> str:
    queries = _validated_stage_a(stage_a, expected)
    parts: list[tuple[str, str]] = [("session", Q_SESSION)]
    for schema, name in required_functions(queries["event_triggers"]):
        parts.append((f"{schema}.{name}:details", bind(Q_FUNCTION_DETAILS, (schema, name))))
        parts.append(
            (f"{schema}.{name}:executors", bind(Q_FUNCTION_EFFECTIVE_EXECUTE, (schema, name)))
        )
    return _pack("b", parts)


# ---------------------------------------------------------------- strict parsing


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise EvidenceError("duplicate key in the JSON")
        result[key] = value
    return result


def _refuse_constant(_: str) -> Any:
    raise EvidenceError("non-finite number in the JSON")


def _refuse_float(_: str) -> Any:
    raise EvidenceError("floating point number in the JSON")


def _plain(value: object) -> bool:
    return value is None or isinstance(value, bool | int | str)


def _check_rows(name: str, block: object) -> list[dict[str, Any]]:
    if not isinstance(block, dict) or set(block) != {"count", "rows"}:
        raise EvidenceError(f"{name}: not a count and rows object")
    count, rows = block["count"], block["rows"]
    if isinstance(count, bool) or not isinstance(count, int) or not isinstance(rows, list):
        raise EvidenceError(f"{name}: count or rows malformed")
    if count != len(rows):
        raise EvidenceError(f"{name}: row count {len(rows)} differs from the stated {count}")
    if len(rows) > MAX_ROWS:
        raise EvidenceError(f"{name}: too many rows")
    columns: set[str] | None = None
    for row in rows:
        if not isinstance(row, dict) or not row:
            raise EvidenceError(f"{name}: a row is not an object")
        if columns is None:
            columns = set(row)
        elif set(row) != columns:
            raise EvidenceError(f"{name}: rows have different columns")
        for value in row.values():
            if not (_plain(value) or (isinstance(value, list) and all(_plain(v) for v in value))):
                raise EvidenceError(f"{name}: a value is not a plain scalar or list of scalars")
    return rows


def parse_evidence(
    raw: bytes, stage: str, expected_names: Collection[str]
) -> dict[str, list[dict[str, Any]]]:
    """Strictly parse one stage into ``{query name: rows}`` or raise ``EvidenceError``."""
    if len(raw) > MAX_BYTES:
        raise EvidenceError("the evidence is too large")
    try:
        document = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicates,
            parse_constant=_refuse_constant,
            parse_float=_refuse_float,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise EvidenceError("the evidence is not valid UTF-8 JSON") from None
    if not isinstance(document, dict) or set(document) != {"format", "stage", "queries"}:
        raise EvidenceError("unexpected top-level structure")
    if document["format"] != EVIDENCE_FORMAT or isinstance(document["format"], bool):
        raise EvidenceError("unsupported evidence format")
    if document["stage"] != stage:
        raise EvidenceError(f"this is not stage {stage} evidence")
    queries = document["queries"]
    if not isinstance(queries, dict) or set(queries) != set(expected_names):
        raise EvidenceError("the query set is not exactly the expected one")
    return {name: _check_rows(name, queries[name]) for name in sorted(queries)}


def _session(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if len(rows) != 1:
        raise EvidenceError("session: exactly one row is required")
    row = dict(rows[0])
    version = row.get("server_version_num")
    if row.get("user_name") != BOOTSTRAP_ROLE or row.get("database_name") != "postgres":
        raise EvidenceError("session: not the postgres role on the postgres database")
    if not (isinstance(version, str) and version.isdigit()):
        raise EvidenceError("session: server version missing")
    return row


def _validated_stage_a(raw: bytes, expected: Collection[str]) -> dict[str, list[dict[str, Any]]]:
    queries = parse_evidence(raw, "a", STAGE_A_NAMES)
    _session(queries["session"])
    raw_names = [row.get("trigger_name") for row in queries["event_triggers"]]
    names = [n for n in raw_names if isinstance(n, str) and n]
    if len(names) != len(raw_names):
        raise EvidenceError("event_triggers: a trigger has no name")
    if len(set(names)) != len(names):
        raise EvidenceError("event_triggers: a trigger name appears twice")
    missing, extra = set(expected) - set(names), set(names) - set(expected)
    if missing or extra:
        raise EvidenceError(
            f"event_triggers: missing {sorted(missing)}, unexpected {sorted(extra)}"
        )
    return queries


# ---------------------------------------------------------------- replay


class ReplaySession(ReadOnlySession):
    """The inspection's query interface over supplied rows. It never touches a connection."""

    def __init__(
        self,
        stage_a: Mapping[str, list[dict[str, Any]]],
        stage_b: Mapping[str, list[dict[str, Any]]],
    ) -> None:
        super().__init__(None)
        self._a, self._b = stage_a, stage_b
        self.info = dict(stage_a["session"][0])

    def query(self, sql: str, params: Sequence[Any] | None = None) -> QueryResult:
        name = _BY_IDENTITY.get(id(sql))
        if name is not None and sql is dict(STAGE_A)[name] and not params:
            return list(self._a[name])
        for kind, fixed in (
            ("details", Q_FUNCTION_DETAILS),
            ("executors", Q_FUNCTION_EFFECTIVE_EXECUTE),
        ):
            if sql is fixed and params is not None and len(params) == 2:
                key = f"{params[0]}.{params[1]}:{kind}"
                if key not in self._b:
                    raise EvidenceError("function evidence missing from stage B")
                return list(self._b[key])
        raise EvidenceError("a query outside the exported set was requested")


def replay_session(
    stage_a: bytes,
    stage_b: bytes,
    expected: Collection[str] = EXPECTED_TRIGGERS,
    optional: Collection[tuple[str, str]] = (),
) -> ReplaySession:
    """Validate both stages and return the replay of their rows (no interpretation yet)."""
    a = _validated_stage_a(stage_a, expected)
    functions = required_functions(a["event_triggers"])
    b = parse_evidence(stage_b, "b", stage_b_names(functions))
    first, second = _session(a["session"]), _session(b["session"])
    if any(first.get(k) != second.get(k) for k in _SESSION_KEYS):
        raise EvidenceError("the two stages come from different sessions")
    for schema, name in functions:
        rows = len(b[f"{schema}.{name}:details"])
        if rows != 1 and not (rows == 0 and (schema, name) in optional):
            raise EvidenceError(f"{schema}.{name}: exactly one function row is required")
    return ReplaySession(a, b)


def import_evidence(
    stage_a: bytes,
    stage_b: bytes,
    expected: Collection[str] = EXPECTED_TRIGGERS,
    optional: Collection[tuple[str, str]] = (),
) -> Capture:
    """Validate both stages and run the one capture interpretation over them."""
    return capture(replay_session(stage_a, stage_b, expected, optional), SOURCE_SUPPLIED)


# ---------------------------------------------------------------- definitions (full text)

# One cell of exact JSON (newlines escaped), so the text survives copy and paste unchanged. The hash
# is the same canonical form as the inspection's: SHA-256 over the UTF-8 bytes, lower-case hex.
DEFINITIONS_SQL: Final = (
    "SELECT pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object("
    "'schema_name', n.nspname, 'function_name', p.proname, "
    "'sha256', pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to("
    "pg_catalog.pg_get_functiondef(p.oid), 'UTF8')), 'hex'), "
    "'definition', pg_catalog.pg_get_functiondef(p.oid)) ORDER BY e.evtname)::pg_catalog.text "
    "AS definitions FROM pg_catalog.pg_event_trigger e "
    "JOIN pg_catalog.pg_proc p ON p.oid = e.evtfoid "
    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace"
)
_SHA256 = re.compile(r"[0-9a-f]{64}")


def verify_definitions(
    raw: bytes,
    stage_a: bytes,
    stage_b: bytes,
    expected: Collection[str] = EXPECTED_TRIGGERS,
    optional: Collection[tuple[str, str]] = (),
) -> list[tuple[str, str]]:
    """``[(schema.name, definition text)]`` only if every hash agrees three ways, else raise.

    For each function: the supplied SHA-256, the hash recomputed here from the supplied text, the
    stage A trigger row hash(es) and the stage B detail row hash must all be equal, and the stage B
    size must equal the text's UTF-8 length. Nothing is trusted from the text beyond that.
    """
    a = _validated_stage_a(stage_a, expected)
    functions = required_functions(a["event_triggers"])
    b = parse_evidence(stage_b, "b", stage_b_names(functions))
    try:
        rows = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicates,
            parse_constant=_refuse_constant,
            parse_float=_refuse_float,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise EvidenceError("the definitions are not valid UTF-8 JSON") from None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise EvidenceError("definitions: a JSON list of rows is required")
    keys = {"schema_name", "function_name", "sha256", "definition"}
    if any(set(r) != keys for r in rows):
        raise EvidenceError("definitions: unexpected columns")
    by_name: dict[str, dict[str, Any]] = {}
    for row in rows:
        label = f"{row['schema_name']}.{row['function_name']}"
        if label in by_name:
            raise EvidenceError(f"{label}: appears twice")
        by_name[label] = row
    wanted = {f"{s}.{n}" for s, n in functions if (s, n) not in optional or b[f"{s}.{n}:details"]}
    if set(by_name) != wanted:
        raise EvidenceError(
            f"definitions: missing {sorted(wanted - set(by_name))}, "
            f"unexpected {sorted(set(by_name) - wanted)}"
        )
    trigger_hashes: dict[str, set[Any]] = {}
    for trig in a["event_triggers"]:
        key = f"{trig['function_schema']}.{trig['function_name']}"
        trigger_hashes.setdefault(key, set()).add(trig["definition_sha256"])
    verified: list[tuple[str, str]] = []
    for label in sorted(by_name):
        row = by_name[label]
        text, supplied = row["definition"], row["sha256"]
        if not (isinstance(text, str) and text and "\x00" not in text):
            raise EvidenceError(f"{label}: definition text missing or invalid")
        if not (isinstance(supplied, str) and _SHA256.fullmatch(supplied)):
            raise EvidenceError(f"{label}: supplied hash is not a lower-case SHA-256")
        data = text.encode("utf-8")
        recomputed = hashlib.sha256(data).hexdigest()
        detail = b[f"{label}:details"][0]
        if recomputed != supplied:
            raise EvidenceError(f"{label}: the text does not hash to the supplied value")
        if trigger_hashes.get(label, {supplied}) != {supplied}:
            raise EvidenceError(f"{label}: differs from the stage A trigger hash")
        if detail.get("definition_sha256") != supplied:
            raise EvidenceError(f"{label}: differs from the stage B hash")
        if detail.get("definition_bytes") != len(data):
            raise EvidenceError(f"{label}: size differs from the stage B size")
        verified.append((label, text))
    return verified


# ---------------------------------------------------------------- command line


def _read(path: str) -> bytes:
    try:
        return Path(path).read_bytes()
    except OSError:
        raise EvidenceError("an input file could not be read") from None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.db.hook_evidence",
        description="Export SQL for the administrator and replay the returned rows (offline).",
        allow_abbrev=False,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("export-a")
    sub.add_parser("definitions-sql")
    check = sub.add_parser("definitions")
    check.add_argument("--input", required=True)
    check.add_argument("--stage-a", required=True)
    check.add_argument("--stage-b", required=True)
    export_b = sub.add_parser("export-b")
    export_b.add_argument("--stage-a", required=True)
    replay = sub.add_parser("import")
    replay.add_argument("--stage-a", required=True)
    replay.add_argument("--stage-b", required=True)
    replay.add_argument("--format", choices=FORMATS, default="records")
    for command in (check, export_b, replay):
        command.add_argument("--target", choices=sorted(TARGETS), default="test")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    target = TARGETS[getattr(args, "target", "test")]
    try:
        if args.command == "export-a":
            print(export_stage_a())
            return 0
        if args.command == "export-b":
            print(export_stage_b(_read(args.stage_a), target.expected))
            return 0
        if args.command == "definitions-sql":
            print(DEFINITIONS_SQL)
            return 0
        if args.command == "definitions":
            for label, text in verify_definitions(
                _read(args.input),
                _read(args.stage_a),
                _read(args.stage_b),
                target.expected,
                target.optional_functions,
            ):
                print(f"-- {label}: hashes agree (supplied, recomputed, stage A, stage B)")
                print(text)
            return 0
        result = import_evidence(
            _read(args.stage_a), _read(args.stage_b), target.expected, target.optional_functions
        )
    except EvidenceError as exc:
        print(f"ERROR: {exc}")
        return 2
    if args.format == "json":
        print(render_json(result, target.label))
    else:
        for line in render_records(result):
            print(line)
    return 0 if not result.unresolved else 1


if __name__ == "__main__":
    raise SystemExit(main())
