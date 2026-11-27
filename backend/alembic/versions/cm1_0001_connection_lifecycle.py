"""Connection lifecycle: expiry, metadata and the audit trail.

SQL in ``app.connectors.lifecycle_sql``.

Revision ID: cm1_0001
Revises: rp1_0001
Create Date: 2026-11-21
"""

from collections.abc import Sequence

from alembic import op
from app.connectors.lifecycle_sql import (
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
