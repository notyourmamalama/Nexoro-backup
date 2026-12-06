"""DS-1 migration SQL: structural checks and the Alembic revision, entirely offline.

THESE TESTS DO NOT EXECUTE SQL. They prove the text has the shape the design requires (owners,
grants, policies, function hardening, rollback symmetry) and that Alembic renders it. They are
tripwires against edits, not evidence of PostgreSQL behavior: that needs ``test_principal_live.py``
against a real server (see DECISIONS V12 to V15).
"""

import io
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg._queries import PostgresQuery
from psycopg.adapt import Transformer

from alembic import command
from app.core.env_files import BACKEND_DIR
from app.db import principal_context as ctx
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    APP_ROLE,
    AUTH_DEFINER_ROLE,
    OWNER_ROLE,
    SCHEMA_AUTH,
    SCHEMA_OWNERS,
    SEC_OWNER_ROLE,
    SUPABASE_API_ROLES,
)
from app.db.principal_sql import (
    LOOKUP_FUNCTIONS,
    POLICY_MEMBERSHIPS,
    POLICY_TENANTS,
    POLICY_USERS,
    REVISION,
    downgrade_statements,
    upgrade_statements,
)

NOBODY = ("PUBLIC", *SUPABASE_API_ROLES)
IDENTITY_TABLES = ("nexoro.users", "nexoro.tenants", "nexoro.memberships")


def with_roles(statements: list[Statement]) -> Iterator[tuple[str, Statement]]:
    """Pair each statement with the role in effect: ``postgres`` unless ``SET LOCAL ROLE``."""
    role = "postgres"
    for statement in statements:
        match = re.fullmatch(r"SET LOCAL ROLE (\w+)", statement.sql)
        if match:
            role = match.group(1)
        elif statement.sql == "RESET ROLE":
            role = "postgres"
        yield role, statement


UP = upgrade_statements()
DOWN = downgrade_statements()
UP_SQL = [s.sql for s in UP]
DOWN_SQL = [s.sql for s in DOWN]
ALL_UP = "\n".join(UP_SQL)
ALL_DOWN = "\n".join(DOWN_SQL)


def bodies() -> dict[str, str]:
    """Function name (qualified) -> its CREATE FUNCTION text."""
    found = {}
    for sql in UP_SQL:
        match = re.match(r"CREATE FUNCTION ([\w.]+)\(", sql)
        if match:
            found[match.group(1)] = sql
    return found


FUNCTIONS = bodies()
VERIFIER = FUNCTIONS["nexoro_sec.verified_principal"]


# --------------------------------------------------------------------------- text safety


@pytest.mark.parametrize("statement", [*UP, *DOWN], ids=lambda s: s.label)
def test_every_statement_is_safe_to_send_without_parameters(statement: Statement) -> None:
    for forbidden in FORBIDDEN_IN_PARAMETERLESS_SQL:
        assert forbidden not in statement.sql
    assert statement.params == ()
    # SQLAlchemy ``text()`` (what ``op.execute`` uses) must find no ``:name`` bind parameter.
    assert sqlalchemy.text(statement.sql)._bindparams == {}
    # And psycopg must not see a placeholder in it.
    converted = PostgresQuery(Transformer())
    converted.convert(statement.sql, None)
    assert converted.query.decode("utf-8") == statement.sql


def test_no_secret_value_or_environment_is_embedded() -> None:
    text = ALL_UP + ALL_DOWN
    for forbidden in ("PASSWORD", "password", "secret_key", "BEGIN PRIVATE", "service_role_key"):
        assert forbidden not in text


# --------------------------------------------------------------------------- ownership


