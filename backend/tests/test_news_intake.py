"""Publisher discovery must work without inference and preserve availability."""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from youtube_transcript_api import TranscriptsDisabled

from investos.config import Settings, settings
from investos.core.prompting import compact_fresh_research_context
from investos.core.provider_health import ProviderHealthStore
from investos.core.url_security import PublicDocument, UrlFetchNetworkError
from investos.db import get_session
from investos.main import app
from investos.models.coverage import CoverageMap, QuestionHistory, Resolution
from investos.models.entity import Entity
from investos.models.evidence import (
    EvidenceProcessingState,
    RawEvidence,
    ResearchDiscoveryObservation,
)
from investos.models.news import PublisherFeed
from investos.models.source import Source
from investos.schemas.evidence import RawEvidenceCreate
from investos.services.agent import AgentService
from investos.services.automation import AutomationCoordinator, JobTelemetry
from investos.services.evidence_processing import EvidenceProcessingService
from investos.services.ingestion import FetchedUrlDocument, IngestionService
from investos.services.news_intake import NewsIntakeService, parse_feed
from investos.services.question_lifecycle import QuestionLifecycleService
from investos.services.research import (
    ResearchRunResult,
    ResearchSearchResult,
    ResearchService,
)
from investos.services.source import SourceService
from investos.services.source_text import (
    complete_source_window,
    next_source_window,
    prepare_source_text,
)
from investos.services.youtube import YouTubeService
from investos.workers.extraction import ExtractionWorker
from tests.model_settings import fake_model_health
from tests.test_extraction_retention import extraction_payload
from tests.test_investor_workflows import workflow_session


def item(
    *,
    title="Major unheld supplier changes leadership",
    url="https://example.test/new",
    rank=1,
):
    return {
        "title": title,
        "url": url,
        "content": "Publisher headline summary, not extracted evidence.",
        "published_date": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
        "updated_date": None,
        "feed_rank": rank,
    }


async def feed(session):
    row = PublisherFeed(
        url=f"https://example.test/{uuid4()}/rss", name="Synthetic publisher"
    )
    session.add(row)
    await session.flush()
    return row


def document(url):
    return FetchedUrlDocument(
        url=url,
        canonical_url=url,
        title="Leadership announcement",
        content="The company announced a leadership review. The outcome remains unconfirmed. This is source text, not a verified portfolio consequence.",
    )


def test_feed_deduplication_keeps_dates_and_rank_with_the_retained_entry():
    atom = """<feed xmlns="http://www.w3.org/2005/Atom"><title>News</title>
      <entry><id>urn:current</id><title>Corrected employment release</title>
        <link href="https://example.test/latest#current"/>
        <updated>2026-12-04T13:30:00Z</updated><summary>Revised numbers.</summary>
      </entry>
      <entry><id>urn:prior</id><title>Prior employment release</title>
        <link href="https://example.test/latest#prior"/>
        <updated>2026-11-06T13:30:00Z</updated><summary>Previous numbers.</summary>
      </entry>
    </feed>"""
    [release] = parse_feed(atom)
    assert release["url"] == "https://example.test/latest"
    assert release["title"] == "Corrected employment release"
    assert release["content"] == "Revised numbers."
    assert release["updated_date"] == "2026-12-04T13:30:00Z"
    assert release["feed_rank"] == 1


def test_feedparser_handles_rss_and_atom_without_network():
    rss = """<rss version="2.0"><channel><title>News</title><item><title>Supplier update</title><link>https://example.test/a#section</link><pubDate>Wed, 11 Nov 2026 20:00:00 GMT</pubDate><description>Summary</description></item><item><title>Unsafe</title><link>http://127.0.0.1/private</link></item></channel></rss>"""
    rows = parse_feed(rss)
    assert len(rows) == 1
    assert rows[0]["url"] == "https://example.test/a"
    assert rows[0]["feed_rank"] == 1
    atom = """<feed xmlns="http://www.w3.org/2005/Atom"><title>News</title><id>urn:news</id><updated>2026-11-11T20:00:00Z</updated><entry><id>urn:a</id><title>Supplier update</title><link href="https://example.test/a"/><published>2026-11-11T20:00:00Z</published><updated>2026-11-11T21:00:00Z</updated></entry></feed>"""
    assert parse_feed(atom)[0]["updated_date"] == "2026-11-11T21:00:00Z"
    updated_only = parse_feed(
        atom.replace("<published>2026-11-11T20:00:00Z</published>", "")
    )[0]
    assert updated_only["published_date"] is None
    assert updated_only["updated_date"] == "2026-11-11T21:00:00Z"
    with pytest.raises(ValueError):
        parse_feed("<html><body>Access denied</body></html>")


def test_news_job_never_waits_for_the_model_circuit(monkeypatch):
    def forbidden():
        raise AssertionError("News acquisition cannot depend on inference readiness")

    monkeypatch.setattr(
        "investos.services.automation.ProviderHealthStore.public_status", forbidden
    )
    assert AutomationCoordinator()._provider_defers("news_intake") is False
    assert AutomationCoordinator()._provider_defers("news_capture") is False


async def test_feed_refresh_stamps_do_not_requeue_unchanged_articles(workflow_session):
    service = NewsIntakeService(workflow_session)
    subscription = await feed(workflow_session)
    now = datetime.now(UTC)
    published = {
        "a": (now - timedelta(hours=1)).isoformat(),
        "b": (now - timedelta(hours=2)).isoformat(),
    }

    def batch(
        stamp, second_title="Second report", first_update=None, *, feed_time=None
    ):
        entries = []
        for key, title, updated in (
            ("a", "First report", first_update or stamp),
            ("b", second_title, stamp),
        ):
            entries.append(
                f"<entry><id>urn:{key}</id><title>{title}</title>"
                f'<link href="https://example.test/{key}"/>'
                f"<published>{published[key]}</published><updated>{updated}</updated>"
                "</entry>"
            )
        return parse_feed(
            '<feed xmlns="http://www.w3.org/2005/Atom">'
            "<id>urn:publisher</id><title>Reports</title>"
            f"<updated>{feed_time or published['a']}</updated>"
            f"{''.join(entries)}</feed>"
        )

    first, second = [(now - timedelta(minutes=m)).isoformat() for m in (5, 1)]
    assert await service._record(subscription, batch(first), observed_at=now) == 2
    assert await service._record(subscription, batch(second), observed_at=now) == 0
    assert (
        await service._record(
            subscription, batch(second, "Second report corrected"), observed_at=now
        )
        == 1
    )
    rows = list(
        await workflow_session.scalars(
            select(ResearchDiscoveryObservation).where(
                ResearchDiscoveryObservation.query == subscription.url
            )
        )
    )
    assert len(rows) == 3
    original = next(row for row in rows if row.result_title == "First report")
    assert original.outcome == "observed"
    assert original.metadata_json["published_date"] == published["a"]
    assert original.metadata_json["updated_date"] is None
    assert original.metadata_json["batch_updated_date"] == first
    independent_updates = batch(second, first_update=first)
    assert {row["updated_date"] for row in independent_updates} == {first, second}
    consistent_bulk_update = batch(second, feed_time=second)
    assert all(row["updated_date"] == second for row in consistent_bulk_update)


async def test_feed_aliases_reuse_exact_documents_but_keep_corrections_and_origins(
    workflow_session, monkeypatch
):
    session = workflow_session
    monkeypatch.setattr(settings, "NEWS_FEED_URLS", [])
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 4)
    first, second = await feed(session), await feed(session)
    service = NewsIntakeService(session)
    canonical = f"https://example.test/{uuid4()}/filing"
    primary = document(canonical)
    lead, alias, revision = (f"{canonical}?receipt={i}" for i in range(3))
    syndicated = canonical.replace("example.test", "publisher.test")
    documents = {
        lead: replace(primary, url=lead),
        alias: replace(primary, url=alias),
        revision: replace(
            primary, url=revision, content="The board issued a correction."
        ),
        syndicated: replace(primary, url=syndicated),
    }
    monkeypatch.setattr(
        IngestionService,
        "fetch_url_document",
        AsyncMock(side_effect=documents.__getitem__),
    )
    await service._record(first, [item(url=lead), item(url=revision, rank=4)])
    await service._record(
        second, [item(url=alias, rank=2), item(url=syndicated, rank=3)]
    )
    result = await service.capture_pending()

    observations = {
        row.url: row
        for row in await session.scalars(
            select(ResearchDiscoveryObservation).where(
                ResearchDiscoveryObservation.query.in_([first.url, second.url])
            )
        )
    }
    assert result["articles_fetched"] == 3
    assert result["articles_reused"] == 1
    assert len(observations) == 4
    assert len({row.evidence_id for row in observations.values()}) == 3
    assert observations[lead].evidence_id == observations[alias].evidence_id
    assert observations[alias].metadata_json["reused_receipt"] is True
    for row in observations.values():
        assert row.outcome == "ingested_evidence"
        assert row.metadata_json["canonical_source_url"] == canonical
        assert (
            datetime.fromisoformat(row.metadata_json["fetched_at"]) >= row.observed_at
        )


