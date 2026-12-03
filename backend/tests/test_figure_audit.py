"""The figure audit agrees when surfaces agree, and names each disagreement."""

import copy
import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "figure_audit.py"
SPEC = importlib.util.spec_from_file_location("figure_audit", SCRIPT)
audit = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = audit
SPEC.loader.exec_module(audit)

NOW = datetime(2026, 6, 6, 3, 0, tzinfo=UTC)  # outside market hours


def holding(ticker, price, quantity, quoted="2026-06-05T20:00:00Z"):
    return {
        "ticker": ticker,
        "list_type": "holding",
        "current_price": price,
        "market_value": price * quantity,
        "weight_pct": None,
        "valuation": {"quoted_at": quoted, "observed_at": "2026-06-05T20:05:00Z"},
    }


def agreeing():
    rows = [holding("ALFA", 50.0, 10), holding("BETA", 25.0, 4)]  # 500 + 100
    for row in rows:
        row["weight_pct"] = row["market_value"] / 600 * 100
    return {
        "dashboard": {"total_value": 700.0, "total_market_value": 600.0},
        "overview": {
            "total_value": 700.0,
            "buying_power": 100.0,
            "holdings": copy.deepcopy(rows),
        },
        "positions": rows,
        "risk": {"top_holding": "ALFA", "top_holding_weight_pct": 500 / 600 * 100},
        "attribution": {
            "total_beginning_value": 640.0,
            "items": [{"start_price_time": "2026-05-20T13:30:00Z"}],
        },
        "history": {"points": [{"at": "2026-05-20T20:00:00Z", "value": 640.0}]},
        "jobs": {"jobs": [{"name": "market_data_refresh", "last_status": "ok"}]},
    }


def test_surfaces_that_agree_report_nothing():
    assert audit.check(agreeing(), now=NOW) == ([], [])


def test_each_kind_of_disagreement_is_named():
    data = agreeing()
    data["dashboard"]["total_value"] = 739.0
    data["overview"]["holdings"][0]["current_price"] = 52.0
    data["overview"]["holdings"][0]["valuation"]["quoted_at"] = "2026-06-06T02:00:00Z"
    data["attribution"]["total_beginning_value"] = 520.0
    data["jobs"]["jobs"][0].update(last_status="error", detail="import failed")
    disagreements, unverified = audit.check(data, now=NOW)
    assert not unverified
    found = " | ".join(disagreements)
    assert "Account value differs" in found
    assert "ALFA has two prices" in found
    assert "Attribution starts the window at 520.00" in found
    assert "market_data_refresh is failing" in found


def test_stale_prices_during_market_hours_are_named():
    data = agreeing()
    market_open = datetime(2026, 6, 8, 16, 0, tzinfo=UTC)  # a Monday
    found, _ = audit.check(data, now=market_open)
    assert any("oldest price" in line for line in found)


def test_it_reports_blind_rather_than_clean(monkeypatch, capsys):
    monkeypatch.setattr(audit, "read", lambda base: ({}, ["dashboard: refused"]))
    assert audit.main([]) == 2
    assert "BLIND" in capsys.readouterr().out


@pytest.mark.parametrize("point_is_missing", [False, True])
def test_it_reports_a_gap_on_the_exact_date_attribution_starts(
    monkeypatch, capsys, point_is_missing
):
    data = agreeing()
    if point_is_missing:
        data["history"]["points"].clear()
    else:
        data["history"]["points"][0]["value"] = None
    for row in data["positions"]:
        row["valuation"]["observed_at"] = None
    monkeypatch.setattr(audit, "read", lambda base: (data, []))
    assert audit.main([]) == 2
    output = capsys.readouterr().out
    assert "PARTIAL" in output
    assert (
        "History has no valuation for Attribution's 2026-05-20 starting close" in output
    )


def test_different_attribution_starting_dates_do_not_compare_unlike_totals():
    data = agreeing()
    data["attribution"]["items"].append({"start_price_time": "2026-05-21T13:30:00Z"})
    data["attribution"]["total_beginning_value"] = 1000
    assert audit.check(data, now=NOW) == (
        [],
        ["Attribution does not have a common covered starting close."],
    )


def test_unknown_account_value_is_partial_and_one_sided_availability_is_a_disagreement():
    data = agreeing()
    data["dashboard"]["total_value"] = None
    data["overview"]["total_value"] = None
    found, unverified = audit.check(data, now=NOW)
    assert not found
    assert "Account value is unavailable on Dashboard and Portfolio." in unverified

    data["overview"]["total_value"] = 700
    found, unverified = audit.check(data, now=NOW)
    assert found == [
        "Account value is available on only one of Dashboard and Portfolio."
    ]
    assert not unverified
