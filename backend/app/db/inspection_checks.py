"""Pure evaluation of Stage 1.2b inspection results (no I/O; unit-tested with synthetic rows).

Statuses:
- ``OK``: the observed value satisfies the requirement.
- ``ATTENTION``: the observed value violates a requirement or would expose the SCRAM verifier.
- ``UNKNOWN``: the value is not visible to this role or a query was not permitted.
- ``INFO``: evidence recorded for the director; no requirement attached.

The SCRAM verifier logging question is never declared resolved here: the summary always reports it
as BLOCKED, with counts of exposing and unknown channels. A live canary remains a separate,
separately authorized step.

Detail strings contain only allow-listed setting values, role names, catalog names, counts and
enumerated words. They never contain hosts, project refs, credentials or withheld setting values.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.db.approval_records import NOT_CONFIGURED, ValidatedPolicy
from app.db.ddl_hook_policy import (
    ACCEPTABLE_FINDING_TYPES,
    ACCEPTED_RISK,
    BOOTSTRAP_PINNED_SEARCH_PATH,
    BOOTSTRAP_TAGS_BY_MAJOR,
    DDL_EVENTS,
    DROP_EVENT,
    DROP_TAGS,
    ENABLED_STATES,
    EVENT_TYPES_BY_MAJOR,
    EXPECTED_RLS_AUTO_ENABLE_RETURN_TYPES,
    FINGERPRINT_LANGUAGES,
    MIGRATION_TAGS_BY_MAJOR,
    PUBLIC_GRANTEE,
    RLS_AUTO_ENABLE,
    ROLE_SEMANTICS_REVIEWED_MAJORS,
    SECURITY_ATTRIBUTES,
    TEARDOWN_TAGS_BY_MAJOR,
    UNTRUSTED_OPTIONAL_ROLES,
    UNTRUSTED_REQUIRED_ROLES,
    ApprovalRecord,
    ApprovedFunction,
    ApprovedRole,
    ApprovedTrigger,
    FindingDisposition,
)
from app.db.inspection_sql import VALUE_ALLOWLIST
from app.db.names import ALL_NEXORO_ROLES, ALL_NEXORO_SCHEMAS, BOOTSTRAP_ROLE, SUPABASE_API_ROLES
from app.db.role_graph import (
    Authority,
    Capabilities,
    RoleGraph,
    RoleGraphError,
    authorities,
    build_graph,
    effective_executors,
    graph_digest,
    observed_role,
    verified_capabilities,
    verified_executors,
)

Status = Literal["OK", "ATTENTION", "UNKNOWN", "INFO"]
Row = Mapping[str, Any]


@dataclass(frozen=True)
class Finding:
    section: str
    name: str
    status: Status
    detail: str = ""


@dataclass(frozen=True)
class Unavailable:
    """A query that the server refused (for example insufficient privilege)."""

    sqlstate: str


QueryResult = Sequence[Row] | Unavailable

PGAUDIT_CLASSES = frozenset({"read", "write", "function", "role", "ddl", "misc", "misc_set"})
# Extensions / libraries whose logging behaviour is evaluated by dedicated rules below.
EVALUATED_LOGGING_EXTENSIONS = frozenset({"pgaudit", "pg_stat_statements", "auto_explain"})
# Known not to log statement text or bound parameters. Deliberately short: anything else is UNKNOWN.
KNOWN_NON_LOGGING_EXTENSIONS = frozenset(
    {"plpgsql", "pgcrypto", "uuid-ossp", "pg_graphql", "supabase_vault", "supautils"}
)
PRELOAD_SETTINGS = (
    "shared_preload_libraries",
    "session_preload_libraries",
    "local_preload_libraries",
)
MIN_SERVER_VERSION = 160000  # CREATEROLE creators receive ADMIN OPTION automatically (PG16+)
DEPTYPE_LABELS = {
    "o": "owner",
    "a": "privilege",
    "i": "initial privilege",
    "r": "policy",
    "t": "tablespace",
}


def _unavailable(section: str, name: str, result: Unavailable) -> Finding:
    return Finding(section, name, "UNKNOWN", f"query not permitted (sqlstate={result.sqlstate})")


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _float(value: str | None) -> float | None:
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def _list_setting(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip().strip('"').lower() for item in value.split(",") if item.strip()]


def parse_pgaudit_classes(value: str) -> frozenset[str]:
    """Effective pgaudit.log classes: items apply in order; 'all' adds all, '-x' removes x."""
    classes: set[str] = set()
    for item in _list_setting(value):
        negate = item.startswith("-")
        name = item.lstrip("-").strip()
        targets = PGAUDIT_CLASSES if name == "all" else ({name} & PGAUDIT_CLASSES)
        if name == "none":
            continue
        classes = classes - targets if negate else classes | targets
    return frozenset(classes)


# ---------------------------------------------------------------- session


def evaluate_session(session: Row, ssl_in_use: bool) -> list[Finding]:
    s = "session"
    version = _int(str(session.get("server_version_num")))
    return [
        Finding(
            s,
            "transaction is read-only",
            "OK" if session.get("read_only") == "on" else "ATTENTION",
            f"transaction_read_only={session.get('read_only')}",
        ),
        Finding(
            s,
            "transaction is repeatable read",
            "OK" if session.get("isolation") == "repeatable read" else "ATTENTION",
            f"transaction_isolation={session.get('isolation')}",
        ),
        Finding(
            s,
            f"connected as {BOOTSTRAP_ROLE}",
            "OK" if session.get("user_name") == BOOTSTRAP_ROLE else "ATTENTION",
            f"current_user={session.get('user_name')}",
        ),
        Finding(
            s,
            "session user equals current user",
            "OK" if session.get("session_name") == session.get("user_name") else "INFO",
        ),
        Finding(
            s,
            "database is postgres",
            "OK" if session.get("database_name") == "postgres" else "ATTENTION",
        ),
        Finding(
            s,
            "client connection uses TLS (verify-full, TLSv1.2+)",
            "OK" if ssl_in_use else "ATTENTION",
        ),
        Finding(
            s,
            "server version 16 or later",
            "OK" if version is not None and version >= MIN_SERVER_VERSION else "ATTENTION",
            f"server_version_num={version}",
        ),
    ]


# ---------------------------------------------------------------- settings


def _settings_listing(rows: Sequence[Row]) -> list[Finding]:
    findings = []
    for row in rows:
        name = str(row["name"])
        if name in VALUE_ALLOWLIST:
            detail = f"{row['setting']} (source: {row['source']})"
        else:
            detail = "value withheld (not on the allow-list)"
        findings.append(Finding("settings", name, "INFO", detail))
    return findings


def _scram_channels(values: Mapping[str, str], extensions: set[str]) -> list[Finding]:
    s = "scram-logging"
    v = values.get
    findings: list[Finding] = []
    param_len = v("log_parameter_max_length")
    params_logged = None if param_len is None else param_len != "0"

    log_statement = v("log_statement")
    if log_statement is None or (log_statement == "all" and params_logged is None):
        findings.append(Finding(s, "log_statement", "UNKNOWN", "not visible"))
    elif log_statement == "all" and params_logged:
        findings.append(
            Finding(
                s,
                "log_statement",
                "ATTENTION",
                f"log_statement=all logs the setter call with its bound value "
                f"(log_parameter_max_length={param_len})",
            )
        )
    else:
        findings.append(
            Finding(s, "log_statement", "OK", f"log_statement={log_statement}: value not logged")
        )

    duration = _int(v("log_min_duration_statement"))
    if duration is None:
        findings.append(Finding(s, "log_min_duration_statement", "UNKNOWN", "not visible"))
    elif duration >= 0 and params_logged is not False:
        status: Status = "ATTENTION" if params_logged else "UNKNOWN"
        findings.append(
            Finding(
                s,
                "log_min_duration_statement",
                status,
                f"statements slower than {duration} ms are logged with bound values",
            )
        )
    else:
        findings.append(
            Finding(s, "log_min_duration_statement", "OK", f"log_min_duration_statement={duration}")
        )

    sample_min = _int(v("log_min_duration_sample"))
    sample_rate = _float(v("log_statement_sample_rate"))
    tx_rate = _float(v("log_transaction_sample_rate"))
    if sample_min is None or sample_rate is None or tx_rate is None:
        findings.append(Finding(s, "statement sampling", "UNKNOWN", "not visible"))
    else:
        sampled = (sample_min >= 0 and sample_rate > 0) or tx_rate > 0
        if sampled and params_logged is not False:
            findings.append(
                Finding(
                    s,
                    "statement sampling",
                    "ATTENTION" if params_logged else "UNKNOWN",
                    "sampled statements are logged with bound values",
                )
            )
        else:
            findings.append(Finding(s, "statement sampling", "OK", "no sampled statement logging"))

    on_error = v("log_parameter_max_length_on_error")
    if on_error is None:
        findings.append(Finding(s, "log_parameter_max_length_on_error", "UNKNOWN", "not visible"))
    elif on_error != "0":
        findings.append(
            Finding(
                s,
                "log_parameter_max_length_on_error",
                "ATTENTION",
                f"={on_error}: an error in the setter call would log its bound value",
            )
        )
    else:
        findings.append(Finding(s, "log_parameter_max_length_on_error", "OK", "=0"))

    debug = {
        name: v(name) for name in ("debug_print_parse", "debug_print_rewritten", "debug_print_plan")
    }
    if any(value is None for value in debug.values()):
        findings.append(Finding(s, "debug_print_*", "UNKNOWN", "not visible"))
    elif any(value == "on" for value in debug.values()):
        on = ", ".join(sorted(name for name, value in debug.items() if value == "on"))
        findings.append(
            Finding(s, "debug_print_*", "ATTENTION", f"{on}: query trees (incl. nested) logged")
        )
    else:
        findings.append(Finding(s, "debug_print_*", "OK", "all off"))

    preload = [
        *_list_setting(v("shared_preload_libraries")),
        *_list_setting(v("session_preload_libraries")),
        *_list_setting(v("local_preload_libraries")),
    ]

    pgaudit_present = (
        any(name.startswith("pgaudit.") for name in values)
        or "pgaudit" in extensions
        or "pgaudit" in preload
    )
    if not pgaudit_present:
        findings.append(
            Finding(s, "pgaudit", "OK", "not loaded (no pgaudit settings or extension)")
        )
    elif v("pgaudit.log") is None:
        findings.append(Finding(s, "pgaudit", "UNKNOWN", "present but pgaudit.log is not visible"))
    else:
        log_value = v("pgaudit.log") or ""
        classes = parse_pgaudit_classes(log_value)
        problems = []
        if "role" in classes and v("pgaudit.log_statement") != "off":
            problems.append("ROLE class logs the setter's internal ALTER ROLE (verifier included)")
        if v("pgaudit.log_parameter") == "on" and classes & {"function", "read"}:
            problems.append("FUNCTION/READ class with log_parameter=on logs the bound value")
        findings.append(
            Finding(
                s,
                "pgaudit",
                "ATTENTION" if problems else "OK",
                "; ".join(problems) or f"pgaudit.log={log_value or '(empty)'}",
            )
        )
        if v("pgaudit.role"):
            findings.append(Finding(s, "pgaudit.role", "INFO", "object-audit role configured"))

    pss_present = (
        any(name.startswith("pg_stat_statements.") for name in values)
        or "pg_stat_statements" in extensions
    )
    track, utility = v("pg_stat_statements.track"), v("pg_stat_statements.track_utility")
    if not pss_present:
        findings.append(Finding(s, "pg_stat_statements", "OK", "not loaded"))
    elif track is None or utility is None:
        findings.append(Finding(s, "pg_stat_statements", "UNKNOWN", "settings not visible"))
    elif track == "all" and utility == "on":
        findings.append(
            Finding(
                s,
                "pg_stat_statements",
                "ATTENTION",
                "track=all with track_utility=on stores the setter's internal ALTER ROLE text",
            )
        )
    else:
        findings.append(
            Finding(
                s,
                "pg_stat_statements",
                "OK",
                f"track={track}, track_utility={utility}: only the top-level call ($1) is stored",
            )
        )

    ae_present = any(name.startswith("auto_explain.") for name in values) or (
        "auto_explain" in preload
    )
    ae_duration = _int(v("auto_explain.log_min_duration"))
    ae_params = v("auto_explain.log_parameter_max_length")
    if not ae_present:
        findings.append(Finding(s, "auto_explain", "OK", "not loaded in this session"))
    elif ae_duration is None:
        findings.append(Finding(s, "auto_explain", "UNKNOWN", "loaded; settings not visible"))
    elif ae_duration < 0 or ae_params == "0":
        findings.append(
            Finding(s, "auto_explain", "OK", f"log_min_duration={ae_duration}, params={ae_params}")
        )
    else:
        findings.append(
            Finding(
                s,
                "auto_explain",
                "ATTENTION",
                f"plans of calls slower than {ae_duration} ms are logged with bound values",
            )
        )

    timeout = v("transaction_timeout")
    findings.append(
        Finding(
            s,
            "transaction_timeout (residual FATAL path)",
            "UNKNOWN" if timeout is None else "OK" if timeout == "0" else "INFO",
            "not visible"
            if timeout is None
            else "0"
            if timeout == "0"
            else f"{timeout} ms: a FATAL timeout during the setter could log its CONTEXT",
        )
    )
    findings.append(_unrecognized_extensions(values, extensions, preload))
    findings.append(
        Finding(
            s,
            "Supavisor (pooler) logging",
            "INFO",
            "cannot be inspected from SQL; requires Supabase confirmation or the live canary",
        )
    )
    return findings


def _unrecognized_extensions(
    values: Mapping[str, str], extensions: set[str], preload: list[str]
) -> Finding:
    """Review finding M4: anything this tool cannot assess makes the SCRAM assessment UNKNOWN.

    An installed extension or preloaded library is accepted only if it is evaluated above
    (pgaudit, pg_stat_statements, auto_explain) or known not to log statement text or parameters.
    If the preload settings are not visible, unseen preloaded libraries cannot be ruled out.
    """
    s = "scram-logging"
    known = EVALUATED_LOGGING_EXTENSIONS | KNOWN_NON_LOGGING_EXTENSIONS
    unrecognized = sorted({name for name in (*extensions, *preload) if name} - known)
    hidden = [name for name in PRELOAD_SETTINGS if name not in values]
    if unrecognized:
        return Finding(
            s,
            "unrecognized extensions / preloaded libraries",
            "UNKNOWN",
            f"not assessed for statement or parameter logging: {', '.join(unrecognized)}",
        )
    if hidden:
        return Finding(
            s,
            "unrecognized extensions / preloaded libraries",
            "UNKNOWN",
            f"{', '.join(hidden)} not visible: preloaded libraries cannot be ruled out",
        )
    return Finding(
        s, "unrecognized extensions / preloaded libraries", "OK", "none installed or preloaded"
    )


def _preconditions(values: Mapping[str, str]) -> list[Finding]:
    s = "bootstrap-preconditions"
    v = values.get
    self_grant = v("createrole_self_grant")
    encryption = v("password_encryption")
    return [
        Finding(
            s,
            "createrole_self_grant is empty",
            "UNKNOWN" if self_grant is None else "OK" if self_grant == "" else "ATTENTION",
            "not visible"
            if self_grant is None
            else f"={self_grant!r}: postgres would gain these options on created roles"
            if self_grant
            else "",
        ),
        Finding(
            s,
            "password_encryption is scram-sha-256",
            "UNKNOWN"
            if encryption is None
            else "OK"
            if encryption == "scram-sha-256"
            else "ATTENTION",
            f"={encryption}",
        ),
        Finding(
            s,
            "check_function_bodies",
            "INFO",
            f"={v('check_function_bodies')} (on: the setter body is validated at CREATE FUNCTION)",
        ),
    ]


def _connection_limits(values: Mapping[str, str]) -> list[Finding]:
    return [
        Finding(
            "connections", name, "INFO", f"={values[name]}" if name in values else "not visible"
        )
        for name in ("max_connections", "superuser_reserved_connections", "reserved_connections")
    ]


def _overrides(rows: QueryResult) -> list[Finding]:
    s = "overrides"
    if isinstance(rows, Unavailable):
        return [_unavailable(s, "pg_db_role_setting", rows)]
    if not rows:
        return [Finding(s, "per-role / per-database settings", "OK", "none apply to this session")]
    findings = []
    for row in rows:
        scope = f"{row['database_scope']} / {row['role_scope']}"
        for item in row["setconfig"] or ():
            name, _, value = str(item).partition("=")
            shown = value if name in VALUE_ALLOWLIST else "value withheld"
            findings.append(Finding(s, f"{name} ({scope})", "INFO", shown))
    return findings


def evaluate_settings(
    settings_rows: QueryResult, override_rows: QueryResult, extension_rows: QueryResult
) -> list[Finding]:
    if isinstance(settings_rows, Unavailable):
        return [
            _unavailable("settings", "pg_settings", settings_rows),
            Finding("scram-logging", "overall", "UNKNOWN", "BLOCKED: settings not readable"),
        ]
    values = {str(r["name"]): str(r["setting"]) for r in settings_rows}
    if isinstance(extension_rows, Unavailable):
        extensions: set[str] = set()
        ext_findings = [_unavailable("extensions", "pg_extension", extension_rows)]
    else:
        extensions = {str(r["name"]) for r in extension_rows}
        ext_findings = [
            Finding("extensions", str(r["name"]), "INFO", f"version {r['version']}")
            for r in extension_rows
        ]
    channels = _scram_channels(values, extensions)
    exposing = sum(1 for f in channels if f.status == "ATTENTION")
    unknown = sum(1 for f in channels if f.status == "UNKNOWN")
    summary_status: Status = "ATTENTION" if exposing else "UNKNOWN" if unknown else "INFO"
    summary = Finding(
        "scram-logging",
        "overall",
        summary_status,
        f"BLOCKED: {exposing} exposing and {unknown} unknown channel(s) found by inspection; "
        "Supavisor is not inspectable; a separately authorized live canary is still required",
    )
    return [
        *_settings_listing(settings_rows),
        *ext_findings,
        *_overrides(override_rows),
        *channels,
        summary,
        *_preconditions(values),
        *_connection_limits(values),
    ]


# ---------------------------------------------------------------- the connecting role


def evaluate_roles(
    *,
    attributes: QueryResult,
    privileges: QueryResult,
    memberships: QueryResult,
    visibility: QueryResult,
    existing_roles: QueryResult,
    existing_schemas: QueryResult,
    connections: QueryResult,
    hop_tls: QueryResult,
) -> list[Finding]:
    s = "role"
    findings: list[Finding] = []

    if isinstance(attributes, Unavailable):
        findings.append(_unavailable(s, "attributes", attributes))
    elif not attributes:
        findings.append(Finding(s, "attributes", "UNKNOWN", "current role not found"))
    else:
        a = attributes[0]
        findings.append(
            Finding(
                s,
                "CREATEROLE (needed to create the Nexoro roles)",
                "OK" if a["rolcreaterole"] else "ATTENTION",
            )
        )
        for attr in ("rolsuper", "rolinherit", "rolcreatedb", "rolcanlogin", "rolreplication"):
            findings.append(Finding(s, attr, "INFO", str(bool(a[attr]))))
        findings.append(Finding(s, "rolbypassrls", "INFO", str(bool(a["rolbypassrls"]))))
        findings.append(Finding(s, "rolconnlimit", "INFO", str(a["rolconnlimit"])))

    if isinstance(privileges, Unavailable):
        findings.append(_unavailable(s, "database privileges", privileges))
    elif not privileges:
        findings.append(Finding(s, "database privileges", "UNKNOWN", "no result row"))
    else:
        p = privileges[0]
        findings.append(
            Finding(
                s,
                "CREATE on database (needed for CREATE SCHEMA)",
                "OK" if p["can_create"] else "ATTENTION",
            )
        )
        findings.append(
            Finding(
                s,
                "TEMPORARY on database (needed for the pg_temp setter)",
                "OK" if p["can_temp"] else "ATTENTION",
            )
        )
        findings.append(Finding(s, "CONNECT on database", "INFO", str(bool(p["can_connect"]))))

    if isinstance(memberships, Unavailable):
        findings.append(_unavailable(s, "memberships", memberships))
    elif not memberships:
        findings.append(Finding(s, "memberships", "INFO", "member of no role"))
    else:
        for m in memberships:
            findings.append(
                Finding(
                    s,
                    f"member of {m['granted_role']}",
                    "INFO",
                    f"admin={bool(m['admin_option'])}, inherit={bool(m['inherit_option'])}, "
                    f"set={bool(m['set_option'])}",
                )
            )

    if isinstance(visibility, Unavailable):
        findings.append(_unavailable(s, "pg_read_all_settings", visibility))
    elif not visibility:
        findings.append(Finding(s, "pg_read_all_settings", "UNKNOWN", "no result row"))
    else:
        findings.append(
            Finding(
                s,
                "can read all settings (pg_read_all_settings)",
                "INFO",
                str(bool(visibility[0]["read_all_settings"])),
            )
        )

    b = "bootstrap-preconditions"
    if isinstance(existing_roles, Unavailable):
        findings.append(_unavailable(b, "existing roles", existing_roles))
    else:
        present = {str(r["rolname"]) for r in existing_roles}
        nexoro = sorted(present & set(ALL_NEXORO_ROLES))
        missing = sorted(set(SUPABASE_API_ROLES) - present)
        findings.append(
            Finding(
                b,
                "no Nexoro role exists yet",
                "ATTENTION" if nexoro else "OK",
                ", ".join(nexoro),
            )
        )
        findings.append(
            Finding(
                b,
                "Supabase API roles exist",
                "ATTENTION" if missing else "OK",
                f"missing: {', '.join(missing)}" if missing else ", ".join(SUPABASE_API_ROLES),
            )
        )
    if isinstance(existing_schemas, Unavailable):
        findings.append(_unavailable(b, "existing schemas", existing_schemas))
    else:
        schemas = sorted(str(r["nspname"]) for r in existing_schemas)
        bad = sorted(set(schemas) & set(ALL_NEXORO_SCHEMAS))
        findings.append(
            Finding(b, "no Nexoro schema exists yet", "ATTENTION" if bad else "OK", ", ".join(bad))
        )

    c = "connections"
    if isinstance(connections, Unavailable):
        findings.append(_unavailable(c, "current connections", connections))
    elif not connections:
        findings.append(Finding(c, "current connections", "UNKNOWN", "no result row"))
    else:
        row = connections[0]
        findings.append(
            Finding(
                c,
                "current client backends",
                "INFO",
                f"{row['client_backends']} total, {row['current_role_backends']} as current role",
            )
        )
    if isinstance(hop_tls, Unavailable):
        findings.append(_unavailable(c, "pooler-to-database hop TLS", hop_tls))
    elif not hop_tls:
        findings.append(Finding(c, "pooler-to-database hop TLS", "UNKNOWN", "no pg_stat_ssl row"))
    else:
        hop = hop_tls[0]
        findings.append(
            Finding(
                c,
                "pooler-to-database hop TLS",
                "INFO",
                f"ssl={bool(hop['ssl'])}, version={hop['version']} (Supabase-internal hop)",
            )
        )
    return findings


# ---------------------------------------------------------------- pg_shdepend baseline


def evaluate_dependencies(rows: QueryResult, current_user: str) -> list[Finding]:
    s = "dependencies"
    if isinstance(rows, Unavailable):
        return [_unavailable(s, "pg_shdepend", rows)]
    nexoro = [r for r in rows if r["role_name"] in ALL_NEXORO_ROLES]
    findings = [
        Finding(
            s,
            "no Nexoro role has shared dependencies",
            "ATTENTION" if nexoro else "OK",
            ", ".join(sorted({str(r["role_name"]) for r in nexoro})),
        )
    ]
    mine = [r for r in rows if r["role_name"] == current_user]
    if not mine:
        findings.append(Finding(s, f"baseline for {current_user}", "INFO", "no entries"))
    for r in mine:
        label = DEPTYPE_LABELS.get(str(r["deptype"]), f"deptype {r['deptype']}")
        findings.append(
            Finding(
                s,
                f"baseline {current_user}: {r['scope']} {r['catalog_name']} {label}",
                "INFO",
                f"{r['entries']} entr{'y' if r['entries'] == 1 else 'ies'}",
            )
        )
    return findings


# ---------------------------------------------------------------- event triggers / rls_auto_enable
# Stage 1.2 finding M-3. Fail closed: an unknown server version, a refused query, a NULL required
# field, an unexpected value or type, or an unreviewed definition is UNKNOWN or ATTENTION, never OK.

EVENT_TRIGGER_SECTION = "event-triggers"
RLS_AUTO_ENABLE_SECTION = "rls_auto_enable"
DDL_HOOKS_SECTION = "ddl-hooks"
HOOK_ROLES_SECTION = "hook-roles"
APPROVAL_RECORDS_SECTION = "approval-records"

_SERVER_VERSION_NUM = re.compile(r"[1-9][0-9]{5}")
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
_UNKNOWN_ROLE_PREFIX = "unknown (OID="  # what pg_get_userbyid returns for a dropped/invisible role
_IDENTIFIER_WHITESPACE = " \t\n\r\f"
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_TRUSTED_SYSTEM_SCHEMAS = frozenset({"pg_catalog"})
_PG_DEPEND_TYPES = {
    "n": "normal",
    "a": "auto",
    "i": "internal",
    "e": "extension",
    "x": "auto-extension",
    "P": "partition (primary)",
    "S": "partition (secondary)",
}
FINGERPRINT_LIMITS = (
    "the SHA-256 covers only the pg_get_functiondef text of the function itself (signature, "
    "language, attributes, SET clauses, body). It does not cover the functions, tables or "
    "catalogs the body calls (a PL/pgSQL body records no pg_depend entries for them), objects "
    "resolved through search_path at run time, the event-trigger definition, or the server; it "
    "does not prove what the function does when it runs"
)

_TRIGGER_TEXT_FIELDS = (
    "trigger_name",
    "event",
    "enabled",
    "trigger_owner",
    "function_schema",
    "function_name",
    "function_owner",
    "function_language",
    "definition_sha256",
)
_FUNCTION_TEXT_FIELDS = (
    "schema_name",
    "function_name",
    "kind",
    "owner",
    "language",
    "return_type",
    "identity_arguments",
    "definition_sha256",
)
_FUNCTION_FLAG_FIELDS = ("security_definer", "mentions_rls", "reads_ddl_commands", "mentions_grant")
_FUNCTION_KEYWORDS = (
    ("reads_ddl_commands", "pg_event_trigger_ddl_commands()"),
    ("mentions_rls", "ROW LEVEL SECURITY"),
    ("mentions_grant", "GRANT"),
)


def evaluate_bootstrap_preconditions(
    version_num: object,
    existing_roles: QueryResult,
    existing_schemas: QueryResult,
) -> list[Finding]:
    """The same conditions ``bootstrap apply`` refuses on, read without changing anything: the
    server major version the DDL-hook gate reviewed, the Supabase roles bootstrap needs, and no
    Nexoro role or schema yet."""
    s = "bootstrap preconditions"
    major = server_major(version_num)
    findings = [
        Finding(
            s,
            "PostgreSQL major version",
            "OK" if major in ROLE_SEMANTICS_REVIEWED_MAJORS else "ATTENTION",
            f"major={major}; reviewed={sorted(ROLE_SEMANTICS_REVIEWED_MAJORS)}",
        )
    ]
    if isinstance(existing_roles, Unavailable):
        findings.append(_unavailable(s, "roles", existing_roles))
    else:
        present = {str(r.get("rolname")) for r in existing_roles}
        needed = {BOOTSTRAP_ROLE, *SUPABASE_API_ROLES}
        missing, taken = sorted(needed - present), sorted(present & set(ALL_NEXORO_ROLES))
        findings.append(
            Finding(
                s,
                "required Supabase roles exist",
                "OK" if not missing else "ATTENTION",
                f"missing={missing}",
            )
        )
        findings.append(
            Finding(
                s,
                "no Nexoro role exists yet",
                "OK" if not taken else "ATTENTION",
                f"existing={taken}",
            )
        )
    if isinstance(existing_schemas, Unavailable):
        findings.append(_unavailable(s, "schemas", existing_schemas))
    else:
        taken_schemas = sorted(str(r.get("nspname")) for r in existing_schemas)
        findings.append(
            Finding(
                s,
                "no Nexoro schema exists yet",
                "OK" if not taken_schemas else "ATTENTION",
                f"existing={taken_schemas}",
            )
        )
    return findings


def server_major(version_num: object) -> int | None:
    """Major version from ``server_version_num`` (``'170011'`` -> 17); None when not plausible."""
    if isinstance(version_num, bool) or not isinstance(version_num, str | int):
        return None
    text = str(version_num)
    if not _SERVER_VERSION_NUM.fullmatch(text):
        return None
    return int(text) // 10000


def split_identifier_list(raw: str) -> list[str]:
    """Split a GUC identifier list the way PostgreSQL's ``SplitIdentifierString`` does.

    Unquoted names are folded to lower case (ASCII only); double-quoted names keep their case and
    a doubled quote stands for one quote. Raises ``ValueError`` on anything PostgreSQL would not
    accept.
    """
    names: list[str] = []
    i, n = 0, len(raw)
    while True:
        while i < n and raw[i] in _IDENTIFIER_WHITESPACE:
            i += 1
        if i < n and raw[i] == '"':
            parts: list[str] = []
            j = i + 1
            while True:
                k = raw.find('"', j)
                if k == -1:
                    raise ValueError("unterminated quoted identifier")
                if k + 1 < n and raw[k + 1] == '"':
                    parts.append(raw[j : k + 1])
                    j = k + 2
                    continue
                parts.append(raw[j:k])
                i = k + 1
                break
            name = "".join(parts)
        else:
            start = i
            while i < n and raw[i] != "," and raw[i] not in _IDENTIFIER_WHITESPACE:
                i += 1
            if i == start:
                raise ValueError("empty name in list")
            name = raw[start:i].translate(_ASCII_LOWER)
        while i < n and raw[i] in _IDENTIFIER_WHITESPACE:
            i += 1
        names.append(name)
        if i == n:
            return names
        if raw[i] != ",":
            raise ValueError("unexpected character in list")
        i += 1


def parse_search_path(config: object) -> list[str] | None:
    """Schemas named by a function's ``SET search_path`` (``proconfig``); None when it sets none.

    Raises ``ValueError`` for unexpected metadata: a non-list, non-text entries, an entry without
    ``=``, ``search_path`` set more than once, or a value PostgreSQL could not have stored.
    """
    if config is None:
        return None
    if not isinstance(config, list | tuple) or not all(isinstance(e, str) for e in config):
        raise ValueError("unexpected proconfig metadata")
    values: list[str] = []
    for entry in config:
        key, sep, value = entry.partition("=")
        if not sep:
            raise ValueError("proconfig entry without '='")
        if key.strip().lower() == "search_path":
            values.append(value)
    if not values:
        return None
    if len(values) > 1:
        raise ValueError("search_path set more than once")
    # A quoted empty name (SET search_path = '') matches no schema and cannot be created.
    return [name for name in split_identifier_list(values[0]) if name]


def _unknown_role(value: object) -> bool:
    return isinstance(value, str) and value.startswith(_UNKNOWN_ROLE_PREFIX)


def _needs_schema_check(name: str) -> bool:
    return not (
        name in _TRUSTED_SYSTEM_SCHEMAS
        or name in ("pg_temp", "$user")
        or name.startswith("pg_temp_")
    )


def search_path_schemas(config: object) -> list[str]:
    """Schemas whose ownership and CREATE grants must be read to validate ``config``."""
    try:
        path = parse_search_path(config) or []
    except ValueError:
        return []
    return [p for p in path if _needs_schema_check(p)]


def _schema_privileges(result: QueryResult | None) -> dict[str, Row] | Unavailable | None:
    if result is None or isinstance(result, Unavailable):
        return result
    return {str(r.get("schema_name")): r for r in result}


def evaluate_definer_search_path(
    section: str,
    subject: str,
    function_owner: str,
    config: object,
    schema_privileges: QueryResult | None,
) -> Finding:
    """A SECURITY DEFINER function's search_path must not let another role shadow its objects.

    Required: a search_path is set; it names no ``$user`` and no specific ``pg_temp_N``; ``pg_temp``
    is listed explicitly and last (otherwise the temporary schema is searched first for relations);
    every other schema except ``pg_catalog`` exists, is owned by the function owner and grants
    CREATE to nobody else (PUBLIC included).
    """
    name = f"{subject}: SECURITY DEFINER search_path"
    try:
        path = parse_search_path(config)
    except ValueError as exc:
        return Finding(section, name, "UNKNOWN", f"search_path not evaluable: {exc}")
    if path is None:
        return Finding(
            section,
            name,
            "ATTENTION",
            "no search_path set: names resolve through the caller's search_path",
        )
    problems: list[str] = []
    unknown: list[str] = []
    if "$user" in path:
        problems.append("$user resolves to a schema named after the calling role")
    if any(p.startswith("pg_temp_") for p in path):
        problems.append("names a specific temporary schema")
    if path.count("pg_temp") != 1 or path[-1] != "pg_temp":
        problems.append(
            "pg_temp is not listed exactly once and last, so the session's temporary schema is "
            "searched first for tables, views and types"
        )
    schemas = _schema_privileges(schema_privileges)
    for schema in dict.fromkeys(p for p in path if _needs_schema_check(p)):
        if schemas is None or isinstance(schemas, Unavailable):
            unknown.append(f"privileges of schema {schema} not read")
            continue
        row = schemas.get(schema)
        if row is None:
            problems.append(f"schema {schema} does not exist (a role able to create it could)")
            continue
        owner, grantees = row.get("owner"), row.get("create_grantees")
        if (
            not isinstance(owner, str)
            or _unknown_role(owner)
            or not isinstance(grantees, list)
            or not all(isinstance(g, str) and not _unknown_role(g) for g in grantees)
        ):
            unknown.append(f"schema {schema} metadata incomplete or unexpected")
            continue
        if owner != function_owner:
            problems.append(f"schema {schema} is owned by {owner}, not by {function_owner}")
        writers = sorted(set(grantees) - {function_owner})
        if writers:
            problems.append(f"schema {schema} grants CREATE to {', '.join(writers)}")
    shown = ", ".join(path) if path else "(empty)"
    if problems:
        return Finding(section, name, "ATTENTION", f"search_path={shown}: " + "; ".join(problems))
    if unknown:
        return Finding(section, name, "UNKNOWN", f"search_path={shown}: " + "; ".join(unknown))
    return Finding(
        section,
        name,
        "OK",
        f"search_path={shown}: pg_temp last; no other schema writable by a role other than "
        f"{function_owner}",
    )


def _trigger_metadata_problem(row: Row) -> str | None:
    missing = [f for f in (*_TRIGGER_TEXT_FIELDS, "security_definer") if row.get(f) is None]
    if missing:
        return "NULL " + ", ".join(missing) + " (function missing or not visible)"
    if not all(isinstance(row.get(f), str) for f in _TRIGGER_TEXT_FIELDS):
        return "unexpected field types"
    if not isinstance(row.get("security_definer"), bool):
        return "unexpected security_definer type"
    tags, config = row.get("tags"), row.get("function_config")
    if tags is not None and (
        not isinstance(tags, list) or not tags or not all(isinstance(t, str) and t for t in tags)
    ):
        return "empty or unexpected tag filter"
    if config is not None and not isinstance(config, list):
        return "unexpected function_config type"
    if _unknown_role(row["trigger_owner"]) or _unknown_role(row["function_owner"]):
        return "owner role not resolvable"
    if not _SHA256_HEX.fullmatch(str(row["definition_sha256"])):
        return "unexpected definition fingerprint format"
    return None


@dataclass(frozen=True)
class RoleEvidence:
    """Role snapshot rows: S1 roles, S2 membership grants, S6 db owner, S3 capabilities."""

    roles: QueryResult
    edges: QueryResult
    database_owner: QueryResult
    capabilities: QueryResult


@dataclass(frozen=True)
class RoleContext:
    """A verified role graph, or the reason there is none (dependent results are then UNKNOWN)."""

    graph: RoleGraph | None
    capabilities: Mapping[tuple[str, str], Capabilities]
    problem: str | None
    authorities: Mapping[str, Authority] = field(default_factory=dict)

    def observed(self, name: str) -> tuple[ApprovedRole | None, str]:
        if self.graph is None or self.problem is not None:
            return None, self.problem or "role authority not evaluated"
        try:
            return observed_role(self.graph, self.capabilities, name), ""
        except RoleGraphError as exc:
            return None, str(exc)


NO_ROLE_CONTEXT = RoleContext(None, {}, "role authority not evaluated")
_UNTRUSTED_ROLES = (*UNTRUSTED_REQUIRED_ROLES, *UNTRUSTED_OPTIONAL_ROLES)


def evaluate_hook_roles(
    evidence: RoleEvidence | None, server_version_num: object, targets: Sequence[str]
) -> tuple[list[Finding], RoleContext]:
    """Verify the role snapshot against the server; flag untrusted control of hook owners (R1-R6).

    ``targets`` are the function owners and event-trigger owners. Any role-snapshot problem makes
    the context unusable, so every owner-authority, EXECUTE and approval result becomes UNKNOWN.
    """
    s = HOOK_ROLES_SECTION
    major = server_major(server_version_num)
    if major is None or major not in ROLE_SEMANTICS_REVIEWED_MAJORS:
        reason = (
            "server_version_num unavailable or unparseable"
            if major is None
            else f"role-membership semantics of PostgreSQL {major} not reviewed"
        )
        return [Finding(s, "role semantics", "UNKNOWN", reason)], RoleContext(None, {}, reason)
    if evidence is None:
        return [Finding(s, "role snapshot", "UNKNOWN", "not read")], NO_ROLE_CONTEXT
    roles, edges = evidence.roles, evidence.edges
    owner_rows, capability_rows = evidence.database_owner, evidence.capabilities
    if (
        isinstance(roles, Unavailable)
        or isinstance(edges, Unavailable)
        or isinstance(owner_rows, Unavailable)
        or isinstance(capability_rows, Unavailable)
    ):
        refused = [
            _unavailable(s, name, result)
            for name, result in (
                ("pg_roles", roles),
                ("pg_auth_members", edges),
                ("database owner", owner_rows),
                ("role capabilities", capability_rows),
            )
            if isinstance(result, Unavailable)
        ]
        return refused, RoleContext(None, {}, "role snapshot not readable")
    try:
        graph = build_graph(roles, edges, owner_rows)
        capabilities = verified_capabilities(graph, capability_rows, targets)
        everyone = authorities(graph, capabilities)
    except RoleGraphError as exc:
        return (
            [Finding(s, "role snapshot", "UNKNOWN", f"not trustworthy: {exc}")],
            RoleContext(None, {}, str(exc)),
        )
    findings = [
        Finding(
            s,
            "role snapshot",
            "OK",
            f"server role functions agree with the catalog model: {len(graph.attributes)} roles, "
            f"{graph.grant_count} grants, {len(capabilities)} role pairs; "
            f"digest {graph_digest(graph)[:16]}",
        )
    ]
    for name in UNTRUSTED_REQUIRED_ROLES:
        if name not in graph.attributes:
            findings.append(Finding(s, f"untrusted role {name}", "UNKNOWN", "not visible"))
    for name in UNTRUSTED_OPTIONAL_ROLES:
        if name not in graph.attributes:
            findings.append(
                Finding(s, f"untrusted role {name}", "INFO", "absent (expected before bootstrap)")
            )
    present = [r for r in _UNTRUSTED_ROLES if r in graph.attributes]
    supers = [r for r in present if graph.attributes[r].superuser]
    findings.append(
        Finding(
            s,
            "no untrusted role holds SUPERUSER directly",
            "ATTENTION" if supers else "OK",
            ", ".join(supers),
        )
    )
    escalations = [
        line
        for r in present
        if not graph.attributes[r].superuser
        for line in _superuser_paths(r, everyone[r], graph)
    ]
    findings.append(
        Finding(
            s,
            "untrusted escalation to superusers",
            "ATTENTION" if escalations else "OK",
            "; ".join(escalations) if escalations else "no untrusted role can reach a superuser",
        )
    )
    for target in sorted(set(targets)):
        if target in _UNTRUSTED_ROLES:
            findings.append(Finding(s, f"{target}: hook owner", "ATTENTION", "an untrusted role"))
        paths = [
            f"{r} ({kinds})"
            for r in present
            if r != target
            for kinds in (_control_kinds(everyone[r], target),)
            if kinds
        ]
        findings.append(
            Finding(
                s,
                f"{target}: untrusted control",
                "ATTENTION" if paths else "OK",
                ", ".join(paths)
                if paths
                else "no untrusted role can SET ROLE to it, hold its privileges or administer it",
            )
        )
    return findings, RoleContext(graph, capabilities, None, everyone)


def _superuser_paths(role: str, a: Authority, graph: RoleGraph) -> list[str]:
    """H1: what each path from an untrusted role to a superuser actually gives (all ATTENTION)."""
    lines = []
    for superuser in sorted(r for r, attrs in graph.attributes.items() if attrs.superuser):
        if superuser == role:
            continue
        if superuser in a.set_reachable:
            lines.append(f"{role} can SET ROLE to superuser {superuser} (obtains SUPERUSER)")
        elif superuser in a.privileges:
            lines.append(
                f"{role} has the privileges of superuser role {superuser} (its granted object "
                "privileges and ownership rights; the SUPERUSER attribute is never inherited)"
            )
        elif a.session_administered is None or superuser in a.session_administered:
            lines.append(
                f"{role} can grant membership in superuser role {superuser} "
                "(membership administration)"
            )
        elif superuser in a.admin_membership:
            lines.append(
                f"{role} holds ADMIN on superuser role {superuser} only through plain membership "
                "(not directly usable; reported conservatively)"
            )
    return lines


def _control_kinds(a: Authority, target: str) -> str:
    """How a role can act as, use or administer ``target`` ('' when it cannot)."""
    if a.superuser:  # session_administered None here means "every role", not "none"
        return "SUPERUSER: every capability, including administration of every role"
    kinds = []
    if a.via_superuser:
        kinds.append(f"via superuser {', '.join(a.via_superuser)}")
    if target in a.set_reachable:
        kinds.append("SET")
    if target in a.privileges:
        kinds.append("privileges")
    if a.session_administered is not None and target in a.session_administered:
        kinds.append("ADMIN+CREATEROLE (takeover)" if a.createrole else "ADMIN")
    elif target in a.admin_membership:
        kinds.append("ADMIN via membership only")
    return "/".join(kinds)


def _owner_findings(
    section: str, subject: str, ctx: RoleContext, owner_name: str
) -> tuple[list[Finding], ApprovedRole | None]:
    """Direct security attributes (the only ones a SECURITY DEFINER body has) versus inherited."""
    name = f"{subject}: owner authority"
    observed, problem = ctx.observed(owner_name)
    if observed is None or ctx.graph is None:
        return [Finding(section, name, "UNKNOWN", problem)], None
    held = [a for a in SECURITY_ATTRIBUTES if getattr(observed.attributes, a)]
    reach = (
        "all roles (superuser)"
        if observed.inherited_roles is None
        else f"{len(observed.inherited_roles)} inherited role(s)"
    )
    findings = [
        Finding(
            section,
            name,
            "INFO",
            f"{owner_name}: direct attributes {', '.join(held) or 'none'}; {reach}; "
            f"{len(observed.controllers)} controller(s)",
        )
    ]
    specials = []
    for granted in observed.inherited_roles or ():
        attrs = [a for a in SECURITY_ATTRIBUTES if getattr(ctx.graph.attributes[granted], a)]
        if attrs:
            specials.append(f"{granted}: {', '.join(attrs)}")
    if specials:
        findings.append(
            Finding(
                section,
                f"{subject}: inherited special attributes",
                "INFO",
                "held by inherited roles, not conferred on the owner: " + "; ".join(specials),
            )
        )
    return findings, observed


def _function_metadata_problem(row: Row) -> str | None:
    required = (*_FUNCTION_TEXT_FIELDS, *_FUNCTION_FLAG_FIELDS, "definition_bytes")
    missing = [
        f
        for f in (*required, "execute_grantees", "execute_grantable", "acl_is_default")
        if row.get(f) is None
    ]
    if missing:
        return "NULL " + ", ".join(missing)
    if not all(isinstance(row.get(f), str) for f in _FUNCTION_TEXT_FIELDS):
        return "unexpected field types"
    if not all(isinstance(row.get(f), bool) for f in (*_FUNCTION_FLAG_FIELDS, "acl_is_default")):
        return "unexpected flag types"
    size = row.get("definition_bytes")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        return "unexpected definition size"
    grantees, grantable = row.get("execute_grantees"), row.get("execute_grantable")
    if (
        not isinstance(grantees, list)
        or not all(isinstance(g, str) for g in grantees)
        or len(set(grantees)) != len(grantees)
        or not isinstance(grantable, list)
        or not set(grantable) <= set(grantees)
    ):
        return "unexpected EXECUTE grantees"
    if _unknown_role(row["owner"]) or any(_unknown_role(g) for g in grantees):
        return "role not resolvable"
    config = row.get("function_config")
    if config is not None and not isinstance(config, list):
        return "unexpected function_config type"
    if not _SHA256_HEX.fullmatch(str(row["definition_sha256"])):
        return "unexpected definition fingerprint format"
    return None


def _execute_acl(row: Row) -> tuple[tuple[str, bool], ...]:
    grantable = set(row["execute_grantable"])
    return tuple(sorted((g, g in grantable) for g in row["execute_grantees"]))


def _executor_finding(
    section: str,
    subject: str,
    row: Row,
    executors: QueryResult | None,
    ctx: RoleContext,
) -> tuple[Finding, tuple[str, ...] | None]:
    """Effective EXECUTE: direct, PUBLIC, inherited, and SET ROLE to a grantee (R3, D1)."""
    name = f"{subject}: EXECUTE"
    definer = bool(row["security_definer"])
    public = PUBLIC_GRANTEE in row["execute_grantees"]
    problem: str | None = None
    found: tuple[str, ...] = ()
    if executors is None:
        problem = "effective EXECUTE not read"
    elif isinstance(executors, Unavailable):
        problem = f"query not permitted (sqlstate={executors.sqlstate})"
    elif ctx.graph is None or ctx.problem is not None:
        problem = ctx.problem or "role authority not evaluated"
    else:
        try:
            facts = verified_executors(
                ctx.graph, executors, list(row["execute_grantees"]), str(row["identity_arguments"])
            )
            found = effective_executors(facts, ctx.authorities)
        except (RoleGraphError, KeyError) as exc:
            problem = str(exc) if isinstance(exc, RoleGraphError) else "role authority incomplete"
    untrusted = (["PUBLIC"] if public else []) + sorted(set(found) & set(_UNTRUSTED_ROLES))
    if definer and untrusted:  # D1: unconditional, whatever the approval says
        return Finding(
            section, name, "ATTENTION", f"SECURITY DEFINER executable by {', '.join(untrusted)}"
        ), (None if problem else found)
    if problem is not None:
        return Finding(section, name, "UNKNOWN", problem), None
    if definer:
        return Finding(section, name, "OK", "no untrusted role can execute it"), found
    return Finding(section, name, "INFO", f"{len(found)} role(s) can execute it"), found


def observed_function(
    row: Row,
    executors: QueryResult | None,
    ctx: RoleContext,
    record: ApprovalRecord,
) -> ApprovedFunction | str:
    """The function exactly as observed, in the shape an approval must repeat; else the reason.

    Used only to print DRAFT records for a human reviewer (``app.db.hook_records``). It is built
    from the same fields ``_function_approval_finding`` compares, so a draft can never claim
    something the approval check would not see. It is never fed back as an approval.
    """
    problem = _function_metadata_problem(row)
    if problem is not None:
        return f"incomplete catalog metadata: {problem}"
    if row["kind"] != "f":
        return f"not a plain function (prokind {row['kind']})"
    owner, why = ctx.observed(str(row["owner"]))
    if owner is None:
        return f"owner authority not established: {why}"
    definer = bool(row["security_definer"])
    _, found = _executor_finding("", "", row, executors, ctx)
    if definer and found is None:
        return "effective EXECUTE not established"
    return ApprovedFunction(
        schema=str(row["schema_name"]),
        name=str(row["function_name"]),
        identity_arguments=str(row["identity_arguments"]),
        kind=str(row["kind"]),
        return_type=str(row["return_type"]),
        language=str(row["language"]),
        security_definer=definer,
        owner=owner,
        acl_is_default=bool(row["acl_is_default"]),
        execute_acl=_execute_acl(row),
        effective_executors=found if definer else None,
        definition_sha256=str(row["definition_sha256"]),
        record=record,
    )


def observed_trigger(
    row: Row,
    details: QueryResult | None,
    function: ApprovedFunction,
    ctx: RoleContext,
    record: ApprovalRecord,
) -> ApprovedTrigger | str:
    """The event trigger exactly as observed (for DRAFT records only); else the reason."""
    problem = _trigger_metadata_problem(row)
    if problem is not None:
        return f"incomplete catalog metadata: {problem}"
    identity = _function_identity_finding("", row, details)
    if identity is None or identity.status != "OK":
        return "trigger function not confirmed by the by-name lookup"
    owner, why = ctx.observed(str(row["trigger_owner"]))
    if owner is None:
        return f"trigger owner authority not established: {why}"
    raw_tags = row.get("tags")
    return ApprovedTrigger(
        name=str(row["trigger_name"]),
        event=str(row["event"]),
        enabled=str(row["enabled"]),
        tags=tuple(sorted(raw_tags)) if isinstance(raw_tags, list) else None,
        owner=owner,
        function=function,
        record=record,
    )


def _function_approval_finding(
    section: str,
    subject: str,
    row: Row,
    owner: ApprovedRole | None,
    executors: tuple[str, ...] | None,
    approved: ApprovedFunction | None,
) -> Finding:
    name = f"{subject}: approval"
    if approved is None:
        return Finding(
            section,
            name,
            "UNKNOWN",
            f"not yet reviewed: no approval; observed sha256={row['definition_sha256']} must be "
            "compared with the definition read by a human (procedure in DECISIONS.md)",
        )
    if owner is None or executors is None:
        return Finding(
            section, name, "UNKNOWN", "not evaluable: owner authority or EXECUTE unknown"
        )
    definer = bool(row["security_definer"])
    observed: dict[str, object] = {
        "schema": row["schema_name"],
        "name": row["function_name"],
        "identity_arguments": row["identity_arguments"],
        "kind": row["kind"],
        "return_type": row["return_type"],
        "language": row["language"],
        "security_definer": definer,
        "owner": owner,
        "acl_is_default": row["acl_is_default"],
        "execute_acl": _execute_acl(row),
        "effective_executors": executors if definer else None,
        "definition_sha256": row["definition_sha256"],
    }
    differing = [f for f, value in observed.items() if value != getattr(approved, f)]
    if differing:
        return Finding(section, name, "ATTENTION", "differs from approval: " + ", ".join(differing))
    return Finding(
        section,
        name,
        "OK",
        "matches the reviewed approval (definition text, owner authority, EXECUTE; behaviour and "
        "callees not proven)",
    )


def _invoker_search_path_finding(
    section: str,
    subject: str,
    config: object,
    schema_privileges: QueryResult | None,
    pinned_search_path: str | None,
) -> Finding:
    """M2: an invoker hook runs as the bootstrap role with whatever search_path applies.

    A function-level ``SET search_path`` overrides the session value while the function runs (for
    invoker and definer functions alike) and is checked with the definer rule, the trusted owner
    being the bootstrap role. Without one, names resolve through the bootstrap session's
    search_path, which is safe only when the bootstrap pins it; otherwise ATTENTION.
    """
    name = f"{subject}: invoker search_path"
    try:
        path = parse_search_path(config)
    except ValueError as exc:
        return Finding(section, name, "UNKNOWN", f"search_path not evaluable: {exc}")
    if path is not None:
        checked = evaluate_definer_search_path(
            section, subject, BOOTSTRAP_ROLE, config, schema_privileges
        )
        return Finding(section, name, checked.status, f"function SET clause: {checked.detail}")
    if pinned_search_path is None:
        return Finding(
            section,
            name,
            "ATTENTION",
            "no function-level search_path: it would run with the bootstrap session's "
            "search_path, which is not pinned (M2)",
        )
    checked = evaluate_definer_search_path(
        section, subject, BOOTSTRAP_ROLE, [f"search_path={pinned_search_path}"], schema_privileges
    )
    return Finding(section, name, checked.status, f"bootstrap-pinned search_path: {checked.detail}")


def _function_identity_finding(label: str, row: Row, details: QueryResult | None) -> Finding | None:
    """L2: the trigger's function (by OID) must be the function found by name."""
    if details is None or isinstance(details, Unavailable) or len(details) != 1:
        return None
    found = details[0]
    if _function_metadata_problem(found) is not None:
        return None
    pairs = {
        "owner": (row["function_owner"], found["owner"]),
        "security_definer": (row["security_definer"], found["security_definer"]),
        "language": (row["function_language"], found["language"]),
        "definition_sha256": (row["definition_sha256"], found["definition_sha256"]),
        "identity_arguments": ("", found["identity_arguments"]),
        "return_type": ("event_trigger", found["return_type"]),
    }
    differing = [field for field, (expected, seen) in pairs.items() if expected != seen]
    if differing:
        return Finding(
            EVENT_TRIGGER_SECTION,
            f"{label}: function identity",
            "UNKNOWN",
            "trigger function differs from the by-name lookup: " + ", ".join(differing),
        )
    return Finding(
        EVENT_TRIGGER_SECTION,
        f"{label}: function identity",
        "OK",
        "trigger function matches the by-name lookup",
    )


