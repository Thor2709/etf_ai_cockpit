"""Audit 2026-12-06 WP07: fund, fixed-income, real-asset and Sparebank research numbers (one test per record)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest


def test_new49_fallback_scales_annual_fees_to_the_forecast_horizon(tmp_path) -> None:
    from etf_cockpit.analysis.decision.etf import compose_etf_decision
    from tests import test_decision_etf as base

    economics = replace(base._economics_report(tmp_path), tracking_status="unavailable", tracking_difference=None)
    peers = base._observations("expected_etf_return", (0.01, 0.02, 0.03, 0.04))
    result = compose_etf_decision(
        "target", base._context("target"), base.DECISION, etf_economics=economics,
        liquidity_report={"status": "available", "as_of": base.EFFECTIVE, "source_id": "liquidity:target", "estimated_cost_bps": 10.0},
        liquidity_known_at=base.DECISION,
        look_through={"status": "available", "freshness": "current", "holdings_date": "2026-01-05", "decision_time": base.DECISION,
                      "lineage": {"known_at": base.DECISION}, "calculated_metrics": {}, "fundamental_data_coverage": {}},
        expected_index_return=base._evidence_record(0.01, "index", horizon_days=21),
        structural_drag=base._evidence_record(0.003, "drag"),
        comparison_groups=base._comparison_groups(peers), exposure_peer_observations=peers,
    )
    drivers = {item.metric_id: item for item in result.drivers}
    ter = economics.fund_metrics["ter"]
    assert drivers["expected_etf_return"].raw_value == pytest.approx(0.01 - (ter + 0.003) * 21 / 252 - 0.001)


def test_calc020_duration_pnl_scales_by_the_dirty_value() -> None:
    from etf_cockpit.analysis.fixed_income_analytics import calculate_fixed_income_analytics
    from etf_cockpit.analysis.fixed_income_risk import calculate_fixed_income_risk
    from tests.test_fixed_income_risk import _risk

    item = _risk(valuation=replace(_risk().valuation, settlement_date=date(2026, 4, 1)), spread_shock_bps=Decimal("100"))
    base = calculate_fixed_income_analytics(item.valuation)
    assert base.curve_dirty_value > base.curve_model_value  # accrued interest is owed
    result = calculate_fixed_income_risk(item)
    dy = Decimal("0.001")
    expected = base.curve_dirty_value * (-base.modified_duration * dy + base.convexity * dy * dy / 2) * 10
    assert result.scenarios[0].rate_approximation_pnl == pytest.approx(expected)
    # T-J02 (J02-1): spread pnl is a full reprice, not the linear duration term
    from etf_cockpit.analysis.fixed_income_risk import CurveShock, _reprice

    up = _reprice(item, CurveShock("s", Decimal("110"))).curve_model_value
    down = _reprice(item, CurveShock("s", Decimal("10"))).curve_model_value
    assert result.scenarios[0].spread_pnl == pytest.approx((up - down) * 10)
    assert result.scenarios[0].spread_pnl == pytest.approx(Decimal("-7.175897174"))


def test_calc016_cost_income_effects_sum_to_the_change() -> None:
    from etf_cockpit.analysis.sparebank.bank_economics import efficiency_effects

    result = efficiency_effects(100.0, 120.0, 100.0, 108.0)
    assert result["income_effect"] == pytest.approx(-1 / 6)
    assert result["income_effect"] + result["cost_effect"] == pytest.approx(result["change"])
    assert efficiency_effects(-100.0, 120.0, 100.0, 108.0)["income_effect"] is None


def test_calc018_loss_year_pays_no_negative_dividend() -> None:
    from etf_cockpit.analysis.sparebank.claim import build_claim_path, build_claim_state
    from tests.test_sparebank_claim import _fixture

    evidence = _fixture("teaching_bank.json")
    evidence["facts"]["gavefond"] = {"available": True, "value": 0.0}
    path = build_claim_path(build_claim_state(evidence), [{"profit": -100.0, "owner_payout_ratio": 0.5, "self_owned_payout_ratio": 0.5}])
    assert path.periods[0]["owner_distribution"] == 0.0
    assert path.periods[0]["self_owned_distribution"] == 0.0


def test_calc022_official_holdings_are_mapped_look_through() -> None:
    from etf_cockpit.features.overlap import calculate_direct_overlap
    from tests.test_overlap import _rows

    rows = _rows()
    rows = rows[rows["instrument_id"].eq("ETF-A")].assign(authority="official")
    report = calculate_direct_overlap(rows, ["ETF-A"], current_weights={"ETF-A": 1.0}, today=date(2026, 7, 18))
    assert report.mapped_weight == pytest.approx(1.0)
    assert report.unknown_weight == pytest.approx(0.0)


def test_calc019_act360_accrues_on_a_360_day_year() -> None:
    from etf_cockpit.analysis.fixed_income_analytics import ContractualCashFlow, accrued_interest
    from etf_cockpit.data.market_calendar import DayCountConvention
    from tests.test_fixed_income_risk import _valuation

    flows = (
        ContractualCashFlow(date(2027, 1, 1), Decimal("10"), "coupon", "terms-v1", date(2026, 1, 1), date(2027, 1, 1)),
        ContractualCashFlow(date(2027, 1, 1), Decimal("100"), "redemption", "terms-v1"),
    )
    valuation = replace(_valuation(), settlement_date=date(2026, 6, 30), coupon_rate=Decimal("0.10"), coupon_frequency=1,
                        day_count=DayCountConvention.ACT_360, cashflows=flows, curve=None)
    assert accrued_interest(valuation) == pytest.approx(Decimal("5"))


def test_new58_default_loss_cannot_exceed_the_dirty_value() -> None:
    from etf_cockpit.analysis.fixed_income_returns import _default_return

    item = SimpleNamespace(default_probability=Decimal("1"), recovery_rate=Decimal("0"))
    assert _default_return(item, Decimal("40")) == Decimal("-1")


def test_calc024_reported_total_return_is_reconciled_independently() -> None:
    from etf_cockpit.analysis.fund_analysis import analyze_fund
    from tests.test_fund_analysis import _input

    consistent = analyze_fund(_input())
    reported = consistent.return_decomposition.total_return
    assert analyze_fund(replace(_input(), reported_total_return=reported)).status == "available"
    inconsistent = analyze_fund(replace(_input(), reported_total_return=reported + Decimal("0.01")))
    assert inconsistent.return_decomposition.status == "insufficient_evidence"
    assert "reported_total_return_mismatch" in inconsistent.return_decomposition.reason_codes


def test_new14_fee_drag_compounds() -> None:
    from etf_cockpit.analysis.fund_analysis import analyze_fund
    from tests.test_fund_analysis import _input

    result = analyze_fund(_input()).return_decomposition
    assert result.total_return == (1 + result.nav_change_return) * (1 + result.class_fee_return) - 1


def test_new14_prob_loss_probability_uses_the_calibrated_distribution() -> None:
    from etf_cockpit.analysis.fund_forecasts import forecast_fund_return
    from tests.test_fund_forecasts import _calibration, _cohort, _input

    calibration = tuple(replace(row, nonconformity_score=Decimal("0.05")) for row in _calibration(20))
    result = forecast_fund_return(_input(cohort=_cohort(), calibration=calibration))
    assert result.q05 < 0
    assert result.loss_probability >= Decimal("0.05")


def test_new20_ffo_adds_back_real_estate_impairment() -> None:
    from tests.test_real_asset_sector_adapters import _build, _metric

    evidence = tuple(_metric(name, "reit", value) for name, value in {
        "net_income": 100, "depreciation_amortisation": 40, "property_sale_gains": 10, "real_estate_impairment": 25,
    }.items())
    rows = {row.metric: row for row in _build("reit", evidence).metrics}
    assert rows["ffo"].value == pytest.approx(155.0)


def test_calc017_non_numeric_prior_rwa_degrades_to_none() -> None:
    from etf_cockpit.analysis.sparebank.bank_economics import calculate_capital

    result = calculate_capital(100.0, 10.0, 5.0, 1000.0, 0.1, prior_cet1=90.0, prior_rwa="n/a")
    assert result.ratio_change_numerator_effect is None and result.ratio_change_rwa_effect is None


def test_new62_out_of_the_money_right_has_no_negative_value() -> None:
    from etf_cockpit.analysis.sparebank.events import rights_issue

    assert rights_issue(100.0, 1000.0, 120.0, cum_price=100.0)["right_value"] == 0.0


def test_calc013_dilutive_buyback_is_reported_signed() -> None:
    from etf_cockpit.analysis.sparebank.valuation import buyback_accretion

    result = buyback_accretion(1000.0, 1000.0, 10.0, 5.0, 170.0)
    assert result["intrinsic_accretion"] == pytest.approx(-70.0)
    assert result["intrinsic_accretion_eligible"] is False


def test_new78_negative_scenario_weight_is_rejected() -> None:
    from etf_cockpit.portfolio.sparebank_constraints import confidence_factor

    assert confidence_factor(((2.0, "high"), (-1.0, "low")), {"high": 1.0, "low": 0.25}) is None


def test_new35_impossible_kid_date_is_not_emitted(tmp_path, monkeypatch) -> None:
    from etf_cockpit.parsers.priips_kid import parse_priips_kid
    from tests.test_priips_kid_parser import _fake_pdfplumber

    path = tmp_path / "kid.pdf"
    path.write_bytes(b"synthetic-kid")
    _fake_pdfplumber(monkeypatch, ["Key Information Document\nProduct: Example ETF\nIE000Q4J3CW6\nThis document is dated 03/25/2025."])
    result = parse_priips_kid(path, expected_isin="IE000Q4J3CW6")
    assert result.records[0].document_date is None
    assert any(item.code == "document_date_missing" for item in result.warnings)
