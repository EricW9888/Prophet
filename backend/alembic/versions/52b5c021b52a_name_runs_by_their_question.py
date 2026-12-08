"""Name Prophet's act-now-or-wait paper runs by the question they test

Revision ID: 52b5c021b52a
Revises: d1f2a3b4c5e6
Create Date: 2026-12-07 23:00:00.000000

"""

from typing import Sequence, Union

from alembic import op

revision: str = "52b5c021b52a"
down_revision: Union[str, None] = "d1f2a3b4c5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD = "Operating loop: "
NEW = "Act now or wait: "


def _rename(old: str, new: str) -> None:
    # Only runs Prophet named itself carry the prefix; the ticker is kept.
    op.execute(f"""
        UPDATE shadow_experiments
        SET name = '{new}' || substr(name, {len(old) + 1})
        WHERE name LIKE '{old}%'
        """)


def upgrade() -> None:
    _rename(OLD, NEW)


def downgrade() -> None:
    _rename(NEW, OLD)
