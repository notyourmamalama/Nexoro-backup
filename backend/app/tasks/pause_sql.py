# ruff: noqa: S608, E501 - interpolations are module constants; long lines are SQL text
"""Migration ``tk1_0001``: a person pauses an agent and uses its computer (S7-T06, S7-T07).
Reviewed offline only; NOT applied.

``tasks.status`` gains ``paused`` (``available_at`` then says until when), and the append-only task
history gains the events that say who paused, resumed, took control, did what and gave it back. No
table, privilege or policy changes."""

from typing import Final

from app.admin.plan_sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.tasks.approval_sql import _APPROVAL_EVENT_TYPES, _types
from app.tasks.approval_sql import _NEW_STATUSES as _OLD_STATUSES
from app.tasks.sql import EVENTS, TASKS

REVISION: Final = "tk1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

EVENT_TYPES: Final = (
    "task.paused",
    "task.resumed",
    "control.taken",
    "control.action",
    "control.returned",
)
_NEEDS_AGENT = "'queued', 'running', 'retrying', 'awaiting_approval'"


def _checks(statuses: str, needs_agent: str, events: tuple[str, ...]) -> list[Statement]:
    """Replace the three CHECKs that name statuses and event types."""
    return [
        statement
        for table, name, rule in (
            (TASKS, "tasks_status_check", f"status IN ({statuses})"),
            (TASKS, "tasks_agent_rule", f"status NOT IN ({needs_agent}) OR agent_id IS NOT NULL"),
            (EVENTS, "task_events_type_check", f"type IN ({_types(events)})"),
        )
        for statement in (
            _s(f"drop {name}", f"ALTER TABLE {table} DROP CONSTRAINT {name}"),
            _s(f"new {name}", f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({rule})"),
        )
    ]


def upgrade_statements() -> list[Statement]:
    return _as(
        OWNER_ROLE,
        _s(
            "check prerequisites",
            "DO $do$\nBEGIN\n"
            f"  IF pg_catalog.to_regclass('{TASKS}') IS NULL OR pg_catalog.to_regclass('{EVENTS}') IS NULL THEN\n"
            "    RAISE EXCEPTION 'tk1 prerequisite: apply the task tables first';\n  END IF;\nEND\n$do$",
        ),
        *_checks(
            f"{_OLD_STATUSES}, 'paused'",
            f"{_NEEDS_AGENT}, 'paused'",
            (*_APPROVAL_EVENT_TYPES, *EVENT_TYPES),
        ),
    )


def downgrade_statements() -> list[Statement]:
    """Refuses while a paused task or one of these events exists. Forced RLS hides rows from the
    owner, so it is lifted for the look only and restored in the same transaction."""
    return _as(
        OWNER_ROLE,
        *(
            _s(f"look at {t} without forced RLS", f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY")
            for t in (TASKS, EVENTS)
        ),
        _s(
            "refuse to drop the history of pauses",
            "DO $do$\nBEGIN\n"
            f"  IF EXISTS (SELECT 1 FROM {TASKS} WHERE status = 'paused')\n"
            f"     OR EXISTS (SELECT 1 FROM {EVENTS} WHERE type IN ({', '.join(repr(t) for t in EVENT_TYPES)})) THEN\n"
            "    RAISE EXCEPTION 'tk1 rollback refused: paused tasks or their events exist';\n  END IF;\nEND\n$do$",
        ),
        *_checks(_OLD_STATUSES, _NEEDS_AGENT, _APPROVAL_EVENT_TYPES),
        *(
            _s(f"{t}: force RLS again", f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
            for t in (TASKS, EVENTS)
        ),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
