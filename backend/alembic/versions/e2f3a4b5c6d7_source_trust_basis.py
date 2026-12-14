"""Record what Prophet's own trust in a source rests on

Revision ID: e2f3a4b5c6d7
Revises: d1e2f3a4b5c6
Create Date: 2026-12-14
"""

import sqlalchemy as sa
from alembic import op

revision = "e2f3a4b5c6d7"
down_revision = "d1e2f3a4b5c6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sources", sa.Column("trust_basis", sa.String(), nullable=True))
    op.add_column(
        "sources", sa.Column("trust_basis_note", sa.String(), nullable=True)
    )
    # Earlier decisions did not record their basis. Reconstruct it from what
    # each rule leaves behind: an outcome review writes "Outcome history" to
    # the source profile; the document review trusts official sites and
    # filings by type; anything else came from the document review.
    op.execute(
        """
        UPDATE sources s SET trust_basis = CASE
            WHEN EXISTS (
                SELECT 1 FROM source_profiles p
                WHERE p.source_id = s.id AND p.notes LIKE 'Outcome history:%'
            ) THEN 'outcome_record'
            WHEN s.source_type IN ('official', 'filing') THEN 'official_source'
            ELSE 'document_review'
        END
        WHERE s.trust_origin = 'learned' AND s.is_trusted
        """
    )


def downgrade() -> None:
    op.drop_column("sources", "trust_basis_note")
    op.drop_column("sources", "trust_basis")