@pytest.mark.parametrize("same_poll", [True, False])
async def test_overlapping_feed_views_share_one_network_fetch(
    workflow_session, monkeypatch, same_poll
):
    service = NewsIntakeService(workflow_session)
    first, second = await feed(workflow_session), await feed(workflow_session)
    entry = item()
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 3)
    fetcher = AsyncMock(side_effect=document)
    monkeypatch.setattr(IngestionService, "fetch_url_document", fetcher)
    await service._record(first, [entry])
    if not same_poll:
        assert (await service.capture_pending())["articles_fetched"] == 1
    await service._record(second, [entry])
    result = await service.capture_pending()
    assert result["articles_fetched"] == int(same_poll)
    assert result["articles_reused"] == 1
    fetcher.assert_awaited_once_with(entry["url"])
    rows = list(await workflow_session.scalars(select(ResearchDiscoveryObservation)))
    assert len(rows) == 2
    assert len({row.evidence_id for row in rows}) == 1
    reused = next(row for row in rows if row.metadata_json.get("reused_receipt"))
    assert reused.metadata_json["fetch_attempts"] == 0
    assert reused.metadata_json["linked_at"]
    assert not reused.metadata_json.get("fetched_at")
    status = await service.status(query=reused.query)
    assert status["total"] == 2
    assert status["match_count"] == 1
    [lead] = status["items"]
    assert lead["evidence_id"] == reused.evidence_id
    assert lead["feed_url"] == reused.query
    assert lead["linked_at"] == reused.metadata_json["linked_at"]
    assert lead["fetched_at"] is None
    assert lead["evidence_saved_at"] is not None
    assert lead["extraction_status"] == "pending"
    assert lead["text_submitted_chars"] is None
    assert lead["extracted_at"] is None

    state = await workflow_session.scalar(
        select(EvidenceProcessingState).where(
            EvidenceProcessingState.raw_evidence_id == reused.evidence_id
        )
    )
    text = "A longer publisher report. " * 120
    progress = prepare_source_text(text, None)
    window = next_source_window(text, progress, size=600, overlap=40)
    complete_source_window(progress, window, {"summary": "First source window"})
    evidence = await workflow_session.get(RawEvidence, reused.evidence_id)
    queue = EvidenceProcessingService(workflow_session)
    queue.record_source_progress(state, evidence, progress, persisted_object_count=1)
    await workflow_session.flush()
    [lead] = (await service.status(query=reused.query))["items"]
    assert lead["extraction_status"] == "pending"
    assert lead["text_submitted_chars"] == window["end"]
    assert lead["text_total_chars"] == len(text)
    assert lead["extracted_at"] is None

    await service._record(
        second, [{**entry, "title": "The publisher issues a correction"}]
    )
    await service.capture_pending()
    assert fetcher.await_count == 2


async def test_existing_receipts_do_not_consume_network_capture_slots(
    workflow_session, monkeypatch
):
    session = workflow_session
    service = NewsIntakeService(session)
    first, mirror, news = [await feed(session) for _ in range(3)]
    entries = [item(url=f"https://example.test/shared-{index}") for index in range(2)]
    fetcher = AsyncMock(side_effect=document)
    monkeypatch.setattr(IngestionService, "fetch_url_document", fetcher)
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", len(entries))
    await service._record(first, entries)
    assert (await service.capture_pending())["articles_fetched"] == len(entries)

    next_url = "https://example.test/previously-uncaptured"
    await service._record(mirror, entries)
    await service._record(news, [item(url=next_url)])
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 1)
    fetcher.reset_mock()

    result = await service.capture_pending()

    fetcher.assert_awaited_once_with(next_url)
    assert result["articles_fetched"] == 1
    assert result["articles_reused"] == len(entries)
    rows = list(await session.scalars(select(ResearchDiscoveryObservation)))
    first_receipts = {
        row.url: row.evidence_id for row in rows if row.query == first.url
    }
    for row in (row for row in rows if row.query == mirror.url):
        assert row.evidence_id == first_receipts[row.url]
        assert row.metadata_json["reused_receipt"]
        assert row.metadata_json["linked_at"]
        assert row.metadata_json["fetch_attempts"] == 0
        assert not row.metadata_json.get("fetched_at")


async def test_feed_intake_retains_qualifiers_beyond_the_old_prefix(
    workflow_session, monkeypatch
):
    session = workflow_session
    monkeypatch.setattr(settings, "NEWS_FEED_URLS", [])
    monkeypatch.setattr(settings, "INGESTION_MAX_NOTE_CHARS", 512)
    subscription = await feed(session)
    article = (
        "Retained source context. " * 1200
        + "Correction: approval has not been granted."
    )
    monkeypatch.setattr(
        NewsIntakeService, "_read_feed", AsyncMock(return_value=[item()])
    )
    monkeypatch.setattr(
        IngestionService,
        "fetch_url_document",
        AsyncMock(
            return_value=FetchedUrlDocument(
                url="https://example.test/new",
                canonical_url="https://example.test/new",
                title="Synthetic update",
                content=article,
            )
        ),
    )
    service = NewsIntakeService(session)
    await service.poll_feeds()
    await service.capture_pending()
    observation = await session.scalar(
        select(ResearchDiscoveryObservation).where(
            ResearchDiscoveryObservation.query == subscription.url
        )
    )
    evidence = await session.get(RawEvidence, observation.evidence_id)
    stored = await IngestionService(session).storage.get_object(
        evidence.raw_content_ref
    )
    assert stored.decode() == article
    with pytest.raises(ValueError, match="note exceeds"):
        await IngestionService(session).ingest_text(RawEvidenceCreate(content=article))


async def test_oversize_source_leaves_receipt_and_other_lead_is_captured(
    workflow_session, monkeypatch
):
    session = workflow_session
    monkeypatch.setattr(settings, "INGESTION_MAX_UPLOAD_MB", 1)
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 2)
    subscription = await feed(session)
    oversized = "https://example.test/oversized"
    valid = "https://example.test/valid"
    service = NewsIntakeService(session)
    await service._record(subscription, [item(url=oversized), item(url=valid, rank=2)])

    async def fetched_html(_ingestion, url, **_kwargs):
        html = (
            "<p>"
            + ("x" * (1024 * 1024 + 1) if url == oversized else "Valid filing")
            + "</p>"
        )

        return PublicDocument(url, html.encode(), "text/html", "utf-8")

    monkeypatch.setattr(IngestionService, "_fetch_public_document", fetched_html)
    result = await service.capture_pending()
    assert result["articles_failed"] == result["articles_fetched"] == 1
    observations = {
        row.url: row
        for row in await session.scalars(
            select(ResearchDiscoveryObservation).where(
                ResearchDiscoveryObservation.query == subscription.url
            )
        )
    }
    assert observations[oversized].outcome == "fetch_size_limit"
    assert observations[oversized].evidence_id is None
    assert observations[valid].outcome == "ingested_evidence"
    assert observations[valid].evidence_id is not None


