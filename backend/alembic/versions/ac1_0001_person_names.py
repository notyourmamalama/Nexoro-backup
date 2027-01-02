"""A person has a name, seen only inside their own workspaces (S10-T03).

SQL in ``app.admin.people_sql``.

Revision ID: ac1_0001
Revises: tm1_0001
Create Date: 2027-01-02
"""

from collections.abc import Sequence

from alembic import op
from app.admin.people_sql import (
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
