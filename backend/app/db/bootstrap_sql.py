"""SQL renderer for the Stage 1.2 database bootstrap and its test-only teardown.

Design (approved revised Stage 1.2 plan, decisions D2, D3, D4, D6, D7):

- Five roles: owner roles ``nexoro_owner``, ``nexoro_sec_owner``, ``nexoro_admin_definer`` and
  (DS-1) ``nexoro_auth_definer`` (NOLOGIN, NOBYPASSRLS) and the login role ``nexoro_app``
  (NOBYPASSRLS, no role membership, ever). ``nexoro_auth_definer`` additionally gets USAGE on
  ``nexoro`` and ``nexoro_sec`` (granted by their owners) so its lookup functions can read the
  identity tables and call the principal verifier.
- ``postgres`` may ``SET ROLE`` to the owner roles (``INHERIT FALSE, SET TRUE``); it never inherits
  their privileges implicitly.
- Four schemas created ``AUTHORIZATION`` their owner. Schema ACLs are corrected and default
  privileges set **while acting as each owner** (``SET LOCAL ROLE``): a REVOKE only removes grants
  made by the current role, and default privileges belong to the role that creates objects.
- Default privileges are **global per Nexoro owner role** (``ALTER DEFAULT PRIVILEGES REVOKE EXECUTE
  ON FUNCTIONS FROM PUBLIC`` / ``USAGE ON TYPES``): PostgreSQL's built-in PUBLIC defaults cannot be
  removed per schema. No statement uses ``FOR ROLE`` and no default privilege of ``postgres`` or
  any Supabase role is modified.
- ``nexoro_app`` gets USAGE on ``nexoro``, ``nexoro_sec``, ``nexoro_admin`` and ``nexoro_auth``
  only; nothing on ``nexoro_migrations`` (MIG-T1).

Password handling (requirement R1 and the Stage 1.2a logging investigation): **no SQL text contains
the password or its SCRAM verifier**. ``CREATE ROLE nexoro_app`` has no PASSWORD clause. The
verifier is passed as a server-side bound parameter to a session-temporary function (``pg_temp``)
that runs the ``ALTER ROLE ... PASSWORD`` dynamically and masks any error, and is dropped in the
same transaction. The dynamic statement still contains the verifier *inside the server*: nested-
statement auditing (pgaudit), ``pg_stat_statements.track = all`` or parameter logging of the top-
level call would expose it. That is BLOCKED pending live evidence (Stage 1.2a review report).

Every identifier is a fixed constant from ``app.db.names``; nothing is taken from input.
"""

from dataclasses import dataclass, field

from pydantic import SecretStr

from app.db.bootstrap_config import BootstrapConfig
from app.db.ddl_hook_policy import BOOTSTRAP_PINNED_SEARCH_PATH
from app.db.errors import DatabaseConfigError
from app.db.names import (
    ALL_NEXORO_ROLES,
    APP_ROLE,
    APP_USAGE_SCHEMAS,
    AUTH_DEFINER_ROLE,
    AUTH_DEFINER_USAGE_SCHEMAS,
    BOOTSTRAP_ROLE,
    OWNER_ROLES,
    SCHEMA_OWNERS,
    SUPABASE_API_ROLES,
)
from app.db.scram import VERIFIER_REGEX, is_scram_verifier

APP_LOGIN_SETTER_FN = "pg_temp.nexoro_set_app_password"

_ROLE_ATTRIBUTES = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT"

# Characters that must never occur in SQL text sent without bound parameters: '%' would be parsed
# as a psycopg placeholder if parameters were ever supplied; a backslash would make literals depend
# on standard_conforming_strings.
FORBIDDEN_IN_PARAMETERLESS_SQL = ("%", "\\")


@dataclass(frozen=True)
class Statement:
    """One SQL statement. Parameters are always bound server-side and never rendered."""

    label: str
    sql: str
    params: tuple[SecretStr, ...] = field(default=())

    def redacted(self) -> str:
        suffix = f"  -- {len(self.params)} bound parameter(s): [REDACTED]" if self.params else ""
        return f"{self.sql};{suffix}"