@pytest.mark.parametrize("quote_matches", [True, False])
async def test_retained_disclosure_reaches_question_while_search_is_limited(
    workflow_session, monkeypatch, quote_matches
):
    session = workflow_session
    monkeypatch.setattr(settings, "NEWS_FEED_URLS", [])
    subscription = await feed(session)
    issuer = Entity(
        name=f"Frostbeam Fabrication {uuid4().hex[:8]}", entity_type="company"
    )
    session.add(issuer)
    await session.flush()
    coverage = CoverageMap(
        subject_type="entity", subject_id=issuer.id, evidence_class_coverage_json={}
    )
    session.add(coverage)
    lead = await IngestionService(session).ingest_text(
        RawEvidenceCreate(
            title="Unverified plan to suspend a production line",
            source_item_type="news",
            url="https://example.test/earlier-report",
            content="A media report describes a possible suspension. No effective date has been confirmed.",
        ),
        process_now=False,
    )
    question = await QuestionLifecycleService(session).ensure_question(
        coverage,
        {
            "question_text": "When does the production line suspension take effect?",
            "urgency": 5,
            "mechanism": "production capacity",
            "time_horizon": "next quarter",
            "decision_relevance": "whether to revise supplier delivery expectations",
        },
        [],
        lead_evidence_id=lead.id,
    )
    search = AsyncMock(
        return_value=ResearchRunResult(False, "research_provider_limit_exceeded")
    )
    monkeypatch.setattr(ResearchService, "_search_and_ingest", search)
    monkeypatch.setattr(
        ResearchService, "_log_research_action", staticmethod(lambda **kwargs: None)
    )
    await ResearchService(session).run_targeted_question(question)
    paid_search_retry = question.next_review_at
    assert question.status == "awaiting_provider"
    assert question.research_attempt_count == 0

    article_url = "https://example.test/operating-update"
    quote = f"{issuer.name} will suspend production on the eastern line effective January 15."
    source_text = f"Issuer operating disclosure. {quote} The timing of the restart remains under review."
    updated_at = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    atom = f"""<feed xmlns="http://www.w3.org/2005/Atom"><title>Issuer filings</title>
      <id>urn:supplier-filings</id><updated>{updated_at}</updated><entry><id>urn:filing-1</id>
      <title>Operating update</title><link href="{article_url}"/><updated>{updated_at}</updated>
      </entry></feed>"""
    monkeypatch.setattr(
        "investos.services.news_intake.fetch_public_text", AsyncMock(return_value=atom)
    )
    monkeypatch.setattr(
        IngestionService,
        "fetch_url_document",
        AsyncMock(
            return_value=FetchedUrlDocument(
                url=article_url,
                canonical_url=article_url,
                title="Operating update",
                content=source_text,
            )
        ),
    )
    service = NewsIntakeService(session)
    assert (await service.poll_feeds())["new_observations"] == 1
    assert (await service.capture_pending())["articles_fetched"] == 1
    observation = await session.scalar(
        select(ResearchDiscoveryObservation).where(
            ResearchDiscoveryObservation.query == subscription.url,
        )
    )
    assert observation.metadata_json["published_date"] is None
    assert observation.metadata_json["intake_time_basis"] == "publisher_feed_updated"
    fetched = await session.get(RawEvidence, observation.evidence_id)
    assert fetched.public_time is None

    monkeypatch.setattr(
        ResearchService,
        "search",
        AsyncMock(
            return_value=ResearchSearchResult(
                False, "research_provider_limit_exceeded", "markets", []
            )
        ),
    )
    context = compact_fresh_research_context(
        await AgentService(session)._portfolio_fresh_checks(
            {}, "What important developments should I know about?"
        )
    )
    assert context["status"] == "partial"
    assert context["searched"]
    assert context["checks"][0]["fresh_feeds"] == 1
    assert len(context["results"]) == 1
    candidate = context["results"][0]
    assert candidate["url"] == article_url
    assert candidate["published_date"] is None
    assert candidate["updated_date"] == updated_at
    assert candidate["time_basis"] == "publisher_feed_updated"
    assert candidate["observed_at"] == observation.observed_at.isoformat()
    assert candidate["evidence_id"] == str(fetched.id)
    answer = AgentService(session)._merge_fresh_research_context_into_answer(
        "Here is the available evidence.", context
    )
    assert "some source searches were unavailable" in answer
    assert "1 candidate source" in answer

    payload = extraction_payload(issuer.name)
    payload["facts"] = [
        {**payload["facts"][0], "statement": quote, "supporting_quote": quote}
    ]
    for kind in ("claims", "events", "fundamental_metrics", "market_setup_signals"):
        payload[kind] = []
    monkeypatch.setattr(
        "investos.workers.extraction.call_llm_json", AsyncMock(return_value=payload)
    )
    for service in (
        "CoverageWorker.audit_subject_coverage",
        "WatcherService.evaluate_new_evidence",
    ):
        monkeypatch.setattr(
            f"investos.workers.extraction.{service}", AsyncMock(return_value={})
        )
    source_assessment = AsyncMock()
    monkeypatch.setattr(
        "investos.workers.extraction.SourceLearningService.learn_from_source",
        source_assessment,
    )
    refresh = AsyncMock(
        side_effect=[
            TimeoutError("Provider temporarily unavailable"),
            {"reasoning_run_id": "run"},
        ]
    )
    monkeypatch.setattr(
        "investos.workers.extraction.OperatingLoopService.refresh_subject", refresh
    )
    result = await ExtractionWorker(
        session, background_subject_refresh=True
    ).process_evidence(fetched.id)
    assert fetched.is_processed
    assert result["processing"]["extraction_status"] == "completed"
    assert result["processing"]["subject_refresh_status"] == "pending"
    refresh.assert_not_awaited()

    assessment = AsyncMock(
        side_effect=[
            TimeoutError("Inference is temporarily unavailable"),
            {
                "answered": True,
                "outcome": "answered",
                "summary": "The filing was submitted January 14 and the suspension takes effect January 15.",
                "remaining_uncertainty": None,
                "supporting_quote": (
                    quote if quote_matches else "The filing says February 12."
                ),
            },
        ]
    )
    monkeypatch.setattr("investos.services.research.call_llm_json", assessment)

    @asynccontextmanager
    async def same_session():
        yield session

    monkeypatch.setattr(
        "investos.services.automation.async_session_maker", same_session
    )
    coordinator = AutomationCoordinator()
    coordinator.telemetry["question_resolution"] = JobTelemetry(
        "question_resolution", 3600
    )
    monkeypatch.setattr(coordinator, "_log_job_action", lambda **kwargs: None)
    await coordinator._run_question_resolution()
    assert coordinator.telemetry["question_resolution"].last_status == "deferred"
    assert question.status == "awaiting_provider"
    await coordinator._run_question_resolution()
    await coordinator._run_question_resolution()
    assert assessment.await_count == 2
    search.assert_awaited_once()
    audit = await session.scalar(
        select(QuestionHistory).where(
            QuestionHistory.question_id == question.id,
            QuestionHistory.event_type == "retained_source_assessed",
        )
    )
    assert audit.detail_json["evidence_id"] == str(fetched.id)
    solution = await session.scalar(
        select(Resolution).where(Resolution.unresolved_question_id == question.id)
    )
    if quote_matches:
        assert question.status == "answered"
        assert solution.resolving_evidence_ids == [fetched.id]
        assert solution.summary == quote
        assert audit.detail_json["assessment_summary"] == quote
        assert audit.detail_json["source_passage"]["exact"] == quote
    else:
        assert question.status == "awaiting_provider"
        assert question.next_review_at == paid_search_retry
        assert solution is None
        assert audit.detail_json["outcome"] == "unbound_source_answer"
    assert question.research_attempt_count == question.resolution_attempt_count == 0
    refresh.assert_not_awaited()

    evidence_id = fetched.id
    coordinator.telemetry["evidence_subject_refresh"] = JobTelemetry(
        "evidence_subject_refresh", 120
    )
    await coordinator._run_evidence_subject_refresh()
    assert coordinator.telemetry["evidence_subject_refresh"].last_status == "deferred"
    state = await session.scalar(
        select(EvidenceProcessingState).where(
            EvidenceProcessingState.raw_evidence_id == evidence_id
        )
    )
    assert state.extraction_status == "completed"
    assert state.subject_refresh_json["status"] == "deferred"
    assert state.subject_refresh_json["failure_count"] == 0
    state.next_subject_refresh_at = datetime.now(UTC)
    await session.commit()

    queue = EvidenceProcessingService(session)
    abandoned = await queue.claim_subject_refresh()
    assert abandoned is not None
    assert await queue.claim_subject_refresh() is None
    state.next_subject_refresh_at = datetime.now(UTC)
    await session.commit()

    resumed = AutomationCoordinator()
    resumed.telemetry["evidence_subject_refresh"] = JobTelemetry(
        "evidence_subject_refresh", 120
    )
    monkeypatch.setattr(resumed, "_log_job_action", lambda **kwargs: None)
    await resumed._run_evidence_subject_refresh()
    await resumed._run_evidence_subject_refresh()
    assert refresh.await_count == 2
    assert refresh.await_args.kwargs["raw_evidence_id"] == evidence_id
    assert state.subject_refresh_json["status"] == "completed"
    assert state.next_subject_refresh_at is None
    assert await queue.finish_subject_refresh(abandoned) == "lease_lost"
    source_assessment.assert_not_awaited()