def test_every_object_is_created_and_granted_by_its_owner() -> None:
    owners = {
        "nexoro_sec": SEC_OWNER_ROLE,
        "nexoro": OWNER_ROLE,
        SCHEMA_AUTH: AUTH_DEFINER_ROLE,
    }
    assert owners == {schema: SCHEMA_OWNERS[schema] for schema in owners}
    for role, statement in with_roles(UP):
        created = re.match(r"CREATE (?:TABLE|FUNCTION|POLICY \w+ ON) ([\w.]+)", statement.sql)
        if created:
            schema = created.group(1).split(".")[0]
            assert role == owners[schema], f"{statement.label}: created by {role}"
        altered = re.match(r"ALTER TABLE ([\w.]+) ", statement.sql)
        if altered:
            assert role == OWNER_ROLE, statement.label
        table_grant = re.match(r"(?:GRANT|REVOKE) .* ON (?:TABLE )?(nexoro\.\w+)", statement.sql)
        if table_grant:
            assert role == OWNER_ROLE, statement.label
        fn_grant = re.match(r"(?:GRANT|REVOKE) .* ON FUNCTION (\w+)\.", statement.sql)
        if fn_grant and fn_grant.group(1) in owners:
            assert role == owners[fn_grant.group(1)], statement.label


def test_the_pgcrypto_grants_and_the_prerequisite_check_run_before_any_role_switch() -> None:
    first_switch = next(i for i, s in enumerate(UP_SQL) if s.startswith("SET LOCAL ROLE"))
    before = UP_SQL[:first_switch]
    assert any("has_schema_privilege" in s and "to_regprocedure" in s for s in before)
    assert any(s.startswith("GRANT USAGE ON SCHEMA extensions TO nexoro_sec_owner") for s in before)
    assert any("GRANT EXECUTE ON FUNCTION extensions.hmac(bytea, bytea, text)" in s for s in before)


def test_the_effective_pgcrypto_access_is_checked_after_the_grants() -> None:
    """A GRANT without grant option only warns (no error). Supabase's ACLs on ``extensions`` are
    not documented, so the migration verifies the privilege it actually ends up with."""
    grant = next(
        i for i, s in enumerate(UP_SQL) if s.startswith("GRANT EXECUTE ON FUNCTION extensions")
    )
    check = next(i for i, s in enumerate(UP_SQL) if "cannot use pgcrypto hmac" in s)
    first_switch = next(i for i, s in enumerate(UP_SQL) if s.startswith("SET LOCAL ROLE"))
    assert grant < check < first_switch
    flat = " ".join(UP_SQL[check].split())  # the SQL wraps lines; compare without the wrapping
    assert (
        "has_function_privilege( 'nexoro_sec_owner', 'extensions.hmac(bytea, bytea, text)', "
        "'EXECUTE')" in flat
    )
    assert "has_schema_privilege('nexoro_sec_owner', 'extensions', 'USAGE')" in flat


def test_every_role_switch_is_undone() -> None:
    depth = 0
    for sql in UP_SQL + DOWN_SQL:
        if sql.startswith("SET LOCAL ROLE"):
            assert depth == 0
            depth = 1
        elif sql == "RESET ROLE":
            assert depth == 1
            depth = 0
    assert depth == 0


# --------------------------------------------------------------------------- the role is narrow


def test_no_privileged_attribute_and_no_new_role_is_created_here() -> None:
    for text in (ALL_UP, ALL_DOWN):
        for forbidden in ("BYPASSRLS", "SUPERUSER", "CREATE ROLE", "ALTER ROLE", "CASCADE"):
            assert (
                forbidden not in text.upper()
                or forbidden == "SUPERUSER"
                and "NOSUPERUSER" in text.upper()
            )
    assert "CASCADE" not in ALL_UP.upper() and "CASCADE" not in ALL_DOWN.upper()


