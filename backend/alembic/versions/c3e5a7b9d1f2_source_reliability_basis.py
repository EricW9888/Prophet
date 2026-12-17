"""Record what each source's reliability rests on, and rate checked claims by
the expected share of the next claims that hold up

Revision ID: c3e5a7b9d1f2
Revises: b2d4f6a8c0e1
Create Date: 2026-12-17
"""

import sqlalchemy as sa
from alembic import op

revision = "c3e5a7b9d1f2"
down_revision = "b2d4f6a8c0e1"
branch_labels = None
depends_on = None

# Each source's latest overall outcome record, with at least the two checked
# claims the outcome path needs (SourceService._apply_performance_to_trust_profiles).
# The label uses Laplace's rule, (correct + 1) / (claims + 2), with the
# thresholds of SourceService._performance_reliability_label; a test keeps the
# two in step.
FROM_OUTCOMES = sa.text(
    """
    WITH latest AS (
        SELECT DISTINCT ON (source_id) source_id, total_claims, accuracy_rate
        FROM source_performance_history
        WHERE domain IS NULL AND sector IS NULL AND regime IS NULL
        ORDER BY source_id, computed_at DESC
    ), rated AS (
        SELECT source_id, total_claims, accuracy_rate,
               (accuracy_rate * total_claims + 1) / (total_claims + 2) AS expected
        FROM latest WHERE total_claims >= 2
    )
    UPDATE source_trust_profiles t SET
        reliability_basis = 'outcomes',
        outcome_claims = rated.total_claims,
        outcome_accuracy = round(rated.accuracy_rate::numeric, 4),
        factual_reliability = CASE
            WHEN rated.expected >= 0.85 THEN 'very_high'
            WHEN rated.expected >= 0.7 THEN 'high'
            WHEN rated.expected >= 0.55 THEN 'medium'
            WHEN rated.expected >= 0.4 THEN 'low'
            ELSE 'very_low' END
    FROM rated WHERE rated.source_id = t.source_id
    """
)
# Every other rating was written by the model's review of the source's documents.
FROM_REVIEW = sa.text(
    "UPDATE source_trust_profiles SET reliability_basis = 'document_review' "
    "WHERE reliability_basis IS NULL"
)


def upgrade() -> None:
    op.add_column(
        "source_trust_profiles",
        sa.Column("reliability_basis", sa.String(), nullable=True),
    )
    op.add_column(
        "source_trust_profiles",
        sa.Column("outcome_claims", sa.Integer(), nullable=True),
    )
    op.add_column(
        "source_trust_profiles",
        sa.Column("outcome_accuracy", sa.Float(), nullable=True),
    )
    op.execute(FROM_OUTCOMES)
    op.execute(FROM_REVIEW)


def downgrade() -> None:
    op.drop_column("source_trust_profiles", "outcome_accuracy")
    op.drop_column("source_trust_profiles", "outcome_claims")
    op.drop_column("source_trust_profiles", "reliability_basis")
