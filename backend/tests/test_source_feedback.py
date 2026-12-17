from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from investos.models.catalog import (
    SourceClaimRecord,
    SourceProfile,
    SourceTrustProfile,
    SourceValueProfile,
)
from investos.models.evidence import RawEvidence, SourceItem
from investos.models.knowledge import Claim, Fact
from investos.models.source import Source, SourceQualitySegment
from investos.schemas.source import (
    SourceClaimBatchAssessmentCreate,
    SourceClaimBatchAssessmentResponse,
    SourceCreate,
)
from investos.services.graph import GraphService
from investos.services.operating_state import OperatingStateService
from investos.services.retrieval import RetrievalService
from investos.services.review import ReviewService
from investos.services.source import (
    NOTE_SOURCE_ITEM_TYPES,
    SOURCE_FEEDBACK_LESSON_TAG,
    SOURCE_FEEDBACK_LESSON_TYPE,
    SourceService,
)
from investos.services.source_assessment_state import LEGACY_UNAVAILABLE_ASSESSMENT
from investos.services.source_claim_policy import (
    source_claim_due_at,
    source_claim_due_at_sql,
    source_claim_priority,
)
from investos.services.source_learning import SourceLearningService
from tests.test_investor_workflows import source_records, workflow_session


async def test_source_learning_requires_extracted_material_and_keeps_trust_on_timeout(
    workflow_session, monkeypatch
):
    session = workflow_session
    raw, item = await source_records(session)
    source = await session.get(Source, raw.source_id)
    source.apply_operator_trust(True)
    reviewed_at = source.trust_reviewed_at
    request = AsyncMock(side_effect=TimeoutError("Assessment deadline"))
    monkeypatch.setattr("investos.services.source_learning.call_llm_json", request)
    service = SourceLearningService(session)
    assert (await service.learn_from_source(source_id=source.id))["reason"] == (
        "no_extracted_evidence"
    )
    request.assert_not_awaited()

    raw.is_processed = True
    item.processing_status = "processed"
    item.summary = "Attributable completed source summary."
    session.add(
        RawEvidence(
            source_id=source.id,
            source_item_type="news",
            title="Unprocessed newest headline",
        )
    )
    await session.flush()

    assert (await service.learn_from_source(source_id=source.id))["reason"] == (
        "assessment_unavailable"
    )
    prompt = request.await_args.kwargs["user_prompt"]
    assert item.summary in prompt
    assert "Unprocessed newest headline" not in prompt
    assert source.is_trusted and source.trust_origin == "operator"
    assert source.trust_reviewed_at == reviewed_at
    assert (
        await session.scalar(
            select(SourceTrustProfile).where(SourceTrustProfile.source_id == source.id)
        )
        is None
    )


async def test_correctness_outcomes_do_not_claim_calibration_or_correction(
    workflow_session,
):
    session = workflow_session
    raw, item = await source_records(session)
    clock = datetime.now(timezone.utc)
    for statement, outcome in (
        ("Output rises", "correct"),
        ("Costs fall", "incorrect"),
    ):
        claim = Claim(
            source_item_id=item.id,
            statement=statement,
            claim_type="forecast",
            confidence=0.7,
            tier="signal",
            importance="medium",
            directness="secondary",
            novelty="historical",
            contradiction_role="neutral",
        )
        session.add(claim)
        await session.flush()
        session.add(
            SourceClaimRecord(
                source_id=raw.source_id,
                claim_id=claim.id,
                claim_time=clock - timedelta(days=30),
                assessment=outcome,
                assessment_time=clock,
            )
        )
    await session.commit()

    history = await SourceService(session).recompute_source_performance(raw.source_id)
    trust = await session.scalar(
        select(SourceTrustProfile).where(SourceTrustProfile.source_id == raw.source_id)
    )
    assert history["accuracy_rate"] == 0.5
    assert trust.factual_reliability == "low"
    assert (
        trust.calibration == trust.correction_quality == trust.noise_ratio == "unknown"
    )
    assert trust.reliability_basis == "outcomes"
    assert (trust.outcome_claims, trust.outcome_accuracy) == (2, 0.5)
    # A level of accuracy is not a direction.
    assert trust.trust_trajectory == "unknown"

    # A later reading of the source's documents keeps the measured rating.
    review = {
        "specialization_domains": [],
        "known_weaknesses": [],
        "factual_reliability": "very_high",
        "noise_ratio": "clean",
        "trust_trajectory": "stable",
        "idea_generation_value": "medium",
        "timing_value": "medium",
        "portfolio_relevance_value": "medium",
        "specificity": "moderate",
        "originality": "occasional_original",
        "quality_score": 0.6,
        "originality_score": 0.5,
        "timing_usefulness": 0.5,
        "trust_reasoning": "Clear, specific reporting.",
    }
    source = await session.get(Source, raw.source_id)
    await SourceLearningService(session)._upsert_source_profiles(source, review, 3)
    await session.flush()
    assert trust.factual_reliability == "low"
    assert trust.reliability_basis == "outcomes"
    assert trust.noise_ratio == "clean"


async def test_a_reviewed_source_says_its_rating_comes_from_its_documents(
    workflow_session,
):
    session = workflow_session
    raw, _item = await source_records(session)
    review = {
        "specialization_domains": [],
        "known_weaknesses": [],
        "factual_reliability": "high",
        "noise_ratio": "moderate",
        "trust_trajectory": "stable",
        "idea_generation_value": "medium",
        "timing_value": "medium",
        "portfolio_relevance_value": "medium",
        "specificity": "moderate",
        "originality": "occasional_original",
        "quality_score": 0.6,
        "originality_score": 0.5,
        "timing_usefulness": 0.5,
        "trust_reasoning": "Clear, specific reporting.",
    }
    source = await session.get(Source, raw.source_id)
    await SourceLearningService(session)._upsert_source_profiles(source, review, 3)
    await session.flush()
    trust = await session.scalar(
        select(SourceTrustProfile).where(SourceTrustProfile.source_id == raw.source_id)
    )
    assert (trust.factual_reliability, trust.reliability_basis) == (
        "high",
        "document_review",
    )
    assert trust.outcome_claims is None