def _function_findings(
    section: str,
    subject: str,
    details: QueryResult | None,
    executors: QueryResult | None,
    ctx: RoleContext,
    schema_privileges: QueryResult | None,
    approved: ApprovedFunction | None,
    pinned_search_path: str | None = BOOTSTRAP_PINNED_SEARCH_PATH,
) -> list[Finding]:
    """Identity, fingerprint, search_path, owner authority, EXECUTE and approval."""
    if details is None:
        return [Finding(section, subject, "UNKNOWN", "function details not read")]
    if isinstance(details, Unavailable):
        return [_unavailable(section, subject, details)]
    if not details:
        return [Finding(section, subject, "ATTENTION", "not found")]
    if len(details) > 1:
        return [
            Finding(section, subject, "UNKNOWN", f"{len(details)} overloads; the hook is ambiguous")
        ]
    row = details[0]
    problem = _function_metadata_problem(row)
    if problem is not None:
        return [Finding(section, subject, "UNKNOWN", f"incomplete catalog metadata: {problem}")]
    if row["kind"] != "f":
        return [
            Finding(section, subject, "UNKNOWN", f"not a plain function (prokind {row['kind']})")
        ]
    definer = bool(row["security_definer"])
    owner, language = str(row["owner"]), str(row["language"])
    findings = [
        Finding(
            section,
            subject,
            "INFO",
            f"owner {owner}, {language}, returns {row['return_type']}, arguments "
            f"({row['identity_arguments']}), "
            f"{'SECURITY DEFINER' if definer else 'SECURITY INVOKER'}, "
            f"definition {row['definition_bytes']} bytes",
        )
    ]
    if language not in FINGERPRINT_LANGUAGES:
        findings.append(
            Finding(
                section,
                f"{subject}: fingerprint",
                "UNKNOWN",
                f"not meaningful for language {language}: it names compiled code",
            )
        )
    if definer:
        findings.append(
            evaluate_definer_search_path(
                section, subject, owner, row.get("function_config"), schema_privileges
            )
        )
    else:
        findings.append(
            Finding(
                section,
                f"{subject}: privileges",
                "INFO",
                "SECURITY INVOKER: runs with the privileges of the role executing the DDL",
            )
        )
        findings.append(
            _invoker_search_path_finding(
                section, subject, row.get("function_config"), schema_privileges, pinned_search_path
            )
        )
    owner_findings, observed_owner = _owner_findings(section, subject, ctx, owner)
    findings += owner_findings
    executor_finding, found = _executor_finding(section, subject, row, executors, ctx)
    findings.append(executor_finding)
    findings.append(
        _function_approval_finding(section, subject, row, observed_owner, found, approved)
    )
    return findings


