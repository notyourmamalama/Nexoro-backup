# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ad10_0001``: platform staff set who may use a client's mailbox and connection (S5-T08).

Four functions in ``nexoro_admin``, each with the checklist of the earlier staff functions (signed context for the
workspace, one-use ``admin`` claim of version 1 naming the purpose and exactly these arguments, an ACTIVE PLATFORM
ADMIN read from ``users``, one audit row in the same transaction):

- ``set_channel_access(tenant, channel, agent, can_send)``: let an ACTIVE agent use an ACTIVE channel, or change whether
  it may send. A new assignment needs a SHARED channel (a dedicated one belongs to its one agent); changing the send flag
  of an existing assignment is always allowed. The send flag only lets the agent PROPOSE a message: a person still
  approves each one, which no function here can turn off.
- ``remove_channel_access(tenant, channel, agent)``.
- ``grant_connection(tenant, connection, agent)``: let an ACTIVE agent use an ACTIVE connection (deny by default: without
  a grant the executor refuses). Writes the same ``granted`` connection event the owner's path writes.
- ``ungrant_connection(tenant, connection, agent)``: takes effect at the agent's next call.

Staff gain no standing in the workspace: rights go to the admin function's role only, tied to the signed context's
workspace. Refusals: ``42501`` not authorised, ``22023`` invalid details or unknown or inactive channel, connection,
agent or assignment, ``23505`` already granted."""

from typing import Final

from app.admin.integrations_sql import REVISION as PREVIOUS_REVISION
from app.admin.tenant_sql import AUDIT
from app.agents.sql import TABLE as AGENTS
from app.comms.sql import ASSIGNMENTS as CHANNEL_AGENTS
from app.comms.sql import CHANNELS
from app.connectors.grants_sql import GRANTS as CONNECTION_GRANTS
from app.connectors.lifecycle_sql import EVENTS as CONNECTION_EVENTS
from app.connectors.sql import CONNECTIONS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import (
    ADMIN_DEFINER_ROLE,
    APP_ROLE,
    OWNER_ROLE,
    SCHEMA_ADMIN,
    SCHEMA_SEC,
    SEC_OWNER_ROLE,
)
from app.db.principal_sql import _NOBODY, _USERS, _as, _s
from app.db.tenant_sql import CLAIMS, acl_check

REVISION: Final = "ad10_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

VERSION: Final = 1
ACTIONS: Final = (
    "set_channel_access",
    "remove_channel_access",
    "grant_connection",
    "ungrant_connection",
)
SIGNATURES: Final = {
    "set_channel_access": "uuid, uuid, uuid, boolean",
    "remove_channel_access": "uuid, uuid, uuid",
    "grant_connection": "uuid, uuid, uuid",
    "ungrant_connection": "uuid, uuid, uuid",
}


def purpose(action: str) -> str:
    return f"platform_{action}"


def function(action: str) -> str:
    return f"{SCHEMA_ADMIN}.{action}({SIGNATURES[action]})"


_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_OWN: Final = f"tenant_id = {_TENANT}"
POLICIES: Final = (
    (CHANNELS, "SELECT", _OWN, None),
    (CHANNEL_AGENTS, "SELECT", _OWN, None),
    (CHANNEL_AGENTS, "UPDATE", _OWN, _OWN),
    (CHANNEL_AGENTS, "DELETE", _OWN, None),
    (CONNECTION_GRANTS, "SELECT", _OWN, None),
    (CONNECTION_GRANTS, "INSERT", None, _OWN),
    (CONNECTION_GRANTS, "DELETE", _OWN, None),
)
GRANTS: Final = (
    (CHANNELS, "SELECT (id, tenant_id, shared, status)"),
    (
        CHANNEL_AGENTS,
        "SELECT (channel_id, agent_id, tenant_id, can_send), UPDATE (can_send), DELETE",
    ),
    (
        CONNECTION_GRANTS,
        "SELECT (connection_id, agent_id, tenant_id), INSERT (connection_id, agent_id, tenant_id, granted_by), DELETE",
    ),
    (
        CONNECTION_EVENTS,
        "INSERT (agent_id)",
    ),  # the column ad9 did not need: which agent was granted
)


def policy_name(table: str, command: str) -> str:
    return f"ad10_{table.rsplit('.', 1)[-1]}_{command.lower()}"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'ad10: {why}';"


def _preamble(
    action: str, target: str, extra_claim: str, extra_check: str, live_agent: bool
) -> str:
    agent = (
        f"""
  PERFORM 1 FROM {AGENTS} AS a WHERE a.tenant_id = p_tenant AND a.id = p_agent AND a.lifecycle = 'active';
  IF NOT FOUND THEN
    {_refuse("22023", "no such active agent in this workspace")}
  END IF;"""
        if live_agent
        else ""
    )
    return f"""  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR v_tenant IS DISTINCT FROM p_tenant THEN
    {_refuse("42501", "no signed context for this workspace")}
  END IF;
  v_part := pg_catalog.translate(pg_catalog.split_part(pg_catalog.current_setting('app.ctx', true), '.', 2), '-_', '+/');
  v_claim := pg_catalog.convert_from(pg_catalog.decode(
    pg_catalog.rpad(v_part, (pg_catalog.length(v_part) + 3) / 4 * 4, '='), 'base64'), 'UTF8')::jsonb->'admin';
  IF v_claim IS NULL OR pg_catalog.jsonb_typeof(v_claim) <> 'object'
     OR v_claim->'v' IS DISTINCT FROM pg_catalog.to_jsonb({VERSION})
     OR v_claim->>'purpose' IS DISTINCT FROM '{purpose(action)}'
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text
     OR v_claim->>'target' IS DISTINCT FROM p_target::text
     OR v_claim->>'agent' IS DISTINCT FROM p_agent::text{extra_claim}
     OR v_claim->>'nonce' IS NULL THEN
    {_refuse("42501", "no signed authorisation for this change")}
  END IF;
  v_nonce := (v_claim->>'nonce')::uuid;
  PERFORM 1 FROM {_USERS} WHERE id = v_user AND is_active AND is_platform_admin;
  IF NOT FOUND THEN
    {_refuse("42501", "not an active platform administrator")}
  END IF;
  IF p_target IS NULL OR p_agent IS NULL{extra_check} THEN
    {_refuse("22023", "invalid details")}
  END IF;{agent}"""


_DECLARE = """DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
  v_nonce uuid;
  v_shared boolean;
  v_status text;"""


def _audit(action: str, detail: str) -> str:
    return f"""  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, '{action}', pg_catalog.jsonb_build_object('tenant_id', p_tenant, {detail}), v_nonce);"""


def _event(kind: str) -> str:
    return f"""  INSERT INTO {CONNECTION_EVENTS} (id, tenant_id, connection_id, event_type, actor_id, agent_id, detail)
  VALUES (pg_catalog.gen_random_uuid(), p_tenant, p_target, '{kind}', v_user, p_agent, pg_catalog.jsonb_build_object('by', 'platform_staff'));"""


def _wrap(action: str, args: str, body: str) -> str:
    return f"""CREATE FUNCTION {function(action).split("(")[0]}({args}) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
