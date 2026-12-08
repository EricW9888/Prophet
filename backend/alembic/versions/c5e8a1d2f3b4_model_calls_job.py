"""Record which job each model call was for.

Revision ID: c5e8a1d2f3b4
Revises: 3a21412a4c64
Create Date: 2026-12-08

A model call's function name says what code asked; the job name says what work
it served, in the words Settings and Activity already use.
"""

import sqlalchemy as sa
from alembic import op

revision = "c5e8a1d2f3b4"
down_revision = "3a21412a4c64"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_calls", sa.Column("job", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("model_calls", "job")
