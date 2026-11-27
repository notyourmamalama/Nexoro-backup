# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``tsk2_0001``: the declared tool scope of a task (SECURITY_PLAN PIB-1). Reviewed
offline only; NOT applied.

One column, ``tasks.tool_scope text[]``: the exact tool ids the task may use. It defaults to the
empty array, and empty means NO tool (deny by default), so existing rows lose nothing they had: they
never could run tools before this control existed. It is insertable (a task declares its scope when
created) and, like the rest of a task's definition, has NO update grant: a scope can neither be
widened nor edited after creation. The CHECKs bound the size and allow only the characters of an
exact tool id, so a wildcard or free text cannot be stored.

The upgrade re-asserts the complete ``nexoro_app`` privileges on ``tasks`` (the old list plus the
new column), the same boundary check ``tsk1_0001`` made, so a drift in either direction fails the
migration.
"""

from typing import Final

from app.connectors.grants_sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.skills.sql import _boundary_check
from app.tasks.sql import _TASK_INSERT, _TASK_UPDATE, TASKS

REVISION: Final = "tsk2_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

_INSERT: Final = (*_TASK_INSERT, "tool_scope")

_PREREQUISITES = f"""DO $do$
BEGIN
  IF pg_catalog.to_regclass('{TASKS}') IS NULL THEN
    RAISE EXCEPTION 'tsk2 prerequisite: apply tsk1_0001 first';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    return [
        _s("check prerequisites", _PREREQUISITES),
        *_as(
            OWNER_ROLE,
            _s(
                "tasks: declared tool scope",
                f"ALTER TABLE {TASKS} ADD COLUMN tool_scope text[] NOT NULL DEFAULT '{{}}' "
                "CONSTRAINT tasks_tool_scope_size_check CHECK (pg_catalog.cardinality(tool_scope) <= 20) "
                "CONSTRAINT tasks_tool_scope_chars_check "
                "CHECK (pg_catalog.array_to_string(tool_scope, ',') ~ '^[a-z0-9_.,-]*$')",
            ),
            _s(
                "tasks: the scope is set at creation",
                f"GRANT INSERT (tool_scope) ON TABLE {TASKS} TO {APP_ROLE}",
            ),
            _s(
                "tasks: privileges as intended (asserted)",
                _boundary_check(TASKS, _INSERT, _TASK_UPDATE, delete=False, tag="tsk2"),
            ),
        ),
    ]


def downgrade_statements() -> list[Statement]:
    """Refuses while any task declares a scope (dropping it would silently widen nothing but would
    erase what the tasks were allowed). Forced RLS would hide the rows from the owner, so it is
    lifted for the check only and restored in the same transaction."""
    return _as(
        OWNER_ROLE,
        _s("look at tasks without forced RLS", f"ALTER TABLE {TASKS} NO FORCE ROW LEVEL SECURITY"),
        _s(
            "refuse to drop declared scopes",
            "DO $do$\nBEGIN\n"
            f"  IF EXISTS (SELECT 1 FROM {TASKS} WHERE pg_catalog.cardinality(tool_scope) > 0) THEN\n"
            "    RAISE EXCEPTION 'tsk2 rollback refused: task tool scopes exist';\n  END IF;\nEND\n$do$",
        ),
        _s("tasks: drop the declared tool scope", f"ALTER TABLE {TASKS} DROP COLUMN tool_scope"),
        _s("tasks: force RLS again", f"ALTER TABLE {TASKS} FORCE ROW LEVEL SECURITY"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
