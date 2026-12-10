"""Remediation 2026-12-09, work package WP02 (capital-efficiency and cost-of-capital tasks)."""

from __future__ import annotations

import pandas as pd
import pytest

from etf_cockpit.data.capital_allocation import capital_allocation_analysis
from etf_cockpit.data.capital_efficiency import (
    build_cost_of_capital_ledger,
    capm_cost_of_equity,
    compute_wacc,
    cost_of_capital_sensitivity_grid,
    capital_efficiency_analysis,
)
from test_bug_ca1_capital_allocation import _market
from test_capital_allocation import _analyse, _fact, _statements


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


# --- T-J10a: capital efficiency (peer cut-off, R&D history, tax year, annual periods, metadata) -----------------------


def _ce_row(
    instrument: str, year: int, metric: str, value: float, *, currency: str | None = "EUR", scope: str | None = "group",
    filed: str | None = None, period: tuple[str, str, str] | None = None, source: str = "",
) -> dict[str, object]:
    start, end, fiscal_period = period or (f"{year}-01-01", f"{year}-12-31", "FY")
    known = filed or f"{year + 1}-02-15T00:00:00Z"
    return {
        "instrument_id": instrument, "canonical_metric": metric, "value": value, "start": start, "end": end,
        "period_end": end, "fiscal_year": year, "fiscal_period": fiscal_period, "source_id": source or f"{instrument}-{metric}-{end}-{known}",
        "filed": known, "known_at": known, "available_at": known, "unit": "EUR", "currency": currency, "consolidation_scope": scope,
        "dimensions": "", "restatement_kind": "reported",
    }


def _ce_frame(instrument: str, years: list[int], **metrics: float) -> pd.DataFrame:
    return pd.DataFrame([_ce_row(instrument, year, metric, value) for year in years for metric, value in metrics.items()])


_BASE = {"operating_income": 100.0, "equity": 1000.0, "debt": 0.0, "cash": 0.0}


def test_j10_1_peer_percentile_uses_the_view_known_at_the_cutoff_and_skips_the_target() -> None:
    target = _ce_frame("T", [2025], operating_income=20.0, equity=100.0, debt=0.0, cash=0.0)
    peer_a = _ce_frame("A", [2025], operating_income=10.0, equity=100.0, debt=0.0, cash=0.0)
    peer_b = _ce_frame("B", [2025], operating_income=40.0, equity=100.0, debt=0.0, cash=0.0)
    restated = pd.DataFrame([_ce_row("B", 2025, "operating_income", 8.0, filed="2027-03-01T00:00:00Z")])
    peers = pd.concat([target, peer_a, peer_b, restated], ignore_index=True)
    result = capital_efficiency_analysis(target, instrument_id="T", tax_rate=0.25, peer_frame=peers, as_known_at="2026-12-31")
    context = result["sector_relative"]
    # ROIC: target 0.15; A 0.075; B 0.30 as known at the cutoff (0.06 once restated in 2027).
    assert context["peer_count"] == 2
    assert context["percentiles"]["roic"] == pytest.approx(50.0)


def test_j10_2_intangible_adjustment_needs_a_full_cohort_history() -> None:
    frame = _ce_frame("T", list(range(2019, 2026)), research_and_development=100.0, **_BASE)
    assumptions = {"enabled": True, "research_years": 5, "research_capitalisation_rate": 1.0}
    result = capital_efficiency_analysis(frame, instrument_id="T", tax_rate=0.0, intangible_assumptions=assumptions)
    history = result["adjusted"]["history"]
    assert len(history) == 7
    for item in history[:5]:
        assert item["roic"] is None and item["adjustment_status"] == "intangible_history_incomplete"
        assert item["adjusted_operating_income"] is None and item["adjusted_invested_capital"] is None
        assert item["reported_operating_income"] == 100.0 and item["reported_invested_capital"] == 1000.0
    for item in history[5:]:
        assert item["adjusted_operating_income"] == pytest.approx(100.0)
        assert item["intangible_asset"] == pytest.approx(300.0)
        assert item["roic"] == pytest.approx(0.076923, abs=1e-6)


