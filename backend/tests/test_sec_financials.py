"""A company's reported statements come from its SEC facts, quarter by quarter."""

import json
from uuid import uuid4

from sqlalchemy import func, select

from investos.config import settings
from investos.core.prompting import compact_packet_context
from investos.models.entity import Entity, Security
from investos.models.fundamental import FundamentalMetric
from investos.models.portfolio import Position
from investos.services import business_map
from investos.services.fundamentals import FundamentalMetricService
from investos.services.quantity_evidence import statement_measurements
from investos.services.sec_financials import (
    COMPANYFACTS_URL,
    LINES,
    SecFinancialsService,
    line_figures,
    reported_figures,
    reported_financials,
)
from tests.test_investor_workflows import workflow_session  # noqa: F401

LINE = {line.key: line for line in LINES}


def fact(start, end, val, form="10-Q", filed="2026-01-15", accn="0000000001-26-000001"):
    row = {"end": end, "val": val, "form": form, "filed": filed, "accn": accn}
    if start:
        row["start"] = start
    return row


def payload():
    revenue_old = [fact("2023-01-01", "2023-12-31", 50, "10-K", "2024-02-01")]
    revenue = [
        # Fiscal 2025: Q1 direct, Q2 only as six months, Q3 direct and nine
        # months, the year only in the annual report.
        fact("2025-01-01", "2025-03-31", 10),
        fact("2025-01-01", "2025-06-30", 22),
        fact("2025-07-01", "2025-09-30", 13),
        fact("2025-01-01", "2025-09-30", 35),
        fact("2025-01-01", "2025-12-31", 50, "10-K", "2026-02-01"),
        # A restated first quarter, with the six months that contain it, as a
        # later filing's comparative columns: the later filing wins.
        fact("2025-01-01", "2025-03-31", 11, "10-Q", "2026-05-01"),
        fact("2025-01-01", "2025-06-30", 23, "10-Q", "2026-08-01"),
        # Not a report form: ignored.
        fact("2025-04-01", "2025-06-30", 999, "8-K"),
    ]
    return {
        "facts": {
            "us-gaap": {
                # An older concept the filer stopped using.
                "SalesRevenueNet": {"units": {"USD": revenue_old}},
                "Revenues": {
                    "units": {
                        "USD": revenue,
                        "EUR": [fact("2025-01-01", "2025-03-31", 7)],
                    }
                },
                "EarningsPerShareDiluted": {
                    "units": {
                        "USD/shares": [
                            fact("2025-01-01", "2025-09-30", 3.0),
                            fact("2025-01-01", "2025-12-31", 4.0, "10-K"),
                        ]
                    }
                },
                "CashAndCashEquivalentsAtCarryingValue": {
                    "units": {
                        "USD": [
                            fact(None, "2025-09-30", 5),
                            fact(None, "2025-12-31", 6, "10-K"),
                        ]
                    }
                },
            }
        }
    }


def test_quarters_include_those_reported_only_inside_cumulative_periods():
    figures = line_figures(payload(), LINE["revenue"])
    quarters = {
        f.end.isoformat(): (f.value, f.derived)
        for f in figures
        if f.period == "quarter"
    }
    years = {f.end.isoformat(): f.value for f in figures if f.period == "year"}

    assert figures[0].concept == "us-gaap:Revenues"  # the concept still in use
    assert quarters == {
        "2025-03-31": (11.0, False),  # restated value
        "2025-06-30": (12.0, True),  # six months minus three
        "2025-09-30": (13.0, False),
        "2025-12-31": (15.0, True),  # year minus nine months
    }
    assert years == {"2025-12-31": 50.0}
    assert sum(value for value, _ in quarters.values()) - 1 == years["2025-12-31"]


def test_per_share_figures_are_never_subtracted_and_balances_stay_balances():
    eps = line_figures(payload(), LINE["eps_diluted"])
    assert [f.period for f in eps] == ["year"]  # no derived fourth quarter
    cash = line_figures(payload(), LINE["cash"])
    assert [(f.end.isoformat(), f.period) for f in cash] == [
        ("2025-12-31", "instant"),
        ("2025-09-30", "instant"),
    ]


