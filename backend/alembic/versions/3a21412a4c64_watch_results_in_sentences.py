"""Write stored watch results as sentences.

Revision ID: 3a21412a4c64
Revises: a74bc5b2d847
Create Date: 2026-12-08

Watch results used to be stored as log lines ("Deadline reached: <timestamp>",
"Price 362.56 hit threshold <= 380.0"). They are shown in alerts, so existing
rows get the same sentences new results use. Only these exact forms change.
"""

from alembic import op

revision = "3a21412a4c64"
down_revision = "a74bc5b2d847"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        UPDATE active_watchers
        SET trigger_detail = 'Reached its deadline before its condition was met.'
        WHERE trigger_detail LIKE 'Deadline reached: %'
        """)
    op.execute("""
        UPDATE active_watchers
        SET trigger_detail = 'Replaced by an identical watch that is still active.'
        WHERE trigger_detail LIKE 'Superseded by equivalent active watcher %'
        """)
    for operator, side in ((">=", "above"), ("<=", "below")):
        op.execute(f"""
            UPDATE active_watchers
            SET trigger_detail = format(
                'The price reached %s, at or {side} the %s threshold.',
                to_char(substring(trigger_detail from '^Price ([0-9.]+) ')::numeric,
                        'FM999,999,990.00'),
                to_char(substring(trigger_detail from ' ([0-9.]+)$')::numeric,
                        'FM999,999,990.00')
            )
            WHERE trigger_detail ~ '^Price [0-9.]+ hit threshold {operator} [0-9.]+$'
            """)


def downgrade() -> None:
    # The original timestamps and raw numbers are not kept; the sentences stay.
    pass
