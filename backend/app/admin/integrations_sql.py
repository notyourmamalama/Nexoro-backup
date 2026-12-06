# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ad9_0001``: platform staff create an API-key connection and a mailbox channel for a client (S5-T07).

Three functions in ``nexoro_admin``, each with the checklist of the earlier staff functions (signed context for the
workspace; a one-use ``admin`` claim of version 1 naming exactly the arguments; an ACTIVE platform admin read from
``users``; one audit row; an audit row never holds a credential):

- ``create_connection(tenant, connection, connector, label, scopes, key_id, nonce, ciphertext)``: stores a connection
  and its SEALED credential (sealed by the API, bound to the tenant and connection id; the claim names the ciphertext
  by its SHA-256) and the connection's ``created`` event, as the owner's own request would;
- ``read_credential(tenant, connection)``: returns the sealed credential of an ACTIVE, unexpired API-key connection
  (never plaintext: opening needs the API's key) so the API can provision at the provider; every read is audited;
- ``create_channel(tenant, channel, connection, provider, external_id, address, agent, can_send)``: stores a mailbox
  channel on an active API-key connection, SHARED or DEDICATED to an active agent, with that agent's assignment.

Staff gain no standing in the workspace: rights go to the admin function's role only, tied to the signed context's
workspace. Refusals: ``42501`` not authorised, ``22023`` invalid details or an unusable connection or agent,
``23505`` an id or inbox already exists."""

from typing import Final

from app.admin.skill_sql import REVISION as PREVIOUS_REVISION
from app.admin.tenant_sql import AUDIT
from app.agents.sql import TABLE as AGENTS
from app.comms.sql import ASSIGNMENTS as CHANNEL_AGENTS
from app.comms.sql import CHANNELS
from app.connectors.lifecycle_sql import EVENTS as CONNECTION_EVENTS
from app.connectors.sql import CONNECTIONS, CREDENTIALS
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

REVISION: Final = "ad9_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

VERSION: Final = 1
CREATE_CONNECTION_PURPOSE: Final = "platform_create_connection"
READ_CREDENTIAL_PURPOSE: Final = "platform_read_credential"
CREATE_CHANNEL_PURPOSE: Final = "platform_create_channel"
CREATE_CONNECTION_FN: Final = (
    f"{SCHEMA_ADMIN}.create_connection(uuid, uuid, text, text, text[], text, bytea, bytea)"
)
READ_CREDENTIAL_FN: Final = f"{SCHEMA_ADMIN}.read_credential(uuid, uuid)"
CREATE_CHANNEL_FN: Final = (
    f"{SCHEMA_ADMIN}.create_channel(uuid, uuid, uuid, text, text, text, uuid, boolean)"
)

_TENANT: Final = f"(SELECT c.tenant_id FROM {CLAIMS} AS c)"
_OWN: Final = f"tenant_id = {_TENANT}"
POLICIES: Final = (
    (CONNECTIONS, "SELECT", _OWN, None),
    (CONNECTIONS, "INSERT", None, _OWN),
    (CREDENTIALS, "SELECT", _OWN, None),
    (CREDENTIALS, "INSERT", None, _OWN),
    (CONNECTION_EVENTS, "INSERT", None, _OWN),
    (CHANNELS, "INSERT", None, _OWN),
    (CHANNEL_AGENTS, "INSERT", None, _OWN),
)
GRANTS: Final = (
    (
        CONNECTIONS,
        "SELECT (id, tenant_id, auth_type, status, expires_at, connector_id), INSERT (id, tenant_id, connector_id, label, auth_type, scopes, created_by)",
    ),
    (
        CREDENTIALS,
        "SELECT (connection_id, tenant_id, key_id, nonce, ciphertext), INSERT (connection_id, tenant_id, key_id, nonce, ciphertext)",
    ),
    (CONNECTION_EVENTS, "INSERT (id, tenant_id, connection_id, event_type, actor_id, detail)"),
    (
        CHANNELS,
        "INSERT (id, tenant_id, connection_id, kind, provider, external_id, address, shared, created_by)",
    ),
    (CHANNEL_AGENTS, "INSERT (channel_id, agent_id, tenant_id, can_send, granted_by)"),
)


def policy_name(table: str, command: str) -> str:
    return f"ad9_{table.rsplit('.', 1)[-1]}_{command.lower()}"


def _refuse(code: str, why: str) -> str:
    return f"RAISE EXCEPTION USING ERRCODE = '{code}', MESSAGE = 'ad9: {why}';"


def _preamble(purpose: str, claim_checks: str) -> str:
    return f"""  SELECT c.user_id, c.tenant_id INTO v_user, v_tenant FROM {CLAIMS} AS c;
  IF NOT FOUND OR v_tenant IS DISTINCT FROM p_tenant THEN
    {_refuse("42501", "no signed context for this workspace")}
  END IF;
  v_part := pg_catalog.translate(pg_catalog.split_part(pg_catalog.current_setting('app.ctx', true), '.', 2), '-_', '+/');
  v_claim := pg_catalog.convert_from(pg_catalog.decode(
    pg_catalog.rpad(v_part, (pg_catalog.length(v_part) + 3) / 4 * 4, '='), 'base64'), 'UTF8')::jsonb->'admin';
  IF v_claim IS NULL OR pg_catalog.jsonb_typeof(v_claim) <> 'object'
     OR v_claim->'v' IS DISTINCT FROM pg_catalog.to_jsonb({VERSION})
     OR v_claim->>'purpose' IS DISTINCT FROM '{purpose}'
     OR v_claim->>'tenant' IS DISTINCT FROM p_tenant::text{claim_checks}
     OR v_claim->>'nonce' IS NULL THEN
    {_refuse("42501", "no signed authorisation for this change")}
  END IF;
  v_nonce := (v_claim->>'nonce')::uuid;
  PERFORM 1 FROM {_USERS} WHERE id = v_user AND is_active AND is_platform_admin;
  IF NOT FOUND THEN
    {_refuse("42501", "not an active platform administrator")}
  END IF;"""


_DECLARE = """DECLARE
  v_user uuid;
  v_tenant uuid;
  v_part text;
  v_claim jsonb;
  v_nonce uuid;"""

_CREATE_CONNECTION_SQL = f"""CREATE FUNCTION {
    CREATE_CONNECTION_FN.split("(")[0]
}(p_tenant uuid, p_connection uuid, p_connector text, p_label text, p_scopes text[], p_key_id text, p_nonce bytea, p_ciphertext bytea) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
BEGIN
{
    _preamble(
        CREATE_CONNECTION_PURPOSE,
        '''
     OR v_claim->>'connection' IS DISTINCT FROM p_connection::text
     OR v_claim->>'connector' IS DISTINCT FROM p_connector
     OR v_claim->>'label' IS DISTINCT FROM p_label
     OR v_claim->>'scopes' IS DISTINCT FROM pg_catalog.array_to_string(p_scopes, ',')
     OR v_claim->>'key_id' IS DISTINCT FROM p_key_id
     OR v_claim->>'nonce_sha256' IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(p_nonce), 'hex')
     OR v_claim->>'ciphertext_sha256' IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(p_ciphertext), 'hex')''',
    )
}
  IF p_connection IS NULL OR p_connector IS NULL OR p_connector !~ '^[a-z][a-z0-9_-]{{0,31}}$'
     OR p_label IS NULL OR pg_catalog.char_length(p_label) NOT BETWEEN 1 AND 100
     OR p_scopes IS NULL OR pg_catalog.cardinality(p_scopes) NOT BETWEEN 1 AND 20
     OR p_key_id IS NULL OR p_nonce IS NULL OR p_ciphertext IS NULL THEN
    {_refuse("22023", "invalid details")}
  END IF;
  INSERT INTO {CONNECTIONS} (id, tenant_id, connector_id, label, auth_type, scopes, created_by)
  VALUES (p_connection, p_tenant, p_connector, p_label, 'api_key', p_scopes, v_user);
  INSERT INTO {
    CREDENTIALS
} (connection_id, tenant_id, key_id, nonce, ciphertext) VALUES (p_connection, p_tenant, p_key_id, p_nonce, p_ciphertext);
  INSERT INTO {CONNECTION_EVENTS} (id, tenant_id, connection_id, event_type, actor_id, detail)
  VALUES (pg_catalog.gen_random_uuid(), p_tenant, p_connection, 'created', v_user, pg_catalog.jsonb_build_object('connector', p_connector, 'scopes', p_scopes, 'expires_at', NULL, 'account', NULL, 'by', 'platform_staff'));
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'create_connection', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'connection_id', p_connection, 'connector', p_connector, 'label', p_label), v_nonce);
END
$fn$"""

_READ_CREDENTIAL_SQL = f"""CREATE FUNCTION {
    READ_CREDENTIAL_FN.split("(")[0]
}(p_tenant uuid, p_connection uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
  v_connector text;
  v_result jsonb;
BEGIN
{
    _preamble(
        READ_CREDENTIAL_PURPOSE,
        '''
     OR v_claim->>'connection' IS DISTINCT FROM p_connection::text''',
    )
}
  SELECT n.connector_id, pg_catalog.jsonb_build_object('connector_id', n.connector_id, 'key_id', c.key_id, 'nonce_hex', pg_catalog.encode(c.nonce, 'hex'), 'ciphertext_hex', pg_catalog.encode(c.ciphertext, 'hex'))
  INTO v_connector, v_result
  FROM {CONNECTIONS} AS n JOIN {
    CREDENTIALS
} AS c ON c.connection_id = n.id AND c.tenant_id = n.tenant_id
  WHERE n.tenant_id = p_tenant AND n.id = p_connection AND n.auth_type = 'api_key' AND n.status = 'active'
    AND (n.expires_at IS NULL OR n.expires_at > pg_catalog.now());
  IF NOT FOUND THEN
    {_refuse("22023", "no usable API-key connection")}
  END IF;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'read_credential', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'connection_id', p_connection, 'connector', v_connector), v_nonce);
  RETURN v_result;
