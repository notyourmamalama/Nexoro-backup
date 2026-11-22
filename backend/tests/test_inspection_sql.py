"""Static safety of the Stage 1.2b inspection SQL: read-only SELECTs, allow-listed pure functions.

The checker (``app.db.inspection_sql.query_violations``, also run at import time) is itself tested
against known side-effecting SQL and the bypasses found in review (M2), so a pass is meaningful.
"""

import re

import pytest
from psycopg._queries import PostgresQuery  # psycopg's own query conversion (internal API)
from psycopg.adapt import Transformer

from app.db.inspection_sql import (
    FUNCTION_ALLOWLIST,
    INSPECTION_QUERIES,
    Q_EVENT_TRIGGERS,
    Q_EXISTING_ROLES,
    Q_EXISTING_SCHEMAS,
    Q_FUNCTION_DEPENDENCIES,
    Q_FUNCTION_DETAILS,
    Q_FUNCTION_EFFECTIVE_EXECUTE,
    Q_SCHEMA_CREATE_PRIVILEGES,
    Q_SETTINGS,
    Q_SHDEPEND_BASELINE,
    SAVEPOINT_STATEMENTS,
    SETTING_NAMES,
    SETTING_PATTERNS,
    VALUE_ALLOWLIST,
    query_violations,
)

# Known side-effecting functions; none may ever be allow-listed.
_SIDE_EFFECT_FUNCTIONS = frozenset(
    {"set_config", "nextval", "setval", "pg_advisory_lock", "pg_advisory_xact_lock",
     "pg_try_advisory_lock", "pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf",
     "pg_rotate_logfile", "pg_stat_reset", "pg_stat_statements_reset", "pg_notify", "lo_import",
     "lo_export", "lo_unlink", "dblink", "dblink_exec", "txid_current", "pg_current_xact_id",
     "pg_switch_wal", "pg_create_restore_point", "pg_logical_emit_message", "pg_sleep",
     "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_file_write", "pg_promote",
     "pg_drop_replication_slot", "pg_create_logical_replication_slot",
     "pg_log_backend_memory_contexts"}
)  # fmt: skip


@pytest.mark.parametrize("sql", INSPECTION_QUERIES)
def test_every_inspection_query_is_a_safe_select(sql: str) -> None:
    assert query_violations(sql) == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_catalog.nextval('s')",
        "SELECT nextval ('s')",
        "SELECT pg_catalog.set_config('x', 'y', true)",
        "SELECT set_config('log_statement', 'all', false)",
        "SELECT pg_advisory_lock(1)",
        "SELECT pg_catalog.pg_terminate_backend(1)",
        "SELECT pg_catalog.pg_stat_statements_reset()",
        "SELECT pg_catalog.txid_current()",
        "SELECT 1 INTO t",
        "SELECT * FROM t FOR UPDATE",
        "SELECT * FROM t FOR NO KEY UPDATE",
        "SELECT count(*) FROM t",  # unqualified: could be shadowed by search_path
        "SELECT 1; DROP TABLE t",
        "UPDATE pg_settings SET setting = 'all' WHERE name = 'log_statement'",
        "WITH x AS (DELETE FROM t RETURNING 1) SELECT 1",
        "SELECT 'a%b'",
        # M2 bypasses found in the security review, plus related hiding constructs:
        "SELECT pg_catalog.\"set_config\"('log_statement', 'all', false)",
        'SELECT "pg_advisory_lock"(1)',
        "SELECT pg_catalog.pg_terminate_backend/**/(1)",
        "SELECT pg_catalog.pg_sleep -- x\n(1)",
        "SELECT $$ set_config $$",
        "SELECT $q$x$q$",
        "SELECT U&\"\\0073et_config\"('a', 'b', true)",
        "SELECT u&'x'",
    ],
)
def test_detector_rejects_side_effects_and_unsafe_forms(sql: str) -> None:
    assert query_violations(sql), sql


def test_allow_listed_functions_are_qualified_and_side_effect_free() -> None:
    for name in FUNCTION_ALLOWLIST:
        schema, _, function = name.partition(".")
        assert schema == "pg_catalog"
        assert function not in _SIDE_EFFECT_FUNCTIONS
    assert FUNCTION_ALLOWLIST == {
        "pg_catalog.count",
        "pg_catalog.current_database",
        "pg_catalog.current_setting",
        "pg_catalog.has_database_privilege",
        "pg_catalog.pg_has_role",
        "pg_catalog.pg_backend_pid",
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
        "pg_catalog.has_function_privilege",
    }


def test_only_savepoint_statements_are_not_selects() -> None:
    assert SAVEPOINT_STATEMENTS == (
        "SAVEPOINT nexoro_inspection",
        "RELEASE SAVEPOINT nexoro_inspection",
        "ROLLBACK TO SAVEPOINT nexoro_inspection",
    )


