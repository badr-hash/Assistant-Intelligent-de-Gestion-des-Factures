"""add extraction job tracking

Revision ID: 20261231_0004
Revises: 20261231_0003
Create Date: 2026-12-31 18:34:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261231_0004"
down_revision: Union[str, Sequence[str], None] = "20261231_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TYPE parsestatus ADD VALUE IF NOT EXISTS 'processing'")
    op.add_column("invoices", sa.Column("extraction_job_id", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_invoices_extraction_job_id",
        "invoices",
        ["extraction_job_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_invoices_extraction_job_id", table_name="invoices")
    op.drop_column("invoices", "extraction_job_id")
    # PostgreSQL enum labels cannot be removed safely; keep "processing" for downgrade compatibility.
