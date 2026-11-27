# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``av2_0001``: a one-off, idempotent backfill of version 1 for agents that existed before
``av1_0001``. Reviewed offline only; NOT applied.

Why a follow-up and not an edit of ``av1_0001``: that revision is a reviewed unit that may already
have been applied somewhere, and an applied revision must never change. The schema stays as it is;
this revision only writes rows.

What it does, per agent (the owner sees rows only with FORCE lifted, so FORCE is lifted for the
statement and restored in the same transaction, like the other data checks):

- no version at all and non-blank instructions: version 1 is created from ``agents.instructions``
  (verbatim, never changed) and published. ``enabled`` is not touched, so a disabled agent stays
  disabled. The rows are attributed to the nil UUID, which marks them as written by this backfill.
- it already has any version (published history, or drafts only): NOTHING is written. Existing
  history is preserved and a draft is never published on someone's behalf. Agents that have versions
  but no publication are counted as ``drafts_unpublished``.
- blank instructions and no version: nothing is invented and nothing is published. The agent stays
  as it is and is identifiable as "no version at all" (counted as ``blank_unresolved``).

Safe to run again: the insert only considers agents without any version, so a second run finds
nothing. The migration ends by asserting that no agent with usable instructions is left without a
version and reports counts only (no tenant ids, names or text) as a NOTICE.

``agents.instructions`` is kept: it is the editable draft. Task execution already reads the pinned
version, never that column, and nothing here lets it override a published version.
"""

from typing import Final

from app.agents.version_sql import PUBLICATIONS, VERSIONS
from app.agents.version_sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import OWNER_ROLE, SCHEMA_APP
from app.db.principal_sql import _as, _s

REVISION: Final = "av2_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

AGENTS: Final = f"{SCHEMA_APP}.agents"
BACKFILL_ACTOR: Final = "00000000-0000-0000-0000-000000000000"  # the nil UUID: "the backfill"

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regclass('{VERSIONS}') IS NULL
     OR pg_catalog.to_regclass('{PUBLICATIONS}') IS NULL THEN
    RAISE EXCEPTION 'av2 prerequisite: apply av1_0001 first';
  END IF;
END
$do$"""

_NO_VERSION = f"NOT EXISTS (SELECT 1 FROM {VERSIONS} AS v WHERE v.agent_id = a.id AND v.tenant_id = a.tenant_id)"

_BACKFILL_VERSIONS = f"""INSERT INTO {VERSIONS} (agent_id, tenant_id, version, instructions, created_by)
SELECT a.id, a.tenant_id, 1, a.instructions, '{BACKFILL_ACTOR}' FROM {AGENTS} AS a
WHERE pg_catalog.btrim(a.instructions) <> '' AND {_NO_VERSION}
ON CONFLICT DO NOTHING"""

# only the versions THIS backfill wrote, and only while they are not published yet
_BACKFILL_PUBLICATIONS = f"""INSERT INTO {PUBLICATIONS} (tenant_id, agent_id, version, published_by)
SELECT v.tenant_id, v.agent_id, 1, '{BACKFILL_ACTOR}' FROM {VERSIONS} AS v
WHERE v.version = 1 AND v.created_by = '{BACKFILL_ACTOR}'
AND NOT EXISTS (SELECT 1 FROM {PUBLICATIONS} AS p WHERE p.agent_id = v.agent_id AND p.tenant_id = v.tenant_id)"""

_VERIFY = f"""DO $do$
DECLARE
  backfilled bigint;
  drafts bigint;
  blank bigint;
  remaining bigint;
BEGIN
  SELECT pg_catalog.count(*) INTO backfilled FROM {VERSIONS}
    WHERE version = 1 AND created_by = '{BACKFILL_ACTOR}';
  SELECT pg_catalog.count(*) INTO drafts FROM {AGENTS} AS a
    WHERE NOT {_NO_VERSION}
      AND NOT EXISTS (SELECT 1 FROM {PUBLICATIONS} AS p WHERE p.agent_id = a.id AND p.tenant_id = a.tenant_id);
  SELECT pg_catalog.count(*) INTO blank FROM {AGENTS} AS a
    WHERE {_NO_VERSION} AND pg_catalog.btrim(a.instructions) = '';
  SELECT pg_catalog.count(*) INTO remaining FROM {AGENTS} AS a
    WHERE {_NO_VERSION} AND pg_catalog.btrim(a.instructions) <> '';
  IF remaining > 0 THEN
    RAISE EXCEPTION 'av2 invariant: agents with usable instructions are still without a version';
  END IF;
  RAISE NOTICE USING MESSAGE = 'av2 backfill: backfilled=' || backfilled::text
    || ', drafts_unpublished=' || drafts::text || ', blank_unresolved=' || blank::text;
END
$do$"""

_TABLES = (AGENTS, VERSIONS, PUBLICATIONS)


def upgrade_statements() -> list[Statement]:
    return [
        _s("check prerequisites", _PREREQUISITES),
        *_as(
            OWNER_ROLE,
            *(
                _s(
                    f"look at {t} without forced RLS",
                    f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY",
                )
                for t in _TABLES
            ),
            _s("backfill version 1 of agents that have no version", _BACKFILL_VERSIONS),
            _s("publish the versions this backfill wrote", _BACKFILL_PUBLICATIONS),
            _s("verify the backfill and report counts (asserted)", _VERIFY),
            *(
                _s(f"{t}: force RLS again", f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
                for t in _TABLES
            ),
        ),
    ]


def downgrade_statements() -> list[Statement]:
    """Nothing to undo: the backfilled versions are ordinary immutable history. ``av1_0001``'s
    rollback refuses while any version exists, which is the protection."""
    return [_s("no schema change to undo", "SELECT 1")]


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