def _owner_block(owner: str) -> list[Statement]:
    schemas = [schema for schema, schema_owner in SCHEMA_OWNERS.items() if schema_owner == owner]
    schema_list = ", ".join(schemas)
    revokees = ", ".join(("PUBLIC", *SUPABASE_API_ROLES))
    block = [
        Statement(f"act as {owner}", f"SET LOCAL ROLE {owner}"),
        Statement(
            f"revoke schema access ({owner})",
            f"REVOKE ALL ON SCHEMA {schema_list} FROM {revokees}",
        ),
        Statement(
            f"default: no PUBLIC EXECUTE on functions ({owner})",
            "ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC",
        ),
        Statement(
            f"default: no PUBLIC USAGE on types ({owner})",
            "ALTER DEFAULT PRIVILEGES REVOKE USAGE ON TYPES FROM PUBLIC",
        ),
    ]
    for schema in schemas:
        if schema in APP_USAGE_SCHEMAS:
            block.append(
                Statement(
                    f"grant {APP_ROLE} USAGE on {schema}",
                    f"GRANT USAGE ON SCHEMA {schema} TO {APP_ROLE}",
                )
            )
        if schema in AUTH_DEFINER_USAGE_SCHEMAS:  # DS-1: the lookup role reads these two schemas
            block.append(
                Statement(
                    f"grant {AUTH_DEFINER_ROLE} USAGE on {schema}",
                    f"GRANT USAGE ON SCHEMA {schema} TO {AUTH_DEFINER_ROLE}",
                )
            )
    return block


def _password_statements(verifier: SecretStr) -> list[Statement]:
    if not is_scram_verifier(verifier.get_secret_value()):
        raise DatabaseConfigError("The application role password must be a SCRAM-SHA-256 verifier")
    # SECURITY INVOKER (the default): the ALTER ROLE runs with the caller's privileges, i.e.
    # ``postgres`` after RESET ROLE. ``WHEN OTHERS`` does not catch query_canceled (statement
    # timeout or client cancel); an uncaught cancel inside EXECUTE would put the dynamic statement,
    # verifier included, into the error CONTEXT and so into the server log. It is caught by name.
    create_setter = (
        f"CREATE FUNCTION {APP_LOGIN_SETTER_FN}(verifier text) RETURNS void\n"
        "LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$\n"
        "BEGIN\n"
        f"  IF verifier IS NULL OR verifier !~ '{VERIFIER_REGEX}' THEN\n"
        "    RAISE EXCEPTION 'invalid verifier' USING ERRCODE = '22023';\n"
        "  END IF;\n"
        f"  EXECUTE 'ALTER ROLE ' || quote_ident('{APP_ROLE}') || ' PASSWORD ' "
        "|| quote_literal(verifier);\n"
        "EXCEPTION WHEN OTHERS OR query_canceled THEN\n"
        "  RAISE EXCEPTION 'nexoro bootstrap: setting the application role password failed'\n"
        "    USING ERRCODE = 'P0001', DETAIL = 'sqlstate=' || SQLSTATE;\n"
        "END\n"
        "$fn$"
    )
    return [
        Statement("create session-temporary password setter", create_setter),
        Statement(
            f"set {APP_ROLE} password (bound parameter)",
            f"SELECT {APP_LOGIN_SETTER_FN}(%s)",
            params=(verifier,),
        ),
        Statement("drop password setter", f"DROP FUNCTION {APP_LOGIN_SETTER_FN}(text)"),
    ]


def pin_search_path() -> list[Statement]:
    """M2: pin the session's search_path before the first DDL statement, so an invoker event-trigger
    hook without its own ``SET search_path`` resolves names through ``pg_catalog`` first and never
    searches the session's temporary schema first. ``SET LOCAL`` ends with the transaction, and the
    value is the one the hook inspection evaluates (``BOOTSTRAP_PINNED_SEARCH_PATH``)."""
    if BOOTSTRAP_PINNED_SEARCH_PATH is None:
        return []
    return [
        Statement("pin search_path (M2)", f"SET LOCAL search_path = {BOOTSTRAP_PINNED_SEARCH_PATH}")
    ]


