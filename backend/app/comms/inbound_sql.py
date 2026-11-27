# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``ib1_0001``: processing state of inbound channel events.

``channel_events`` stays append-only for everything the provider sent (the message columns can never
change). It gains the ROUTING state, the only columns ``nexoro_app`` may update:

- ``status``: ``received`` (default) | ``routed`` | ``skipped`` | ``failed`` | ``dead``;
- ``attempts``, ``error_code`` (a fixed code, never provider text) and ``processed_at``;
- ``next_attempt_at``: when a failed event may be retried (bounded exponential backoff);
- ``claimed_by`` / ``claim_expires_at``: a lease so exactly one worker handles an event at a time and
  a crashed worker's events become eligible again when the lease lapses (always set together);
- ``task_id``: the ONE task the event created. A composite foreign key keeps it in the same tenant,
  a UNIQUE constraint on (tenant, task) means one task can belong to at most one event, and a CHECK
  makes ``status = 'routed'`` and a task link the same fact.

A new UPDATE policy applies the same tenant rule as every other. The downgrade refuses while any
event has left ``received`` or carries a task."""

from typing import Final

from app.comms.sql import ASSIGNMENTS, CHANNELS, EVENT_INSERT, EVENTS
from app.comms.sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _boundary_check, _policy
from app.tasks.sql import TASKS

REVISION: Final = "ib1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

STATUSES: Final = ("received", "routed", "skipped", "failed", "dead")
EVENT_UPDATE: Final = (
    "status", "attempts", "task_id", "error_code", "processed_at", "next_attempt_at", "claimed_by",
    "claim_expires_at",
)  # fmt: skip
POLICY: Final = "ib1_events_update"
_STATUSES_SQL = ", ".join(f"'{s}'" for s in STATUSES)

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{EVENTS}') IS NULL
     OR pg_catalog.to_regclass('{ASSIGNMENTS}') IS NULL
     OR pg_catalog.to_regclass('{CHANNELS}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL THEN
    RAISE EXCEPTION 'ib1 prerequisite: apply ai1_0001 first';
  END IF;
END
$do$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {EVENTS} WHERE status <> 'received' OR task_id IS NOT NULL OR attempts <> 0) THEN
    RAISE EXCEPTION 'ib1 downgrade refused: inbound events have been processed';
  END IF;
END
$do$"""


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
            "channel events: processing state",
            f"ALTER TABLE {EVENTS} "
            f"ADD COLUMN status text NOT NULL DEFAULT 'received' CONSTRAINT channel_events_status_check CHECK (status IN ({_STATUSES_SQL})), "
            "ADD COLUMN attempts integer NOT NULL DEFAULT 0 CONSTRAINT channel_events_attempts_check CHECK (attempts >= 0), "
            "ADD COLUMN task_id uuid, "
            "ADD COLUMN error_code text CONSTRAINT channel_events_error_check CHECK (error_code IS NULL OR error_code ~ '^[a-z][a-z0-9_.-]{0,63}$'), "
            "ADD COLUMN processed_at timestamptz, "
            "ADD COLUMN next_attempt_at timestamptz, "
            "ADD COLUMN claimed_by text CONSTRAINT channel_events_claimer_check CHECK (claimed_by IS NULL OR pg_catalog.char_length(claimed_by) BETWEEN 1 AND 100), "
            "ADD COLUMN claim_expires_at timestamptz, "
            "ADD CONSTRAINT channel_events_claim_rule CHECK ((claimed_by IS NULL) = (claim_expires_at IS NULL)), "
            "ADD CONSTRAINT channel_events_routed_rule CHECK ((status = 'routed') = (task_id IS NOT NULL)), "
            f"ADD CONSTRAINT channel_events_task_fk FOREIGN KEY (task_id, tenant_id) REFERENCES {TASKS} (id, tenant_id), "
            "ADD CONSTRAINT channel_events_task_once UNIQUE (tenant_id, task_id)",
        ),
        _s(
            "channel events: the sweep's index (unfinished events, oldest first)",
            f"CREATE INDEX channel_events_pending_idx ON {EVENTS} (tenant_id, created_at) WHERE status IN ('received', 'failed')",
        ),
        _policy(EVENTS, POLICY, "UPDATE"),
        _s(
            "channel events: only the processing columns can change",
            f"GRANT UPDATE ({', '.join(EVENT_UPDATE)}) ON TABLE {EVENTS} TO {APP_ROLE}",
        ),
        _s(
            "channel events: privileges as intended (asserted)",
            _boundary_check(EVENTS, EVENT_INSERT, EVENT_UPDATE, delete=False, tag="ib1"),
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
    """Refuses while any event has been processed."""
    return _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        _s(
            "look at events without forced RLS", f"ALTER TABLE {EVENTS} NO FORCE ROW LEVEL SECURITY"
        ),
        _s("refuse while processed events exist", _DOWNGRADE_GUARD),
        _s("events: forced RLS again", f"ALTER TABLE {EVENTS} FORCE ROW LEVEL SECURITY"),
        _s("events: drop the update policy", f"DROP POLICY {POLICY} ON {EVENTS}"),
        _s(
            "events: drop the sweep index",
            f"DROP INDEX {EVENTS.rsplit('.', 1)[0]}.channel_events_pending_idx",
        ),
        _s(
            "events: drop the processing state",
            f"ALTER TABLE {EVENTS} DROP CONSTRAINT channel_events_task_once, DROP CONSTRAINT channel_events_task_fk, "
            "DROP CONSTRAINT channel_events_routed_rule, DROP CONSTRAINT channel_events_claim_rule, "
            "DROP COLUMN claim_expires_at, DROP COLUMN claimed_by, DROP COLUMN next_attempt_at, "
            "DROP COLUMN processed_at, DROP COLUMN error_code, "
            "DROP COLUMN task_id, DROP COLUMN attempts, DROP COLUMN status",
        ),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
