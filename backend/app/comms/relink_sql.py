# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``rl1_0001``: after a disconnect, a Gmail mailbox may follow a new connection to the same account.

The whole move is ONE function, ``nexoro_auth.relink_mailbox(channel, old connection, new connection)``, owned by
``nexoro_auth_definer``. ``nexoro_app`` may execute it and has no other way to change ``channels.connection_id``.

It trusts nothing but the signed tenant context (``verified_tenant_claims``: signature, this transaction, expiry,
tenant, actor), whose ``move`` claim must be version 2, purpose ``gmail_reconnect_move`` and name exactly this channel,
old connection, new connection and a nonce. The signing key is readable by neither the application role nor the
function's owner. Then, in this order, it locks and re-checks:

1. tenant (active), user (active), membership (active OWNER): ``FOR SHARE``, so a suspension, deactivation, demotion
   or removal either committed first (the move is refused) or waits until the move has committed;
2. the channel (``FOR UPDATE``): active Gmail mailbox, still on the signed OLD connection;
3. the old connection (revoked) and the new one (active, unexpired, Gmail OAuth), ``FOR SHARE``;
4. the account: the fingerprint recorded when the new connection was made, from what Google said then, equals the
   fingerprint of the mailbox's own address;
5. the nonce was never used (a unique index backs this).

It then moves the channel, deletes every agent assignment and writes ``connection_events``: one
``channel_grant_removed`` per assignment and one ``channel_moved``, which also consumes the nonce. All or nothing.
Refusals raise ``23001``. ``READ COMMITTED`` only: a stale snapshot would not see a grant committed meanwhile.

The identity tables' new UPDATE policies exist only so the rows can be locked: ``WITH CHECK (false)``. A trigger
keeps those two event types out of every other statement, and another makes ``revoked`` final.

Not known to the database: whether Google still says the same today (the application asks before signing). The table
owner and superusers can still bypass all of this.

