"""add ICE to invoices

Revision ID: 20261231_0002
Revises: 20260314_0001
Create Date: 2026-12-31 18:22:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261231_0002"
down_revision: Union[str, Sequence[str], None] = "20260314_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("invoices", sa.Column("ice", sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column("invoices", "ice")
