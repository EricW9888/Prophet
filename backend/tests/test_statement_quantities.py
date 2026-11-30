"""A quoted figure is grounded only by a source that means the same thing."""

from investos.services.quantity_evidence import (
    audit_numeric_narrative,
    packet_figures,
    shown_figures,
    statement_measurements,
)

PACKET = {
    "subject_id": "company",
    "portfolio_context": {
        "subject_reported_financials": [
            {
                "line": "Revenue",
                "unit": "USD",
                "years": [
                    {"period_end": "2025-12-31", "value": 94827000000.0},
                    {"period_end": "2022-12-31", "value": 81462000000.0},
                ],
            },
            {
                "line": "Operating margin",
                "unit": "percent of revenue",
                "years": [
                    {"period_end": "2025-12-31", "value": 4.6},
                    {"period_end": "2022-12-31", "value": 16.8},
                ],
            },
        ]
    },
}


def test_quoted_statement_figures_are_grounded_and_a_wrong_margin_is_not():
    measurements = statement_measurements(PACKET)
    text = (
        "Revenue was $94.8B in 2025 and $81,462M in 2022; operating margin "
        "fell from 13.7% in 2022 to 4.6% in 2025."
    )

    check = audit_numeric_narrative([text], [], measurements)

    assert check["unbound_financial_quantities"] == ["13.7%"]
    # Without the statements every figure was unbound.
    assert len(audit_numeric_narrative([text], [])["unbound_financial_quantities"]) == 4


def test_a_statement_value_does_not_ground_a_figure_that_means_something_else():
    measurements = statement_measurements(PACKET)
    # Same values as the filed operating margin and revenue, different things.
    text = (
        "The 10-year yield is 4.6%; operating cash flow was $94.8B; "
        "operating margin was 4.6% in 2025."
    )

    check = audit_numeric_narrative([text], [], measurements)

    assert check["unbound_financial_quantities"] == ["$94.8B", "4.6%"]


def test_a_comparison_binds_to_the_line_named_before_it():
    measurements = statement_measurements(PACKET)
    text = (
        "Operating margin was 4.6% (vs. 16.8% in 2022), and revenue reached "
        "$94.8B (from $81,462M)."
    )

    assert audit_numeric_narrative([text], [], measurements)["verified"]


def test_a_bare_margin_takes_the_qualifier_beside_it():
    measurements = statement_measurements(PACKET)
    text = "Margins declined (FY2025 gross 31.0%, operating 4.6%)."

    check = audit_numeric_narrative([text], [], measurements)

    # 4.6% is the operating margin; no gross margin was filed in this packet.
    assert check["unbound_financial_quantities"] == ["31.0%"]


def test_a_figure_in_the_evidence_grounds_the_same_figure_with_the_same_meaning():
    packet = {
        "direct_evidence": [
            {
                "id": "claim-1",
                "type": "claim",
                "text": "Arbitration awards reached nearly 6% of total medical spend.",
            }
        ]
    }
    figures = shown_figures(packet)

    sourced = "Awards are up to ~6% of medical spend in some regions."
    unrelated = "The stock fell 6% on the day."

    assert audit_numeric_narrative([sourced], [], [], figures)["verified"]
    assert audit_numeric_narrative([unrelated], [], [], figures)[
        "unbound_financial_quantities"
    ] == ["6%"]


def test_a_stated_condition_needs_no_source():
    text = "Add to the position if revenue grows >8% and the margin stays ≥ 20%."

    assert audit_numeric_narrative([text], [], [])["verified"]


def test_a_structured_record_grounds_its_value_and_catches_a_wrong_scale():
    figures = packet_figures(
        {
            "top_holdings": [
                {"ticker": "EXA", "name": "Example Industries", "market_value": 357.42}
            ]
        }
    )

    right = "Example Industries is held ($357.42 market value)."
    wrong = "Example Industries is held ($357K market value)."

    assert audit_numeric_narrative([right], [], [], figures)["verified"]
    assert audit_numeric_narrative([wrong], [], [], figures)[
        "unbound_financial_quantities"
    ] == ["$357K"]


def test_no_statements_means_no_measurements():
    assert statement_measurements({}) == []
    assert statement_measurements(None) == []


def test_a_growth_rate_binds_where_its_line_is_named():
    packet = {
        "subject_id": "company",
        "portfolio_context": {
            "subject_reported_financials": [
                {
                    "line": "Revenue growth",
                    "unit": "percent change from a year earlier",
                    "years": [{"period_end": "2025-12-31", "value": 16.4}],
                }
            ]
        },
    }
    measurements = statement_measurements(packet)

    grounded = "Revenue grew 16.4% from a year earlier."
    other_meaning = "The operating margin was 16.4%."

    assert audit_numeric_narrative([grounded], [], measurements)["verified"]
    assert audit_numeric_narrative([other_meaning], [], measurements)[
        "unbound_financial_quantities"
    ] == ["16.4%"]
