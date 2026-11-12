"""Evaluation rules of the Stage 1.2b inspection, on synthetic catalog rows (offline)."""

from typing import Any

import pytest

from app.db.inspection_checks import (
    Finding,
    Unavailable,
    evaluate_dependencies,
    evaluate_roles,
    evaluate_session,
    evaluate_settings,
    exit_status,
    parse_pgaudit_classes,
)

SAFE: dict[str, str] = {
    "log_statement": "ddl",
    "log_min_duration_statement": "-1",
    "log_min_duration_sample": "-1",
    "log_statement_sample_rate": "1",
    "log_transaction_sample_rate": "0",
    "log_parameter_max_length": "-1",
    "log_parameter_max_length_on_error": "0",
    "log_min_error_statement": "error",
    "debug_print_parse": "off",
    "debug_print_rewritten": "off",
    "debug_print_plan": "off",
    "createrole_self_grant": "",
    "password_encryption": "scram-sha-256",
    "transaction_timeout": "0",
    "check_function_bodies": "on",
    "max_connections": "60",
    "superuser_reserved_connections": "3",
    "reserved_connections": "0",
    # Visible preload settings listing only known libraries (review finding M4).
    "shared_preload_libraries": "supautils",
    "session_preload_libraries": "",
    "local_preload_libraries": "",
}


def _rows(values: dict[str, str]) -> list[dict[str, Any]]:
    return [{"name": k, "setting": v, "source": "configuration file"} for k, v in values.items()]


def _evaluate(
    changes: dict[str, str | None],
    overrides: list[dict[str, Any]] | None = None,
    ext: list[str] | None = None,
) -> list[Finding]:
    merged: dict[str, str | None] = {
        **SAFE,
        **{k.replace("__", "."): v for k, v in changes.items()},
    }
    values: dict[str, str] = {k: v for k, v in merged.items() if v is not None}
    extensions = [{"name": e, "version": "1.0"} for e in (ext or [])]
    return evaluate_settings(_rows(values), overrides or [], extensions)


def _settings(**changes: str | None) -> list[Finding]:
    return _evaluate(changes)


def _one(findings: list[Finding], name: str, section: str | None = None) -> Finding:
    matches = [f for f in findings if f.name == name and section in (None, f.section)]
    assert len(matches) == 1, name
    return matches[0]


def _channel_statuses(findings: list[Finding]) -> dict[str, str]:
    return {f.name: f.status for f in findings if f.section == "scram-logging"}


# ---- SCRAM logging channels ----


def test_safe_configuration_has_no_exposing_channel_but_stays_blocked() -> None:
    findings = _settings()
    statuses = _channel_statuses(findings)
    assert "ATTENTION" not in statuses.values()
    assert "UNKNOWN" not in statuses.values()
    overall = _one(findings, "overall")
    assert overall.status == "INFO"
    assert overall.detail.startswith("BLOCKED")
    assert "canary" in overall.detail
    assert _one(findings, "Supavisor (pooler) logging").status == "INFO"


@pytest.mark.parametrize(
    ("changes", "channel"),
    [
        ({"log_statement": "all"}, "log_statement"),
        ({"log_min_duration_statement": "0"}, "log_min_duration_statement"),
        ({"log_min_duration_statement": "250"}, "log_min_duration_statement"),
        (
            {"log_min_duration_sample": "0", "log_statement_sample_rate": "0.1"},
            "statement sampling",
        ),
        ({"log_transaction_sample_rate": "0.01"}, "statement sampling"),
        ({"log_parameter_max_length_on_error": "-1"}, "log_parameter_max_length_on_error"),
        ({"log_parameter_max_length_on_error": "64"}, "log_parameter_max_length_on_error"),
        ({"debug_print_parse": "on"}, "debug_print_*"),
        ({"debug_print_plan": "on"}, "debug_print_*"),
        ({"pgaudit__log": "role"}, "pgaudit"),
        ({"pgaudit__log": "all"}, "pgaudit"),
        ({"pgaudit__log": "ddl, role"}, "pgaudit"),
        ({"pgaudit__log": "function", "pgaudit__log_parameter": "on"}, "pgaudit"),
        ({"pgaudit__log": "read", "pgaudit__log_parameter": "on"}, "pgaudit"),
        (
            {"pg_stat_statements__track": "all", "pg_stat_statements__track_utility": "on"},
            "pg_stat_statements",
        ),
        (
            {"auto_explain__log_min_duration": "0", "auto_explain__log_parameter_max_length": "-1"},
            "auto_explain",
        ),
    ],
)
def test_exposing_configurations_need_attention(changes: dict[str, str], channel: str) -> None:
    findings = _settings(**changes)
    assert _channel_statuses(findings)[channel] == "ATTENTION"
    overall = _one(findings, "overall")
    assert overall.status == "ATTENTION" and overall.detail.startswith("BLOCKED")
    assert exit_status(findings) == 1