def test_the_lookup_role_gets_only_column_level_select_on_the_identity_tables() -> None:
    grants = [s for s in UP_SQL if s.startswith("GRANT SELECT")]
    assert len(grants) == 3
    for sql in grants:
        assert re.fullmatch(
            r"GRANT SELECT \([a-z_, ]+\) ON nexoro\.\w+ TO nexoro_auth_definer", sql
        )
    # No write privilege, no table-wide privilege, no GRANT OPTION, to anyone, anywhere.
    for sql in UP_SQL:
        if sql.startswith("GRANT"):
            assert not re.search(
                r"INSERT|UPDATE|DELETE|TRUNCATE|REFERENCES|TRIGGER|ALL PRIVILEGES", sql
            )
            assert "WITH GRANT OPTION" not in sql
            assert not re.search(r"ON (TABLE )?nexoro\.\w+ TO", sql) or re.match(
                r"GRANT SELECT \(", sql
            )


def test_nothing_is_ever_granted_to_public_or_the_supabase_api_roles() -> None:
    for sql in UP_SQL:
        if sql.startswith("GRANT"):
            targets = sql.split(" TO ", 1)[1]
            for role in NOBODY:
                assert not re.search(rf"\b{role}\b", targets), sql


def test_the_application_role_gets_execute_on_the_three_lookups_and_nothing_else() -> None:
    grants = [s for s in UP_SQL if re.search(rf"TO {APP_ROLE}\b", s)]
    assert sorted(grants) == sorted(
        f"GRANT EXECUTE ON FUNCTION {fn} TO {APP_ROLE}" for fn in LOOKUP_FUNCTIONS
    )
    for sql in UP_SQL:  # in particular: not the verifier, not the key table, not the tables
        if "verified_principal" in sql or "context_keys" in sql or "nexoro." in sql:
            assert f"TO {APP_ROLE}" not in sql


def test_the_verifier_is_executable_by_the_lookup_role_only() -> None:
    grants = [s for s in UP_SQL if s.startswith("GRANT EXECUTE ON FUNCTION nexoro_sec.verified")]
    targets = sorted(re.search(r" TO (\w+)$", g).group(1) for g in grants)  # type: ignore[union-attr]
    # the lookup role (permanent) and the table owner (temporary, revoked below)
    assert targets == sorted([AUTH_DEFINER_ROLE, OWNER_ROLE])


def test_the_temporary_owner_grants_are_revoked_in_the_same_migration_by_the_same_grantor() -> None:
    temp = [(r, s.sql) for r, s in with_roles(UP) if f"TO {OWNER_ROLE}" in s.sql]
    revokes = [(r, s.sql) for r, s in with_roles(UP) if f"FROM {OWNER_ROLE}" in s.sql]
    assert len(temp) == len(revokes) == 2
    assert {r for r, _ in temp} == {r for r, _ in revokes} == {SEC_OWNER_ROLE}
    last_grant = max(UP_SQL.index(s) for _, s in temp)
    assert all(UP_SQL.index(s) > last_grant for _, s in revokes)
    # The policies that need the grant are created in between.
    assert last_grant < min(i for i, s in enumerate(UP_SQL) if s.startswith("CREATE POLICY"))
    assert max(i for i, s in enumerate(UP_SQL) if s.startswith("CREATE POLICY")) < min(
        UP_SQL.index(s) for _, s in revokes
    )


# --------------------------------------------------------------------------- RLS


def test_every_identity_table_has_rls_enabled_and_forced_and_no_public_access() -> None:
    for table in IDENTITY_TABLES:
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in UP_SQL
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in UP_SQL
    revoke = next(s for s in UP_SQL if s.startswith("REVOKE ALL ON TABLE nexoro.users"))
    for table in IDENTITY_TABLES:
        assert table in revoke
    for role in NOBODY:
        assert role in revoke


def test_the_signing_key_table_has_no_rls_trap_and_no_grants() -> None:
    # FORCE RLS without a policy would lock the owner out of its own keys; nobody else has access.
    assert not any("context_keys" in s and "ROW LEVEL SECURITY" in s for s in UP_SQL)
    assert any(
        s.startswith("REVOKE ALL ON TABLE nexoro_sec.context_keys FROM PUBLIC") for s in UP_SQL
    )
    assert not any(s.startswith("GRANT") and "context_keys" in s for s in UP_SQL)


