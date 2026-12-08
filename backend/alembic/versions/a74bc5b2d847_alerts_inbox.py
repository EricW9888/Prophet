"""Keep alerts readable inside Prophet: link each to its watch, track reading

Revision ID: a74bc5b2d847
Revises: 52b5c021b52a
Create Date: 2026-12-08 06:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a74bc5b2d847"
down_revision: Union[str, None] = "52b5c021b52a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "push_notification_events",
        sa.Column("watcher_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "push_notification_events",
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_push_notification_events_watcher",
        "push_notification_events",
        "active_watchers",
        ["watcher_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_push_notification_events_watcher_id",
        "push_notification_events",
        ["watcher_id"],
    )
    # Existing watch alerts carry their watch in the event key
    # ("watcher:<id>:<status>"); link the ones whose watch still exists.
    op.execute("""
        UPDATE push_notification_events AS e
        SET watcher_id = w.id
        FROM active_watchers AS w
        WHERE e.category = 'watcher_transition'
          AND e.event_key LIKE 'watcher:%'
          AND w.id::text = split_part(e.event_key, ':', 2)
        """)


def downgrade() -> None:
    op.drop_index(
        "ix_push_notification_events_watcher_id", table_name="push_notification_events"
    )
    op.drop_constraint(
        "fk_push_notification_events_watcher",
        "push_notification_events",
        type_="foreignkey",
    )
    op.drop_column("push_notification_events", "read_at")
    op.drop_column("push_notification_events", "watcher_id")
