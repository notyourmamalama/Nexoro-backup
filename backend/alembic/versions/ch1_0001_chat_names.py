"""The application may change the name of a chat (S9-T04).

SQL in ``app.memory.title_sql``.

Revision ID: ch1_0001
Revises: nt1_0001
Create Date: 2027-01-02
"""

from collections.abc import Sequence

from alembic import op
from app.memory.title_sql import (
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