def test_policies_are_read_only_role_scoped_and_bound_to_the_verified_principal() -> None:
    policies = [s for s in UP_SQL if s.startswith("CREATE POLICY")]
    assert len(policies) == 3
    assert {re.match(r"CREATE POLICY (\w+) ", p).group(1) for p in policies} == {  # type: ignore[union-attr]
        POLICY_USERS,
        POLICY_MEMBERSHIPS,
        POLICY_TENANTS,
    }
    for policy in policies:
        assert "FOR SELECT" in policy and f"TO {AUTH_DEFINER_ROLE}" in policy
        assert "nexoro_sec.verified_principal()" in policy
        assert "USING (true)" not in policy.lower() and "WITH CHECK" not in policy
        assert not re.search(r"FOR (ALL|INSERT|UPDATE|DELETE)|TO PUBLIC", policy)
    by_table = {re.search(r" ON (nexoro\.\w+)", p).group(1): p for p in policies}  # type: ignore[union-attr]
    assert "id = (SELECT nexoro_sec.verified_principal())" in by_table["nexoro.users"]
    assert "user_id = (SELECT nexoro_sec.verified_principal())" in by_table["nexoro.memberships"]
    assert "FROM nexoro.memberships" in by_table["nexoro.tenants"]


def test_no_policy_refers_to_a_table_that_refers_back_which_would_recurse() -> None:
    refs = {
        "nexoro.users": set(),
        "nexoro.memberships": set(),
        "nexoro.tenants": {"nexoro.memberships"},
    }
    for policy in (s for s in UP_SQL if s.startswith("CREATE POLICY")):
        table = re.search(r" ON (nexoro\.\w+)", policy).group(1)  # type: ignore[union-attr]
        used = set(re.findall(r"(?:FROM|JOIN) (nexoro\.\w+)", policy)) - {table}
        assert used == refs[table]
    # memberships (the table tenants depends on) refers to nothing: the graph has no cycle.


# --------------------------------------------------------------------------- the functions


def test_there_are_exactly_the_four_expected_functions_with_the_right_names() -> None:
    assert sorted(FUNCTIONS) == [
        "nexoro_auth.get_active_user",
        "nexoro_auth.list_active_memberships",
        "nexoro_auth.resolve_membership",
        "nexoro_sec.verified_principal",
    ]
    assert sorted(f.split("(")[0] for f in LOOKUP_FUNCTIONS) == sorted(
        n for n in FUNCTIONS if n.startswith("nexoro_auth.")
    )


@pytest.mark.parametrize("name", sorted(FUNCTIONS))
def test_every_function_is_hardened(name: str) -> None:
    sql = FUNCTIONS[name]
    assert "LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$" in sql
    assert sql.count("pg_temp") == 1  # pg_temp is last and appears once
    assert not re.search(
        r"\bEXECUTE\b|\bformat\(|quote_|\bdo\b", re.sub(r"'[^']*'", "''", sql), re.I
    )
    assert "SECURITY INVOKER" not in sql and "$$" not in sql
    # Every table is schema-qualified.
    for table in re.findall(r"(?<!DISTINCT )\b(?:FROM|JOIN) ([\w.]+)", sql):
        assert "." in table, f"{name}: unqualified relation {table}"
    # Every function call is schema-qualified or a known SQL construct.
    stripped = re.sub(r"'[^']*'", "''", sql)
    for call in re.findall(r"(?<![\w.])([a-z_]\w*)\s*\(", stripped):
        assert call in {"in", "count", "create", "returns", "table"} or call.startswith(
            ("get_active", "resolve_", "list_active", "verified_")
        ), f"{name}: unqualified call {call}"