async def test_documented_legacy_assessment_failure_is_excluded_without_erasing_history(
    workflow_session,
):
    session = workflow_session
    raw, item = await source_records(session)
    source = await session.get(Source, raw.source_id)
    source.apply_operator_trust(True)
    clock = datetime.now(timezone.utc)
    note = (
        LEGACY_UNAVAILABLE_ASSESSMENT
        + " User feedback observed: 1 useful, 0 not useful."
    )
    trust = SourceTrustProfile(
        source_id=source.id,
        factual_reliability="medium",
        calibration="calibrated",
        correction_quality="slow_corrects",
        noise_ratio="moderate",
        trust_trajectory="stable",
    )
    fact = Fact(
        source_item_id=item.id,
        statement="The cited document reports a production schedule.",
        fact_type="operational",
        confidence=0.8,
        tier="hard_fact",
        importance="medium",
        directness="primary",
        novelty="historical",
        contradiction_role="neutral",
    )
    session.add_all(
        [
            SourceProfile(
                source_id=source.id,
                first_tracked_at=clock,
                active_since=clock,
                trust_trajectory="stable",
                notes=note,
            ),
            trust,
            SourceValueProfile(
                source_id=source.id,
                idea_generation_value="medium",
                timing_value="medium",
                portfolio_relevance_value="low",
                specificity="moderate",
                originality="occasional_original",
            ),
            SourceQualitySegment(
                source_id=source.id, notes=note, quality_score=0.6, last_evaluated=clock
            ),
            fact,
        ]
    )
    await session.commit()

    catalog = next(
        row
        for row in await SourceService(session).list_sources()
        if row["id"] == source.id
    )
    assert catalog["is_trusted"] and catalog["trust_origin"] == "operator"
    assert catalog["trust_profile"] is None
    assert catalog["value_profile"] is None
    assert catalog["quality_segments"] == []
    assert await OperatingStateService(session)._source_trust_summary(source.id) is None
    detail = await GraphService(session).get_node_detail(
        node_type="source", node_id=str(source.id)
    )
    assert detail.properties.get("factual_reliability") is None
    assert detail.properties.get("timing_value") is None
    cited = (await RetrievalService(session)._load_nodes([fact.id]))[0]["source"]
    assert cited["is_trusted"] and cited["trust_profile"] is None
    assert cited["quality"] is None and cited["value_profile"] is None
    assert trust.calibration == "calibrated"


def test_source_feedback_lesson_payload_preserves_user_signal():
    evidence_id = uuid4()
    source = SimpleNamespace(name="Primary NAND tracker", source_type="analyst")
    evidence = SimpleNamespace(
        id=evidence_id,
        title="HBM demand revision",
        url="https://example.com/hbm",
    )
    payload = SourceService._feedback_lesson_payload(
        evidence=evidence,
        source=source,
        feedback={
            "rating": "not_useful",
            "note": "Repeats old memory-price chatter without direct channel evidence.",
            "context": "source_workspace",
            "flagged_at": "2026-06-17T12:00:00+00:00",
        },
    )

    assert payload["lesson_type"] == SOURCE_FEEDBACK_LESSON_TYPE
    assert payload["title"] == "Source feedback: Primary NAND tracker was not useful"
    assert f"{SOURCE_FEEDBACK_LESSON_TAG}={evidence_id}" in payload["summary"]
    assert "Repeats old memory-price chatter" in payload["summary"]
    assert "Down-rank similar evidence" in payload["summary"]
    assert payload["applicable_regimes"] == [
        "source_feedback",
        "not_useful",
        "analyst",
    ]


def test_feedback_summary_returns_linked_lesson_metadata():
    evidence = SimpleNamespace(
        id=uuid4(),
        title="Useful HBM primary data",
        url=None,
        source_item_type="research_note",
        created_at=datetime(2026, 6, 17, tzinfo=timezone.utc),
    )
    source = SimpleNamespace(
        id=uuid4(), name="Manual Research Inbox", source_type="manual"
    )
    lesson_id = uuid4()

    summary = SourceService._feedback_summary(
        evidence,
        source,
        {
            "rating": "useful",
            "note": "This had the missing direct mechanism.",
            "context": "source_workspace",
            "flagged_at": "2026-06-17T12:00:00+00:00",
            "lesson_id": str(lesson_id),
            "lesson_title": "Source feedback: Manual Research Inbox was useful",
        },
    )

    assert summary["lesson_id"] == str(lesson_id)
    assert (
        summary["lesson_title"] == "Source feedback: Manual Research Inbox was useful"
    )
    assert summary["flagged_at"] == datetime(2026, 6, 17, 12, tzinfo=timezone.utc)


def test_youtube_manual_transcript_keeps_specific_origin_label():
    source = SimpleNamespace(source_type="youtube")
    evidence = SimpleNamespace(
        metadata_json={
            "origin": "source_workspace",
            "media_source_type": "youtube",
            "video_url": "https://www.youtube.com/watch?v=abc123",
        },
        source_item_type="manual_transcript",
        url=None,
    )

    origin = SourceService._evidence_origin_summary(evidence, source)

    assert "manual_transcript" in NOTE_SOURCE_ITEM_TYPES
    assert "video_notes" in NOTE_SOURCE_ITEM_TYPES
    assert origin["origin_kind"] == "manual"
    assert origin["origin_label"] == "Manual YouTube transcript"
    assert origin["origin_detail"] == "https://www.youtube.com/watch?v=abc123"


