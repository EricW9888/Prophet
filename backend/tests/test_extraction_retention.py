from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import fastjsonschema
import pytest
from sqlalchemy import select

from investos.models.entity import Entity
from investos.models.fundamental import FundamentalMetric
from investos.models.graph import Edge
from investos.models.knowledge import Claim, Event, Fact
from investos.models.market_setup import MarketSetupSignal
from investos.models.profile import Profile
from investos.workers.extraction import EXTRACTION_SCHEMA, ExtractionWorker
from tests.test_investor_workflows import workflow_session
from tests.test_source_relationships import source_fixture


def extraction_payload(subject):
    common = {
        "subject_name": subject,
        "subject_type": "entity",
        "entity_type": "company",
        "relationship_to_primary_subject": "direct",
        "event_time_raw": None,
        "target_horizon": "strategic",
        "horizon_reasoning": "Source observation",
        "supporting_quote": None,
    }
    observation = {
        **common,
        "confidence": 0.9,
        "tier": "source_fact",
        "importance": "medium",
        "contradiction_role": "neutral",
        "valid_until_raw": None,
    }
    metric = {
        "subject_name": subject,
        "ticker": None,
        "relationship_to_primary_subject": "direct",
        "value_text": "1 unit",
        "numeric_value": 1,
        "unit": "units",
        "currency": None,
        "period_label": None,
        "as_of_raw": None,
        "direction": None,
        "confidence": 0.9,
        "investment_relevance": "Reported operating measure",
        "next_test": "Compare the next source report",
    }
    return {
        "primary_subject": subject,
        "subject_type": "entity",
        "entity_type": "company",
        "summary": "Source reports multiple distinct operating observations.",
        "relevance_assessment": {
            "status": "relevant",
            "target_supported": True,
            "reason": "The source names this subject directly.",
            "supported_subjects": [subject],
        },
        "relationships": [],
        "events": [
            {
                **common,
                "title": f"Event {i}",
                "description": f"Event description {i}",
                "event_type": "operating_update",
                "importance": "high",
                "tier": "hard_fact",
            }
            for i in range(7)
        ],
        "facts": [
            {
                **observation,
                "statement": f"Reported operating observation {i}",
                "fact_type": "operating_update",
            }
            for i in range(11)
        ],
        "claims": [
            {
                **observation,
                "statement": f"Management expects operating change {i}",
                "claim_type": "management_expectation",
                # One claim has no kind (null): it is kept, unclassified.
                "claim_kind": "forecast" if i else None,
                # One claim does not say who made it: its origin is unknown.
                "claim_origin": (None if not i else "relayed" if i % 2 else "source"),
                "claimant": "Example Research analyst" if i % 2 else None,
                "sentiment": None,
            }
            for i in range(9)
        ],
        "fundamental_metrics": [
            {
                **metric,
                "metric_name": f"Operating metric {i}",
                "metric_family": "operating",
            }
            for i in range(14)
        ],
        "market_setup_signals": [
            {
                **metric,
                "signal_name": f"Market expectation {i}",
                "signal_family": "expectations",
                "setup_context": f"Source reports market expectation {i}",
                "actual_context": None,
                "price_reaction": None,
            }
            for i in range(10)
        ],
    }


