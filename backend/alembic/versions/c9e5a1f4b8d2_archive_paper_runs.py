"""Keep an archive marker on finished paper runs."""

import sqlalchemy as sa
from alembic import op

revision = "c9e5a1f4b8d2"
down_revision = "b8d4f0a2c3e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "shadow_experiments", sa.Column("archived_at", sa.DateTime(timezone=True))
    )


def downgrade() -> None:
    op.drop_column("shadow_experiments", "archived_at")