async def test_refresh_records_the_table_the_packet_carries(
    workflow_session, monkeypatch, tmp_path
):
    session = workflow_session
    monkeypatch.setattr(settings, "STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(business_map, "REQUEST_SPACING_SECONDS", 0)
    tag = uuid4().hex[:5].upper()
    company = Entity(name=f"Synthetic Statements {tag}", entity_type="company")
    session.add(company)
    await session.flush()
    security = Security(
        entity_id=company.id,
        ticker=f"SS{tag}",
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
    # A research observation about the same company.
    session.add(
        FundamentalMetric(
            entity_id=company.id,
            ticker=security.ticker,
            metric_name="Analyst note margin",
            metric_family="margins",
            numeric_value=0.2,
        )
    )
    await session.flush()
    pages = {
        business_map.TICKERS_URL: json.dumps(
            {"0": {"ticker": security.ticker, "cik_str": 77}}
        ),
        COMPANYFACTS_URL.format(cik=77): json.dumps(payload()),
    }

    async def fake_fetch(url):
        return pages[url]

    outcomes = await SecFinancialsService(session, fetch=fake_fetch).refresh(limit=50)
    assert outcomes == {"recorded": 1}

    table = {row["line"]: row for row in await reported_financials(session, company.id)}
    assert [cell["value"] for cell in table["Revenue"]["quarters"]] == [15, 13, 12, 11]
    assert table["Revenue"]["quarters"][0]["derived"] is True
    assert table["Cash and equivalents"]["balances"][0]["period_end"] == "2025-12-31"
    assert "Gross profit" not in table  # the filer reports none

    # Loose metric slots keep research observations; statements are the table.
    loose = await FundamentalMetricService(session).relevant_metrics(
        subject_type="entity", subject_id=company.id, limit=10
    )
    assert [m["metric_name"] for m in loose] == ["Analyst note margin"]

    # The table survives prompt compaction for a company question.
    compact = compact_packet_context(
        {
            "subject_type": "entity",
            "research_plan": {"portfolio_context_role": "not_needed"},
            "portfolio_context": {"subject_reported_financials": list(table.values())},
        }
    )
    assert compact["portfolio_context"]["subject_reported_financials"]

    # Reading the same filings again adds nothing.
    stored = await session.scalar(
        select(func.count())
        .select_from(FundamentalMetric)
        .where(FundamentalMetric.entity_id == company.id)
    )
    await SecFinancialsService(session, fetch=fake_fetch).refresh_entity(
        company.id, security.ticker, {security.ticker: 77}
    )
    again = {row["line"]: row for row in await reported_financials(session, company.id)}
    assert len(again["Revenue"]["quarters"]) == 4
    assert (
        await session.scalar(
            select(func.count())
            .select_from(FundamentalMetric)
            .where(FundamentalMetric.entity_id == company.id)
        )
        == stored
    )

    # A later filing restates the latest quarter: the table shows the new value,
    # and the value held before is kept, retired, with its own filing.
    restated = payload()
    restated["facts"]["us-gaap"]["Revenues"]["units"]["USD"].append(
        fact(
            "2025-07-01", "2025-09-30", 14, "10-Q", "2026-09-01", "0000000002-26-000002"
        )
    )
    pages[COMPANYFACTS_URL.format(cik=77)] = json.dumps(restated)
    await SecFinancialsService(session, fetch=fake_fetch).refresh_entity(
        company.id, security.ticker, {security.ticker: 77}
    )
    table = {row["line"]: row for row in await reported_financials(session, company.id)}
    september = [
        c for c in table["Revenue"]["quarters"] if c["period_end"] == "2025-09-30"
    ]
    assert [c["value"] for c in september] == [14]
    retired = (
        await session.scalars(
            select(FundamentalMetric).where(
                FundamentalMetric.entity_id == company.id,
                FundamentalMetric.metric_name == "Revenue",
                FundamentalMetric.is_deprecated.is_(True),
            )
        )
    ).all()
    assert any(
        float(row.numeric_value) == 13
        and row.metadata_json["end"] == "2025-09-30"
        and row.metadata_json["accession"] == "0000000001-26-000001"
        for row in retired
    )


def test_a_foreign_filer_reports_in_its_own_currency():
    yen_report = {
        "facts": {
            "ifrs-full": {
                "Revenue": {
                    "units": {
                        "JPY": [
                            fact("2025-01-01", "2025-12-31", 2.7e12, "20-F"),
                            fact("2024-01-01", "2024-12-31", 2.5e12, "20-F"),
                        ]
                    }
                },
                "DilutedEarningsLossPerShare": {
                    "units": {
                        "JPY/shares": [fact("2025-01-01", "2025-12-31", 250.0, "20-F")]
                    }
                },
            }
        }
    }

    figures = reported_figures(yen_report)

    assert {figure.currency for figure in figures} == {"JPY"}
    assert sorted(figure.line.key for figure in figures) == [
        "eps_diluted",
        "revenue",
        "revenue",
    ]
    # The quoted-figure check keeps the currency the filer reported in.
    measured = statement_measurements(
        {
            "subject_id": "company",
            "portfolio_context": {
                "subject_reported_financials": [
                    {
                        "line": "Revenue",
                        "unit": "JPY",
                        "years": [{"period_end": "2025-12-31", "value": 2.7e12}],
                    }
                ]
            },
        }
    )
    assert measured[0]["unit"] == "JPY"


def test_us_dollars_win_when_the_filer_reports_them():
    data = payload()

    assert {figure.currency for figure in reported_figures(data)} == {"USD"}


def test_no_currency_amounts_means_no_statements():
    assert reported_figures({"facts": {"dei": {}}}) == []


def test_margins_are_computed_from_the_filed_figures():
    from investos.services.sec_financials import margin_lines

    table = {
        "Revenue": {"years": [{"period_end": "2025-12-31", "value": 94827.0}]},
        "Operating income": {
            "years": [{"period_end": "2025-12-31", "value": 4355.0}],
            "quarters": [{"period_end": "2025-12-31", "value": 1.0, "derived": True}],
        },
    }
    lines = margin_lines(table)
    assert lines["Operating margin"]["years"] == [
        {"period_end": "2025-12-31", "value": 4.6}
    ]
    # No revenue for that quarter: no margin is invented.
    assert lines["Operating margin"]["quarters"] == []
    assert lines["Gross margin"]["years"] == []


def test_growth_compares_each_period_with_the_same_period_a_year_earlier():
    from investos.services.sec_financials import growth_lines

    table = {
        "Revenue": {
            "years": [
                {"period_end": "2025-12-31", "value": 125.0},
                {"period_end": "2024-12-31", "value": 100.0},
            ],
            "quarters": [
                {"period_end": "2025-09-30", "value": 33.0, "derived": True},
                {"period_end": "2025-06-30", "value": 30.0},
                {"period_end": "2024-09-30", "value": 30.0},
            ],
        },
        "Net income": {
            "years": [
                {"period_end": "2025-12-31", "value": 10.0},
                {"period_end": "2024-12-31", "value": -4.0},
            ]
        },
    }

    lines = growth_lines(table)

    assert lines["Revenue growth"]["years"] == [
        {"period_end": "2025-12-31", "value": 25.0}
    ]
    # Against the same quarter a year earlier, not the quarter before.
    assert lines["Revenue growth"]["quarters"] == [
        {"period_end": "2025-09-30", "value": 10.0, "derived": True}
    ]
    # From a loss there is no meaningful percentage: none is shown.
    assert lines["Net income growth"]["years"] == []
    assert lines["Diluted EPS growth"]["years"] == []


async def test_one_company_failing_does_not_stop_the_rest(
    workflow_session, monkeypatch, tmp_path
):
    """A failed read rolls back, which expires every loaded row. The next
    company must still be recorded (2026-12-14: reading its id needed a lazy
    load outside the async context, and the whole run failed)."""
    session = workflow_session
    monkeypatch.setattr(settings, "STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(business_map, "REQUEST_SPACING_SECONDS", 0)
    tag = uuid4().hex[:5].upper()
    tickers = []
    for name, prefix, value in (("Unreachable", "UR", 20), ("Unlisted", "UL", 10)):
        company = Entity(name=f"{name} Filer {tag}", entity_type="company")
        session.add(company)
        await session.flush()
        security = Security(
            entity_id=company.id,
            ticker=f"{prefix}{tag}",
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
        tickers.append(security.ticker)
    # Committed, so the rows are persistent and a rollback expires them.
    await session.commit()

    async def fake_fetch(url):
        if url == business_map.TICKERS_URL:
            return json.dumps({"0": {"ticker": tickers[0], "cik_str": 88}})
        raise OSError("SEC did not answer")

    outcomes = await SecFinancialsService(session, fetch=fake_fetch).refresh(limit=50)
    assert outcomes == {"fetch_failed": 1, "no_sec_filer": 1}
