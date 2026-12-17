"""Classify disclosure-type claims as conditional and stop scoring them

Revision ID: b2d4f6a8c0e1
Revises: a1c3e5f7b9d2
Create Date: 2026-12-17
"""

import sqlalchemy as sa
from alembic import op

revision = "b2d4f6a8c0e1"
down_revision = "a1c3e5f7b9d2"
branch_labels = None
depends_on = None

# Kept in step with investos.models.knowledge.DISCLOSURE_CLAIM_TYPE by a test.
DISCLOSURE_CLAIM_TYPE = (
    r"^(risk_factors?|risk_factor_disclosure|risk_disclosure|risk_warning"
    r"|safe_harbor|[a-z_]*disclaimer)$"
)
NOT_TESTABLE = (
    "A conditional statement (a risk disclosure, hypothetical or disclaimer) names no "
    "outcome that later evidence can settle, so it is not scored."
)


# Pending records only: verdicts already given are left as they are.
CLOSE = sa.text(
    """
    UPDATE source_claim_records r SET
        assessment = 'indeterminate',
        assessment_time = now(),
        next_assessment_at = NULL,
        notes = :note,
        assessment_metadata = COALESCE(r.assessment_metadata, '{}'::jsonb)
            || jsonb_build_object('closed_by_revision', CAST(:revision AS text))
    FROM claims c
    WHERE c.id = r.claim_id
      AND r.assessment = 'pending'
      AND lower(btrim(c.claim_type)) ~ :pattern
    """
).bindparams(note=NOT_TESTABLE, revision=revision, pattern=DISCLOSURE_CLAIM_TYPE)

CLASSIFY = sa.text(
    """
    UPDATE claims SET claim_kind = 'conditional'
    WHERE lower(btrim(claim_type)) ~ :pattern
      AND claim_kind IS DISTINCT FROM 'conditional'
    """
).bindparams(pattern=DISCLOSURE_CLAIM_TYPE)

# The records reopen; the claims keep their conditional kind, since the kind
# each had before is not recorded.
REOPEN = sa.text(
    """
    UPDATE source_claim_records SET
        assessment = 'pending', assessment_time = NULL, notes = NULL,
        assessment_metadata = assessment_metadata - 'closed_by_revision'
    WHERE assessment_metadata->>'closed_by_revision' = :revision
    """
).bindparams(revision=revision)


def upgrade() -> None:
    op.execute(CLOSE)
    op.execute(CLASSIFY)


def downgrade() -> None:
    op.execute(REOPEN)
