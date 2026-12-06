# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``rw1_0001`` (S1-T15): the database tells owners and members from viewers on WRITES.

Until now row-level security was per workspace, not per role: a VIEWER-signed context (including the inbound worker's
service identity) was stopped from managing connections, mailboxes, agents or tasks only by the Python service layer.

* ``nexoro_auth.confirm_tenant_role(user, tenant)`` (owner ``nexoro_auth_definer``): the membership role of an ACTIVE
  user in an ACTIVE workspace, else NULL. Executable by ``nexoro_sec_owner`` only.
* ``nexoro_sec.current_tenant_role()`` (owner ``nexoro_sec_owner``): the role of the VERIFIED signed context, read from the
  membership table (never from the token). NULL with no context, ``42501`` when the re-check fails. Executable by
  ``nexoro_app``.
* RESTRICTIVE policies for ``nexoro_app`` (they only ever narrow what the permissive tenant policies allow): INSERT, UPDATE
  and DELETE on connections, connection credentials, channels, channel assignments and agents need an owner or a member;
  on tasks the same, except that a viewer may still INSERT what the inbound service paths make: origin ``connector`` with
  a tool scope that is empty, the draft tool, or ``<provider>.send_message`` (sending one approved reply). Inserting events is not
  restricted. The platform-staff functions run as their own role and are not affected.