async def test_observation_versions_are_idempotent_and_never_backdated(
    workflow_session,
):
    session = workflow_session
    subscription = await feed(session)
    service = NewsIntakeService(session)
    first = item()
    stamp = datetime.now(UTC)
    assert await service._record(subscription, [first], observed_at=stamp) == 1
    assert (
        await service._record(
            subscription, [first], observed_at=stamp + timedelta(minutes=1)
        )
        == 0
    )
    changed = {**first, "title": "Supplier confirms interim leadership"}
    assert (
        await service._record(
            subscription, [changed], observed_at=stamp + timedelta(minutes=2)
        )
        == 1
    )
    rows = list(
        await session.scalars(
            select(ResearchDiscoveryObservation)
            .where(ResearchDiscoveryObservation.query == subscription.url)
            .order_by(ResearchDiscoveryObservation.observed_at)
        )
    )
    assert len(rows) == 2
    assert rows[0].outcome == "superseded_by_feed_update"
    assert rows[0].observed_at == stamp
    assert rows[1].observed_at == stamp + timedelta(minutes=2)
    assert rows[1].metadata_json["published_date"] == first["published_date"]


async def test_feed_updates_recover_legacy_unqualified_observations(workflow_session):
    session = workflow_session
    subscription = await feed(session)
    service = NewsIntakeService(session)
    observed_at = datetime.now(UTC)
    update_only = {
        **item(),
        "published_date": None,
        "updated_date": (observed_at - timedelta(minutes=1)).isoformat(),
    }
    assert (
        await service._record(subscription, [update_only], observed_at=observed_at) == 1
    )
    observation = await session.scalar(
        select(ResearchDiscoveryObservation).where(
            ResearchDiscoveryObservation.query == subscription.url,
        )
    )
    observation.outcome = "publication_unverified"
    observation.metadata_json = {**observation.metadata_json, "intake_time_basis": None}
    await session.flush()
    assert (
        await service._record(
            subscription, [update_only], observed_at=observed_at + timedelta(minutes=1)
        )
        == 0
    )
    await session.refresh(observation)
    assert observation.outcome == "observed"
    assert observation.observed_at == observed_at
    assert observation.metadata_json["published_date"] is None
    assert observation.metadata_json["intake_time_basis"] == "publisher_feed_updated"


@pytest.mark.parametrize("first_check_failed", [False, True])
async def test_slow_feed_check_does_not_skip_a_poll_interval(
    workflow_session, monkeypatch, first_check_failed
):
    monkeypatch.setattr(settings, "NEWS_FEED_URLS", [])
    subscription = await feed(workflow_session)
    started = datetime.now(UTC)
    clock_time = started
    interval = timedelta(seconds=settings.NEWS_INTAKE_POLL_SECONDS)
    duration = timedelta(seconds=12)
    fetches = 0

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock_time

    async def slow_read(_url):
        nonlocal clock_time, fetches
        clock_time += duration
        fetches += 1
        if first_check_failed and fetches == 1:
            raise UrlFetchNetworkError("Timeout in the first feed request.")
        return []

    monkeypatch.setattr("investos.services.news_intake.datetime", Clock)
    monkeypatch.setattr(NewsIntakeService, "_read_feed", staticmethod(slow_read))
    service = NewsIntakeService(workflow_session)
    first = await service.poll_feeds()
    assert first["feeds_failed"] == int(first_check_failed)
    assert subscription.last_checked_at == started + duration
    assert subscription.next_poll_at == started + interval

    later_start = started + interval + timedelta(seconds=2)
    clock_time = later_start
    assert (await service.poll_feeds())["feeds_checked"] == 1
    assert fetches == 2
    assert subscription.last_success_at == later_start + duration
    assert subscription.next_poll_at == started + 2 * interval


async def test_normal_intake_retains_then_fetches_unheld_headline_without_model_work(
    workflow_session, monkeypatch
):
    session = workflow_session
    monkeypatch.setattr(settings, "NEWS_FEED_URLS", [])
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 1)
    subscription = await feed(session)
    monkeypatch.setattr(
        NewsIntakeService, "_read_feed", AsyncMock(return_value=[item()])
    )
    fetcher = AsyncMock(side_effect=document)
    monkeypatch.setattr(IngestionService, "fetch_url_document", fetcher)
    no_extraction = AsyncMock(
        side_effect=AssertionError("Acquisition must not await extraction")
    )
    monkeypatch.setattr(ExtractionWorker, "process_evidence", no_extraction)
    service = NewsIntakeService(session)
    assert (await service.poll_feeds())["new_observations"] == 1
    fetcher.assert_not_awaited()
    assert (await service.capture_pending())["articles_fetched"] == 1
    observation = await session.scalar(
        select(ResearchDiscoveryObservation).where(
            ResearchDiscoveryObservation.query == subscription.url
        )
    )
    evidence = await session.get(RawEvidence, observation.evidence_id)
    assert observation.outcome == "ingested_evidence"
    assert evidence.is_processed is False
    assert evidence.public_time is None
    assert (
        evidence.metadata_json["feed_published_date"]
        == observation.metadata_json["published_date"]
    )
    assert (
        evidence.metadata_json["discovered_at"] == observation.observed_at.isoformat()
    )
    assert await session.scalar(
        select(EvidenceProcessingState.id).where(
            EvidenceProcessingState.raw_evidence_id == evidence.id
        )
    )
    no_extraction.assert_not_awaited()
    monkeypatch.setattr(
        ResearchService,
        "search",
        AsyncMock(return_value=ResearchSearchResult(True, "no_result", "markets", [])),
    )
    context = await AgentService(session)._portfolio_fresh_checks(
        {}, "Important current developments"
    )
    assert context["results"][0]["title"] == "Major unheld supplier changes leadership"
    assert context["results"][0]["content_kind"] == "feed_summary"
    assert context["checks"][0]["fresh_feeds"] == 1
    # Normal reruns neither rediscover nor fetch an unchanged headline.
    assert (await service.poll_feeds())["new_observations"] == 0
    assert (await service.capture_pending())["articles_fetched"] == 0


@pytest.mark.parametrize("headlines_per_feed", [16, 110])
async def test_broad_chat_and_unattended_capture_keep_quiet_publisher_visible(
    workflow_session, monkeypatch, headlines_per_feed
):
    session = workflow_session
    monkeypatch.setattr(settings, "NEWS_FEED_URLS", [])
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 3)
    industry_feed = "https://supplier.example.test/releases.xml"
    busy_feeds = [
        "https://daily.example.test/headlines.xml",
        "https://daily.example.test/markets.xml",
    ]
    session.add_all(
        PublisherFeed(url=url, name=url) for url in [*busy_feeds, industry_feed]
    )
    published_at = datetime.now(UTC) - timedelta(minutes=10)
    supplier_url = "https://supplier.example.test/production-update"
    future_url = "https://supplier.example.test/future"
    undated_url = "https://supplier.example.test/undated"
    responses = {
        feed_url: [
            {
                **item(
                    title="Routine market calendar",
                    url=f"{feed_url}/stories/{rank}",
                    rank=rank,
                ),
                "published_date": published_at.isoformat(),
            }
            for rank in range(1, headlines_per_feed + 1)
        ]
        for feed_url in busy_feeds
    }
    responses[industry_feed] = [
        {
            **item(url=future_url),
            "published_date": (published_at + timedelta(days=1)).isoformat(),
        },
        {**item(url=undated_url, rank=2), "published_date": None},
        {
            **item(
                title="Unheld specialty supplier halted its only plant",
                url=supplier_url,
                rank=19,
            ),
            "content": "The company informed customers of force majeure on a component used across its industry.",
            "published_date": published_at.isoformat(),
        },
    ]
    monkeypatch.setattr(
        NewsIntakeService, "_read_feed", AsyncMock(side_effect=responses.__getitem__)
    )
    documents = {
        row["url"]: replace(
            document(row["url"]), title=row["title"], content=row["content"]
        )
        for entries in responses.values()
        for row in entries
    }
    monkeypatch.setattr(
        IngestionService,
        "fetch_url_document",
        AsyncMock(side_effect=documents.__getitem__),
    )
    no_model = AsyncMock(
        side_effect=AssertionError("Acquisition must not await model work")
    )
    monkeypatch.setattr(ExtractionWorker, "process_evidence", no_model)
    search = AsyncMock(
        return_value=ResearchSearchResult(
            False, "research_provider_limit_exceeded", "markets", []
        )
    )
    monkeypatch.setattr(ResearchService, "search", search)

    @asynccontextmanager
    async def same_session():
        yield session

    coordinator = AutomationCoordinator()
    for job, seconds in (("news_intake", 300), ("news_capture", 10)):
        coordinator.telemetry[job] = JobTelemetry(job, seconds)
    monkeypatch.setattr(
        "investos.services.automation.async_session_maker", same_session
    )
    monkeypatch.setattr(coordinator, "_log_job_action", lambda **kwargs: None)
    await coordinator._run_news_intake()
    await coordinator._run_news_capture()
    assert coordinator.telemetry["news_intake"].last_status == "ok"
    assert coordinator.telemetry["news_capture"].last_status == "ok"
    no_model.assert_not_awaited()
    observation = await session.scalar(
        select(ResearchDiscoveryObservation).where(
            ResearchDiscoveryObservation.url == supplier_url
        )
    )
    assert observation.outcome == "ingested_evidence"
    assert observation.observed_at >= published_at
    assert await session.get(RawEvidence, observation.evidence_id) is not None

    context = compact_fresh_research_context(
        await AgentService(session)._portfolio_fresh_checks(
            {}, "What recently changed in markets?"
        )
    )
    by_url = {candidate["url"]: candidate for candidate in context["results"]}
    assert supplier_url in by_url
    assert future_url not in by_url and undated_url not in by_url
    assert by_url[supplier_url]["evidence_id"] == str(observation.evidence_id)
    assert by_url[supplier_url]["content_kind"] == "feed_summary"
    assert "force majeure" in by_url[supplier_url]["content"]
    assert all(
        "supplier" not in call.kwargs["query"].lower()
        for call in search.await_args_list
    )