def _trigger_approval_finding(
    label: str,
    row: Row,
    tags: tuple[str, ...] | None,
    owner: ApprovedRole | None,
    approved: Sequence[ApprovedTrigger],
) -> tuple[Finding, ApprovedTrigger | None]:
    s, name = EVENT_TRIGGER_SECTION, f"{label}: approval"
    if not approved:
        return Finding(
            s,
            name,
            "UNKNOWN",
            "not yet reviewed: no event trigger is approved; definition sha256="
            f"{row['definition_sha256']} must be compared with the definition read by a human",
        ), None
    match = next((a for a in approved if a.name == row["trigger_name"]), None)
    if match is None:
        return Finding(s, name, "ATTENTION", "not in the approved list"), None
    if owner is None:
        return Finding(s, name, "UNKNOWN", "not evaluable: trigger owner authority unknown"), match
    observed: dict[str, object] = {
        "event": row["event"],
        "enabled": row["enabled"],
        "tags": tags,
        "owner": owner,
        "function": (row["function_schema"], row["function_name"]),
    }
    expected: dict[str, object] = {
        "event": match.event,
        "enabled": match.enabled,
        "tags": tuple(sorted(match.tags)) if match.tags is not None else None,
        "owner": match.owner,
        "function": (match.function.schema, match.function.name),
    }
    differing = [f for f in observed if observed[f] != expected[f]]
    if differing:
        return Finding(
            s, name, "ATTENTION", "differs from approval: " + ", ".join(differing)
        ), match
    return Finding(
        s, name, "OK", "matches the reviewed approval (its function is assessed separately)"
    ), match


