"""Staff read plans, and a suspension made by hand stays (S8-T01).

SQL in ``app.admin.contract_sql``.

Revision ID: pl2_0001
Revises: ev2_0001
Create Date: 2027-01-01
"""

from collections.abc import Sequence

from alembic import op
from app.admin.contract_sql import (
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
