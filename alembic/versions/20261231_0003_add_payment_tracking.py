"""add invoice payment tracking

Revision ID: 20261231_0003
Revises: 20261231_0002
Create Date: 2026-12-31 18:34:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261231_0003"
down_revision: Union[str, Sequence[str], None] = "20261231_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "invoices",
        sa.Column("is_paid", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("invoices", sa.Column("paid_at", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("invoices", "paid_at")
    op.drop_column("invoices", "is_paid")
