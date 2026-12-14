import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from investos.api.routes.timeline import _display_time
from investos.core.dates import (
    lookahead_calendar_datetime,
    parse_explicit_calendar_datetime,
)
from investos.models.knowledge import Fact
from investos.services.automation import AutomationCoordinator, JobTelemetry
from investos.services.knowledge_time import (
    assess_knowledge_time,
    infer_expired_forecast_time,
    is_legacy_synthetic_event_time,
)
from investos.workers.extraction import EXTRACTION_SCHEMA, ExtractionWorker
from tests.model_settings import fake_model_health


def test_shared_calendar_parser_requires_explicit_year():
    now = datetime(2026, 6, 23, 12, tzinfo=UTC)

    parsed = parse_explicit_calendar_datetime(
        "Memory Beta reports on June 24, 2026", reference_time=now
    )

    assert parsed == datetime(2026, 6, 24, 20, tzinfo=UTC)
    assert (
        parse_explicit_calendar_datetime(
            "Memory Beta reports Wednesday", reference_time=now
        )
        is None
    )


def test_lookahead_calendar_parser_respects_horizon():
    now = datetime(2026, 6, 23, 12, tzinfo=UTC)
    horizon = now + timedelta(days=7)

    assert lookahead_calendar_datetime(
        "MEMB earnings June 24, 2026", now=now, horizon=horizon
    )
    assert (
        lookahead_calendar_datetime(
            "MEMB earnings July 24, 2026", now=now, horizon=horizon
        )
        is None
    )


def test_extraction_event_time_uses_stated_event_date_not_publication_time():
    evidence = SimpleNamespace(
        public_time=datetime(2026, 6, 22, 9, tzinfo=UTC),
        ingest_time=datetime(2026, 6, 22, 10, tzinfo=UTC),
    )

    event_time = ExtractionWorker._event_time_from_payload(
        {"event_time_raw": "June 24, 2026"},
        evidence,
        "The hearing is on June 24, 2026.",
    )

    assert event_time == datetime(2026, 6, 24, 20, tzinfo=UTC)
    assert (
        ExtractionWorker._event_time_from_payload(
            {"event_time_raw": None}, evidence, ""
        )
        is None
    )


def test_extraction_schema_requires_all_strict_object_properties():
    event_items = EXTRACTION_SCHEMA["properties"]["events"]["items"]
    claim_items = EXTRACTION_SCHEMA["properties"]["claims"]["items"]

    assert set(event_items["required"]) == set(event_items["properties"])
    assert set(claim_items["required"]) == set(claim_items["properties"])
    assert "event_time_raw" in event_items["properties"]
    assert (
        "event_time_raw"
        in EXTRACTION_SCHEMA["properties"]["facts"]["items"]["properties"]
    )
    assert "event_time_raw" in claim_items["properties"]


def test_historical_claim_ingestion_time_is_not_presented_as_event_time():
    ingested = datetime(2026, 8, 17, tzinfo=UTC)

    assert is_legacy_synthetic_event_time(
        ingested,
        public_time=None,
        ingest_time=ingested,
    )
    temporal = assess_knowledge_time(
        "FSD profitability will bring billions to TSLA in 2021.",
        event_time=None,
        public_time=None,
        ingest_time=ingested,
        item_type="claim",
        now=datetime(2026, 8, 29, tzinfo=UTC),
    )

    assert temporal.status == "outcome_due"
    assert temporal.novelty == "historical"
    assert temporal.referenced_years == (2021,)


def test_historical_fact_without_exact_date_stays_undated_history():
    temporal = assess_knowledge_time(
        "The metric was reported during the Q1 2020 earnings call.",
        event_time=None,
        public_time=None,
        ingest_time=datetime(2026, 8, 17, tzinfo=UTC),
        item_type="fact",
        now=datetime(2026, 8, 29, tzinfo=UTC),
    )

    assert temporal.status == "historical"
    assert temporal.novelty == "historical"
    assert "2020" in temporal.explanation


def test_old_source_is_historical_even_when_event_and_publication_dates_match():
    published = datetime(2020, 4, 29, tzinfo=UTC)

    temporal = assess_knowledge_time(
        "The metric was reported during the Q1 2020 earnings call.",
        event_time=published,
        public_time=published,
        ingest_time=datetime(2026, 8, 17, tzinfo=UTC),
        item_type="fact",
        now=datetime(2026, 8, 29, tzinfo=UTC),
    )

    assert temporal.status == "historical"
    assert temporal.novelty == "historical"


def test_old_undated_source_is_historical_without_a_year_in_the_statement():
    temporal = assess_knowledge_time(
        "Management described the product as strategically important.",
        event_time=None,
        public_time=datetime(2020, 4, 29, tzinfo=UTC),
        ingest_time=datetime(2026, 8, 17, tzinfo=UTC),
        item_type="fact",
        now=datetime(2026, 8, 29, tzinfo=UTC),
    )

    assert temporal.status == "historical"
    assert temporal.novelty == "historical"


