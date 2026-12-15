"""Link an implication to the document and statement that triggered it

Revision ID: a4b5c6d7e8f9
Revises: f3a4b5c6d7e8
Create Date: 2026-12-15
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a4b5c6d7e8f9"
down_revision = "f3a4b5c6d7e8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "implications",
        sa.Column("trigger_evidence_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "implications", sa.Column("trigger_statement", sa.String(), nullable=True)
    )
    op.create_foreign_key(
        "fk_implications_trigger_evidence_id",
        "implications",
        "raw_evidence",
        ["trigger_evidence_id"],
        ["id"],
    )
    op.create_index(
        "ix_implications_trigger_evidence_id",
        "implications",
        ["trigger_evidence_id"],
    )
    op.add_column(
        "priced_in_assessments", sa.Column("ticker", sa.String(), nullable=True)
    )
    op.add_column(
        "priced_in_assessments",
        sa.Column("measurement", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("priced_in_assessments", "measurement")
    op.drop_column("priced_in_assessments", "ticker")
    op.drop_index("ix_implications_trigger_evidence_id", table_name="implications")
    op.drop_constraint(
        "fk_implications_trigger_evidence_id", "implications", type_="foreignkey"
    )
    op.drop_column("implications", "trigger_statement")
    op.drop_column("implications", "trigger_evidence_id")
