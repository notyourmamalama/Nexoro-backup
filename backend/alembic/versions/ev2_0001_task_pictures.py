"""Pictures and actions of an agent, kept for review (S7-T05).

SQL in ``app.tasks.evidence_sql``.

Revision ID: ev2_0001
Revises: tk1_0001
Create Date: 2027-01-01
"""

from collections.abc import Sequence

from alembic import op
from app.tasks.evidence_sql import (
    DOWN_REVISION,
    REVISION,
    downgrade_statements,
    upgrade_statements,
)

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