def test_video_notes_keep_specific_origin_label():
    source = SimpleNamespace(source_type="manual")
    evidence = SimpleNamespace(
        metadata_json={
            "origin": "source_workspace",
            "media_source_type": "youtube",
        },
        source_item_type="video_notes",
        url="https://www.youtube.com/watch?v=def456",
    )

    origin = SourceService._evidence_origin_summary(evidence, source)

    assert origin["origin_kind"] == "manual"
    assert origin["origin_label"] == "YouTube video notes"
    assert origin["origin_detail"] == "https://www.youtube.com/watch?v=def456"


def test_local_audio_transcript_keeps_extraction_origin_label():
    source = SimpleNamespace(source_type="youtube")
    evidence = SimpleNamespace(
        metadata_json={
            "trigger": "manual_youtube_ingest",
            "ingest_mode": "local_audio_transcription",
            "video_id": "dQw4w9WgXcQ",
        },
        source_item_type="video_audio_transcript",
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    )

    origin = SourceService._evidence_origin_summary(evidence, source)

    assert origin["origin_kind"] == "manual"
    assert origin["origin_label"] == "Local YouTube audio transcript"
    assert origin["origin_detail"] == "dQw4w9WgXcQ"


@pytest.mark.asyncio
async def test_create_source_returns_hydrated_response_without_lazy_relationships():
    class FakeSession:
        def add(self, source):
            if source.id is None:
                source.id = uuid4()

        async def commit(self):
            pass

        async def refresh(self, _source):
            pass

    class Service(SourceService):
        async def _find_duplicate_source(self, **_kwargs):
            return None

        async def _source_response_by_id(self, source_id):
            return {
                "id": source_id,
                "name": "ExampleFinance",
                "source_type": "youtube",
                "url": "https://www.youtube.com/@ExampleFinance",
                "description": "Transcript source",
                "is_trusted": True,
                "origin": {
                    "origin_kind": "manual",
                    "origin_label": "YouTube transcript source",
                    "origin_detail": "Transcript based.",
                },
                "evidence_count": 0,
                "trust_profile": None,
                "value_profile": None,
                "quality_segments": [],
                "performance_history": [],
                "recent_items": [],
                "created_at": datetime(2026, 7, 6, tzinfo=timezone.utc),
                "updated_at": datetime(2026, 7, 6, tzinfo=timezone.utc),
            }

    result = await Service(FakeSession()).create_source(
        SourceCreate(
            name="ExampleFinance",
            source_type="youtube",
            url="https://www.youtube.com/@ExampleFinance",
            description="Transcript source",
            is_trusted=True,
        )
    )

    assert isinstance(result, dict)
    assert result["source_type"] == "youtube"
    assert result["quality_segments"] == []
    assert result["origin"]["origin_label"] == "YouTube transcript source"


@pytest.mark.asyncio
async def test_create_source_duplicate_can_adopt_clearer_manual_name():
    existing = Source(
        id=uuid4(),
        name="Example",
        source_type="youtube",
        url="https://www.youtube.com/@ExampleFinance",
        description=None,
        is_trusted=False,
    )

    class FakeSession:
        async def commit(self):
            pass

        async def refresh(self, _source):
            pass

    class Service(SourceService):
        async def _find_duplicate_source(self, **_kwargs):
            return existing

        async def _source_response_by_id(self, source_id):
            return {
                "id": source_id,
                "name": existing.name,
                "source_type": existing.source_type,
                "url": existing.url,
                "description": existing.description,
                "is_trusted": existing.is_trusted,
                "origin": {
                    "origin_kind": "manual",
                    "origin_label": "YouTube transcript source",
                    "origin_detail": "Transcript based.",
                },
                "evidence_count": 0,
                "trust_profile": None,
                "value_profile": None,
                "quality_segments": [],
                "performance_history": [],
                "recent_items": [],
                "created_at": datetime(2026, 7, 6, tzinfo=timezone.utc),
                "updated_at": datetime(2026, 7, 6, tzinfo=timezone.utc),
            }

    result = await Service(FakeSession()).create_source(
        SourceCreate(
            name="ExampleFinance",
            source_type="youtube",
            url="https://www.youtube.com/@ExampleFinance",
            description="Transcript source",
            is_trusted=True,
        )
    )

    assert result["name"] == "ExampleFinance"
    assert existing.description == "Transcript source"
    assert existing.is_trusted is True
    assert existing.trust_origin == "operator"


def test_learned_trust_cannot_silently_replace_operator_choice():
    source = Source(
        name="Example Research",
        source_type="analyst",
        is_trusted=False,
    )
    source.apply_operator_trust(True)

    source.apply_learned_trust(
        False,
        reason="Later outcomes show a degrading reliability trajectory.",
    )

    assert source.is_trusted is True
    assert source.trust_origin == "operator"
    assert source.trust_review_status == "change_recommended"
    assert "degrading" in (source.trust_review_reason or "")


def test_learned_source_can_be_demoted_by_later_assessment():
    source = Source(
        name="Example Research",
        source_type="analyst",
        is_trusted=True,
        trust_origin="learned",
    )

    source.apply_learned_trust(False, reason="Later claims did not hold up.")

    assert source.is_trusted is False
    assert source.trust_origin == "learned"
    assert source.trust_review_status == "current"


