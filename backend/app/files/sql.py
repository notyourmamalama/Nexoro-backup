# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``fl1_0001``: ``files`` (uploaded and generated) and ``file_extractions``.
Reviewed offline only.

One record type serves both directions (``inbound`` uploads and ``generated`` artifacts), so there is
ONE authorization model: a file is visible to the tenant that owns it, through the same forced RLS as
every tenant table. The original bytes live outside the database under a server-generated key
(``storage_key``) that never contains a user-supplied name.

- ``files`` rows are created once; only ``message_id`` (set when the message is sent), ``status``,
  ``error_code`` and ``updated_at`` change afterwards. The original (checksum, size, key, name) can
  never be updated by the application role.
- ``file_extractions`` holds the text extracted from an original, page by page, kept apart from it, so
  extraction can be repeated without touching the original.
- Same isolation as every tenant table: forced RLS, policies for ``nexoro_app`` on the signed tenant
  context, exact column grants, tenant-composite foreign keys. No DELETE for ``nexoro_app``; deleting a
  conversation removes its files through ``ON DELETE CASCADE``.
"""

from typing import Final

from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP, SCHEMA_SEC, SEC_OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.db.tenant_sql import CURRENT_TENANT, acl_check
from app.memory.sql import CONVERSATIONS, MESSAGES
from app.skills.sql import _boundary_check, _grants, _no_data, _policy, _protect
from app.tasks.sql import TASKS
from app.usage.platform_sql import REVISION as PREVIOUS_REVISION

REVISION: Final = "fl1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

FILES: Final = f"{SCHEMA_APP}.files"
EXTRACTIONS: Final = f"{SCHEMA_APP}.file_extractions"

STATUSES: Final = (
    "uploaded", "validating", "processing", "ready", "partial", "failed", "unsupported", "removed",
)  # fmt: skip
FILE_INSERT: Final = (
    "id", "tenant_id", "conversation_id", "task_id", "created_by", "direction", "original_filename",
    "storage_key", "mime_type", "size_bytes", "sha256", "status",
)  # fmt: skip
FILE_UPDATE: Final = ("message_id", "status", "error_code", "request_key", "updated_at")
EXTRACTION_INSERT: Final = (
    "file_id", "tenant_id", "status", "page_count", "char_count", "pages", "metadata", "error_code",
    "extractor",
)  # fmt: skip
EXTRACTION_UPDATE: Final = (
    "status", "page_count", "char_count", "pages", "metadata", "error_code", "extractor", "updated_at",
)  # fmt: skip
POLICIES: Final = {
    FILES: ("fl1_files", ("SELECT", "INSERT", "UPDATE")),
    EXTRACTIONS: ("fl1_extractions", ("SELECT", "INSERT", "UPDATE")),
}
_STATUS_SQL = ", ".join(f"'{s}'" for s in STATUSES)

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('{CURRENT_TENANT}') IS NULL
     OR pg_catalog.to_regclass('{MESSAGES}') IS NULL
     OR pg_catalog.to_regclass('{TASKS}') IS NULL THEN
    RAISE EXCEPTION 'fl1 prerequisite: apply bg2_0001 first';
  END IF;
END
$do$"""


