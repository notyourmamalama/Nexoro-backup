"""Fixed, read-only SQL for the Stage 1.2b inspection command (``app.db.inspection``).

Rules, enforced by ``tests/test_inspection_sql.py``:

- Every inspection query is a single ``SELECT`` with no ``INTO``, no row locks and no ``;``.
- Every function call is schema-qualified ``pg_catalog.<name>(`` and on ``FUNCTION_ALLOWLIST``: pure
  catalog lookups with no side effects (no ``set_config``, ``nextval``, advisory locks, signals,
  statistics resets, file access, ``txid_current`` / ``pg_current_xact_id`` or ``pg_sleep``).
- Values come only from catalogs/views; parameters are role and schema names, never secrets.
- Only the savepoint statements below are not SELECTs; they never change data.

Setting values are printed only for names on ``VALUE_ALLOWLIST``. Other matching settings are listed
by name with the value withheld: per-database settings can hold secrets (for example older
Supabase projects stored ``app.settings.jwt_secret`` that way).
"""

import re
from typing import Final

SAVEPOINT_SQL: Final = "SAVEPOINT nexoro_inspection"
RELEASE_SQL: Final = "RELEASE SAVEPOINT nexoro_inspection"
ROLLBACK_TO_SQL: Final = "ROLLBACK TO SAVEPOINT nexoro_inspection"
SAVEPOINT_STATEMENTS: Final = (SAVEPOINT_SQL, RELEASE_SQL, ROLLBACK_TO_SQL)

FUNCTION_ALLOWLIST: Final = frozenset(
    {
        "pg_catalog.count",
        "pg_catalog.current_database",
        "pg_catalog.current_setting",
        "pg_catalog.has_database_privilege",
        "pg_catalog.pg_has_role",
        "pg_catalog.pg_backend_pid",
        # Event-trigger / function inspection (M-3): pure catalog reads and string/hash helpers.
        "pg_catalog.pg_get_userbyid",
        "pg_catalog.pg_get_functiondef",
        "pg_catalog.pg_get_function_identity_arguments",
        "pg_catalog.pg_describe_object",
        "pg_catalog.aclexplode",
        "pg_catalog.acldefault",
        "pg_catalog.encode",
        "pg_catalog.sha256",
        "pg_catalog.convert_to",
        "pg_catalog.octet_length",
        "pg_catalog.strpos",
        "pg_catalog.lower",
        # Role-authority snapshot (M-3, R5/R6): effective EXECUTE per role.
        "pg_catalog.has_function_privilege",
    }
)

# Core settings that decide whether the SCRAM verifier could reach a log, plus bootstrap
# preconditions and connection limits.
SETTING_NAMES: Final = (
    "log_statement",
    "log_min_duration_statement",
    "log_min_duration_sample",
    "log_statement_sample_rate",
    "log_transaction_sample_rate",
    "log_duration",
    "log_parameter_max_length",
    "log_parameter_max_length_on_error",
    "log_min_error_statement",
    "log_min_messages",
    "log_error_verbosity",
    "log_destination",
    "logging_collector",
    "debug_print_parse",
    "debug_print_rewritten",
    "debug_print_plan",
    "shared_preload_libraries",
    "session_preload_libraries",
    "local_preload_libraries",
    "createrole_self_grant",
    "password_encryption",
    "scram_iterations",
    "standard_conforming_strings",
    "transaction_timeout",
    "statement_timeout",
    "lock_timeout",
    "idle_in_transaction_session_timeout",
    "check_function_bodies",
    "search_path",
    "max_connections",
    "superuser_reserved_connections",
    "reserved_connections",
    "server_version_num",
)
# Extension setting families: every setting with these prefixes is listed (name always shown).
SETTING_PATTERNS: Final = ("pgaudit.%", "pg_stat_statements.%", "auto_explain.%", "supautils.%")