async def test_unattended_extraction_interleaves_new_publisher_work_with_backlog(
    workflow_session, monkeypatch
):
    session = workflow_session
    now = datetime.now(UTC)
    monkeypatch.setattr(settings, "NEWS_FEED_URLS", [])
    monkeypatch.setattr(settings, "NEWS_INTAKE_POLL_SECONDS", 300)
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 3)
    older = []
    for age in (6, 5):
        record = await IngestionService(session).ingest_text(
            RawEvidenceCreate(
                title=f"Existing research backlog {age}",
                source_item_type="news",
                content=f"Previously retained source body {age}.",
            ),
            process_now=False,
        )
        record.created_at = now - timedelta(hours=age)
        older.append(record.id)
    await session.commit()
    subscription = await feed(session)
    service = NewsIntakeService(session)
    backfill = "https://example.test/discovered-earlier"
    await service._record(
        subscription, [item(url=backfill)], observed_at=now - timedelta(minutes=30)
    )
    new_urls = [
        "https://example.test/current-release-1",
        "https://example.test/current-release-2",
    ]
    await service._record(
        subscription, [item(url=url) for url in new_urls], observed_at=now
    )

    async def fetch(url):
        return replace(document(url), content=f"Synthetic primary document for {url}")

    monkeypatch.setattr(
        IngestionService, "fetch_url_document", AsyncMock(side_effect=fetch)
    )
    assert (await service.capture_pending())["articles_fetched"] == 3
    records = {
        row.url: row.evidence_id
        for row in await session.scalars(
            select(ResearchDiscoveryObservation).where(
                ResearchDiscoveryObservation.query == subscription.url
            )
        )
    }

    @asynccontextmanager
    async def same_session():
        yield session

    monkeypatch.setattr(
        "investos.services.automation.async_session_maker", same_session
    )
    health = {"state": "healthy"}
    fake_model_health(monkeypatch, health)
    attempts = []
    processing = EvidenceProcessingService(session)

    async def extract(_worker, evidence_id):
        attempts.append(evidence_id)
        record = await session.get(RawEvidence, evidence_id)
        claim = await processing.claim_extraction(record)
        assert claim.claimed
        processing.record_extraction_completed(
            claim.state,
            investment_object_status="no_eligible_objects",
            persisted_object_count=0,
        )
        record.is_processed = True
        await session.commit()
        return {"processing": processing.summary(claim.state)}

    monkeypatch.setattr(ExtractionWorker, "process_evidence", extract)
    coordinator = AutomationCoordinator()
    coordinator.telemetry["evidence_processing"] = JobTelemetry(
        "evidence_processing", 120
    )
    monkeypatch.setattr(coordinator, "_log_job_action", lambda **kwargs: None)

    health["state"] = "open"
    await coordinator._run_evidence_processing()
    assert attempts == []
    assert coordinator.telemetry["evidence_processing"].last_status == "deferred"
    health["state"] = "healthy"
    # One run reads every document due, one at a time here (room for one),
    # alternating new publisher work with the backlog.
    monkeypatch.setattr("investos.services.automation.room_for", lambda role: 1)
    await coordinator._run_evidence_processing()
    assert len(attempts) == 5
    assert attempts[0] == older[0]
    assert attempts[2] == older[1]
    assert {attempts[1], attempts[3]} == {records[url] for url in new_urls}
    assert attempts[4] == records[backfill]


@pytest.mark.parametrize(
    ("feed_host", "release_host", "source_type", "expected"),
    [
        ("authority.example.test", "authority.example.test", "official", "original"),
        ("agency.example.gov", "agency.example.gov", "news", "original"),
        ("data.example.gov", "agency.example.gov", "news", "original"),
        ("different.gov", "agency.example.gov", "news", "recap"),
        ("agency.gov.example.test", "agency.gov.example.test", "news", "recap"),
        ("news.example.test", "agency.example.gov", "news", "recap"),
        ("agency.example.gov", "news.example.test", "news", "recap"),
    ],
)
async def test_dated_official_release_keeps_a_publisher_turn_after_an_outage(
    workflow_session, monkeypatch, feed_host, release_host, source_type, expected
):
    session = workflow_session
    now = datetime.now(UTC)
    monkeypatch.setattr(settings, "NEWS_FEED_URLS", [])
    monkeypatch.setattr(settings, "NEWS_INTAKE_POLL_SECONDS", 300)
    original = f"https://{release_host}/decision"
    undated = f"https://{release_host}/announcement"
    recap = "https://reporting.example.test/recap"
    authority = PublisherFeed(url=f"https://{feed_host}/feed", name="Public agency")
    publisher = PublisherFeed(
        url="https://reporting.example.test/feed", name="News outlet"
    )
    session.add_all(
        [
            authority,
            publisher,
            Source(name=release_host, source_type=source_type),
        ]
    )
    await session.flush()
    service = NewsIntakeService(session)
    await service._record(
        authority,
        [
            item(title="Policy decision released", url=original),
            {
                **item(title="Undated agency announcement", url=undated),
                "published_date": None,
            },
        ],
        observed_at=now - timedelta(minutes=45),
    )
    await service._record(publisher, [item(url=recap)], observed_at=now)
    monkeypatch.setattr(
        IngestionService,
        "fetch_url_document",
        AsyncMock(
            side_effect=lambda url: replace(
                document(url), content=f"Retained original for {url}."
            )
        ),
    )
    await service.capture_pending()
    records = {
        row.url: row
        for row in await session.scalars(
            select(RawEvidence).where(RawEvidence.url.in_((original, recap)))
        )
    }
    assert records[original].public_time is None
    assert (
        await session.get(Source, records[original].source_id)
    ).source_type == source_type
    records[original].created_at = now - timedelta(minutes=44)
    await session.flush()
    queue = EvidenceProcessingService(session)
    assert await queue.evidence_authority(records[original], source_type) == (
        "primary" if expected == "original" else "secondary"
    )
    assert (
        await queue.next_due_evidence(
            model_available=False, prefer_recent_publisher=True
        )
        is None
    )
    assert (
        await queue.next_due_evidence(prefer_recent_publisher=True, public_only=True)
    ).id == records[original if expected == "original" else recap].id