@pytest.mark.parametrize(
    ("changes", "channel"),
    [
        ({"log_statement": "all", "log_parameter_max_length": "0"}, "log_statement"),
        ({"log_statement": "mod"}, "log_statement"),
        ({"log_statement": "none"}, "log_statement"),
        (
            {"log_min_duration_statement": "0", "log_parameter_max_length": "0"},
            "log_min_duration_statement",
        ),
        ({"pgaudit__log": "ddl"}, "pgaudit"),
        ({"pgaudit__log": "all, -role"}, "pgaudit"),
        ({"pgaudit__log": "role", "pgaudit__log_statement": "off"}, "pgaudit"),
        ({"pgaudit__log": "function", "pgaudit__log_parameter": "off"}, "pgaudit"),
        (
            {"pg_stat_statements__track": "top", "pg_stat_statements__track_utility": "on"},
            "pg_stat_statements",
        ),
        (
            {"pg_stat_statements__track": "all", "pg_stat_statements__track_utility": "off"},
            "pg_stat_statements",
        ),
        ({"auto_explain__log_min_duration": "-1"}, "auto_explain"),
        (
            {"auto_explain__log_min_duration": "0", "auto_explain__log_parameter_max_length": "0"},
            "auto_explain",
        ),
    ],
)
def test_non_exposing_configurations_pass(changes: dict[str, str], channel: str) -> None:
    assert _channel_statuses(_settings(**changes))[channel] == "OK"


@pytest.mark.parametrize(
    ("removed", "channel"),
    [
        ("log_statement", "log_statement"),
        ("log_min_duration_statement", "log_min_duration_statement"),
        ("log_transaction_sample_rate", "statement sampling"),
        ("log_parameter_max_length_on_error", "log_parameter_max_length_on_error"),
        ("debug_print_rewritten", "debug_print_*"),
        ("transaction_timeout", "transaction_timeout (residual FATAL path)"),
    ],
)
def test_invisible_settings_are_unknown_not_ok(removed: str, channel: str) -> None:
    findings = _settings(**{removed: None})
    assert _channel_statuses(findings)[channel] == "UNKNOWN"
    assert _one(findings, "overall").status == "UNKNOWN"


def test_unknown_parameter_length_makes_exposure_unknown() -> None:
    statuses = _channel_statuses(_settings(log_statement="all", log_parameter_max_length=None))
    assert statuses["log_statement"] == "UNKNOWN"


def test_extension_present_but_settings_hidden_is_unknown() -> None:
    statuses = _channel_statuses(_evaluate({}, ext=["pgaudit", "pg_stat_statements"]))
    assert statuses["pgaudit"] == "UNKNOWN"
    assert statuses["pg_stat_statements"] == "UNKNOWN"


def test_preloaded_auto_explain_without_visible_settings_is_unknown() -> None:
    statuses = _channel_statuses(_settings(session_preload_libraries="auto_explain"))
    assert statuses["auto_explain"] == "UNKNOWN"