VALUE_ALLOWLIST: Final = frozenset(
    {
        *SETTING_NAMES,
        "pgaudit.log",
        "pgaudit.log_catalog",
        "pgaudit.log_client",
        "pgaudit.log_level",
        "pgaudit.log_parameter",
        "pgaudit.log_parameter_max_size",
        "pgaudit.log_relation",
        "pgaudit.log_rows",
        "pgaudit.log_statement",
        "pgaudit.log_statement_once",
        "pgaudit.role",
        "pg_stat_statements.max",
        "pg_stat_statements.save",
        "pg_stat_statements.track",
        "pg_stat_statements.track_planning",
        "pg_stat_statements.track_utility",
        "auto_explain.log_analyze",
        "auto_explain.log_min_duration",
        "auto_explain.log_nested_statements",
        "auto_explain.log_parameter_max_length",
        "auto_explain.sample_rate",
        "supautils.reserved_roles",
        "supautils.reserved_memberships",
        "supautils.privileged_role",
    }
)

# ---- session (always the first query of every inspection transaction) ----

Q_SESSION: Final = (
    "SELECT CURRENT_USER AS user_name, SESSION_USER AS session_name, "
    "pg_catalog.current_database() AS database_name, "
    "pg_catalog.current_setting('transaction_read_only') AS read_only, "
    "pg_catalog.current_setting('server_version_num') AS server_version_num, "
    "pg_catalog.current_setting('transaction_isolation') AS isolation"
)

# ---- settings ----

Q_SETTINGS: Final = (
    "SELECT s.name, s.setting, s.source FROM pg_catalog.pg_settings s "
    "WHERE s.name = ANY(%s) OR s.name LIKE ANY(%s) ORDER BY s.name"
)
Q_OVERRIDES: Final = (
    "SELECT CASE WHEN s.setdatabase = 0 THEN 'all databases' ELSE 'this database' END "
    "AS database_scope, CASE WHEN s.setrole = 0 THEN 'all roles' ELSE 'current role' END "
    "AS role_scope, s.setconfig FROM pg_catalog.pg_db_role_setting s "
    "WHERE (s.setdatabase = 0 OR s.setdatabase = (SELECT d.oid FROM pg_catalog.pg_database d "
    "WHERE d.datname = pg_catalog.current_database())) "
    "AND (s.setrole = 0 OR s.setrole = (SELECT r.oid FROM pg_catalog.pg_roles r "
    "WHERE r.rolname = CURRENT_USER)) ORDER BY 1, 2"
)
Q_EXTENSIONS: Final = (
    "SELECT e.extname AS name, e.extversion AS version FROM pg_catalog.pg_extension e "
    "ORDER BY e.extname"
)

# ---- the connecting role (postgres) and bootstrap preconditions ----

Q_ROLE_ATTRIBUTES: Final = (
    "SELECT r.rolsuper, r.rolinherit, r.rolcreaterole, r.rolcreatedb, r.rolcanlogin, "
    "r.rolreplication, r.rolbypassrls, r.rolconnlimit FROM pg_catalog.pg_roles r "
    "WHERE r.rolname = CURRENT_USER"
)
Q_DATABASE_PRIVILEGES: Final = (
    "SELECT pg_catalog.has_database_privilege(pg_catalog.current_database(), 'CREATE') "
    "AS can_create, "
    "pg_catalog.has_database_privilege(pg_catalog.current_database(), 'TEMPORARY') AS can_temp, "
    "pg_catalog.has_database_privilege(pg_catalog.current_database(), 'CONNECT') AS can_connect"
)
Q_MEMBERSHIPS: Final = (
    "SELECT g.rolname AS granted_role, am.admin_option, am.inherit_option, am.set_option "
    "FROM pg_catalog.pg_auth_members am JOIN pg_catalog.pg_roles g ON g.oid = am.roleid "
    "JOIN pg_catalog.pg_roles m ON m.oid = am.member WHERE m.rolname = CURRENT_USER "
    "ORDER BY g.rolname"
)
Q_SETTINGS_VISIBILITY: Final = (
    "SELECT pg_catalog.pg_has_role(CURRENT_USER, 'pg_read_all_settings', 'USAGE') "
    "AS read_all_settings"
)
Q_EXISTING_ROLES: Final = (
    "SELECT r.rolname FROM pg_catalog.pg_roles r WHERE r.rolname = ANY(%s) ORDER BY r.rolname"
)
Q_EXISTING_SCHEMAS: Final = (
    "SELECT n.nspname FROM pg_catalog.pg_namespace n WHERE n.nspname = ANY(%s) ORDER BY n.nspname"
)
Q_CONNECTIONS: Final = (
    "SELECT pg_catalog.count(*) AS client_backends, "
    "pg_catalog.count(*) FILTER (WHERE a.usename = CURRENT_USER) AS current_role_backends "
    "FROM pg_catalog.pg_stat_activity a WHERE a.backend_type = 'client backend'"
)
# Through Supavisor this describes the pooler-to-database hop, not this client's connection.
Q_POOLER_HOP_TLS: Final = (
    "SELECT s.ssl, s.version FROM pg_catalog.pg_stat_ssl s "
    "WHERE s.pid = pg_catalog.pg_backend_pid()"
)

