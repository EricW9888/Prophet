"""Properties the money math must hold for every history, not a few examples.

On 2026-12-01 performance attribution valued a holding across an 8-for-1
split at an eighth of its worth. 1,610 example tests passed, and one of them
asserted the wrong share basis. These generate thousands of random histories
of buys, sells and splits and check what must always be true.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from investos.services.risk import RiskService

START = datetime(2026, 1, 5, tzinfo=UTC)
END = START + timedelta(days=30)

prices = st.floats(min_value=0.5, max_value=5000, allow_nan=False, allow_infinity=False)
splits = st.sampled_from([2.0, 3.0, 4.0, 5.0, 8.0, 10.0, 0.5, 0.1])


@st.composite
def histories(draw):
    """A holding over a window: a start, then buys, sells and splits."""
    held = draw(st.floats(min_value=0, max_value=200, allow_nan=False))
    price = draw(prices)
    start_shares, start_price = held, price
    events = []
    for day in range(1, draw(st.integers(min_value=0, max_value=12)) + 1):
        kind = draw(st.sampled_from(["buy", "sell", "split", "move"]))
        when = START + timedelta(days=day * 2)
        price = max(0.5, price * draw(st.floats(min_value=0.6, max_value=1.6)))
        if kind == "buy":
            quantity = draw(st.floats(min_value=0.01, max_value=50))
            held += quantity
            events.append(("buy", quantity, price, when))
        elif kind == "sell" and held > 0.01:
            quantity = draw(st.floats(min_value=0.01, max_value=held))
            held -= quantity
            events.append(("sell", quantity, price, when))
        elif kind == "split":
            factor = draw(splits)
            held *= factor
            price /= factor
            events.append(("split", factor, None, when))
    return start_shares, start_price, held, price, events


def as_transactions(events):
    return [
        SimpleNamespace(action=a, quantity=q, price=p, executed_at=t)
        for a, q, p, t in events
    ]


def later_splits(events):
    factor = 1.0
    for action, quantity, _, _ in events:
        if action == "split":
            factor *= quantity
    return factor


@settings(max_examples=400, deadline=None)
@given(histories())
def test_a_split_never_changes_what_a_holding_was_worth(history):
    start_shares, start_price, end_shares, _, events = history
    transactions = as_transactions(events)
    # The provider's past price is split-adjusted: today's share basis.
    adjusted_start_price = start_price / later_splits(events)
    start_quantity = RiskService._reverse_start_quantity(end_shares, transactions)
    assert start_quantity * adjusted_start_price == pytest.approx(
        start_shares * start_price, rel=1e-6, abs=1e-6
    )


@settings(max_examples=400, deadline=None)
@given(histories())
def test_replaying_the_trades_from_the_start_arrives_at_today(history):
    _, _, end_shares, _, events = history
    quantity = RiskService._reverse_start_quantity(end_shares, as_transactions(events))
    remaining = later_splits(events)
    for action, amount, _, _ in events:
        if action == "split":
            remaining /= amount
        elif action == "buy":
            quantity += amount * remaining
        elif action == "sell":
            quantity -= amount * remaining
    assert quantity == pytest.approx(end_shares, rel=1e-6, abs=1e-6)


@settings(max_examples=400, deadline=None)
@given(histories())
def test_gain_is_what_the_holding_made_after_money_in_and_out(history):
    start_shares, start_price, end_shares, end_price, events = history
    transactions = as_transactions(events)
    factor = later_splits(events)
    values = RiskService._modified_dietz_values(
        start_quantity=RiskService._reverse_start_quantity(end_shares, transactions),
        end_quantity=end_shares,
        start_price=start_price / factor,
        end_price=end_price,
        transactions=transactions,
        period_start=START,
        period_end=END,
    )
    bought = sum(q * p for a, q, p, _ in events if a == "buy")
    sold = sum(q * p for a, q, p, _ in events if a == "sell")
    expected = end_shares * end_price - start_shares * start_price - (bought - sold)
    assert values["gain"] == pytest.approx(expected, rel=1e-6, abs=1e-4)


@settings(max_examples=300, deadline=None)
@given(
    st.floats(min_value=0.01, max_value=500, allow_nan=False),
    prices,
    prices,
)
def test_without_trades_the_return_is_the_price_return(shares, start_price, end_price):
    values = RiskService._modified_dietz_values(
        start_quantity=shares,
        end_quantity=shares,
        start_price=start_price,
        end_price=end_price,
        transactions=[],
        period_start=START,
        period_end=END,
    )
    assert values["return_pct"] == pytest.approx(
        (end_price / start_price - 1) * 100, rel=1e-6, abs=1e-6
    )
