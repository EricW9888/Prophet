"""Figures quoted from a company's reported statements are grounded; others are not."""

from investos.services.quantity_evidence import (
    audit_numeric_narrative,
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


def test_no_statements_means_no_measurements():
    assert statement_measurements({}) == []
    assert statement_measurements(None) == []