# ---- pg_shdepend baseline (what teardown's allow-list will be compared against) ----

Q_SHDEPEND_BASELINE: Final = (
    "SELECT r.rolname AS role_name, CASE WHEN d.dbid = 0 THEN 'shared' "
    "WHEN d.dbid = (SELECT x.oid FROM pg_catalog.pg_database x "
    "WHERE x.datname = pg_catalog.current_database()) THEN 'this database' "
    "ELSE 'other database' END AS scope, "
    "d.classid::pg_catalog.regclass::pg_catalog.text AS catalog_name, d.deptype, "
    "pg_catalog.count(*) AS entries FROM pg_catalog.pg_shdepend d "
    "JOIN pg_catalog.pg_roles r ON r.oid = d.refobjid "
    "WHERE d.refclassid = 'pg_catalog.pg_authid'::pg_catalog.regclass "
    "AND (r.rolname = ANY(%s) OR r.rolname = CURRENT_USER) "
    "GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4"
)

# ---- event triggers and public.rls_auto_enable (Stage 1.2 finding M-3) ----

# pg_get_functiondef raises for aggregates; passing NULL instead keeps the query from failing.
_FUNCTION_DEFINITION = (
    "pg_catalog.pg_get_functiondef(CASE WHEN p.prokind = 'a' THEN NULL ELSE p.oid END)"
)
# SHA-256 of the full CREATE FUNCTION text (signature, language, attributes, SET clauses, body).
_DEFINITION_SHA256 = (
    "pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to("
    f"{_FUNCTION_DEFINITION}, 'UTF8')), 'hex')"
)

