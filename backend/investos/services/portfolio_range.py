"""The range of outcomes the holdings' own history allows over the next weeks.

Whole trading days are resampled from up to five years of the holdings' daily
history: each draw takes every holding's move on one past day, so holdings
move together the way they did. Current values are held as constant weights,
cash excluded. Replays are drawn 10,000 times per horizon with a seed taken
from the inputs, so the same inputs always give the same figures.

Resampling single days (an i.i.d. bootstrap) from five years was chosen by
measurement. Over non-overlapping months from 1974-2004 (by series) to 2026, for three ETFs and
five large stocks, actual one- and three-month returns fell below its 5th
percentile 2.3-6.8% of the time, against a 5% target. Block resampling did
no better, and a 60-day window was breached far more often (6.9-17.1%). The 1st
percentile was breached 1.4-3.9% of the time, against 1%, so no rarer case
is shown. See docs/portfolio-risk.md.

This is a replay of observed history, not a forecast. History cannot show a
crash it does not contain, and holdings with less history narrow the replay
for all of them.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from datetime import UTC, datetime

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from investos.models.entity import Security
from investos.models.portfolio import Position
from investos.models.watcher import ActiveWatcher
from investos.services.market_data import MarketDataService
from investos.services.portfolio_risk import CONDITION
from investos.services.runtime_settings import RuntimeSettingsStore

VERSION = "portfolio-day-resampling-v1"
HISTORY_RANGE = "5y"
PATHS = 10_000
# Trading days in a month and in three months.
HORIZONS = (("month", 21), ("three_months", 63))
# One in twenty replays falls below the bad case and above the good case.
TAIL = 0.05
# A year of shared trading days before a range is shown.
MIN_SHARED_DAYS = 250
SUPPORTED = {"common_stock", "adr", "etf"}

# Daily history changes once a day; the Risk page asks every few minutes.
_history: dict[str, tuple[str, list[tuple[str, float, float]]]] = {}


def percentile(ordered: list[float], share: float) -> float:
    """The value below which ``share`` of the sorted replays fall."""
    return ordered[min(len(ordered) - 1, max(0, math.floor(share * len(ordered))))]


def shared_returns(
    closes: dict[str, dict[str, float]],
) -> tuple[list[str], list[dict[str, float]]]:
    """Each holding's return between consecutive days that every holding traded."""
    if not closes:
        return [], []
    days = sorted(set.intersection(*(set(series) for series in closes.values())))
    returns = [
        {
            ticker: series[day] / series[previous] - 1
            for ticker, series in closes.items()
        }
        for previous, day in zip(days, days[1:])
    ]
    return days, returns


def replay(
    values: dict[str, float],
    returns: list[dict[str, float]],
    *,
    loss_budget: float | None = None,
    paths: int = PATHS,
    seed: int = 0,
) -> list[dict]:
    """Resample whole days into ``paths`` replays per horizon. Pure, no I/O."""
    total = sum(values.values())
    weights = {ticker: value / total for ticker, value in values.items()}
    daily = [
        sum(weights[ticker] * day[ticker] for ticker in weights) for day in returns
    ]
    rng = random.Random(seed)
    horizons = []
    for label, days in HORIZONS:
        ends = []
        touched = 0
        for _ in range(paths):
            level = 1.0
            low = 1.0
            for move in rng.choices(daily, k=days):
                level *= 1 + move
                low = min(low, level)
            ends.append(level - 1)
            if loss_budget is not None and (1 - low) * total >= loss_budget:
                touched += 1
        ends.sort()
        bad, middle, good = (
            percentile(ends, TAIL),
            percentile(ends, 0.5),
            percentile(ends, 1 - TAIL),
        )
        horizons.append(
            {
                "label": label,
                "trading_days": days,
                "bad_case_pct": round(bad * 100, 2),
                "bad_case_change": round(bad * total, 2),
                "middle_pct": round(middle * 100, 2),
                "middle_change": round(middle * total, 2),
                "good_case_pct": round(good * 100, 2),
                "good_case_change": round(good * total, 2),
                "budget_reached_share": (
                    round(touched / paths, 4) if loss_budget is not None else None
                ),
            }
        )
    return horizons


def seed_for(*parts: object) -> int:
    text = json.dumps(parts, sort_keys=True, default=str)
    return int(hashlib.sha256(text.encode()).hexdigest()[:12], 16)


