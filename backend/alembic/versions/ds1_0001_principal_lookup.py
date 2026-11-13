"""DS-1: secure principal lookup under row-level security.

Creates the identity tables (the minimal subset of Stage 1.3 the lookup needs: users, tenants and
memberships, DS-1b), the signing-key table and principal verifier in ``nexoro_sec``, the read-only
policies for ``nexoro_auth_definer`` and the three fixed-purpose lookup functions in
``nexoro_auth``. The SQL lives in ``app.db.principal_sql`` so it can be reviewed and tested offline.

Prerequisite: the amended bootstrap (role ``nexoro_auth_definer``, schema ``nexoro_auth``, and its
USAGE on ``nexoro`` and ``nexoro_sec``). The first statement checks it and fails closed.

Rollback refuses to run while any identity table or signing key holds data.

Revision ID: ds1_0001
Revises:
Create Date: 2026-11-13
"""

from collections.abc import Sequence

from alembic import op
from app.db.principal_sql import REVISION, downgrade_statements, upgrade_statements

# revision identifiers, used by Alembic.
revision: str = REVISION
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for statement in upgrade_statements():
        op.execute(statement.sql)


def downgrade() -> None:
    for statement in downgrade_statements():
        op.execute(statement.sql)
