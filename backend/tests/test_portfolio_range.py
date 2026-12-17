"""The Risk page's range replays whole days of the holdings' own history."""

from datetime import date, timedelta

import pytest

from investos.services import portfolio_range
from investos.services.portfolio_range import outcome, replay, shared_returns


def days(n, start=date(2022, 1, 3)):
    return [(start + timedelta(days=i)).isoformat() for i in range(n)]


def history(moves, start_price=100.0, close=None):
    """(day, close, adjusted close) bars following daily ``moves``."""
    price, bars = start_price, []
    for day, move in zip(days(len(moves) + 1), [0.0, *moves]):
        price *= 1 + move
        bars.append((day, close or price, price))
    return bars


def holding(ticker, quantity=10, supported=True):
    return {"ticker": ticker, "quantity": quantity, "supported": supported}


def test_whole_days_are_resampled_so_holdings_keep_moving_together():
    # Two equal holdings that always move opposite ways: a perfect hedge.
    moves = [0.02 if i % 2 else -0.02 for i in range(300)]
    histories = {
        "UP": history(moves),
        "DOWN": history([-m for m in moves]),
    }
    closes = {t: {d: a for d, _, a in bars} for t, bars in histories.items()}
    _, returns = shared_returns(closes)
    result = replay({"UP": 1000.0, "DOWN": 1000.0}, returns, paths=500, seed=1)

    for horizon in result:
        # Drawing each holding's day separately would show a range; the hedge
        # nets to nothing on every real day.
        assert horizon["bad_case_pct"] == pytest.approx(0, abs=1e-9)
        assert horizon["good_case_pct"] == pytest.approx(0, abs=1e-9)


def test_a_steady_history_gives_its_own_compounded_return():
    returns = [{"A": 0.001}] * 300
    month, quarter = replay({"A": 1000.0}, returns, paths=200, seed=3)
    assert month["bad_case_pct"] == pytest.approx((1.001**21 - 1) * 100, abs=0.01)
    assert quarter["good_case_pct"] == pytest.approx((1.001**63 - 1) * 100, abs=0.01)


def test_the_same_inputs_give_the_same_figures():
    moves = [((i * 7) % 11 - 5) / 500 for i in range(400)]
    holdings = [holding("A"), holding("B", 5)]
    histories = {"A": history(moves), "B": history(moves[::-1])}
    first = outcome(holdings, histories, None, paths=300)
    assert first["status"] == "ready"
    assert first == outcome(holdings, histories, None, paths=300)


def test_the_loss_budget_share_counts_replays_that_reached_it():
    returns = [{"A": -0.01}] * 300  # every replay loses about 19% in a month
    month, _ = replay({"A": 1000.0}, returns, loss_budget=100.0, paths=100, seed=5)
    assert month["budget_reached_share"] == 1.0
    month, _ = replay({"A": 1000.0}, returns, loss_budget=500.0, paths=100, seed=5)
    assert month["budget_reached_share"] == 0.0
    month, _ = replay({"A": 1000.0}, returns, paths=100, seed=5)
    assert month["budget_reached_share"] is None


def test_only_days_every_holding_traded_are_used():
    closes = {
        "A": {"2024-01-02": 10.0, "2024-01-03": 11.0, "2024-01-04": 12.1},
        "B": {"2024-01-02": 20.0, "2024-01-04": 22.0},
    }
    shared, returns = shared_returns(closes)
    assert shared == ["2024-01-02", "2024-01-04"]
    assert returns == [{"A": pytest.approx(0.21), "B": pytest.approx(0.1)}]


def test_values_use_the_last_close_and_returns_the_adjusted_close():
    moves = [0.0] * 300
    result = outcome(
        [holding("A", 3)], {"A": history(moves, close=50.0)}, None, paths=50
    )
    assert result["covered_value"] == 150.0


def test_a_short_history_is_reported_and_left_out():
    moves = [0.001] * 300
    result = outcome(
        [holding("OLD"), holding("NEW"), holding("OPT", supported=False)],
        {"OLD": history(moves), "NEW": history(moves[:40])},
        None,
        paths=50,
    )
    assert result["status"] == "partial"
    assert result["covered_positions"] == 1
    reasons = {item["ticker"]: item["reason"] for item in result["excluded"]}
    assert reasons["NEW"] == "only 41 trading days of history"
    assert reasons["OPT"] == "not a plain long stock or fund"


def test_too_few_shared_days_gives_no_range():
    result = outcome([holding("A")], {"A": history([0.001] * 100)}, None)
    assert result["status"] == "insufficient_data"
    assert result["horizons"] == []


async def test_daily_history_is_fetched_once_a_day(monkeypatch):
    calls = []

    class FakeMarketData:
        def __init__(self, session):
            pass

        async def fetch_signal_snapshots(self, tickers, range_value):
            calls.append((tuple(tickers), range_value))
            return {ticker: {"daily_observations": []} for ticker in tickers}

    monkeypatch.setattr(portfolio_range, "MarketDataService", FakeMarketData)
    monkeypatch.setattr(portfolio_range, "_history", {})
    service = portfolio_range.PortfolioRangeService(session=None)
    await service._histories(["A", "B"])
    await service._histories(["A", "B"])
    assert calls == [(("A", "B"), "5y")]
