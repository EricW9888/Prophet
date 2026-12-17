import re
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Numeric, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin


class Event(TimestampMixin, Base):
    __tablename__ = "events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    title: Mapped[str] = mapped_column(String, index=True)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    event_type: Mapped[str] = mapped_column(String, index=True)

    is_evolving: Mapped[bool] = mapped_column(Boolean, default=False)
    parent_event_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("events.id"), nullable=True
    )
    is_deprecated: Mapped[bool] = mapped_column(Boolean, default=False)
    deprecated_reason: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # The Feed ranks events with the same inputs as facts (#482). NULL on
    # events extracted before these existed.
    importance: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    directness: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    tier: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    # Horizon columns
    target_horizon: Mapped[str] = mapped_column(
        String, default="strategic", index=True
    )  # tactical|strategic|visionary
    horizon_reasoning: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    valid_until: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Fact(TimestampMixin, Base):
    __tablename__ = "facts"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    statement: Mapped[str] = mapped_column(String)
    fact_type: Mapped[str] = mapped_column(String, index=True)
    confidence: Mapped[float] = mapped_column(Numeric)

    source_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("source_items.id"), index=True
    )
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    superseded_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("facts.id"), nullable=True
    )

    # Epistemic tier columns
    tier: Mapped[str] = mapped_column(
        String, index=True
    )  # hard_fact|strong_derived|credible_interpretation|weak_signal|rumor|speculative_commentary
    importance: Mapped[str] = mapped_column(String)  # critical|high|medium|low|trivial
    directness: Mapped[str] = mapped_column(String)  # primary|secondary|tertiary
    novelty: Mapped[str] = mapped_column(String)  # breaking|confirming|redundant|stale
    contradiction_role: Mapped[str] = mapped_column(
        String
    )  # supports_consensus|contradicts_consensus|neutral|ambiguous
    promotion_eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    is_deprecated: Mapped[bool] = mapped_column(Boolean, default=False)
    deprecated_reason: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    # Horizon columns
    target_horizon: Mapped[str] = mapped_column(
        String, default="strategic", index=True
    )  # tactical|strategic|visionary
    horizon_reasoning: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    valid_until: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# What kind of statement a claim is. Only a forecast can later prove right
# or wrong; how scoring uses that separation is open in #330.
CLAIM_KINDS = ("forecast", "assessment", "reported_fact", "conditional")
# A risk disclosure, hypothetical or disclaimer: it names no outcome that later
# evidence can settle, so it is never scored against one.
UNSCORED_CLAIM_KINDS = ("conditional",)
# The reader's own claim types for disclosure text: risk factors, risk
# disclosures and warnings, safe-harbor and other disclaimers. Such a claim is
# conditional whatever kind it was given. Judgments about a risk
# ("risk_assessment", "regulatory_risk") are not matched: they can be forecasts.
DISCLOSURE_CLAIM_TYPE = (
    r"^(risk_factors?|risk_factor_disclosure|risk_disclosure|risk_warning"
    r"|safe_harbor|[a-z_]*disclaimer)$"
)


def is_disclosure_claim_type(claim_type: object) -> bool:
    return bool(re.match(DISCLOSURE_CLAIM_TYPE, str(claim_type or "").strip().lower()))


class Claim(TimestampMixin, Base):
    __tablename__ = "claims"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    statement: Mapped[str] = mapped_column(String)
    claim_type: Mapped[str] = mapped_column(String, index=True)
    # forecast | assessment | reported_fact; null for claims extracted before
    # the kind was recorded. Only a forecast can later prove right or wrong.
    claim_kind: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    claimant: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    confidence: Mapped[float] = mapped_column(Numeric)
    sentiment: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    source_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("source_items.id"), index=True
    )
    is_original: Mapped[bool] = mapped_column(Boolean, default=False)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    superseded_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("claims.id"), nullable=True
    )

    # Epistemic tier columns
    tier: Mapped[str] = mapped_column(String, index=True)
    importance: Mapped[str] = mapped_column(String)
    directness: Mapped[str] = mapped_column(String)
    novelty: Mapped[str] = mapped_column(String)
    contradiction_role: Mapped[str] = mapped_column(String)
    promotion_eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    is_deprecated: Mapped[bool] = mapped_column(Boolean, default=False)
    deprecated_reason: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    # Horizon columns
    target_horizon: Mapped[str] = mapped_column(
        String, default="strategic", index=True
    )  # tactical|strategic|visionary
    horizon_reasoning: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    valid_until: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
