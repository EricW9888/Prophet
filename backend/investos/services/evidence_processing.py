from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Interval,
    String,
    and_,
    case,
    cast,
    func,
    literal,
    or_,
    select,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from investos.config import settings
from investos.models.catalog import SourceClaimRecord
from investos.models.coverage import UnresolvedQuestion
from investos.models.evidence import (
    EvidenceProcessingState,
    RawEvidence,
    ResearchDiscoveryObservation,
    SourceItem,
)
from investos.models.market_setup import MarketSetupSignal
from investos.models.news import PublisherFeed
from investos.models.source import Source
from investos.models.watcher import ActiveWatcher, WatcherEvidenceEvaluation
from investos.services.company_filings import FOLLOWED_FILINGS_FEED_URL
from investos.services.corroboration import source_authority
from investos.services.edgar_intake import (
    edgar_items_administrative,
    edgar_items_material,
    is_edgar_current_report,
    is_edgar_routine_filing,
)
from investos.services.question_lifecycle import ACTIVE_QUESTION_STATUSES
from investos.services.source_text import source_text_coverage

# A current report announcing a material event (results, an acquisition, a
# leadership change) is read this much ahead of same-age work.
MATERIAL_8K_ADVANCE = timedelta(hours=24)
GOVERNMENT_PUBLISHER = (
    r"^https://(?:[a-z0-9-]+\.)*([a-z0-9-]+\.gov)(?::443)?(?:[/?#]|$)"
)


def publisher_feed_timing(observation):
    return or_(
        observation.metadata_json["publication_basis"].astext
        == "publisher_feed_metadata",
        observation.metadata_json["intake_time_basis"].astext
        == "publisher_feed_updated",
    )


def government_publisher_origin(observation, canonical_url):
    """Match the original agency across the feed, entry and fetched document."""
    publisher = func.substring(func.lower(canonical_url), GOVERNMENT_PUBLISHER)
    return and_(
        func.substring(func.lower(observation.query), GOVERNMENT_PUBLISHER)
        == publisher,
        func.substring(func.lower(observation.url), GOVERNMENT_PUBLISHER) == publisher,
    )


def government_publisher_receipt(evidence_id, canonical_url, *conditions):
    observation = ResearchDiscoveryObservation
    return (
        select(1)
        .where(
            observation.provider == "publisher_feed",
            observation.outcome == "ingested_evidence",
            observation.evidence_id == evidence_id,
            government_publisher_origin(observation, canonical_url),
            *conditions,
        )
        .correlate_except(observation)
        .exists()
    )


PUBLIC_SOURCE_TYPES = frozenset(
    {
        "web_research",
        "official",
        "news",
        "analyst",
        "x_account",
        "filing",
        "youtube",
        "ownership_tracker",
    }
)
EXTRACTION_TARGET_FIELDS = (
    "subject_name",
    "subject_type",
    "research_question",
    "question_text",
)


def has_extraction_target(metadata: dict) -> bool:
    return any(
        str(metadata.get(field) or "").strip() for field in EXTRACTION_TARGET_FIELDS
    )


MEDIA_EVIDENCE_TYPES = {
    "manual_transcript",
    "video_audio_transcript",
    "video_audio_transcript_supplement",
    "video_frame_ocr",
    "video_notes",
    "video_transcript",
}
TRANSCRIPT_EVIDENCE_TYPES = {
    "manual_transcript",
    "video_audio_transcript",
    "video_audio_transcript_supplement",
    "video_transcript",
}
TERMINAL_EXTRACTION_STATUSES = {
    "completed",
    "not_applicable",
    "blocked_missing_content",
}
COMPLETED_SOURCE_ITEM_STATUSES = {
    "processed",
    "processed_adjacent_context",
    "quarantined_uncertain",
    "rejected_adjacent",
    "rejected_irrelevant",
}


def _claim_timeout() -> timedelta:
    return timedelta(seconds=max(settings.LLM_TIMEOUT_SECONDS * 2, 300))


