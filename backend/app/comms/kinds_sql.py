# ruff: noqa: E501, S608 - every interpolation is a module constant, never input
"""Migration ``ck1_0001``: a channel may be a chat workspace or a phone number, not only an email inbox.

Only the ``kind`` check on ``channels`` changes: no table, column, grant or policy. Reviewed offline only."""

from typing import Final

from app.comms.draft_audit_sql import REVISION as PREVIOUS_REVISION
from app.comms.sql import CHANNELS
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import OWNER_ROLE
from app.db.principal_sql import _as, _s

REVISION: Final = "ck1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {CHANNELS} WHERE kind <> 'email') THEN
    RAISE EXCEPTION 'ck1 downgrade refused: non-email channels exist';
  END IF;
END
$do$"""


def _kinds(label: str, kinds: str) -> Statement:
    return _s(
        label,
        f"ALTER TABLE {CHANNELS} DROP CONSTRAINT channels_kind_check, "
        f"ADD CONSTRAINT channels_kind_check CHECK (kind IN ({kinds}))",
    )


def upgrade_statements() -> list[Statement]:
    return _as(OWNER_ROLE, _kinds("channels: email, chat or phone", "'email', 'chat', 'phone'"))


def downgrade_statements() -> list[Statement]:
    """Refuses while any chat or phone channel exists."""
    return _as(
        OWNER_ROLE,
        _s(
            "look at channels without forced RLS",
            f"ALTER TABLE {CHANNELS} NO FORCE ROW LEVEL SECURITY",
        ),
        _s("refuse while non-email channels exist", _DOWNGRADE_GUARD),
        _kinds("channels: email only", "'email'"),
        _s("force RLS again", f"ALTER TABLE {CHANNELS} FORCE ROW LEVEL SECURITY"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