END
$fn$"""

_CREATE_CHANNEL_SQL = f"""CREATE FUNCTION {
    CREATE_CHANNEL_FN.split("(")[0]
}(p_tenant uuid, p_channel uuid, p_connection uuid, p_provider text, p_external text, p_address text, p_agent uuid, p_can_send boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
{_DECLARE}
BEGIN
{
    _preamble(
        CREATE_CHANNEL_PURPOSE,
        '''
     OR v_claim->>'channel' IS DISTINCT FROM p_channel::text
     OR v_claim->>'connection' IS DISTINCT FROM p_connection::text
     OR v_claim->>'provider' IS DISTINCT FROM p_provider
     OR v_claim->>'external_id' IS DISTINCT FROM p_external
     OR v_claim->>'address' IS DISTINCT FROM p_address
     OR v_claim->>'agent' IS DISTINCT FROM p_agent::text
     OR v_claim->'can_send' IS DISTINCT FROM pg_catalog.to_jsonb(p_can_send)''',
    )
}
  IF p_channel IS NULL OR p_connection IS NULL OR p_provider IS NULL OR p_provider !~ '^[a-z][a-z0-9_-]{{0,31}}$'
     OR p_external IS NULL OR pg_catalog.char_length(p_external) NOT BETWEEN 1 AND 320
     OR p_address IS NULL OR pg_catalog.char_length(p_address) NOT BETWEEN 3 AND 320
     OR p_can_send IS NULL OR (p_can_send AND p_agent IS NULL) THEN
    {_refuse("22023", "invalid details")}
  END IF;
  PERFORM 1 FROM {
    CONNECTIONS
} AS n WHERE n.tenant_id = p_tenant AND n.id = p_connection AND n.connector_id = p_provider
    AND n.auth_type = 'api_key' AND n.status = 'active' AND (n.expires_at IS NULL OR n.expires_at > pg_catalog.now());
  IF NOT FOUND THEN
    {_refuse("22023", "no usable API-key connection")}
  END IF;
  IF p_agent IS NOT NULL THEN
    PERFORM 1 FROM {
    AGENTS
} AS a WHERE a.tenant_id = p_tenant AND a.id = p_agent AND a.lifecycle = 'active';
    IF NOT FOUND THEN
      {_refuse("22023", "no such active agent in this workspace")}
    END IF;
  END IF;
  INSERT INTO {
    CHANNELS
} (id, tenant_id, connection_id, kind, provider, external_id, address, shared, created_by)
  VALUES (p_channel, p_tenant, p_connection, 'email', p_provider, p_external, p_address, p_agent IS NULL, v_user);
  IF p_agent IS NOT NULL THEN
    INSERT INTO {
    CHANNEL_AGENTS
} (channel_id, agent_id, tenant_id, can_send, granted_by) VALUES (p_channel, p_agent, p_tenant, p_can_send, v_user);
  END IF;
  INSERT INTO {AUDIT} (admin_user_id, function, detail, nonce)
  VALUES (v_user, 'create_channel', pg_catalog.jsonb_build_object('tenant_id', p_tenant, 'channel_id', p_channel, 'connection_id', p_connection, 'address', p_address, 'agent_id', p_agent, 'can_send', p_can_send), v_nonce);
END
$fn$"""


def _policy(table: str, command: str, using: str | None, check: str | None) -> Statement:
    clauses = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
    return _s(
        f"admin policy: {command.lower()} on {table}",
        f"CREATE POLICY {policy_name(table, command)} ON {table} AS PERMISSIVE FOR {command} TO {ADMIN_DEFINER_ROLE}{clauses}",
    )


FUNCTIONS: Final = (
    ("create_connection", CREATE_CONNECTION_FN, _CREATE_CONNECTION_SQL),
    ("read_credential", READ_CREDENTIAL_FN, _READ_CREDENTIAL_SQL),
    ("create_channel", CREATE_CHANNEL_FN, _CREATE_CHANNEL_SQL),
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
    for name, fn, sql in FUNCTIONS:
        out += _as(
            ADMIN_DEFINER_ROLE,
            _s(name, sql),
            _s(f"{name}: nobody by default", f"REVOKE ALL ON FUNCTION {fn} FROM {_NOBODY}"),
            _s(f"{name}: the application role", f"GRANT EXECUTE ON FUNCTION {fn} TO {APP_ROLE}"),
            _s(f"{name}: privileges (asserted)", acl_check(fn, (APP_ROLE,), ADMIN_DEFINER_ROLE)),
        )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    out = _as(
        ADMIN_DEFINER_ROLE,
        *[_s(f"drop {name}", f"DROP FUNCTION {fn}") for name, fn, _ in FUNCTIONS],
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
