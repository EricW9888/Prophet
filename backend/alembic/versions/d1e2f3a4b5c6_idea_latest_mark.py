"""Keep each idea's latest result against the index before it is due.

Revision ID: d1e2f3a4b5c6
Revises: c2b2754fd36b
Create Date: 2026-12-14

An idea is scored once, at its due date, which can be months away. Until then
its stored baseline already allows a result so far; keeping the latest one
shows how the idea is doing without changing how it is finally scored.
"""

import sqlalchemy as sa
from alembic import op

revision = "d1e2f3a4b5c6"
down_revision = "c2b2754fd36b"
branch_labels = None
depends_on = None

TABLE = "opportunity_candidate_observations"


def upgrade() -> None:
    op.add_column(
        TABLE, sa.Column("latest_mark_time", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        TABLE, sa.Column("latest_candidate_return_pct", sa.Float(), nullable=True)
    )
    op.add_column(
        TABLE, sa.Column("latest_benchmark_return_pct", sa.Float(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column(TABLE, "latest_benchmark_return_pct")
    op.drop_column(TABLE, "latest_candidate_return_pct")
    op.drop_column(TABLE, "latest_mark_time")
