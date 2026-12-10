"""Remediation 2026-12-09, work package WP02 (capital-efficiency and cost-of-capital tasks)."""

from __future__ import annotations

import pytest

from etf_cockpit.data.capital_efficiency import (
    build_cost_of_capital_ledger,
    compute_wacc,
    cost_of_capital_sensitivity_grid,
)


def _zero_debt_inputs(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "risk_free_rate": 0.03, "equity_risk_premium": 0.05, "beta": 1.3, "rate_currency": "EUR", "valuation_currency": "EUR",
        "market_cap": 1e9, "debt": 0.0,
    }
    return {**base, **overrides}


# --- T-A09: equity-only WACC at explicit zero debt --------------------------------------------------------------------


def test_a09_1_zero_debt_wacc_equals_the_blume_cost_of_equity() -> None:
    # Blume beta 0.67 * 1.3 + 0.33 = 1.201; k_e = 0.03 + 1.201 * 0.05 = 0.09005; no tax, interest or average debt needed.
    result = compute_wacc(_zero_debt_inputs())
    assert result["status"] == "available"
    assert result["wacc"] == pytest.approx(0.09005, abs=1e-12)
    assert result["cost_of_equity"] == pytest.approx(0.09005, abs=1e-12)
    assert result["weight_equity"] == 1.0 and result["weight_debt"] == 0.0
    assert result["cost_of_debt"] is None and result["cost_of_debt_status"] == "not_required"
    assert result["tax_rate"] is None


def test_a09_2_missing_debt_is_unavailable() -> None:
    inputs = _zero_debt_inputs()
    del inputs["debt"]
    result = compute_wacc(inputs)
    assert result["status"] == "unavailable" and result["wacc"] is None
    assert result["reason"] == "Debt is required (report zero explicitly when none exists)."


def test_a09_3_negative_debt_is_not_meaningful() -> None:
    result = compute_wacc(_zero_debt_inputs(debt=-1.0))
    assert result["status"] == "not_meaningful" and result["wacc"] is None


def test_a09_4_positive_debt_result_is_unchanged() -> None:
    inputs = _zero_debt_inputs(debt=5e8, interest_expense=2.5e7, average_debt=5e8, tax_rate=0.25, tax_rate_source="statutory")
    result = compute_wacc(inputs)
    # k_e 0.09005 at weight 2/3 plus after-tax k_d 0.05 * 0.75 = 0.0375 at weight 1/3.
    assert result["status"] == "available"
    assert result["wacc"] == pytest.approx(2.0 / 3.0 * 0.09005 + 1.0 / 3.0 * 0.0375, abs=1e-12)
    assert result["cost_of_debt_status"] == "proxy" and result["tax_rate"] == 0.25