def render_bootstrap(config: BootstrapConfig, verifier: SecretStr) -> list[Statement]:
    """Statements to run, in order, inside **one** transaction as ``postgres``."""
    if config.connection_limit is None:
        raise DatabaseConfigError(
            "NEXORO_APP_CONNECTION_LIMIT is not configured; it must be set explicitly (decision D4)"
        )
    statements = [
        Statement("bound lock wait", "SET LOCAL lock_timeout = '5s'"),
        Statement("bound statement time", "SET LOCAL statement_timeout = '60s'"),
        *pin_search_path(),
    ]
    for owner in OWNER_ROLES:
        statements.append(
            Statement(f"create {owner}", f"CREATE ROLE {owner} NOLOGIN {_ROLE_ATTRIBUTES}")
        )
    statements.append(
        Statement(
            f"create {APP_ROLE}",
            f"CREATE ROLE {APP_ROLE} LOGIN {_ROLE_ATTRIBUTES} "
            f"CONNECTION LIMIT {int(config.connection_limit)}",
        )
    )
    statements.append(
        Statement(
            f"{BOOTSTRAP_ROLE} may SET ROLE to owner roles",
            f"GRANT {', '.join(OWNER_ROLES)} TO {BOOTSTRAP_ROLE} WITH INHERIT FALSE, SET TRUE",
        )
    )
    statements.append(
        Statement(f"{APP_ROLE} search_path", f"ALTER ROLE {APP_ROLE} SET search_path = ''")
    )
    for name, value in config.timeouts().items():
        statements.append(
            Statement(f"{APP_ROLE} {name}", f"ALTER ROLE {APP_ROLE} SET {name} = '{value}'")
        )
    for schema, owner in SCHEMA_OWNERS.items():
        statements.append(
            Statement(f"create schema {schema}", f"CREATE SCHEMA {schema} AUTHORIZATION {owner}")
        )
    for owner in OWNER_ROLES:
        statements.extend(_owner_block(owner))
    statements.append(Statement(f"back to {BOOTSTRAP_ROLE}", "RESET ROLE"))
    statements.extend(_password_statements(verifier))
    return statements


def render_teardown() -> list[Statement]:
    """Test-only teardown, inside one transaction as ``postgres``. Never uses CASCADE.

    ``DROP OWNED BY`` (run as each owner) drops that owner's schemas, objects, grants and default
    privileges; the roles are then dropped (their memberships go with them).
    """
    statements = [
        Statement("bound lock wait", "SET LOCAL lock_timeout = '5s'"),
        *pin_search_path(),
    ]
    for owner in OWNER_ROLES:
        statements.append(Statement(f"act as {owner}", f"SET LOCAL ROLE {owner}"))
        statements.append(Statement(f"drop objects of {owner}", f"DROP OWNED BY {owner}"))
        statements.append(Statement(f"back to {BOOTSTRAP_ROLE}", "RESET ROLE"))
    for role in (APP_ROLE, *OWNER_ROLES):
        statements.append(Statement(f"drop role {role}", f"DROP ROLE {role}"))
    return statements


# Pre-conditions, checked inside the same transaction before any statement runs.
PRECHECK_CURRENT_USER = "SELECT current_user"
PRECHECK_EXISTING_ROLES = "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)"
PRECHECK_EXISTING_SCHEMAS = "SELECT nspname FROM pg_catalog.pg_namespace WHERE nspname = ANY(%s)"
PRECHECK_OBJECTS_IN_SCHEMAS = (
    "SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
    "ON n.oid = c.relnamespace WHERE n.nspname = ANY(%s)"
)
PRECHECK_FUNCTIONS_IN_SCHEMAS = (
    "SELECT count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n "
    "ON n.oid = p.pronamespace WHERE n.nspname = ANY(%s)"
)
# Teardown: every object of any kind inside a Nexoro schema records a dependency on its schema.
PRECHECK_SCHEMA_DEPENDENTS = (
    "SELECT count(*) FROM pg_catalog.pg_depend d JOIN pg_catalog.pg_namespace n "
    "ON n.oid = d.refobjid WHERE d.refclassid = 'pg_catalog.pg_namespace'::pg_catalog.regclass "
    "AND n.nspname = ANY(%s)"
)
# Teardown: anything a Nexoro role owns or holds privileges on, in any database, other than the
# Nexoro schemas and the owner roles' global default-privilege entries in this database. DROP OWNED
# BY would otherwise drop it, so its presence refuses the teardown.
PRECHECK_UNEXPECTED_ROLE_DEPENDENCIES = (
    "SELECT count(*) FROM pg_catalog.pg_shdepend d "
    "JOIN pg_catalog.pg_roles r ON r.oid = d.refobjid "
    "WHERE d.refclassid = 'pg_catalog.pg_authid'::pg_catalog.regclass AND r.rolname = ANY(%s) "
    "AND NOT (d.dbid = (SELECT oid FROM pg_catalog.pg_database "
    "WHERE datname = pg_catalog.current_database()) AND ("
    "(d.classid = 'pg_catalog.pg_namespace'::pg_catalog.regclass AND d.objid IN "
    "(SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = ANY(%s))) "
    "OR (d.classid = 'pg_catalog.pg_default_acl'::pg_catalog.regclass AND d.objid IN "
    "(SELECT oid FROM pg_catalog.pg_default_acl WHERE defaclnamespace = 0 "
    "AND pg_catalog.pg_get_userbyid(defaclrole) = ANY(%s)))))"
)

REQUIRED_EXISTING_ROLES = (BOOTSTRAP_ROLE, *SUPABASE_API_ROLES)
NEXORO_ROLE_NAMES = list(ALL_NEXORO_ROLES)
