"""Record which way a priced-in assessment expects the security to move

Revision ID: b5c6d7e8f9a0
Revises: a4b5c6d7e8f9
Create Date: 2026-12-15
"""

import sqlalchemy as sa
from alembic import op

revision = "b5c6d7e8f9a0"
down_revision = "a4b5c6d7e8f9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "priced_in_assessments",
        sa.Column("implied_direction", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("priced_in_assessments", "implied_direction")