@pytest.mark.parametrize("name", sorted(n for n in FUNCTIONS if n.startswith("nexoro_auth.")))
def test_every_lookup_checks_the_principal_before_touching_any_table(name: str) -> None:
    sql = FUNCTIONS[name]
    verify = sql.index("nexoro_sec.verified_principal()")
    no_context = sql.index("IF v_principal IS NULL THEN\n    RETURN;")
    mismatch = sql.index("IF p_user_id IS DISTINCT FROM v_principal THEN")
    first_table = sql.index("FROM nexoro.")
    assert verify < no_context < mismatch < first_table
    assert "ERRCODE = '42501'" in sql[mismatch:first_table]
    # One query only, fixed columns, no SELECT *.
    assert sql.count("RETURN QUERY") == 1 and "SELECT *" not in sql and ".*" not in sql


@pytest.mark.parametrize("name", sorted(n for n in FUNCTIONS if n.startswith("nexoro_auth.")))
def test_lookups_return_only_active_users_active_memberships_and_active_tenants(name: str) -> None:
    sql = FUNCTIONS[name]
    if name.endswith("get_active_user"):
        assert "u.is_active" in sql and "u.id = p_user_id" in sql
        assert "is_platform_admin" in sql
    else:
        for condition in ("m.status = 'active'", "t.status = 'active'", "u.is_active"):
            assert condition in sql
        assert "m.user_id = p_user_id" in sql
    if name.endswith("resolve_membership"):
        assert "m.tenant_id = p_tenant_id" in sql


def test_each_lookup_has_revoke_then_grant_to_the_app_role_only() -> None:
    for fn in LOOKUP_FUNCTIONS:
        revoke = next(
            i for i, s in enumerate(UP_SQL) if s.startswith(f"REVOKE ALL ON FUNCTION {fn}")
        )
        grant = UP_SQL.index(f"GRANT EXECUTE ON FUNCTION {fn} TO {APP_ROLE}")
        created = next(
            i for i, s in enumerate(UP_SQL) if s.startswith(f"CREATE FUNCTION {fn.split('(')[0]}")
        )
        assert created < revoke < grant
        assert all(role in UP_SQL[revoke] for role in NOBODY)


# --------------------------------------------------------------------------- the verifier


@pytest.mark.parametrize(
    "required",
    [
        "pg_catalog.current_setting('app.ctx', true)",
        "IF v_token IS NULL OR v_token = '' THEN\n    RETURN NULL;",  # no context: NULL
        "pg_catalog.array_length(v_parts, 1) IS DISTINCT FROM 3",
        "v_parts[1] <> 'v1'",
        "v_payload->>'kind' IS DISTINCT FROM 'principal'",
        "k.status IN ('active', 'retiring')",  # a revoked key never verifies
        "pg_catalog.uuid_send(pg_catalog.gen_random_uuid())",  # the double-HMAC blinding value
        "extensions.hmac(",
        "'sha256'",
        "(v_payload->>'txid')::bigint IS DISTINCT FROM pg_catalog.txid_current()",
        "v_expires <= v_now",
        "v_expires > v_now + interval '60 seconds'",
        "pg_catalog.clock_timestamp()",
        "RETURN (v_payload->>'user_id')::uuid;",
        "EXCEPTION\n  WHEN OTHERS THEN\n    RAISE EXCEPTION 'principal context rejected'"
        " USING ERRCODE = '42501';",
    ],
)
def test_the_verifier_contains_every_required_check(required: str) -> None:
    assert required in VERIFIER


def test_the_verifier_masks_every_failure_as_one_fixed_42501() -> None:
    assert VERIFIER.count("RAISE EXCEPTION") == VERIFIER.count("'principal context rejected'")
    assert VERIFIER.count("USING ERRCODE = '42501'") == VERIFIER.count("RAISE EXCEPTION")
    # No token, key or claim is ever formatted into a message.
    for raise_statement in re.findall(r"RAISE EXCEPTION[^;]*;", VERIFIER):
        assert "v_" not in raise_statement and "||" not in raise_statement


def test_the_verifier_compares_signatures_through_a_double_hmac_not_directly() -> None:
    assert "v_given =" not in VERIFIER and "= v_given" not in VERIFIER
    assert "IS DISTINCT FROM extensions.hmac(v_given, v_blind, 'sha256')" in VERIFIER