The downgrade drops it: moved channels stay where they are. It refuses once a move has been recorded."""

from typing import Final

from app.comms.phone_sql import PHONE_EVENT_KINDS
from app.comms.sql import ASSIGNMENTS, CHANNEL_INSERT, CHANNEL_UPDATE, CHANNELS
from app.connectors.lifecycle_sql import EVENTS
from app.connectors.lifecycle_sql import KINDS as LIFECYCLE_KINDS
from app.connectors.refusal_sql import REVISION as PREVIOUS_REVISION
from app.connectors.sql import CONNECTIONS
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
from app.skills.sql import _boundary_check

REVISION: Final = "rl1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

PURPOSE: Final = "gmail_reconnect_move"
VERSION: Final = 2
MOVE_FN: Final = f"{SCHEMA_AUTH}.relink_mailbox(uuid, uuid, uuid)"
FINAL_FN: Final = f"{SCHEMA_APP}.connections_keep_revoked"
RECORD_FN: Final = f"{SCHEMA_APP}.connection_events_channel_move"
FINAL_TRIGGER: Final = "connections_keep_revoked"
RECORD_TRIGGER: Final = "connection_events_channel_move"
NONCE_INDEX: Final = "connection_events_move_nonce_key"
MOVED_KINDS: Final = ("channel_moved", "channel_grant_removed")
_OLD_KINDS: Final = (*LIFECYCLE_KINDS, *PHONE_EVENT_KINDS)

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_USER: Final = f"(SELECT c.user_id FROM {CLAIMS} AS c)"
_MINE: Final = f"tenant_id = {_TENANT}"

# (table, command, USING, WITH CHECK) for the function's owner: only the signed tenant's rows
POLICIES: Final = (
    (_TENANTS, "UPDATE", f"id = {_TENANT}", "false"),  # lock only
    (_USERS, "UPDATE", f"id = {_USER}", "false"),  # lock only
    (_MEMBERSHIPS, "UPDATE", f"user_id = {_USER} AND {_MINE}", "false"),  # lock only
    (CHANNELS, "SELECT", _MINE, None),
    (CHANNELS, "UPDATE", _MINE, _MINE),
    (CONNECTIONS, "SELECT", _MINE, None),
    (CONNECTIONS, "UPDATE", _MINE, "false"),  # lock only
    (ASSIGNMENTS, "SELECT", _MINE, None),
    (ASSIGNMENTS, "DELETE", _MINE, None),
    (EVENTS, "SELECT", _MINE, None),
    (EVENTS, "INSERT", None, _MINE),
)
# PostgreSQL asks for UPDATE on some column before a row may be locked; the policies above forbid any real change
GRANTS: Final = (
    (_TENANTS, "UPDATE (created_at)"),
    (_USERS, "UPDATE (created_at)"),
    (_MEMBERSHIPS, "UPDATE (created_at)"),
    (
        CHANNELS,
        "SELECT (id, tenant_id, connection_id, kind, provider, external_id, status), UPDATE (connection_id)",
    ),
    (
        CONNECTIONS,
        "SELECT (id, tenant_id, connector_id, auth_type, status, expires_at), UPDATE (updated_at)",
    ),
    (ASSIGNMENTS, "SELECT (channel_id, agent_id, tenant_id, can_send), DELETE"),
    (
        EVENTS,
        "SELECT (tenant_id, connection_id, event_type, detail), INSERT (id, tenant_id, connection_id, event_type, actor_id, agent_id, detail)",
    ),
)


def policy_name(table: str, command: str) -> str:
    return f"rl1_{table.rsplit('.', 1)[-1]}_{command.lower()}"


def _refuse(why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '23001', MESSAGE = 'rl1: {why}';"


def _require(condition: str, why: str) -> str:
    return f"  PERFORM 1 FROM {condition};\n  IF NOT FOUND THEN\n    {_refuse(why)}\n  END IF;\n"


_MOVE_SQL = f"""CREATE FUNCTION {SCHEMA_AUTH}.relink_mailbox(p_channel uuid, p_old uuid, p_new uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_move jsonb;
  v_nonce uuid;
  v_address text;
  v_account text;
  v_detail jsonb;
BEGIN
  IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
    {_refuse("a mailbox is moved in a read committed transaction")}
  END IF;
  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND THEN
    {_refuse("no signed context")}
  END IF;
  -- verified just above, so the payload of this same token can be believed
  v_part := pg_catalog.translate(pg_catalog.split_part(pg_catalog.current_setting('app.ctx', true), '.', 2), '-_', '+/');
  v_move := pg_catalog.convert_from(pg_catalog.decode(
    pg_catalog.rpad(v_part, (pg_catalog.length(v_part) + 3) / 4 * 4, '='), 'base64'), 'UTF8')::jsonb->'move';
  IF v_move IS NULL OR pg_catalog.jsonb_typeof(v_move) <> 'object'
     OR v_move->'v' IS DISTINCT FROM pg_catalog.to_jsonb({VERSION})
     OR v_move->>'purpose' IS DISTINCT FROM '{PURPOSE}'
     OR v_move->>'channel' IS DISTINCT FROM p_channel::text
     OR v_move->>'old' IS DISTINCT FROM p_old::text
     OR v_move->>'new' IS DISTINCT FROM p_new::text
     OR v_move->>'nonce' IS NULL THEN
    {_refuse("no signed authorisation for this move")}
  END IF;
  v_nonce := (v_move->>'nonce')::uuid;

  -- lock order: tenant, user, membership, channel, connections. A change committed before a lock is seen by it.
{_require(f"{_TENANTS} WHERE id = v_tenant AND status = 'active' FOR SHARE", "the workspace is not active")}{_require(f"{_USERS} WHERE id = v_user AND is_active FOR SHARE", "the user is not active")}{_require(f"{_MEMBERSHIPS} WHERE user_id = v_user AND tenant_id = v_tenant AND role = 'owner' AND status = 'active' FOR SHARE", "not an active owner")}  SELECT external_id INTO v_address FROM {CHANNELS}
    WHERE tenant_id = v_tenant AND id = p_channel AND connection_id = p_old AND kind = 'email' AND provider = 'gmail'
      AND status = 'active' FOR UPDATE;
  IF NOT FOUND THEN
    {_refuse("not an active Gmail mailbox on that connection")}
  END IF;
{_require(f"{CONNECTIONS} WHERE tenant_id = v_tenant AND id = p_old AND status = 'revoked' FOR SHARE", "the connection it leaves is not disconnected")}{_require(f"{CONNECTIONS} WHERE tenant_id = v_tenant AND id = p_new AND connector_id = 'gmail' AND auth_type = 'oauth2' AND status = 'active' AND (expires_at IS NULL OR expires_at > pg_catalog.clock_timestamp()) FOR SHARE", "the connection it joins is not a live Gmail one of this workspace")}  -- the same fingerprint the application records from Google's answer when the connection is made
  v_account := pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(v_tenant::text || '|gmail|' || v_address, 'UTF8')), 'hex');
  IF (SELECT pg_catalog.array_agg(DISTINCT e.detail->>'account') FROM {EVENTS} AS e
      WHERE e.tenant_id = v_tenant AND e.connection_id = p_new AND e.event_type = 'created') IS DISTINCT FROM ARRAY[v_account] THEN
    {_refuse("the new connection is not recorded as this mailbox account")}
  END IF;
  IF EXISTS (SELECT 1 FROM {EVENTS} AS e
      WHERE e.tenant_id = v_tenant AND e.event_type = 'channel_moved' AND e.detail->>'nonce' = v_nonce::text) THEN
    {_refuse("this authorisation was already used")}
  END IF;

  v_detail := pg_catalog.jsonb_build_object('channel_id', p_channel, 'old_connection_id', p_old, 'new_connection_id', p_new, 'nonce', v_nonce);
  UPDATE {CHANNELS} SET connection_id = p_new WHERE tenant_id = v_tenant AND id = p_channel;
  WITH gone AS (
    DELETE FROM {ASSIGNMENTS} WHERE tenant_id = v_tenant AND channel_id = p_channel RETURNING agent_id, can_send
  )
  INSERT INTO {EVENTS} (id, tenant_id, connection_id, event_type, actor_id, agent_id, detail)
  SELECT pg_catalog.gen_random_uuid(), v_tenant, p_new, 'channel_grant_removed', v_user, gone.agent_id,
    v_detail || pg_catalog.jsonb_build_object('can_send', gone.can_send) FROM gone;
  INSERT INTO {EVENTS} (id, tenant_id, connection_id, event_type, actor_id, detail)
  VALUES (pg_catalog.gen_random_uuid(), v_tenant, p_new, 'channel_moved', v_user, v_detail);
