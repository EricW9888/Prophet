"""Record the currency of each revenue driver: the filer's reporting currency."""

import sqlalchemy as sa

from alembic import op

revision = "d8e2f4a6b1c3"
down_revision = "c7a1e9d3b5f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Every driver recorded so far was read from US-dollar facts only.
    op.add_column(
        "business_drivers",
        sa.Column("currency", sa.String(3), nullable=False, server_default="USD"),
    )


def downgrade() -> None:
    op.drop_column("business_drivers", "currency")
