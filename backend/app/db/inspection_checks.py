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

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.db.inspection_sql import VALUE_ALLOWLIST
from app.db.names import ALL_NEXORO_ROLES, ALL_NEXORO_SCHEMAS, BOOTSTRAP_ROLE, SUPABASE_API_ROLES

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


def exit_status(findings: Sequence[Finding]) -> int:
    """0 when nothing needs attention and nothing is unknown, otherwise 1."""
    return 1 if any(f.status in ("ATTENTION", "UNKNOWN") for f in findings) else 0