@pytest.mark.asyncio
async def test_source_merge_keeps_latest_operator_choice_and_flags_conflict():
    older = datetime(2026, 7, 1, tzinfo=timezone.utc)
    newer = older + timedelta(days=1)
    trusted = Source(
        id=uuid4(),
        name="Example Research",
        source_type="analyst",
        is_trusted=True,
        trust_origin="operator",
        trust_reviewed_at=older,
        created_at=older,
        updated_at=older,
    )
    untrusted = Source(
        id=uuid4(),
        name="Example Research Duplicate",
        source_type="analyst",
        is_trusted=False,
        trust_origin="operator",
        trust_reviewed_at=newer,
        created_at=newer,
        updated_at=newer,
    )

    class EmptyResult:
        def scalar_one_or_none(self):
            return None

        def scalars(self):
            return self

        def all(self):
            return []

    class FakeSession:
        def __init__(self):
            self.deleted = []

        async def execute(self, _statement):
            return EmptyResult()

        def add(self, _value):
            pass

        async def delete(self, value):
            self.deleted.append(value)

        async def flush(self):
            pass

    canonical = await SourceService(FakeSession())._merge_source_group(
        [trusted, untrusted]
    )

    assert canonical.is_trusted is False
    assert canonical.trust_origin == "operator"
    assert canonical.trust_review_status == "change_recommended"
    assert "Conflicting operator trust choices" in (canonical.trust_review_reason or "")


def test_source_learning_adjusts_quality_from_user_feedback():
    evaluation = {
        "source_type": "web_research",
        "specialization_domains": [],
        "known_weaknesses": [],
        "factual_reliability": "medium",
        "calibration": "calibrated",
        "correction_quality": "slow_corrects",
        "noise_ratio": "moderate",
        "trust_trajectory": "stable",
        "idea_generation_value": "medium",
        "timing_value": "medium",
        "portfolio_relevance_value": "medium",
        "specificity": "moderate",
        "originality": "occasional_original",
        "quality_score": 0.6,
        "originality_score": 0.5,
        "timing_usefulness": 0.5,
        "should_promote_to_trusted": True,
        "trust_reasoning": "Initial source evaluation.",
    }

    adjusted = SourceLearningService._apply_feedback_adjustment(
        evaluation,
        {"useful": 0, "not_useful": 3},
    )

    assert adjusted["quality_score"] < evaluation["quality_score"]
    assert adjusted["originality_score"] < evaluation["originality_score"]
    assert adjusted["timing_usefulness"] < evaluation["timing_usefulness"]
    assert adjusted["should_promote_to_trusted"] is False
    assert adjusted["noise_ratio"] == "noisy"
    assert adjusted["trust_trajectory"] == "degrading"
    assert "0 useful, 3 not useful" in adjusted["trust_reasoning"]


def test_source_performance_history_payload_scores_assessed_claims():
    claim_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assessment_time = datetime(2026, 6, 1, tzinfo=timezone.utc)
    records = [
        SimpleNamespace(
            assessment="correct",
            assessment_time=assessment_time,
            claim_time=claim_time,
            horizon_days=60,
            notes="Primary source call with original channel work.",
        ),
        SimpleNamespace(
            assessment="partially_correct",
            assessment_time=assessment_time,
            claim_time=claim_time,
            horizon_days=90,
            notes="Direction right, magnitude overstated.",
        ),
        SimpleNamespace(
            assessment="incorrect",
            assessment_time=assessment_time,
            claim_time=claim_time,
            horizon_days=30,
            notes="Missed the demand inflection.",
        ),
        SimpleNamespace(
            assessment="pending",
            assessment_time=None,
            claim_time=claim_time,
            horizon_days=None,
            notes=None,
        ),
    ]

    payload = SourceService._performance_history_payload(records)

    assert payload is not None
    assert payload["total_claims"] == 3
    assert payload["correct_claims"] == 1
    assert payload["incorrect_claims"] == 1
    assert payload["accuracy_rate"] == 0.5
    assert payload["originality_rate"] == 0.3333
    assert payload["timing_score"] == 0.5


def test_source_performance_history_labels_reliability():
    assert SourceService._performance_reliability_label(0.86) == "very_high"
    assert SourceService._performance_reliability_label(0.62) == "medium"
    assert SourceService._performance_reliability_label(0.30) == "very_low"


def test_a_few_checked_claims_do_not_make_a_source_very_reliable():
    label = SourceService._performance_reliability_label
    expected = SourceService.expected_accuracy
    # Two of two correct: the next claim is expected to hold up 3 times in 4.
    assert expected(1.0, 2) == 0.75
    assert label(expected(1.0, 2)) == "high"
    assert label(expected(1.0, 3)) == "high"
    # A long record earns the top label; the estimate nears the observed rate.
    assert label(expected(1.0, 20)) == "very_high"
    assert abs(expected(0.84, 111) - 0.84) < 0.01
    assert label(expected(0.0, 2)) == "very_low"


def test_source_claim_review_due_time_uses_claim_horizon_policy():
    claim_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
    record = SimpleNamespace(claim_time=claim_time, horizon_days=None)
    tactical_claim = SimpleNamespace(
        target_horizon="tactical", stale_after=None, valid_until=None
    )
    strategic_claim = SimpleNamespace(
        target_horizon="strategic", stale_after=None, valid_until=None
    )
    explicit_record = SimpleNamespace(claim_time=claim_time, horizon_days=5)
    stale_claim = SimpleNamespace(
        target_horizon="visionary",
        stale_after=datetime(2026, 2, 1, tzinfo=timezone.utc),
        valid_until=None,
    )
    dated_claim = SimpleNamespace(
        target_horizon="visionary",
        stale_after=datetime(2026, 2, 1, tzinfo=timezone.utc),
        valid_until=datetime(2021, 12, 31, tzinfo=timezone.utc),
    )

    assert ReviewService._source_claim_due_at(record, tactical_claim) == datetime(
        2026, 1, 8, tzinfo=timezone.utc
    )
    assert ReviewService._source_claim_due_at(record, strategic_claim) == datetime(
        2026, 1, 31, tzinfo=timezone.utc
    )
    assert ReviewService._source_claim_due_at(explicit_record, stale_claim) == datetime(
        2026, 1, 6, tzinfo=timezone.utc
    )
    assert ReviewService._source_claim_due_at(record, stale_claim) == datetime(
        2026, 2, 1, tzinfo=timezone.utc
    )
    assert ReviewService._source_claim_due_at(record, dated_claim) == claim_time


