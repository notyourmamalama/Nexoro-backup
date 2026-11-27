# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``kn1_0001``: knowledge sources, their original bytes, searchable sections and fact
proposals. Reviewed offline only; NOT applied.

Same isolation as every tenant table (DECISIONS S1, S3b): forced RLS, policies for ``nexoro_app``
only comparing ``tenant_id`` with ``nexoro_sec.current_tenant_id()``, exact column grants, the
boundary asserted inside the migration, tenant-composite foreign keys.

- PostgreSQL is the durable source of truth, including the ORIGINAL bytes (``knowledge_blobs``, at
  most 5 MB each), in a table of their own so no listing or search can select them.
- Sections are searchable through a generated ``tsvector`` (``simple`` configuration, GIN): no
  extension, no embedding provider (pgvector was evaluated and deliberately not chosen yet).
- A source is never deleted: removal purges its blob and sections (the application role may DELETE
  only those two tables) and leaves the record.
- Proposals are NOT facts. They carry their evidence and, when a person approves one, the id of the
  memory that was created in the existing memory system (``memory_id`` -> ``memories``).
"""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.evaluation.sql import REVISION as PREVIOUS_REVISION
from app.skills.sql import _boundary_check, _grants, _no_data, _policy, _protect

REVISION: Final = "kn1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

SOURCES: Final = f"{SCHEMA_APP}.knowledge_sources"
BLOBS: Final = f"{SCHEMA_APP}.knowledge_blobs"
SECTIONS: Final = f"{SCHEMA_APP}.knowledge_sections"
PROPOSALS: Final = f"{SCHEMA_APP}.knowledge_proposals"
_TENANTS: Final = f"{SCHEMA_APP}.tenants"
_MEMORIES: Final = f"{SCHEMA_APP}.memories"

_SOURCE_INSERT = (
    "id", "tenant_id", "title", "filename", "media_type", "size_bytes", "sha256", "status",
    "error_code", "section_count", "created_by",
)  # fmt: skip
_SOURCE_UPDATE = (
    "title", "filename", "media_type", "size_bytes", "sha256", "status", "extraction_status",
    "extraction_code", "version", "section_count", "updated_at", "removed_at",
)  # fmt: skip
_BLOB_INSERT = ("source_id", "tenant_id", "content")
_BLOB_UPDATE = ("content",)
_SECTION_INSERT = (
    "id",
    "tenant_id",
    "source_id",
    "version",
    "seq",
    "heading",
    "text",
    "char_count",
)
_PROPOSAL_INSERT = (
    "id", "tenant_id", "source_id", "source_version", "category", "subject_ref", "fact_key",
    "content", "evidence", "confidence", "extractor", "conflicts",
)  # fmt: skip
_PROPOSAL_UPDATE = ("status", "memory_id", "decided_by", "decided_at")

POLICIES: Final = {
    SOURCES: ("kn1_sources", ("SELECT", "INSERT", "UPDATE")),
    BLOBS: ("kn1_blobs", ("SELECT", "INSERT", "UPDATE", "DELETE")),
    SECTIONS: ("kn1_sections", ("SELECT", "INSERT", "DELETE")),
    PROPOSALS: ("kn1_proposals", ("SELECT", "INSERT", "UPDATE")),
}


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.task_evaluations') IS NULL
     OR pg_catalog.to_regclass('{_MEMORIES}') IS NULL THEN
    RAISE EXCEPTION 'kn1 prerequisite: apply ev1_0001 first';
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
    out += _as(
        OWNER_ROLE,
        _s(
            "knowledge sources",
            f"CREATE TABLE {SOURCES} (\n"
            "  id uuid PRIMARY KEY,\n"
            f"  tenant_id uuid NOT NULL REFERENCES {_TENANTS} (id),\n"
            "  title text NOT NULL CONSTRAINT ksources_title_check CHECK (pg_catalog.char_length(title) BETWEEN 1 AND 200),\n"
            "  filename text NOT NULL CONSTRAINT ksources_filename_check CHECK (pg_catalog.char_length(filename) BETWEEN 1 AND 200),\n"
            "  media_type text NOT NULL CONSTRAINT ksources_media_check CHECK (pg_catalog.char_length(media_type) BETWEEN 1 AND 120),\n"
            "  size_bytes integer NOT NULL CONSTRAINT ksources_size_check CHECK (size_bytes BETWEEN 0 AND 5000000),\n"
            "  sha256 text NOT NULL CONSTRAINT ksources_hash_check CHECK (sha256 ~ '^[0-9a-f]{64}$'),\n"
            "  status text NOT NULL CONSTRAINT ksources_status_check CHECK (status IN ('ready', 'failed', 'removed')),\n"
            "  error_code text CONSTRAINT ksources_error_check CHECK (error_code IS NULL OR error_code ~ '^[a-z][a-z0-9_]{0,63}$'),\n"
            "  extraction_status text NOT NULL DEFAULT 'none' CONSTRAINT ksources_extraction_check CHECK (extraction_status IN ('none', 'done', 'failed')),\n"
            "  extraction_code text CONSTRAINT ksources_extraction_code_check CHECK (extraction_code IS NULL OR extraction_code ~ '^[a-z][a-z0-9_]{0,63}$'),\n"
            "  version integer NOT NULL DEFAULT 1 CONSTRAINT ksources_version_check CHECK (version >= 1),\n"
            "  section_count integer NOT NULL DEFAULT 0 CONSTRAINT ksources_sections_check CHECK (section_count BETWEEN 0 AND 500),\n"
            "  created_by uuid NOT NULL,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  removed_at timestamptz,\n"
            "  CONSTRAINT ksources_removed_rule CHECK ((status = 'removed') = (removed_at IS NOT NULL)),\n"
            "  CONSTRAINT ksources_failed_rule CHECK ((status = 'failed') = (error_code IS NOT NULL)),\n"
            "  CONSTRAINT ksources_id_tenant_key UNIQUE (id, tenant_id)\n"
            ")",
        ),
        _s(
            "knowledge sources: one ready source per content hash",
            f"CREATE UNIQUE INDEX ksources_content_once ON {SOURCES} (tenant_id, sha256) WHERE status = 'ready'",
        ),
        _s(
            "knowledge sources: tenant index",
            f"CREATE INDEX ksources_tenant_idx ON {SOURCES} (tenant_id, created_at DESC)",
        ),
        *_protect(SOURCES),
        *_tenant_policies(SOURCES),
        *_grants(SOURCES, _SOURCE_INSERT, _SOURCE_UPDATE, delete=False),
        _s(
            "knowledge sources: privileges as intended (asserted)",
            _boundary_check(SOURCES, _SOURCE_INSERT, _SOURCE_UPDATE, delete=False, tag="kn1"),
        ),
        _s(
            "knowledge blobs (the original bytes)",
            f"CREATE TABLE {BLOBS} (\n"
            "  source_id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  content bytea NOT NULL CONSTRAINT kblobs_content_check CHECK (pg_catalog.octet_length(content) BETWEEN 1 AND 5000000),\n"
            "  CONSTRAINT kblobs_source_fk FOREIGN KEY (source_id, tenant_id) "
            f"REFERENCES {SOURCES} (id, tenant_id)\n"
            ")",
        ),
        *_protect(BLOBS),
        *_tenant_policies(BLOBS),
        *_grants(BLOBS, _BLOB_INSERT, _BLOB_UPDATE, delete=True),
        _s(
            "knowledge blobs: privileges as intended (asserted)",
            _boundary_check(BLOBS, _BLOB_INSERT, _BLOB_UPDATE, delete=True, tag="kn1"),
        ),
        _s(
            "knowledge sections (untrusted text, searchable)",
            f"CREATE TABLE {SECTIONS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  source_id uuid NOT NULL,\n"
            "  version integer NOT NULL CONSTRAINT ksections_version_check CHECK (version >= 1),\n"
            "  seq integer NOT NULL CONSTRAINT ksections_seq_check CHECK (seq BETWEEN 1 AND 500),\n"
            "  heading text CONSTRAINT ksections_heading_check CHECK (heading IS NULL OR pg_catalog.char_length(heading) <= 200),\n"
            "  text text NOT NULL CONSTRAINT ksections_text_check CHECK (pg_catalog.char_length(text) BETWEEN 1 AND 2000),\n"
            "  char_count integer NOT NULL CONSTRAINT ksections_count_check CHECK (char_count BETWEEN 1 AND 2000),\n"
            "  text_tsv tsvector GENERATED ALWAYS AS (pg_catalog.to_tsvector('simple', COALESCE(heading, '') || ' ' || text)) STORED,\n"
            "  CONSTRAINT ksections_order_key UNIQUE (source_id, seq),\n"
            "  CONSTRAINT ksections_source_fk FOREIGN KEY (source_id, tenant_id) "
            f"REFERENCES {SOURCES} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "knowledge sections: full text index",
            f"CREATE INDEX ksections_tsv_idx ON {SECTIONS} USING gin (text_tsv)",
        ),
        _s(
            "knowledge sections: tenant index",
            f"CREATE INDEX ksections_tenant_idx ON {SECTIONS} (tenant_id, source_id, seq)",
        ),
        *_protect(SECTIONS),
        *_tenant_policies(SECTIONS),
        *_grants(SECTIONS, _SECTION_INSERT, (), delete=True),
        _s(
            "knowledge sections: privileges as intended (asserted)",
            _boundary_check(SECTIONS, _SECTION_INSERT, (), delete=True, tag="kn1"),
        ),
        _s(
            "knowledge proposals (never facts)",
            f"CREATE TABLE {PROPOSALS} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  source_id uuid NOT NULL,\n"
            "  source_version integer NOT NULL CONSTRAINT kprops_version_check CHECK (source_version >= 1),\n"
            "  category text NOT NULL CONSTRAINT kprops_category_check CHECK (category IN ('business', 'customer', 'task')),\n"
            "  subject_ref text CONSTRAINT kprops_subject_check CHECK (subject_ref IS NULL OR subject_ref ~ '^[A-Za-z0-9._:@-]{1,128}$'),\n"
            "  fact_key text NOT NULL CONSTRAINT kprops_key_check CHECK (fact_key ~ '^[a-z][a-z0-9_.-]{0,99}$'),\n"
            "  content text NOT NULL CONSTRAINT kprops_content_check CHECK (pg_catalog.char_length(content) BETWEEN 1 AND 1000),\n"
            "  evidence jsonb NOT NULL CONSTRAINT kprops_evidence_check CHECK (pg_catalog.jsonb_typeof(evidence) = 'object' AND pg_catalog.octet_length(CAST(evidence AS text)) <= 2000),\n"
            "  confidence smallint NOT NULL CONSTRAINT kprops_confidence_check CHECK (confidence BETWEEN 0 AND 100),\n"
            "  extractor text NOT NULL CONSTRAINT kprops_extractor_check CHECK (extractor ~ '^[A-Za-z0-9._:-]{1,64}$'),\n"
            "  status text NOT NULL DEFAULT 'pending' CONSTRAINT kprops_status_check CHECK (status IN ('pending', 'approved', 'rejected', 'superseded')),\n"
            "  conflicts jsonb NOT NULL DEFAULT '[]' CONSTRAINT kprops_conflicts_check CHECK (pg_catalog.jsonb_typeof(conflicts) = 'array' AND pg_catalog.jsonb_array_length(conflicts) <= 20 AND pg_catalog.octet_length(CAST(conflicts AS text)) <= 10000),\n"
            "  memory_id uuid,\n"
            "  decided_by uuid,\n"
            "  decided_at timestamptz,\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT kprops_subject_rule CHECK ((category = 'business') = (subject_ref IS NULL)),\n"
            "  CONSTRAINT kprops_decided_rule CHECK ((status IN ('approved', 'rejected')) = (decided_by IS NOT NULL)),\n"
            "  CONSTRAINT kprops_memory_rule CHECK ((status = 'approved') = (memory_id IS NOT NULL)),\n"
            "  CONSTRAINT kprops_source_fk FOREIGN KEY (source_id, tenant_id) "
            f"REFERENCES {SOURCES} (id, tenant_id),\n"
            "  CONSTRAINT kprops_memory_fk FOREIGN KEY (memory_id, tenant_id) "
            f"REFERENCES {_MEMORIES} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "knowledge proposals: source index",
            f"CREATE INDEX kprops_source_idx ON {PROPOSALS} (tenant_id, source_id, status)",
        ),
        *_protect(PROPOSALS),
        *_tenant_policies(PROPOSALS),
        *_grants(PROPOSALS, _PROPOSAL_INSERT, _PROPOSAL_UPDATE, delete=False),
        _s(
            "knowledge proposals: privileges as intended (asserted)",
            _boundary_check(PROPOSALS, _PROPOSAL_INSERT, _PROPOSAL_UPDATE, delete=False, tag="kn1"),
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
    """Refuses while any knowledge exists. Dependents first."""
    return _as(
        OWNER_ROLE,
        *_no_data(PROPOSALS, SECTIONS, BLOBS, SOURCES),
        _s("drop proposals", f"DROP TABLE {PROPOSALS}"),
        _s("drop sections", f"DROP TABLE {SECTIONS}"),
        _s("drop blobs", f"DROP TABLE {BLOBS}"),
        _s("drop sources", f"DROP TABLE {SOURCES}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
