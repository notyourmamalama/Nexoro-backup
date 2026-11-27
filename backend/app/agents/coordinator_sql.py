# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``co1_0001``: the coordinator designation of an agent. Reviewed offline only; NOT applied.

``agents.coordinator`` (boolean, default false) marks an agent as a coordinator (a Lead): the only
kind of agent that may receive orchestration and delegation tools, and the only target of a
coordinated (team) task. Every existing agent stays an ordinary specialist. A tenant may designate
several coordinators (several teams). ``nexoro_app`` may set the column on INSERT and UPDATE like the
other editable columns; row-level security is unchanged, so a designation can never cross a tenant.
The upgrade re-asserts the complete privilege lists, so drift in either direction fails it.

The downgrade drops the column and refuses while any agent is a coordinator, because dropping it would
silently demote them."""

from typing import Final

from app.agents.sql import INSERT_COLUMNS as AGENT_INSERT
from app.agents.sql import TABLE
from app.agents.sql import UPDATE_COLUMNS as AGENT_UPDATE
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.skills.sql import _boundary_check
from app.usage.budget_sql import REVISION as PREVIOUS_REVISION

REVISION: Final = "co1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION
INSERT_COLUMNS: Final = (*AGENT_INSERT, "coordinator")
UPDATE_COLUMNS: Final = (*AGENT_UPDATE, "coordinator")

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regclass('{TABLE}') IS NULL
     OR pg_catalog.to_regclass('nexoro.token_budgets') IS NULL THEN
    RAISE EXCEPTION 'co1 prerequisite: apply bg1_0001 first';
  END IF;
END
$do$"""

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {TABLE} WHERE coordinator) THEN
    RAISE EXCEPTION 'co1 downgrade refused: coordinator agents exist';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    return [
        _s("check prerequisites", _PREREQUISITES),
        *_as(
            OWNER_ROLE,
            _s(
                "agents: the coordinator designation (existing agents are specialists)",
                f"ALTER TABLE {TABLE} ADD COLUMN coordinator boolean NOT NULL DEFAULT false",
            ),
            _s(
                "agents: the designation can be set at creation",
                f"GRANT INSERT (coordinator) ON TABLE {TABLE} TO {APP_ROLE}",
            ),
            _s(
                "agents: the designation can be changed",
                f"GRANT UPDATE (coordinator) ON TABLE {TABLE} TO {APP_ROLE}",
            ),
            _s(
                "agents: privileges as intended (asserted)",
                _boundary_check(TABLE, INSERT_COLUMNS, UPDATE_COLUMNS, delete=False, tag="co1"),
            ),
        ),
    ]


def downgrade_statements() -> list[Statement]:
    return _as(
        OWNER_ROLE,
        # forced RLS would hide every row from the owner, so the check lifts FORCE for the check only
        _s("look without forced RLS", f"ALTER TABLE {TABLE} NO FORCE ROW LEVEL SECURITY"),
        _s("refuse while a coordinator exists", _DOWNGRADE_GUARD),
        _s("forced RLS again", f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY"),
        _s("agents: drop the designation", f"ALTER TABLE {TABLE} DROP COLUMN coordinator"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
