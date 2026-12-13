"""The Feed puts the owner's companies first without hiding critical news elsewhere."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

from investos.api.routes.timeline import (
    FOLLOWED_SUBJECT_BONUS,
    IMPORTANCE_SCORE,
    _exposure_by_entity,
    get_timeline,
)
from investos.config import settings
from investos.core.prompting import compact_fresh_research_context
from investos.models.entity import Entity, Security
from investos.models.evidence import (
    RawEvidence,
    ResearchDiscoveryObservation,
    SourceItem,
)
from investos.models.graph import Edge
from investos.models.knowledge import Event, Fact
from investos.models.knowledge_mutation import KnowledgeMutation
from investos.models.portfolio import Position
from investos.models.source import Source
from investos.services import briefing
from investos.services.agent import AgentService
from investos.services.graph import GraphService
from investos.services.portfolio_lookahead import PortfolioLookaheadService
from investos.services.research import ResearchSearchResult, ResearchService
from investos.services.source_passages import bind_source_passage
from tests.test_investor_workflows import workflow_session  # noqa: F401


def test_a_critical_item_elsewhere_still_outranks_a_medium_one_about_a_holding():
    weight = 0.45  # importance's share of the fact score
    critical_elsewhere = IMPORTANCE_SCORE["critical"] * weight
    medium_followed = IMPORTANCE_SCORE["medium"] * weight + FOLLOWED_SUBJECT_BONUS
    assert critical_elsewhere > medium_followed


async def _fact(session, statement, entity, importance="high"):
    source = Source(name=f"Feed relevance {uuid4().hex}", source_type="web_research")
    session.add(source)
    await session.flush()
    evidence = RawEvidence(
        source_id=source.id, source_item_type="web_research", title=statement
    )
    session.add(evidence)
    await session.flush()
    item = SourceItem(
        raw_evidence_id=evidence.id,
        source_id=source.id,
        extracted_text=statement,
        summary=statement,
        processing_status="processed",
    )
    session.add(item)
    await session.flush()
    fact = Fact(
        statement=statement,
        fact_type="observation",
        source_item_id=item.id,
        tier="hard_fact",
        importance=importance,
        directness="primary",
        novelty="breaking",
        contradiction_role="neutral",
        confidence=0.9,
    )
    session.add(fact)
    await session.flush()
    session.add(
        Edge(
            source_type="fact",
            source_id=fact.id,
            target_type="entity",
            target_id=entity.id,
            relationship_type="mentions",
        )
    )
    return fact


async def test_an_item_about_a_followed_company_outranks_an_equal_one_elsewhere(
    workflow_session,
):
    session = workflow_session
    tag = uuid4().hex[:6].upper()
    held = Entity(name=f"Held{tag} Inc", entity_type="company")
    other = Entity(name=f"Other{tag} Inc", entity_type="company")
    session.add_all([held, other])
    await session.flush()
    security = Security(
        entity_id=held.id,
        ticker=f"H{tag}",
        asset_class="equity",
        instrument_type="common_stock",
    )
    session.add(security)
    await session.flush()
    session.add(
        Position(
            security_id=security.id, direction="long", list_type="holding", quantity=1
        )
    )
    elsewhere = await _fact(session, f"Other{tag} raised guidance.", other)
    about_held = await _fact(session, f"Held{tag} raised guidance.", held)
    await session.commit()

    items = await get_timeline(limit=50, item_type="fact", session=session)
    order = [item.id for item in items]
    assert order.index(about_held.id) < order.index(elsewhere.id)


def test_a_contradiction_counts_fully_only_while_the_news_is_new():
    from types import SimpleNamespace

    from investos.api.routes.timeline import _fact_signal_score

    def fact(novelty):
        return SimpleNamespace(
            importance="high",
            directness="secondary",
            novelty=novelty,
            contradiction_role="contradicts_consensus",
            tier="hard_fact",
        )

    fresh, old = _fact_signal_score(fact("breaking")), _fact_signal_score(
        fact("historical")
    )
    # The gap is the novelty term plus most of the contradiction bonus.
    assert fresh - old > 0.25


async def test_a_fresh_material_event_outranks_an_old_critical_fact(
    workflow_session,
):
    """Events share the facts' scale once extraction rates them (#482);
    events from before keep their old score."""
    from datetime import UTC, datetime, timedelta

    from investos.api.routes.timeline import _event_signal_score
    from investos.models.knowledge import Event

    session = workflow_session
    entity = Entity(name=f"Feed event {uuid4().hex[:6]} Inc", entity_type="company")
    session.add(entity)
    await session.flush()
    old = await _fact(session, "Synthetic old critical figure", entity, "critical")
    old.event_time = datetime(2020, 3, 31, tzinfo=UTC)
    old.novelty = "historical"
    now = datetime.now(UTC)
    rated = Event(
        title="Synthetic acquisition announced",
        description="Synthetic acquisition announced",
        event_type="acquisition",
        event_time=now - timedelta(hours=1),
        public_time=now - timedelta(hours=1),
        importance="critical",
        directness="primary",
        tier="hard_fact",
    )
    legacy = Event(
        title="Synthetic legacy event",
        description="Synthetic legacy event",
        event_type="filing",
        event_time=now - timedelta(hours=1),
    )
    session.add_all([rated, legacy])
    await session.flush()
    for event in (rated, legacy):
        session.add(
            Edge(
                source_type="event",
                source_id=event.id,
                target_type="entity",
                target_id=entity.id,
                relationship_type="mentions",
            )
        )
    await session.flush()

    items = await get_timeline(limit=50, session=session)
    order = [item.text for item in items]
    assert order.index("Synthetic acquisition announced") < order.index(
        "Synthetic old critical figure"
    )
    shown = {item.text: item for item in items}
    assert shown["Synthetic acquisition announced"].importance == "critical"
    assert shown["Synthetic legacy event"].signal_score == _event_signal_score(legacy)


async def test_needs_attention_is_filtered_before_the_limit(workflow_session):
    """Breaking news ranked below older critical facts still fills the
    attention view; an undated, non-breaking item is not attention; a
    projection dated ahead is labelled expected, not happened."""
    from datetime import UTC, datetime, timedelta

    session = workflow_session
    entity = Entity(name=f"Feed view {uuid4().hex[:6]} Inc", entity_type="company")
    session.add(entity)
    await session.flush()
    old = await _fact(session, "Synthetic old critical result", entity, "critical")
    old.event_time = datetime(2020, 3, 31, tzinfo=UTC)
    old.novelty = "historical"
    news = await _fact(session, "Synthetic breaking development", entity, "medium")
    news.event_time = datetime.now(UTC) - timedelta(hours=2)
    undated = await _fact(session, "Synthetic undated risk wording", entity, "high")
    undated.novelty = "confirming"
    future = datetime.now(UTC) + timedelta(days=200)
    announcement = f"Synthetic event is scheduled for {future.date()}."
    ahead = await _fact(session, announcement, entity, "high")
    ahead.event_time = future
    await session.flush()

    everything = await get_timeline(limit=50, view="all", session=session)
    texts = {item.text for item in everything}
    assert {"Synthetic old critical result", "Synthetic breaking development"} <= texts
    attention = await get_timeline(limit=50, view="attention", session=session)
    shown = {item.text: item for item in attention}
    assert "Synthetic breaking development" in shown
    assert "Synthetic old critical result" not in shown
    assert "Synthetic undated risk wording" not in shown
    assert shown[announcement].display_time_label == "expected"
    first = await get_timeline(limit=1, view="attention", session=session)
    assert first and first[0].text != "Synthetic old critical result"
    history = await get_timeline(limit=50, view="history", session=session)
    assert "Synthetic old critical result" in {item.text for item in history}


async def test_reported_period_cannot_resurface_as_a_future_development(
    workflow_session, monkeypatch
):
    session = workflow_session
    issuer = Entity(name="Synthetic Reporting Period Inc", entity_type="company")
    session.add(issuer)
    await session.flush()
    now = datetime.now(UTC)
    day = datetime(now.year + 1, 12, 31, tzinfo=UTC)
    published = now - timedelta(days=42)
    actual = await _fact(
        session, "Most output in fiscal 2026 used the new node.", issuer
    )
    schedule = await _fact(
        session, f"The next earnings call is on December 31, {day.year}.", issuer
    )
    cards = []
    schedule_receipt = None
    for fact in (actual, schedule):
        fact.event_time = day
        fact.public_time = published
        fact.ingest_time = published + timedelta(days=1)
        fact.created_at = now
        source_item = await session.get(SourceItem, fact.source_item_id)
        if fact is schedule:
            schedule_receipt = await session.get(
                RawEvidence, source_item.raw_evidence_id
            )
            schedule_receipt.url = "https://example.test/investor-calendar"
        cards.append(
            briefing.BriefingStory(
                key=f"evidence:{source_item.raw_evidence_id}",
                evidence_id=str(source_item.raw_evidence_id),
                statements=[fact.statement],
                lead_statement=fact.statement,
                when=day.isoformat(),
                when_label="expected",
            )
        )
    await session.flush()

    feed = {item.id: item for item in await get_timeline(limit=50, session=session)}
    assert feed[actual.id].event_time is None
    assert feed[actual.id].display_time == published
    assert feed[actual.id].display_time_label == "published"
    assert feed[schedule.id].display_time_label == "expected"
    current = await get_timeline(limit=50, view="briefing", session=session)
    assert {item.id for item in current}.isdisjoint({actual.id})
    assert schedule.id in {item.id for item in current}

    stored = briefing.Briefing(
        basis="model", generated_at=now, reviewed_at=now, stories=cards
    )
    monkeypatch.setattr(briefing, "read_briefing", lambda: stored)
    restored = await briefing.current_briefing(session)
    assert restored.stories[0].when_label == "published"
    assert restored.stories[0].when == published.isoformat()
    assert restored.stories[0].upcoming.statement == schedule.statement
    assert restored.stories[0].upcoming.evidence_id == str(schedule_receipt.id)
    assert restored.stories[1] == cards[1].model_copy(
        update={"source_name": "example.test", "url": schedule_receipt.url}
    )
    assert stored.stories[0].when_label == "expected"
    detail = await GraphService(session).get_node_detail(
        node_type="fact", node_id=actual.id
    )
    assert detail.properties.get("event_time") is None
    assert actual.event_time == day
    dates = await PortfolioLookaheadService(session)._scheduled_events(
        positions=[{"entity_id": str(issuer.id), "ticker": "SYNTH"}],
        now=now,
        horizon=day + timedelta(days=1),
    )
    assert [item["event_id"] for item in dates] == [str(schedule.id)]
    assert dates[0]["evidence_id"] == str(schedule_receipt.id)
    schedule_receipt.metadata_json = {"knowledge_promotion_status": "quarantined"}
    await session.flush()
    restored = await briefing.current_briefing(session)
    assert restored.stories[0].upcoming is None


async def test_views_can_find_eligible_items_beyond_newest_rows(workflow_session):
    from datetime import UTC, datetime, timedelta

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from investos.api.routes.timeline import router
    from investos.db import get_session

    session = workflow_session
    entity = Entity(name=f"Feed backlog {uuid4().hex[:6]} Inc", entity_type="company")
    session.add(entity)
    await session.flush()
    now = datetime.now(UTC)
    past = await _fact(session, "Historical factory opening", entity)
    past.created_at = now - timedelta(hours=3)
    past.event_time = now - timedelta(days=30)
    fresh = await _fact(session, "Factory shutdown announced", entity)
    fresh.created_at = now - timedelta(hours=2)
    fresh.event_time = now - timedelta(hours=2)
    boilerplate = await _fact(session, "Undated boilerplate", entity)
    boilerplate.created_at = now - timedelta(hours=1)
    boilerplate.ingest_time = now - timedelta(days=30)
    await session.flush()

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: session
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        for view, expected in (("attention", fresh.id), ("history", past.id)):
            response = await client.get(
                "/timeline", params={"limit": 1, "item_type": "fact", "view": view}
            )
            response.raise_for_status()
            assert [item["id"] for item in response.json()] == [str(expected)]


async def test_attention_keeps_due_claims_beyond_recent_scheduled_claims(
    workflow_session,
):
    from datetime import UTC, datetime, timedelta

    from investos.models.catalog import SourceClaimRecord
    from investos.models.knowledge import Claim

    session = workflow_session
    entity = Entity(name=f"Review dates {uuid4().hex[:6]} Inc", entity_type="company")
    session.add(entity)
    await session.flush()
    fact = await _fact(session, "Synthetic issuer statement", entity)
    item = await session.get(SourceItem, fact.source_item_id)
    now = datetime.now(UTC)
    created_at = now - timedelta(days=30)
    claim_ids = {}
    for label, date in (("Due", created_at), ("Retry", created_at + timedelta(days=1))):
        claim = Claim(
            statement=f"{label} forecast",
            claim_type="forecast",
            claim_kind="forecast",
            confidence=0.7,
            source_item_id=item.id,
            tier="credible_interpretation",
            importance="high",
            directness="primary",
            novelty="historical",
            contradiction_role="neutral",
            event_time=now - timedelta(days=14),
            valid_until=now - timedelta(days=14),
            created_at=date,
            ingest_time=date,
        )
        session.add(claim)
        await session.flush()
        claim_ids[label] = claim.id
        session.add(
            SourceClaimRecord(
                claim_id=claim.id,
                source_id=item.source_id,
                claim_time=date,
                assessment="pending",
                next_assessment_at=(
                    now + timedelta(days=7) if label == "Retry" else None
                ),
            )
        )
    await session.flush()

    attention = await get_timeline(
        limit=1, item_type="claim", view="attention", session=session
    )
    history = await get_timeline(
        limit=1, item_type="claim", view="history", session=session
    )
    assert [(item.id, item.outcome_status) for item in attention] == [
        (claim_ids["Due"], "pending")
    ]
    assert [(item.id, item.outcome_status) for item in history] == [
        (claim_ids["Retry"], "retry_scheduled")
    ]


async def test_the_newest_view_puts_the_latest_arrival_first(workflow_session):
    """A low-ranked item that arrived last leads the Newest view, so intake
    can never look stopped behind an older high-ranked one."""
    from datetime import UTC, datetime, timedelta

    session = workflow_session
    entity = Entity(name=f"Feed newest {uuid4().hex[:6]} Inc", entity_type="company")
    session.add(entity)
    await session.flush()
    older = await _fact(
        session, "Synthetic older critical statement", entity, "critical"
    )
    older.created_at = datetime.now(UTC) - timedelta(hours=6)
    newer = await _fact(session, "Synthetic newer minor statement", entity, "low")
    newer.created_at = datetime.now(UTC)
    await session.flush()

    newest = await get_timeline(limit=50, view="all", session=session)
    texts = [item.text for item in newest]
    assert texts.index("Synthetic newer minor statement") < texts.index(
        "Synthetic older critical statement"
    )
    scores = {item.text: item.signal_score for item in newest}
    # The older item outranks the newer one, yet arrives second.
    assert (
        scores["Synthetic older critical statement"]
        > scores["Synthetic newer minor statement"]
    )


async def test_feed_holdings_scope_applies_before_the_limit(workflow_session):
    session = workflow_session
    tag = uuid4().hex[:6].upper()
    holdings = [
        ("Open position", "holding", 1),
        ("Watchlist position", "watchlist", 0),
        ("Closed position", "holding", 0),
    ]
    facts = {}
    for index, (name, list_type, quantity) in enumerate(holdings):
        entity = Entity(name=f"{name} {tag}", entity_type="company")
        session.add(entity)
        await session.flush()
        security = Security(
            entity_id=entity.id,
            ticker=f"{tag}{index}",
            asset_class="equity",
            instrument_type="common_stock",
        )
        session.add(security)
        await session.flush()
        session.add(
            Position(
                security_id=security.id,
                direction="long",
                list_type=list_type,
                quantity=quantity,
            )
        )
        fact = await _fact(session, f"Synthetic disclosure: {name}", entity)
        fact.created_at = datetime.now(UTC) - timedelta(hours=len(holdings) - index)
        facts[name] = fact.id
    await session.flush()

    newest = await get_timeline(limit=3, item_type="fact", session=session)
    assert [item.id for item in newest] == list(reversed(facts.values()))

    only_holdings = await get_timeline(
        limit=1, item_type="fact", scope="holdings", session=session
    )
    assert [item.id for item in only_holdings] == [facts["Open position"]]


async def test_needs_attention_is_your_world_and_newest_is_everything(
    workflow_session,
):
    """A held company and one a cited relationship joins to it are in Needs
    attention; an unrelated company's critical deadline is not, though Newest
    still shows it."""
    from datetime import UTC, datetime, timedelta

    from investos.models.knowledge import Claim

    session = workflow_session
    tag = uuid4().hex[:6].upper()
    held = Entity(name=f"Held{tag} Inc", entity_type="company")
    supplier = Entity(name=f"Supplier{tag} Inc", entity_type="company")
    stranger = Entity(name=f"Shell{tag} Acquisition Corp", entity_type="company")
    regulator = Entity(name=f"Central bank {tag}", entity_type="central_bank")
    session.add_all([held, supplier, stranger, regulator])
    await session.flush()
    # The unrelated company is a listed issuer; the central bank is not.
    session.add(
        Security(
            entity_id=stranger.id,
            ticker=f"S{tag}",
            asset_class="equity",
            instrument_type="common_stock",
        )
    )
    security = Security(
        entity_id=held.id,
        ticker=f"H{tag}",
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
            market_value=100,
        )
    )
    # A cited relationship: the supplier supplies the held company.
    relation = await _fact(session, f"Synthetic relation {tag}", supplier)
    claim = Claim(
        statement=f"Supplier{tag} supplies Held{tag}.",
        claim_type="relationship",
        source_item_id=relation.source_item_id,
        tier="credible_interpretation",
        importance="medium",
        directness="primary",
        novelty="confirming",
        contradiction_role="neutral",
        confidence=0.8,
    )
    session.add(claim)
    await session.flush()
    for role, entity in (("subject", supplier), ("object", held)):
        session.add(
            Edge(
                source_type="claim",
                source_id=claim.id,
                target_type="entity",
                target_id=entity.id,
                relationship_type=f"relationship_{role}",
            )
        )
    soon = datetime.now(UTC) + timedelta(days=200)
    date = soon.date()
    held_text = f"Held{tag} expects a plant to open on {date}."
    supplier_text = f"Supplier{tag} expects a price increase on {date}."
    shell_text = f"Shell{tag} must complete a business combination by {date}."
    rates_text = f"Central bank {tag} will decide on rates on {date}."
    for entity, text in (
        (held, held_text),
        (supplier, supplier_text),
        (stranger, shell_text),
        (regulator, rates_text),
    ):
        fact = await _fact(session, text, entity, "critical")
        fact.event_time = soon
    await session.commit()

    attention = {
        item.text
        for item in await get_timeline(limit=50, view="attention", session=session)
    }
    assert held_text in attention
    assert supplier_text in attention
    assert await _exposure_by_entity(session) == {held.id: 1.0}
    assert shell_text not in attention
    # Market-wide news stays, with or without a link to a holding.
    assert rates_text in attention
    broad = {
        item.text: item.signal_score
        for item in await get_timeline(
            limit=50, view="attention", scope="all", session=session
        )
    }
    assert {held_text, shell_text, rates_text} <= broad.keys()
    assert broad[shell_text] == broad[held_text]
    newest = {
        item.text for item in await get_timeline(limit=50, view="all", session=session)
    }
    assert shell_text in newest
    briefing = {
        item.text: item.signal_score
        for item in await get_timeline(limit=50, view="briefing", session=session)
    }
    assert briefing[shell_text] == briefing[held_text]


async def test_briefing_supplies_the_bound_original_passage_for_an_unheld_issuer(
    workflow_session,
):
    from datetime import UTC, datetime

    from investos.services.briefing import candidate_stories

    session = workflow_session
    issuer = Entity(name="Synthetic issuer", entity_type="company")
    session.add(issuer)
    await session.flush()
    session.add(
        Security(
            entity_id=issuer.id,
            ticker="SYNTH",
            asset_class="equity",
            instrument_type="common_stock",
        )
    )
    fact = await _fact(session, "The issuer denied approving a new plant.", issuer)
    fact.public_time = datetime.now(UTC)
    item = await session.get(SourceItem, fact.source_item_id)
    quote = "The board has neither approved nor committed funds to the plant."
    item.extracted_text = f"The paper reported a possible plant. {quote}"
    binding = bind_source_passage(
        {"supporting_quote": quote},
        fact.statement,
        item.extracted_text,
        source_item=item,
    )
    session.add(
        KnowledgeMutation(
            node_id=fact.id,
            node_type="fact",
            change_type="created",
            metadata_json={"source_passage": binding},
        )
    )
    await session.flush()
    [story] = [
        story
        for story in await candidate_stories(session)
        if story.evidence_id == str(item.raw_evidence_id)
    ]
    assert story.statements == [fact.statement]
    assert story.statement_context[0].source_passage == quote
    # The story names its company by id, so Today can track it as a watch.
    assert (story.subject_type, story.subject_id) == ("entity", str(issuer.id))


async def test_an_earlier_material_unheld_event_reaches_the_briefing_candidates(
    workflow_session,
):
    session = workflow_session
    now = datetime.now(UTC)
    source = Source(name="Synthetic release desk", source_type="news")
    session.add(source)
    await session.flush()
    evidence = RawEvidence(
        source_id=source.id, source_item_type="news", title="Cooling supplier takeover"
    )
    session.add(evidence)
    await session.flush()
    item = SourceItem(
        raw_evidence_id=evidence.id,
        source_id=source.id,
        processing_status="processed",
        extracted_text="A buyer signed a definitive agreement for the cooling supplier.",
    )
    event = Event(
        title="Cooling supplier signed a definitive takeover agreement",
        event_type="acquisition",
        event_time=now - timedelta(days=1),
        public_time=now - timedelta(days=1),
        created_at=now - timedelta(hours=23),
        importance="critical",
        directness="primary",
        tier="hard_fact",
    )
    session.add_all([item, event])
    await session.flush()
    session.add(
        Edge(
            source_type="event",
            source_id=event.id,
            target_type="source_item",
            target_id=item.id,
            relationship_type="extracted_from",
        )
    )
    session.add_all(
        Event(
            title=f"Routine calendar item {number}",
            event_type="calendar",
            event_time=now - timedelta(minutes=1),
            public_time=now - timedelta(minutes=1),
            importance="medium",
            directness="secondary",
        )
        for number in range(
            briefing.CANDIDATE_STORIES * briefing.STATEMENTS_PER_STORY + 1
        )
    )
    await session.flush()
    attention = await get_timeline(limit=5, view="attention", session=session)
    assert attention[0].id == event.id
    assert attention[0].sources[0].raw_evidence_id == evidence.id
    stories = await briefing.candidate_stories(session)
    assert stories[0].statements == [event.title]
    assert stories[0].evidence_id == str(evidence.id)


async def test_current_original_release_survives_the_market_candidate_limit(
    workflow_session,
    monkeypatch,
):
    session = workflow_session
    now = datetime.now(UTC)
    monkeypatch.setattr(settings, "NEWS_INTAKE_ENABLED", True)
    monkeypatch.setattr(settings, "NEWS_INTAKE_LOOKBACK_HOURS", 72)
    source = Source(name="Synthetic public statistics desk", source_type="news")
    session.add(source)
    await session.flush()

    async def add_release(
        title, *, feed_host="feeds.example.gov", dated=True, future=False, bound=True
    ):
        published = now - timedelta(hours=36)
        url = f"https://statistics.example.gov/releases/{uuid4().hex}"
        evidence = RawEvidence(
            source_id=source.id,
            source_item_type="news",
            title=title,
            url=url,
            metadata_json={"canonical_source_url": url},
        )
        session.add(evidence)
        await session.flush()
        item = SourceItem(
            raw_evidence_id=evidence.id,
            source_id=source.id,
            processing_status="extraction_pending",
            extracted_text=title,
        )
        event = Event(
            title=title,
            event_type="macroeconomic_data_release",
            event_time=now + timedelta(days=1) if future else published,
            created_at=published,
            importance="high",
            directness="secondary",
            tier="hard_fact",
        )
        session.add_all([item, event])
        await session.flush()
        session.add_all(
            [
                ResearchDiscoveryObservation(
                    provider="publisher_feed",
                    query=f"https://{feed_host}/feed",
                    effective_query=f"https://{feed_host}/feed",
                    search_title="Public statistics feed",
                    result_rank=1,
                    result_title=title,
                    content_kind="feed_summary",
                    url=url,
                    outcome="ingested_evidence",
                    evidence_id=evidence.id,
                    observed_at=published,
                    metadata_json=(
                        {"publication_basis": "publisher_feed_metadata"}
                        if dated
                        else {}
                    ),
                ),
                Edge(
                    source_type="event",
                    source_id=event.id,
                    target_type="source_item",
                    target_id=item.id,
                    relationship_type="extracted_from",
                ),
            ]
        )
        if bound:
            session.add(
                KnowledgeMutation(
                    node_id=event.id,
                    node_type="event",
                    change_type="created",
                    source_type="source_item",
                    source_id=item.id,
                    metadata_json={
                        "source_passage": bind_source_passage(
                            {"supporting_quote": title}, title, title, source_item=item
                        )
                    },
                )
            )
        return event, evidence

    original, evidence = await add_release("Official report documents a fall in costs")
    other_publisher, _ = await add_release(
        "Another agency links to a report", feed_host="different.gov"
    )
    undated, _ = await add_release(
        "Undated report from the statistics desk", dated=False
    )
    future, _ = await add_release("Report for a future release date", future=True)
    unbound, _ = await add_release(
        "The release does not support this claim", bound=False
    )
    session.add_all(
        Event(
            title=f"Unrelated high-volume headline {number}",
            event_type="calendar",
            event_time=now - timedelta(minutes=1),
            public_time=now - timedelta(minutes=1),
            importance="critical",
            directness="secondary",
        )
        for number in range(
            briefing.CANDIDATE_STORIES * briefing.STATEMENTS_PER_STORY + 1
        )
    )
    await session.flush()

    for view in ("attention", "briefing"):
        rows = await get_timeline(limit=5, view=view, session=session)
        assert rows[0].id == original.id
        assert rows[0].directness == "primary"
        assert rows[0].sources[0].raw_evidence_id == evidence.id
        assert not {other_publisher.id, undated.id, future.id, unbound.id} & {
            row.id for row in rows
        }
    stories = await briefing.candidate_stories(session)
    assert stories[0].evidence_id == str(evidence.id)
    assert stories[0].statements == [original.title]

    search = AsyncMock(
        return_value=ResearchSearchResult(
            False, "research_provider_limit_exceeded", "markets", []
        )
    )
    monkeypatch.setattr(ResearchService, "search", search)
    context = compact_fresh_research_context(
        await AgentService(session)._research_loop_context(
            message="What materially changed in markets recently?",
            subject_name="Markets",
            subject_type="theme",
            question_research_plan={"coverage_scope": "market_wide"},
        )
    )
    [result] = context["results"]
    assert result["evidence_id"] == str(evidence.id)
    assert result["content"] == original.title
    assert result["content_kind"] == "bound_source_passage"
    assert result["published_date"] is None
    assert result["event_date"] == original.event_time.date().isoformat()
    assert context["searched"] is False
    assert "statistics" not in search.await_args.kwargs["query"].lower()


async def test_attention_can_surface_a_confirmed_event_outside_the_current_portfolio(
    workflow_session,
):
    session = workflow_session
    now = datetime.now(UTC)
    tag = uuid4().hex[:6].upper()
    held = Entity(name=f"Held issuer {tag}", entity_type="company")
    other = Entity(name=f"Unlinked supplier {tag}", entity_type="company")
    source = Source(name=f"Synthetic filings {tag}", source_type="filing")
    session.add_all([held, other, source])
    await session.flush()
    securities = [
        Security(
            entity_id=entity.id,
            ticker=f"{prefix}{tag}",
            asset_class="equity",
            instrument_type="common_stock",
        )
        for prefix, entity in (("H", held), ("U", other))
    ]
    session.add_all(securities)
    await session.flush()
    session.add(
        Position(
            security_id=securities[0].id,
            direction="long",
            list_type="holding",
            quantity=1,
        )
    )
    cases = [
        ("Signed a definitive supply agreement", "8-K", now - timedelta(hours=2)),
        ("Routine monthly fund filing deadline", "NPORT-P", now - timedelta(hours=1)),
        ("Annual meeting results filed", "8-K/A", now - timedelta(hours=1)),
        ("Future results call confirmed", "8-K", now + timedelta(days=1)),
        ("Uncited contract change", None, now - timedelta(hours=1)),
    ]
    events = {}
    for text, form, event_time in cases:
        event = Event(
            title=text,
            event_type="corporate",
            event_time=event_time,
            public_time=now - timedelta(hours=1),
            importance="critical",
            directness="primary",
            tier="hard_fact",
        )
        session.add(event)
        await session.flush()
        events[text] = event.id
        session.add(
            Edge(
                source_type="event",
                source_id=event.id,
                target_type="entity",
                target_id=other.id,
                relationship_type="mentions",
            )
        )
        if form is None:
            continue
        evidence = RawEvidence(
            source_id=source.id,
            source_item_type="filing",
            title=f"{form} - {other.name}",
            url="https://www.sec.gov/Archives/edgar/data/1234567/000123456726000003/"
            "0001234567-26-000003-index.htm",
            metadata_json={"edgar_items": ["5.07" if form == "8-K/A" else "1.01"]},
        )
        session.add(evidence)
        await session.flush()
        item = SourceItem(
            raw_evidence_id=evidence.id,
            source_id=source.id,
            processing_status="processed",
            extracted_text=text,
        )
        session.add(item)
        await session.flush()
        session.add(
            Edge(
                source_type="event",
                source_id=event.id,
                target_type="source_item",
                target_id=item.id,
                relationship_type="extracted_from",
            )
        )
    await session.flush()

    attention = await get_timeline(
        view="attention", item_type="event", limit=20, session=session
    )
    surfaced = {item.id: item for item in attention}
    agreement = surfaced[events["Signed a definitive supply agreement"]]
    assert agreement.subject_id == other.id
    assert agreement.sources[0].raw_evidence_id
    assert set(surfaced) & set(events.values()) == {agreement.id}

    newest = await get_timeline(
        view="all", item_type="event", limit=20, session=session
    )
    assert set(events.values()) <= {item.id for item in newest}


async def test_exposure_lifts_your_larger_holding_and_one_document_gets_three_slots(
    workflow_session,
):
    """Two equal items: the one about the larger position ranks first. A
    document with five statements takes at most three attention slots."""
    from datetime import UTC, datetime, timedelta

    from investos.api.routes.timeline import ITEMS_PER_DOCUMENT

    session = workflow_session
    tag = uuid4().hex[:6].upper()
    big = Entity(name=f"Big{tag} Inc", entity_type="company")
    small = Entity(name=f"Small{tag} Inc", entity_type="company")
    session.add_all([big, small])
    await session.flush()
    for entity, value in ((big, 9_000), (small, 1_000)):
        security = Security(
            entity_id=entity.id,
            ticker=f"{entity.name[:1]}{tag}",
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
                market_value=value,
            )
        )
    now = datetime.now(UTC)
    about_small = await _fact(session, f"Small{tag} raised guidance.", small)
    about_small.event_time = now - timedelta(hours=1)
    about_big = await _fact(session, f"Big{tag} raised guidance.", big)
    about_big.event_time = now - timedelta(hours=1)
    first = await _fact(session, f"Big{tag} statement 0.", big)
    first.event_time = now - timedelta(hours=2)
    for index in range(1, 5):
        fact = Fact(
            statement=f"Big{tag} statement {index}.",
            fact_type="observation",
            source_item_id=first.source_item_id,
            tier="hard_fact",
            importance="high",
            directness="primary",
            novelty="breaking",
            contradiction_role="neutral",
            confidence=0.9,
            event_time=now - timedelta(hours=2),
        )
        session.add(fact)
        await session.flush()
        session.add(
            Edge(
                source_type="fact",
                source_id=fact.id,
                target_type="entity",
                target_id=big.id,
                relationship_type="mentions",
            )
        )
    await session.commit()

    items = await get_timeline(limit=50, view="attention", session=session)
    texts = [item.text for item in items]
    assert texts.index(f"Big{tag} raised guidance.") < texts.index(
        f"Small{tag} raised guidance."
    )
    same_document = [text for text in texts if text.startswith(f"Big{tag} statement")]
    assert len(same_document) == ITEMS_PER_DOCUMENT
