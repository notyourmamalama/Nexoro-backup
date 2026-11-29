# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``dl1_0001``: the draft ledger (``channel_drafts``). Reviewed offline only.

One row per inbound email that a draft was ever started for: ``UNIQUE (tenant_id, event_id)`` is the
durable rule "one logical draft operation per inbound event". The row is written BEFORE the provider is
asked to create the draft (``creating``) and finished after (``created`` with the provider's draft id,
``failed`` when the provider definitely did not create it, ``uncertain`` when it may have). A row stuck in
``creating`` or ``uncertain`` is never retried automatically: that is the fail-closed answer to a provider
that has no documented idempotency key for drafts.

- Identity columns (tenant, event, channel) are INSERT-only; the application role may change only the
  outcome columns (state, the task and agent that hold the attempt, provider draft id, thread, error code,
  source, ``updated_at``) and never deletes.
- ``(tenant_id, provider_draft_id)`` is UNIQUE: one provider draft belongs to at most one inbound event.
- A CHECK makes ``state = 'created'`` and "has a provider draft id" the same fact.
- Composite foreign keys keep event, channel, task and agent in the SAME tenant, and the event must belong
  to the channel (``channel_events`` gains ``UNIQUE (id, channel_id, tenant_id)`` as the target).
- Forced RLS with the standard tenant policy. The downgrade refuses while any ledger row exists."""

from typing import Final

from app.agents.sql import TABLE as AGENTS
from app.comms.sql import CHANNELS, EVENTS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.files.sql import REVISION as PREVIOUS_REVISION
from app.skills.sql import _boundary_check, _grants, _policy, _protect
from app.tasks.sql import TASKS

REVISION: Final = "dl1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

DRAFTS: Final = f"{SCHEMA_APP}.channel_drafts"
STATES: Final = ("creating", "created", "failed", "uncertain")
SOURCES: Final = ("created", "reconciled")
DRAFT_INSERT: Final = (
    "id",
    "tenant_id",
    "event_id",
    "channel_id",
    "task_id",
    "agent_id",
    "created_by",
)
DRAFT_UPDATE: Final = (
    "state", "task_id", "agent_id", "provider_draft_id", "thread_id", "error_code", "source",
    "updated_at",
)  # fmt: skip
POLICIES: Final = ("dl1_drafts", ("SELECT", "INSERT", "UPDATE"))
_STATES_SQL = ", ".join(f"'{s}'" for s in STATES)
_SOURCES_SQL = ", ".join(f"'{s}'" for s in SOURCES)
_CODE = "'^[a-z][a-z0-9_.-]{0,63}$'"

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{EVENTS}') IS NULL
     OR pg_catalog.to_regclass('{CHANNELS}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL
     OR pg_catalog.to_regclass('{AGENTS}') IS NULL THEN
    RAISE EXCEPTION 'dl1 prerequisite: apply the earlier revisions first';
  END IF;
END
$do$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {DRAFTS}) THEN
    RAISE EXCEPTION 'dl1 downgrade refused: draft ledger rows exist';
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
            "channel events: a stable target proving an event belongs to its channel",
            f"ALTER TABLE {EVENTS} ADD CONSTRAINT channel_events_id_channel_tenant_key UNIQUE (id, channel_id, tenant_id)",
        ),
        _s(
            "draft ledger (one row per inbound event; identity is insert-only)",
            f"CREATE TABLE {DRAFTS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  event_id uuid NOT NULL,\n"
            "  channel_id uuid NOT NULL,\n"
            "  task_id uuid NOT NULL,\n"
            "  agent_id uuid NOT NULL,\n"
            f"  state text NOT NULL DEFAULT 'creating' CONSTRAINT draft_state_check CHECK (state IN ({_STATES_SQL})),\n"
            "  provider_draft_id text CONSTRAINT draft_provider_id_check CHECK (provider_draft_id IS NULL OR pg_catalog.char_length(provider_draft_id) BETWEEN 1 AND 300),\n"
            "  thread_id text CONSTRAINT draft_thread_check CHECK (thread_id IS NULL OR pg_catalog.char_length(thread_id) <= 300),\n"
            f"  error_code text CONSTRAINT draft_error_check CHECK (error_code IS NULL OR error_code ~ {_CODE}),\n"
            f"  source text NOT NULL DEFAULT 'created' CONSTRAINT draft_source_check CHECK (source IN ({_SOURCES_SQL})),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT draft_created_rule CHECK ((state = 'created') = (provider_draft_id IS NOT NULL)),\n"
            "  CONSTRAINT draft_id_tenant_key UNIQUE (id, tenant_id),\n"
            "  CONSTRAINT draft_event_once UNIQUE (tenant_id, event_id),\n"
            "  CONSTRAINT draft_provider_once UNIQUE (tenant_id, provider_draft_id),\n"
            f"  CONSTRAINT draft_event_fk FOREIGN KEY (event_id, channel_id, tenant_id) REFERENCES {EVENTS} (id, channel_id, tenant_id),\n"
            f"  CONSTRAINT draft_channel_fk FOREIGN KEY (channel_id, tenant_id) REFERENCES {CHANNELS} (id, tenant_id),\n"
            f"  CONSTRAINT draft_task_fk FOREIGN KEY (task_id, tenant_id) REFERENCES {TASKS} (id, tenant_id),\n"
            f"  CONSTRAINT draft_agent_fk FOREIGN KEY (agent_id, tenant_id) REFERENCES {AGENTS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "draft ledger: by state per tenant (recovery reads)",
            f"CREATE INDEX channel_drafts_state_idx ON {DRAFTS} (tenant_id, state, created_at)",
        ),
        *_protect(DRAFTS),
        *[_policy(DRAFTS, policy_name(c), c) for c in POLICIES[1]],
        *_grants(DRAFTS, DRAFT_INSERT, DRAFT_UPDATE, delete=False),
        _s(
            "draft ledger: privileges as intended (asserted)",
            _boundary_check(DRAFTS, DRAFT_INSERT, DRAFT_UPDATE, delete=False, tag="dl1"),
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
    """Refuses while any ledger row exists."""
    return _as(
        OWNER_ROLE,
        _s(
            "look at the ledger without forced RLS",
            f"ALTER TABLE {DRAFTS} NO FORCE ROW LEVEL SECURITY",
        ),
        _s("refuse while ledger rows exist", _DOWNGRADE_GUARD),
        _s("drop the draft ledger", f"DROP TABLE {DRAFTS}"),
        _s(
            "channel events: drop the foreign-key target",
            f"ALTER TABLE {EVENTS} DROP CONSTRAINT channel_events_id_channel_tenant_key",
        ),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
