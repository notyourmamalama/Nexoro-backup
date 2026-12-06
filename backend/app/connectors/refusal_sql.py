# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``rr1_0001``: refused sign-in refreshes (S6-T10).

``connection_refresh_refusals`` holds at most one row per connection: the credential VERSION whose refresh the
provider refused, and when. No token, code or provider text. It is a status, not an audit trail: the connection,
its credential and its events are never touched by a refusal. A row counts only while the connection still has that
credential version, so a later reconnect or refresh supersedes it without anything being deleted.

Forced row-level security; ``nexoro_app`` selects, inserts and updates its own tenant's rows and never deletes.
Rolling the application back leaves the table unused. The downgrade is manual and refuses while any row exists."""

from typing import Final

from app.comms.phone_sql import REVISION as PREVIOUS_REVISION
from app.connectors.sql import CONNECTIONS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT
from app.skills.sql import _boundary_check, _grants, _policy, _protect

REVISION: Final = "rr1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

REFUSALS: Final = f"{SCHEMA_APP}.connection_refresh_refusals"
INSERT_COLUMNS: Final = ("tenant_id", "connection_id", "credential_version")
UPDATE_COLUMNS: Final = ("credential_version", "refused_at")
COMMANDS: Final = ("SELECT", "INSERT", "UPDATE")

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{CONNECTIONS}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.phone_numbers') IS NULL THEN
    RAISE EXCEPTION 'rr1 prerequisite: apply ph1_0001 first';
  END IF;
END
$do$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {REFUSALS}) THEN
    RAISE EXCEPTION 'rr1 downgrade refused: refresh refusals exist';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    out: list[Statement] = [_s("check prerequisites", _PREREQUISITES)]
    out += _as(
        SEC_OWNER_ROLE,
        _s("temporary: owner may reference the tenant (schema)", f"GRANT USAGE ON SCHEMA {SCHEMA_SEC} TO {OWNER_ROLE}"),
        _s("temporary: owner may reference the tenant (function)", f"GRANT EXECUTE ON FUNCTION {CURRENT_TENANT} TO {OWNER_ROLE}"),
    )  # fmt: skip
    out += _as(
        OWNER_ROLE,
        _s(
            "refresh refusals (one current status per connection)",
            f"CREATE TABLE {REFUSALS} (\n"
            "  tenant_id uuid NOT NULL,\n"
            "  connection_id uuid NOT NULL,\n"
            "  credential_version integer NOT NULL CONSTRAINT connection_refresh_refusals_version_check CHECK (credential_version >= 1),\n"
            "  refused_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT connection_refresh_refusals_pkey PRIMARY KEY (tenant_id, connection_id),\n"
            f"  CONSTRAINT connection_refresh_refusals_connection_fk FOREIGN KEY (connection_id, tenant_id) REFERENCES {CONNECTIONS} (id, tenant_id)\n"
            ")",
        ),
        *_protect(REFUSALS),
        *[_policy(REFUSALS, f"rr1_refusals_{c.lower()}", c) for c in COMMANDS],
        *_grants(REFUSALS, INSERT_COLUMNS, UPDATE_COLUMNS, delete=False),
        _s(
            "refresh refusals: privileges as intended (asserted)",
            _boundary_check(REFUSALS, INSERT_COLUMNS, UPDATE_COLUMNS, delete=False, tag="rr1"),
        ),
    )
    out += _as(
        SEC_OWNER_ROLE,
        _s("revoke the temporary schema grant", f"REVOKE USAGE ON SCHEMA {SCHEMA_SEC} FROM {OWNER_ROLE}"),
        _s("revoke the temporary function grant", f"REVOKE EXECUTE ON FUNCTION {CURRENT_TENANT} FROM {OWNER_ROLE}"),
    )  # fmt: skip
    return out


def downgrade_statements() -> list[Statement]:
    """Never run by rolling the application back. Refuses while any refusal is recorded."""
    return _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        _s("look at refusals without forced RLS", f"ALTER TABLE {REFUSALS} NO FORCE ROW LEVEL SECURITY"),
        _s("refuse while refusals exist", _DOWNGRADE_GUARD),
        _s("drop refresh refusals", f"DROP TABLE {REFUSALS}"),
    )  # fmt: skip


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
