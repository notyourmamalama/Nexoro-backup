"""Stage 1.1 security mutations (URL, engine TLS, guard, Alembic). Data only: see run.py and README.md."""

# ruff: noqa: E501

MUTATIONS: list[tuple[str, list[tuple[str, str, str]], str]] = [
    (
        "H1 interpolation re-enabled",
        [
            ("app/core/env_files.py", "interpolate=False", "interpolate=True"),
        ],
        "tests/test_env_isolation.py tests/test_db_guard.py",
    ),
    (
        "M1 ValueError no longer caught",
        [
            ("app/db/url.py", "except (ArgumentError, ValueError):", "except ArgumentError:"),
        ],
        "tests/test_db_url.py",
    ),
    (
        "M1 port range check removed",
        [
            ("app/db/url.py", "or not 1 <= int(port_part) <= 65535", ""),
        ],
        "tests/test_db_url.py",
    ),
    (
        "M2 keyword matching restored",
        [
            (
                "tests/conftest.py",
                'item.get_closest_marker("db") is not None',
                '"db" in item.keywords',
            ),
        ],
        "tests/test_conftest_hooks.py",
    ),
    (
        "Control-char check removed",
        [
            (
                "app/db/url.py",
                "if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):",
                "if False:",
            ),
        ],
        "tests/test_db_url.py",
    ),
    (
        "Direct db host re-allowed",
        [
            (
                "app/db/url.py",
                'r"^[a-z0-9-]+\\.pooler\\.supabase\\.com$"',
                'r"^(?:[a-z0-9-]+\\.pooler\\.supabase\\.com|db\\.[a-z0-9]+\\.supabase\\.co)$"',
            ),
        ],
        "tests/test_db_url.py",
    ),
    (
        "libpq env check disabled",
        [
            ("app/db/engine.py", "    if present:\n", "    if False:\n"),
        ],
        "tests/test_db_engine.py",
    ),
    (
        "gssencmode not enforced",
        [
            ("app/db/engine.py", '"gssencmode": "disable",', ""),
        ],
        "tests/test_db_engine.py",
    ),
    (
        "CA parsing replaced by header check",
        [
            (
                "app/db/engine.py",
                'if context.cert_store_stats().get("x509_ca", 0) < 1:',
                "if False:",
            ),
        ],
        "tests/test_db_engine.py",
    ),
    (
        "Guard loads whole dev file again",
        [
            (
                "app/db/guard.py",
                'dev_ref = read_env_value("dev", "SUPABASE_PROJECT_REF", backend_dir)',
                'dev_ref = read_env_file("dev", backend_dir).get("SUPABASE_PROJECT_REF", "")',
            ),
        ],
        "tests/test_db_guard.py",
    ),
    (
        "Fixture gate removed",
        [
            (
                "tests/conftest.py",
                '    if not request.config.getoption("--run-db"):\n        pytest.fail("test_database_settings requires --run-db")\n',
                "",
            ),
        ],
        "tests/test_conftest_hooks.py",
    ),
    (
        "Alembic online block removed",
        [
            (
                "alembic/env.py",
                "\nONLINE_MIGRATIONS_ENABLED = False\n",
                "\nONLINE_MIGRATIONS_ENABLED = True\n",
            ),
        ],
        "tests/test_alembic_config.py",
    ),
    (
        "prepend_sys_path back to cwd",
        [
            ("alembic.ini", "prepend_sys_path = %(here)s", "prepend_sys_path = ."),
        ],
        "tests/test_alembic_config.py",
    ),
]