def test_j10_3_tax_rate_takes_both_facts_from_the_same_year() -> None:
    rows = [
        _ce_row("T", 2025, "tax_expense", 20.0),
        _ce_row("T", 2024, "income_before_tax", 100.0),
        _ce_row("T", 2025, "income_before_tax", 100.0),
        _ce_row("T", 2026, "income_before_tax", 400.0),
        _ce_row("T", 2026, "operating_income", 90.0),
    ]
    result = capital_efficiency_analysis(pd.DataFrame(rows), instrument_id="T")
    assert result["calculation_inputs"]["tax_rate"] == pytest.approx(0.20)  # before: 20 / 400 = 0.05
    assert result["calculation_inputs"]["tax_rate_basis"] == "reported_effective_rate"


def test_j10_4_non_annual_periods_give_no_return_on_capital() -> None:
    quarter, half = ("2025-01-01", "2025-03-31", "Q1"), ("2025-01-01", "2025-06-30", "H1")
    rows = []
    for period, income in ((quarter, 5.0), (half, 10.0)):
        rows += [_ce_row("T", 2025, metric, value, period=period) for metric, value in (("operating_income", income), ("equity", 100.0), ("debt", 0.0), ("cash", 0.0), ("revenue", 50.0), ("assets", 200.0))]
    result = capital_efficiency_analysis(pd.DataFrame(rows), instrument_id="T", tax_rate=0.0)
    history = result["reported"]["history"]
    assert len(history) == 2
    for item in history:
        assert item["roic"] is None and item["sales_to_capital"] is None and item["asset_turns"] is None
        assert item["period_basis"] == "non_annual_period"
    assert result["reported"]["metrics"]["roic"]["value"] is None  # before: 0.10


def _single_period(**currency_or_scope: object) -> dict[str, object]:
    rows = []
    for metric, value in (("operating_income", 20.0), ("equity", 100.0), ("debt", 30.0), ("cash", 10.0)):
        kwargs = {"currency": "EUR", "scope": "group"}
        if metric != "operating_income":
            kwargs.update(currency_or_scope)
        rows.append(_ce_row("T", 2025, metric, value, **kwargs))  # type: ignore[arg-type]
    return capital_efficiency_analysis(pd.DataFrame(rows), instrument_id="T", tax_rate=0.25)["reported"]["history"][0]["comparability"]


def test_j10_5_a_row_without_a_currency_fails_the_period() -> None:
    comparability = _single_period(currency=None)
    assert comparability["reason"] == "currency_missing" and comparability["status"] == "unavailable"  # before: available


def test_j10_6_a_row_without_a_scope_fails_the_period() -> None:
    comparability = _single_period(scope=None)
    assert comparability["reason"] == "accounting_scope_missing" and comparability["status"] == "unavailable"


def test_j10_7_an_explicit_tax_rate_applies_to_every_year() -> None:
    frame = _ce_frame("T", [2023, 2024, 2025], operating_income=100.0, equity=1000.0, debt=0.0, cash=0.0)
    result = capital_efficiency_analysis(frame, instrument_id="T", tax_rate=0.25)
    assert [item["nopat"] for item in result["reported"]["history"]] == [75.0, 75.0, 75.0]
    assert result["calculation_inputs"]["tax_rate_basis"] == "explicit_assumption"  # pin: passes before the change


def _distribution_frame() -> pd.DataFrame:
    frame = _statements()
    frame = frame.loc[frame["fiscal_year"].eq(2023)].copy()
    facts = (("dividends", 30e6), ("gross_buybacks", 30e6), ("equity_issuance", 10e6))
    return pd.concat([frame, pd.DataFrame([_fact(2023, metric, value) for metric, value in facts])], ignore_index=True)


