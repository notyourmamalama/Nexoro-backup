"""Stage 1.2b security mutations (inspection, TLS probes, review corrections). Data only: see run.py and README.md."""

# ruff: noqa: E501

MUTATIONS: list[tuple[str, list[tuple[str, str, str]], str]] = [
    (
        "--env accepts dev",
        [
            ("app/db/inspection.py", "choices=(ONLY_TARGET,),", 'choices=(ONLY_TARGET, "dev"),'),
        ],
        "tests/test_inspection.py",
    ),
    (
        "argparse abbreviations allowed",
        [
            ("app/db/inspection.py", "        allow_abbrev=False,\n", ""),
        ],
        "tests/test_inspection.py",
    ),
    (
        "L1 isolation guard bypassed (valid code)",
        [
            (
                "app/db/inspection.py",
                "settings = require_test_database(bdir)  # Part C guard: nexoro-test or refusal",
                'settings = __import__("app.db.settings", fromlist=["_"]).database_settings_from_mapping(__import__("app.core.env_files", fromlist=["_"]).read_env_file("test", bdir))',
            ),
        ],
        "tests/test_inspection.py::test_run_uses_the_test_isolation_guard",
    ),
    (
        "read_only not set",
        [
            (
                "app/db/inspection.py",
                "        conn.read_only = True  # psycopg begins every transaction with BEGIN READ ONLY\n",
                "",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "autocommit left on",
        [
            (
                "app/db/inspection.py",
                "        conn.autocommit = False\n",
                "        conn.autocommit = True\n",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "read-only confirmation skipped",
        [
            (
                "app/db/inspection.py",
                'if not rows or rows[0].get("read_only") != "on":',
                "if not rows:",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "no rollback at the end",
        [
            ("app/db/inspection.py", "            conn.rollback()\n", "            pass\n"),
        ],
        "tests/test_inspection.py",
    ),
    (
        "failed query not rolled back to savepoint",
        [
            (
                "app/db/inspection.py",
                "cur.execute(RELEASE_SQL if failure is None else ROLLBACK_TO_SQL)",
                "cur.execute(RELEASE_SQL)",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M2 query identity check removed",
        [
            (
                "app/db/inspection.py",
                "        if not any(sql is allowed for allowed in INSPECTION_QUERIES):",
                "        if False:",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M2 identity weakened to equality",
        [
            (
                "app/db/inspection.py",
                "any(sql is allowed for allowed",
                "any(sql == allowed for allowed",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M2 quoted-identifier rule removed",
        [
            ("app/db/inspection_sql.py", '    (\'"\', "double quote (quoted identifier)"),\n', ""),
        ],
        "tests/test_inspection_sql.py",
    ),
    (
        "M2 block-comment rule removed",
        [
            (
                "app/db/inspection_sql.py",
                '    ("/*", "block comment"),\n    ("*/", "block comment"),\n',
                "",
            ),
        ],
        "tests/test_inspection_sql.py",
    ),
    (
        "M2 dollar-quoting rule removed",
        [
            ("app/db/inspection_sql.py", '    ("$", "dollar quoting"),\n', ""),
        ],
        "tests/test_inspection_sql.py",
    ),
    (
        "M2 U& rule removed",
        [
            ("app/db/inspection_sql.py", 'if re.search(r"u&", sql, re.IGNORECASE):', "if False:"),
        ],
        "tests/test_inspection_sql.py",
    ),
    (
        "M2 import-time validation removed",
        [
            ("app/db/inspection_sql.py", "\n\n_validate_fixed_queries()\n", "\n"),
        ],
        "tests/test_inspection_sql.py",
    ),
    (
        "M1 negative probes carry the password",
        [
            ("app/db/tls_probe.py", "if mode in AUTHENTICATED_MODES:", "if True:"),
        ],
        "tests/test_tls_probe.py tests/test_inspection.py",
    ),
    (
        "M1 require_auth not set",
        [
            ("app/db/tls_probe.py", '    kwargs["require_auth"] = NEGATIVE_REQUIRE_AUTH\n', ""),
        ],
        "tests/test_tls_probe.py tests/test_inspection.py tests/test_probe_auth_runtime.py",
    ),
    (
        "M1 require_auth value weakened",
        [
            (
                "app/db/tls_probe.py",
                'NEGATIVE_REQUIRE_AUTH: Final = "none"',
                'NEGATIVE_REQUIRE_AUTH: Final = "scram-sha-256"',
            ),
        ],
        "tests/test_probe_auth_runtime.py::test_require_auth_none_alone_blocks_a_pgpass_password",
    ),
    (
        "M1 passfile not set",
        [
            ("app/db/tls_probe.py", '    kwargs["passfile"] = missing_passfile\n', ""),
        ],
        "tests/test_tls_probe.py tests/test_inspection.py",
    ),
    (
        "M1 existing passfile accepted",
        [
            ("app/db/tls_probe.py", "        or os.path.lexists(missing_passfile)\n", ""),
        ],
        "tests/test_tls_probe.py",
    ),
    (
        "M1 libpq require_auth support not checked",
        [
            (
                "app/db/tls_probe.py",
                "    if not libpq_supports_require_auth():\n        raise",
                "    if False:\n        raise",
            ),
        ],
        "tests/test_tls_probe.py",
    ),
    (
        "M1 PGPASSWORD not forbidden",
        [
            (
                "app/db/tls_probe.py",
                'PROBE_FORBIDDEN_ENV: Final = ("PGPASSWORD", ',
                "PROBE_FORBIDDEN_ENV: Final = (",
            ),
        ],
        "tests/test_tls_probe.py tests/test_inspection.py",
    ),
    (
        "M1 environment not checked at start",
        [
            (
                "app/db/inspection.py",
                "    check_probe_environment()  # before configuration is read or any connection is opened\n",
                "",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M1 environment not re-checked before negative probe",
        [
            (
                "app/db/inspection.py",
                "    check_probe_environment()\n    _assert_password_free(kwargs)",
                "    _assert_password_free(kwargs)",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M1 runtime password check skips 'password'",
        [
            (
                "app/db/inspection.py",
                '        "password" in kwargs\n        or kwargs.get("require_auth")',
                '        kwargs.get("require_auth")',
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M3 wrong-CA probe uses the real CA",
        [
            (
                "app/db/tls_probe.py",
                'kwargs["sslrootcert"] = str(wrong_ca_path(settings, backend_dir))',
                'kwargs["sslrootcert"] = kwargs["sslrootcert"]',
            ),
        ],
        "tests/test_tls_probe.py tests/test_inspection.py",
    ),
    (
        "M3 unrelated-CA check removed",
        [
            (
                "app/db/tls_probe.py",
                "    if path.resolve() == real_ca.resolve() or (",
                "    if False and (",
            ),
        ],
        "tests/test_tls_probe.py",
    ),
    (
        "M3 non-CA fixture accepted",
        [
            (
                "app/db/tls_probe.py",
                'if context.cert_store_stats().get("x509_ca", 0) < 1:',
                "if False:",
            ),
        ],
        "tests/test_tls_probe.py",
    ),
    (
        "wrong-host probe uses the real host",
        [
            (
                "app/db/tls_probe.py",
                '"host": MISMATCH_HOSTNAME if mode == "wrong_host" else admin.host,',
                '"host": admin.host,',
            ),
        ],
        "tests/test_tls_probe.py tests/test_inspection.py",
    ),
    (
        "sslmode check removed",
        [
            ("app/db/inspection.py", 'if kwargs.get("sslmode") != TLS_MODE:', "if False:"),
        ],
        "tests/test_inspection.py",
    ),
    (
        "rogue negative-probe connection not closed",
        [
            (
                "app/db/inspection.py",
                "            conn.close()  # no statement is ever sent on a negative probe\n",
                "            pass\n",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "connect error text exposed",
        [
            (
                "app/db/inspection.py",
                "        failure = classify_connection_error(str(exc))",
                "        failure = str(exc)",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "non-allow-listed setting values shown",
        [
            (
                "app/db/inspection_checks.py",
                "        if name in VALUE_ALLOWLIST:",
                "        if True:",
            ),
        ],
        "tests/test_inspection_checks.py",
    ),
    (
        "override values shown",
        [
            (
                "app/db/inspection_checks.py",
                'shown = value if name in VALUE_ALLOWLIST else "value withheld"',
                "shown = value",
            ),
        ],
        "tests/test_inspection_checks.py",
    ),
    (
        "side-effecting function allow-listed",
        [
            (
                "app/db/inspection_sql.py",
                '        "pg_catalog.pg_backend_pid",\n',
                '        "pg_catalog.pg_backend_pid",\n        "pg_catalog.set_config",\n',
            ),
        ],
        "tests/test_inspection_sql.py",
    ),
    (
        "M4 unrecognized extensions ignored",
        [
            ("app/db/inspection_checks.py", "    if unrecognized:\n", "    if False:\n"),
        ],
        "tests/test_inspection_checks.py",
    ),
    (
        "M4 hidden preload settings ignored",
        [
            ("app/db/inspection_checks.py", "    if hidden:\n", "    if False:\n"),
        ],
        "tests/test_inspection_checks.py",
    ),
    (
        "M4 known-safe list widened",
        [
            (
                "app/db/inspection_checks.py",
                '{"plpgsql", "pgcrypto",',
                '{"plpgsql", "pg_stat_monitor", "pg_cron", "pgcrypto",',
            ),
        ],
        "tests/test_inspection_checks.py",
    ),
    (
        "log_statement=all not flagged",
        [
            (
                "app/db/inspection_checks.py",
                'elif log_statement == "all" and params_logged:',
                "elif False:",
            ),
        ],
        "tests/test_inspection_checks.py",
    ),
    (
        "parameter-on-error not flagged",
        [
            ("app/db/inspection_checks.py", 'elif on_error != "0":', "elif False:"),
        ],
        "tests/test_inspection_checks.py",
    ),
    (
        "pgaudit ROLE class not flagged",
        [
            (
                "app/db/inspection_checks.py",
                'if "role" in classes and v("pgaudit.log_statement") != "off":',
                "if False:",
            ),
        ],
        "tests/test_inspection_checks.py",
    ),
    (
        "pg_stat_statements track=all not flagged",
        [
            (
                "app/db/inspection_checks.py",
                'elif track == "all" and utility == "on":',
                "elif False:",
            ),
        ],
        "tests/test_inspection_checks.py",
    ),
    (
        "L2 BLOCKED line not printed on success",
        [
            (
                "app/db/inspection.py",
                "    print(SCRAM_STATUS_LINE)\n    return code",
                "    return code",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "L2 BLOCKED line not printed on error",
        [
            (
                "app/db/inspection.py",
                '        print(f"ERROR: {exc}")\n        print(SCRAM_STATUS_LINE)\n',
                '        print(f"ERROR: {exc}")\n',
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "H1 live secret test asserts on a list",
        [
            (
                "tests/test_inspection_live.py",
                '    assert sensitive_count == 0, "sensitive value(s) found in CLI output (values not shown)"',
                "    leaked = [sensitive_count]\n    assert not [x for x in leaked if x]",
            ),
        ],
        "tests/test_inspection.py::test_live_secret_test_holds_no_secret_in_its_own_frame",
    ),
    (
        "M5 CREATE TEMP TABLE reintroduced",
        [
            (
                "tests/test_inspection_live.py",
                "pytestmark = pytest.mark.db\n",
                'pytestmark = pytest.mark.db\nREAD_ONLY_PROBE = "CREATE TEMP TABLE t (x integer)"\n',
            ),
        ],
        "tests/test_inspection.py::test_live_suite_attempts_no_write_and_uses_no_private_connection",
    ),
    (
        "M2 bypass in a query: quoted function name (static test)",
        [
            (
                "app/db/inspection_sql.py",
                '    "SELECT pg_catalog.count(*) AS client_backends, "\n',
                "    \"SELECT pg_catalog.\\\"set_config\\\"('log_statement', 'all', false), pg_catalog.count(*) AS client_backends, \"\n",
            ),
            ("app/db/inspection_sql.py", "\n\n_validate_fixed_queries()\n", "\n"),
        ],
        "tests/test_inspection_sql.py::test_every_inspection_query_is_a_safe_select",
    ),
    (
        "M2 bypass in a query: quoted function name [fail-closed import]",
        [
            (
                "app/db/inspection_sql.py",
                '    "SELECT pg_catalog.count(*) AS client_backends, "\n',
                "    \"SELECT pg_catalog.\\\"set_config\\\"('log_statement', 'all', false), pg_catalog.count(*) AS client_backends, \"\n",
            ),
        ],
        "tests/test_inspection_sql.py::test_allow_listed_functions_are_qualified_and_side_effect_free",
    ),
    (
        "M2 bypass in a query: quoted unqualified name (static test)",
        [
            (
                "app/db/inspection_sql.py",
                '    "SELECT pg_catalog.count(*) AS client_backends, "\n',
                '    "SELECT \\"pg_advisory_lock\\"(1), pg_catalog.count(*) AS client_backends, "\n',
            ),
            ("app/db/inspection_sql.py", "\n\n_validate_fixed_queries()\n", "\n"),
        ],
        "tests/test_inspection_sql.py::test_every_inspection_query_is_a_safe_select",
    ),
    (
        "M2 bypass in a query: quoted unqualified name [fail-closed import]",
        [
            (
                "app/db/inspection_sql.py",
                '    "SELECT pg_catalog.count(*) AS client_backends, "\n',
                '    "SELECT \\"pg_advisory_lock\\"(1), pg_catalog.count(*) AS client_backends, "\n',
            ),
        ],
        "tests/test_inspection_sql.py::test_allow_listed_functions_are_qualified_and_side_effect_free",
    ),
    (
        "M2 bypass in a query: comment before parenthesis (static test)",
        [
            (
                "app/db/inspection_sql.py",
                '    "SELECT pg_catalog.count(*) AS client_backends, "\n',
                '    "SELECT pg_catalog.pg_terminate_backend/**/(1), pg_catalog.count(*) AS client_backends, "\n',
            ),
            ("app/db/inspection_sql.py", "\n\n_validate_fixed_queries()\n", "\n"),
        ],
        "tests/test_inspection_sql.py::test_every_inspection_query_is_a_safe_select",
    ),
    (
        "M2 bypass in a query: comment before parenthesis [fail-closed import]",
        [
            (
                "app/db/inspection_sql.py",
                '    "SELECT pg_catalog.count(*) AS client_backends, "\n',
                '    "SELECT pg_catalog.pg_terminate_backend/**/(1), pg_catalog.count(*) AS client_backends, "\n',
            ),
        ],
        "tests/test_inspection_sql.py::test_allow_listed_functions_are_qualified_and_side_effect_free",
    ),
    (
        "L1 backslash rule removed",
        [
            ("app/db/inspection_sql.py", '    ("\\\\", "backslash (escape string)"),\n', ""),
        ],
        "tests/test_inspection_sql.py",
    ),
    (
        "L1 escape-string rule removed",
        [
            ("app/db/inspection_sql.py", "    if _ESCAPE_STRING.search(sql):\n", "    if False:\n"),
        ],
        "tests/test_inspection_sql.py",
    ),
    (
        "L1 E-string bypass in a query (static test)",
        [
            (
                "app/db/inspection_sql.py",
                '    "SELECT pg_catalog.count(*) AS client_backends, "\n',
                "    \"SELECT E'\\\\'', pg_catalog.set_config('log_statement', 'all', false), pg_catalog.count(*) AS client_backends, \"\n",
            ),
            ("app/db/inspection_sql.py", "\n\n_validate_fixed_queries()\n", "\n"),
        ],
        "tests/test_inspection_sql.py::test_every_inspection_query_is_a_safe_select",
    ),
    (
        "L1 E-string bypass in a query [fail-closed import]",
        [
            (
                "app/db/inspection_sql.py",
                '    "SELECT pg_catalog.count(*) AS client_backends, "\n',
                "    \"SELECT E'\\\\'', pg_catalog.set_config('log_statement', 'all', false), pg_catalog.count(*) AS client_backends, \"\n",
            ),
        ],
        "tests/test_inspection_sql.py::test_allow_listed_functions_are_qualified_and_side_effect_free",
    ),
    (
        "M-1 channel binding not required by the capability check",
        [
            (
                "app/db/tls_probe.py",
                'kwargs["channel_binding"] = CHANNEL_BINDING_REQUIRED',
                'kwargs["channel_binding"] = "prefer"',
            ),
        ],
        "tests/test_tls_probe.py tests/test_inspection.py tests/test_probe_auth_runtime.py",
    ),
    (
        "M-1 channel-binding refusal not classified",
        [
            (
                "app/db/tls_probe.py",
                '    ("channel_binding_unsupported", ("channel binding",)),\n',
                "",
            ),
        ],
        "tests/test_tls_probe.py tests/test_inspection.py tests/test_probe_auth_runtime.py",
    ),
    (
        "M-1 unsupported channel binding reported as failure",
        [
            (
                "app/db/inspection.py",
                'if mode == "channel_binding" and outcome == "channel_binding_unsupported":',
                "if False:",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M-1 capability session not read-only",
        [
            (
                "app/db/inspection.py",
                "        with _read_only_on(conn):\n            pass\n",
                "        conn.close()\n",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M-1 capability probe skips the environment check",
        [
            (
                "app/db/inspection.py",
                '    check_libpq_environment()\n    check_probe_environment()\n    outcome = "other"',
                '    check_libpq_environment()\n    outcome = "other"',
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "L-3 SCRAM-only check does not set require_auth",
        [
            (
                "app/db/tls_probe.py",
                '            kwargs["require_auth"] = SCRAM_ONLY\n',
                "            pass\n",
            ),
        ],
        "tests/test_tls_probe.py tests/test_inspection.py tests/test_probe_auth_runtime.py",
    ),
    (
        "L-3 SCRAM refusal not recognised",
        [
            (
                "app/db/tls_probe.py",
                "    return f'authentication method requirement \"{SCRAM_ONLY}\" failed' in message.lower()\n",
                "    return False\n",
            ),
        ],
        "tests/test_tls_probe.py tests/test_inspection.py tests/test_probe_auth_runtime.py",
    ),
    (
        "L-4 wrong CA read from the tests tree",
        [
            (
                "app/db/tls_probe.py",
                'WRONG_CA_FIXTURE: Final = Path("certs") / "unrelated-test-ca.pem"',
                'WRONG_CA_FIXTURE: Final = Path("tests") / "fixtures" / "synthetic-ca.pem"',
            ),
        ],
        "tests/test_tls_probe.py::test_repository_unrelated_ca_is_public_and_identical_to_the_test_fixture",
    ),
    (
        "L-6 IPv4 pattern removed",
        [
            (
                "tests/synthetic.py",
                '    "IPv4 address": re.compile(r"\\b(?:\\d{1,3}\\.){3}\\d{1,3}\\b"),\n',
                "",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "L-6 pooler-username pattern removed",
        [
            (
                "tests/synthetic.py",
                '    "pooler username": re.compile(r"\\b(?:postgres|nexoro_app)\\.[a-z0-9]{20}\\b"),\n',
                "",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M-2 engine live test attempts a write",
        [
            (
                "tests/test_engine_live.py",
                "READ_ONLY_FLAG = \"SELECT pg_catalog.current_setting('transaction_read_only')\"",
                'READ_ONLY_FLAG = "UPDATE pg_catalog.pg_settings SET setting = 1"',
            ),
        ],
        "tests/test_inspection.py::test_live_suite_attempts_no_write_and_uses_no_private_connection",
    ),
    (
        "L-2 minimum length back to 32",
        [
            (
                "app/db/bootstrap_config.py",
                "APP_PASSWORD_MIN_LENGTH = 40",
                "APP_PASSWORD_MIN_LENGTH = 32",
            ),
        ],
        "tests/test_bootstrap_config.py",
    ),
    (
        "L-2 distinct-character rule removed",
        [
            (
                "app/db/bootstrap_config.py",
                "    if len(set(password)) < APP_PASSWORD_MIN_DISTINCT:",
                "    if False:",
            ),
        ],
        "tests/test_bootstrap_config.py",
    ),
    (
        "L-2 repeat rule disabled",
        [
            ("app/db/bootstrap_config.py", "> APP_PASSWORD_MAX_CHAR_SHARE * len(", "> 1.0 * len("),
        ],
        "tests/test_bootstrap_config.py",
    ),
    (
        "I-6 version table back in the nexoro schema",
        [
            (
                "alembic/env.py",
                "VERSION_TABLE_SCHEMA = SCHEMA_MIGRATIONS",
                'VERSION_TABLE_SCHEMA = "nexoro"',
            ),
        ],
        "tests/test_alembic_config.py",
    ),
]