async def test_issuer_current_report_keeps_priority_during_a_filing_backlog(
    workflow_session, monkeypatch
):
    session = workflow_session
    now = datetime.now(UTC)
    monkeypatch.setattr(settings, "NEWS_FEED_URLS", [])
    monkeypatch.setattr(settings, "NEWS_INTAKE_POLL_SECONDS", 300)
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 2)
    # This covers priority turns. Routine-filing aging in oldest-first turns has
    # its own test in test_evidence_processing.py.
    monkeypatch.setattr(settings, "EXTRACTION_ROUTINE_FILING_DELAY_HOURS", 0)
    subscription = PublisherFeed(
        url="https://www.sec.gov/synthetic-test-feed.xml", name="Synthetic EDGAR feed"
    )
    session.add(subscription)
    await session.flush()
    service = NewsIntakeService(session)
    urls = [
        f"https://www.sec.gov/Archives/edgar/data/101/{number:018d}/{number:018d}-index.htm"
        for number in range(3)
    ]
    await service._record(
        subscription,
        [item(title="424B2 - Earlier prospectus", url=urls[0], rank=1)],
        observed_at=now - timedelta(minutes=45),
    )
    await service._record(
        subscription,
        [
            item(title="NPORT-P - Routine holdings report", url=urls[1], rank=1),
            item(title="6-K - Unheld issuer current report", url=urls[2], rank=8),
        ],
        observed_at=now - timedelta(minutes=20),
    )

    async def fetch(url):
        return replace(
            document(url),
            source_item_type="filing",
            content=f"Synthetic filing text for {url}",
        )

    fetcher = AsyncMock(side_effect=fetch)
    monkeypatch.setattr(IngestionService, "fetch_url_document", fetcher)
    assert (await service.capture_pending())["articles_fetched"] == 2
    assert [call.args[0] for call in fetcher.await_args_list] == [urls[2], urls[0]]
    records = {
        row.url: row
        for row in await session.scalars(
            select(RawEvidence).where(RawEvidence.url.in_(urls))
        )
    }
    records[urls[0]].created_at = now - timedelta(minutes=35)
    records[urls[2]].created_at = now - timedelta(minutes=15)
    await session.flush()
    queue = EvidenceProcessingService(session)
    assert (await queue.next_due_evidence()).id == records[urls[0]].id
    assert (await queue.next_due_evidence(prefer_recent_publisher=True)).id == records[
        urls[2]
    ].id

    # A newly observed and captured story must still reach the first pass
    # while previously captured current reports are waiting.
    fresh = "https://example.test/just-published"
    fresh_subscription = await feed(session)
    await service._record(fresh_subscription, [item(url=fresh)], observed_at=now)

    async def fetch_mixed(url):
        return document(url) if url == fresh else await fetch(url)

    monkeypatch.setattr(
        IngestionService, "fetch_url_document", AsyncMock(side_effect=fetch_mixed)
    )
    assert (await service.capture_pending())["articles_fetched"] == 2
    new_story = await session.scalar(
        select(RawEvidence).where(RawEvidence.url == fresh)
    )
    assert new_story is not None
    assert (await queue.next_due_evidence()).id == records[urls[0]].id
    assert (
        await queue.next_due_evidence(prefer_recent_publisher=True)
    ).id == new_story.id

    # Late capture gets a first pass even after the discovery priority window.
    observation = await session.scalar(
        select(ResearchDiscoveryObservation).where(
            ResearchDiscoveryObservation.url == fresh
        )
    )
    observation.observed_at = now - timedelta(minutes=25)
    routine_observation = await session.scalar(
        select(ResearchDiscoveryObservation).where(
            ResearchDiscoveryObservation.url == urls[1]
        )
    )
    assert routine_observation.evidence_id is not None
    routine_observation.observed_at = now
    await session.flush()
    assert (
        await queue.next_due_evidence(prefer_recent_publisher=True)
    ).id == new_story.id

    # A provider outage can outlast the short capture window as well.
    new_story.created_at = now - timedelta(minutes=20)
    await session.flush()
    assert (await queue.next_due_evidence()).id == records[urls[0]].id
    assert (
        await queue.next_due_evidence(prefer_recent_publisher=True)
    ).id == new_story.id

    # The scheduled publisher turn must still exist during a followed-company
    # backfill. Ordinary turns continue working through the followed filings.
    followed = records[urls[0]]
    followed.metadata_json = {
        **(followed.metadata_json or {}),
        "trigger": "company_filing_backfill",
    }
    records[urls[2]].public_time = now - timedelta(days=90)
    new_story.public_time = now - timedelta(minutes=25)
    await session.flush()
    assert (await queue.next_due_evidence()).id == followed.id
    assert (
        await queue.next_due_evidence(prefer_recent_publisher=True)
    ).id == new_story.id

    # The content can be captured from a dated feed before the source page
    # provides a machine-readable publication timestamp.
    new_story.public_time = None
    await session.flush()
    assert (
        await queue.next_due_evidence(prefer_recent_publisher=True)
    ).id == new_story.id
    assert new_story.public_time is None
    assert (await queue.next_due_evidence()).id == followed.id

    for date in (now + timedelta(minutes=10), now - timedelta(days=90)):
        new_story.public_time = date
        await session.flush()
        assert (
            await queue.next_due_evidence(prefer_recent_publisher=True)
        ).id == followed.id

    new_story.public_time = None
    observation.metadata_json = {
        **(observation.metadata_json or {}),
        "publication_basis": None,
        "intake_time_basis": "publisher_feed_updated",
    }
    await session.flush()
    assert (
        await queue.next_due_evidence(prefer_recent_publisher=True)
    ).id == new_story.id
    observation.metadata_json = {
        **observation.metadata_json,
        "intake_time_basis": None,
    }
    await session.flush()
    assert (
        await queue.next_due_evidence(prefer_recent_publisher=True)
    ).id == followed.id

    # A deferral before the first read keeps the first-pass turn. A successful
    # partial read resets the same retry counter but has consumed that turn.
    new_story.public_time = now - timedelta(minutes=25)
    claim = await queue.claim_extraction(new_story)
    assert claim.claimed
    queue.record_provider_deferral(claim.state, reason="Synthetic provider delay")
    await session.flush()
    assert claim.state.extraction_attempt_count == 0
    assert (
        await queue.next_due_evidence(prefer_recent_publisher=True)
    ).id == new_story.id

    text = "A material development. " * 120
    progress = prepare_source_text(text, None)
    window = next_source_window(text, progress, size=600, overlap=40)
    complete_source_window(progress, window, {"summary": "First source window"})
    assert (
        queue.record_source_progress(
            claim.state, new_story, progress, persisted_object_count=1
        )
        is False
    )
    await session.flush()
    assert claim.state.extraction_attempt_count == 0
    assert (
        await queue.next_due_evidence(prefer_recent_publisher=True)
    ).id == followed.id


async def test_public_only_capacity_skips_private_sources_and_private_research_intent(
    workflow_session,
):
    session = workflow_session
    public_source = Source(name="Synthetic public feed", source_type="news")
    private_source = Source(name="Synthetic private receipt", source_type="email")
    session.add_all([public_source, private_source])
    await session.flush()
    now = datetime.now(UTC)
    private = RawEvidence(
        source_id=private_source.id,
        source_item_type="article",
        raw_content_ref="private",
        created_at=now - timedelta(days=1002),
    )
    targeted = RawEvidence(
        source_id=public_source.id,
        source_item_type="article",
        raw_content_ref="targeted",
        created_at=now - timedelta(days=1001),
        metadata_json={"research_question": "Synthetic private question"},
    )
    public = RawEvidence(
        source_id=public_source.id,
        source_item_type="article",
        raw_content_ref="public",
        created_at=now - timedelta(days=1000),
    )
    session.add_all([private, targeted, public])
    await session.flush()
    queue = EvidenceProcessingService(session)
    assert (await queue.next_due_evidence()).id == private.id
    assert (await queue.next_due_evidence(public_only=True)).id == public.id
    assert not private.is_processed and not targeted.is_processed


async def test_current_context_counts_each_publisher_url_once_before_the_read_limit(
    workflow_session,
):
    session = workflow_session
    now = datetime.now(UTC)
    subscription = await feed(session)
    subscription.last_status = "ok"
    subscription.last_success_at = now
    repeated = "https://example.test/repeated"
    lead = "https://example.test/distinct"
    session.add_all(
        [
            ResearchDiscoveryObservation(
                provider="publisher_feed",
                query=subscription.url,
                effective_query=subscription.url,
                search_title=subscription.name,
                result_rank=rank,
                result_title=f"Revision {idx}",
                url=url,
                content_kind="feed_summary",
                outcome="ingested_evidence",
                observed_at=now - timedelta(seconds=idx),
                metadata_json={
                    "feed_id": str(subscription.id),
                    "published_date": (now - timedelta(hours=1)).isoformat(),
                },
            )
            for idx, (url, rank) in enumerate([(repeated, 1)] * 205 + [(lead, 2)])
        ]
    )
    await session.flush()
    result = await NewsIntakeService(session).recent_context(as_of=now)
    assert [(row["url"], row["title"]) for row in result["results"]] == [
        (repeated, "Revision 0"),
        (lead, "Revision 205"),
    ]


async def test_pausing_feed_preserves_leads_without_fetching_them(
    workflow_session, monkeypatch
):
    session = workflow_session
    subscription = await feed(session)
    service = NewsIntakeService(session)
    await service._record(subscription, [item()])
    subscription.enabled = False
    await session.flush()
    fetcher = AsyncMock(side_effect=AssertionError("Paused feed cannot fetch"))
    monkeypatch.setattr(IngestionService, "fetch_url_document", fetcher)
    assert (await service.capture_pending())["articles_fetched"] == 0
    status = await service.status()
    assert status["pending_count"] == 0
    assert status["oldest_pending_at"] is None
    assert status["total"] == 1
    fetcher.assert_not_awaited()


