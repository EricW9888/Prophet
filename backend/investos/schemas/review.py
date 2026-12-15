from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel

ReviewDomain = Literal["investment", "portfolio_data"]


class SourceClaimReviewResponse(BaseModel):
    statement: str
    source_name: str | None = None
    claim_time: datetime | None = None


class ReviewQueueItemResponse(BaseModel):
    id: UUID
    item_type: str
    item_id: UUID
    item_label: str
    review_domain: ReviewDomain
    subject_id: UUID | None = None
    subject_type: str | None = None
    profile_id: UUID | None = None
    evidence_id: UUID | None = None
    source_claim: SourceClaimReviewResponse | None = None
    experiment_id: UUID | None = None
    priority_score: float
    status: str
    trigger_reason: str
    why_now_summary: str
    next_action: str
    signal_tags: list[str]
    size_factor: float
    evidence_change_factor: float
    contradiction_pressure: float
    thesis_drift: float
    catalyst_proximity: float
    coverage_weakness: float
    reasoning_run_id: Optional[UUID] = None
    created_at: datetime
    # Who acts on it: the owner, or Prophet itself (its research, outcome
    # checks and own paper runs), which it lists only for reference.
    acted_on_by: Literal["owner", "prophet"] = "owner"


class ReviewQueuePageResponse(BaseModel):
    items: list[ReviewQueueItemResponse]
    total: int
    counts: dict[ReviewDomain, int]
    # Pending items by type across the whole view, not only this page, so a
    # task handled on one screen can say how many it covers.
    type_counts: dict[str, int] = {}
    # Items in this view Prophet acts on itself, whether or not listed.
    prophets_work: int = 0