END
$fn$"""


def _function(name: str, body: str) -> str:
    return (
        f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER "
        f"SET search_path = pg_catalog, pg_temp AS $fn$\nBEGIN\n{body}\n  RETURN NEW;\nEND\n$fn$"
    )


# inside the SECURITY DEFINER function the current user is its owner; the application role cannot become it
_RECORD_BODY = f"""  IF current_user <> '{AUTH_DEFINER_ROLE}' THEN
    {_refuse("a mailbox move is recorded only by the move itself")}
  END IF;"""

_FINAL_BODY = f"""  IF NEW.status <> 'revoked' THEN
    {_refuse("a disconnected connection stays disconnected")}
  END IF;"""


def _kinds(kinds: tuple[str, ...]) -> Statement:
    listed = ", ".join(f"'{k}'" for k in kinds)
    return _s(
        f"connection events: {len(kinds)} types",
        f"ALTER TABLE {EVENTS} DROP CONSTRAINT connection_events_type_check, "
        f"ADD CONSTRAINT connection_events_type_check CHECK (event_type IN ({listed}))",
    )


def _policy(table: str, command: str, using: str | None, check: str | None) -> Statement:
    clauses = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
    return _s(
        f"relink policy: {command.lower()} on {table}",
        f"CREATE POLICY {policy_name(table, command)} ON {table} AS PERMISSIVE FOR {command} TO {AUTH_DEFINER_ROLE}{clauses}",
    )


def upgrade_statements() -> list[Statement]:
    out = _as(
        SEC_OWNER_ROLE,
        _s("temporary: owner may reference the claims (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the claims (function)", f"GRANT EXECUTE ON FUNCTION {CLAIMS} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        _kinds((*_OLD_KINDS, *MOVED_KINDS)),
        _s(
            "connection events: a move nonce is used once",
            f"CREATE UNIQUE INDEX {NONCE_INDEX} ON {EVENTS} (tenant_id, (detail->>'nonce')) WHERE event_type = 'channel_moved'",
        ),
        *[_policy(*row) for row in POLICIES],
        *[_s(f"relink function: {what} on {table}", f"GRANT {what} ON TABLE {table} TO {AUTH_DEFINER_ROLE}") for table, what in GRANTS],
        _s("connection events: the move record guard", _function(RECORD_FN, _RECORD_BODY)),
        _s("connection events: the record guard is not callable", f"REVOKE ALL ON FUNCTION {RECORD_FN}() FROM PUBLIC"),
        _s(
            "connection events: move records come only from a move",
            f"CREATE TRIGGER {RECORD_TRIGGER} BEFORE INSERT ON {EVENTS} FOR EACH ROW "
            f"WHEN (NEW.event_type IN ('channel_moved', 'channel_grant_removed')) EXECUTE FUNCTION {RECORD_FN}()",
        ),
        _s("connections: revoked is final", _function(FINAL_FN, _FINAL_BODY)),
        _s("connections: the final guard is not callable", f"REVOKE ALL ON FUNCTION {FINAL_FN}() FROM PUBLIC"),
        _s(
            "connections: a revoked row cannot change status",
            f"CREATE TRIGGER {FINAL_TRIGGER} BEFORE UPDATE ON {CONNECTIONS} FOR EACH ROW "
            f"WHEN (OLD.status = 'revoked') EXECUTE FUNCTION {FINAL_FN}()",
        ),
        _s(
            "channels: the application privileges are unchanged (asserted)",
            _boundary_check(CHANNELS, CHANNEL_INSERT, CHANNEL_UPDATE, delete=False, tag="rl1"),
        ),
    )  # fmt: skip
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary function grant", f"REVOKE EXECUTE ON FUNCTION {CLAIMS} FROM {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        AUTH_DEFINER_ROLE,
        _s("relink_mailbox", _MOVE_SQL),
        _s("relink_mailbox: nobody by default", f"REVOKE ALL ON FUNCTION {MOVE_FN} FROM {_NOBODY}"),
        _s("relink_mailbox: the application role", f"GRANT EXECUTE ON FUNCTION {MOVE_FN} TO {APP_ROLE}"),
        _s("relink_mailbox: privileges (asserted)", acl_check(MOVE_FN, (APP_ROLE,), AUTH_DEFINER_ROLE)),
    )  # fmt: skip
    return out


_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {EVENTS} WHERE event_type IN ('channel_moved', 'channel_grant_removed')) THEN
    RAISE EXCEPTION 'rl1 downgrade refused: recorded channel moves exist';
  END IF;
END
$do$"""