class PortfolioRangeService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def _histories(
        self, tickers: list[str]
    ) -> dict[str, list[tuple[str, float, float]]]:
        """(day, close, adjusted close) of completed sessions, fetched once a day."""
        today = datetime.now(UTC).date().isoformat()
        stale = [
            ticker for ticker in tickers if _history.get(ticker, ("",))[0] != today
        ]
        if stale:
            now = datetime.now(UTC)
            snapshots = await MarketDataService(self.session).fetch_signal_snapshots(
                stale, range_value=HISTORY_RANGE
            )
            for ticker in stale:
                bars = {}
                for bar in (snapshots.get(ticker) or {}).get(
                    "daily_observations"
                ) or []:
                    completed = bar.get("completed_at")
                    close = bar.get("close")
                    adjusted = bar.get("adjusted_close")
                    if (
                        completed is not None
                        and completed <= now
                        and close
                        and adjusted
                        and close > 0
                        and adjusted > 0
                    ):
                        day = bar["timestamp"].date().isoformat()
                        bars[day] = (day, float(close), float(adjusted))
                _history[ticker] = (today, [bars[day] for day in sorted(bars)])
        return {ticker: _history[ticker][1] for ticker in tickers}

    async def _loss_budget(self) -> float | None:
        watcher = await self.session.scalar(
            select(ActiveWatcher)
            .where(
                ActiveWatcher.condition_type == CONDITION,
                ActiveWatcher.is_active.is_(True),
            )
            .order_by(desc(ActiveWatcher.created_at))
            .limit(1)
        )
        if watcher is None:
            return None
        budget = (watcher.condition_params_json or {}).get("loss_budget")
        return float(budget) if budget else None

    async def range(self) -> dict:
        rows = (
            await self.session.execute(
                select(Position, Security)
                .join(Security, Position.security_id == Security.id)
                .where(Position.list_type == "holding", Position.quantity != 0)
                .order_by(Security.ticker)
            )
        ).all()
        holdings = [
            {
                "ticker": security.ticker.upper(),
                "quantity": float(position.quantity),
                "supported": (
                    position.direction == "long"
                    and not position.is_nonlinear
                    and security.instrument_type in SUPPORTED
                    and security.multiplier in (None, 1)
                ),
            }
            for position, security in rows
        ]
        if not RuntimeSettingsStore.load().market_data.enabled:
            return outcome(holdings, {}, None, market_data=False)
        tickers = sorted({h["ticker"] for h in holdings if h["supported"]})
        histories = await self._histories(tickers) if tickers else {}
        return outcome(holdings, histories, await self._loss_budget())


def outcome(
    holdings: list[dict],
    histories: dict[str, list[tuple[str, float, float]]],
    loss_budget: float | None,
    *,
    market_data: bool = True,
    paths: int = PATHS,
) -> dict:
    """The range for these holdings and histories. Pure, no I/O."""
    result: dict = {
        "version": VERSION,
        "status": "insufficient_data",
        "paths": paths,
        "total_positions": len(holdings),
        "covered_positions": 0,
        "covered_value": None,
        "history_days": 0,
        "history_start": None,
        "history_end": None,
        "loss_budget": None,
        "excluded": [],
        "horizons": [],
        "issues": [],
    }
    if not holdings:
        result["issues"].append("No invested holdings.")
        return result
    if not market_data:
        result["issues"].append("Market data is switched off in Settings.")
        return result
    quantities: dict[str, float] = {}
    for holding in holdings:
        if not holding["supported"]:
            result["excluded"].append(
                {
                    "ticker": holding["ticker"],
                    "reason": "not a plain long stock or fund",
                }
            )
            continue
        quantities[holding["ticker"]] = (
            quantities.get(holding["ticker"], 0.0) + holding["quantity"]
        )
    # A holding with under a year of history would cut the shared replay down
    # to its own few days; it is reported, not used.
    closes: dict[str, dict[str, float]] = {}
    values: dict[str, float] = {}
    for ticker in sorted(quantities):
        bars = histories.get(ticker) or []
        if len(bars) < MIN_SHARED_DAYS + 1:
            result["excluded"].append(
                {
                    "ticker": ticker,
                    "reason": (
                        "no price history"
                        if not bars
                        else f"only {len(bars)} trading days of history"
                    ),
                }
            )
            continue
        closes[ticker] = {day: adjusted for day, _, adjusted in bars}
        values[ticker] = quantities[ticker] * bars[-1][1]
    days, returns = shared_returns(closes)
    result["covered_positions"] = len(values)
    result["covered_value"] = round(sum(values.values()), 2) if values else None
    result["history_days"] = len(returns)
    result["history_start"] = days[0] if days else None
    result["history_end"] = days[-1] if days else None
    if values and len(returns) < MIN_SHARED_DAYS:
        result["issues"].append(
            f"Need {MIN_SHARED_DAYS} trading days that every holding shares; "
            f"found {len(returns)}."
        )
    if not values or len(returns) < MIN_SHARED_DAYS:
        return result
    result["loss_budget"] = loss_budget
    seed = seed_for(
        VERSION, days[-1], sorted((t, round(v, 2)) for t, v in values.items())
    )
    result["horizons"] = replay(
        values, returns, loss_budget=loss_budget, paths=paths, seed=seed
    )
    result["status"] = "ready" if not result["excluded"] else "partial"
    return result
