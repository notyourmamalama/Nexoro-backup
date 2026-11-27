"""Stage 1.2a security mutations (bootstrap SQL, SCRAM, tool, catalog, probes). Data only: see run.py and README.md."""

# ruff: noqa: E501

MUTATIONS: list[tuple[str, list[tuple[str, str, str]], str]] = [
    (
        "D6 per-schema default privileges",
        [
            (
                "app/db/bootstrap_sql.py",
                '"ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC",',
                'f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema_list} REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC",',
            ),
        ],
        "tests/test_bootstrap_sql.py",
    ),
    (
        "D6 owner SET LOCAL ROLE removed",
        [
            (
                "app/db/bootstrap_sql.py",
                '        Statement(f"act as {owner}", f"SET LOCAL ROLE {owner}"),\n',
                "",
            ),
        ],
        "tests/test_bootstrap_sql.py",
    ),
    (
        "postgres INHERITs owner roles",
        [
            (
                "app/db/bootstrap_sql.py",
                "WITH INHERIT FALSE, SET TRUE",
                "WITH INHERIT TRUE, SET TRUE",
            ),
        ],
        "tests/test_bootstrap_sql.py",
    ),
    (
        "R1 verifier literal in CREATE ROLE",
        [
            (
                "app/db/bootstrap_sql.py",
                'f"CONNECTION LIMIT {int(config.connection_limit)}",',
                "f\"CONNECTION LIMIT {int(config.connection_limit)} PASSWORD '{verifier.get_secret_value()}'\",",
            ),
        ],
        "tests/test_bootstrap_sql.py",
    ),
    (
        "D4 connection limit no longer required",
        [
            ("app/db/bootstrap_sql.py", "if config.connection_limit is None:", "if False:"),
        ],
        "tests/test_bootstrap_sql.py",
    ),
    (
        "app USAGE on every schema incl. migrations",
        [
            (
                "app/db/bootstrap_sql.py",
                "        if schema in APP_USAGE_SCHEMAS:\n            block",
                "        if True:\n            block",
            ),
        ],
        "tests/test_bootstrap_sql.py",
    ),
    (
        "setter error masking removed",
        [
            ("app/db/bootstrap_sql.py", '"EXCEPTION WHEN OTHERS OR query_canceled THEN\\n"', '""'),
        ],
        "tests/test_bootstrap_sql.py",
    ),
    (
        "query_canceled no longer caught",
        [
            (
                "app/db/bootstrap_sql.py",
                "EXCEPTION WHEN OTHERS OR query_canceled THEN",
                "EXCEPTION WHEN OTHERS THEN",
            ),
        ],
        "tests/test_bootstrap_sql.py",
    ),
    (
        "format() with %I/%L back in setter",
        [
            (
                "app/db/bootstrap_sql.py",
                "f\"  EXECUTE 'ALTER ROLE ' || quote_ident('{APP_ROLE}') || ' PASSWORD ' \"\n        \"|| quote_literal(verifier);\\n\"",
                "f\"  EXECUTE format('ALTER ROLE %I PASSWORD %L', '{APP_ROLE}', verifier);\\n\"",
            ),
        ],
        "tests/test_bootstrap_sql.py tests/test_bootstrap_driver_path.py",
    ),
    (
        "server-side verifier check removed",
        [
            (
                "app/db/bootstrap_sql.py",
                "f\"  IF verifier IS NULL OR verifier !~ '{VERIFIER_REGEX}' THEN\\n\"",
                'f"  IF verifier IS NULL THEN\\n"',
            ),
        ],
        "tests/test_bootstrap_sql.py",
    ),
    (
        "setter not dropped",
        [
            (
                "app/db/bootstrap_sql.py",
                '        Statement("drop password setter", f"DROP FUNCTION {APP_LOGIN_SETTER_FN}(text)"),\n',
                "",
            ),
        ],
        "tests/test_bootstrap_sql.py",
    ),
    (
        "SCRAM StoredKey not hashed",
        [
            (
                "app/db/scram.py",
                "stored_key = hashlib.sha256(client_key).digest()",
                "stored_key = client_key",
            ),
        ],
        "tests/test_scram.py",
    ),
    (
        "SCRAM min length removed",
        [
            ("app/db/scram.py", "if len(raw) < min_length:", "if False:"),
        ],
        "tests/test_scram.py",
    ),
    (
        "SCRAM SASLprep guard removed",
        [
            (
                "app/db/scram.py",
                "if _PRINTABLE_ASCII_NO_SPACE.fullmatch(raw) is None:",
                "if False:",
            ),
        ],
        "tests/test_scram.py",
    ),
    (
        "verifier regex: any base64 length",
        [
            (
                "app/db/scram.py",
                "([A-Za-z0-9+/]{43}=):([A-Za-z0-9+/]{43}=)$",
                "([A-Za-z0-9+/]+={0,2}):([A-Za-z0-9+/]+={0,2})$",
            ),
        ],
        "tests/test_scram.py",
    ),
    (
        "salt length: any >= 16 again",
        [
            (
                "app/db/scram.py",
                "if len(salt_bytes) != SALT_BYTES:",
                "if len(salt_bytes) < SALT_BYTES:",
            ),
        ],
        "tests/test_scram.py",
    ),
    (
        "regex uses backslash escape again",
        [
            ("app/db/scram.py", '"^SCRAM-SHA-256[$]', '"^SCRAM-SHA-256\\\\$'),
        ],
        "tests/test_bootstrap_sql.py",
    ),
    (
        "confirm-ref check removed",
        [
            (
                "app/db/bootstrap.py",
                "if mutating and confirm_ref != settings.supabase_project_ref:",
                "if False:",
            ),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "--allow-dev check removed",
        [
            ("app/db/bootstrap.py", "if mutating and not allow_dev:", "if False:"),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "test isolation guard bypassed",
        [
            (
                "app/db/bootstrap.py",
                "guarded = require_test_database(backend_dir)  # Part C guard",
                "guarded = settings",
            ),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "teardown allowed on dev",
        [
            (
                "app/db/bootstrap.py",
                'if kind != "test":\n        raise BootstrapError("Refusing: teardown',
                'if False:\n        raise BootstrapError("Refusing: teardown',
            ),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "parameterless SQL placeholder-parsed again",
        [
            (
                "app/db/bootstrap.py",
                'conn.exec_driver_sql(statement.sql, execution_options={"no_parameters": True})',
                "conn.exec_driver_sql(statement.sql)",
            ),
        ],
        "tests/test_bootstrap_tool.py tests/test_bootstrap_driver_path.py",
    ),
    (
        "DB error raised inside except (chained)",
        [
            (
                "app/db/bootstrap.py",
                "            failure = (index, statement.label, _sqlstate(exc), _inner_failure(exc))\n            break",
                '            raise BootstrapError(f"Step {index} failed")',
            ),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "commit/connect errors not converted",
        [
            (
                "app/db/bootstrap.py",
                "        failure = _sqlstate(exc) or type(exc).__name__",
                "        raise",
            ),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "driver logs not quietened",
        [
            (
                "app/db/bootstrap.py",
                "        logger.setLevel(max(level, logging.WARNING))",
                "        pass",
            ),
        ],
        "tests/test_bootstrap_driver_path.py",
    ),
    (
        "apply precheck: existing roles ignored",
        [
            ("app/db/bootstrap.py", "if existing_roles:", "if False:"),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "apply outside a transaction",
        [
            (
                "app/db/bootstrap.py",
                "with quiet_driver_logs(), engine.connect() as conn, conn.begin():",
                "with quiet_driver_logs(), engine.connect() as conn:",
            ),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "teardown: non-empty ignored",
        [
            ("app/db/bootstrap.py", "if objects or functions or dependents:", "if False:"),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "teardown: pg_depend dependents ignored",
        [
            (
                "app/db/bootstrap.py",
                "if objects or functions or dependents:",
                "if objects or functions:",
            ),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "teardown: foreign ownership ignored",
        [
            ("app/db/bootstrap.py", "    if unexpected:\n", "    if False:\n"),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "teardown: membership check skipped",
        [
            ("app/db/bootstrap.py", "    if bad:\n", "    if False:\n"),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "verify not read-only",
        [
            (
                "app/db/bootstrap.py",
                "with quiet_driver_logs(), read_only_transaction(engine) as conn:",
                "with quiet_driver_logs(), engine.connect() as conn:",
            ),
        ],
        "tests/test_bootstrap_tool.py",
    ),
    (
        "catalog: postgres INHERIT tolerated",
        [
            ("app/db/catalog.py", 'not any(r["inherit_option"] for r in boot),', "True,"),
        ],
        "tests/test_catalog.py",
    ),
    (
        "catalog: schema-specific default counted as global",
        [
            (
                "app/db/catalog.py",
                'global_entries = [r for r in entries if r["namespace"] == 0]',
                "global_entries = entries",
            ),
        ],
        "tests/test_catalog.py",
    ),
    (
        "catalog: app USAGE allowed on migrations",
        [
            (
                "app/db/catalog.py",
                "        if schema in APP_USAGE_SCHEMAS:\n            allowed.add",
                "        if True:\n            allowed.add",
            ),
        ],
        "tests/test_catalog.py",
    ),
    (
        "probe: mismatch host not used",
        [
            (
                "app/db/tls_probe.py",
                '"host": MISMATCH_HOSTNAME if mode == "wrong_host" else admin.host,',
                '"host": admin.host,',
            ),
        ],
        "tests/test_tls_probe.py",
    ),
    (
        "probe: hostname accepted as hostaddr",
        [
            ("app/db/tls_probe.py", "ipaddress.ip_address(hostaddr)", "str(hostaddr)"),
        ],
        "tests/test_tls_probe.py",
    ),
    (
        "app URL uses admin username",
        [
            (
                "app/db/url.py",
                'username=f"{APP_ROLE}.{settings.supabase_project_ref}",',
                "username=admin.username,",
            ),
        ],
        "tests/test_app_engine.py",
    ),
    (
        "app engine skips libpq env check",
        [
            (
                "app/db/engine.py",
                '    check_libpq_environment()\n    options = engine_options(settings, backend_dir)\n    options["connect_args"]',
                '    options = engine_options(settings, backend_dir)\n    options["connect_args"]',
            ),
        ],
        "tests/test_app_engine.py",
    ),
    (
        "app engine pre-connect guard missing",
        [
            (
                "app/db/engine.py",
                "    engine = create_engine(build_app_url(settings, app_settings), **options)\n    _install_connect_guard(engine)\n",
                "    engine = create_engine(build_app_url(settings, app_settings), **options)\n",
            ),
        ],
        "tests/test_app_engine.py",
    ),
    (
        "timeout bounds not enforced",
        [
            ("app/db/bootstrap_config.py", "if not low <= ms <= high:", "if False:"),
        ],
        "tests/test_bootstrap_config.py tests/test_bootstrap_sql.py",
    ),
    (
        "timeout bound changed (doc drift)",
        [
            (
                "app/db/bootstrap_config.py",
                '"lock_timeout": (100, 60_000),',
                '"lock_timeout": (100, 120_000),',
            ),
        ],
        "tests/test_bootstrap_config.py",
    ),
    (
        "M2 bootstrap does not pin search_path",
        [
            (
                "app/db/bootstrap_sql.py",
                '        Statement("bound statement time", "SET LOCAL statement_timeout = \'60s\'"),\n        *pin_search_path(),\n',
                '        Statement("bound statement time", "SET LOCAL statement_timeout = \'60s\'"),\n',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M2 teardown does not pin search_path",
        [
            (
                "app/db/bootstrap_sql.py",
                '        Statement("bound lock wait", "SET LOCAL lock_timeout = \'5s\'"),\n        *pin_search_path(),\n    ]\n',
                '        Statement("bound lock wait", "SET LOCAL lock_timeout = \'5s\'"),\n    ]\n',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M2 bootstrap pins search_path only after the first DDL statement",
        [
            (
                "app/db/bootstrap_sql.py",
                '        Statement("bound statement time", "SET LOCAL statement_timeout = \'60s\'"),\n        *pin_search_path(),\n    ]\n    for owner in OWNER_ROLES:\n        statements.append(\n            Statement(f"create {owner}", f"CREATE ROLE {owner} NOLOGIN {_ROLE_ATTRIBUTES}")\n        )\n',
                '        Statement("bound statement time", "SET LOCAL statement_timeout = \'60s\'"),\n    ]\n    for owner in OWNER_ROLES:\n        statements.append(\n            Statement(f"create {owner}", f"CREATE ROLE {owner} NOLOGIN {_ROLE_ATTRIBUTES}")\n        )\n        statements.extend(pin_search_path())\n',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M2 pin outlives its transaction (SET, not SET LOCAL)",
        [
            (
                "app/db/bootstrap_sql.py",
                'f"SET LOCAL search_path = {BOOTSTRAP_PINNED_SEARCH_PATH}"',
                'f"SET search_path = {BOOTSTRAP_PINNED_SEARCH_PATH}"',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M2 pinned path searches pg_temp first",
        [
            (
                "app/db/ddl_hook_policy.py",
                'BOOTSTRAP_PINNED_SEARCH_PATH: Final[str | None] = "pg_catalog, pg_temp"',
                'BOOTSTRAP_PINNED_SEARCH_PATH: Final[str | None] = "pg_temp, pg_catalog"',
            ),
        ],
        "tests/test_inspection_event_triggers.py",
    ),
    (
        "M2 migration apply does not pin search_path",
        [
            (
                "app/db/migrate.py",
                "        *pin_search_path(),  # M2: transaction-local, before the first statement of any revision\n        *(s for revision in path for s in revision.upgrade()),\n",
                "        *(s for revision in path for s in revision.upgrade()),\n",
            ),
        ],
        "tests/test_migrate_runner.py tests/test_migrate_revisions.py",
    ),
    (
        "M2 migration rollback does not pin search_path",
        [
            (
                "app/db/migrate.py",
                "        *pin_search_path(),  # M2: transaction-local, before the first statement of any revision\n        *(s for revision in path for s in revision.downgrade()),\n",
                "        *(s for revision in path for s in revision.downgrade()),\n",
            ),
        ],
        "tests/test_migrate_runner.py tests/test_migrate_revisions.py",
    ),
    (
        "M2 migration apply pins search_path only after the revisions",
        [
            (
                "app/db/migrate.py",
                "        *pin_search_path(),  # M2: transaction-local, before the first statement of any revision\n        *(s for revision in path for s in revision.upgrade()),\n",
                "        *(s for revision in path for s in revision.upgrade()),\n        *pin_search_path(),\n",
            ),
        ],
        "tests/test_migrate_runner.py tests/test_migrate_revisions.py",
    ),
    (
        "M2 migration rollback pins search_path only after the revisions",
        [
            (
                "app/db/migrate.py",
                "        *pin_search_path(),  # M2: transaction-local, before the first statement of any revision\n        *(s for revision in path for s in revision.downgrade()),\n",
                "        *(s for revision in path for s in revision.downgrade()),\n        *pin_search_path(),\n",
            ),
        ],
        "tests/test_migrate_runner.py tests/test_migrate_revisions.py",
    ),
]