@pytest.mark.parametrize("sql", INSPECTION_QUERIES)
def test_psycopg_accepts_each_query_with_the_parameters_the_runner_uses(sql: str) -> None:
    params: tuple[object, ...] | None = {
        Q_SETTINGS: (list(SETTING_NAMES), list(SETTING_PATTERNS)),
        Q_EXISTING_ROLES: (["nexoro_app"],),
        Q_EXISTING_SCHEMAS: (["nexoro"],),
        Q_SHDEPEND_BASELINE: (["nexoro_app"],),
        Q_FUNCTION_DETAILS: ("public", "rls_auto_enable"),
        Q_FUNCTION_DEPENDENCIES: ("public", "rls_auto_enable"),
        Q_SCHEMA_CREATE_PRIVILEGES: (["public", "extensions"],),
        Q_FUNCTION_EFFECTIVE_EXECUTE: ("public", "rls_auto_enable"),
    }.get(sql)
    query = PostgresQuery(Transformer())
    query.convert(sql, params)
    assert sql.count("%s") == (len(params) if params else 0)
    assert b"%" not in query.query


def test_value_allowlist_contains_no_secret_like_names() -> None:
    for name in VALUE_ALLOWLIST:
        lowered = name.lower()
        for word in ("secret", "jwt", "key", "token", "credential"):
            assert word not in lowered, name
        assert "password" not in lowered or name == "password_encryption"


def test_settings_cover_every_approved_logging_and_audit_channel() -> None:
    required = {
        "log_statement",
        "log_min_duration_statement",
        "log_min_duration_sample",
        "log_statement_sample_rate",
        "log_transaction_sample_rate",
        "log_parameter_max_length",
        "log_parameter_max_length_on_error",
        "log_min_error_statement",
        "log_min_messages",
        "debug_print_parse",
        "shared_preload_libraries",
        "session_preload_libraries",
        "createrole_self_grant",
        "transaction_timeout",
        "max_connections",
    }
    assert required <= set(SETTING_NAMES)
    assert set(SETTING_PATTERNS) == {
        "pgaudit.%",
        "pg_stat_statements.%",
        "auto_explain.%",
        "supautils.%",
    }


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("SELECT pg_catalog.\"set_config\"('a', 'b', true)", "double quote"),
        ('SELECT "pg_advisory_lock"(1)', "double quote"),
        ("SELECT pg_catalog.pg_terminate_backend/**/(1)", "block comment"),
        ("SELECT 1 -- comment", "line comment"),
        ("SELECT $$x$$", "dollar quoting"),
        ("SELECT U&'x'", "Unicode escape"),
    ],
)
def test_each_hiding_construct_is_named_in_the_reasons(sql: str, reason: str) -> None:
    assert any(reason in problem for problem in query_violations(sql))


def test_fixed_queries_are_validated_at_import_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """A query violating the rules makes the module fail to import (fail closed)."""
    import importlib

    import app.db.inspection_sql as module

    monkeypatch.setattr(
        module, "INSPECTION_QUERIES", (*module.INSPECTION_QUERIES, 'SELECT "set_config"(1)')
    )
    with pytest.raises(RuntimeError, match="violates the read-only safety rules"):
        module._validate_fixed_queries()
    monkeypatch.undo()
    importlib.reload(module)  # the real module still imports cleanly


def test_importing_the_module_with_an_unsafe_query_fails_closed() -> None:
    """Behavioural: the module itself runs the validation when imported (not just the helper)."""
    from pathlib import Path

    import app.db.inspection_sql as module

    source = Path(module.__file__).read_text(encoding="utf-8")
    count_line = '    "SELECT pg_catalog.count(*) AS client_backends, "\n'
    unsafe = source.replace(
        count_line,
        '    "SELECT \\"pg_advisory_lock\\"(1), pg_catalog.count(*) AS client_backends, "\n',
    )
    assert unsafe != source
    namespace: dict[str, object] = {"__name__": "inspection_sql_unsafe_copy"}
    with pytest.raises(RuntimeError, match="violates the read-only safety rules"):
        exec(compile(unsafe, "inspection_sql_unsafe_copy", "exec"), namespace)  # noqa: S102
    safe_namespace: dict[str, object] = {"__name__": "inspection_sql_safe_copy"}
    exec(compile(source, "inspection_sql_safe_copy", "exec"), safe_namespace)  # noqa: S102


# ---- L-1: escape-string literals (independent review finding) ----

_BS = chr(92)  # a backslash, built explicitly so no tooling can alter it


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        # PostgreSQL reads E'\'' as ONE literal, so the set_config call after it is real code.
        (
            "SELECT E'" + _BS + "'', pg_catalog.set_config('log_statement', 'all', false)",
            "backslash",
        ),
        (
            "SELECT E'" + _BS + "'', pg_catalog.set_config('log_statement', 'all', false)",
            "escape string",
        ),
        ("SELECT e'x', pg_catalog.pg_terminate_backend(1)", "escape string"),
        ("SELECT 'x" + _BS + "', pg_catalog.pg_sleep(1), 'y'", "backslash"),
    ],
)
def test_escape_string_bypasses_are_rejected(sql: str, reason: str) -> None:
    assert any(reason in problem for problem in query_violations(sql)), query_violations(sql)


