"""Name research captures by their page's own title.

Captures from Prophet's web research were titled with the research run's name
(for example "Autonomous Discovery: <question>"), which then showed wherever the
capture was listed. Since public #497 each capture also records the page's own
title. This gives earlier captures that title, with HTML character references
decoded ("&amp;" read as "&"), as a browser shows it. The run's name stays in
metadata.search_title, so the downgrade restores it.

Revision ID: a1c3e5f7b9d2
Revises: d7e8f9a0b1c2
"""

import html
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a1c3e5f7b9d2"
down_revision: Union[str, None] = "d7e8f9a0b1c2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    _name_captures_by_page(op.get_bind())


def _name_captures_by_page(connection) -> None:
    rows = connection.execute(
        sa.text(
            """
            SELECT id, title, metadata_json
            FROM raw_evidence
            WHERE coalesce(btrim(metadata_json->>'page_title'), '') <> ''
            """
        )
    ).all()
    for row in rows:
        metadata = dict(row.metadata_json)
        page_title = html.unescape(str(metadata["page_title"])).strip()
        run_named = row.title == metadata.get("search_title")
        if page_title == metadata["page_title"] and not run_named:
            continue
        metadata["page_title"] = page_title
        connection.execute(
            sa.text(
                "UPDATE raw_evidence SET title = :title, "
                "metadata_json = CAST(:metadata AS jsonb) WHERE id = :id"
            ),
            {
                "id": row.id,
                "title": page_title if run_named else row.title,
                "metadata": json.dumps(metadata),
            },
        )


def downgrade() -> None:
    op.execute(
        """
        UPDATE raw_evidence
        SET title = metadata_json->>'search_title'
        WHERE metadata_json ? 'search_title'
          AND coalesce(btrim(metadata_json->>'page_title'), '') <> ''
          AND title = btrim(metadata_json->>'page_title')
        """
    )
