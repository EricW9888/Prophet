"""Record whether each claim is a forecast, an assessment or a reported fact."""

import sqlalchemy as sa

from alembic import op

revision = "c7a1e9d3b5f2"
down_revision = "b5d2e8f41a07"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing claims stay unclassified (null) rather than guessed.
    op.add_column("claims", sa.Column("claim_kind", sa.String(), nullable=True))
    op.create_index("ix_claims_claim_kind", "claims", ["claim_kind"])


def downgrade() -> None:
    op.drop_index("ix_claims_claim_kind", table_name="claims")
    op.drop_column("claims", "claim_kind")
