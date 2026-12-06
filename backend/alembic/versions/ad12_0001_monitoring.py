"""Platform staff read a client's agents, queue, task traces, errors and usage (metadata only).

SQL in ``app.admin.monitor_sql``.

Revision ID: ad12_0001
Revises: ad11_0001
Create Date: 2026-12-06
"""

from collections.abc import Sequence

from alembic import op
from app.admin.monitor_sql import (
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
