"""Reopen claim verdicts whose only evidence came from the claim's own document

Revision ID: f3a4b5c6d7e8
Revises: e2f3a4b5c6d7
Create Date: 2026-12-14
"""

from alembic import op

revision = "f3a4b5c6d7e8"
down_revision = "e2f3a4b5c6d7"
branch_labels = None
depends_on = None

# Evidence from the claim's own document, whichever way the node records it:
# facts and claims by their source item, events by their extraction edge.
_OWN_DOCUMENT = """
    EXISTS (SELECT 1 FROM facts f WHERE f.id = x AND f.source_item_id = c.source_item_id)
    OR EXISTS (SELECT 1 FROM claims k WHERE k.id = x AND k.source_item_id = c.source_item_id)
    OR EXISTS (
        SELECT 1 FROM edges e
        WHERE e.source_type = 'event' AND e.source_id = x
          AND e.target_type = 'source_item' AND e.target_id = c.source_item_id
    )
"""


# The verdict is kept in the record's metadata, and the record is due again:
# the regular assessor judges it on independent evidence and recomputes the
# source's track record when it does.
REOPEN = f"""
        UPDATE source_claim_records r SET
            assessment_metadata = COALESCE(r.assessment_metadata, '{{}}'::jsonb)
                || jsonb_build_object('superseded_verdict', jsonb_build_object(
                    'assessment', r.assessment,
                    'assessment_time', r.assessment_time,
                    'notes', r.notes,
                    'assessment_evidence', to_jsonb(r.assessment_evidence),
                    'reason', 'Its only evidence came from the document that made the claim.'
                )),
            assessment = 'pending',
            assessment_time = NULL,
            notes = NULL,
            assessment_evidence = NULL,
            assessment_attempt_count = 0,
            last_assessment_attempt_at = NULL,
            next_assessment_at = NULL
        FROM claims c
        WHERE c.id = r.claim_id
          AND r.assessment IN ('correct', 'incorrect', 'partially_correct')
          AND COALESCE(cardinality(r.assessment_evidence), 0) > 0
          AND NOT EXISTS (
              SELECT 1 FROM unnest(r.assessment_evidence) AS x
              WHERE NOT ({_OWN_DOCUMENT})
          )
        """


def upgrade() -> None:
    op.execute(REOPEN)


def downgrade() -> None:
    op.execute(
        """
        UPDATE source_claim_records r SET
            assessment = v->>'assessment',
            assessment_time = (v->>'assessment_time')::timestamptz,
            notes = v->>'notes',
            assessment_evidence = ARRAY(
                SELECT jsonb_array_elements_text(v->'assessment_evidence')::uuid
            ),
            assessment_metadata = r.assessment_metadata - 'superseded_verdict'
        FROM (
            SELECT id, assessment_metadata->'superseded_verdict' AS v
            FROM source_claim_records
            WHERE assessment = 'pending'
              AND assessment_metadata ? 'superseded_verdict'
        ) s
        WHERE r.id = s.id
        """
    )
