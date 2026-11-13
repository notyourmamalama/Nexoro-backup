"""T-SQL1-T-SQL6 and the offline half of SEC-T8 (R1): the rendered bootstrap SQL. Offline."""

import re
from pathlib import Path

import pytest
from psycopg._queries import PostgresQuery  # psycopg's own query conversion (internal API)
from psycopg.adapt import Transformer
from pydantic import SecretStr

from app.db.bootstrap import RENDER_PLACEHOLDER_VERIFIER
from app.db.bootstrap_config import BootstrapConfig, bootstrap_config_from_mapping
from app.db.bootstrap_sql import (
    FORBIDDEN_IN_PARAMETERLESS_SQL,
    Statement,
    render_bootstrap,
    render_teardown,
)
from app.db.errors import DatabaseConfigError
from app.db.names import (
    ADMIN_DEFINER_ROLE,
    APP_ROLE,
    AUTH_DEFINER_ROLE,
    OWNER_ROLE,
    OWNER_ROLES,
    SCHEMA_MIGRATIONS,
    SCHEMA_OWNERS,
    SEC_OWNER_ROLE,
)
from app.db.scram import VERIFIER_REGEX, scram_sha256_verifier

FIXTURES = Path(__file__).parent / "fixtures"
PASSWORD = "synthetic-bootstrap-password-0123456789abcdef"
# A PASSWORD clause followed by a literal value (plain, E'', or dollar-quoted).
PASSWORD_LITERAL = re.compile(r"PASSWORD\s*(?:'[^'\s]|E'|\$)", re.IGNORECASE)


def _config(**overrides: str) -> BootstrapConfig:
    return bootstrap_config_from_mapping({"NEXORO_APP_CONNECTION_LIMIT": "7", **overrides})


def _statements(config: BootstrapConfig | None = None) -> list[Statement]:
    return render_bootstrap(config or _config(), RENDER_PLACEHOLDER_VERIFIER)


def _sql(config: BootstrapConfig | None = None) -> list[str]:
    return [s.sql for s in _statements(config)]


def _active_role_per_statement(sqls: list[str]) -> list[tuple[str, str]]:
    """Pair each statement with the role in effect when it runs (postgres unless SET LOCAL ROLE)."""
    role = "postgres"
    paired = []
    for sql in sqls:
        set_role = re.fullmatch(r"SET LOCAL ROLE (\w+)", sql)
        if set_role:
            role = set_role.group(1)
        elif sql == "RESET ROLE":
            role = "postgres"
        paired.append((role, sql))
    return paired


# ---- T-SQL1: golden snapshot ----


def test_rendered_bootstrap_matches_the_reviewed_snapshot() -> None:
    golden = (FIXTURES / "bootstrap_rendered.sql").read_text(encoding="utf-8").splitlines()
    rendered = "\n".join(s.redacted() for s in _statements()).splitlines()
    assert rendered == [line for line in golden if not line.startswith("-- ")]


def test_rendered_teardown_matches_the_reviewed_snapshot() -> None:
    golden = (FIXTURES / "teardown_rendered.sql").read_text(encoding="utf-8").splitlines()
    rendered = [s.redacted() for s in render_teardown()]
    assert rendered == [line for line in golden if not line.startswith("-- ")]


# ---- T-SQL2: default privileges done the only way that works ----


def test_no_per_schema_default_privileges_and_no_per_schema_public_revoke() -> None:
    for sql in _sql():
        if sql.startswith("ALTER DEFAULT PRIVILEGES"):
            assert " IN SCHEMA " not in sql, "per-schema REVOKE cannot remove built-in PUBLIC"


def test_every_default_privilege_statement_runs_as_a_nexoro_owner_role() -> None:
    adp = [(role, sql) for role, sql in _active_role_per_statement(_sql()) if "DEFAULT PRIV" in sql]
    assert adp, "default privileges must be set"
    assert {role for role, _ in adp} == set(OWNER_ROLES)
    for owner in OWNER_ROLES:
        mine = [sql for role, sql in adp if role == owner]
        assert "ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC" in mine
        assert "ALTER DEFAULT PRIVILEGES REVOKE USAGE ON TYPES FROM PUBLIC" in mine


