# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``cm1_0001``: the connection lifecycle.

- ``connections`` gains ``expires_at`` (a connection past it is unusable at once: the credential read
  refuses it by database time), ``metadata`` (bounded jsonb of descriptive text; the service refuses
  secret-looking names and values) and the status ``expired`` (credentials wiped; only a reconnect with
  NEW credentials revives it). ``nexoro_app`` may now also change ``label``, ``scopes``,
  ``expires_at`` and ``metadata``; ``id``, ``tenant_id``, ``connector_id`` and ``auth_type`` stay
  immutable and the credential table is untouched.
- ``connection_events``: the append-only audit trail of one connection (created, updated,
  scopes_changed, granted, ungranted, rotated, revoked, expired, reconnected): actor, optional agent,
  and a small ``detail`` of ids, scope names and field names. It is written in the SAME transaction as
  the change it records, and holds no credential and no payload. Insert and select only.

The downgrade refuses while any event, expired connection, expiry or metadata exists."""

from typing import Final

from app.agents.sql import TABLE as AGENTS
from app.comms.reply_sql import REVISION as PREVIOUS_REVISION
from app.connectors.sql import _CONNECTION_INSERT, _CONNECTION_UPDATE, CONNECTIONS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _boundary_check, _grants, _policy, _protect

REVISION: Final = "cm1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

EVENTS: Final = f"{SCHEMA_APP}.connection_events"
KINDS: Final = (
    "created", "updated", "scopes_changed", "granted", "ungranted", "rotated", "revoked", "expired",
    "reconnected",
)  # fmt: skip
CONNECTION_INSERT: Final = (*_CONNECTION_INSERT, "expires_at", "metadata")
CONNECTION_UPDATE: Final = (*_CONNECTION_UPDATE, "label", "scopes", "expires_at", "metadata")
EVENT_INSERT: Final = (
    "id",
    "tenant_id",
    "connection_id",
    "event_type",
    "actor_id",
    "agent_id",
    "detail",
)
POLICIES: Final = ("cm1_events", ("SELECT", "INSERT"))
_KINDS_SQL = ", ".join(f"'{k}'" for k in KINDS)

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{CONNECTIONS}') IS NULL
     OR pg_catalog.to_regclass('{AGENTS}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.reply_proposals') IS NULL THEN
    RAISE EXCEPTION 'cm1 prerequisite: apply rp1_0001 first';
  END IF;
END
$do$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {EVENTS})
     OR EXISTS (SELECT 1 FROM {CONNECTIONS} WHERE status = 'expired' OR expires_at IS NOT NULL OR metadata <> '{{}}'::jsonb) THEN
    RAISE EXCEPTION 'cm1 downgrade refused: connection events, expiries or metadata exist';
  END IF;
END
$do$"""


def policy_name(command: str) -> str:
    return f"{POLICIES[0]}_{command.lower()}"