BEGIN
{body}
END
$fn$"""


_SET_CHANNEL_ACCESS = _wrap(
    "set_channel_access",
    "p_tenant uuid, p_target uuid, p_agent uuid, p_can_send boolean",
    f"""{_preamble("set_channel_access", "channel", chr(10) + "     OR v_claim->'can_send' IS DISTINCT FROM pg_catalog.to_jsonb(p_can_send)", " OR p_can_send IS NULL", True)}
  SELECT ch.shared, ch.status INTO v_shared, v_status FROM {CHANNELS} AS ch WHERE ch.tenant_id = p_tenant AND ch.id = p_target;
  IF NOT FOUND OR v_status <> 'active' THEN
    {_refuse("22023", "no such active channel in this workspace")}
  END IF;
  UPDATE {CHANNEL_AGENTS} SET can_send = p_can_send WHERE tenant_id = p_tenant AND channel_id = p_target AND agent_id = p_agent;
  IF NOT FOUND THEN
    IF NOT v_shared THEN
      {_refuse("22023", "a dedicated channel belongs to its one agent")}
    END IF;
    INSERT INTO {CHANNEL_AGENTS} (channel_id, agent_id, tenant_id, can_send, granted_by) VALUES (p_target, p_agent, p_tenant, p_can_send, v_user);
  END IF;
{_audit("set_channel_access", "'channel_id', p_target, 'agent_id', p_agent, 'can_send', p_can_send")}""",
)

_REMOVE_CHANNEL_ACCESS = _wrap(
    "remove_channel_access",
    "p_tenant uuid, p_target uuid, p_agent uuid",
    f"""{_preamble("remove_channel_access", "channel", "", "", False)}
  DELETE FROM {CHANNEL_AGENTS} WHERE tenant_id = p_tenant AND channel_id = p_target AND agent_id = p_agent;
  IF NOT FOUND THEN
    {_refuse("22023", "the agent does not use this channel")}
  END IF;
{_audit("remove_channel_access", "'channel_id', p_target, 'agent_id', p_agent")}""",
)

_GRANT_CONNECTION = _wrap(
    "grant_connection",
    "p_tenant uuid, p_target uuid, p_agent uuid",
    f"""{_preamble("grant_connection", "connection", "", "", True)}
  SELECT cn.status INTO v_status FROM {CONNECTIONS} AS cn WHERE cn.tenant_id = p_tenant AND cn.id = p_target;
  IF NOT FOUND OR v_status <> 'active' THEN
    {_refuse("22023", "no such active connection in this workspace")}
  END IF;
  INSERT INTO {CONNECTION_GRANTS} (connection_id, agent_id, tenant_id, granted_by) VALUES (p_target, p_agent, p_tenant, v_user);
{_event("granted")}
{_audit("grant_connection", "'connection_id', p_target, 'agent_id', p_agent")}""",
)

_UNGRANT_CONNECTION = _wrap(
    "ungrant_connection",
    "p_tenant uuid, p_target uuid, p_agent uuid",
    f"""{_preamble("ungrant_connection", "connection", "", "", False)}
  DELETE FROM {CONNECTION_GRANTS} WHERE tenant_id = p_tenant AND connection_id = p_target AND agent_id = p_agent;
  IF NOT FOUND THEN
    {_refuse("22023", "the agent has no grant on this connection")}
  END IF;
{_event("ungranted")}
{_audit("ungrant_connection", "'connection_id', p_target, 'agent_id', p_agent")}""",
)

_SQL: Final = {
    "set_channel_access": _SET_CHANNEL_ACCESS,
    "remove_channel_access": _REMOVE_CHANNEL_ACCESS,
    "grant_connection": _GRANT_CONNECTION,
    "ungrant_connection": _UNGRANT_CONNECTION,
}


def _policy(table: str, command: str, using: str | None, check: str | None) -> Statement:
    clauses = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
    return _s(
        f"admin policy: {command.lower()} on {table}",
        f"CREATE POLICY {policy_name(table, command)} ON {table} AS PERMISSIVE FOR {command} TO {ADMIN_DEFINER_ROLE}{clauses}",
    )


def upgrade_statements() -> list[Statement]:
    out = _as(
        SEC_OWNER_ROLE,
        _s("temporary: owner may reference the claims (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the claims (function)", f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        *[_policy(*row) for row in POLICIES],
        *[_s(f"admin function: {what} on {table}", f"GRANT {what} ON TABLE {table} TO {ADMIN_DEFINER_ROLE}") for table, what in GRANTS],
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary function grant", f"REVOKE EXECUTE ON FUNCTION {CLAIMS} FROM {OWNER_ROLE}"),
    )  # fmt: skip
    for name in ACTIONS:
        fn = function(name)
        out += _as(
            ADMIN_DEFINER_ROLE,
            _s(name, _SQL[name]),
            _s(f"{name}: nobody by default", f"REVOKE ALL ON FUNCTION {fn} FROM {_NOBODY}"),
            _s(f"{name}: the application role", f"GRANT EXECUTE ON FUNCTION {fn} TO {APP_ROLE}"),
            _s(f"{name}: privileges (asserted)", acl_check(fn, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
        )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(
        ADMIN_DEFINER_ROLE, *[_s(f"drop {n}", f"DROP FUNCTION {function(n)}") for n in ACTIONS]
    )
    out += _as(
        OWNER_ROLE,
        *[_s(f"revoke from the admin function: {table}", f"REVOKE {what} ON TABLE {table} FROM {ADMIN_DEFINER_ROLE}") for table, what in GRANTS],
        *[_s(f"drop admin policy on {table}", f"DROP POLICY {policy_name(table, c)} ON {table}") for table, c, _, _ in POLICIES],
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