def _trigger_findings(
    row: Row,
    major: int,
    schema_privileges: QueryResult | None,
    function_details: Mapping[tuple[str, str], QueryResult],
    executors: Mapping[tuple[str, str], QueryResult],
    ctx: RoleContext,
    approved: Sequence[ApprovedTrigger],
    facts_established: bool,
    pinned_search_path: str | None = BOOTSTRAP_PINNED_SEARCH_PATH,
) -> list[Finding]:
    s = EVENT_TRIGGER_SECTION
    raw_name = row.get("trigger_name")
    label = f"trigger {raw_name}" if isinstance(raw_name, str) and raw_name else "trigger ?"
    problem = _trigger_metadata_problem(row)
    if problem is not None:
        return [Finding(s, label, "UNKNOWN", f"incomplete catalog metadata: {problem}")]
    event, enabled = str(row["event"]), str(row["enabled"])
    raw_tags = row.get("tags")
    tags = tuple(sorted(raw_tags)) if isinstance(raw_tags, list) else None
    findings: list[Finding] = []
    if event not in EVENT_TYPES_BY_MAJOR[major]:
        findings.append(
            Finding(s, f"{label}: event", "ATTENTION", f"event not known for PostgreSQL {major}")
        )
    if enabled not in ENABLED_STATES:
        findings.append(Finding(s, f"{label}: enabled", "ATTENTION", "unexpected enabled state"))
    if findings:
        return findings
    firing = enabled != "D"
    caveat = "" if facts_established else " (PostgreSQL core semantics; Supabase unverified)"
    findings.append(
        Finding(
            s,
            label,
            "INFO",
            f"{event}, {ENABLED_STATES[enabled]}, tags={', '.join(tags) if tags else 'all'}; "
            f"function {row['function_schema']}.{row['function_name']}; "
            f"trigger owner {row['trigger_owner']}",
        )
    )
    if event == "login":
        findings.append(
            Finding(
                s,
                f"{label}: login trigger",
                "ATTENTION" if firing else "INFO",
                "runs on every new connection, including bootstrap and inspection sessions"
                + ("" if firing else " (currently disabled)"),
            )
        )
    elif event in DDL_EVENTS:
        ours = (
            BOOTSTRAP_TAGS_BY_MAJOR[major]
            | TEARDOWN_TAGS_BY_MAJOR[major]
            | MIGRATION_TAGS_BY_MAJOR[major]
        )
        candidates = ours & DROP_TAGS if event == DROP_EVENT else ours
        hits = sorted(candidates if tags is None else candidates & set(tags))
        findings.append(
            Finding(
                s,
                f"{label}: bootstrap/teardown DDL",
                "INFO",
                (f"fires for {', '.join(hits)}" if hits else "fires for none of them")
                + ("" if firing else " (currently disabled)")
                + caveat,
            )
        )
    else:
        findings.append(
            Finding(
                s, f"{label}: bootstrap/teardown DDL", "INFO", f"{event}: not fired by them{caveat}"
            )
        )
    owner_findings, observed_owner = _owner_findings(s, label, ctx, str(row["trigger_owner"]))
    findings += owner_findings
    approval, match = _trigger_approval_finding(label, row, tags, observed_owner, approved)
    findings.append(approval)
    key = (str(row["function_schema"]), str(row["function_name"]))
    identity = _function_identity_finding(label, row, function_details.get(key))
    if identity is not None:
        findings.append(identity)
    findings += _function_findings(
        s,
        f"{label} function {key[0]}.{key[1]}",
        function_details.get(key),
        executors.get(key),
        ctx,
        schema_privileges,
        match.function if match is not None else None,
        pinned_search_path,
    )
    return findings


