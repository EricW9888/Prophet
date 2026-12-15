"""Portfolio history marks evidence about the portfolio's companies, nothing else."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from investos.models.entity import Entity, Security
from investos.models.evidence import RawEvidence, SourceItem
from investos.models.graph import Edge
from investos.models.knowledge import Fact
from investos.models.portfolio import Position
from investos.services.portfolio_history import PortfolioHistoryService
from tests.test_investor_workflows import source_records, workflow_session  # noqa: F401


async def test_only_evidence_about_held_companies_marks_the_history(workflow_session):
    session = workflow_session
    raw, _ = await source_records(session)
    now = datetime.now(UTC)
    held = Entity(name=f"Synthetic Held {uuid4().hex[:6]}", entity_type="company")
    session.add(held)
    await session.flush()
    security = Security(
        entity_id=held.id,
        ticker=f"SH{uuid4().hex[:4].upper()}",
        asset_class="equity",
        instrument_type="common_stock",
    )
    session.add(security)
    await session.flush()
    session.add(
        Position(
            security_id=security.id,
            direction="long",
            list_type="holding",
            quantity=1,
            market_value=10,
        )
    )

    def evidence(title, **extra):
        return RawEvidence(
            source_id=raw.source_id,
            source_item_type="news",
            title=title,
            ingest_time=now - timedelta(hours=1),
            **extra,
        )

    about = evidence("Held company signs a supply agreement")
    unrelated = evidence("How to apologize to your partner")
    own_filing = evidence(
        "10-Q - SYNTHETIC HELD INC", metadata_json={"entity_id": str(held.id)}
    )
    # A research capture stored before captures kept their page's title.
    run_name = "Autonomous Discovery: Determine whether the supplied evidence..."
    captured = evidence(
        run_name,
        url="https://news.example/held-raises-guidance",
        metadata_json={
            "entity_id": str(held.id),
            "search_title": run_name,
            "page_title": "Held company raises its guidance",
            "content_origin": "direct_page",
        },
    )
    session.add_all([about, unrelated, own_filing, captured])
    await session.flush()
    item = SourceItem(raw_evidence_id=about.id, source_id=raw.source_id)
    session.add(item)
    await session.flush()
    fact = Fact(
        statement="The company signed a supply agreement.",
        fact_type="operational",
        source_item_id=item.id,
        confidence=0.8,
        tier="hard_fact",
        importance="medium",
        directness="primary",
        novelty="new",
        contradiction_role="neutral",
    )
    session.add(fact)
    await session.flush()
    session.add(
        Edge(
            source_type="fact",
            source_id=fact.id,
            target_type="entity",
            target_id=held.id,
            relationship_type="about",
        )
    )
    await session.flush()

    events, _ = await PortfolioHistoryService(session)._events(
        [], now - timedelta(days=1), now
    )
    research = {event.label for event in events if event.kind == "research"}

    assert "Held company signs a supply agreement" in research
    assert "10-Q - SYNTHETIC HELD INC" in research
    assert "How to apologize to your partner" not in research
    # Named by its page, never by the research run that fetched it.
    assert "Held company raises its guidance" in research
    assert run_name not in research


async def test_a_late_received_report_is_marked_where_it_was_published(
    workflow_session,
):
    session = workflow_session
    raw, _ = await source_records(session)
    now = datetime.now(UTC)
    held = Entity(name=f"Synthetic Held {uuid4().hex[:6]}", entity_type="company")
    session.add(held)
    await session.flush()
    security = Security(
        entity_id=held.id,
        ticker=f"SH{uuid4().hex[:4].upper()}",
        asset_class="equity",
        instrument_type="common_stock",
    )
    session.add(security)
    await session.flush()
    session.add(
        Position(
            security_id=security.id,
            direction="long",
            list_type="holding",
            quantity=1,
            market_value=10,
        )
    )
    published = now - timedelta(days=20)
    filed_late = RawEvidence(
        source_id=raw.source_id,
        source_item_type="filing",
        title="10-Q - SYNTHETIC HELD INC (late)",
        public_time=published,
        ingest_time=now - timedelta(hours=1),
        metadata_json={"entity_id": str(held.id)},
    )
    before_window = RawEvidence(
        source_id=raw.source_id,
        source_item_type="filing",
        title="10-K - SYNTHETIC HELD INC (old)",
        public_time=now - timedelta(days=90),
        ingest_time=now - timedelta(hours=1),
        metadata_json={"entity_id": str(held.id)},
    )
    session.add_all([filed_late, before_window])
    await session.flush()

    events, _ = await PortfolioHistoryService(session)._events(
        [], now - timedelta(days=31), now
    )
    marks = {event.label: event for event in events if event.kind == "research"}

    late = marks["10-Q - SYNTHETIC HELD INC (late)"]
    assert late.at == published
    assert late.detail.startswith(f"Published {published:%b} {published.day},")
    assert "Prophet received it" in late.detail
    # Published before the window: not on this chart, though received inside it.
    assert "10-K - SYNTHETIC HELD INC (old)" not in marks


async def test_paper_run_watches_stay_off_the_investors_timeline(workflow_session):
    from investos.models.watcher import PAPER_RUN_SOURCE, ActiveWatcher

    session = workflow_session
    now = datetime.now(UTC)

    def watch(source, objective):
        return ActiveWatcher(
            id=uuid4(),
            source=source,
            ticker="SYNTH",
            condition_type="price_below",
            condition_params_json={"threshold": 3},
            objective=objective,
            adjustment_plan="Read the latest filing before acting.",
            status="triggered",
            is_active=False,
            triggered_at=now - timedelta(hours=1),
            trigger_detail="Closed below the threshold.",
        )

    session.add_all(
        [
            watch("chat", "Reassess the holding below $3"),
            watch(PAPER_RUN_SOURCE, "Shadow: capture upside if earnings confirm"),
        ]
    )
    await session.flush()

    events, _ = await PortfolioHistoryService(session)._events(
        [], now - timedelta(days=1), now
    )
    alerts = {event.label for event in events if event.kind == "alert"}

    assert "Reassess the holding below $3" in alerts
    assert "Shadow: capture upside if earnings confirm" not in alerts
