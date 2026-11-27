"""Task tool scope (PIB-1): the exact tools a task may use. SQL in ``app.tasks.scope_sql``.

Revision ID: tsk2_0001
Revises: cn2_0001
Create Date: 2026-11-17
"""

from collections.abc import Sequence

from alembic import op
from app.tasks.scope_sql import DOWN_REVISION, REVISION, downgrade_statements, upgrade_statements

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