def test_expired_forecast_infers_target_end_without_inventing_claim_date():
    reference = datetime(2026, 8, 17, tzinfo=UTC)

    target = infer_expired_forecast_time(
        "Revenue will exceed $2 billion in 2021.",
        reference_time=reference,
    )

    assert target == datetime(2021, 12, 31, 23, 59, 59, tzinfo=UTC)


def test_timeline_uses_ingested_label_for_legacy_synthetic_fact_time():
    ingested = datetime(2026, 8, 17, tzinfo=UTC)
    item = Fact(
        event_time=ingested,
        public_time=None,
        ingest_time=ingested,
        created_at=ingested,
    )

    assert _display_time(item) == (
        ingested,
        "ingested",
    )


def test_scheduler_defaults_coalesce_stale_interval_runs():
    coordinator = AutomationCoordinator()

    assert coordinator.scheduler._job_defaults["coalesce"] is True
    assert coordinator.scheduler._job_defaults["max_instances"] == 1
    assert coordinator.scheduler._job_defaults["misfire_grace_time"] == 60


@pytest.mark.asyncio
async def test_scheduled_job_marks_shutdown_cancellation_as_lifecycle_state(
    monkeypatch,
):
    fake_model_health(monkeypatch, {"state": "healthy"})
    coordinator = AutomationCoordinator()
    coordinator.telemetry["research_loop"] = JobTelemetry(
        "research_loop", interval_seconds=60
    )
    coordinator._shutting_down = True

    async def cancelled_job():
        raise asyncio.CancelledError

    await coordinator._scheduled_job("research_loop", cancelled_job)()

    assert coordinator.telemetry["research_loop"].last_status == "cancelled"
    assert coordinator.telemetry["research_loop"].detail == "shutdown_cancelled"


@pytest.mark.asyncio
async def test_scheduled_job_reraises_non_shutdown_cancellation(monkeypatch):
    fake_model_health(monkeypatch, {"state": "healthy"})
    coordinator = AutomationCoordinator()
    coordinator.telemetry["research_loop"] = JobTelemetry(
        "research_loop", interval_seconds=60
    )

    async def cancelled_job():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await coordinator._scheduled_job("research_loop", cancelled_job)()


def test_a_forecast_keeps_the_end_of_the_calendar_period_it_names():
    from datetime import UTC, datetime

    from investos.services.knowledge_time import infer_forecast_period_end

    now = datetime(2026, 11, 28, tzinfo=UTC)

    def end(text):
        found = infer_forecast_period_end(text, reference_time=now)
        return found.date().isoformat() if found else None

    # Future periods keep their target instead of losing it (#236).
    assert (
        end("The pipeline is expected to reach a milestone in Q3 2027.") == "2027-09-30"
    )
    assert (
        end("Management expects margins to recover in the second half of 2027.")
        == "2027-12-31"
    )
    assert end("Revenue will double by 2028.") == "2028-12-31"
    assert end("Deliveries will start in 1Q 2027.") == "2027-03-31"
    assert end("Guidance targets H1 2027 for launch.") == "2027-06-30"
    # A named month ends at that month's end, not the year's.
    assert end("Brent is expected to fall to $78 by December 2027.") == "2027-12-31"
    assert end("The plant will open in Feb. 2027.") == "2027-02-28"
    assert end("Inflation was cooler than expected in October 2026.") == "2026-10-31"
    # Past periods still give their (expired) target.
    assert end("The company expected profitability in 2024.") == "2024-12-31"
    # A fiscal period depends on the company's calendar: left unknown.
    assert end("Management expects fiscal 2027 revenue growth.") is None
    assert end("The company targets FY2027 margins of 30%.") is None
    # Not a forecast: no target is invented.
    assert end("Revenue was $3 billion in Q3 2025.") is None


def test_only_a_forecast_gets_an_inferred_target():
    from types import SimpleNamespace

    from investos.workers.extraction import ExtractionWorker

    evidence = SimpleNamespace(
        public_time=datetime(2026, 11, 28, tzinfo=UTC), ingest_time=None
    )
    statement = "Inflation was cooler than expected in October 2026."

    def target(kind, raw=None):
        payload = {"statement": statement, "claim_kind": kind, "valid_until_raw": raw}
        found = ExtractionWorker._valid_until_from_payload(
            payload, evidence, f"{statement} The deadline is 2027-03-31."
        )
        return found.date().isoformat() if found else None

    assert target("reported_fact") is None
    assert target("assessment") is None
    # A kind the model left unsure still uses the wording.
    assert target(None) == "2026-10-31"
    assert target("forecast") == "2026-10-31"
    # A date the source states outranks the kind.
    assert target("reported_fact", "2027-03-31") == "2027-03-31"
    assert target("reported_fact", "2027-04-01") is None
    quote = "Management expects the plant to open in Q3 2027."
    payload = {
        "statement": "The plant is expected to start operations in Q3 2027.",
        "claim_kind": "forecast",
        "supporting_quote": quote,
    }
    result = ExtractionWorker._valid_until_from_payload(payload, evidence, quote)
    assert result.date().isoformat() == "2027-09-30"
    assert (
        ExtractionWorker._valid_until_from_payload(
            {**payload, "statement": payload["statement"].replace("Q3", "Q2")},
            evidence,
            quote,
        )
        is None
    )
