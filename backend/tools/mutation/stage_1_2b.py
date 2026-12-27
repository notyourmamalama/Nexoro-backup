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
                "        with _read_only_on(conn) as session:\n            over_tls = session.ssl_in_use\n",
                "        conn.close()\n        over_tls = True\n",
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
    # RETIRED 2026-11-12 (director, L-3 Phase 2): "L-3 SCRAM-only check does not set require_auth"
    # (formerly 1.2b #62; removed `kwargs["require_auth"] = SCRAM_ONLY` from tls_probe.py). Since
    # L-3 Phase 2 every authenticated probe inherits require_auth=scram-sha-256 from
    # engine.connect_args, so that line is redundant and the mutant is equivalent (it SURVIVED: no
    # behaviour changes). Superseded by "L-3P2 require_auth removed from the enforced connection
    # arguments", which removes the requirement at its single source. Not counted as caught; excluded
    # from active mutation coverage.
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
    (
        "M-3 version parsing accepts any digits",
        [
            (
                "app/db/inspection_checks.py",
                "    if not _SERVER_VERSION_NUM.fullmatch(text):",
                "    if not text.isdigit():",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 unknown server version assumed 17",
        [
            (
                "app/db/inspection_checks.py",
                "    major = server_major(server_version_num)\n",
                "    major = server_major(server_version_num) or 17\n",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 unreviewed major version accepted",
        [
            (
                "app/db/inspection_checks.py",
                "    if major not in EVENT_TYPES_BY_MAJOR or major not in BOOTSTRAP_TAGS_BY_MAJOR:",
                "    major = major if major in EVENT_TYPES_BY_MAJOR else max(EVENT_TYPES_BY_MAJOR)\n    if False:",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 incomplete trigger metadata ignored",
        [
            (
                "app/db/inspection_checks.py",
                "    problem = _trigger_metadata_problem(row)\n    if problem is not None:\n        return [Finding(s, label",
                "    problem = None\n    if problem is not None:\n        return [Finding(s, label",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 unresolvable owners accepted",
        [
            (
                "app/db/inspection_checks.py",
                "    return isinstance(value, str) and value.startswith(_UNKNOWN_ROLE_PREFIX)",
                "    return False",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 empty approval list treated as approved",
        [
            (
                "app/db/inspection_checks.py",
                '            "UNKNOWN",\n            "not yet reviewed: no event trigger is approved; definition sha256="',
                '            "OK",\n            "not yet reviewed: no event trigger is approved; definition sha256="',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 approval ignores the fingerprint",
        [
            (
                "app/db/inspection_checks.py",
                '        "definition_sha256": row["definition_sha256"],\n    }',
                "    }",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 enabled login trigger not flagged",
        [
            (
                "app/db/inspection_checks.py",
                '                "ATTENTION" if firing else "INFO",\n                "runs on every new connection',
                '                "INFO",\n                "runs on every new connection',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 tag filter ignored for overlap",
        [
            (
                "app/db/inspection_checks.py",
                "        hits = sorted(candidates if tags is None else candidates & set(tags))",
                "        hits = sorted(candidates)",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 pg_temp position not checked",
        [
            (
                "app/db/inspection_checks.py",
                '    if path.count("pg_temp") != 1 or path[-1] != "pg_temp":',
                "    if False:",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 $user allowed in definer search_path",
        [
            (
                "app/db/inspection_checks.py",
                '    if "$user" in path:',
                "    if False:",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 writable search_path schema allowed",
        [
            (
                "app/db/inspection_checks.py",
                "        writers = sorted(set(grantees) - {function_owner})",
                "        writers: list[str] = []",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 foreign-owned search_path schema allowed",
        [
            (
                "app/db/inspection_checks.py",
                "        if owner != function_owner:",
                "        if False:",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 nonexistent search_path schema allowed",
        [
            (
                "app/db/inspection_checks.py",
                '            problems.append(f"schema {schema} does not exist (a role able to create it could)")',
                "            pass",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 unread schema privileges assumed safe",
        [
            (
                "app/db/inspection_checks.py",
                '            unknown.append(f"privileges of schema {schema} not read")',
                "            pass",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 missing definer search_path accepted",
        [
            (
                "app/db/inspection_checks.py",
                '            "ATTENTION",\n            "no search_path set: names resolve through the caller\'s search_path",',
                '            "OK",\n            "no search_path set: names resolve through the caller\'s search_path",',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 missing function approval treated as reviewed",
        [
            (
                "app/db/inspection_checks.py",
                '            "UNKNOWN",\n            f"not yet reviewed: no approval; observed sha256=',
                '            "OK",\n            f"not yet reviewed: no approval; observed sha256=',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 compiled-language fingerprint accepted",
        [
            (
                "app/db/inspection_checks.py",
                "    if language not in FINGERPRINT_LANGUAGES:\n        findings.append(",
                "    if False:\n        findings.append(",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 definer executable by PUBLIC accepted",
        [
            (
                "app/db/inspection_checks.py",
                '    untrusted = (["PUBLIC"] if public else []) + sorted(set(found) & set(_UNTRUSTED_ROLES))',
                "    untrusted: list[str] = []",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 overloaded hook function accepted",
        [
            (
                "app/db/inspection_checks.py",
                "    if len(details) > 1:",
                "    if len(details) > 99:",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 summary ignores UNKNOWN",
        [
            (
                "app/db/inspection_checks.py",
                "    if attention or unknown or not complete:",
                "    if attention or not complete:",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 policy record self-approved (reviewer equals approver)",
        [
            (
                "app/db/ddl_hook_policy.py",
                'approved_by="Atul (human project owner)"',
                'approved_by="Claude Sonnet 5.5 (AI-assisted technical review)"',
            ),
        ],
        "tests/test_approval_records.py::test_the_real_policy_is_exactly_the_validated_reviewed_state",
    ),
    (
        "M-3 policy facts differ from the reviewed record",
        [
            (
                "app/db/ddl_hook_policy.py",
                'supautils_version="not exposed',
                'supautils_version="changed after review: not exposed',
            ),
        ],
        "tests/test_approval_records.py::test_the_real_policy_is_exactly_the_validated_reviewed_state",
    ),
    (
        "M-3 bootstrap tag missing from policy",
        [
            (
                "app/db/ddl_hook_policy.py",
                '            "DROP FUNCTION",\n        }',
                "        }",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 event-trigger query drops invisible functions",
        [
            (
                "app/db/inspection_sql.py",
                '"LEFT JOIN pg_catalog.pg_proc p ON p.oid = e.evtfoid "',
                '"JOIN pg_catalog.pg_proc p ON p.oid = e.evtfoid "',
            ),
        ],
        "tests/test_inspection_sql.py",
    ),
    (
        "M-3 event triggers left out of all",
        [
            (
                "app/db/inspection.py",
                'if command in ("event-triggers", "all"):',
                'if command == "event-triggers":',
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M-3 definer schema privileges never read",
        [
            (
                "app/db/inspection.py",
                "    privileges = session.query(Q_SCHEMA_CREATE_PRIVILEGES, (schemas,)) if schemas else None",
                "    privileges = None",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M-3 R5 ADMIN capability ignored",
        [
            (
                "app/db/role_graph.py",
                "        admin,\n    )",
                "        False,\n    )",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R5 ADMIN closure limited to direct grants",
        [
            (
                "app/db/role_graph.py",
                "        for holder in members",
                "        for holder in (subject,)",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R3 SET requires INHERIT as well",
        [
            (
                "app/db/role_graph.py",
                "        target in _closure(graph, subject, 1),",
                "        target in _closure(graph, subject, 1) and target in _closure(graph, subject, 0),",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R5 grant options from one grantor only",
        [
            (
                "app/db/role_graph.py",
                "            a or b for a, b in zip(previous, options, strict=True)",
                "            b for a, b in zip(previous, options, strict=True)",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R5 superuser capability dropped",
        [
            (
                "app/db/role_graph.py",
                "    if subject == target or graph.attributes[subject].superuser:",
                "    if subject == target:",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R5 server-model disagreement ignored",
        [
            (
                "app/db/role_graph.py",
                "        if model != answer:",
                "        if False:",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R6 incomplete capability rows accepted",
        [
            (
                "app/db/role_graph.py",
                "    if set(server) != expected:",
                "    if False:",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R6 duplicate membership grants accepted",
        [
            (
                "app/db/role_graph.py",
                "        if key in seen:",
                "        if False:",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R6 grants to unknown roles accepted",
        [
            (
                "app/db/role_graph.py",
                "        if not {role, member, grantor} <= attributes.keys():",
                "        if False:",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R6 controllers not canonically ordered",
        [
            (
                "app/db/role_graph.py",
                "    for other, a in sorted(everyone.items()):",
                "    for other, a in sorted(everyone.items(), reverse=True):",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R4 inherited roles dropped",
        [
            (
                "app/db/role_graph.py",
                "        inherited = tuple(sorted(own.inherited))",
                "        inherited = ()",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R4 direct attributes read from another role",
        [
            (
                "app/db/role_graph.py",
                "    attributes = graph.attributes[name]",
                "    attributes = graph.attributes[graph.database_owner]",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 R3 executor disagreement ignored",
        [
            (
                "app/db/role_graph.py",
                "        if (inherited, set_path) != (model_inherited, model_set):",
                "        if False:",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 untrusted control of a hook owner ignored",
        [
            (
                "app/db/inspection_checks.py",
                "            for kinds in (_control_kinds(everyone[r], target),)\n            if kinds",
                "            for kinds in (_control_kinds(everyone[r], target),)\n            if False",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 untrusted superuser ignored",
        [
            (
                "app/db/inspection_checks.py",
                "    supers = [r for r in present if graph.attributes[r].superuser]",
                "    supers: list[str] = []",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 untrusted effective executors ignored",
        [
            (
                "app/db/inspection_checks.py",
                '    untrusted = (["PUBLIC"] if public else []) + sorted(set(found) & set(_UNTRUSTED_ROLES))',
                '    untrusted = ["PUBLIC"] if public else []',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 role-semantics version gate removed",
        [
            (
                "app/db/inspection_checks.py",
                '    if major is None or major not in ROLE_SEMANTICS_REVIEWED_MAJORS:\n        reason = (\n            "server_version_num unavailable or unparseable"\n            if major is None\n            else f"role-membership',
                '    if major is None:\n        reason = (\n            "server_version_num unavailable or unparseable"\n            if major is None\n            else f"role-membership',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 N5 rls_auto_enable version gate removed",
        [
            (
                "app/db/inspection_checks.py",
                '    if major is None or major not in ROLE_SEMANTICS_REVIEWED_MAJORS:\n        reason = (\n            "server_version_num unavailable or unparseable"\n            if major is None\n            else f"PostgreSQL {major} not reviewed"',
                '    if major is None:\n        reason = (\n            "server_version_num unavailable or unparseable"\n            if major is None\n            else f"PostgreSQL {major} not reviewed"',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 M1 function owner authority not compared",
        [
            (
                "app/db/inspection_checks.py",
                '        "owner": owner,\n        "acl_is_default": row["acl_is_default"],',
                '        "acl_is_default": row["acl_is_default"],',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 M1 EXECUTE ACL not compared",
        [
            (
                "app/db/inspection_checks.py",
                '        "execute_acl": _execute_acl(row),\n',
                "",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 M1 effective executors not compared",
        [
            (
                "app/db/inspection_checks.py",
                '        "effective_executors": executors if definer else None,\n',
                "",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 M2 trigger owner authority not compared",
        [
            (
                "app/db/inspection_checks.py",
                '        "owner": owner,\n        "function": (row["function_schema"], row["function_name"]),',
                '        "function": (row["function_schema"], row["function_name"]),',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 P1 function metadata check bypassed",
        [
            (
                "app/db/inspection_checks.py",
                "    problem = _function_metadata_problem(row)\n    if problem is not None:\n        return [Finding(section, subject",
                "    problem = None\n    if problem is not None:\n        return [Finding(section, subject",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 R7 Supabase facts gate ignored",
        [
            (
                "app/db/inspection_checks.py",
                '            "UNKNOWN" if facts is None else "INFO",',
                '            "INFO",',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 summary ignores the hook-roles section",
        [
            (
                "app/db/inspection_checks.py",
                "        RLS_AUTO_ENABLE_SECTION,\n        HOOK_ROLES_SECTION,\n        APPROVAL_RECORDS_SECTION,\n    )",
                "        RLS_AUTO_ENABLE_SECTION,\n        APPROVAL_RECORDS_SECTION,\n    )",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 R6 REPEATABLE READ not requested",
        [
            (
                "app/db/inspection.py",
                "        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ\n",
                "",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M-3 R6 REPEATABLE READ not confirmed",
        [
            (
                "app/db/inspection.py",
                '        if rows[0].get("isolation") != "repeatable read":',
                "        if False:",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M-3 M3 record values not compared",
        [
            (
                "app/db/approval_records.py",
                "                elif found[key] != value:",
                "                elif False:",
            ),
        ],
        "tests/test_approval_records.py",
    ),
    (
        "M-3 M3 self-approval accepted",
        [
            (
                "app/db/approval_records.py",
                "    elif record.reviewed_by.strip().lower() == record.approved_by.strip().lower():",
                "    elif False:",
            ),
        ],
        "tests/test_approval_records.py",
    ),
    (
        "M-3 M3 template counted as a record",
        [
            (
                "app/db/approval_records.py",
                '    text = _FENCE.sub("", decisions_text)',
                "    text = decisions_text",
            ),
        ],
        "tests/test_approval_records.py",
    ),
    (
        "M-3 H1 escalation to superusers not checked",
        [
            (
                "app/db/inspection_checks.py",
                "        for line in _superuser_paths(r, everyone[r], graph)",
                "        for line in ()",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 H1 mixed SET-then-inherit path ignored",
        [
            (
                "app/db/role_graph.py",
                '        privileges |= {x} | _reach(capabilities, x, "can_inherit")',
                "        privileges |= {x}",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 H1 SET escalation mislabelled as inheritance",
        [
            (
                "app/db/inspection_checks.py",
                "        if superuser in a.set_reachable:",
                "        if False:",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 H1 superuser controllers dropped",
        [
            (
                "app/db/role_graph.py",
                "        if other == name:\n            continue",
                "        if other == name or a.superuser:\n            continue",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 H1 executor mixed path ignored",
        [
            (
                "app/db/role_graph.py",
                "            or any(facts[x].inherited_execute for x in everyone[role].set_reachable)\n",
                "",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 M1 SET-reachable-superuser special case removed",
        [
            (
                "app/db/role_graph.py",
                "    via_superuser = tuple(sorted(x for x in set_reachable if graph.attributes[x].superuser))",
                "    via_superuser: tuple[str, ...] = ()",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 M1 superuser administration justification removed",
        [
            (
                "app/db/role_graph.py",
                "            if not (\n                capabilities[(name, superuser)].can_set and graph.attributes[superuser].superuser\n            ):",
                "            if False:",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 M1 administered closure widened to member-only chains",
        [
            (
                "app/db/role_graph.py",
                "    administered = frozenset().union(*(admin_direct(graph, h) for h in inherited | {name})) - {name}",
                '    administered = frozenset().union(*(admin_direct(graph, h) for h in _reach(capabilities, name, "is_member") | {name})) - {name}',
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 M1 administered subset cross-check removed",
        [
            (
                "app/db/role_graph.py",
                "    if not administered <= server_admin:",
                "    if False:",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 M2 invoker search_path check removed",
        [
            (
                "app/db/inspection_checks.py",
                '        findings.append(\n            _invoker_search_path_finding(\n                section, subject, row.get("function_config"), schema_privileges, pinned_search_path\n            )\n        )\n',
                "",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 M2 unpinned invoker treated as OK",
        [
            (
                "app/db/inspection_checks.py",
                '    if pinned_search_path is None:\n        return Finding(\n            section,\n            name,\n            "ATTENTION",',
                '    if pinned_search_path is None:\n        return Finding(\n            section,\n            name,\n            "OK",',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 M3 runtime record validation bypassed",
        [
            (
                "app/db/inspection.py",
                "    validated = validated_policy(env)  # M3: only approvals backed by valid DECISIONS.md records",
                '    _p = __import__("app.db.ddl_hook_policy", fromlist=["_"])\n    validated = __import__("app.db.approval_records", fromlist=["_"]).ValidatedPolicy(\n        _p.APPROVED_EVENT_TRIGGERS, _p.APPROVED_RLS_AUTO_ENABLE,\n        _p.SUPABASE_EVENT_TRIGGER_FACTS, (), True,\n    )',
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "M-3 M3 records section not required",
        [
            (
                "app/db/inspection_checks.py",
                "        HOOK_ROLES_SECTION,\n        APPROVAL_RECORDS_SECTION,\n    )",
                "        HOOK_ROLES_SECTION,\n    )",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 M3 unreadable decisions file treated as valid",
        [
            (
                "app/db/approval_records.py",
                '    if text is None:\n        return ValidatedPolicy((), None, None, (f"{problem}: every approval ignored",), True)',
                "    if text is None:\n        return ValidatedPolicy(tuple(triggers), function, facts, (), True)",
            ),
        ],
        "tests/test_approval_records.py",
    ),
    (
        "M-3 M3 repository containment check removed",
        [
            (
                "app/db/approval_records.py",
                "    if not resolved.is_relative_to(root):",
                "    if False:",
            ),
        ],
        "tests/test_approval_records.py",
    ),
    (
        "M-3 M3 decisions path from the working directory",
        [
            (
                "app/db/approval_records.py",
                'DECISIONS_PATH = REPOSITORY_ROOT / "docs" / "DECISIONS.md"',
                'DECISIONS_PATH = Path("docs") / "DECISIONS.md"',
            ),
        ],
        "tests/test_approval_records.py",
    ),
    (
        "M-3 M3 invalid facts record accepted",
        [
            (
                "app/db/approval_records.py",
                '        facts if facts is not None and not per_entry["Supabase event-trigger facts"] else None',
                "        facts",
            ),
        ],
        "tests/test_approval_records.py",
    ),
    (
        "M-3 L1 exact comparison reverted to substring",
        [
            (
                "app/db/approval_records.py",
                "                elif found[key] != value:",
                "                elif value not in found[key]:",
            ),
        ],
        "tests/test_approval_records.py",
    ),
    (
        "M-3 L2 trigger function cross-check removed",
        [
            (
                "app/db/inspection_checks.py",
                "    identity = _function_identity_finding(label, row, function_details.get(key))",
                "    identity = None",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 L3 implicit pg_database_owner options changed",
        [
            (
                "app/db/role_graph.py",
                "_IMPLICIT_DATABASE_OWNER_OPTIONS = (True, True, False)",
                "_IMPLICIT_DATABASE_OWNER_OPTIONS = (False, False, False)",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 L3 incomplete executor rows accepted",
        [
            (
                "app/db/role_graph.py",
                "    if set(facts) != set(graph.attributes):",
                "    if False:",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 L3 executor signature check removed",
        [
            (
                "app/db/role_graph.py",
                '        if row.get("identity_arguments") != identity_arguments:',
                "        if False:",
            ),
        ],
        "tests/test_role_graph.py",
    ),
    (
        "M-3 L3 duplicate approval anchors accepted",
        [
            (
                "app/db/approval_records.py",
                "        if anchor in blocks:",
                "        if False:",
            ),
        ],
        "tests/test_approval_records.py",
    ),
    (
        "M-3 N1 superuser label lost",
        [
            (
                "app/db/inspection_checks.py",
                '    if a.superuser:  # session_administered None here means "every role", not "none"',
                "    if False:",
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M-3 N3 facts coverage of DDL-executing roles not checked",
        [
            (
                "app/db/approval_records.py",
                "        if sorted(roles) != expected:",
                "        if False:",
            ),
        ],
        "tests/test_approval_records.py",
    ),
    (
        "L-3P2 require_auth removed from the enforced connection arguments",
        [
            (
                "app/db/engine.py",
                '    "require_auth": REQUIRED_AUTH,\n}',
                "}",
            ),
        ],
        "tests/test_db_engine.py tests/test_app_engine.py tests/test_tls_probe.py tests/test_inspection.py tests/test_probe_auth_runtime.py",
    ),
    (
        "L-3P2 SCRAM requirement weakened to SCRAM or MD5",
        [
            (
                "app/db/engine.py",
                'REQUIRED_AUTH = "scram-sha-256"',
                'REQUIRED_AUTH = "scram-sha-256,md5"',
            ),
        ],
        "tests/test_db_engine.py tests/test_app_engine.py tests/test_tls_probe.py tests/test_inspection.py tests/test_probe_auth_runtime.py",
    ),
    (
        "L-3P2 PGREQUIREAUTH not refused",
        [
            (
                "app/db/engine.py",
                '    "PGSYSCONFDIR",\n    "PGREQUIREAUTH",\n',
                '    "PGSYSCONFDIR",\n',
            ),
        ],
        "tests/test_db_engine.py tests/test_app_engine.py",
    ),
    (
        "L-3P2 pre-connect guard skips the enforced-argument check",
        [
            (
                "app/db/engine.py",
                "            if cparams.get(key) != value:\n",
                "            if False:\n",
            ),
        ],
        "tests/test_db_engine.py tests/test_app_engine.py",
    ),
    (
        "L-3P2 channel_binding forced to require",
        [
            (
                "app/db/engine.py",
                '    "require_auth": REQUIRED_AUTH,\n}',
                '    "require_auth": REQUIRED_AUTH,\n    "channel_binding": "require",\n}',
            ),
        ],
        "tests/test_db_engine.py tests/test_app_engine.py tests/test_tls_probe.py tests/test_inspection.py tests/test_probe_auth_runtime.py",
    ),
    (
        "L-3P2 channel_binding forced to disable",
        [
            (
                "app/db/engine.py",
                '    "require_auth": REQUIRED_AUTH,\n}',
                '    "require_auth": REQUIRED_AUTH,\n    "channel_binding": "disable",\n}',
            ),
        ],
        "tests/test_db_engine.py tests/test_app_engine.py tests/test_tls_probe.py tests/test_inspection.py tests/test_probe_auth_runtime.py",
    ),
    (
        "L-3P2 inspection TLS check ignores require_auth",
        [
            (
                "app/db/inspection.py",
                '    if kwargs.get("require_auth") != require_auth:\n',
                "    if False:\n",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "L-3P2 inspection TLS check accepts any expected requirement",
        [
            (
                "app/db/inspection.py",
                "    if require_auth not in (REQUIRED_AUTH, NEGATIVE_REQUIRE_AUTH):\n",
                "    if False:\n",
            ),
        ],
        "tests/test_inspection.py",
    ),
    (
        "L-3P2 negative-probe require_auth=none exception removed",
        [
            (
                "app/db/inspection.py",
                "                require_auth=NEGATIVE_REQUIRE_AUTH,\n",
                "",
            ),
        ],
        "tests/test_inspection.py::test_tls_probes_pass_when_both_negative_probes_are_refused",
    ),
]