def test_nonzero_transaction_timeout_is_recorded_as_residual_risk() -> None:
    finding = _one(
        _settings(transaction_timeout="60000"), "transaction_timeout (residual FATAL path)"
    )
    assert finding.status == "INFO" and "FATAL" in finding.detail


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("none", set()),
        ("", set()),
        ("role", {"role"}),
        ("ROLE, DDL", {"role", "ddl"}),
        ("all", {"read", "write", "function", "role", "ddl", "misc", "misc_set"}),
        ("all, -role, -misc_set", {"read", "write", "function", "ddl", "misc"}),
        ("-role, role", {"role"}),
        ("bogus", set()),
    ],
)
def test_pgaudit_class_parsing(value: str, expected: set[str]) -> None:
    assert parse_pgaudit_classes(value) == expected


# ---- values that may hold secrets are never shown ----


def test_values_off_the_allow_list_are_withheld() -> None:
    findings = _settings(supautils__some_internal_setting="SECRET-VALUE-123")
    listing = _one(findings, "supautils.some_internal_setting")
    assert listing.detail == "value withheld (not on the allow-list)"
    assert all("SECRET-VALUE-123" not in f.detail + f.name for f in findings)


def test_override_values_are_withheld_unless_allow_listed() -> None:
    overrides = [
        {
            "database_scope": "this database",
            "role_scope": "all roles",
            "setconfig": ["app.settings.jwt_secret=SUPER-SECRET-JWT", "log_statement=all"],
        }
    ]
    findings = _evaluate({}, overrides=overrides)
    text = " ".join(f.name + f.detail for f in findings)
    assert "SUPER-SECRET-JWT" not in text
    assert _one(findings, "app.settings.jwt_secret (this database / all roles)").detail == (
        "value withheld"
    )
    assert _one(findings, "log_statement (this database / all roles)").detail == "all"


def test_no_overrides_and_unreadable_overrides() -> None:
    assert _one(_settings(), "per-role / per-database settings").status == "OK"
    findings = evaluate_settings(_rows(SAFE), Unavailable("42501"), [])
    assert _one(findings, "pg_db_role_setting").status == "UNKNOWN"


def test_unreadable_settings_keep_the_question_blocked() -> None:
    findings = evaluate_settings(Unavailable("42501"), [], [])
    assert [f.status for f in findings] == ["UNKNOWN", "UNKNOWN"]
    assert _one(findings, "overall").detail.startswith("BLOCKED")


# ---- bootstrap preconditions in settings ----


@pytest.mark.parametrize("value", ["set", "set, inherit", "inherit"])
def test_createrole_self_grant_must_be_empty(value: str) -> None:
    assert _one(
        _settings(createrole_self_grant=value), "createrole_self_grant is empty"
    ).status == ("ATTENTION")


def test_password_encryption_must_be_scram() -> None:
    finding = _one(_settings(password_encryption="md5"), "password_encryption is scram-sha-256")
    assert finding.status == "ATTENTION"
    assert _one(_settings(), "createrole_self_grant is empty").status == "OK"


def test_connection_limits_are_recorded() -> None:
    findings = _settings()
    assert _one(findings, "max_connections", "connections").detail == "=60"
    assert _one(findings, "max_connections", "settings").detail == "60 (source: configuration file)"
    hidden = _settings(reserved_connections=None)
    assert _one(hidden, "reserved_connections", "connections").detail == "not visible"


# ---- session ----


GOOD_SESSION = {
    "user_name": "postgres",
    "session_name": "postgres",
    "database_name": "postgres",
    "read_only": "on",
    "server_version_num": "170011",
    "isolation": "repeatable read",
}


def test_good_session_passes() -> None:
    assert all(f.status in ("OK", "INFO") for f in evaluate_session(GOOD_SESSION, True))


@pytest.mark.parametrize("isolation", ["read committed", None])
def test_session_isolation_other_than_repeatable_read_needs_attention(isolation: object) -> None:
    findings = evaluate_session({**GOOD_SESSION, "isolation": isolation}, True)
    finding = next(f for f in findings if f.name == "transaction is repeatable read")
    assert finding.status == "ATTENTION"