def test_escape_string_rule_does_not_flag_identifiers_ending_in_e() -> None:
    assert query_violations("SELECT 1 FROM pg_catalog.pg_roles r WHERE r.rolname = 'name'") == []


def test_importing_the_module_with_an_escape_string_bypass_fails_closed() -> None:
    from pathlib import Path

    import app.db.inspection_sql as module

    source = Path(module.__file__).read_text(encoding="utf-8")
    count_line = '    "SELECT pg_catalog.count(*) AS client_backends, "\n'
    injected = (
        "    \"SELECT E'" + _BS + _BS + "'', pg_catalog.set_config('log_statement', 'all', false), "
        'pg_catalog.count(*) AS client_backends, "\n'
    )
    unsafe = source.replace(count_line, injected)
    assert unsafe != source
    namespace: dict[str, object] = {"__name__": "inspection_sql_escape_copy"}
    with pytest.raises(RuntimeError, match="violates the read-only safety rules"):
        exec(compile(unsafe, "inspection_sql_escape_copy", "exec"), namespace)  # noqa: S102


def test_event_trigger_query_keeps_triggers_whose_function_is_not_visible() -> None:
    """M-3 completeness: a trigger with a missing/invisible function must still appear (NULLs)."""
    assert "FROM pg_catalog.pg_event_trigger e LEFT JOIN pg_catalog.pg_proc p" in Q_EVENT_TRIGGERS
    assert "LEFT JOIN pg_catalog.pg_namespace n" in Q_EVENT_TRIGGERS
    assert "LEFT JOIN pg_catalog.pg_language l" in Q_EVENT_TRIGGERS


_DEFINITION_WRAPPERS = (
    "pg_catalog.convert_to(",
    "pg_catalog.octet_length(",
    "pg_catalog.lower(",
)


def _unwrapped_definition_calls(sql: str) -> list[str]:
    """Every pg_get_functiondef call not passed straight into a hash, size or keyword wrapper."""
    found = []
    for match in re.finditer(r"pg_catalog\.pg_get_functiondef\(", sql):
        before = sql[: match.start()]
        if not before.endswith(_DEFINITION_WRAPPERS):
            found.append(sql[max(0, match.start() - 40) : match.end() + 20])
    return found


@pytest.mark.parametrize("sql", INSPECTION_QUERIES)
def test_no_query_can_return_function_definition_text(sql: str) -> None:
    """L2: definitions are only hashed, measured or keyword-flagged, never selected as text."""
    assert _unwrapped_definition_calls(sql) == []
    for column in ("prosrc", "probin", "pg_get_function_result", "pg_get_triggerdef"):
        assert column not in sql
    if "pg_get_functiondef" in sql:
        assert "AS definition_sha256" in sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_catalog.pg_get_functiondef(p.oid) AS body FROM pg_catalog.pg_proc p",
        "SELECT pg_catalog.upper(pg_catalog.pg_get_functiondef(p.oid)) FROM pg_catalog.pg_proc p",
        "SELECT pg_catalog.sha256(pg_catalog.pg_get_functiondef(p.oid)) FROM pg_catalog.pg_proc p",
    ],
)
def test_the_definition_exposure_check_detects_direct_selection(sql: str) -> None:
    assert _unwrapped_definition_calls(sql)


def test_grammar_constructs_are_the_only_unqualified_calls_added_for_m3() -> None:
    assert query_violations("SELECT ARRAY(SELECT 1)") == []
    assert query_violations("SELECT COALESCE(NULL, 1)") == []
    assert query_violations("SELECT array_agg(1)")  # a real function: must be qualified
    assert query_violations("SELECT coalesce_x(1)")


def test_the_server_hash_expression_is_the_one_canonical_form() -> None:
    """Definition fingerprint = lower-case hex SHA-256 over the UTF-8 bytes, untouched text.

    Kept here (not in the fingerprint helper's tests) so the mutation runner's copy, which has no
    ``tools`` directory, can run it. The local helper hashes the same bytes the same way.
    """
    from app.db.inspection_sql import Q_EVENT_TRIGGERS, Q_FUNCTION_DETAILS

    expression = (
        "pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to("
        "pg_catalog.pg_get_functiondef(CASE WHEN p.prokind = 'a' THEN NULL ELSE p.oid END), "
        "'UTF8')), 'hex')"
    )
    for query in (Q_EVENT_TRIGGERS, Q_FUNCTION_DETAILS):
        assert query.count(expression) == 1
        assert query.lower().count("sha256(") == 1  # one hash, the one in the expression
        assert "md5(" not in query.lower() and "sha1" not in query.lower()
        assert "'latin1'" not in query.lower() and "base64" not in query.lower()
