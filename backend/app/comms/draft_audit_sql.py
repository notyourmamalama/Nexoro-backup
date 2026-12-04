# ruff: noqa: E501, S608 - every interpolation is a module constant, never input
"""Migration ``dl2_0001``: who confirmed a reconciled draft, and when (``channel_drafts``). Reviewed offline only.

Both columns are written ONLY by the owner's confirmation (``record_reconciled``); nothing reads them on the draft
path, so a database without this revision keeps creating drafts and only a confirmation fails. Rows reconciled
before it keep NULL: their actor was never recorded and is not invented."""

from typing import Final

from app.comms.draft_sql import DRAFT_INSERT, DRAFT_UPDATE, DRAFTS
from app.comms.draft_sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.skills.sql import _boundary_check

REVISION: Final = "dl2_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION
AUDIT_COLUMNS: Final = ("reconciled_by", "reconciled_at")

_DOWNGRADE_GUARD = f"""DO $do$
BEGIN
  IF EXISTS (SELECT 1 FROM {DRAFTS} WHERE reconciled_by IS NOT NULL) THEN
    RAISE EXCEPTION 'dl2 downgrade refused: recorded reconciliations exist';
  END IF;
END
$do$"""


def upgrade_statements() -> list[Statement]:
    return _as(
        OWNER_ROLE,
        _s(
            "draft ledger: who confirmed a reconciliation, and when (both or neither)",
            f"ALTER TABLE {DRAFTS} ADD COLUMN reconciled_by uuid, ADD COLUMN reconciled_at timestamptz, "
            "ADD CONSTRAINT draft_reconciled_rule CHECK ((reconciled_by IS NULL) = (reconciled_at IS NULL))",
        ),
        _s(
            "draft ledger: the application may write the two audit columns",
            f"GRANT UPDATE ({', '.join(AUDIT_COLUMNS)}) ON TABLE {DRAFTS} TO {APP_ROLE}",
        ),
        _s(
            "draft ledger: privileges as intended (asserted)",
            _boundary_check(
                DRAFTS, DRAFT_INSERT, (*DRAFT_UPDATE, *AUDIT_COLUMNS), delete=False, tag="dl2"
            ),
        ),
    )


def downgrade_statements() -> list[Statement]:
    """Refuses while any recorded reconciliation exists."""
    return _as(
        OWNER_ROLE,
        _s(
            "look at the ledger without forced RLS",
            f"ALTER TABLE {DRAFTS} NO FORCE ROW LEVEL SECURITY",
        ),
        _s("refuse while recorded reconciliations exist", _DOWNGRADE_GUARD),
        _s(
            "draft ledger: drop the audit columns",
            f"ALTER TABLE {DRAFTS} DROP CONSTRAINT draft_reconciled_rule, DROP COLUMN reconciled_by, DROP COLUMN reconciled_at",
        ),
        _s("force RLS again", f"ALTER TABLE {DRAFTS} FORCE ROW LEVEL SECURITY"),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
