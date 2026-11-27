# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``tr1_0001``: the model tier of an agent version. Reviewed offline only; NOT applied.

``agent_versions.tier`` (``nano`` | ``worker`` | ``boss``) is part of the immutable version, so the
tier a task runs at is the tier of the version it was pinned to and can never change afterwards.
Existing versions (including the ones the ``av2`` backfill created) become ``worker``, the previous
behaviour. The column is insertable by ``nexoro_app`` and never updatable: the table stays INSERT
only. The upgrade re-asserts the complete privilege lists, so drift in either direction fails it.

The downgrade drops the column and refuses while any version holds a tier other than ``worker``,
because dropping it would silently turn those agents into something else."""

from typing import Final

from app.agents.version_sql import _VERSION_INSERT, VERSIONS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE, SCHEMA_APP
from app.db.principal_sql import _as, _s
from app.sandbox.sql import REVISION as PREVIOUS_REVISION
from app.skills.sql import _boundary_check

REVISION: Final = "tr1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION
TIERS: Final = ("nano", "worker", "boss")
INSERT_COLUMNS: Final = (*_VERSION_INSERT, "tier")

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regclass('{VERSIONS}') IS NULL
     OR pg_catalog.to_regclass('{SCHEMA_APP}.sandbox_executions') IS NULL THEN
    RAISE EXCEPTION 'tr1 prerequisite: apply sb1_0001 first';
  END IF;
END
$do$"""

_TIERS_SQL = ", ".join(f"'{t}'" for t in TIERS)

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {VERSIONS} WHERE tier <> 'worker') THEN
    RAISE EXCEPTION 'tr1 downgrade refused: agent versions with a non-worker tier exist';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    return [
        _s("check prerequisites", _PREREQUISITES),
        *_as(
            OWNER_ROLE,
            _s(
                "agent versions: the tier (existing versions are worker)",
                f"ALTER TABLE {VERSIONS} ADD COLUMN tier text NOT NULL DEFAULT 'worker' "
                f"CONSTRAINT agent_versions_tier_check CHECK (tier IN ({_TIERS_SQL}))",
            ),
            _s(
                "agent versions: the tier is set at creation only",
                f"GRANT INSERT (tier) ON TABLE {VERSIONS} TO {APP_ROLE}",
            ),
            _s(
                "agent versions: privileges as intended (asserted)",
                _boundary_check(VERSIONS, INSERT_COLUMNS, (), delete=False, tag="tr1"),
            ),
        ),
    ]


def downgrade_statements() -> list[Statement]:
    return _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        _s("look without forced RLS", f"ALTER TABLE {VERSIONS} NO FORCE ROW LEVEL SECURITY"),
        _s("refuse while a non-worker tier exists", _DOWNGRADE_GUARD),
        _s("forced RLS again", f"ALTER TABLE {VERSIONS} FORCE ROW LEVEL SECURITY"),
        _s("agent versions: drop the tier", f"ALTER TABLE {VERSIONS} DROP COLUMN tier"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