def test_late_discovery_keeps_target_but_review_starts_at_recording_and_honors_retry():
    from investos.services.source_claim_policy import (
        source_claim_next_review_at,
        source_claim_review_target,
    )

    target = datetime(2026, 10, 29, tzinfo=timezone.utc)
    discovered = datetime(2026, 11, 8, 22, 19, tzinfo=timezone.utc)
    retry = datetime(2026, 11, 10, 17, tzinfo=timezone.utc)
    record = SimpleNamespace(claim_time=target, next_assessment_at=retry)
    claim = SimpleNamespace(
        valid_until=target, ingest_time=discovered, created_at=discovered
    )
    assert source_claim_review_target(record, claim) == target
    assert ReviewService._source_claim_due_at(record, claim) == discovered
    assert source_claim_next_review_at(record, claim) == retry


async def test_source_claim_query_matches_due_policy_across_calendar_boundaries(
    workflow_session,
):
    session = workflow_session
    await session.execute(text("SET LOCAL TIME ZONE 'America/Chicago'"))
    raw, item = await source_records(session)
    recorded_at = datetime(2026, 3, 7, 18, tzinfo=timezone.utc)
    target = recorded_at + timedelta(days=9)
    stale_after = recorded_at + timedelta(days=11)
    later_ingest = recorded_at + timedelta(days=15)
    cases = (
        (target, stale_after, "visionary", 5, recorded_at, target),
        (
            None,
            stale_after,
            "visionary",
            5,
            recorded_at,
            recorded_at + timedelta(days=5),
        ),
        (None, stale_after, "tactical", None, recorded_at, stale_after),
        (None, None, " Tactical ", 0, recorded_at, recorded_at + timedelta(days=7)),
        (None, None, "legacy", None, recorded_at, recorded_at + timedelta(days=30)),
        (target, stale_after, "tactical", None, later_ingest, later_ingest),
    )
    for index, (valid_until, stale, horizon, days, ingest, expected) in enumerate(
        cases
    ):
        claim = Claim(
            source_item_id=item.id,
            statement=f"Synthetic date policy case {index}",
            claim_type="forecast",
            confidence=0.7,
            tier="signal",
            importance="medium",
            directness="secondary",
            novelty="historical",
            contradiction_role="neutral",
            valid_until=valid_until,
            stale_after=stale,
            target_horizon=horizon,
            ingest_time=ingest,
            created_at=recorded_at,
        )
        session.add(claim)
        await session.flush()
        record = SourceClaimRecord(
            source_id=raw.source_id,
            claim_id=claim.id,
            claim_time=recorded_at,
            assessment="pending",
            horizon_days=days,
        )
        session.add(record)
        await session.flush()
        actual = await session.scalar(
            select(source_claim_due_at_sql())
            .select_from(SourceClaimRecord)
            .join(Claim, SourceClaimRecord.claim_id == Claim.id)
            .where(SourceClaimRecord.id == record.id)
        )
        assert actual == source_claim_due_at(record, claim) == expected


@pytest.mark.parametrize("retry", [False, True], ids=["fresh", "retry"])
async def test_source_claim_batches_limit_due_records_only(
    workflow_session, monkeypatch, retry
):
    session = workflow_session
    raw, item = await source_records(session)
    clock = datetime.now(timezone.utc)
    claim_time = clock - timedelta(days=60)
    records = []
    for index, target in enumerate(
        (clock + timedelta(days=10), clock - timedelta(days=1))
    ):
        recorded_at = claim_time + timedelta(days=index)
        claim = Claim(
            source_item_id=item.id,
            statement=f"Synthetic output forecast {index}",
            claim_type="forecast",
            claim_kind="forecast",
            confidence=0.7,
            tier="signal",
            importance="medium",
            directness="secondary",
            novelty="historical",
            contradiction_role="neutral",
            valid_until=target,
            ingest_time=recorded_at,
            created_at=recorded_at,
        )
        session.add(claim)
        await session.flush()
        record = SourceClaimRecord(
            source_id=raw.source_id,
            claim_id=claim.id,
            claim_time=recorded_at,
            assessment="pending",
            assessment_attempt_count=int(retry),
            next_assessment_at=(clock - timedelta(hours=2 - index) if retry else None),
        )
        session.add(record)
        records.append(record)
    await session.flush()

    source_service = SourceService(session)
    proposal = AsyncMock(return_value=None)
    monkeypatch.setattr(source_service, "propose_claim_assessment", proposal)
    result = await source_service.assess_due_source_claims(
        apply=False, limit=1, scan_limit=2
    )
    assert result["due"] == 1
    proposal.assert_awaited_once_with(
        claim_record_id=records[1].id, apply=False, min_confidence=0.75
    )

    monkeypatch.setattr("investos.services.review.SOURCE_CLAIM_REVIEW_LIMIT", 1)
    generated = []
    await ReviewService(session)._queue_source_claim_assessments(generated)
    assert [item.item_id for item in generated] == [records[1].id]