async def test_autonomous_feed_captures_captions_and_retains_unreadable_video(
    workflow_session, monkeypatch
):
    monkeypatch.setattr(settings, "NEWS_FEED_URLS", [])
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 2)
    subscription = await feed(workflow_session)
    available = "https://youtu.be/CaseAudio01"
    missing = "https://www.youtube.com/live/CaseAudio02"
    monkeypatch.setattr(
        NewsIntakeService,
        "_read_feed",
        AsyncMock(return_value=[item(url=available), item(url=missing, rank=2)]),
    )

    async def captions(video_id):
        if video_id == "CaseAudio02":
            raise TranscriptsDisabled(video_id)
        return [SimpleNamespace(text="The supplier has paused shipments.")]

    monkeypatch.setattr(YouTubeService, "_read_captions", staticmethod(captions))
    no_html = AsyncMock(
        side_effect=AssertionError("Do not read the watch page as a transcript")
    )
    monkeypatch.setattr(IngestionService, "_fetch_public_document", no_html)
    service = NewsIntakeService(workflow_session)
    await service.poll_feeds()
    run = await service.capture_pending()
    assert run["articles_fetched"] == run["articles_failed"] == 1
    rows = {
        row.url: row
        for row in await workflow_session.scalars(
            select(ResearchDiscoveryObservation).where(
                ResearchDiscoveryObservation.query == subscription.url
            )
        )
    }
    evidence = await workflow_session.get(RawEvidence, rows[available].evidence_id)
    assert evidence.source_item_type == "video_transcript"
    assert evidence.metadata_json["representation"] == "caption_transcript"
    assert evidence.metadata_json["canonical_source_url"] == (
        "https://www.youtube.com/watch?v=CaseAudio01"
    )
    assert not evidence.is_processed
    detail = await SourceService(workflow_session).get_evidence_detail(evidence.id)
    assert detail["origin_kind"] == "automation"
    assert detail["origin_label"] == "Publisher feed intake"
    assert rows[missing].outcome == "fetch_content_unavailable"
    assert rows[missing].evidence_id is None
    assert "No public YouTube captions" in rows[missing].error
    assert (await service.capture_pending())["articles_failed"] == 0
    no_html.assert_not_awaited()


async def test_expired_capture_is_retained_outside_the_queue(workflow_session):
    service = NewsIntakeService(workflow_session)
    subscription = await feed(workflow_session)
    expired = datetime.now(UTC) - timedelta(
        hours=settings.NEWS_INTAKE_LOOKBACK_HOURS + 1
    )
    entry = item()
    entry["published_date"] = expired.isoformat()
    await service._record(subscription, [entry], observed_at=expired)
    await service._record(subscription, [item(url="https://example.test/recent")])
    status = await service.status()
    assert status["pending_count"] == 1
    assert status["oldest_pending_at"] > expired
    assert status["total"] == 2


async def test_stale_feed_checkpoint_is_not_current_coverage(workflow_session):
    session = workflow_session
    subscription = await feed(session)
    service = NewsIntakeService(session)
    await service._record(subscription, [item()])
    subscription.last_success_at = datetime.now(UTC) - timedelta(hours=2)
    await session.flush()
    context = await service.recent_context()
    assert context["results"] == []
    assert context["checks"][0]["status"] == "no_fresh_feed_checks"
    assert context["checks"][0]["fresh_feeds"] == 0
    assert context["checks"][0]["enabled_feeds"] == 1
    assert (await service.status())["pending_count"] >= 1


async def test_feed_backfill_stays_in_history_without_displacing_current_leads(
    workflow_session,
):
    service = NewsIntakeService(workflow_session)
    subscription = await feed(workflow_session)
    now = datetime.now(UTC)
    fresh = item(url="https://example.test/current")
    await service._record(subscription, [fresh], observed_at=now - timedelta(minutes=1))
    archive_date = (now - timedelta(days=90)).isoformat()
    await service._record(
        subscription,
        [
            {
                **item(url=f"https://example.test/archive/{i}"),
                "published_date": archive_date,
            }
            for i in range(25)
        ],
        observed_at=now,
    )
    current = await service.status(current_only=True)
    assert current["total"] == 26
    assert [row["url"] for row in current["items"]] == [fresh["url"]]
    assert len((await service.status())["items"]) == 20
    general = SourceService(workflow_session)
    assert len(await general.list_discovery_observations()) == 26
    assert (
        await general.list_discovery_observations(exclude_provider="publisher_feed")
        == []
    )


async def test_official_feeds_are_durable_defaults(workflow_session, monkeypatch):
    service = NewsIntakeService(workflow_session)
    monkeypatch.setattr(
        settings, "NEWS_FEED_URLS", Settings.model_construct().NEWS_FEED_URLS
    )
    await service.ensure_defaults()
    feeds = list(await workflow_session.scalars(select(PublisherFeed)))
    assert {row.url for row in feeds} == set(settings.NEWS_FEED_URLS)
    official = [row for row in feeds if row.url.startswith("https://www.sec.gov/")]
    assert len(official) == 4
    assert any("type=8-K" in row.url for row in official)
    assert any("type=6-K" in row.url for row in official)
    assert any(
        row.url.startswith("https://www.globenewswire.com/AtomFeed/subjectcode/")
        and "Management%20Changes" in row.url
        for row in feeds
    )
    assert any(row.url.startswith("https://www.federalreserve.gov/") for row in feeds)
    assert any(row.url.startswith("https://www.youtube.com/feeds/") for row in feeds)
    assert sum(row.url.startswith("https://www.bls.gov/feed/") for row in feeds) == 2
    official[0].enabled = False
    await workflow_session.flush()
    await service.ensure_defaults()
    assert len(list(await workflow_session.scalars(select(PublisherFeed)))) == len(
        feeds
    )
    assert official[0].enabled is False


async def test_feed_api_paginates_retained_discoveries_and_pause_is_durable(
    workflow_session, monkeypatch
):
    session = workflow_session
    subscription = await feed(session)
    service = NewsIntakeService(session)
    await service._record(
        subscription,
        [
            item(url=f"https://example.test/story{i}", title="50X Jobs", rank=i + 1)
            for i in range(24)
        ],
    )
    archived = item(title="50% Jobs", url="https://example.test/old_story", rank=25)
    await service._record(
        subscription,
        [archived],
        observed_at=datetime.now(UTC)
        - timedelta(hours=settings.NEWS_INTAKE_LOOKBACK_HOURS + 1),
    )

    async def override():
        yield session

    app.dependency_overrides[get_session] = override
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
            headers={"Origin": "http://127.0.0.1:3000"},
        ) as client:
            first = await client.get("/api/news-intake")
            second = await client.get("/api/news-intake?offset=20")
            assert first.status_code == second.status_code == 200
            assert len(first.json()["items"]) == 20
            assert len(second.json()["items"]) == 5
            assert (
                len({r["id"] for r in first.json()["items"] + second.json()["items"]})
                == 25
            )
            assert all("snippet" not in r for r in first.json()["items"])
            matched = await client.get("/api/news-intake", params={"query": "50% JOBS"})
            assert matched.status_code == 200
            assert matched.json()["total"] == 25
            assert matched.json()["match_count"] == 1
            [lead] = matched.json()["items"]
            assert lead["url"] == archived["url"]
            assert lead["evidence_saved_at"] is None
            assert lead["extraction_status"] is None
            by_url = await client.get("/api/news-intake", params={"query": "old_story"})
            assert by_url.json()["items"] == [lead]
            by_feed = await client.get(
                "/api/news-intake",
                params={"query": "synthetic publisher", "offset": 20},
            )
            assert by_feed.json()["match_count"] == 25
            assert len(by_feed.json()["items"]) == 5
            within_current = await client.get(
                "/api/news-intake", params={"query": "50% jobs", "current_only": True}
            )
            assert within_current.json()["match_count"] == 0
            paused = await client.patch(
                f"/api/news-intake/feeds/{subscription.id}", json={"enabled": False}
            )
            assert paused.status_code == 200
            monkeypatch.setattr(settings, "NEWS_FEED_URLS", [subscription.url])
            await service.ensure_defaults()
            await session.refresh(subscription)
            assert subscription.enabled is False
            blocked = await client.post(
                "/api/news-intake/feeds",
                json={"name": "Unsafe", "url": "http://127.0.0.1/private"},
            )
            assert blocked.status_code == 400
    finally:
        app.dependency_overrides.pop(get_session, None)