def evaluate_event_triggers(
    rows: QueryResult,
    server_version_num: object,
    schema_privileges: QueryResult | None,
    function_details: Mapping[tuple[str, str], QueryResult] | None = None,
    executors: Mapping[tuple[str, str], QueryResult] | None = None,
    roles: RoleContext = NO_ROLE_CONTEXT,
    validated: ValidatedPolicy = NOT_CONFIGURED,
    pinned_search_path: str | None = BOOTSTRAP_PINNED_SEARCH_PATH,
) -> list[Finding]:
    """Every event trigger: completeness, firing scope, owner authority, function, approval.

    Approvals and the R7 facts come only from ``validated`` (``approval_records.validated_policy``);
    the default is "nothing configured", so omitting it can never grant approval (N2).
    """
    s = EVENT_TRIGGER_SECTION
    approved, facts = validated.triggers, validated.facts
    major = server_major(server_version_num)
    if major is None:
        return [
            Finding(
                s,
                "server version",
                "UNKNOWN",
                "server_version_num unavailable or unparseable; event triggers not evaluated",
            )
        ]
    if major not in EVENT_TYPES_BY_MAJOR or major not in BOOTSTRAP_TAGS_BY_MAJOR:
        return [
            Finding(
                s,
                "server version",
                "UNKNOWN",
                f"event-trigger semantics of PostgreSQL {major} not reviewed",
            )
        ]
    findings = [Finding(s, "server version", "OK", f"PostgreSQL {major} semantics reviewed")]
    findings.append(
        Finding(
            s,
            "Supabase event-trigger semantics",
            "UNKNOWN" if facts is None else "INFO",
            "not established (R7): owners, transfer rights, firing for the bootstrap role and "
            "execution role under supautils need evidence beyond read-only inspection"
            if facts is None
            else f"established in DECISIONS.md ({facts.record.decisions_anchor})",
        )
    )
    if isinstance(rows, Unavailable):
        return [*findings, _unavailable(s, "pg_event_trigger", rows)]
    names = [r.get("trigger_name") for r in rows]
    if len(set(names)) != len(names):
        findings.append(Finding(s, "catalog", "UNKNOWN", "duplicate trigger names returned"))
    findings.append(Finding(s, "event triggers", "INFO", f"{len(rows)} found"))
    for row in rows:
        findings += _trigger_findings(
            row,
            major,
            schema_privileges,
            function_details or {},
            executors or {},
            roles,
            approved,
            facts is not None,
            pinned_search_path,
        )
    for missing in sorted({a.name for a in approved} - {str(n) for n in names}):
        optional = any(a.name == missing and a.optional_if_absent for a in approved)
        findings.append(
            Finding(s, f"trigger {missing}", "INFO", "approved as optional; not present")
            if optional
            else Finding(s, f"trigger {missing}", "ATTENTION", "approved but not found")
        )
    return findings


