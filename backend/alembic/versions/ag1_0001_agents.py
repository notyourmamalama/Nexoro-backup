"""Agents: the tenant-scoped ``nexoro.agents`` table, isolated by row-level security on the signed
tenant context. The SQL lives in ``app.agents.sql`` for offline review.

Revision ID: ag1_0001
Revises: tc1_0001
Create Date: 2026-11-16
"""

from collections.abc import Sequence

from alembic import op
from app.agents.sql import DOWN_REVISION, REVISION, downgrade_statements, upgrade_statements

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