# ---- T-SQL3: postgres / Supabase defaults are never touched ----


def test_no_statement_targets_defaults_of_postgres_or_supabase_roles() -> None:
    for role, sql in _active_role_per_statement(_sql()):
        assert "FOR ROLE" not in sql.upper()
        if "DEFAULT PRIVILEGES" in sql:
            assert role in OWNER_ROLES
            for foreign in ("postgres", "supabase_admin", "anon", "authenticated", "service_role"):
                assert foreign not in sql


# ---- T-SQL4: ownership and owner-scoped ACL changes ----


def test_schemas_are_created_with_the_approved_owners() -> None:
    created = {
        m.group(1): m.group(2)
        for sql in _sql()
        if (m := re.fullmatch(r"CREATE SCHEMA (\w+) AUTHORIZATION (\w+)", sql))
    }
    assert created == dict(SCHEMA_OWNERS)
    assert created["nexoro"] == OWNER_ROLE
    assert created[SCHEMA_MIGRATIONS] == OWNER_ROLE
    assert created["nexoro_sec"] == SEC_OWNER_ROLE
    assert created["nexoro_admin"] == ADMIN_DEFINER_ROLE
    assert created["nexoro_auth"] == AUTH_DEFINER_ROLE  # DS-1


def test_the_auth_definer_reads_only_the_schemas_the_lookup_needs() -> None:
    """DS-1: USAGE on ``nexoro`` (identity tables) and ``nexoro_sec`` (principal verifier), granted
    by each schema's owner; nothing on the migration or admin schemas, and nothing to PUBLIC."""
    granted = {
        m.group(1)
        for sql in _sql()
        if (m := re.fullmatch(rf"GRANT USAGE ON SCHEMA (\w+) TO {AUTH_DEFINER_ROLE}", sql))
    }
    assert granted == {"nexoro", "nexoro_sec"}
    assert not any(
        f"TO {AUTH_DEFINER_ROLE}" in s for s in _sql() if s.startswith("GRANT ") and " ON " not in s
    )


def test_schema_grants_and_revokes_run_as_the_schema_owner() -> None:
    for role, sql in _active_role_per_statement(_sql()):
        m = re.match(r"(?:GRANT|REVOKE) .* ON SCHEMA ([\w, ]+?) (?:TO|FROM) ", sql)
        if m:
            for schema in (s.strip() for s in m.group(1).split(",")):
                assert SCHEMA_OWNERS[schema] == role, f"{schema} changed by {role}"


def test_owner_roles_and_app_role_have_safe_attributes() -> None:
    creates = [sql for sql in _sql() if sql.startswith("CREATE ROLE")]
    assert len(creates) == 5  # three owner roles, the DS-1 lookup definer, and the login role
    for sql in creates:
        for attr in ("NOSUPERUSER", "NOCREATEDB", "NOCREATEROLE", "NOREPLICATION", "NOBYPASSRLS"):
            assert attr in sql
        assert "NOINHERIT" in sql
        if sql.startswith(f"CREATE ROLE {APP_ROLE} "):
            assert " LOGIN " in sql
        else:
            assert " NOLOGIN " in sql


def test_postgres_gets_set_but_not_inherit_on_owner_roles() -> None:
    grants = [sql for sql in _sql() if sql.startswith("GRANT ") and " TO postgres" in sql]
    assert grants == [f"GRANT {', '.join(OWNER_ROLES)} TO postgres WITH INHERIT FALSE, SET TRUE"]


# ---- T-SQL5: nexoro_app never joins a role; nothing on the migration schema ----


def test_app_role_is_never_granted_a_role_or_migration_access() -> None:
    for sql in _sql():
        if sql.startswith("GRANT ") and f"TO {APP_ROLE}" in sql:
            assert " ON " in sql, "nexoro_app must never receive a role membership"
            assert SCHEMA_MIGRATIONS not in sql
    usage = {
        m.group(1)
        for sql in _sql()
        if (m := re.fullmatch(rf"GRANT USAGE ON SCHEMA (\w+) TO {APP_ROLE}", sql))
    }
    assert usage == {"nexoro", "nexoro_sec", "nexoro_admin", "nexoro_auth"}


