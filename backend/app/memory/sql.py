# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``mem1_0001``: memories, conversations, messages and conversation summaries.
Reviewed offline only.

Same isolation as agents and skills (DECISIONS S1, S3b): forced RLS, policies for ``nexoro_app``
only comparing ``tenant_id`` with ``nexoro_sec.current_tenant_id()``, exact column-level grants,
the boundary asserted inside the migration, and composite ``(…_id, tenant_id)`` foreign keys so a
row can only point at a row of its own tenant.

What the database itself guarantees, beyond the application:

- ``messages`` are the ORIGINAL record: SELECT and INSERT only, never UPDATE. Deleting a
  conversation (retention, erasure) removes its messages and summary through ``ON DELETE CASCADE``;
  the application role needs no DELETE on those two tables.
- At most one ACTIVE, VERIFIED memory per (tenant, category, subject, key): a second one is a
  unique violation, so a verified fact can never be silently overwritten by a race.
- A fact an agent inferred can never be stored as verified (CHECK), and business memory has no
  subject while customer and task memory always do (CHECK).
- ``memories`` are corrected by archiving and inserting, so the UPDATE grant covers only the archive
  columns: content can never be edited in place.
- Search is PostgreSQL full text (``tsvector`` generated columns with GIN indexes, the ``simple``
  configuration so no language is assumed). No extension is required: pgvector is NOT used.
"""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.skills.sql import (
    REVISION as PREVIOUS_REVISION,
)
from app.skills.sql import (
    _boundary_check,
    _grants,
    _no_data,
    _policy,
    _protect,
)

REVISION: Final = "mem1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

MEMORIES: Final = f"{SCHEMA_APP}.memories"
CONVERSATIONS: Final = f"{SCHEMA_APP}.conversations"
MESSAGES: Final = f"{SCHEMA_APP}.messages"
SUMMARIES: Final = f"{SCHEMA_APP}.conversation_summaries"
_TENANTS: Final = f"{SCHEMA_APP}.tenants"
_AGENTS: Final = f"{SCHEMA_APP}.agents"

_MEMORY_INSERT = (
    "id",
    "tenant_id",
    "category",
    "subject_ref",
    "fact_key",
    "content",
    "source_kind",
    "source_ref",
    "verification",
    "confidence",
    "created_by",
    "expires_at",
    "supersedes",
    "conflicts_with",
)
_MEMORY_UPDATE = ("status", "archived_at", "archived_reason", "updated_at")
_CONVERSATION_INSERT = (
    "id",
    "tenant_id",
    "agent_id",
    "subject_ref",
    "title",
    "metadata",
    "created_by",
)
_CONVERSATION_UPDATE = ("message_count", "last_message_at", "updated_at")
_MESSAGE_INSERT = (
    "id",
    "tenant_id",
    "conversation_id",
    "seq",
    "role",
    "agent_id",
    "content",
    "created_by",
)
_SUMMARY_INSERT = ("conversation_id", "tenant_id", "content", "source_message_ids", "created_by")
_SUMMARY_UPDATE = ("content", "source_message_ids", "revision", "created_by", "updated_at")

_SUBJECT = "'^[A-Za-z0-9._:@-]{1,128}$'"

# (table, policy-name prefix, commands) in creation order
POLICIES: Final = {
    MEMORIES: ("mem1_memories", ("SELECT", "INSERT", "UPDATE", "DELETE")),
    CONVERSATIONS: ("mem1_conversations", ("SELECT", "INSERT", "UPDATE", "DELETE")),
    MESSAGES: ("mem1_messages", ("SELECT", "INSERT")),
    SUMMARIES: ("mem1_summaries", ("SELECT", "INSERT", "UPDATE")),
}


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.skills') IS NULL THEN
    RAISE EXCEPTION 'mem1 prerequisite: apply sk1_0001 first';
  END IF;
END
$do$"""


