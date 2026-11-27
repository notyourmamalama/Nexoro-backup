# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``cv1_0001``: the conversation event log and message idempotency/provenance.
Reviewed offline only; NOT applied.

``conversation_events`` is an append-only, per-tenant ordered log (``seq`` is an identity column, the
cursor of the events API). It is written in the SAME transaction as the thing it describes and
carries ids and small scalars only, never message content. ``nexoro_app`` may SELECT and INSERT, never
UPDATE or DELETE; deleting a conversation removes its events through ``ON DELETE CASCADE``.

``messages`` stay insert-only and gain three nullable columns: ``idempotency_key`` (a client retry
cannot duplicate a message: a partial unique index per conversation) and ``task_id`` / ``step_id``
(the provenance of an agent's reply; both set or both null, the task checked with a tenant-composite
foreign key). The upgrade re-asserts the exact INSERT column list of ``messages``.

The downgrade refuses while any event exists or any message carries a task or idempotency value,
because dropping them would erase that history."""

from typing import Final

from app.agents.tier_sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.memory.sql import _MESSAGE_INSERT, CONVERSATIONS, MESSAGES
from app.skills.sql import _boundary_check, _grants, _policy, _protect
from app.tasks.sql import TASKS

REVISION: Final = "cv1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

EVENTS: Final = f"{SCHEMA_APP}.conversation_events"
EVENT_TYPES: Final = (
    "conversation.created",
    "message.added",
    "turn.requested",
    "turn.replied",
    "turn.failed",
)
MESSAGE_INSERT: Final = (*_MESSAGE_INSERT, "task_id", "step_id", "idempotency_key")
EVENT_INSERT: Final = (
    "tenant_id",
    "conversation_id",
    "type",
    "message_id",
    "task_id",
    "actor_id",
    "data",
    "dedupe_key",
)
_TYPES_SQL = ", ".join(f"'{t}'" for t in EVENT_TYPES)
_KEY = "'^[A-Za-z0-9._:-]{1,128}$'"

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{MESSAGES}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL
     OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute WHERE attrelid = '{SCHEMA_APP}.agent_versions'::pg_catalog.regclass AND attname = 'tier' AND NOT attisdropped) THEN
    RAISE EXCEPTION 'cv1 prerequisite: apply tr1_0001 first';
  END IF;
END
$do$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {EVENTS})
     OR EXISTS (SELECT 1 FROM {MESSAGES} WHERE task_id IS NOT NULL OR step_id IS NOT NULL OR idempotency_key IS NOT NULL) THEN
    RAISE EXCEPTION 'cv1 downgrade refused: conversation events or message provenance exist';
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
            "messages: idempotency key, task and step provenance",
            f"ALTER TABLE {MESSAGES}\n"
            "  ADD COLUMN task_id uuid,\n"
            "  ADD COLUMN step_id uuid,\n"
            "  ADD COLUMN idempotency_key text CONSTRAINT messages_idem_check "
            f"CHECK (idempotency_key IS NULL OR idempotency_key ~ {_KEY}),\n"
            "  ADD CONSTRAINT messages_source_check CHECK ((task_id IS NULL) = (step_id IS NULL)),\n"
            "  ADD CONSTRAINT messages_task_fk FOREIGN KEY (task_id, tenant_id) "
            f"REFERENCES {TASKS} (id, tenant_id)",
        ),
        _s(
            "messages: one message per idempotency key and conversation",
            f"CREATE UNIQUE INDEX messages_idem_key ON {MESSAGES} (conversation_id, idempotency_key) "
            "WHERE idempotency_key IS NOT NULL",
        ),
        _s(
            "messages: provenance columns are set at creation only",
            f"GRANT INSERT (task_id, step_id, idempotency_key) ON TABLE {MESSAGES} TO {APP_ROLE}",
        ),
        _s(
            "messages: privileges as intended (asserted)",
            _boundary_check(MESSAGES, MESSAGE_INSERT, (), delete=False, tag="cv1"),
        ),
        _s(
            "conversation events (append-only log)",
            f"CREATE TABLE {EVENTS} (\n"
            "  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  conversation_id uuid NOT NULL,\n"
            f"  type text NOT NULL CONSTRAINT conv_events_type_check CHECK (type IN ({_TYPES_SQL})),\n"
            "  message_id uuid,\n"
            "  task_id uuid,\n"
            "  actor_id uuid,\n"
            "  dedupe_key text CONSTRAINT conv_events_dedupe_check "
            "CHECK (dedupe_key IS NULL OR dedupe_key ~ '^[A-Za-z0-9._:-]{1,200}$'),\n"
            # the writing transaction, a default only: the cursor reader never passes an event whose
            # transaction is still open (see ``PostgresRepository.list_events``)
            "  txid xid8 NOT NULL DEFAULT pg_catalog.pg_current_xact_id(),\n"
            "  data jsonb NOT NULL DEFAULT '{}' CONSTRAINT conv_events_data_check "
            "CHECK (pg_catalog.jsonb_typeof(data) = 'object' AND pg_catalog.octet_length(CAST(data AS text)) <= 1000),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT conv_events_conversation_fk FOREIGN KEY (conversation_id, tenant_id) "
            f"REFERENCES {CONVERSATIONS} (id, tenant_id) ON DELETE CASCADE,\n"
            "  CONSTRAINT conv_events_task_fk FOREIGN KEY (task_id, tenant_id) "
            f"REFERENCES {TASKS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "conversation events: tenant feed index",
            f"CREATE INDEX conv_events_tenant_idx ON {EVENTS} (tenant_id, seq)",
        ),
        _s(
            "conversation events: conversation feed index",
            f"CREATE INDEX conv_events_conversation_idx ON {EVENTS} (tenant_id, conversation_id, seq)",
        ),
        _s(
            "conversation events: one event per dedupe key and conversation",
            f"CREATE UNIQUE INDEX conv_events_dedupe_key ON {EVENTS} (conversation_id, dedupe_key) "
            "WHERE dedupe_key IS NOT NULL",
        ),
        *_protect(EVENTS),
        _policy(EVENTS, "cv1_events_select", "SELECT"),
        _policy(EVENTS, "cv1_events_insert", "INSERT"),
        *_grants(EVENTS, EVENT_INSERT, (), delete=False),
        _s(
            "conversation events: privileges as intended (asserted)",
            _boundary_check(EVENTS, EVENT_INSERT, (), delete=False, tag="cv1"),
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
    return _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        _s(
            "look at events without forced RLS", f"ALTER TABLE {EVENTS} NO FORCE ROW LEVEL SECURITY"
        ),
        _s(
            "look at messages without forced RLS",
            f"ALTER TABLE {MESSAGES} NO FORCE ROW LEVEL SECURITY",
        ),
        _s("refuse while events or provenance exist", _DOWNGRADE_GUARD),
        _s("messages: forced RLS again", f"ALTER TABLE {MESSAGES} FORCE ROW LEVEL SECURITY"),
        _s("drop conversation events", f"DROP TABLE {EVENTS}"),
        _s(
            "messages: drop idempotency and provenance",
            f"ALTER TABLE {MESSAGES} DROP COLUMN task_id, DROP COLUMN step_id, DROP COLUMN idempotency_key",
        ),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