def _calendar_close(**changes: object) -> dict[str, object]:
    return _market(market_cap_at="2023-12-29", market_cap_effective_at="2023-12-29T21:00:00Z", market_cap_known_at="2023-12-30T00:00:00Z", **changes)


def test_j10_9_shareholder_yield_divides_by_the_dated_market_cap() -> None:
    # pin: passes before the change. Distributions less issuance 50e6.
    for cap, expected in ((1.0e9, 0.05), (1.5e9, 0.0333333)):
        metric = _analyse(_distribution_frame(), market_inputs=_calendar_close(market_cap=cap))["metrics"]["shareholder_yield"]
        assert metric["value"] == pytest.approx(expected, abs=1e-6)
        assert metric["market_input_date"] == "2023-12-29"
    undated = _calendar_close(market_cap=1.0e9)
    del undated["market_cap_at"]
    metric = _analyse(_distribution_frame(), market_inputs=undated)["metrics"]["shareholder_yield"]
    assert metric["value"] is None and metric["status"] in {"missing", "unavailable"}


# --- T-A08: EV-to-equity bridge and scenario labels (tests only; pins pass before and after) --------------------------

_BRIDGE_VALUES = {
    "net_debt": 100.0, "lease_liabilities": 20.0, "minority_interest": 10.0, "preferred_equity": 5.0,
    "pension_deficit": 15.0, "non_operating_assets": 40.0,
}


def test_a08_1_fcff_bridge_with_all_six_items_gives_the_exact_equity_value() -> None:
    from etf_cockpit.data import stock_research as sr

    bridge = sr._ev_equity_bridge(_BRIDGE_VALUES, {}, "fcff")
    enterprise_value = 1000.0
    assert bridge["status"] == "complete" and bridge["missing"] == []
    assert enterprise_value + bridge["total_claims"] == enterprise_value - 100.0 - 20.0 - 10.0 - 5.0 - 15.0 + 40.0 == 890.0


def test_a08_2_a_missing_item_that_is_not_declared_gives_incomplete_and_no_total() -> None:
    from etf_cockpit.data import stock_research as sr

    values = {key: value for key, value in _BRIDGE_VALUES.items() if key != "pension_deficit"}
    bridge = sr._ev_equity_bridge(values, {}, "fcff")
    assert bridge["status"] == "incomplete" and bridge["total_claims"] is None
    assert bridge["missing"] == ["pension_deficit"]


def test_a08_3_fcfe_skips_the_bridge() -> None:
    from etf_cockpit.data import stock_research as sr

    bridge = sr._ev_equity_bridge({}, {}, "fcfe")
    assert bridge["status"] == "not_applicable" and bridge["total_claims"] == 0.0


def test_a08_4_monte_carlo_keeps_the_sensitivity_flags() -> None:
    from etf_cockpit.data import stock_research as sr

    result = sr.run_monte_carlo({"x": 5.0}, {"x": 0.5}, lambda draw: draw["x"] * 2.0, seed_key="ACME|2026-06-30", draws=200)
    assert result["status"] == "available"
    assert result["is_probability"] is False and result["kind"] == "sensitivity" and result["score_eligible"] is False


# --- T-A11: what cash shareholder yield and the buyback comparison do not measure ------------------------------------


def _flow_frame(**flows: float) -> pd.DataFrame:
    frame = _statements()
    frame = frame.loc[frame["fiscal_year"].eq(2023)].copy()
    return pd.concat([frame, pd.DataFrame([_fact(2023, metric, value) for metric, value in flows.items()])], ignore_index=True)


def test_a11_1_shareholder_yield_value_is_unchanged_and_states_its_limitation() -> None:
    frame = _flow_frame(dividends=20e6, gross_buybacks=50e6, equity_issuance=0.0)
    metric = _analyse(frame, market_inputs=_calendar_close(market_cap=1.0e9))["metrics"]["shareholder_yield"]
    assert metric["value"] == pytest.approx(0.07, abs=1e-12)
    assert metric["limitation"] == (
        "cash distributions less cash issuance; shares issued without cash (share-based pay, share-settled acquisitions) "
        "are not included; read with the share-count roll-forward"
    )