def test_supabase_api_roles_and_public_are_revoked_on_every_nexoro_schema() -> None:
    revoked = set()
    for sql in _sql():
        m = re.fullmatch(
            r"REVOKE ALL ON SCHEMA ([\w, ]+) FROM PUBLIC, anon, authenticated, service_role", sql
        )
        if m:
            revoked |= {s.strip() for s in m.group(1).split(",")}
    assert revoked == set(SCHEMA_OWNERS)


# ---- T-SQL6: D4 configuration ----


def test_connection_limit_must_be_configured_explicitly() -> None:
    try:
        render_bootstrap(bootstrap_config_from_mapping({}), RENDER_PLACEHOLDER_VERIFIER)
    except Exception as exc:  # broad on purpose: the exact type is asserted below
        caught: BaseException = exc
    else:
        pytest.fail("expected DatabaseConfigError; nothing was raised")
    assert type(caught) is DatabaseConfigError
    assert "NEXORO_APP_CONNECTION_LIMIT is not configured" in str(caught)


def test_configured_timeouts_and_limit_are_rendered() -> None:
    sql = _sql(
        _config(
            NEXORO_APP_CONNECTION_LIMIT="12",
            NEXORO_APP_STATEMENT_TIMEOUT="20s",
            NEXORO_APP_IDLE_IN_TRANSACTION_TIMEOUT="2min",
            NEXORO_APP_LOCK_TIMEOUT="750ms",
        )
    )
    assert any(s.endswith("CONNECTION LIMIT 12") for s in sql)
    assert f"ALTER ROLE {APP_ROLE} SET statement_timeout = '20s'" in sql
    assert f"ALTER ROLE {APP_ROLE} SET idle_in_transaction_session_timeout = '2min'" in sql
    assert f"ALTER ROLE {APP_ROLE} SET lock_timeout = '750ms'" in sql
    assert f"ALTER ROLE {APP_ROLE} SET search_path = ''" in sql


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("NEXORO_APP_CONNECTION_LIMIT", "0"),
        ("NEXORO_APP_CONNECTION_LIMIT", "101"),
        ("NEXORO_APP_CONNECTION_LIMIT", "ten"),
        ("NEXORO_APP_STATEMENT_TIMEOUT", "0s"),
        ("NEXORO_APP_STATEMENT_TIMEOUT", "10min"),  # above 300 s
        ("NEXORO_APP_STATEMENT_TIMEOUT", "15 s"),
        ("NEXORO_APP_STATEMENT_TIMEOUT", "15s'; DROP ROLE x; --"),
        ("NEXORO_APP_LOCK_TIMEOUT", "50ms"),  # below 100 ms
        ("NEXORO_APP_IDLE_IN_TRANSACTION_TIMEOUT", "11min"),
    ],
)
def test_out_of_bounds_or_malformed_settings_are_rejected(key: str, value: str) -> None:
    with pytest.raises(DatabaseConfigError) as info:
        bootstrap_config_from_mapping({"NEXORO_APP_CONNECTION_LIMIT": "7", key: value})
    assert value not in str(info.value)


# ---- SEC-T8 (offline half) / R1: no password and no verifier in any SQL text ----


def test_no_sql_text_contains_the_password_or_the_verifier() -> None:
    verifier = scram_sha256_verifier(PASSWORD)
    statements = render_bootstrap(_config(), verifier)
    for statement in statements:
        assert PASSWORD not in statement.sql
        assert verifier.get_secret_value() not in statement.sql
        assert verifier.get_secret_value() not in statement.redacted()
        assert not PASSWORD_LITERAL.search(statement.sql), statement.label
    create_app = [s.sql for s in statements if s.sql.startswith(f"CREATE ROLE {APP_ROLE} ")]
    assert create_app and "PASSWORD" not in create_app[0].upper()


def test_verifier_is_only_ever_a_bound_parameter_of_the_setter_call() -> None:
    verifier = scram_sha256_verifier(PASSWORD)
    parameterised = [s for s in render_bootstrap(_config(), verifier) if s.params]
    assert len(parameterised) == 1
    call = parameterised[0]
    assert call.sql == "SELECT pg_temp.nexoro_set_app_password(%s)"
    assert call.params == (verifier,)
    assert "[REDACTED]" in call.redacted()