@pytest.mark.parametrize("http_status", [401, 503])
async def test_fetch_failure_distinguishes_access_requirements_from_retryable_leads(
    workflow_session, monkeypatch, http_status
):
    session = workflow_session
    subscription = await feed(session)
    service = NewsIntakeService(session)
    entry = item()
    await service._record(subscription, [entry])
    fetcher = AsyncMock(
        side_effect=UrlFetchNetworkError(
            "Synthetic publisher failure", status_code=http_status
        )
    )
    monkeypatch.setattr(IngestionService, "fetch_url_document", fetcher)
    result = await service.capture_pending()
    row = await session.scalar(
        select(ResearchDiscoveryObservation).where(
            ResearchDiscoveryObservation.query == subscription.url
        )
    )
    assert result["articles_failed"] == 1
    assert row.evidence_id is None
    assert row.metadata_json["fetch_attempts"] == 1
    if http_status == 401:
        assert row.outcome == "fetch_access_required"
        assert "next_fetch_at" not in row.metadata_json
    else:
        assert row.outcome == "fetch_failed"
        assert row.metadata_json["next_fetch_at"] > datetime.now(UTC).isoformat()
    assert await service._record(subscription, [entry]) == 0
    assert (await service.capture_pending())["articles_failed"] == 0
    fetcher.assert_awaited_once()


async def test_crash_after_raw_commit_recovers_existing_receipt(
    workflow_session, monkeypatch
):
    session = workflow_session
    subscription = await feed(session)
    service = NewsIntakeService(session)
    await service._record(subscription, [item()])
    row = await session.scalar(
        select(ResearchDiscoveryObservation).where(
            ResearchDiscoveryObservation.query == subscription.url
        )
    )
    evidence = await IngestionService(session).ingest_text(
        RawEvidenceCreate(
            title="Previously committed source",
            source_item_type="news",
            content="Previously fetched and committed source text.",
            metadata_json={"discovery_observation_id": str(row.id)},
        ),
        process_now=False,
    )
    fetcher = AsyncMock(
        side_effect=AssertionError("Committed receipt must be reconciled")
    )
    monkeypatch.setattr(IngestionService, "fetch_url_document", fetcher)
    before = await session.scalar(select(func.count()).select_from(RawEvidence))
    result = await service.capture_pending()
    assert result["articles_fetched"] == 0
    assert result["articles_recovered"] == 1
    assert row.evidence_id == evidence.id
    assert row.metadata_json["recovered_receipt"] is True
    assert await session.scalar(select(func.count()).select_from(RawEvidence)) == before
    fetcher.assert_not_awaited()


async def test_priority_fetch_reserves_capacity_for_oldest_lead(
    workflow_session, monkeypatch
):
    session = workflow_session
    subscription = await feed(session)
    service = NewsIntakeService(session)
    now = datetime.now(UTC)
    await service._record(
        subscription,
        [
            {
                **item(url="https://example.test/old", rank=90),
                "published_date": (now - timedelta(hours=3)).isoformat(),
            }
        ],
        observed_at=now - timedelta(hours=2),
    )
    await service._record(
        subscription,
        [item(url=f"https://example.test/new{i}", rank=1) for i in range(5)],
        observed_at=now,
    )
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 3)
    fetcher = AsyncMock(side_effect=document)
    monkeypatch.setattr(IngestionService, "fetch_url_document", fetcher)
    assert (await service.capture_pending())["articles_fetched"] == 3
    assert "https://example.test/old" in [a.args[0] for a in fetcher.await_args_list]


async def test_backlog_slot_rotates_between_publishers_across_batches(
    workflow_session, monkeypatch
):
    session = workflow_session
    service = NewsIntakeService(session)
    busy, busy_second_feed, quieter, daily_headlines = [
        await feed(session) for _ in range(4)
    ]
    quieter.url = "https://data.example/releases.rss"
    daily_headlines.url = "https://daily.example/top-stories.rss"
    await session.flush()
    now = datetime.now(UTC)
    busy_oldest = "https://example.test/oldest"
    busy_next = "https://example.test/next-oldest"
    release = "https://data.example/survey-release"
    for subscription, url, age in (
        (busy, busy_oldest, 40),
        (busy_second_feed, busy_next, 30),
        (quieter, release, 15),
    ):
        await service._record(
            subscription,
            [item(url=url, rank=18)],
            observed_at=now - timedelta(minutes=age),
        )

    fetcher = AsyncMock(side_effect=document)
    monkeypatch.setattr(IngestionService, "fetch_url_document", fetcher)
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 3)

    for cycle, backlog_url in enumerate((busy_oldest, release, busy_next)):
        # A new dispatcher reads the durable publisher rotation from the queue.
        service = NewsIntakeService(session)
        headline_urls = [
            f"https://{host}/fresh-{cycle}"
            for host in ("example.test", "daily.example")
        ]
        await service._record(busy, [item(url=headline_urls[0])])
        await service._record(daily_headlines, [item(url=headline_urls[1])])
        fetcher.reset_mock()
        assert (await service.capture_pending())["articles_fetched"] == 3
        assert [call.args[0] for call in fetcher.await_args_list][-1] == backlog_url
        assert {call.args[0] for call in fetcher.await_args_list[:-1]} == set(
            headline_urls
        )


async def test_busy_subscriptions_on_one_host_cannot_fill_the_priority_batch(
    workflow_session, monkeypatch
):
    session = workflow_session
    service = NewsIntakeService(session)
    first_subscription, second_subscription, quieter_publisher = [
        await feed(session) for _ in range(3)
    ]
    quieter_publisher.url = f"https://independent.example/{uuid4()}/rss"
    now = datetime.now(UTC)
    oldest = "https://example.test/earlier"
    independent = "https://independent.example/supplier-update"
    await service._record(
        first_subscription,
        [item(url=oldest, rank=90)],
        observed_at=now - timedelta(minutes=10),
    )
    await service._record(first_subscription, [item(url="https://example.test/a")])
    await service._record(second_subscription, [item(url="https://example.test/b")])
    await service._record(quieter_publisher, [item(url=independent, rank=3)])
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 3)
    fetcher = AsyncMock(side_effect=document)
    monkeypatch.setattr(IngestionService, "fetch_url_document", fetcher)

    assert (await service.capture_pending())["articles_fetched"] == 3
    selected = {call.args[0] for call in fetcher.await_args_list}
    assert {oldest, independent} <= selected
    assert len(selected & {"https://example.test/a", "https://example.test/b"}) == 1


async def test_new_source_gets_priority_without_dropping_revisions(
    workflow_session, monkeypatch
):
    service = NewsIntakeService(workflow_session)
    subscription = await feed(workflow_session)
    fetcher = AsyncMock(side_effect=document)
    monkeypatch.setattr(IngestionService, "fetch_url_document", fetcher)
    monkeypatch.setattr(settings, "NEWS_INTAKE_FETCH_BATCH_SIZE", 2)
    live_page = item(url="https://example.test/live")
    await service._record(subscription, [live_page])
    await service.capture_pending()
    now = datetime.now(UTC)
    await service._record(
        subscription,
        [item(url="https://example.test/older", rank=90)],
        observed_at=now - timedelta(minutes=15),
    )
    await service._record(
        subscription,
        [
            {**live_page, "title": "New live page update"},
            item(url="https://example.test/first-report", rank=18),
        ],
    )
    fetcher.reset_mock()
    await service.capture_pending()
    assert {call.args[0] for call in fetcher.await_args_list} == {
        "https://example.test/older",
        "https://example.test/first-report",
    }
    await service.capture_pending()
    assert fetcher.await_args.args[0] == live_page["url"]


async def test_lost_fetch_lease_cannot_write_a_second_workers_result(
    workflow_session, monkeypatch
):
    session = workflow_session
    subscription = await feed(session)
    service = NewsIntakeService(session)
    await service._record(subscription, [item()])

    async def steal_lease(_self, url):
        row = await session.scalar(
            select(ResearchDiscoveryObservation).where(
                ResearchDiscoveryObservation.query == subscription.url
            )
        )
        row.metadata_json = {**row.metadata_json, "fetch_token": "another-worker"}
        await session.commit()
        return document(url)

    monkeypatch.setattr(IngestionService, "fetch_url_document", steal_lease)
    before = await session.scalar(select(func.count()).select_from(RawEvidence))
    assert (await service.capture_pending())["articles_fetched"] == 0
    assert await session.scalar(select(func.count()).select_from(RawEvidence)) == before
