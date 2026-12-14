"""The decision journal measures each recorded trade against simply holding the index."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from investos.config import settings
from investos.models.entity import Entity, Security
from investos.models.portfolio import Position, Transaction
from investos.services import decision as decision_module
from investos.services.decision import DecisionService
from investos.services.runtime_settings import RuntimeSettingsStore


@pytest.fixture
async def session():
    engine = create_async_engine(settings.SQLALCHEMY_DATABASE_URI, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        async with AsyncSession(bind=connection, expire_on_commit=False) as active:
            yield active
        if transaction.is_active:
            await transaction.rollback()
    await engine.dispose()


def _closes(*prices):
    return {
        "series": [],
        "adjusted_series": [
            (datetime(2026, 3, day, 21, tzinfo=UTC), price)
            for day, price in enumerate(prices, start=1)
        ],
    }


async def test_each_trade_is_measured_against_the_index_since(
    session, monkeypatch
) -> None:
    runtime = RuntimeSettingsStore.load()
    runtime.portfolio.default_benchmark_ticker = "SYNIDX"
    runtime.market_data.enabled = True
    runtime.market_data.provider = "yahoo_finance"
    monkeypatch.setattr(RuntimeSettingsStore, "load", lambda: runtime)
    monkeypatch.setattr(decision_module, "_CHART_CACHE", {})
    ticker = f"SYN{uuid4().hex[:5].upper()}"
    charts = {
        "SYNIDX": _closes(100.0, 104.0, 110.0, 117.0, 999.0),
        ticker: _closes(50.0, 52.0, 60.0, 66.0, 999.0),
    }
    fetched: list[str] = []

    async def chart(self, symbol, **_kwargs):
        fetched.append(symbol)
        return charts.get(symbol, {"series": [], "adjusted_series": []})

    monkeypatch.setattr(
        "investos.services.market_data.MarketDataService.fetch_chart_series", chart
    )

    entity = Entity(name=f"Journal issuer {ticker}", entity_type="company")
    session.add(entity)
    await session.flush()
    security = Security(
        entity_id=entity.id,
        ticker=ticker,
        asset_class="equity",
        instrument_type="stock",
    )
    session.add(security)
    await session.flush()
    position = Position(
        security_id=security.id, direction="long", quantity=0, list_type="holding"
    )
    session.add(position)
    await session.flush()

    def trade(action, day, **extra):
        return Transaction(
            position_id=position.id,
            action=action,
            quantity=2,
            price=51.0,
            executed_at=datetime(2026, 3, day, 15, tzinfo=UTC),
            status="settled",
            **extra,
        )

    bought, sold = trade("buy", 2), trade("sell", 3)
    corrected = trade("buy", 2)
    deposit = trade("deposit", 2)
    session.add_all([bought, sold, corrected, deposit])
    await session.flush()
    corrected.superseded_by_id = bought.id
    await session.flush()

    service = DecisionService(session)
    now = datetime(2026, 3, 5, 14, tzinfo=UTC)
    journal = await service.trade_journal(now=now)
    mine = {
        item["transaction_id"]: item
        for item in journal["trades"]
        if item["ticker"] == ticker
    }

    # Corrected records and non-trades are not decisions.
    assert set(mine) == {bought.id, sold.id}
    # Bought after the March 1 close was known: from 50 to 66 against 100 to 117.
    buy = mine[bought.id]
    assert buy["stock_return"] == pytest.approx(0.32, abs=1e-6)
    assert buy["index_return"] == pytest.approx(0.17, abs=1e-6)
    assert buy["edge"] == pytest.approx(0.15, abs=1e-6)
    # Sold on March 3: the stock then beat the index, so the sale is behind.
    sale = mine[sold.id]
    assert sale["edge"] == pytest.approx(-(66 / 52 - 117 / 104), abs=1e-6)
    assert journal["benchmark"] == "SYNIDX"

    # A second view the same day uses the prices already fetched.
    fetched.clear()
    await service.trade_journal(now=now)
    assert fetched == []

    await service.set_trade_why(sold.id, "  Took profit before earnings.  ")
    again = await service.trade_journal(now=now)
    noted = next(i for i in again["trades"] if i["transaction_id"] == sold.id)
    assert noted["why"] == "Took profit before earnings."
    await service.set_trade_why(sold.id, "Trimmed: position had grown too large.")
    await service.set_trade_why(bought.id, "")
    again = await service.trade_journal(now=now)
    by_id = {i["transaction_id"]: i for i in again["trades"]}
    assert by_id[sold.id]["why"] == "Trimmed: position had grown too large."
    assert by_id[bought.id]["why"] is None
    assert await service.set_trade_why(deposit.id, "not a trade") is None


async def test_without_market_data_trades_are_listed_unmeasured(
    session, monkeypatch
) -> None:
    runtime = RuntimeSettingsStore.load()
    runtime.portfolio.default_benchmark_ticker = "SYNIDX"
    runtime.market_data.enabled = False
    monkeypatch.setattr(RuntimeSettingsStore, "load", lambda: runtime)

    async def no_fetch(self, symbol, **_kwargs):
        raise AssertionError("prices must not be fetched when market data is off")

    monkeypatch.setattr(
        "investos.services.market_data.MarketDataService.fetch_chart_series", no_fetch
    )
    entity = Entity(name="Journal issuer offline", entity_type="company")
    session.add(entity)
    await session.flush()
    security = Security(
        entity_id=entity.id,
        ticker="SYNOFF",
        asset_class="equity",
        instrument_type="stock",
    )
    session.add(security)
    await session.flush()
    position = Position(
        security_id=security.id, direction="long", quantity=0, list_type="holding"
    )
    session.add(position)
    await session.flush()
    session.add(
        Transaction(
            position_id=position.id,
            action="buy",
            quantity=1,
            price=10.0,
            executed_at=datetime(2026, 3, 2, 15, tzinfo=UTC),
            status="settled",
        )
    )
    await session.flush()

    journal = await DecisionService(session).trade_journal(
        now=datetime(2026, 3, 5, 14, tzinfo=UTC)
    )
    row = next(i for i in journal["trades"] if i["ticker"] == "SYNOFF")
    assert row["unavailable"] == "market_data_off"
    assert row["edge"] is None