def test_source_claim_review_copy_is_specific_and_actionable():
    service = ReviewService(session=None)
    item = SimpleNamespace(
        item_type="source_claim_record",
        review_domain="investment",
        trigger_reason="Pending source claim due for outcome assessment: HBM demand raises NAND mix.",
        created_at=datetime(2026, 2, 10, tzinfo=timezone.utc),
        coverage_weakness=0.0,
        contradiction_pressure=0.0,
        thesis_drift=0.0,
        catalyst_proximity=0.0,
    )
    ctx = {
        "label": "Memory Channel: HBM demand raises NAND mix",
        "source_name": "Memory Channel",
        "claim_statement": "HBM demand raises NAND mix and improves MEMB/MEMA pricing power.",
        "claim_time": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "claim_due_at": datetime(2026, 1, 31, tzinfo=timezone.utc),
        "claim_horizon": "strategic",
        "claim_ticker": "MEMB",
        "is_original_claim": True,
    }

    summary = service._why_now_summary(item, ctx)
    next_action = service._next_action(item, ctx)
    tags = service._signal_tags(item, ctx)

    assert "Memory Channel made the claim" in summary
    assert "HBM demand raises NAND mix" in summary
    assert "this source's track record" in summary
    assert "mark the claim correct" in next_action
    assert tags == ["source track record", "strategic", "MEMB", "original claim"]


def test_source_claim_auto_assessment_sanitizes_evidence_and_confidence():
    allowed_id = uuid4()
    rogue_id = uuid4()
    proposal = SourceService._sanitize_claim_assessment_proposal(
        {
            "assessment": "correct",
            "confidence": 0.92,
            "rationale": "Later evidence directly confirmed the claim.",
            "limitations": "Magnitude was approximate.",
            "assessment_evidence_ids": [str(allowed_id), str(rogue_id), "not-a-uuid"],
        },
        allowed_evidence_ids={allowed_id},
        min_confidence=0.8,
    )

    assert proposal["assessment"] == "correct"
    assert proposal["confidence"] == 0.92
    assert proposal["assessment_evidence"] == [allowed_id]
    assert proposal["should_apply"] is True

    low_confidence = SourceService._sanitize_claim_assessment_proposal(
        {
            "assessment": "incorrect",
            "confidence": 0.45,
            "rationale": "Contradicted.",
            "limitations": "",
            "assessment_evidence_ids": [str(allowed_id)],
        },
        allowed_evidence_ids={allowed_id},
        min_confidence=0.8,
    )
    assert low_confidence["should_apply"] is False

    unsupported = SourceService._sanitize_claim_assessment_proposal(
        {
            "assessment": "correct",
            "confidence": 0.95,
            "rationale": "Claims support it.",
            "limitations": "",
            "assessment_evidence_ids": [],
        },
        allowed_evidence_ids={allowed_id},
        min_confidence=0.8,
    )
    assert unsupported["should_apply"] is False


def test_source_claim_auto_assessment_notes_preserve_source_claim_and_evidence():
    evidence_id = uuid4()
    source = SimpleNamespace(name="Memory Channel", source_type="analyst")
    claim = SimpleNamespace(statement="HBM demand raises NAND pricing power.")
    notes = SourceService._claim_assessment_notes(
        proposal={
            "assessment": "partially_correct",
            "confidence": 0.81,
            "rationale": "Direction was right but timing lagged.",
            "limitations": "Only one later source tested the timing.",
            "assessment_evidence": [evidence_id],
        },
        source=source,
        claim=claim,
        evidence_lookup={
            evidence_id: {
                "node_type": "fact",
                "text": "NAND pricing improved after HBM allocation tightened supply.",
            }
        },
    )

    assert "Auto-assessed by source outcome assessor" in notes
    assert "source=Memory Channel" in notes
    assert "claim=HBM demand raises NAND pricing power" in notes
    assert "assessment=partially_correct" in notes
    assert f"fact:{evidence_id}" in notes


def test_source_claim_followup_query_searches_for_the_claim_itself():
    record = SimpleNamespace(
        ticker="MEMB",
        claim_time=datetime(2026, 1, 10, tzinfo=timezone.utc),
    )
    claim = SimpleNamespace(statement="HBM demand will tighten NAND supply by Q2.")

    query = SourceService._source_claim_followup_query(record, claim)

    assert query == "HBM demand will tighten NAND supply by Q2."
    # Search engines given instructions returned sign-in pages and forums.
    assert "Find later" not in query


@pytest.mark.asyncio
async def test_source_claim_followup_research_uses_existing_research_path(monkeypatch):
    evidence_id = uuid4()
    captured = {}

    async def fake_run_ad_hoc_request(self, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            started=True,
            reason="ok",
            evidence_id=evidence_id,
            processed=False,
            query=kwargs["query"],
            title=kwargs["title"],
        )

    monkeypatch.setattr(
        "investos.services.research.ResearchService.run_ad_hoc_request",
        fake_run_ad_hoc_request,
    )

    class CompanyNames:
        async def scalar(self, statement):
            return "Memory Example Corp"

    service = SourceService(session=CompanyNames())
    record = SimpleNamespace(
        id=uuid4(),
        source_id=uuid4(),
        ticker="MEMA",
        domain="memory",
        sector="semiconductors",
        regime="ai_infrastructure",
        claim_time=datetime(2026, 1, 10, tzinfo=timezone.utc),
    )
    claim = SimpleNamespace(
        id=uuid4(), statement="HBM demand tightens NAND supply and lifts MEMA margins."
    )

    result = await service._run_source_claim_followup_research(
        record=record,
        claim=claim,
        query="Find direct later evidence for MEMA NAND margin impact.",
    )

    assert result["started"] is True
    assert result["evidence_id"] == evidence_id
    assert captured["source_item_type"] == "source_claim_followup"
    assert captured["process_after_ingest"] is False
    assert captured["metadata_json"]["trigger"] == "source_claim_assessment_followup"
    assert captured["metadata_json"]["source_claim_record_id"] == str(record.id)
    assert captured["metadata_json"]["claim_id"] == str(claim.id)
    assert captured["metadata_json"]["ticker"] == "MEMA"
    # The search names the company, which a bare ticker leaves ambiguous.
    assert captured["metadata_json"]["subject_name"] == "Memory Example Corp"


