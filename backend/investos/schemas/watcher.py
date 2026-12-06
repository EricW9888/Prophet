from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ActiveWatcherResponse(BaseModel):
    id: UUID
    source: str
    source_id: UUID | None = None
    ticker: str | None = None
    entity_id: UUID | None = None
    condition_type: str
    condition_params_json: dict[str, Any] | None = None
    objective: str
    adjustment_plan: str | None = None
    deadline: datetime | None = None
    status: str
    is_active: bool
    last_checked_at: datetime | None = None
    triggered_at: datetime | None = None
    trigger_detail: str | None = None
    trigger_evidence_id: UUID | None = None
    created_at: datetime | None = None
    countdown_seconds: int | None = None
    is_overdue: bool = False
    reminder_kind: str = "condition"
    evaluation_status: str | None = None
    evaluation_detail: str | None = None
    evaluation_evidence_refs: list[dict[str, str]] = Field(default_factory=list)
    evaluation_error: str | None = None


class WatchEvidenceCheckResponse(BaseModel):
    evidence_id: UUID
    title: str | None = None
    source_name: str
    status: str
    detail: str | None = None
    error: str | None = None
    evaluated_at: datetime | None = None
    updated_at: datetime


class WatcherDetailResponse(ActiveWatcherResponse):
    origin_session_id: UUID | None = None
    origin_kind: str | None = None
    origin_question: str | None = None
    origin_model: str | None = None
    origin_evidence_count: int | None = None
    latest_evidence_id: UUID | None = None
    evidence_checks: list[WatchEvidenceCheckResponse] = Field(default_factory=list)
    evidence_check_count: int = 0
    evidence_check_offset: int = 0
    evidence_check_has_more: bool = False


class FinishedWatchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    ticker: str | None = None
    objective: str
    status: str
    triggered_at: datetime | None = None


class FinishedWatchesResponse(BaseModel):
    watches: list[FinishedWatchResponse]
    next_offset: int | None = None