def _attachment_finding(trigger_rows: QueryResult) -> Finding:
    s, name = RLS_AUTO_ENABLE_SECTION, "public.rls_auto_enable: event triggers using it"
    if isinstance(trigger_rows, Unavailable):
        return _unavailable(s, name, trigger_rows)
    if any(
        r.get("function_schema") is None or r.get("function_name") is None for r in trigger_rows
    ):
        return Finding(s, name, "UNKNOWN", "some trigger functions are not visible")
    users = sorted(
        str(r.get("trigger_name"))
        for r in trigger_rows
        if (r.get("function_schema"), r.get("function_name")) == RLS_AUTO_ENABLE
    )
    return Finding(s, name, "INFO", ", ".join(users) if users else "none")


def _dependency_findings(dependencies: QueryResult) -> list[Finding]:
    s, name = RLS_AUTO_ENABLE_SECTION, "public.rls_auto_enable: pg_depend"
    if isinstance(dependencies, Unavailable):
        return [_unavailable(s, name, dependencies)]
    if not dependencies:
        return [Finding(s, name, "INFO", "no dependencies recorded")]
    findings: list[Finding] = []
    for r in dependencies:
        ref, deptype = r.get("referenced_object"), r.get("deptype")
        if not isinstance(ref, str) or not isinstance(deptype, str):
            findings.append(Finding(s, name, "UNKNOWN", "dependency not describable"))
            continue
        label = _PG_DEPEND_TYPES.get(deptype, f"deptype {deptype}")
        findings.append(Finding(s, name, "INFO", f"{ref} ({label})"))
    return findings