@pytest.mark.asyncio
async def test_source_claim_attempt_persists_retry_and_json_safe_research_trace():
    class FakeSession:
        def __init__(self):
            self.commits = 0

        async def commit(self):
            self.commits += 1

    session = FakeSession()
    service = SourceService(session=session)
    evidence_id = uuid4()
    record = SimpleNamespace(
        assessment_attempt_count=0,
        last_assessment_attempt_at=None,
        next_assessment_at=None,
        assessment_metadata=None,
    )

    await service._record_claim_assessment_attempt(
        record=record,
        result={
            "assessment": "indeterminate",
            "confidence": 0.35,
            "rationale": "Later evidence is adjacent but does not test the claim.",
            "limitations": "No direct outcome evidence.",
            "recommended_research_query": "Find direct later primary evidence.",
            "research_followup": {
                "started": True,
                "evidence_id": evidence_id,
            },
        },
        retry_hours=36,
    )

    assert session.commits == 1
    assert record.assessment_attempt_count == 1
    assert record.next_assessment_at > record.last_assessment_attempt_at
    assert (
        record.next_assessment_at - record.last_assessment_attempt_at
    ).total_seconds() == 36 * 3600
    assert record.assessment_metadata["attempt_count"] == 1
    assert record.assessment_metadata["research_followup"]["evidence_id"] == str(
        evidence_id
    )


@pytest.mark.asyncio
async def test_source_claim_attempt_keeps_the_record_history():
    class FakeSession:
        async def commit(self):
            pass

    superseded = {"assessment": "correct", "reason": "Its own document."}
    record = SimpleNamespace(
        assessment_attempt_count=1,
        last_assessment_attempt_at=None,
        next_assessment_at=None,
        assessment_metadata={
            "superseded_verdict": superseded,
            "attempt_count": 1,
            "rationale": "Earlier attempt.",
        },
    )

    await SourceService(session=FakeSession())._record_claim_assessment_attempt(
        record=record,
        result={"assessment": "indeterminate", "rationale": "Still unsettled."},
        retry_hours=24,
    )

    assert record.assessment_metadata["superseded_verdict"] == superseded
    assert record.assessment_metadata["attempt_count"] == 2
    assert record.assessment_metadata["rationale"] == "Still unsettled."


def test_source_claim_batch_contract_exposes_queue_state_and_bounds():
    payload = SourceClaimBatchAssessmentCreate(
        scan_limit=750,
        retry_hours=48,
        research_missing_evidence=True,
    )
    response = SourceClaimBatchAssessmentResponse(
        scanned=500,
        due=3,
        eligible=497,
        deferred=6,
        proposed=3,
        applied=0,
    )

    assert payload.scan_limit == 750
    assert payload.retry_hours == 48
    assert response.eligible == 497
    assert response.deferred == 6


@pytest.mark.asyncio
async def test_source_claim_batch_dry_run_is_read_only_and_does_not_launch_research():
    record = SimpleNamespace(
        id=uuid4(),
        claim_time=datetime(2025, 1, 1, tzinfo=timezone.utc),
        horizon_days=30,
    )
    claim = SimpleNamespace(
        id=uuid4(),
        target_horizon="strategic",
        stale_after=None,
    )

    class FakeResult:
        def __init__(self, *, scalar=None, rows=None):
            self.scalar = scalar
            self.rows = rows or []

        def scalar_one(self):
            return self.scalar

        def all(self):
            return self.rows

    class FakeSession:
        def __init__(self):
            self.results = [
                FakeResult(scalar=4),
                FakeResult(rows=[(record, claim)]),
                FakeResult(rows=[]),
            ]
            self.commits = 0

        async def execute(self, _statement):
            return self.results.pop(0)

        async def commit(self):
            self.commits += 1

    session = FakeSession()
    service = SourceService(session=session)
    service.propose_claim_assessment = AsyncMock(
        return_value={
            "assessment": "indeterminate",
            "confidence": 0.0,
            "rationale": "No later evidence.",
            "limitations": "Needs follow-up.",
            "should_apply": False,
            "applied": False,
            "recommended_research_query": "Find later direct evidence.",
        }
    )
    service._run_source_claim_followup_research = AsyncMock()
    service._portfolio_claim_relevance = AsyncMock(
        return_value={
            claim.id: {
                "is_portfolio_relevant": True,
                "weight_pct": 12.5,
            }
        }
    )

    result = await service.assess_due_source_claims(
        apply=False,
        research_missing_evidence=True,
    )

    assert result["due"] == 1
    assert result["eligible"] == 1
    assert result["portfolio_relevant_eligible"] == 1
    assert result["selected_portfolio_relevant"] == 1
    assert result["deferred"] == 4
    assert session.commits == 0
    service._run_source_claim_followup_research.assert_not_awaited()


def test_source_claim_priority_uses_live_exposure_without_ticker_rules():
    now = datetime(2026, 7, 15, tzinfo=timezone.utc)
    record = SimpleNamespace(claim_time=datetime(2026, 6, 1, tzinfo=timezone.utc))
    claim = SimpleNamespace(importance="high", is_original=False)
    due_at = datetime(2026, 7, 1, tzinfo=timezone.utc)

    unrelated = source_claim_priority(record, claim, due_at, now)
    portfolio_linked = source_claim_priority(
        record,
        claim,
        due_at,
        now,
        portfolio_relevant=True,
        portfolio_weight_pct=18.0,
    )

    assert portfolio_linked > unrelated
    assert portfolio_linked - unrelated == pytest.approx(38.0)


def test_source_claim_label_candidates_cover_names_and_tickers_generically():
    candidates = SourceService._subject_label_candidates(
        "Memory Beta Inc. · MEMB (NASDAQ)"
    )

    assert "memory beta inc memb nasdaq" in candidates
    assert "memory beta inc" in candidates
    assert "memb" in candidates