@pytest.mark.parametrize(
    ("changes", "ssl", "name"),
    [
        ({"read_only": "off"}, True, "transaction is read-only"),
        ({"user_name": "supabase_admin"}, True, "connected as postgres"),
        ({"database_name": "other"}, True, "database is postgres"),
        ({"server_version_num": "150004"}, True, "server version 16 or later"),
        ({}, False, "client connection uses TLS (verify-full, TLSv1.2+)"),
    ],
)
def test_bad_session_needs_attention(changes: dict[str, str], ssl: bool, name: str) -> None:
    assert _one(evaluate_session({**GOOD_SESSION, **changes}, ssl), name).status == "ATTENTION"


# ---- the connecting role ----


def _role_inputs(**changes: Any) -> dict[str, Any]:
    inputs: dict[str, Any] = {
        "attributes": [
            {
                "rolsuper": False,
                "rolinherit": True,
                "rolcreaterole": True,
                "rolcreatedb": True,
                "rolcanlogin": True,
                "rolreplication": True,
                "rolbypassrls": True,
                "rolconnlimit": -1,
            }
        ],
        "privileges": [{"can_create": True, "can_temp": True, "can_connect": True}],
        "memberships": [
            {
                "granted_role": "pg_read_all_data",
                "admin_option": False,
                "inherit_option": True,
                "set_option": True,
            },
        ],  # fmt: skip
        "visibility": [{"read_all_settings": False}],
        "existing_roles": [{"rolname": r} for r in ("anon", "authenticated", "service_role")],
        "existing_schemas": [],
        "connections": [{"client_backends": 7, "current_role_backends": 2}],
        "hop_tls": [{"ssl": False, "version": None}],
    }
    inputs.update(changes)
    return inputs


def test_expected_role_state_passes() -> None:
    findings = evaluate_roles(**_role_inputs())
    assert [f for f in findings if f.status in ("ATTENTION", "UNKNOWN")] == []
    assert (
        _one(findings, "member of pg_read_all_data").detail == "admin=False, inherit=True, set=True"
    )


@pytest.mark.parametrize(
    ("changes", "name"),
    [
        (
            {"attributes": [{**_role_inputs()["attributes"][0], "rolcreaterole": False}]},
            "CREATEROLE (needed to create the Nexoro roles)",
        ),
        (
            {"privileges": [{"can_create": False, "can_temp": True, "can_connect": True}]},
            "CREATE on database (needed for CREATE SCHEMA)",
        ),
        (
            {"privileges": [{"can_create": True, "can_temp": False, "can_connect": True}]},
            "TEMPORARY on database (needed for the pg_temp setter)",
        ),
        (
            {
                "existing_roles": [
                    {"rolname": r} for r in ("anon", "authenticated", "service_role", "nexoro_app")
                ]
            },
            "no Nexoro role exists yet",
        ),  # fmt: skip
        ({"existing_roles": [{"rolname": "anon"}]}, "Supabase API roles exist"),
        ({"existing_schemas": [{"nspname": "nexoro_sec"}]}, "no Nexoro schema exists yet"),
    ],
)
def test_role_preconditions_need_attention(changes: dict[str, Any], name: str) -> None:
    assert _one(evaluate_roles(**_role_inputs(**changes)), name).status == "ATTENTION"


def test_refused_role_queries_are_unknown() -> None:
    refused = Unavailable("42501")
    inputs = {key: refused for key in _role_inputs()}
    findings = evaluate_roles(**inputs)
    assert findings and all(f.status == "UNKNOWN" for f in findings)
    assert all("sqlstate=42501" in f.detail for f in findings)


# ---- pg_shdepend baseline ----


def test_dependency_baseline() -> None:
    rows = [
        {"role_name": "postgres", "scope": "this database", "catalog_name": "pg_class",
         "deptype": "o", "entries": 12},
        {"role_name": "postgres", "scope": "shared", "catalog_name": "pg_database",
         "deptype": "a", "entries": 1},
    ]  # fmt: skip
    findings = evaluate_dependencies(rows, "postgres")
    assert _one(findings, "no Nexoro role has shared dependencies").status == "OK"
    assert _one(findings, "baseline postgres: this database pg_class owner").detail == "12 entries"
    assert _one(findings, "baseline postgres: shared pg_database privilege").detail == "1 entry"


