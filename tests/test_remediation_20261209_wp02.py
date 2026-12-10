"""Remediation 2026-12-09, work package WP02 (capital-efficiency and cost-of-capital tasks)."""

from __future__ import annotations

import pytest

from etf_cockpit.data.capital_efficiency import (
    build_cost_of_capital_ledger,
    capm_cost_of_equity,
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


# --- T-A10: cost-of-capital sensitivity for sourced inputs ------------------------------------------------------------


def _observed_ledger():  # type: ignore[no-untyped-def]
    return build_cost_of_capital_ledger(
        {
            "risk_free_rate": 0.04, "equity_risk_premium": 0.05, "beta": 1.0, "beta_source": "a", "risk_free_source": "b",
            "equity_risk_premium_source": "c", "wacc": 0.09,
        }
    )


def test_a10_1_observed_ledger_gets_a_sensitivity_grid() -> None:
    ledger = _observed_ledger()
    assert ledger.basis == "observed" and ledger.cost_of_equity == pytest.approx(0.09) and ledger.wacc == 0.09
    grid = cost_of_capital_sensitivity_grid(ledger)
    assert grid["status"] == "available" and len(grid["cells"]) == 9
    assert grid["label"] == "sourced_inputs_sensitivity"


def test_a10_2_scenario_ledger_keeps_its_label_and_cells() -> None:
    scenario = build_cost_of_capital_ledger({"wacc": 0.09, "cost_of_equity": 0.11})
    grid = cost_of_capital_sensitivity_grid(scenario)
    assert scenario.basis == "scenario" and grid["status"] == "available" and grid["label"] == "scenario"
    assert len(grid["cells"]) == 9
    assert {(round(c["cost_of_equity"], 12), round(c["wacc"], 12)) for c in grid["cells"]} == {
        (round(0.11 + a, 12), round(0.09 + b, 12)) for a in (-0.01, 0.0, 0.01) for b in (-0.01, 0.0, 0.01)
    }


def test_a10_2b_cells_with_a_non_positive_rate_are_dropped() -> None:
    ledger = build_cost_of_capital_ledger({"wacc": 0.005, "cost_of_equity": 0.11})
    grid = cost_of_capital_sensitivity_grid(ledger)
    assert grid["status"] == "available" and len(grid["cells"]) == 6
    assert all(c["wacc"] > 0 and c["cost_of_equity"] > 0 for c in grid["cells"])


def test_a10_3_gordon_value_over_the_grid_waccs() -> None:
    grid = cost_of_capital_sensitivity_grid(_observed_ledger())
    waccs = sorted({round(c["wacc"], 12) for c in grid["cells"]})
    assert waccs == [0.08, 0.09, 0.10]
    values = [100.0 / (w - 0.03) for w in waccs]  # next-year cash flow of 100, growth 3 %
    assert values == pytest.approx([2000.0, 1666.67, 1428.57], abs=0.005)


# --- T-A16c: one cost-of-equity function (Blume-adjusted CAPM) -------------------------------------------------------

_RATES = {"risk_free_rate": 0.03, "equity_risk_premium": 0.05, "beta": 1.3}


def test_a16_22_capm_cost_of_equity_uses_the_blume_beta() -> None:
    cost_of_equity, adjusted_beta = capm_cost_of_equity(0.03, 0.05, 1.3)
    assert cost_of_equity == pytest.approx(0.09005, abs=1e-12) and adjusted_beta == pytest.approx(1.201, abs=1e-12)


def test_a16_23_ledger_without_wacc_inputs_uses_the_adjusted_beta() -> None:
    ledger = build_cost_of_capital_ledger(_RATES)
    assert ledger.cost_of_equity == pytest.approx(0.09005, abs=1e-12)  # before: 0.095 (raw beta)
    assert ledger.adjusted_beta == pytest.approx(1.201, abs=1e-12)
    assert ledger.to_dict()["adjusted_beta"] == ledger.adjusted_beta


def test_a16_24_ledger_with_zero_debt_wacc_inputs_gives_the_same_rate() -> None:
    wacc_inputs = {"rate_currency": "EUR", "valuation_currency": "EUR", "market_cap": 1e9, "debt": 0.0}
    built = build_cost_of_capital_ledger({**_RATES, "wacc_inputs": wacc_inputs})
    plain = build_cost_of_capital_ledger(_RATES)
    assert built.wacc == pytest.approx(0.09005, abs=1e-12) and built.cost_of_equity == built.wacc
    assert built.cost_of_equity == plain.cost_of_equity
    assert built.adjusted_beta == pytest.approx(1.201, abs=1e-12)


def test_a16_25_explicit_cost_of_equity_is_unchanged_and_has_no_adjusted_beta() -> None:
    ledger = build_cost_of_capital_ledger({**_RATES, "cost_of_equity": 0.11})
    assert ledger.cost_of_equity == 0.11 and ledger.adjusted_beta is None
    assert ledger.to_dict()["adjusted_beta"] is None