def test_the_verifier_agrees_with_the_python_reference_implementation() -> None:
    assert f"'{ctx.TOKEN_VERSION}'" in VERIFIER
    assert f"'{ctx.KIND}'" in VERIFIER
    assert f"'{ctx.SETTING_NAME}'" in VERIFIER
    assert f"interval '{ctx.MAX_ACCEPTED_LIFETIME_SECONDS} seconds'" in VERIFIER
    assert ctx.LIFETIME_SECONDS * 2 == ctx.MAX_ACCEPTED_LIFETIME_SECONDS
    keys_table = next(s for s in UP_SQL if s.startswith("CREATE TABLE nexoro_sec.context_keys"))
    assert f"octet_length(secret) >= {ctx.MIN_KEY_BYTES}" in keys_table
    assert "'^[A-Za-z0-9._-]{1,64}$'" in keys_table  # the same shape ``ContextKey`` enforces
    assert "status IN ('active', 'retiring', 'revoked')" in keys_table
    assert {s.value for s in ctx.KeyStatus} == {"active", "retiring", "revoked"}


# --------------------------------------------------------------------------- the tables


def test_the_identity_tables_have_the_designed_constraints() -> None:
    sql = {s.label: s.sql for s in UP}
    assert "id uuid PRIMARY KEY" in sql["users"]
    assert "is_active boolean NOT NULL DEFAULT true" in sql["users"]
    assert "is_platform_admin boolean NOT NULL DEFAULT false" in sql["users"]  # never from a claim
    assert "status IN ('active', 'suspended')" in sql["tenants"]
    memberships = sql["memberships"]
    assert "role IN ('owner', 'member', 'viewer')" in memberships
    assert "status IN ('active', 'pending', 'suspended', 'revoked')" in memberships
    assert "PRIMARY KEY (user_id, tenant_id)" in memberships
    assert "REFERENCES nexoro.users (id)" in memberships
    assert "REFERENCES nexoro.tenants (id)" in memberships
    # Defaults and constants are schema-qualified; no unqualified function call in a DEFAULT.
    assert "DEFAULT pg_catalog.now()" in memberships and "DEFAULT now()" not in ALL_UP


# --------------------------------------------------------------------------- rollback


def test_rollback_drops_everything_the_upgrade_creates_and_nothing_else() -> None:
    created_tables = set(re.findall(r"^CREATE TABLE ([\w.]+)", ALL_UP, re.M))
    created_functions = set(re.findall(r"^CREATE FUNCTION ([\w.]+\([^)]*\))", ALL_UP, re.M))
    dropped_tables = set(re.findall(r"^DROP TABLE ([\w.]+)", ALL_DOWN, re.M))
    dropped_functions = {
        re.sub(r"\s+", "", f)
        for f in re.findall(r"^DROP FUNCTION ([\w.]+\([^)]*\))", ALL_DOWN, re.M)
    }
    assert created_tables == dropped_tables
    # Same set of function names created and dropped (the argument lists differ in spelling).
    assert {f.split("(")[0] for f in created_functions} == {
        f.split("(")[0] for f in dropped_functions
    }
    assert "nexoro_sec.verified_principal()" in dropped_functions
    assert dropped_functions >= {re.sub(r"\s+", "", f) for f in LOOKUP_FUNCTIONS}


def test_rollback_drops_every_policy_before_any_table() -> None:
    """Found by the live run: the tenants policy reads memberships, and memberships has a foreign
    key to tenants, so ``DROP TABLE`` fails in either order until the policies are gone."""
    created = re.findall(r"^CREATE POLICY (\w+) ON ([\w.]+)", ALL_UP, re.M)
    assert len(created) == 3
    first_table_drop = next(i for i, s in enumerate(DOWN_SQL) if s.startswith("DROP TABLE"))
    for name, table in created:
        drop = DOWN_SQL.index(f"DROP POLICY {name} ON {table}")
        assert drop < first_table_drop


