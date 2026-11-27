# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``rp1_0001``: reviewable reply proposals.

``reply_proposals`` holds one proposed reply per originating inbound task. Everything a reviewer is
shown and everything the approval is bound to (recipient, subject, body, sending inbox, the digest,
the agent, the channel, the inbound event, the originating and the send task) is INSERT-only: the
application role cannot update those columns, so an approved message can never be edited under its
approval. Only the review and outcome columns change (status, reviewer, decision, error code, provider
message id, times), and ``nexoro_app`` never deletes. Composite foreign keys keep every reference in
the same tenant. ``channel_events`` gains ``UNIQUE (id, tenant_id)`` so a proposal can point at its
event. The downgrade refuses while any proposal exists."""

from typing import Final

from app.agents.sql import TABLE as AGENTS
from app.comms.inbound_sql import REVISION as PREVIOUS_REVISION
from app.comms.sql import CHANNELS, EVENTS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import _boundary_check, _grants, _policy, _protect
from app.tasks.sql import TASKS

REVISION: Final = "rp1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

REPLIES: Final = f"{SCHEMA_APP}.reply_proposals"
STATUSES: Final = ("pending", "approved", "rejected", "sent", "failed")
REPLY_INSERT: Final = (
    "id", "tenant_id", "agent_id", "channel_id", "event_id", "origin_task_id", "send_task_id",
    "approval_id", "recipient", "subject", "body", "inbox_address", "inbox_external_id",
    "payload_digest", "blocked_reason", "created_by",
)  # fmt: skip
REPLY_UPDATE: Final = (
    "status", "reviewer_id", "decided_at", "decision_reason", "error_code", "message_id", "sent_at",
    "updated_at",
)  # fmt: skip
POLICIES: Final = ("rp1_replies", ("SELECT", "INSERT", "UPDATE"))
_STATUSES_SQL = ", ".join(f"'{s}'" for s in STATUSES)
_CODE = "'^[a-z][a-z0-9_.-]{0,63}$'"

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{EVENTS}') IS NULL
     OR pg_catalog.to_regclass('{CHANNELS}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL
     OR pg_catalog.to_regclass('{AGENTS}') IS NULL
     OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute
                    WHERE attrelid = '{EVENTS}'::pg_catalog.regclass AND attname = 'next_attempt_at'
                      AND NOT attisdropped) THEN
    RAISE EXCEPTION 'rp1 prerequisite: apply ib1_0001 first';
  END IF;
END
$do$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {REPLIES}) THEN
    RAISE EXCEPTION 'rp1 downgrade refused: reply proposals exist';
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
            "channel events: a stable target for foreign keys",
            f"ALTER TABLE {EVENTS} ADD CONSTRAINT channel_events_id_tenant_key UNIQUE (id, tenant_id)",
        ),
        _s(
            "reply proposals (one per originating task; content is insert-only)",
            f"CREATE TABLE {REPLIES} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  agent_id uuid NOT NULL,\n"
            "  channel_id uuid NOT NULL,\n"
            "  event_id uuid NOT NULL,\n"
            "  origin_task_id uuid NOT NULL,\n"
            "  send_task_id uuid,\n"
            "  approval_id uuid,\n"
            "  recipient text NOT NULL CONSTRAINT reply_recipient_check CHECK (pg_catalog.char_length(recipient) BETWEEN 3 AND 254),\n"
            "  subject text NOT NULL CONSTRAINT reply_subject_check CHECK (pg_catalog.char_length(subject) BETWEEN 1 AND 300),\n"
            "  body text NOT NULL CONSTRAINT reply_body_check CHECK (pg_catalog.char_length(body) BETWEEN 1 AND 20000),\n"
            "  inbox_address text NOT NULL CONSTRAINT reply_inbox_check CHECK (pg_catalog.char_length(inbox_address) BETWEEN 3 AND 320),\n"
            "  inbox_external_id text NOT NULL CONSTRAINT reply_inbox_external_check CHECK (pg_catalog.char_length(inbox_external_id) BETWEEN 1 AND 320),\n"
            "  payload_digest text CONSTRAINT reply_digest_check CHECK (payload_digest IS NULL OR payload_digest ~ '^[0-9a-f]{64}$'),\n"
            f"  blocked_reason text CONSTRAINT reply_blocked_check CHECK (blocked_reason IS NULL OR blocked_reason ~ {_CODE}),\n"
            f"  status text NOT NULL DEFAULT 'pending' CONSTRAINT reply_status_check CHECK (status IN ({_STATUSES_SQL})),\n"
            "  reviewer_id uuid,\n"
            "  decided_at timestamptz,\n"
            "  decision_reason text CONSTRAINT reply_reason_check CHECK (decision_reason IS NULL OR pg_catalog.char_length(decision_reason) <= 500),\n"
            f"  error_code text CONSTRAINT reply_error_check CHECK (error_code IS NULL OR error_code ~ {_CODE}),\n"
            "  message_id text CONSTRAINT reply_message_check CHECK (message_id IS NULL OR pg_catalog.char_length(message_id) <= 300),\n"
            "  sent_at timestamptz,\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT reply_sendable_rule CHECK ((send_task_id IS NULL) = (payload_digest IS NULL) AND (send_task_id IS NULL) = (approval_id IS NULL)),\n"
            "  CONSTRAINT reply_blocked_rule CHECK (blocked_reason IS NULL OR send_task_id IS NULL),\n"
            "  CONSTRAINT reply_review_rule CHECK (status NOT IN ('approved', 'rejected') OR (reviewer_id IS NOT NULL AND decided_at IS NOT NULL)),\n"
            "  CONSTRAINT reply_sent_rule CHECK ((status = 'sent') = (sent_at IS NOT NULL)),\n"
            "  CONSTRAINT reply_id_tenant_key UNIQUE (id, tenant_id),\n"
            "  CONSTRAINT reply_origin_once UNIQUE (tenant_id, origin_task_id),\n"
            "  CONSTRAINT reply_send_once UNIQUE (tenant_id, send_task_id),\n"
            f"  CONSTRAINT reply_agent_fk FOREIGN KEY (agent_id, tenant_id) REFERENCES {AGENTS} (id, tenant_id),\n"
            f"  CONSTRAINT reply_channel_fk FOREIGN KEY (channel_id, tenant_id) REFERENCES {CHANNELS} (id, tenant_id),\n"
            f"  CONSTRAINT reply_event_fk FOREIGN KEY (event_id, tenant_id) REFERENCES {EVENTS} (id, tenant_id),\n"
            f"  CONSTRAINT reply_origin_fk FOREIGN KEY (origin_task_id, tenant_id) REFERENCES {TASKS} (id, tenant_id),\n"
            f"  CONSTRAINT reply_send_fk FOREIGN KEY (send_task_id, tenant_id) REFERENCES {TASKS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "reply proposals: newest first per tenant and status",
            f"CREATE INDEX reply_proposals_status_idx ON {REPLIES} (tenant_id, status, created_at)",
        ),
        *_protect(REPLIES),
        *[_policy(REPLIES, policy_name(c), c) for c in POLICIES[1]],
        *_grants(REPLIES, REPLY_INSERT, REPLY_UPDATE, delete=False),
        _s(
            "reply proposals: privileges as intended (asserted)",
            _boundary_check(REPLIES, REPLY_INSERT, REPLY_UPDATE, delete=False, tag="rp1"),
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
    """Refuses while any reply proposal exists."""
    return _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        _s(
            "look at proposals without forced RLS",
            f"ALTER TABLE {REPLIES} NO FORCE ROW LEVEL SECURITY",
        ),
        _s("refuse while proposals exist", _DOWNGRADE_GUARD),
        _s("drop reply proposals", f"DROP TABLE {REPLIES}"),
        _s(
            "channel events: drop the foreign-key target",
            f"ALTER TABLE {EVENTS} DROP CONSTRAINT channel_events_id_tenant_key",
        ),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
