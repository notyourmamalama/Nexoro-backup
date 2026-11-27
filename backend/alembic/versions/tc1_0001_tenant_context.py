"""Tenant context (DECISIONS S3b): ``verified_tenant_claims``, ``confirm_tenant_member``,
``current_tenant_id`` and the tenant-kind policies. SQL in ``app.db.tenant_sql``.

Revision ID: tc1_0001
Revises: ds1_0001
Create Date: 2026-11-16
"""

from collections.abc import Sequence

from alembic import op
from app.db.tenant_sql import DOWN_REVISION, REVISION, downgrade_statements, upgrade_statements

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