# Every event trigger with its function. LEFT JOINs keep a trigger whose function is missing or not
# visible, so incomplete metadata surfaces as NULLs (UNKNOWN) instead of silently dropping a row.
Q_EVENT_TRIGGERS: Final = (
    "SELECT "  # noqa: S608 - constant fragments only; validated at import
    "e.evtname AS trigger_name, e.evtevent AS event, e.evtenabled AS enabled, "
    "pg_catalog.pg_get_userbyid(e.evtowner) AS trigger_owner, e.evttags AS tags, "
    "n.nspname AS function_schema, p.proname AS function_name, "
    "pg_catalog.pg_get_userbyid(p.proowner) AS function_owner, "
    "p.prosecdef AS security_definer, l.lanname AS function_language, "
    "p.proconfig AS function_config, "
    f"{_DEFINITION_SHA256} AS definition_sha256 "
    "FROM pg_catalog.pg_event_trigger e "
    "LEFT JOIN pg_catalog.pg_proc p ON p.oid = e.evtfoid "
    "LEFT JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "LEFT JOIN pg_catalog.pg_language l ON l.oid = p.prolang "
    "ORDER BY e.evtname"
)
# One function by schema and name (bound parameters). The definition text itself is never
# returned: only its SHA-256, its size and three keyword flags.
Q_FUNCTION_DETAILS: Final = (
    "SELECT "  # noqa: S608 - constant fragments only; validated at import
    "n.nspname AS schema_name, p.proname AS function_name, p.prokind AS kind, "
    "pg_catalog.pg_get_userbyid(p.proowner) AS owner, p.prosecdef AS security_definer, "
    "l.lanname AS language, p.prorettype::pg_catalog.regtype::pg_catalog.text AS return_type, "
    "pg_catalog.pg_get_function_identity_arguments(p.oid) AS identity_arguments, "
    "p.proconfig AS function_config, "
    f"pg_catalog.octet_length({_FUNCTION_DEFINITION}) AS definition_bytes, "
    f"{_DEFINITION_SHA256} AS definition_sha256, "
    f"pg_catalog.strpos(pg_catalog.lower({_FUNCTION_DEFINITION}), 'row level security') > 0 "
    "AS mentions_rls, "
    f"pg_catalog.strpos(pg_catalog.lower({_FUNCTION_DEFINITION}), "
    "'pg_event_trigger_ddl_commands') > 0 AS reads_ddl_commands, "
    f"pg_catalog.strpos(pg_catalog.lower({_FUNCTION_DEFINITION}), 'grant') > 0 AS mentions_grant, "
    "ARRAY(SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' "
    "ELSE pg_catalog.pg_get_userbyid(a.grantee) END "
    "FROM pg_catalog.aclexplode(COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))) a "
    "WHERE a.privilege_type = 'EXECUTE' ORDER BY 1) AS execute_grantees, "
    "ARRAY(SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' "
    "ELSE pg_catalog.pg_get_userbyid(a.grantee) END "
    "FROM pg_catalog.aclexplode(COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))) a "
    "WHERE a.privilege_type = 'EXECUTE' AND a.is_grantable ORDER BY 1) AS execute_grantable, "
    "p.proacl IS NULL AS acl_is_default "
    "FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "JOIN pg_catalog.pg_language l ON l.oid = p.prolang "
    "WHERE n.nspname = %s AND p.proname = %s ORDER BY 1"
)
# Dependencies PostgreSQL records for that function. For PL/pgSQL these are only structural
# (schema, language, types): objects called or referenced inside the body are NOT recorded.
Q_FUNCTION_DEPENDENCIES: Final = (
    "SELECT pg_catalog.pg_describe_object(d.refclassid, d.refobjid, d.refobjsubid) "
    "AS referenced_object, d.deptype FROM pg_catalog.pg_depend d "
    "JOIN pg_catalog.pg_proc p ON p.oid = d.objid "
    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "WHERE d.classid = 'pg_catalog.pg_proc'::pg_catalog.regclass "
    "AND n.nspname = %s AND p.proname = %s ORDER BY 1"
)
# Owner and CREATE grantees of schemas named in SECURITY DEFINER search paths.
Q_SCHEMA_CREATE_PRIVILEGES: Final = (
    "SELECT n.nspname AS schema_name, pg_catalog.pg_get_userbyid(n.nspowner) AS owner, "
    "ARRAY(SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' "
    "ELSE pg_catalog.pg_get_userbyid(a.grantee) END "
    "FROM pg_catalog.aclexplode(COALESCE(n.nspacl, pg_catalog.acldefault('n', n.nspowner))) a "
    "WHERE a.privilege_type = 'CREATE' ORDER BY 1) AS create_grantees "
    "FROM pg_catalog.pg_namespace n WHERE n.nspname = ANY(%s) ORDER BY 1"
)

# ---- role-authority snapshot (M-3, R4-R6; PostgreSQL 16+ membership columns) ----
# The catalog rows (roles, membership grants, database owner) feed a Python model that must agree
# with the server's own role functions (capabilities, executors); any disagreement is UNKNOWN.

