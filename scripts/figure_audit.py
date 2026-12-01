#!/usr/bin/env python3
"""Does every surface agree about the same figure?

Each screen can be right on its own and the set still be wrong. On 2026-12-01
one page showed two account values (one surface refreshed prices, the other
read stored ones), performance attribution valued a split holding at an
eighth of its worth while the history chart had it right, and a dead price
job left every screen showing the last close as current. Every check that
existed looked at one surface at a time.

This reads the running instance (GET requests only, nothing is written) and
checks that each quantity agrees wherever it is shown. It prints locally;
the output contains the owner's figures and is never published.

It refuses to report clean when it could not see: if a surface it needs does
not answer, the result is BLIND, not OK.

Usage: py -3 scripts/figure_audit.py [--base http://127.0.0.1:8000]
Exit code: 0 agree, 1 disagreement found, 2 blind.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from urllib.request import ProxyHandler, build_opener

CENT = 0.01

SURFACES = {
    "dashboard": "/api/dashboard/summary",
    "overview": "/api/portfolio/overview?refresh=false",
    "positions": "/api/portfolio/positions",
    "risk": "/api/risk/summary",
    "attribution": "/api/risk/performance-attribution?window_days=21",
    "history": "/api/risk/portfolio/history?range=1M",
    "jobs": "/api/automation/status",
}


def _close(a, b, tolerance=CENT) -> bool:
    return a is not None and b is not None and abs(float(a) - float(b)) <= tolerance


def _holdings(rows) -> dict:
    return {
        row["ticker"]: row
        for row in rows or []
        if row.get("ticker") and (row.get("list_type") in (None, "holding"))
    }


def check(data: dict, now: datetime | None = None) -> list[str]:
    """Every disagreement found, as plain sentences. Empty means they agree."""
    now = now or datetime.now(UTC)
    found: list[str] = []
    dashboard, overview = data["dashboard"], data["overview"]
    positions = _holdings(data["positions"])
    listed = _holdings(overview.get("holdings"))

    # 1. One account value, made of holdings plus cash.
    if not _close(dashboard.get("total_value"), overview.get("total_value")):
        found.append(
            f"Account value differs: dashboard {dashboard.get('total_value'):.2f}, "
            f"portfolio {overview.get('total_value'):.2f}."
        )
    held = sum(float(row.get("market_value") or 0) for row in positions.values())
    cash = float(overview.get("buying_power") or 0)
    if not _close(overview.get("total_value"), held + cash, tolerance=0.05):
        found.append(
            f"Account value {overview.get('total_value'):.2f} is not holdings "
            f"{held:.2f} plus cash {cash:.2f}."
        )
    if not _close(dashboard.get("total_market_value"), held, tolerance=0.05):
        found.append(
            f"Holdings value differs: dashboard {dashboard.get('total_market_value'):.2f}, "
            f"positions {held:.2f}."
        )

    # 2. One price, from one quote, per holding.
    for ticker, row in sorted(positions.items()):
        other = listed.get(ticker)
        if other is None:
            found.append(
                f"{ticker} is a holding in positions but not in the portfolio list."
            )
            continue
        a, b = row.get("valuation") or {}, other.get("valuation") or {}
        if not _close(row.get("current_price"), other.get("current_price")) or a.get(
            "quoted_at"
        ) != b.get("quoted_at"):
            found.append(
                f"{ticker} has two prices: {row.get('current_price')} quoted "
                f"{a.get('quoted_at')} and {other.get('current_price')} quoted "
                f"{b.get('quoted_at')}."
            )

    # 3. Weights describe the same book.
    weights = [row.get("weight_pct") for row in positions.values()]
    if weights and all(w is not None for w in weights):
        total = sum(float(w) for w in weights)
        if abs(total - 100) > 0.5:
            found.append(f"Holding weights add up to {total:.2f}%, not 100%.")
    risk = data["risk"]
    top = risk.get("top_holding")
    if top and top in positions and held > 0:
        own = float(positions[top].get("market_value") or 0) / held * 100
        if abs(own - float(risk.get("top_holding_weight_pct") or 0)) > 0.5:
            found.append(
                f"{top}'s weight is {risk.get('top_holding_weight_pct'):.2f}% on Risk "
                f"but {own:.2f}% of holdings from positions."
            )

    # 4. Attribution starts where the history chart stood at the same close.
    attribution, history = data["attribution"], data["history"]
    points = {p["at"][:10]: p for p in history.get("points") or []}
    # Attribution values the window at the first daily close it priced with.
    started = sorted(
        str(item.get("start_price_time"))[:10]
        for item in attribution.get("items") or []
        if item.get("start_price_time")
    )
    if started and attribution.get("total_beginning_value") is not None:
        day = started[0]
        point = points.get(day)
        if point is not None:
            value, ours = float(point["value"]), float(
                attribution["total_beginning_value"]
            )
            if value and abs(ours - value) / value > 0.005:
                found.append(
                    f"Attribution starts the window at {ours:.2f}; the history chart "
                    f"had {value:.2f} at the {day} close."
                )

    # 5. The figures are current, and nothing that feeds them is failing.
    jobs = data["jobs"].get("jobs") if isinstance(data["jobs"], dict) else data["jobs"]
    for job in jobs or []:
        if job.get("name") in {"market_data_refresh", "risk_refresh"} and job.get(
            "last_status"
        ) in {"error", "failed"}:
            found.append(
                f"{job['name']} is failing ({job.get('detail')}); prices or risk "
                "figures on every screen are not current."
            )
    quoted = [
        (row.get("valuation") or {}).get("observed_at") for row in positions.values()
    ]
    quoted = [datetime.fromisoformat(q.replace("Z", "+00:00")) for q in quoted if q]
    if quoted and now.weekday() < 5 and 14 <= now.hour < 21:
        oldest = min(quoted)
        if now - oldest > timedelta(minutes=30):
            found.append(
                f"During market hours the oldest price was observed {oldest:%Y-%m-%d %H:%M} UTC."
            )
    return found


def read(base: str) -> tuple[dict, list[str]]:
    opener = build_opener(ProxyHandler({}))
    data, missing = {}, []
    for name, path in SURFACES.items():
        try:
            with opener.open(base + path, timeout=120) as response:
                data[name] = json.loads(response.read())
        except Exception as exc:  # A surface that does not answer makes us blind.
            missing.append(f"{name} ({path}): {exc}")
    return data, missing


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    args = parser.parse_args(argv)
    data, missing = read(args.base)
    if missing or not _holdings(data.get("positions")):
        print("BLIND: could not read every surface, so nothing is claimed.")
        for line in missing or ["positions returned no holdings"]:
            print("  -", line)
        return 2
    found = check(data)
    if not found:
        print(f"OK: {len(SURFACES)} surfaces agree.")
        return 0
    print(f"{len(found)} disagreement(s):")
    for line in found:
        print("  -", line)
    return 1


if __name__ == "__main__":
    sys.exit(main())