def policy_name(table: str, command: str) -> str:
    return f"{POLICIES[table][0]}_{command.lower()}"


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
            "files (uploaded and generated)",
            f"CREATE TABLE {FILES} (\n"
            "  id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  conversation_id uuid NOT NULL,\n"
            "  message_id uuid,\n"
            "  task_id uuid,\n"
            "  created_by uuid NOT NULL,\n"
            "  direction text NOT NULL CONSTRAINT files_direction_check CHECK (direction IN ('inbound', 'generated')),\n"
            "  original_filename text NOT NULL CONSTRAINT files_name_check CHECK (pg_catalog.length(original_filename) BETWEEN 1 AND 200),\n"
            "  storage_key text NOT NULL CONSTRAINT files_key_check CHECK (storage_key ~ '^[0-9a-f]{32}$'),\n"
            "  mime_type text NOT NULL CONSTRAINT files_mime_check CHECK (pg_catalog.length(mime_type) BETWEEN 1 AND 100),\n"
            "  size_bytes bigint NOT NULL CONSTRAINT files_size_check CHECK (size_bytes >= 0),\n"
            "  sha256 text NOT NULL CONSTRAINT files_sha_check CHECK (sha256 ~ '^[0-9a-f]{64}$'),\n"
            f"  status text NOT NULL CONSTRAINT files_status_check CHECK (status IN ({_STATUS_SQL})),\n"
            "  error_code text CONSTRAINT files_error_check CHECK (error_code IS NULL OR error_code ~ '^[a-z0-9_]{1,64}$'),\n"
            "  request_key text CONSTRAINT files_request_key_check CHECK (request_key IS NULL OR request_key ~ '^[A-Za-z0-9._:-]{1,128}$'),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT files_id_tenant_key UNIQUE (id, tenant_id),\n"
            "  CONSTRAINT files_storage_key_key UNIQUE (storage_key),\n"
            "  CONSTRAINT files_generated_task_rule CHECK (direction = 'inbound' OR task_id IS NOT NULL),\n"
            "  CONSTRAINT files_conversation_fk FOREIGN KEY (conversation_id, tenant_id) "
            f"REFERENCES {CONVERSATIONS} (id, tenant_id) ON DELETE CASCADE,\n"
            f"  CONSTRAINT files_message_fk FOREIGN KEY (message_id) REFERENCES {MESSAGES} (id),\n"
            "  CONSTRAINT files_task_fk FOREIGN KEY (task_id, tenant_id) "
            f"REFERENCES {TASKS} (id, tenant_id)\n"
            ")",
        ),
        _s(
            "files: by conversation",
            f"CREATE INDEX files_conversation_idx ON {FILES} (tenant_id, conversation_id, created_at)",
        ),
        _s(
            "files: request identity",
            f"CREATE INDEX files_request_key_idx ON {FILES} (tenant_id, conversation_id, request_key) WHERE request_key IS NOT NULL",
        ),
        _s(
            "files: work queue",
            f"CREATE INDEX files_pending_idx ON {FILES} (status, updated_at) WHERE status IN ('uploaded', 'validating', 'processing')",
        ),
        *_protect(FILES),
        *(_policy(FILES, policy_name(FILES, c), c) for c in POLICIES[FILES][1]),
        *_grants(FILES, FILE_INSERT, FILE_UPDATE, delete=False),
        _s(
            "files: privileges as intended (asserted)",
            _boundary_check(FILES, FILE_INSERT, FILE_UPDATE, delete=False, tag="fl1"),
        ),
        _s(
            "file extractions (text kept apart from the original)",
            f"CREATE TABLE {EXTRACTIONS} (\n"
            "  file_id uuid PRIMARY KEY,\n"
            "  tenant_id uuid NOT NULL,\n"
            "  status text NOT NULL CONSTRAINT file_extractions_status_check CHECK (status IN ('ready', 'partial', 'failed', 'unsupported')),\n"
            "  page_count integer NOT NULL DEFAULT 0 CONSTRAINT file_extractions_pages_check CHECK (page_count >= 0),\n"
            "  char_count integer NOT NULL DEFAULT 0 CONSTRAINT file_extractions_chars_check CHECK (char_count >= 0),\n"
            "  pages jsonb NOT NULL DEFAULT '[]' CONSTRAINT file_extractions_pages_type_check CHECK (pg_catalog.jsonb_typeof(pages) = 'array'),\n"
            "  metadata jsonb NOT NULL DEFAULT '{}' CONSTRAINT file_extractions_meta_check CHECK (pg_catalog.jsonb_typeof(metadata) = 'object'),\n"
            "  error_code text CONSTRAINT file_extractions_error_check CHECK (error_code IS NULL OR error_code ~ '^[a-z0-9_]{1,64}$'),\n"
            "  extractor text NOT NULL CONSTRAINT file_extractions_extractor_check CHECK (pg_catalog.length(extractor) BETWEEN 1 AND 64),\n"
            "  created_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  updated_at timestamptz NOT NULL DEFAULT pg_catalog.now(),\n"
            "  CONSTRAINT file_extractions_file_fk FOREIGN KEY (file_id, tenant_id) "
            f"REFERENCES {FILES} (id, tenant_id) ON DELETE CASCADE\n"
            ")",
        ),
        *_protect(EXTRACTIONS),
        *(_policy(EXTRACTIONS, policy_name(EXTRACTIONS, c), c) for c in POLICIES[EXTRACTIONS][1]),
        *_grants(EXTRACTIONS, EXTRACTION_INSERT, EXTRACTION_UPDATE, delete=False),
        _s(
            "file extractions: privileges as intended (asserted)",
            _boundary_check(
                EXTRACTIONS, EXTRACTION_INSERT, EXTRACTION_UPDATE, delete=False, tag="fl1"
            ),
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
    """Refuses while any file exists."""
    return _as(
        OWNER_ROLE,
        *_no_data(FILES, EXTRACTIONS),
        _s("drop extractions", f"DROP TABLE {EXTRACTIONS}"),
        _s("drop files", f"DROP TABLE {FILES}"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
