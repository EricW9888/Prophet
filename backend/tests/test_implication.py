"""Is it priced in: code measures each move, the model judges it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from investos.models.entity import Entity, Security
from investos.models.evidence import RawEvidence
from investos.models.implication import (
    ChannelAssessment,
    ImpactChannel,
    Implication,
    PricedInAssessment,
)
from investos.models.reasoning import ReasoningRun
from investos.models.source import Source
from investos.services import implication as implication_module
from investos.services import market_data
from investos.services.briefing import Briefing, BriefingStory
from investos.services.implication import ImplicationService, story_implications
from investos.services.runtime_settings import RuntimeSettingsStore
from tests.test_investor_workflows import workflow_session  # noqa: F401


def _closes(*prices):
    return {
        "series": [],
        "adjusted_series": [
            (datetime(2026, 3, day, 21, tzinfo=UTC), price)
            for day, price in enumerate(prices, start=1)
        ],
    }


@pytest.fixture
def prices(monkeypatch):
    runtime = RuntimeSettingsStore.load()
    runtime.portfolio.default_benchmark_ticker = "SYNIDX"
    runtime.market_data.enabled = True
    runtime.market_data.provider = "yahoo_finance"
    monkeypatch.setattr(RuntimeSettingsStore, "load", lambda: runtime)
    monkeypatch.setattr(market_data, "_DAILY_CHARTS", {})
    charts: dict[str, dict] = {"SYNIDX": _closes(100.0, 104.0, 110.0, 117.0, 120.0)}

    async def chart(self, symbol, **_kwargs):
        return charts.get(symbol, {"series": [], "adjusted_series": []})

    monkeypatch.setattr(
        "investos.services.market_data.MarketDataService.fetch_chart_series", chart
    )
    monkeypatch.setattr(implication_module, "holdings_context", _no_holdings)
    return charts


async def _no_holdings(_session):
    return []


async def _story(session, *, ticker: str, public: datetime) -> BriefingStory:
    company = Entity(name=f"Priced {ticker}", entity_type="company")
    source = Source(name=f"priced-{uuid4().hex}.example", source_type="news")
    session.add_all([company, source])
    await session.flush()
    session.add(
        Security(
            entity_id=company.id,
            ticker=ticker,
            asset_class="equity",
            instrument_type="stock",
        )
    )
    evidence = RawEvidence(
        source_id=source.id,
        source_item_type="news",
        title="Synthetic report",
        public_time=public,
    )
    session.add(evidence)
    await session.flush()
    return BriefingStory(
        key=f"evidence:{evidence.id}",
        evidence_id=str(evidence.id),
        subject_id=str(company.id),
        subject_type="entity",
        statements=["Demand for the product rose."],
        lead_statement="Demand for the product rose.",
        kind="opportunity",
    )


async def test_the_measured_move_is_given_to_the_model_and_kept_with_its_judgement(
    workflow_session, prices, monkeypatch  # noqa: F811
):
    session = workflow_session
    ticker = f"PI{uuid4().hex[:5].upper()}"
    prices[ticker] = _closes(50.0, 52.0, 60.0, 66.0, 70.0)
    # Public during Mar 3's session: the reaction is measured from Mar 2's close.
    story = await _story(
        session, ticker=ticker, public=datetime(2026, 3, 3, 15, tzinfo=UTC)
    )
    monkeypatch.setattr(
        implication_module,
        "read_briefing",
        lambda: Briefing(basis="model", stories=[story]),
    )
    sent: list[dict] = []

    async def model(*, system_prompt, user_prompt, schema):
        import json

        sent.append(json.loads(user_prompt))
        return {
            "title": "Higher demand",
            "summary": "Demand rose; costs may rise with it.",
            "time_horizon": "multi_month",
            "confidence": 0.6,
            "channels": [
                {
                    "name": "Demand",
                    "direction": "positive",
                    "magnitude": "high",
                    "time_horizon": "multi_month",
                    "order": "first",
                    "reasoning": "More units sold.",
                    "confidence": 0.7,
                    "competes_with": 2,
                },
                {
                    "name": "Input costs",
                    "direction": "negative",
                    "magnitude": "low",
                    "time_horizon": "multi_week",
                    "order": "second",
                    "reasoning": "Suppliers may raise prices.",
                    "confidence": 0.4,
                    "competes_with": 1,
                },
            ],
            "dominant": {
                "channel": 1,
                "reasoning": "Volume outweighs costs.",
                "confidence": 0.6,
                "evidence_needed": "Next quarter's gross margin.",
            },
            "priced_in": [
                {
                    "ticker": ticker,
                    "implied_direction": "up",
                    "assessment": "partially_priced",
                    "confidence": 0.5,
                    "reasoning": "It rose, less than the channels imply.",
                },
                # Not measured: never stored.
                {
                    "ticker": "INVENTED",
                    "implied_direction": "down",
                    "assessment": "fully_priced",
                    "confidence": 0.9,
                    "reasoning": "",
                },
            ],
        }

    monkeypatch.setattr(implication_module, "call_llm_json", model)
    now = datetime(2026, 3, 6, 12, tzinfo=UTC)

    assert (await ImplicationService(session).refresh(now=now))["assessed"] == 1

    [measured] = sent[0]["measured"]
    assert measured["ticker"] == ticker
    # 70/52 against 120/104, close to close.
    assert measured["since_publication"]["security_pct"] == 34.62
    assert measured["since_publication"]["benchmark_pct"] == 15.38
    assert measured["since_publication"]["difference_pct"] == 19.23
    assert measured["before_publication"]["difference_pct"] == 0.0
    # The first two closes after: 66/52 against 117/104.
    assert measured["first_two_closes"]["difference_pct"] == 14.42
    # Too few earlier windows for a typical move.
    assert measured["since_publication"]["typical_difference_pct"] is None
    assert sent[0]["development"]["became_public_basis"] == "published"

    implication = await session.scalar(
        select(Implication).where(Implication.trigger_evidence_id == story.evidence_id)
    )
    assessments = (
        await session.scalars(
            select(PricedInAssessment).where(
                PricedInAssessment.implication_id == implication.id
            )
        )
    ).all()
    assert [a.ticker for a in assessments] == [ticker]
    assert assessments[0].price_move_observed == pytest.approx(0.192308, abs=1e-6)
    assert assessments[0].implied_direction == "up"
    channels = (
        await session.scalars(
            select(ImpactChannel).where(ImpactChannel.implication_id == implication.id)
        )
    ).all()
    by_name = {channel.channel_name: channel for channel in channels}
    assert by_name["Demand"].competing_with_channel_id == by_name["Input costs"].id
    dominant = await session.scalar(
        select(ChannelAssessment).where(
            ChannelAssessment.implication_id == implication.id
        )
    )
    assert dominant.dominant_channel_id == by_name["Demand"].id

    shown = (await story_implications(session, [story]))[story.key]
    assert [entry.ticker for entry in shown.priced_in] == [ticker]
    assert shown.priced_in[0].benchmark == "SYNIDX"
    assert shown.priced_in[0].measured_from.startswith("2026-03-02")
    assert [c.name for c in shown.channels if c.dominant] == ["Demand"]

    # The company's profile lists it.
    [judged] = await implication_module.subject_judgements(
        session, UUID(story.subject_id)
    )
    assert judged["assessment"] == "partially_priced"
    assert judged["statement"] == story.lead_statement
    assert judged["typical_excess"] is None and judged["outcome_status"] is None

    # Assessed once: the next run does not ask again.
    again = await ImplicationService(session).refresh(now=now)
    assert again["already_assessed"] == 1 and len(sent) == 1


async def test_no_judgement_before_a_close_has_settled_since_publication(
    workflow_session, prices, monkeypatch  # noqa: F811
):
    session = workflow_session
    ticker = f"PW{uuid4().hex[:5].upper()}"
    prices[ticker] = _closes(50.0, 52.0, 60.0, 66.0, 70.0)
    story = await _story(
        session, ticker=ticker, public=datetime(2026, 3, 6, 1, tzinfo=UTC)
    )
    monkeypatch.setattr(
        implication_module,
        "read_briefing",
        lambda: Briefing(basis="model", stories=[story]),
    )

    async def model(**_kwargs):
        raise AssertionError("asked before any close settled")

    monkeypatch.setattr(implication_module, "call_llm_json", model)
    result = await ImplicationService(session).refresh(
        now=datetime(2026, 3, 6, 12, tzinfo=UTC)
    )
    assert result["waiting_for_close"] == 1


def test_the_typical_move_comes_from_earlier_windows_of_the_same_length():
    # 30 closes: the security swings 2% around a flat benchmark each day, so
    # over one close it differs by about 2%, over two closes by nothing.
    days = [datetime(2026, 1, 1, 21, tzinfo=UTC) + timedelta(days=i) for i in range(30)]
    stock = {
        "adjusted_series": [
            (d, 100.0 if i % 2 == 0 else 102.0) for i, d in enumerate(days)
        ]
    }
    bench = {"adjusted_series": [(d, 100.0) for d in days]}
    public = days[20] + timedelta(hours=1)
    moves = implication_module._measure(
        stock, bench, public=public, now=days[-1] + timedelta(days=1)
    )
    assert moves["reaction"]["closes"] == 2
    assert moves["reaction"]["typical_excess"] == 0.0
    assert moves["since"]["closes"] == 9
    one = implication_module._measure(stock, bench, public=public, now=days[22])
    assert one["since"]["closes"] == 1
    assert one["since"]["typical_excess"] == pytest.approx(0.0199, abs=1e-3)


@pytest.mark.parametrize(
    ("assessment", "implied", "reaction", "move", "expected"),
    [
        # Not or partly priced: the rest of the move had to come, the way the
        # channels push.
        ("not_priced", "up", 0.0, 0.08, "validated"),
        ("partially_priced", "down", -0.02, -0.08, "validated"),
        ("not_priced", "up", 0.0, -0.08, "invalidated"),
        ("not_priced", "up", 0.0, 0.03, "indeterminate"),
        # Fully priced: nothing further beyond the usual range.
        ("fully_priced", "up", 0.05, 0.03, "validated"),
        ("fully_priced", "up", 0.05, 0.08, "invalidated"),
        ("fully_priced", "up", 0.05, -0.08, "indeterminate"),
        # Overreaction: the reaction then reversed.
        ("overreaction", "up", 0.12, -0.08, "validated"),
        ("overreaction", "up", 0.12, 0.08, "invalidated"),
        ("overreaction", "up", 0.12, -0.03, "indeterminate"),
        # No direction, no check.
        ("not_priced", "unclear", 0.0, 0.08, "indeterminate"),
    ],
)
def test_a_judgement_is_checked_only_by_moves_beyond_the_usual_range(
    assessment, implied, reaction, move, expected
):
    after = {"excess_return": move, "typical_excess": 0.05}
    assert (
        implication_module.outcome_of(assessment, implied, reaction, after) == expected
    )


async def test_judgements_are_scored_once_their_following_closes_settle(
    workflow_session, monkeypatch  # noqa: F811
):
    session = workflow_session
    runtime = RuntimeSettingsStore.load()
    runtime.portfolio.default_benchmark_ticker = "SYNIDX"
    runtime.market_data.enabled = True
    runtime.market_data.provider = "yahoo_finance"
    monkeypatch.setattr(RuntimeSettingsStore, "load", lambda: runtime)
    monkeypatch.setattr(market_data, "_DAILY_CHARTS", {})
    monkeypatch.setattr(implication_module, "read_briefing", lambda: None)
    ticker = f"PS{uuid4().hex[:5].upper()}"
    days = [
        datetime(2026, 1, 1, 21, tzinfo=UTC) + timedelta(days=i) for i in range(160)
    ]
    # The security wobbles 1% around a flat benchmark until the judgement,
    # then climbs 20% over the next 20 closes.
    made = 130
    prices = [
        (
            (100.0 if i % 2 == 0 else 101.0)
            if i <= made
            else 100.0 * (1 + 0.01 * (i - made))
        )
        for i in range(len(days))
    ]
    charts = {
        "SYNIDX": {"adjusted_series": [(d, 100.0) for d in days]},
        ticker: {"adjusted_series": list(zip(days, prices))},
    }

    async def chart(self, symbol, **_kwargs):
        return charts.get(symbol, {"series": [], "adjusted_series": []})

    monkeypatch.setattr(
        "investos.services.market_data.MarketDataService.fetch_chart_series", chart
    )
    run = ReasoningRun(run_type="implication", model_used="fixture")
    session.add(run)
    await session.flush()
    implication = Implication(
        title="t",
        summary="s",
        reasoning_run_id=run.id,
        overall_confidence=0.5,
        overall_time_horizon="multi_month",
        already_priced_in_assessment="x",
    )
    session.add(implication)
    await session.flush()
    measurement = {
        "benchmark": "SYNIDX",
        "since": {"to": days[made].isoformat(), "excess_return": 0.0},
    }
    call = PricedInAssessment(
        implication_id=implication.id,
        ticker=ticker,
        assessment="not_priced",
        implied_direction="up",
        confidence=0.5,
        reasoning="",
        measurement=measurement,
    )
    no_call = PricedInAssessment(
        implication_id=implication.id,
        ticker=ticker,
        assessment="cannot_tell",
        implied_direction="up",
        confidence=0.5,
        reasoning="",
        measurement=measurement,
    )
    session.add_all([call, no_call])
    await session.flush()
    service = ImplicationService(session)

    # Ten closes later the window has not settled: nothing is scored.
    assert await service.score_outcomes(now=days[made + 10] + timedelta(days=1)) == 0
    assert call.outcome_status is None

    later = days[made + 25] + timedelta(days=1)
    assert (await service.refresh(now=later))["outcomes_scored"] == 1
    assert call.outcome_status == "validated"
    assert call.outcome_measurement["closes"] == 20
    assert call.outcome_measurement["excess_return"] == pytest.approx(0.2, abs=0.011)
    assert no_call.outcome_status is None
    # Scored once.
    assert await service.score_outcomes(now=later) == 0