def _setter_sql() -> str:
    return next(s for s in _sql() if s.startswith("CREATE FUNCTION pg_temp."))


def test_password_setter_is_session_temporary_masks_errors_and_is_dropped() -> None:
    sqls = _sql()
    create = _setter_sql()
    assert "SET search_path = pg_catalog, pg_temp" in create
    assert "SECURITY DEFINER" not in create.upper()  # runs with the caller's (postgres) privileges
    # OTHERS does not include query_canceled; an uncaught cancel would put the dynamic statement
    # (verifier included) into the error CONTEXT.
    assert "EXCEPTION WHEN OTHERS OR query_canceled THEN" in create
    assert "USING ERRCODE = 'P0001', DETAIL = 'sqlstate=' || SQLSTATE;" in create
    assert (
        "EXECUTE 'ALTER ROLE ' || quote_ident('nexoro_app') || ' PASSWORD ' "
        "|| quote_literal(verifier);" in create
    )
    # The setter is the last thing created and is dropped inside the same transaction.
    assert sqls[-3] == create
    assert sqls[-2] == "SELECT pg_temp.nexoro_set_app_password(%s)"
    assert sqls[-1] == "DROP FUNCTION pg_temp.nexoro_set_app_password(text)"


def test_server_side_check_uses_exactly_the_client_side_verifier_pattern() -> None:
    assert f"verifier IS NULL OR verifier !~ '{VERIFIER_REGEX}' THEN" in _setter_sql()
    assert VERIFIER_REGEX.startswith("^") and VERIFIER_REGEX.endswith("$")
    for char in ("\\", "'", "%"):
        assert char not in VERIFIER_REGEX


def test_parameterless_sql_has_no_placeholder_or_escape_characters() -> None:
    """'%' is a psycopg placeholder; a backslash depends on standard_conforming_strings."""
    for statements in (_statements(), render_teardown()):
        for statement in statements:
            if not statement.params:
                for char in FORBIDDEN_IN_PARAMETERLESS_SQL:
                    assert char not in statement.sql, statement.label


def test_psycopg_accepts_every_statement_as_the_tool_sends_it() -> None:
    """Parameterless: no vars (``no_parameters``); the setter call: one positional parameter,
    converted to a server-side ``$1`` placeholder so the value never enters the statement text."""
    verifier = scram_sha256_verifier(PASSWORD)
    for statement in render_bootstrap(_config(), verifier):
        query = PostgresQuery(Transformer())
        if statement.params:
            query.convert(statement.sql, tuple(p.get_secret_value() for p in statement.params))
            assert query.query == b"SELECT pg_temp.nexoro_set_app_password($1)"
            assert verifier.get_secret_value().encode() not in query.query
        else:
            query.convert(statement.sql, None)
            assert query.query == statement.sql.encode()


@pytest.mark.parametrize(
    ("sql", "is_literal"),
    [
        ("ALTER ROLE x PASSWORD 'SCRAM-SHA-256$1'", True),
        ("CREATE ROLE x PASSWORD E'abc'", True),
        ("ALTER ROLE x PASSWORD $$abc$$", True),
        ("ALTER ROLE x password 'pw'", True),
        ("EXECUTE 'ALTER ROLE ' || q || ' PASSWORD ' || quote_literal(v)", False),
        ("RAISE EXCEPTION 'setting the application role password failed'", False),
    ],
)
def test_password_literal_detector(sql: str, is_literal: bool) -> None:
    assert bool(PASSWORD_LITERAL.search(sql)) == is_literal


def test_statement_repr_never_shows_parameter_values() -> None:
    verifier = scram_sha256_verifier(PASSWORD)
    call = next(s for s in render_bootstrap(_config(), verifier) if s.params)
    assert verifier.get_secret_value() not in repr(call) + str(call) + call.redacted()


def test_plaintext_or_malformed_verifier_is_refused_before_rendering() -> None:
    with pytest.raises(DatabaseConfigError, match="SCRAM-SHA-256 verifier"):
        render_bootstrap(_config(), SecretStr(PASSWORD))