@pytest.mark.parametrize("investment_objects", [False, True])
async def test_extraction_retains_all_generated_objects_through_database(
    workflow_session, monkeypatch, investment_objects
):
    subject = f"Synthetic operating company {uuid4().hex}"
    payload = extraction_payload(subject)
    for field in ("events", "facts", "claims"):
        payload[field][0]["event_time_raw"] = "June 2, 2026"
        payload[field][1]["event_time_raw"] = "June 3, 2026"
    payload["claims"][1]["valid_until_raw"] = "July 3, 2026"
    payload["claims"][2]["valid_until_raw"] = "July 2, 2026"
    for field in ("fundamental_metrics", "market_setup_signals"):
        payload[field][0]["as_of_raw"] = "June 2, 2026"
        payload[field][1]["as_of_raw"] = "June 3, 2026"
    # Keep the persistence reproducer within the old provider schema; investment
    # object representation limits are exercised independently below.
    if not investment_objects:
        payload["fundamental_metrics"] = []
        payload["market_setup_signals"] = []
    fastjsonschema.validate(EXTRACTION_SCHEMA, payload)
    for target in [
        "CoverageWorker.audit_subject_coverage",
        "SourceLearningService.learn_from_source",
        "OperatingLoopService.refresh_subject",
        "WatcherService.evaluate_new_evidence",
    ]:
        monkeypatch.setattr(f"investos.workers.extraction.{target}", AsyncMock())
    monkeypatch.setattr(
        "investos.workers.extraction.call_llm_json",
        AsyncMock(return_value=deepcopy(payload)),
    )
    session = workflow_session
    narrative = "An existing research synthesis about the company and its strategy."
    if investment_objects:
        entity = Entity(name=subject, entity_type="company")
        session.add(entity)
        await session.flush()
        session.add(
            Profile(
                subject_type="entity",
                subject_id=entity.id,
                executive_summary=narrative,
            )
        )
    evidence, item = await source_fixture(session, "Synthetic source observations")
    evidence.is_processed = False
    evidence.raw_content_ref = "synthetic/source.txt"
    evidence.public_time = datetime(2026, 6, 7, 14, tzinfo=UTC)
    evidence.ingest_time = datetime(2026, 6, 7, 14, 1, tzinfo=UTC)
    item.processing_status = "extraction_pending"
    worker = ExtractionWorker(session)
    worker.storage.get_object = AsyncMock(
        return_value=b"Synthetic source observations from June 2, 2026. A target is due July 2, 2026."
    )
    outcome = await worker.process_evidence(evidence.id)
    summary = await session.scalar(
        select(Profile.executive_summary)
        .join(Entity, Profile.subject_id == Entity.id)
        .where(Profile.subject_type == "entity", Entity.name == subject)
    )
    assert summary == (narrative if investment_objects else payload["summary"])
    for model, field in [
        (Event, "events"),
        (Fact, "facts"),
        (Claim, "claims"),
        (FundamentalMetric, "fundamental_metrics"),
        (MarketSetupSignal, "market_setup_signals"),
    ]:
        if model is Event:
            statement = select(Event).where(
                Event.id.in_(
                    select(Edge.source_id).where(
                        Edge.source_type == "event",
                        Edge.target_type == "source_item",
                        Edge.target_id == item.id,
                    )
                )
            )
        else:
            statement = select(model).where(model.source_item_id == item.id)
        stored = list(await session.scalars(statement))
        assert len(stored) == len(payload[field]), (field, outcome)
        if model in {Event, Fact, Claim}:
            dated = [row for row in stored if row.event_time is not None]
            assert [row.event_time.date().isoformat() for row in dated] == [
                "2026-06-02"
            ]
            assert all(row.eligible_action_time >= row.created_at for row in stored)
        if model in {Fact, Claim}:
            assert all(row.promotion_eligible is False for row in stored)
        if model is Event:
            # The Feed ranks events with these, like facts (#482).
            assert {(row.importance, row.tier) for row in stored} == {
                ("high", "hard_fact")
            }
            assert all(row.directness for row in stored)
        if model is Claim:
            kinds = sorted(str(row.claim_kind) for row in stored)
            assert kinds == ["None"] + ["forecast"] * 8
            origins = {
                row.statement[-1]: (row.is_original, row.claimant) for row in stored
            }
            assert origins["0"] == (False, evidence.author)
            assert origins["1"] == (False, "Example Research analyst")
            assert origins["2"] == (True, evidence.author)
            deadlines = [row.valid_until for row in stored if row.valid_until]
            assert [date.date().isoformat() for date in deadlines] == ["2026-07-02"]
        if model in {FundamentalMetric, MarketSetupSignal}:
            name_field = "metric_name" if model is FundamentalMetric else "signal_name"
            if investment_objects:
                dated_objects = {getattr(row, name_field): row.as_of for row in stored}
                assert (
                    dated_objects[payload[field][0][name_field]].date().isoformat()
                    == "2026-06-02"
                )
                fallback = evidence.public_time if model is FundamentalMetric else None
                assert dated_objects[payload[field][1][name_field]] == fallback
    assert evidence.is_processed is True
    await session.rollback()


async def test_live_and_reindex_accept_all_generated_investment_objects(monkeypatch):
    payload = extraction_payload("Synthetic company")
    payload["relevance_assessment"]["supported_subjects"] = [
        f"Subject {i}" for i in range(15)
    ]

    async def model(**kwargs):
        if "primary_subject" in kwargs["schema"]["properties"]:
            # Structured extraction gets its own, longer limit.
            from investos.config import settings

            assert kwargs["timeout_seconds"] == settings.EXTRACTION_LLM_TIMEOUT_SECONDS
        candidate = (
            deepcopy(payload)
            if "primary_subject" in kwargs["schema"]["properties"]
            else {
                key: deepcopy(payload[key])
                for key in ("fundamental_metrics", "market_setup_signals")
            }
        )
        fastjsonschema.validate(kwargs["schema"], candidate)
        return candidate

    monkeypatch.setattr("investos.workers.extraction.call_llm_json", model)
    worker = ExtractionWorker(None)
    live = await worker._extract_structured_data(
        "Operating report", "Source observations"
    )
    reindex = await worker.extract_investment_objects(
        "Operating report", "Source observations"
    )
    for field in ("fundamental_metrics", "market_setup_signals"):
        assert live[field] == payload[field]
        assert reindex[field] == payload[field]
    assert (
        live["relevance_assessment"]["supported_subjects"]
        == payload["relevance_assessment"]["supported_subjects"]
    )