def test_source_claim_batch_reserves_capacity_for_due_retries():
    fresh = [
        (
            SimpleNamespace(assessment_attempt_count=0),
            SimpleNamespace(id=f"fresh-{index}"),
            float(100 - index),
        )
        for index in range(5)
    ]
    retries = [
        (
            SimpleNamespace(assessment_attempt_count=2),
            SimpleNamespace(id=f"retry-{index}"),
            float(50 - index),
        )
        for index in range(3)
    ]

    selected = SourceService._select_fair_claim_batch(
        [*fresh, *retries],
        limit=4,
        retry_share=0.25,
    )

    selected_ids = [claim.id for _record, claim in selected]
    assert selected_ids[:3] == ["fresh-0", "fresh-1", "fresh-2"]
    assert selected_ids[3] == "retry-0"


async def test_legacy_calibration_and_correction_labels_are_kept_but_never_served(
    workflow_session,
):
    session = workflow_session
    raw, _item = await source_records(session)
    trust = SourceTrustProfile(
        source_id=raw.source_id,
        factual_reliability="high",
        calibration="calibrated",
        correction_quality="slow_corrects",
        noise_ratio="clean",
        trust_trajectory="stable",
    )
    session.add(trust)
    await session.commit()

    catalog = next(
        row
        for row in await SourceService(session).list_sources()
        if row["id"] == raw.source_id
    )
    assert catalog["trust_profile"]["factual_reliability"] == "high"
    assert "correction_quality" not in catalog["trust_profile"]
    assert "calibration" not in catalog["trust_profile"]
    # The stored row is untouched: hidden, not rewritten.
    assert trust.correction_quality == "slow_corrects"


def test_the_source_response_does_not_declare_unmeasured_trust_fields():
    from investos.schemas.source import SourceTrustSummary

    # A declared field is serialized as null even when the service omits it.
    assert "correction_quality" not in SourceTrustSummary.model_fields
    assert "calibration" not in SourceTrustSummary.model_fields


def _source_evaluation(*, source_type, promote):
    return {
        "source_type": source_type,
        "specialization_domains": [],
        "known_weaknesses": [],
        "factual_reliability": "high",
        "calibration": "unknown",
        "correction_quality": "unknown",
        "noise_ratio": "low",
        "trust_trajectory": "stable",
        "idea_generation_value": "medium",
        "timing_value": "medium",
        "portfolio_relevance_value": "medium",
        "specificity": "specific",
        "originality": "occasional_original",
        "quality_score": 0.7,
        "originality_score": 0.5,
        "timing_usefulness": 0.5,
        "should_promote_to_trusted": promote,
        "trust_reasoning": f"Review of documents: promote={promote}.",
    }


@pytest.mark.parametrize(
    ("source_type", "promote", "basis"),
    [
        ("official", False, "official_source"),
        ("official", True, "document_review"),
        ("news", True, "document_review"),
    ],
)
async def test_prophet_records_what_its_trust_in_a_source_rests_on(
    workflow_session, monkeypatch, source_type, promote, basis
):
    session = workflow_session
    raw, item = await source_records(session)
    source = await session.get(Source, raw.source_id)
    raw.is_processed = True
    item.processing_status = "processed"
    item.summary = "Attributable completed source summary."
    second = RawEvidence(
        source_id=source.id, source_item_type="news", title="Second", is_processed=True
    )
    session.add(second)
    await session.flush()
    session.add(
        SourceItem(
            source_id=source.id,
            raw_evidence_id=second.id,
            processing_status="processed",
            summary="Another completed summary.",
        )
    )
    await session.flush()
    service = SourceLearningService(session)
    monkeypatch.setattr(
        service,
        "_evaluate_source",
        AsyncMock(
            return_value=_source_evaluation(source_type=source_type, promote=promote)
        ),
    )

    assert (await service.learn_from_source(source_id=source.id))["learned"]

    assert source.is_trusted and source.trust_origin == "learned"
    assert source.trust_basis == basis
    assert source.trust_basis_note == f"Review of documents: promote={promote}."
    listed = next(
        row
        for row in await SourceService(session).list_sources()
        if row["id"] == source.id
    )
    assert listed["trust_basis"] == basis


def test_an_outcome_record_is_named_as_the_basis_and_cleared_on_demotion():
    source = Source(name="Example Research", source_type="analyst", is_trusted=False)

    source.apply_learned_trust(
        True,
        reason="Outcome history: 12 assessed claims, 71% weighted accuracy.",
        basis="outcome_record",
    )
    assert source.trust_basis == "outcome_record"
    assert "12 assessed claims" in (source.trust_basis_note or "")

    source.apply_learned_trust(False, reason="Later claims did not hold up.")
    assert source.trust_basis is None and source.trust_basis_note is None


def test_the_migration_rates_outcomes_as_the_service_does():
    import importlib.util
    from pathlib import Path as _Path

    path = next(
        _Path(__file__)
        .parents[1]
        .glob("alembic/versions/c3e5a7b9d1f2_source_reliability_basis.py")
    )
    spec = importlib.util.spec_from_file_location("reliability_basis", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sql = str(module.FROM_OUTCOMES)
    assert "(accuracy_rate * total_claims + 1) / (total_claims + 2)" in sql
    assert "total_claims >= 2" in sql
    for rate, name in (
        (0.85, "very_high"),
        (0.7, "high"),
        (0.55, "medium"),
        (0.4, "low"),
    ):
        assert f"WHEN rated.expected >= {rate} THEN '{name}'" in sql
        assert SourceService._performance_reliability_label(rate) == name
        assert SourceService._performance_reliability_label(rate - 0.001) != name
    assert SourceService.expected_accuracy(0.5, 4) == (0.5 * 4 + 1) / (4 + 2)