def test_rollback_refuses_while_data_exists_and_before_dropping_anything() -> None:
    first_drop = next(i for i, s in enumerate(DOWN_SQL) if s.startswith("DROP"))
    identity_check = next(i for i, s in enumerate(DOWN_SQL) if "identity tables contain data" in s)
    assert identity_check < first_drop
    key_drop = next(i for i, s in enumerate(DOWN_SQL) if s.startswith("DROP TABLE nexoro_sec"))
    key_check = next(i for i, s in enumerate(DOWN_SQL) if "signing keys are loaded" in s)
    assert key_check < key_drop
    for table in IDENTITY_TABLES:  # the owner is subject to FORCE RLS, so FORCE goes off first
        assert DOWN_SQL.index(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY") < identity_check


def test_rollback_revokes_the_pgcrypto_grants_it_does_not_leave_behind() -> None:
    assert (
        "REVOKE EXECUTE ON FUNCTION extensions.hmac(bytea, bytea, text) FROM nexoro_sec_owner"
        in DOWN_SQL
    )
    assert "REVOKE USAGE ON SCHEMA extensions FROM nexoro_sec_owner" in DOWN_SQL
    for role, statement in with_roles(DOWN):
        if "extensions" in statement.sql:
            assert role == "postgres"  # the grantor of the upgrade


# --------------------------------------------------------------------------- the Alembic revision


def _config(out: io.StringIO) -> Config:
    return Config(str(BACKEND_DIR / "alembic.ini"), stdout=out)


def test_ds1_is_the_root_revision() -> None:
    script = ScriptDirectory.from_config(_config(io.StringIO()))
    assert REVISION == "ds1_0001"
    root = script.get_revision(REVISION)
    assert root is not None and root.down_revision is None
    assert len(REVISION) <= 32  # the alembic_version column is VARCHAR(32)


@pytest.mark.usefixtures("restore_logging")
def test_offline_upgrade_renders_every_statement_in_the_version_table_schema(
    capsys: pytest.CaptureFixture[str],
) -> None:
    command.upgrade(_config(io.StringIO()), REVISION, sql=True)
    rendered = capsys.readouterr().out
    assert "CREATE TABLE nexoro_migrations.alembic_version" in rendered
    for statement in UP:
        assert statement.sql in rendered, statement.label
    assert "INSERT INTO nexoro_migrations.alembic_version" in rendered
    assert rendered.count("SET LOCAL ROLE") == sum(s.startswith("SET LOCAL ROLE") for s in UP_SQL)


@pytest.mark.usefixtures("restore_logging")
def test_offline_downgrade_renders_every_rollback_statement(
    capsys: pytest.CaptureFixture[str],
) -> None:
    command.downgrade(_config(io.StringIO()), f"{REVISION}:base", sql=True)
    rendered = capsys.readouterr().out
    for statement in DOWN:
        assert statement.sql in rendered, statement.label
    assert "DELETE FROM nexoro_migrations.alembic_version" in rendered


def test_the_migration_file_runs_only_the_reviewed_statements() -> None:
    source = (BACKEND_DIR / "alembic" / "versions" / "ds1_0001_principal_lookup.py").read_text(
        encoding="utf-8"
    )
    assert source.count("op.execute(") == 2
    assert "upgrade_statements()" in source and "downgrade_statements()" in source
    assert "sa.text" not in source and 'f"' not in source and "format(" not in source


def test_online_migrations_remain_disabled() -> None:
    assert "ONLINE_MIGRATIONS_ENABLED = False" in (BACKEND_DIR / "alembic" / "env.py").read_text(
        encoding="utf-8"
    )
    assert Path(BACKEND_DIR / "alembic.ini").exists()


# ---------------------------------------------------------------- strict base64url, key boundary


def _verifier_sql() -> str:
    return next(s.sql for s in upgrade_statements() if s.label == "principal verifier")


def test_the_verifier_accepts_only_the_canonical_unpadded_base64url_spelling() -> None:
    """PostgreSQL's decode(..., 'base64') is lenient; the verifier must not inherit that."""
    sql = _verifier_sql()
    regex = "'^[A-Za-z0-9_-]+$'"
    assert sql.count(regex) == 2 and "v_parts[2] !~" in sql and "v_parts[3] !~" in sql
    assert sql.count("), 4) = 1") == 2  # a length of 4n+1 is not base64
    # Each part is decoded once and must re-encode to exactly the text that was given.
    assert sql.count("pg_catalog.decode(") == 2
    assert "pg_catalog.encode(v_raw, 'base64')" in sql
    assert "pg_catalog.encode(v_given, 'base64')" in sql
    assert "IS DISTINCT FROM v_parts[2]" in sql and "IS DISTINCT FROM v_parts[3]" in sql
    assert sql.count("pg_catalog.rtrim(") == 2 and sql.count("pg_catalog.chr(10)") == 2
    assert "\\" not in sql  # the migration's text rule: no backslash anywhere


def test_every_strictness_check_precedes_the_use_of_the_decoded_bytes() -> None:
    sql = _verifier_sql()
    order = [
        sql.index("v_parts[2] !~"),
        sql.index("v_raw := "),
        sql.index("IS DISTINCT FROM v_parts[2]"),
        sql.index("convert_from(v_raw"),
        sql.index("v_given := "),
        sql.index("IS DISTINCT FROM v_parts[3]"),
        sql.index("extensions.hmac("),
    ]
    assert order == sorted(order)
    reject = "RAISE EXCEPTION 'principal context rejected' USING ERRCODE = '42501'"
    assert sql.count(reject) >= 8  # every new check fails with the same fixed message


def test_the_signing_key_table_is_reachable_by_its_owner_only() -> None:
    statements = list(with_roles(upgrade_statements()))
    on_keys = [
        (role, s)
        for role, s in statements
        if "context_keys" in s.sql and "verified_principal" not in s.sql
    ]
    for role, statement in on_keys:
        assert role == SEC_OWNER_ROLE, statement.label  # nobody else creates, grants or checks it
        assert not statement.sql.lstrip().upper().startswith("GRANT"), statement.label
    labels = [s.label for _, s in on_keys]
    assert labels == [
        "signing keys table",
        "signing keys: nobody else",
        "signing keys: only the owner (asserted)",
    ]
    check = next(s.sql for _, s in on_keys if s.label.endswith("(asserted)"))
    assert "aclexplode(c.relacl)" in check and "a.grantee <> c.relowner" in check
    assert "attacl IS NOT NULL" in check and f"'{SEC_OWNER_ROLE}'::pg_catalog.regrole" in check
    assert "RAISE EXCEPTION" in check


def test_the_verifier_may_be_executed_by_the_lookup_role_only_and_that_is_asserted() -> None:
    labels = [s.label for s in upgrade_statements()]
    asserted = labels.index("verifier: owner and lookup role only (asserted)")
    # After the temporary grant to the table owner is revoked, before any lookup function exists.
    assert labels.index("revoke the temporary function grant") < asserted
    assert asserted < labels.index("lookup: get_active_user")
    check = next(
        s.sql
        for s in upgrade_statements()
        if s.label.endswith("(asserted)") and "verifier" in s.label
    )
    assert "aclexplode(p.proacl)" in check
    assert (
        "a.grantee <> p.proowner" in check and f"'{AUTH_DEFINER_ROLE}'::pg_catalog.regrole" in check
    )
    grants = [
        (role, s.sql)
        for role, s in with_roles(upgrade_statements())
        if s.sql.startswith("GRANT") and "verified_principal" in s.sql
    ]
    assert [g[1].split(" TO ")[-1] for g in grants] == [
        AUTH_DEFINER_ROLE,
        OWNER_ROLE,
    ]  # the 2nd is temporary
