"""Drop the unused historical-episode table and its event link

Nothing wrote either: the episodes were seven built-in examples that the
seed route could copy in, and no code set an event's episode.

Revision ID: d7e8f9a0b1c2
Revises: c6d7e8f9a0b1
Create Date: 2026-12-15
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "d7e8f9a0b1c2"
down_revision = "c6d7e8f9a0b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "events_historical_episode_id_fkey", "events", type_="foreignkey"
    )
    op.drop_column("events", "historical_episode_id")
    op.drop_index("ix_historical_episodes_name", table_name="historical_episodes")
    op.drop_index(
        "ix_historical_episodes_episode_type", table_name="historical_episodes"
    )
    op.drop_table("historical_episodes")


def downgrade() -> None:
    op.create_table(
        "historical_episodes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("episode_type", sa.String(), nullable=False),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("affected_sectors", postgresql.ARRAY(sa.String()), nullable=True),
        sa.Column("affected_themes", postgresql.ARRAY(sa.String()), nullable=True),
        sa.Column("dominant_channel", sa.String(), nullable=True),
        sa.Column("notes", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_historical_episodes_episode_type", "historical_episodes", ["episode_type"]
    )
    op.create_index("ix_historical_episodes_name", "historical_episodes", ["name"])
    op.add_column(
        "events",
        sa.Column(
            "historical_episode_id", postgresql.UUID(as_uuid=True), nullable=True
        ),
    )
    op.create_foreign_key(
        "events_historical_episode_id_fkey",
        "events",
        "historical_episodes",
        ["historical_episode_id"],
        ["id"],
    )
