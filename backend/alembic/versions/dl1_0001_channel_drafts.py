"""The draft ledger: one provider draft per inbound event, written before the provider call.

SQL in ``app.comms.draft_sql``.

Revision ID: dl1_0001
Revises: fl1_0001
Create Date: 2026-11-29
"""

from collections.abc import Sequence

from alembic import op
from app.comms.draft_sql import DOWN_REVISION, REVISION, downgrade_statements, upgrade_statements

# revision identifiers, used by Alembic.
revision: str = REVISION
down_revision: str | Sequence[str] | None = DOWN_REVISION
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for statement in upgrade_statements():
        op.execute(statement.sql)


def downgrade() -> None:
    for statement in downgrade_statements():
        op.execute(statement.sql)
