"""Pause, resume and human control (S7-T06, S7-T07).

SQL in ``app.tasks.pause_sql``.

Revision ID: tk1_0001
Revises: pl1_0001
Create Date: 2026-12-31
"""

from collections.abc import Sequence

from alembic import op
from app.tasks.pause_sql import (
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