def _reading_now(state: EvidenceProcessingState, now: datetime | None = None) -> bool:
    """Whether a reader holds this document. A claim older than the claim
    timeout was left by a reader that stopped (a restart or a crash), and the
    document is waiting to be read again."""
    return (
        state.extraction_status == "running"
        and state.last_extraction_attempt_at is not None
        and state.last_extraction_attempt_at
        > (now or datetime.now(UTC)) - _claim_timeout()
    )


def _retry_delay(attempts: int) -> timedelta:
    return timedelta(
        seconds=min(
            max(1, settings.EVIDENCE_EXTRACTION_RETRY_MAX_SECONDS),
            max(1, settings.EVIDENCE_EXTRACTION_RETRY_BASE_SECONDS)
            * 2 ** max(attempts - 1, 0),
        )
    )


@dataclass(frozen=True)
class ExtractionClaim:
    claimed: bool
    reason: str
    state: EvidenceProcessingState


@dataclass(frozen=True)
class SubjectRefreshClaim:
    state_id: UUID
    evidence_id: UUID
    lease_until: datetime
    persisted_object_count: int
    context: dict[str, Any]


def awaited_by_open_work():
    """A document Prophet fetched for work that is still waiting on it: a
    research question still open, a source-claim check still pending, a market
    setup whose outcome is still unscored. Each uses its own check's rule for
    waiting. Unread, such a document holds its question back until the
    question gives up waiting and spends another research attempt."""
    meta = RawEvidence.metadata_json
    return or_(
        meta["question_id"].astext.in_(
            select(cast(UnresolvedQuestion.id, String)).where(
                UnresolvedQuestion.status.in_(ACTIVE_QUESTION_STATUSES)
            )
        ),
        meta["source_claim_record_id"].astext.in_(
            select(cast(SourceClaimRecord.id, String)).where(
                SourceClaimRecord.assessment == "pending"
            )
        ),
        meta["market_setup_signal_id"].astext.in_(
            select(cast(MarketSetupSignal.id, String)).where(
                MarketSetupSignal.outcome_status == "unscored"
            )
        ),
    )