def test_nexoro_dependencies_need_attention_and_refusal_is_unknown() -> None:
    rows = [{"role_name": "nexoro_owner", "scope": "this database", "catalog_name": "pg_namespace",
             "deptype": "o", "entries": 1}]  # fmt: skip
    finding = _one(
        evaluate_dependencies(rows, "postgres"), "no Nexoro role has shared dependencies"
    )
    assert finding.status == "ATTENTION" and finding.detail == "nexoro_owner"
    assert evaluate_dependencies(Unavailable("42501"), "postgres")[0].status == "UNKNOWN"
    assert (
        _one(evaluate_dependencies([], "postgres"), "baseline for postgres").detail == "no entries"
    )


def test_exit_status() -> None:
    assert exit_status([Finding("s", "n", "OK"), Finding("s", "m", "INFO")]) == 0
    assert exit_status([Finding("s", "n", "UNKNOWN")]) == 1
    assert exit_status([Finding("s", "n", "ATTENTION")]) == 1


def test_empty_single_row_results_are_unknown_not_errors() -> None:
    inputs: dict[str, Any] = {key: [] for key in _role_inputs()}
    findings = evaluate_roles(**inputs)
    for name in ("attributes", "database privileges", "pg_read_all_settings",
                 "current connections", "pooler-to-database hop TLS"):  # fmt: skip
        assert _one(findings, name).status == "UNKNOWN", name


# ---- M4: anything not assessed makes the SCRAM logging assessment UNKNOWN ----

UNRECOGNIZED = "unrecognized extensions / preloaded libraries"


@pytest.mark.parametrize(
    ("changes", "ext", "expected_name"),
    [
        ({}, ["pg_stat_monitor"], "pg_stat_monitor"),
        ({}, ["plpgsql", "pg_cron"], "pg_cron"),
        ({"shared_preload_libraries": "supautils, pg_stat_monitor"}, [], "pg_stat_monitor"),
        ({"session_preload_libraries": "plan_filter"}, [], "plan_filter"),
        ({"local_preload_libraries": '"pg_qualstats"'}, [], "pg_qualstats"),
    ],
)
def test_unrecognized_extension_or_library_makes_the_assessment_unknown(
    changes: dict[str, str | None], ext: list[str], expected_name: str
) -> None:
    findings = _evaluate(changes, ext=ext)
    finding = _one(findings, UNRECOGNIZED)
    assert finding.status == "UNKNOWN"
    assert expected_name in finding.detail
    overall = _one(findings, "overall")
    assert overall.status == "UNKNOWN" and overall.detail.startswith("BLOCKED")
    assert exit_status(findings) == 1


@pytest.mark.parametrize(
    "hidden", ["shared_preload_libraries", "session_preload_libraries", "local_preload_libraries"]
)
def test_invisible_preload_settings_make_the_assessment_unknown(hidden: str) -> None:
    finding = _one(_evaluate({hidden: None}), UNRECOGNIZED)
    assert finding.status == "UNKNOWN" and hidden in finding.detail


def test_known_and_evaluated_extensions_are_not_unrecognized() -> None:
    findings = _evaluate(
        {"shared_preload_libraries": "supautils, pg_stat_statements, pgaudit, auto_explain",
         "pg_stat_statements__track": "top", "pg_stat_statements__track_utility": "on",
         "pgaudit__log": "ddl", "auto_explain__log_min_duration": "-1"},
        ext=["plpgsql", "pgcrypto", "uuid-ossp", "pg_graphql", "supabase_vault",
             "pg_stat_statements", "pgaudit"],
    )  # fmt: skip
    assert _one(findings, UNRECOGNIZED).status == "OK"
    assert _one(findings, "overall").status == "INFO"