def test_a11_2_buyback_comparison_states_that_it_is_monetary() -> None:
    frame = _flow_frame(gross_buybacks=100.0, stock_based_compensation=100.0, equity_issuance=0.0)
    metric = _analyse(frame)["metrics"]["buybacks_vs_sbc_issuance"]
    assert metric["status"] == "offsets" and metric["value"] == 0.0
    assert metric["interpretation"] == "monetary_comparison_not_share_count_neutrality"
    assert metric["sign_convention"].endswith("; grant-date expense and repurchase cash buy different share numbers")


# --- T-A12: equity roll-forward, optional other movements -------------------------------------------------------------


def _equity_check(closing: float, **other: float) -> dict[str, object]:
    from etf_cockpit.data.capital_allocation import _equity_reconciliation

    flows = pd.DataFrame([
        _fact(2025, metric, value)
        for metric, value in {"net_income": 50.0, "other_comprehensive_income": 0.0, "dividends": 10.0, "gross_buybacks": 0.0,
                              "equity_issuance": 0.0, "stock_based_compensation": 0.0, **other}.items()
    ])
    point = pd.DataFrame([_fact(2025, "equity", closing, instant=True)])
    previous = pd.DataFrame([_fact(2024, "equity", 500.0, instant=True)])
    return _equity_reconciliation(flows, point, previous, period="FY2025")


def test_a12_1_a_complete_roll_forward_passes() -> None:
    check = _equity_check(540.0)
    assert check["status"] == "passed" and check["value"] == pytest.approx(0.0)


def test_a12_2_an_unexplained_residual_is_not_a_failure() -> None:
    check = _equity_check(560.0)
    assert check["status"] == "unexplained_residual"
    assert check["value"] == pytest.approx(20.0)
    assert check["limitation"] == "other_equity_movements_not_reported"


def test_a12_3_reported_other_movements_explain_the_residual() -> None:
    check = _equity_check(560.0, other_equity_movements=20.0)
    assert check["status"] == "passed" and check["value"] == pytest.approx(0.0)


def test_a12_4_reported_other_movements_that_do_not_explain_it_fail() -> None:
    check = _equity_check(560.0, other_equity_movements=5.0)
    assert check["status"] == "failed" and check["value"] == pytest.approx(15.0)


# --- T-A13: share roll-forward uses point-in-time shares only ---------------------------------------------------------


def _share_check(opening: float, closing: float, issued: float, repurchased: float, *, metric: str = "shares_outstanding", factor: float = 1.0) -> dict[str, object]:
    from etf_cockpit.data.capital_allocation import _share_reconciliation

    flows = pd.DataFrame([_fact(2025, "shares_issued", issued), _fact(2025, "shares_repurchased", repurchased)])
    point = pd.DataFrame([_fact(2025, metric, closing, instant=True)])
    previous = pd.DataFrame([_fact(2024, metric, opening, instant=True)])
    return _share_reconciliation(flows, point, previous, period="FY2025", action_evidence={"status": "available", "split_factor": factor})


def test_a13_1_a_weighted_average_share_count_does_not_enter_the_roll_forward() -> None:
    check = _share_check(100.0, 104.0, 6.0, 2.0, metric="basic_shares")
    assert check["status"] == "unavailable"
    assert check["limitation"] == "point_in_time_share_count_required"


def test_a13_2_point_in_time_shares_reconcile() -> None:
    check = _share_check(100.0, 104.0, 6.0, 2.0)
    assert check["status"] == "passed" and check["value"] == pytest.approx(0.0)


def test_a13_3_point_in_time_shares_reconcile_across_a_split() -> None:
    check = _share_check(100.0, 208.0, 10.0, 2.0, factor=2.0)
    assert check["status"] == "passed" and check["value"] == pytest.approx(0.0)