class EvidenceProcessingService:
    """Own restartable processing state independently from transient job UI."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def has_government_publisher_receipt(self, evidence: RawEvidence) -> bool:
        canonical_url = (evidence.metadata_json or {}).get("canonical_source_url")
        if not isinstance(canonical_url, str) or not re.match(
            GOVERNMENT_PUBLISHER, canonical_url, re.IGNORECASE
        ):
            return False
        return bool(
            await self.session.scalar(
                select(government_publisher_receipt(evidence.id, canonical_url))
            )
        )

    async def evidence_authority(
        self, evidence: RawEvidence, source_type: str | None
    ) -> str:
        return source_authority(
            source_type,
            evidence.metadata_json,
            original_publisher=await self.has_government_publisher_receipt(evidence),
        )

    def queue_subject_refresh(
        self,
        state: EvidenceProcessingState,
        *,
        subject_id: UUID,
        subject_type: str,
        subject_name: str,
    ) -> None:
        state.subject_refresh_json = {
            "subject_id": str(subject_id),
            "subject_type": subject_type,
            "subject_name": subject_name,
            "status": "pending",
        }
        state.next_subject_refresh_at = datetime.now(UTC)

    async def claim_subject_refresh(self) -> SubjectRefreshClaim | None:
        state = EvidenceProcessingState
        now = datetime.now(UTC)
        selected = await self.session.scalar(
            select(state)
            .where(state.next_subject_refresh_at <= now)
            .order_by(state.next_subject_refresh_at, state.raw_evidence_id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        claim = None
        if selected is not None:
            selected.next_subject_refresh_at = now + _claim_timeout()
            selected.subject_refresh_json = {
                **selected.subject_refresh_json,
                "status": "running",
            }
            claim = SubjectRefreshClaim(
                selected.id,
                selected.raw_evidence_id,
                selected.next_subject_refresh_at,
                selected.persisted_object_count,
                selected.subject_refresh_json,
            )
        await self.session.commit()
        return claim

    async def finish_subject_refresh(
        self,
        claimed: SubjectRefreshClaim,
        *,
        error: str | None = None,
        provider_deferred: bool = False,
    ) -> str:
        context = dict(claimed.context)
        next_attempt = None
        status = "completed"
        context.pop("last_error", None)
        if error is not None:
            attempts = int(context.get("failure_count", 0)) + int(not provider_deferred)
            context.update(last_error=error, failure_count=attempts)
            if attempts >= max(1, settings.EVIDENCE_EXTRACTION_MAX_ATTEMPTS):
                status = "retry_exhausted"
            else:
                status = "deferred" if provider_deferred else "retry_scheduled"
                next_attempt = datetime.now(UTC) + _retry_delay(attempts)
        state = EvidenceProcessingState
        updated = await self.session.scalar(
            update(state)
            .where(
                state.id == claimed.state_id,
                state.next_subject_refresh_at == claimed.lease_until,
            )
            .values(
                subject_refresh_json={**context, "status": status},
                next_subject_refresh_at=next_attempt,
                updated_at=state.updated_at,
            )
            .returning(state.id)
        )
        await self.session.commit()
        return status if updated is not None else "lease_lost"

    async def has_due_subject_refresh(self) -> bool:
        return bool(
            await self.session.scalar(
                select(
                    select(EvidenceProcessingState.id)
                    .where(
                        EvidenceProcessingState.next_subject_refresh_at
                        <= datetime.now(UTC)
                    )
                    .exists()
                )
            )
        )

    async def ensure_for_evidence(
        self,
        evidence: RawEvidence,
        *,
        source_item: SourceItem | None = None,
    ) -> EvidenceProcessingState:
        values = self._initial_values(evidence, source_item=source_item)
        if evidence.is_processed and values["extraction_status"] in {
            "blocked_missing_content",
            "pending",
            "retry_scheduled",
        }:
            # Older fallback processing marked the whole receipt complete even
            # when only its transcript survived. Normalize that legacy state at
            # the lifecycle owner so the stored transcript can be enriched.
            evidence.is_processed = False
        elif not evidence.is_processed and values["extraction_status"] in {
            "completed",
            "not_applicable",
        }:
            evidence.is_processed = True
        await self.session.execute(
            pg_insert(EvidenceProcessingState)
            .values(raw_evidence_id=evidence.id, **values)
            .on_conflict_do_nothing(
                constraint="uq_evidence_processing_states_raw_evidence"
            )
        )
        return (
            await self.session.execute(
                select(EvidenceProcessingState).where(
                    EvidenceProcessingState.raw_evidence_id == evidence.id
                )
            )
        ).scalar_one()

    async def claim_extraction(
        self,
        evidence: RawEvidence,
        *,
        source_item: SourceItem | None = None,
        force: bool = False,
    ) -> ExtractionClaim:
        await self.ensure_for_evidence(evidence, source_item=source_item)
        state = (
            await self.session.execute(
                select(EvidenceProcessingState)
                .where(EvidenceProcessingState.raw_evidence_id == evidence.id)
                .with_for_update()
            )
        ).scalar_one()
        now = datetime.now(UTC)
        status = state.extraction_status

        if evidence.is_processed or status in TERMINAL_EXTRACTION_STATUSES:
            return ExtractionClaim(False, "terminal", state)
        if status == "retry_exhausted" and not force:
            return ExtractionClaim(False, "retry_exhausted", state)
        if (
            status == "retry_scheduled"
            and state.next_extraction_attempt_at is not None
            and state.next_extraction_attempt_at > now
            and not force
        ):
            return ExtractionClaim(False, "retry_not_due", state)
        if _reading_now(state, now) and not force:
            return ExtractionClaim(False, "already_running", state)

        previous_status = state.extraction_status
        state.extraction_status = "running"
        state.extraction_attempt_count = int(state.extraction_attempt_count or 0) + 1
        state.last_extraction_attempt_at = now
        state.next_extraction_attempt_at = None
        state.updated_at = now
        self._append_history(
            state,
            stage="structured_extraction",
            status="running",
            detail={
                "attempt": state.extraction_attempt_count,
                "resumed_from": previous_status,
            },
        )
        return ExtractionClaim(True, "claimed", state)

    async def next_due_evidence(
        self,
        *,
        model_available: bool = True,
        prefer_recent_publisher: bool = False,
        public_only: bool = False,
        exclude: set | None = None,
    ) -> RawEvidence | None:
        """Select eligible work, optionally favoring timely publisher first passes.
        ``exclude`` names documents already being read, which another reader
        must not pick before their claim is written."""

        now = datetime.now(UTC)
        stale_after = _claim_timeout()
        stale_before = now - stale_after
        submitted_offset = func.coalesce(
            EvidenceProcessingState.source_text_state_json["next_offset"].as_integer(),
            0,
        )
        ready_since = case(
            (
                EvidenceProcessingState.extraction_status == "retry_scheduled",
                EvidenceProcessingState.next_extraction_attempt_at,
            ),
            (
                EvidenceProcessingState.extraction_status == "running",
                EvidenceProcessingState.last_extraction_attempt_at + stale_after,
            ),
            (
                EvidenceProcessingState.last_extraction_attempt_at.is_not(None),
                EvidenceProcessingState.updated_at,
            ),
        )
        ready_key = func.coalesce(ready_since, RawEvidence.created_at)
        if model_available:
            waiting_watches = (
                select(WatcherEvidenceEvaluation.raw_evidence_id)
                .join(
                    ActiveWatcher,
                    ActiveWatcher.id == WatcherEvidenceEvaluation.watcher_id,
                )
                .where(
                    WatcherEvidenceEvaluation.status == "pending",
                    ActiveWatcher.open_at(now),
                    ActiveWatcher.deadline.is_not(None),
                )
            )
            # Once the source is needed by a timed watch, completing a window
            # should preserve its queue age until the watch closes.
            ready_key = case(
                (
                    and_(
                        EvidenceProcessingState.extraction_status == "pending",
                        submitted_offset > 0,
                        RawEvidence.id.in_(waiting_watches),
                    ),
                    RawEvidence.created_at,
                ),
                else_=ready_key,
            )
        routine_delay = timedelta(hours=settings.EXTRACTION_ROUTINE_FILING_DELAY_HOURS)
        if routine_delay:
            # Priority aging: routine filings wait behind substantive work for a
            # bounded time, then compete on age again, so none starve.
            ready_key = ready_key + case(
                (
                    is_edgar_routine_filing(
                        RawEvidence.source_item_type, RawEvidence.title
                    ),
                    literal(routine_delay, Interval()),
                ),
                (
                    edgar_items_administrative(RawEvidence.metadata_json),
                    literal(routine_delay, Interval()),
                ),
                (
                    edgar_items_material(RawEvidence.metadata_json),
                    literal(-MATERIAL_8K_ADVANCE, Interval()),
                ),
                else_=literal(timedelta(0), Interval()),
            )
        # A held, watched or researched company's own filings (its reports and
        # earnings releases) lead ordinary turns, oldest first.
        followed_filing = or_(
            RawEvidence.metadata_json["trigger"].astext == "company_filing_backfill",
            RawEvidence.metadata_json["feed_id"].astext.in_(
                select(cast(PublisherFeed.id, String)).where(
                    PublisherFeed.url == FOLLOWED_FILINGS_FEED_URL
                )
            ),
        )
        # So does a document that open work is waiting on.
        followed_tier = case((or_(followed_filing, awaited_by_open_work()), 0), else_=1)
        order = (
            followed_tier,
            ready_key,
            RawEvidence.created_at.asc(),
            RawEvidence.id,
        )
        eligible_evidence = select(RawEvidence).outerjoin(
            EvidenceProcessingState,
            EvidenceProcessingState.raw_evidence_id == RawEvidence.id,
        )
        if model_available and prefer_recent_publisher and settings.NEWS_INTAKE_ENABLED:
            recent_since = now - timedelta(
                seconds=2 * settings.NEWS_INTAKE_POLL_SECONDS
            )
            observation = ResearchDiscoveryObservation
            eligible_since = now - timedelta(hours=settings.NEWS_INTAKE_LOOKBACK_HOURS)
            recently_captured = RawEvidence.created_at.between(recent_since, now)
            recently_observed = observation.observed_at.between(recent_since, now)
            current_release = (RawEvidence.source_item_type != "filing") | (
                is_edgar_current_report(observation.url, observation.result_title)
            )
            source_priority = case(
                (current_release & recently_captured & recently_observed, 4),
                (current_release & recently_captured, 3),
                (current_release, 2),
                (recently_captured & recently_observed, 1),
                else_=0,
            )
            feed_timing = publisher_feed_timing(observation)
            current_page_date = RawEvidence.public_time.between(eligible_since, now)
            agency_origin = and_(
                government_publisher_origin(
                    observation,
                    RawEvidence.metadata_json["canonical_source_url"].astext,
                ),
                or_(current_page_date, RawEvidence.public_time.is_(None) & feed_timing),
            )
            publisher_receipts = (
                select(
                    observation.evidence_id,
                    func.max(source_priority).label("priority"),
                    func.bool_or(feed_timing).label("time_qualified"),
                    func.bool_or(agency_origin).label("agency_origin"),
                )
                .join(RawEvidence, RawEvidence.id == observation.evidence_id)
                .where(
                    observation.provider == "publisher_feed",
                    observation.outcome == "ingested_evidence",
                    observation.observed_at.between(eligible_since, now),
                )
                .group_by(observation.evidence_id)
                .subquery()
            )
            eligible_evidence = eligible_evidence.outerjoin(
                publisher_receipts, publisher_receipts.c.evidence_id == RawEvidence.id
            )
            first_pass_priority = case(
                (
                    and_(
                        func.coalesce(
                            EvidenceProcessingState.extraction_attempt_count, 0
                        )
                        == 0,
                        submitted_offset == 0,
                    ),
                    func.coalesce(publisher_receipts.c.priority, 0),
                ),
                else_=0,
            )
            # A captured, time-qualified lead can earn a first read even when
            # the source omits machine-readable publication metadata.
            dated_current_release = (first_pass_priority >= 2) & or_(
                current_page_date,
                RawEvidence.public_time.is_(None)
                & publisher_receipts.c.time_qualified.is_(True),
            )
            official_release = (
                dated_current_release
                & (RawEvidence.source_item_type != "filing")
                & or_(
                    RawEvidence.source_id.in_(
                        select(Source.id).where(Source.source_type == "official")
                    ),
                    publisher_receipts.c.agency_origin.is_(True),
                )
            )
            order = (
                case((dated_current_release, 0), else_=1),
                # A dated release from a public authority may still be the
                # original after newer reporting about it has been captured.
                # This affects only the existing publisher turn.
                case((official_release, ready_key), else_=None).asc().nulls_last(),
                followed_tier,
                first_pass_priority.desc(),
                *order[1:],
            )
        no_model_needed = or_(
            RawEvidence.source_item_type == "conversation_turn",
            RawEvidence.metadata_json["skip_extraction"].as_boolean().is_(True),
        )
        model_eligible = true() if model_available else no_model_needed
        if model_available and public_only:
            model_eligible = or_(
                no_model_needed,
                and_(
                    RawEvidence.source_id.in_(
                        select(Source.id).where(
                            Source.source_type.in_(PUBLIC_SOURCE_TYPES)
                        )
                    ),
                    *(
                        func.trim(
                            func.coalesce(RawEvidence.metadata_json[field].astext, "")
                        )
                        == ""
                        for field in EXTRACTION_TARGET_FIELDS
                    ),
                ),
            )
        return (
            (
                await self.session.execute(
                    eligible_evidence.where(RawEvidence.is_processed.is_(False))
                    .where(RawEvidence.raw_content_ref.is_not(None))
                    .where(RawEvidence.id.not_in(exclude or ()))
                    .where(model_eligible)
                    .where(
                        or_(
                            EvidenceProcessingState.id.is_(None),
                            EvidenceProcessingState.extraction_status == "pending",
                            (
                                EvidenceProcessingState.extraction_status
                                == "retry_scheduled"
                            )
                            & or_(
                                EvidenceProcessingState.next_extraction_attempt_at.is_(
                                    None
                                ),
                                EvidenceProcessingState.next_extraction_attempt_at
                                <= now,
                            ),
                            (EvidenceProcessingState.extraction_status == "running")
                            & or_(
                                EvidenceProcessingState.last_extraction_attempt_at.is_(
                                    None
                                ),
                                EvidenceProcessingState.last_extraction_attempt_at
                                <= stale_before,
                            ),
                        )
                    )
                    .order_by(*order)
                    .limit(1)
                )
            )
            .scalars()
            .first()
        )

    def record_extraction_failure(
        self,
        state: EvidenceProcessingState,
        *,
        error: str,
    ) -> str:
        now = datetime.now(UTC)
        attempts = int(state.extraction_attempt_count or 0)
        max_attempts = max(1, settings.EVIDENCE_EXTRACTION_MAX_ATTEMPTS)
        state.last_error = error
        if attempts >= max_attempts:
            state.extraction_status = "retry_exhausted"
            state.next_extraction_attempt_at = None
        else:
            state.extraction_status = "retry_scheduled"
            state.next_extraction_attempt_at = now + _retry_delay(attempts)
        state.investment_object_status = "pending"
        state.updated_at = now
        self._append_history(
            state,
            stage="structured_extraction",
            status=state.extraction_status,
            message=error,
            detail={
                "attempt": attempts,
                "next_attempt_at": (
                    state.next_extraction_attempt_at.isoformat()
                    if state.next_extraction_attempt_at
                    else None
                ),
            },
        )
        return state.extraction_status

    def record_provider_deferral(
        self, state: EvidenceProcessingState, *, reason: str
    ) -> None:
        state.extraction_status = "pending"
        state.extraction_attempt_count = max(0, state.extraction_attempt_count - 1)
        state.updated_at = datetime.now(UTC)
        self._append_history(
            state,
            stage="structured_extraction",
            status="provider_deferred",
            message=reason,
        )

    def record_content_available(self, state: EvidenceProcessingState) -> None:
        if state.content_status == "completed":
            return
        previous_status = state.content_status
        state.content_status = "completed"
        state.updated_at = datetime.now(UTC)
        self._append_history(
            state,
            stage="content",
            status="completed",
            detail={"resumed_from": previous_status},
        )

    def record_extraction_completed(
        self,
        state: EvidenceProcessingState,
        *,
        investment_object_status: str,
        persisted_object_count: int,
    ) -> None:
        now = datetime.now(UTC)
        state.extraction_status = "completed"
        state.investment_object_status = investment_object_status
        state.persisted_object_count = max(0, persisted_object_count)
        state.next_extraction_attempt_at = None
        state.extraction_completed_at = now
        state.last_error = None
        state.updated_at = now
        self._append_history(
            state,
            stage="structured_extraction",
            status="completed",
            detail={"attempt": state.extraction_attempt_count},
        )
        self._append_history(
            state,
            stage="investment_objects",
            status=investment_object_status,
            detail={"persisted_object_count": state.persisted_object_count},
        )

    def record_source_progress(
        self,
        state: EvidenceProcessingState,
        evidence: RawEvidence,
        progress: dict,
        *,
        persisted_object_count: int,
    ) -> bool:
        state.source_text_state_json = deepcopy(progress)
        coverage = source_text_coverage(progress)
        evidence.metadata_json = {
            **(evidence.metadata_json or {}),
            "source_text_coverage": coverage,
        }
        state.persisted_object_count = persisted_object_count
        if coverage["status"] == "all_text_submitted":
            return True
        state.extraction_status = "pending"
        state.investment_object_status = "partial"
        state.extraction_attempt_count = 0
        state.last_error = None
        state.next_extraction_attempt_at = None
        state.updated_at = datetime.now(UTC)
        self._append_history(
            state,
            stage="source_text",
            status="partial",
            detail={
                "submitted_chars": coverage["submitted_chars"],
                "document_chars": coverage["document_chars"],
            },
        )
        return False

    def record_not_applicable(
        self,
        state: EvidenceProcessingState,
        *,
        reason: str,
    ) -> None:
        now = datetime.now(UTC)
        state.extraction_status = "not_applicable"
        state.investment_object_status = "not_applicable"
        state.extraction_completed_at = now
        state.next_extraction_attempt_at = None
        state.updated_at = now
        self._append_history(
            state,
            stage="structured_extraction",
            status="not_applicable",
            message=reason,
        )

    def record_missing_content(
        self,
        state: EvidenceProcessingState,
        *,
        error: str,
    ) -> None:
        now = datetime.now(UTC)
        state.content_status = "missing"
        state.extraction_status = "blocked_missing_content"
        state.investment_object_status = "blocked"
        state.last_error = error
        state.next_extraction_attempt_at = None
        state.updated_at = now
        self._append_history(
            state,
            stage="content",
            status="missing",
            message=error,
        )

    async def schedule_operator_retry(self, evidence_id: UUID) -> dict[str, Any] | None:
        evidence = await self.session.get(RawEvidence, evidence_id)
        if evidence is None:
            return None
        source_item = (
            await self.session.execute(
                select(SourceItem).where(SourceItem.raw_evidence_id == evidence_id)
            )
        ).scalar_one_or_none()
        await self.ensure_for_evidence(evidence, source_item=source_item)
        state = (
            await self.session.execute(
                select(EvidenceProcessingState)
                .where(EvidenceProcessingState.raw_evidence_id == evidence_id)
                .with_for_update()
            )
        ).scalar_one()
        if evidence.is_processed or state.extraction_status in {
            "completed",
            "not_applicable",
        }:
            return {
                "scheduled": False,
                "reason": "already_complete",
                **self.summary(state),
            }
        if _reading_now(state):
            return {
                "scheduled": False,
                "reason": "already_running",
                **self.summary(state),
            }
        previous_attempts = int(state.extraction_attempt_count or 0)
        state.extraction_status = "pending"
        state.extraction_attempt_count = 0
        state.next_extraction_attempt_at = datetime.now(UTC)
        state.updated_at = datetime.now(UTC)
        if source_item is not None:
            source_item.processing_status = "extraction_pending"
        self._append_history(
            state,
            stage="structured_extraction",
            status="pending",
            message="Operator scheduled a new bounded retry cycle.",
            detail={"previous_attempt_count": previous_attempts},
        )
        await self.session.commit()
        return {"scheduled": True, "reason": "operator_retry", **self.summary(state)}

    @classmethod
    def summary(cls, state: EvidenceProcessingState | None) -> dict[str, Any] | None:
        if state is None:
            return None
        status = state.extraction_status
        if status == "running" and not _reading_now(state):
            status = "pending"
        if status == "completed":
            overall = (
                "quarantined"
                if state.investment_object_status == "quarantined"
                else "complete"
            )
        elif status in {"retry_scheduled", "retry_exhausted", "running"}:
            overall = status
        elif state.transcript_status == "completed":
            overall = "transcript_available"
        else:
            overall = status
        next_action = {
            "retry_scheduled": "Prophet will retry structured extraction when due.",
            "retry_exhausted": "Schedule another retry after the provider is healthy.",
            "running": "Structured extraction is currently running.",
            "pending": "Structured extraction is waiting to run.",
            "blocked_missing_content": "Restore the stored source content before retrying.",
        }.get(status)
        if (
            status == "pending"
            and source_text_coverage(state.source_text_state_json)["status"]
            == "partial"
        ):
            next_action = "Unseen source text is queued for the next extraction window."
        return {
            "overall_status": overall,
            "subject_refresh_status": (
                getattr(state, "subject_refresh_json", None) or {}
            ).get("status"),
            "source_text_coverage": source_text_coverage(
                getattr(state, "source_text_state_json", None)
            ),
            "content_status": state.content_status,
            "transcript_status": state.transcript_status,
            "extraction_status": status,
            "investment_object_status": state.investment_object_status,
            "cleanup_status": state.cleanup_status,
            "extraction_attempt_count": int(state.extraction_attempt_count or 0),
            "next_extraction_attempt_at": state.next_extraction_attempt_at,
            "last_extraction_attempt_at": state.last_extraction_attempt_at,
            "extraction_completed_at": state.extraction_completed_at,
            "persisted_object_count": int(state.persisted_object_count or 0),
            "last_error": state.last_error,
            "next_action": next_action,
            "history": list(state.history_json or []),
        }

    @classmethod
    def _initial_values(
        cls,
        evidence: RawEvidence,
        *,
        source_item: SourceItem | None,
    ) -> dict[str, Any]:
        metadata = (
            evidence.metadata_json if isinstance(evidence.metadata_json, dict) else {}
        )
        is_media = evidence.source_item_type in MEDIA_EVIDENCE_TYPES or bool(
            metadata.get("media_asset_id")
        )
        source_status = str(getattr(source_item, "processing_status", "") or "")
        legacy_degraded = (
            source_status
            in {
                "extraction_deferred",
                "extraction_retry_scheduled",
                "processed_with_fallback",
            }
            or metadata.get("extraction_degraded") is True
            or metadata.get("knowledge_promotion_status") == "deferred"
        )
        known_missing_content = (
            source_status == "missing_raw_content"
            or metadata.get("storage_missing") is True
            or (not evidence.raw_content_ref and not evidence.is_processed)
        )
        extraction_status = "pending"
        skip_extraction = (
            evidence.source_item_type == "conversation_turn"
            or metadata.get("skip_extraction") is True
        )
        if skip_extraction:
            extraction_status = "not_applicable"
        elif legacy_degraded:
            extraction_status = "retry_scheduled"
        elif source_status == "missing_raw_content":
            extraction_status = "blocked_missing_content"
        elif source_status in {"extraction_retry_exhausted", "retry_exhausted"}:
            extraction_status = "retry_exhausted"
        elif evidence.is_processed or source_status in COMPLETED_SOURCE_ITEM_STATUSES:
            extraction_status = "completed"
        elif known_missing_content:
            extraction_status = "blocked_missing_content"

        if extraction_status == "not_applicable":
            object_status = "not_applicable"
        elif extraction_status == "blocked_missing_content":
            object_status = "blocked"
        elif extraction_status == "completed" and source_status in {
            "rejected_adjacent",
            "rejected_irrelevant",
        }:
            object_status = "quarantined"
        elif extraction_status == "completed":
            object_status = "completed"
        else:
            object_status = "pending"

        representation = str(metadata.get("representation") or "")
        if not is_media:
            cleanup_status = "not_applicable"
        elif metadata.get("raw_media_persisted") is False:
            cleanup_status = "completed"
        elif representation in {"caption_transcript", "manual_transcript"}:
            cleanup_status = "not_required"
        else:
            cleanup_status = "completed"

        now = datetime.now(UTC)
        return {
            "content_status": (
                "missing"
                if known_missing_content or not evidence.raw_content_ref
                else "completed"
            ),
            "transcript_status": (
                "completed"
                if evidence.source_item_type in TRANSCRIPT_EVIDENCE_TYPES
                else "not_applicable"
            ),
            "extraction_status": extraction_status,
            "investment_object_status": object_status,
            "cleanup_status": cleanup_status,
            "extraction_attempt_count": (1 if legacy_degraded else 0),
            "next_extraction_attempt_at": (now if legacy_degraded else None),
            "extraction_completed_at": (
                now if extraction_status in {"completed", "not_applicable"} else None
            ),
            "persisted_object_count": 0,
            "history_json": [],
            "created_at": now,
            "updated_at": now,
        }

    @staticmethod
    def _append_history(
        state: EvidenceProcessingState,
        *,
        stage: str,
        status: str,
        message: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        event = {
            "stage": stage,
            "status": status,
            "created_at": datetime.now(UTC).isoformat(),
        }
        if message:
            event["message"] = message
        if detail:
            event["detail"] = detail
        state.history_json = [*(state.history_json or []), event][-100:]
