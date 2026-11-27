"""Agent identity attributes, communication channels and API-key connections.

SQL in ``app.comms.sql``.

Revision ID: ai1_0001
Revises: co1_0001
Create Date: 2026-11-20
"""

from collections.abc import Sequence

from alembic import op
from app.comms.sql import DOWN_REVISION, REVISION, downgrade_statements, upgrade_statements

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