def downgrade_statements() -> list[Statement]:
    out = _as(AUTH_DEFINER_ROLE, _s("drop relink_mailbox", f"DROP FUNCTION {MOVE_FN}"))
    out += _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        _s("look at events without forced RLS", f"ALTER TABLE {EVENTS} NO FORCE ROW LEVEL SECURITY"),
        _s("refuse while recorded moves exist", _DOWNGRADE_GUARD),
        _s("force RLS again", f"ALTER TABLE {EVENTS} FORCE ROW LEVEL SECURITY"),
        *[_s(f"revoke from the relink function: {table}", f"REVOKE {what} ON TABLE {table} FROM {AUTH_DEFINER_ROLE}") for table, what in GRANTS],
        *[_s(f"drop relink policy on {table}", f"DROP POLICY {policy_name(table, c)} ON {table}") for table, c, _, _ in POLICIES],
        _s("connection events: drop the record trigger", f"DROP TRIGGER {RECORD_TRIGGER} ON {EVENTS}"),
        _s("connection events: drop the record guard", f"DROP FUNCTION {RECORD_FN}()"),
        _s("connections: drop the final trigger", f"DROP TRIGGER {FINAL_TRIGGER} ON {CONNECTIONS}"),
        _s("connections: drop the final guard", f"DROP FUNCTION {FINAL_FN}()"),
        _s("connection events: drop the nonce index", f"DROP INDEX {SCHEMA_APP}.{NONCE_INDEX}"),
        _kinds(_OLD_KINDS),
    )  # fmt: skip
    return out


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
