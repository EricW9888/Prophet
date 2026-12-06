"""backfill SEC filing publication time

Filings captured through SEC's feeds had no publication time: 20,370 on
2026-12-06. Every statement in them that did not repeat its own date counted
as undated, so it left Needs attention and the briefing (an issuer's denial
among them). The SEC feed entry's own time (published, else updated) fills
only an empty publication time. Whether SEC's "updated" is the acceptance time
is not documented (unverified, 2026-12-06), but SEC refreshes its feeds every
ten minutes and disseminates within about two, so the entry time is within
minutes of publication: enough for "is this from the current week". The facts
and claims extracted from those filings inherit it, as new extractions do. Nothing that
already has a publication time changes. New filings take the acceptance time
from the filing index page at ingestion.

Revision ID: d1f2a3b4c5e6
Revises: c9e5a1f4b8d2
Create Date: 2026-12-06 23:00:00.000000

"""

from typing import Sequence, Union

from alembic import op


revision: str = "d1f2a3b4c5e6"
down_revision: Union[str, None] = "c9e5a1f4b8d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        r"""
        UPDATE raw_evidence
        SET public_time = (
                coalesce(
                    nullif(metadata_json->>'feed_published_date', ''),
                    metadata_json->>'feed_updated_date'
                )
            )::timestamptz,
            metadata_json = metadata_json
                || '{"publication_time_source": "sec_feed_entry"}'::jsonb
        WHERE source_item_type = 'filing'
          AND public_time IS NULL
          AND url LIKE 'https://www.sec.gov/Archives/edgar/%'
          AND coalesce(
                nullif(metadata_json->>'feed_published_date', ''),
                metadata_json->>'feed_updated_date'
              ) ~ '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}([+-]\d{2}:\d{2}|Z)$'
        """
    )
    for table in ("facts", "claims"):
        op.execute(
            f"""
            UPDATE {table} AS item
            SET public_time = evidence.public_time
            FROM source_items, raw_evidence AS evidence
            WHERE source_items.id = item.source_item_id
              AND evidence.id = source_items.raw_evidence_id
              AND item.public_time IS NULL
              AND evidence.public_time IS NOT NULL
              AND evidence.source_item_type = 'filing'
              AND evidence.metadata_json->>'publication_time_source'
                  = 'sec_feed_entry'
            """
        )


def downgrade() -> None:
    # A filled-in publication time is SEC's own record; nothing to undo.
    pass