def _tenant_policies(table: str) -> list[Statement]:
    return [_policy(table, policy_name(table, c), c) for c in POLICIES[table][1]]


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
    tables: list[Statement] = [
        _s(
            "memories",
            f"CREATE TABLE {MEMORIES} (\n"
            "  id uuid PRIMARY KEY,\n"
            f"  tenant_id uuid NOT NULL REFERENCES {_TENANTS} (id),\n"
            "  category text NOT NULL CONSTRAINT memories_category_check "
            "CHECK (category IN ('business', 'customer', 'task')),\n"
            f"  subject_ref text CONSTRAINT memories_subject_check "
            f"CHECK (subject_ref IS NULL OR subject_ref ~ {_SUBJECT}),\n"
            "  fact_key text CONSTRAINT memories_key_check "
            "CHECK (fact_key IS NULL OR fact_key ~ '^[a-z][a-z0-9_.-]{0,99}$'),\n"
            "  content text NOT NULL CONSTRAINT memories_content_check "
            "CHECK (pg_catalog.char_length(content) BETWEEN 1 AND 4000),\n"
            "  content_tsv tsvector GENERATED ALWAYS AS "
            "(pg_catalog.to_tsvector('simple', content)) STORED,\n"
            "  source_kind text NOT NULL CONSTRAINT memories_source_check "
            "CHECK (source_kind IN ('user_stated', 'imported', 'conversation', 'agent_inferred')),\n"
            "  source_ref text CONSTRAINT memories_source_ref_check "
            "CHECK (source_ref IS NULL OR pg_catalog.char_length(source_ref) BETWEEN 1 AND 200),\n"
            "  verification text NOT NULL CONSTRAINT memories_verification_check "
            "CHECK (verification IN ('verified', 'unverified')),\n"
            "  confidence smallint CONSTRAINT memories_confidence_check "
            "CHECK (confidence BETWEEN 0 AND 100),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  expires_at timestamptz,\n"
            "  status text NOT NULL DEFAULT 'active' CONSTRAINT memories_status_check "
            "CHECK (status IN ('active', 'archived')),\n"
            "  archived_at timestamptz,\n"
            "  archived_reason text CONSTRAINT memories_reason_check "
            "CHECK (archived_reason IS NULL OR pg_catalog.char_length(archived_reason) <= 200),\n"
            "  supersedes uuid,\n"
            "  conflicts_with uuid,\n"
            "  CONSTRAINT memories_subject_rule CHECK ((category = 'business') = (subject_ref IS NULL)),\n"
            "  CONSTRAINT memories_inferred_rule "
            "CHECK (source_kind <> 'agent_inferred' OR verification = 'unverified'),\n"
            "  CONSTRAINT memories_archive_rule CHECK ((status = 'archived') = (archived_at IS NOT NULL)),\n"
            "  CONSTRAINT memories_id_tenant_key UNIQUE (id, tenant_id),\n"
            "  CONSTRAINT memories_supersedes_fk FOREIGN KEY (supersedes, tenant_id) "
            f"REFERENCES {MEMORIES} (id, tenant_id) ON DELETE SET NULL (supersedes),\n"
            "  CONSTRAINT memories_conflict_fk FOREIGN KEY (conflicts_with, tenant_id) "
            f"REFERENCES {MEMORIES} (id, tenant_id) ON DELETE SET NULL (conflicts_with)\n"
            ")",
        ),
        _s(
            "memories: scope index",
            f"CREATE INDEX memories_scope_idx ON {MEMORIES} (tenant_id, category, subject_ref) "
            "WHERE status = 'active'",
        ),
        _s(
            "memories: full text index",
            f"CREATE INDEX memories_tsv_idx ON {MEMORIES} USING gin (content_tsv)",
        ),
        _s(
            "memories: one verified fact per key",
            f"CREATE UNIQUE INDEX memories_one_verified_key ON {MEMORIES} "
            "(tenant_id, category, COALESCE(subject_ref, ''), fact_key) "
            "WHERE status = 'active' AND verification = 'verified' AND fact_key IS NOT NULL",
        ),
        *_protect(MEMORIES),
        *_tenant_policies(MEMORIES),
        *_grants(MEMORIES, _MEMORY_INSERT, _MEMORY_UPDATE, delete=True),
        _s(
            "memories: privileges as intended (asserted)",
            _boundary_check(MEMORIES, _MEMORY_INSERT, _MEMORY_UPDATE, delete=True, tag="mem1"),
        ),
        _s(
            "conversations",
            f"CREATE TABLE {CONVERSATIONS} (\n"
            "  id uuid PRIMARY KEY,\n"
            f"  tenant_id uuid NOT NULL REFERENCES {_TENANTS} (id),\n"
            "  agent_id uuid,\n"
            "  subject_ref text CONSTRAINT conversations_subject_check "
            f"CHECK (subject_ref IS NULL OR subject_ref ~ {_SUBJECT}),\n"
            "  title text CONSTRAINT conversations_title_check "
            "CHECK (title IS NULL OR pg_catalog.char_length(title) BETWEEN 1 AND 200),\n"
            "  metadata jsonb NOT NULL DEFAULT '{}' CONSTRAINT conversations_metadata_check "
            "CHECK (pg_catalog.jsonb_typeof(metadata) = 'object' "
            "AND pg_catalog.octet_length(CAST(metadata AS text)) <= 4000),\n"
            "  message_count integer NOT NULL DEFAULT 0 CONSTRAINT conversations_count_check "
            "CHECK (message_count >= 0),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  last_message_at timestamptz,\n"
            "  CONSTRAINT conversations_id_tenant_key UNIQUE (id, tenant_id),\n"
            "  CONSTRAINT conversations_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "conversations: subject index",
            f"CREATE INDEX conversations_subject_idx ON {CONVERSATIONS} (tenant_id, subject_ref, created_at)",
        ),
        *_protect(CONVERSATIONS),
        *_tenant_policies(CONVERSATIONS),
        *_grants(CONVERSATIONS, _CONVERSATION_INSERT, _CONVERSATION_UPDATE, delete=True),
        _s(
            "conversations: privileges as intended (asserted)",
            _boundary_check(
                CONVERSATIONS, _CONVERSATION_INSERT, _CONVERSATION_UPDATE, delete=True, tag="mem1"
            ),
        ),
        _s(
            "messages",
            f"CREATE TABLE {MESSAGES} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  conversation_id uuid NOT NULL,\n"
            "  seq integer NOT NULL CONSTRAINT messages_seq_check CHECK (seq >= 1),\n"
            "  role text NOT NULL CONSTRAINT messages_role_check "
            "CHECK (role IN ('customer', 'staff', 'agent', 'system')),\n"
            "  agent_id uuid CONSTRAINT messages_agent_role_check "
            "CHECK (agent_id IS NULL OR role = 'agent'),\n"
            "  content text NOT NULL CONSTRAINT messages_content_check "
            "CHECK (pg_catalog.char_length(content) BETWEEN 1 AND 16000),\n"
            "  content_tsv tsvector GENERATED ALWAYS AS "
            "(pg_catalog.to_tsvector('simple', content)) STORED,\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT messages_order_key UNIQUE (conversation_id, seq),\n"
            "  CONSTRAINT messages_conversation_fk FOREIGN KEY (conversation_id, tenant_id) "
            f"REFERENCES {CONVERSATIONS} (id, tenant_id) ON DELETE CASCADE,\n"
            "  CONSTRAINT messages_agent_fk FOREIGN KEY (agent_id, tenant_id) "
            f"REFERENCES {_AGENTS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "messages: full text index",
            f"CREATE INDEX messages_tsv_idx ON {MESSAGES} USING gin (content_tsv)",
        ),
        _s(
            "messages: tenant index",
            f"CREATE INDEX messages_tenant_idx ON {MESSAGES} (tenant_id, conversation_id)",
        ),
        *_protect(MESSAGES),
        *_tenant_policies(MESSAGES),
        *_grants(MESSAGES, _MESSAGE_INSERT, (), delete=False),
        _s(
            "messages: privileges as intended (asserted)",
            _boundary_check(MESSAGES, _MESSAGE_INSERT, (), delete=False, tag="mem1"),
        ),
        _s(
            "conversation summaries",
            f"CREATE TABLE {SUMMARIES} (\n"
            "  conversation_id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  content text NOT NULL CONSTRAINT summaries_content_check "
            "CHECK (pg_catalog.char_length(content) BETWEEN 1 AND 4000),\n"
            "  source_message_ids uuid[] NOT NULL CONSTRAINT summaries_sources_check "
            "CHECK (pg_catalog.cardinality(source_message_ids) BETWEEN 1 AND 200),\n"
            "  revision integer NOT NULL DEFAULT 1 CONSTRAINT summaries_revision_check "
            "CHECK (revision >= 1),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT summaries_conversation_fk FOREIGN KEY (conversation_id, tenant_id) "
            f"REFERENCES {CONVERSATIONS} (id, tenant_id) ON DELETE CASCADE\n"
            ")",
        ),
        *_protect(SUMMARIES),
        *_tenant_policies(SUMMARIES),
        *_grants(SUMMARIES, _SUMMARY_INSERT, _SUMMARY_UPDATE, delete=False),
        _s(
            "summaries: privileges as intended (asserted)",
            _boundary_check(SUMMARIES, _SUMMARY_INSERT, _SUMMARY_UPDATE, delete=False, tag="mem1"),
        ),
    ]
    out += _as(OWNER_ROLE, *tables)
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
    """Dependents first. Refuses while any of the four tables holds data."""
    return _as(
        OWNER_ROLE,
        *_no_data(SUMMARIES, MESSAGES, CONVERSATIONS, MEMORIES),
        _s("drop summaries", f"DROP TABLE {SUMMARIES}"),
        _s("drop messages", f"DROP TABLE {MESSAGES}"),
        _s("drop conversations", f"DROP TABLE {CONVERSATIONS}"),
        _s("drop memories", f"DROP TABLE {MEMORIES}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