def upgrade_statements() -> list[Statement]:
    out: list[Statement] = [_s("check prerequisites", _PREREQUISITES)]
    out += _as(
        SEC_OWNER_ROLE,
        _s(
            "temporary: owner may reference the tenant (schema)",
            f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}",
        ),
        _s(
            "temporary: owner may reference the tenant (function)",
            f"GRANT EXECUTE ON FUNCTION {CURRENT_TENANT} TO {OWNER_ROLE}",
        ),
    )
    out += _as(
        OWNER_ROLE,
        _s(
            "connections: lifecycle columns",
            f"ALTER TABLE {CONNECTIONS} ADD COLUMN expires_at timestamptz, "
            "ADD COLUMN metadata jsonb NOT NULL DEFAULT '{}'::jsonb CONSTRAINT connections_metadata_check "
            "CHECK (pg_catalog.jsonb_typeof(metadata) = 'object' AND pg_catalog.pg_column_size(metadata) <= 2000)",
        ),
        _s(
            "connections: status rule",
            f"ALTER TABLE {CONNECTIONS} DROP CONSTRAINT connections_status_check",
        ),
        _s(
            "connections: active, revoked or expired",
            f"ALTER TABLE {CONNECTIONS} ADD CONSTRAINT connections_status_check CHECK (status IN ('active', 'revoked', 'expired'))",
        ),
        _s(
            "connections: lifecycle columns can be set at creation",
            f"GRANT INSERT (expires_at, metadata) ON TABLE {CONNECTIONS} TO {APP_ROLE}",
        ),
        _s(
            "connections: label, scopes, expiry and metadata can change",
            f"GRANT UPDATE (label, scopes, expires_at, metadata) ON TABLE {CONNECTIONS} TO {APP_ROLE}",
        ),
        _s(
            "connections: privileges as intended (asserted)",
            _boundary_check(
                CONNECTIONS, CONNECTION_INSERT, CONNECTION_UPDATE, delete=False, tag="cm1"
            ),
        ),
        _s(
            "connection events (append only audit trail)",
            f"CREATE TABLE {EVENTS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  connection_id uuid NOT NULL,\n"
            f"  event_type text NOT NULL CONSTRAINT connection_events_type_check CHECK (event_type IN ({_KINDS_SQL})),\n"
            "  actor_id uuid NOT NULL,\n"
            "  agent_id uuid,\n"
            "  detail jsonb NOT NULL DEFAULT '{}'::jsonb CONSTRAINT connection_events_detail_check "
            "CHECK (pg_catalog.jsonb_typeof(detail) = 'object' AND pg_catalog.pg_column_size(detail) <= 4000),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            f"  CONSTRAINT connection_events_connection_fk FOREIGN KEY (connection_id, tenant_id) REFERENCES {CONNECTIONS} (id, tenant_id),\n"
            f"  CONSTRAINT connection_events_agent_fk FOREIGN KEY (agent_id, tenant_id) REFERENCES {AGENTS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "connection events: per connection, newest first",
            f"CREATE INDEX connection_events_connection_idx ON {EVENTS} (tenant_id, connection_id, created_at DESC)",
        ),
        *_protect(EVENTS),
        *[_policy(EVENTS, policy_name(c), c) for c in POLICIES[1]],
        *_grants(EVENTS, EVENT_INSERT, (), delete=False),
        _s(
            "connection events: privileges as intended (asserted)",
            _boundary_check(EVENTS, EVENT_INSERT, (), delete=False, tag="cm1"),
        ),
    )
    out += _as(
        SEC_OWNER_ROLE,
        _s(
            "revoke the temporary schema grant",
            f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}",
        ),
        _s(
            "revoke the temporary function grant",
            f"REVOKE EXECUTE ON FUNCTION {CURRENT_TENANT} FROM {OWNER_ROLE}",
        ),
        _s(
            "current_tenant_id: owner and application only (asserted)",
            acl_check(CURRENT_TENANT, (APP_ROLE,), SEC_OWNER_ROLE),
        ),
    )
    return out


def downgrade_statements() -> list[Statement]:
    """Refuses while any event, expired connection, expiry or metadata exists."""
    return _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        _s(
            "look at events without forced RLS", f"ALTER TABLE {EVENTS} NO FORCE ROW LEVEL SECURITY"
        ),
        _s(
            "look at connections without forced RLS",
            f"ALTER TABLE {CONNECTIONS} NO FORCE ROW LEVEL SECURITY",
        ),
        _s("refuse while lifecycle data exists", _DOWNGRADE_GUARD),
        _s("connections: forced RLS again", f"ALTER TABLE {CONNECTIONS} FORCE ROW LEVEL SECURITY"),
        _s("drop connection events", f"DROP TABLE {EVENTS}"),
        _s(
            "connections: status rule",
            f"ALTER TABLE {CONNECTIONS} DROP CONSTRAINT connections_status_check",
        ),
        _s(
            "connections: active or revoked again",
            f"ALTER TABLE {CONNECTIONS} ADD CONSTRAINT connections_status_check CHECK (status IN ('active', 'revoked'))",
        ),
        _s(
            "connections: drop the lifecycle columns",
            f"ALTER TABLE {CONNECTIONS} DROP COLUMN metadata, DROP COLUMN expires_at",
        ),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