# S1: every role with the six security attributes and the membership-related INHERIT default.
Q_ROLE_SNAPSHOT: Final = (
    "SELECT r.rolname AS role_name, r.rolsuper AS superuser, r.rolcreaterole AS createrole, "
    "r.rolcreatedb AS createdb, r.rolreplication AS replication, r.rolbypassrls AS bypassrls, "
    "r.rolcanlogin AS canlogin, r.rolinherit AS inherit "
    "FROM pg_catalog.pg_roles r ORDER BY 1"
)
# S2: every membership grant with its PostgreSQL 16+ options (one row per role, member, grantor).
Q_MEMBERSHIP_EDGES: Final = (
    "SELECT pg_catalog.pg_get_userbyid(m.roleid) AS role_name, "
    "pg_catalog.pg_get_userbyid(m.member) AS member_name, "
    "pg_catalog.pg_get_userbyid(m.grantor) AS grantor_name, "
    "m.inherit_option, m.set_option, m.admin_option "
    "FROM pg_catalog.pg_auth_members m ORDER BY 1, 2, 3"
)
# S6: the current database owner (implicit member of pg_database_owner).
Q_DATABASE_OWNER: Final = (
    "SELECT pg_catalog.pg_get_userbyid(d.datdba) AS owner_name "
    "FROM pg_catalog.pg_database d WHERE d.datname = pg_catalog.current_database()"
)
# S3: the server's answer for EVERY ordered pair of distinct roles (the full matrix), so mixed
# paths through intermediate roles are verified too.
Q_ROLE_CAPABILITIES: Final = (
    "SELECT a.rolname AS from_role, b.rolname AS to_role, "
    "pg_catalog.pg_has_role(a.oid, b.oid, 'MEMBER') AS is_member, "
    "pg_catalog.pg_has_role(a.oid, b.oid, 'USAGE') AS can_inherit, "
    "pg_catalog.pg_has_role(a.oid, b.oid, 'SET') AS can_set, "
    "pg_catalog.pg_has_role(a.oid, b.oid, 'MEMBER WITH ADMIN OPTION') AS can_admin "
    "FROM pg_catalog.pg_roles a CROSS JOIN pg_catalog.pg_roles b "
    "WHERE a.oid <> b.oid ORDER BY 1, 2"
)
# S4: for one function (schema, name), every role's effective EXECUTE and SET path to a grantee.
Q_FUNCTION_EFFECTIVE_EXECUTE: Final = (
    "SELECT pg_catalog.pg_get_function_identity_arguments(p.oid) AS identity_arguments, "
    "r.rolname AS role_name, "
    "pg_catalog.has_function_privilege(r.oid, p.oid, 'EXECUTE') AS inherited_execute, "
    "EXISTS (SELECT 1 FROM pg_catalog.aclexplode(COALESCE(p.proacl, "
    "pg_catalog.acldefault('f', p.proowner))) a WHERE a.privilege_type = 'EXECUTE' "
    "AND a.grantee <> 0 AND pg_catalog.pg_has_role(r.oid, a.grantee, 'SET')) AS set_to_grantee "
    "FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "CROSS JOIN pg_catalog.pg_roles r "
    "WHERE n.nspname = %s AND p.proname = %s AND p.prokind = 'f' ORDER BY 1, 2"
)

INSPECTION_QUERIES: Final = (
    Q_SESSION,
    Q_SETTINGS,
    Q_OVERRIDES,
    Q_EXTENSIONS,
    Q_ROLE_ATTRIBUTES,
    Q_DATABASE_PRIVILEGES,
    Q_MEMBERSHIPS,
    Q_SETTINGS_VISIBILITY,
    Q_EXISTING_ROLES,
    Q_EXISTING_SCHEMAS,
    Q_CONNECTIONS,
    Q_POOLER_HOP_TLS,
    Q_SHDEPEND_BASELINE,
    Q_EVENT_TRIGGERS,
    Q_FUNCTION_DETAILS,
    Q_FUNCTION_DEPENDENCIES,
    Q_SCHEMA_CREATE_PRIVILEGES,
    Q_ROLE_SNAPSHOT,
    Q_MEMBERSHIP_EDGES,
    Q_DATABASE_OWNER,
    Q_ROLE_CAPABILITIES,
    Q_FUNCTION_EFFECTIVE_EXECUTE,
)