Nothing is dropped with CASCADE; the rollback removes the policies, then the two functions."""

from typing import Final

from app.admin.monitor_sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    APP_ROLE,
    AUTH_DEFINER_ROLE,
    OWNER_ROLE,
    SCHEMA_APP,
    SCHEMA_AUTH,
    SCHEMA_SEC,
    SEC_OWNER_ROLE,
)
from app.db.principal_sql import _MEMBERSHIPS, _NOBODY, _TENANTS, _USERS, _as, _s
from app.db.tenant_sql import CLAIMS, acl_check

REVISION: Final = "rw1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

CONFIRM_ROLE: Final = f"{SCHEMA_AUTH}.confirm_tenant_role(uuid, uuid)"
CURRENT_ROLE: Final = f"{SCHEMA_SEC}.current_tenant_role()"
_MANAGER: Final = f"{CURRENT_ROLE} IN ('owner', 'member')"
# What a service identity may ever put in a task's scope (``app.tasks.service``: the fixed ``SERVICE_TASK_TOOLS`` and
# ``PENDING_CONNECTOR_TOOLS``) is "send one approved reply" or "create a draft". The database holds the SHAPE, not the
# list, so a new provider needs no migration; the exact list stays in the code, and a test checks the code's list fits.
DRAFT_TOOL: Final = "agentidentity.create_draft"
SEND_TOOL_PATTERN: Final = (
    "^[a-z0-9_]+[.]send_message$"  # no backslash: migration text may not contain one
)
_SCOPE_OK: Final = (
    "NOT EXISTS (SELECT 1 FROM pg_catalog.unnest(tool_scope) AS t(tool) "
    f"WHERE t.tool <> '{DRAFT_TOOL}' AND t.tool !~ '{SEND_TOOL_PATTERN}')"
)
_CONNECTOR_TASK: Final = f"({CURRENT_ROLE} = 'viewer' AND origin = 'connector' AND {_SCOPE_OK})"
COMMANDS: Final = ("INSERT", "UPDATE", "DELETE")
TABLES: Final = (
    "connections",
    "connection_credentials",
    "channels",
    "channel_agents",
    "agents",
    "tasks",
)


def table_of(name: str) -> str:
    return f"{SCHEMA_APP}.{name}"


def policy_name(table: str, command: str) -> str:
    return f"rw1_{table}_{command.lower()}"


def _policy_sql(table: str, command: str) -> str:
    allow = (
        f"({_MANAGER} OR {_CONNECTOR_TASK})"
        if table == "tasks" and command == "INSERT"
        else _MANAGER
    )
    clause = f"WITH CHECK ({allow})" if command == "INSERT" else f"USING ({allow})"
    return f"CREATE POLICY {policy_name(table, command)} ON {table_of(table)} AS RESTRICTIVE FOR {command} TO {APP_ROLE} {clause}"


_CONFIRM_FN = f"""CREATE FUNCTION {CONFIRM_ROLE.split("(")[0]}(p_user_id uuid, p_tenant_id uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_role text;
BEGIN
  SELECT m.role INTO v_role FROM {_MEMBERSHIPS} AS m
    JOIN {_TENANTS} AS t ON t.id = m.tenant_id
    JOIN {_USERS} AS u ON u.id = m.user_id
    WHERE m.user_id = p_user_id AND m.tenant_id = p_tenant_id
      AND m.status = 'active' AND t.status = 'active' AND u.is_active;
  RETURN v_role;
END
$fn$"""

_CURRENT_ROLE_FN = f"""CREATE FUNCTION {CURRENT_ROLE} RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
  v_role text;
BEGIN
  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;
  v_role := {SCHEMA_AUTH}.confirm_tenant_role(v_user, v_tenant);
  IF v_role IS NULL THEN
    RAISE EXCEPTION 'tenant context rejected' USING ERRCODE = '42501';
  END IF;
  RETURN v_role;
END
$fn$"""

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{SCHEMA_SEC}.current_tenant_id()') IS NULL
     OR pg_catalog.to_regprocedure('{SCHEMA_AUTH}.confirm_tenant_member(uuid, uuid)') IS NULL THEN
    RAISE EXCEPTION 'rw1 prerequisite: apply the tenant context (tc1_0001) first';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    out: list[Statement] = [_s("check prerequisites", _PREREQUISITES)]
    out += _as(
        AUTH_DEFINER_ROLE,
        _s("confirm_tenant_role", _CONFIRM_FN),
        _s("confirm_tenant_role: nobody by default", f"REVOKE ALL ON FUNCTION {CONFIRM_ROLE} FROM {_NOBODY}"),
        _s("confirm_tenant_role: the key owner only", f"GRANT EXECUTE ON FUNCTION {CONFIRM_ROLE} TO {SEC_OWNER_ROLE}"),
        _s("confirm_tenant_role: privileges (asserted)", acl_check(CONFIRM_ROLE, (SEC_OWNER_ROLE,), AUTH_DEFINER_ROLE)),
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("current_tenant_role", _CURRENT_ROLE_FN),
        _s("current_tenant_role: nobody by default", f"REVOKE ALL ON FUNCTION {CURRENT_ROLE} FROM {_NOBODY}"),
        _s("current_tenant_role: the application role", f"GRANT EXECUTE ON FUNCTION {CURRENT_ROLE} TO {APP_ROLE}"),
        _s("current_tenant_role: privileges (asserted)", acl_check(CURRENT_ROLE, (APP_ROLE,), SEC_OWNER_ROLE)),
        # Needed only to CREATE the policies below (the function is parsed as the table owner); revoked right after.
        _s("temporary: owner may reference the role (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the role (function)", f"GRANT EXECUTE ON FUNCTION {CURRENT_ROLE} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        *[
            _s(
                f"{table}: {command.lower()} needs an owner or a member",
                _policy_sql(table, command),
            )
            for table in TABLES
            for command in COMMANDS
        ],
    )
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary function grant", f"REVOKE EXECUTE ON FUNCTION {CURRENT_ROLE} FROM {OWNER_ROLE}"),
        _s("current_tenant_role: owner and application only (asserted)", acl_check(CURRENT_ROLE, (APP_ROLE,), SEC_OWNER_ROLE)),
    )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(
        OWNER_ROLE,
        *[
            _s(f"drop the {command.lower()} policy on {table}", f"DROP POLICY {policy_name(table, command)} ON {table_of(table)}")
            for table in TABLES
            for command in COMMANDS
        ],
    )  # fmt: skip
    out += _as(SEC_OWNER_ROLE, _s("drop current_tenant_role", f"DROP FUNCTION {CURRENT_ROLE}"))
    out += _as(AUTH_DEFINER_ROLE, _s("drop confirm_tenant_role", f"DROP FUNCTION {CONFIRM_ROLE}"))
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