def _rls_specific_findings(details: QueryResult | None) -> list[Finding]:
    s, subject = RLS_AUTO_ENABLE_SECTION, "public.rls_auto_enable"
    if details is None or isinstance(details, Unavailable) or len(details) != 1:
        return []
    row = details[0]
    if _function_metadata_problem(row) is not None or row["kind"] != "f":
        return []
    findings = []
    if row["return_type"] not in EXPECTED_RLS_AUTO_ENABLE_RETURN_TYPES:
        findings.append(Finding(s, f"{subject}: return type", "UNKNOWN", "unexpected return type"))
    mentioned = [label for flag, label in _FUNCTION_KEYWORDS if row[flag]]
    findings.append(
        Finding(
            s,
            f"{subject}: body references (keyword scan; not recorded in pg_depend)",
            "INFO",
            ", ".join(mentioned) if mentioned else "none of the scanned keywords",
        )
    )
    return findings


def evaluate_rls_auto_enable(
    details: QueryResult | None,
    dependencies: QueryResult,
    trigger_rows: QueryResult,
    schema_privileges: QueryResult | None,
    *,
    server_version_num: object,
    executors: QueryResult | None = None,
    roles: RoleContext = NO_ROLE_CONTEXT,
    validated: ValidatedPolicy = NOT_CONFIGURED,
    pinned_search_path: str | None = BOOTSTRAP_PINNED_SEARCH_PATH,
) -> list[Finding]:
    """``public.rls_auto_enable``: identity, fingerprint, owner, EXECUTE, approval, deps."""
    s, subject = RLS_AUTO_ENABLE_SECTION, "public.rls_auto_enable"
    limits = Finding(s, "assurance limits", "INFO", FINGERPRINT_LIMITS)
    major = server_major(server_version_num)
    if major is None or major not in ROLE_SEMANTICS_REVIEWED_MAJORS:
        reason = (
            "server_version_num unavailable or unparseable"
            if major is None
            else f"PostgreSQL {major} not reviewed"
        )
        return [Finding(s, "server version", "UNKNOWN", reason), limits]
    users = [t for t in validated.triggers if t.function == validated.function]
    if details == [] and users and all(t.optional_if_absent for t in users):
        findings = [Finding(s, subject, "INFO", "approved as optional; not present")]
    else:
        findings = _function_findings(
            s,
            subject,
            details,
            executors,
            roles,
            schema_privileges,
            validated.function,
            pinned_search_path,
        )
    findings += _rls_specific_findings(details)
    findings.append(_attachment_finding(trigger_rows))
    findings += _dependency_findings(dependencies)
    findings.append(limits)
    return findings