# ---------------------------------------------------------------- static safety checker

# SQL words that may precede "(" without being a function call.
_KEYWORDS_BEFORE_PAREN: Final = frozenset(
    {"and", "or", "where", "filter", "in", "any", "on", "as", "not", "exists", "then", "else",
     "when", "from", "join", "select", "by",
     # SQL grammar constructs, not callable functions (cannot be shadowed by search_path):
     "array", "coalesce"}
)  # fmt: skip
_FORBIDDEN_WORDS: Final = frozenset(
    {"insert", "update", "delete", "merge", "create", "alter", "drop", "grant", "revoke",
     "truncate", "copy", "call", "do", "lock", "notify", "listen", "unlisten", "vacuum",
     "analyze", "cluster", "reindex", "refresh", "into", "set", "reset", "discard", "prepare",
     "execute", "deallocate", "comment", "security", "load", "checkpoint", "import"}
)  # fmt: skip
# Constructs that can hide a function name or a statement from a lexical check: quoted identifiers
# ("set_config"), comments (pg_sleep/**/(1), --), dollar quoting ($$...$$, $tag$) and Unicode
# escapes (U&"..."), and backslash escapes (E'\'' is ONE literal in PostgreSQL, so the literal
# stripper below would misread everything after it; a backslash in a plain literal depends on
# standard_conforming_strings). None is needed by the inspection queries, so all are rejected.
_FORBIDDEN_CONSTRUCTS: Final = (
    ('"', "double quote (quoted identifier)"),
    ("--", "line comment"),
    ("/*", "block comment"),
    ("*/", "block comment"),
    ("$", "dollar quoting"),
    ("\\", "backslash (escape string)"),
)
# An escape-string literal: E'...' / e'...' not preceded by an identifier character.
_ESCAPE_STRING = re.compile(r"(?<![A-Za-z0-9_])[Ee]'")


def _strip_literals(sql: str) -> str:
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def query_violations(sql: str) -> list[str]:
    """Reasons ``sql`` is not an allowed read-only inspection query (empty list = allowed)."""
    problems = []
    if not sql.startswith("SELECT "):
        problems.append("not a SELECT")
    if ";" in sql:
        problems.append("contains ';'")
    if "%" in sql.replace("%s", ""):
        problems.append("literal percent sign")
    for token, label in _FORBIDDEN_CONSTRUCTS:
        if token in sql:
            problems.append(label)
    if re.search(r"u&", sql, re.IGNORECASE):
        problems.append("Unicode escape (U&)")
    if _ESCAPE_STRING.search(sql):
        problems.append("escape string literal (E'...')")
    body = _strip_literals(sql)
    words = {w.lower() for w in re.findall(r"[A-Za-z_]+", body)}
    if bad := sorted(words & _FORBIDDEN_WORDS):
        problems.append(f"forbidden words {bad}")
    if re.search(r"\bFOR\s+(UPDATE|SHARE|NO\s+KEY|KEY)\b", body, re.IGNORECASE):
        problems.append("row lock")
    for name in re.findall(r"([A-Za-z_][A-Za-z0-9_.]*)\s*\(", body):
        if name.lower() in _KEYWORDS_BEFORE_PAREN:
            continue
        if name not in FUNCTION_ALLOWLIST:
            problems.append(f"function {name} not allow-listed")
    return problems


def _validate_fixed_queries() -> None:
    """Fail closed at import time if any fixed query violates the safety rules."""
    for sql in INSPECTION_QUERIES:
        if query_violations(sql):
            raise RuntimeError("An inspection query violates the read-only safety rules")


_validate_fixed_queries()
