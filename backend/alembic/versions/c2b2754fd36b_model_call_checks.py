"""Record what Prophet's own checks found in each model answer.

Revision ID: c2b2754fd36b
Revises: c5e8a1d2f3b4
Create Date: 2026-12-10

Whether a model answered says nothing about how much of the answer held up.
Checks already run on answers (a relationship's quote must appear in its
source, for example); this keeps their result with the call that answered, so
connections can be compared by quality as well as by speed.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c2b2754fd36b"
down_revision = "c5e8a1d2f3b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "model_calls",
        sa.Column("checks", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("model_calls", "checks")