def evaluate_approval_records(validated: ValidatedPolicy) -> list[Finding]:
    """M3: approvals and the R7 facts record count only when backed by valid records."""
    s = APPROVAL_RECORDS_SECTION
    if not validated.configured:
        return [Finding(s, "records", "INFO", "no approval or Supabase facts record configured")]
    if validated.problems:
        return [Finding(s, "records", "UNKNOWN", problem) for problem in validated.problems]
    return [Finding(s, "records", "OK", "every configured approval has a valid record")]


def disposition_finding_name(d: FindingDisposition) -> str:
    return f"trigger {d.trigger} function {d.function_schema}.{d.function_name}: {d.finding_type}"


def apply_dispositions(
    findings: Sequence[Finding], dispositions: Sequence[FindingDisposition]
) -> list[Finding]:
    """Turn an ATTENTION finding into a visible INFO only when a validated record names it exactly.

    Default is BLOCK: a finding stays ATTENTION unless ALL hold: exactly one current finding has the
    record's exact name (trigger, function and type), it is ATTENTION with exactly the recorded
    detail text, and the trigger and function approvals are OK in the SAME result set (so the live
    function hash equals the approved one the record names). A record that accepts nothing is stale
    and becomes an UNKNOWN finding that blocks. ``public.rls_auto_enable`` is never accepted. The
    input is the inspection's own result set, so on the T9 gate it is the apply connection's.
    """
    names = [disposition_finding_name(d) for d in dispositions]
    # Never accepted here, whatever the caller passes: anything but ACCEPTED_RISK, the
    # rls_auto_enable function, a finding type outside the allow-list, and any name that two
    # records claim (both stay unapplied and are reported stale below).
    wanted = {
        name: d
        for name, d in zip(names, dispositions, strict=True)
        if d.disposition == ACCEPTED_RISK
        and (d.function_schema, d.function_name) != RLS_AUTO_ENABLE
        and d.finding_type in ACCEPTABLE_FINDING_TYPES
    }
    contested = {name for name in wanted if names.count(name) > 1}
    in_triggers = [f for f in findings if f.section == EVENT_TRIGGER_SECTION]
    seen: dict[str, int] = {}
    for f in in_triggers:
        seen[f.name] = seen.get(f.name, 0) + 1
    ok_names = {f.name for f in in_triggers if f.status == "OK"}
    consumed: set[str] = set()
    result: list[Finding] = []
    for f in findings:
        d = wanted.get(f.name) if f.section == EVENT_TRIGGER_SECTION else None
        if f.name in contested:
            d = None
        if (
            d is not None
            and f.status == "ATTENTION"
            and seen[f.name] == 1
            and f.detail == d.finding_detail
            and f"trigger {d.trigger}: approval" in ok_names
            and f"trigger {d.trigger} function {d.function_schema}.{d.function_name}: approval"
            in ok_names
        ):
            consumed.add(f.name)
            who = f"reviewed by {d.record.reviewed_by}, approved by {d.record.approved_by}"
            result.append(
                Finding(
                    f.section,
                    f.name,
                    "INFO",
                    f"ACCEPTED_RISK ({d.record.decisions_anchor}; {who}): {f.detail}",
                )
            )
        else:
            result.append(f)
    for name in sorted(set(wanted) - consumed):
        result.append(
            Finding(
                APPROVAL_RECORDS_SECTION,
                f"disposition {name}",
                "UNKNOWN",
                "stale: no matching current ATTENTION finding with this exact text and approved "
                "hook (the hook, its function hash or the finding changed)",
            )
        )
    return result


def ddl_hooks_summary(findings: Sequence[Finding]) -> Finding:
    """BLOCKED unless all three sections are present and every result in them is OK or INFO."""
    sections = (
        EVENT_TRIGGER_SECTION,
        RLS_AUTO_ENABLE_SECTION,
        HOOK_ROLES_SECTION,
        APPROVAL_RECORDS_SECTION,
    )
    relevant = [f for f in findings if f.section in sections]
    attention = sum(1 for f in relevant if f.status == "ATTENTION")
    unknown = sum(1 for f in relevant if f.status == "UNKNOWN")
    complete = {f.section for f in relevant} == set(sections)
    if attention or unknown or not complete:
        return Finding(
            DDL_HOOKS_SECTION,
            "bootstrap DDL hooks",
            "ATTENTION" if attention else "UNKNOWN",
            f"BLOCKED: {attention} attention and {unknown} unknown item(s); bootstrap apply needs "
            "reviewed approvals and a clean re-check",
        )
    return Finding(
        DDL_HOOKS_SECTION,
        "bootstrap DDL hooks",
        "OK",
        "every event trigger, hook function and owner role matches reviewed approvals "
        "(definition text and role authority only; see assurance limits)",
    )


def exit_status(findings: Sequence[Finding]) -> int:
    """0 when nothing needs attention and nothing is unknown, otherwise 1."""
    return 1 if any(f.status in ("ATTENTION", "UNKNOWN") for f in findings) else 0
