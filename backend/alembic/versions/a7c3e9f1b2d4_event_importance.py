"""event_importance

Events get the same ranking inputs as facts (importance, directness, tier), so
the Feed can compare them (#482). Existing events keep NULL: nobody judged
them, and the Feed scores them as before.

Revision ID: a7c3e9f1b2d4
Revises: d8e2f4a6b1c3
Create Date: 2026-12-02 01:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a7c3e9f1b2d4"
down_revision: Union[str, None] = "d8e2f4a6b1c3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = ("importance", "directness", "tier")


def upgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("events")}
    for name in COLUMNS:
        if name not in existing:
            op.add_column("events", sa.Column(name, sa.String(), nullable=True))


def downgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("events")}
    for name in COLUMNS:
        if name in existing:
            op.drop_column("events", name)
