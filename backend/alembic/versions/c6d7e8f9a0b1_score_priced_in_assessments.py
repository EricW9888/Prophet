"""Record how each priced-in assessment turned out

Revision ID: c6d7e8f9a0b1
Revises: b5c6d7e8f9a0
Create Date: 2026-12-15
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c6d7e8f9a0b1"
down_revision = "b5c6d7e8f9a0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "priced_in_assessments",
        sa.Column("outcome_status", sa.String(), nullable=True),
    )
    op.add_column(
        "priced_in_assessments",
        sa.Column("outcome_measurement", postgresql.JSONB(), nullable=True),
    )
    op.add_column(
        "priced_in_assessments",
        sa.Column("outcome_assessed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_priced_in_assessments_outcome_status",
        "priced_in_assessments",
        ["outcome_status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_priced_in_assessments_outcome_status", table_name="priced_in_assessments"
    )
    op.drop_column("priced_in_assessments", "outcome_assessed_at")
    op.drop_column("priced_in_assessments", "outcome_measurement")
    op.drop_column("priced_in_assessments", "outcome_status")
