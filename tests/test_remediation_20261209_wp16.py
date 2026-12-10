"""WP16 (fixed income): T-J01 yield to call, T-J02 spread term, domain and roll label.

Spec: audit/2026-12-09/REMEDIATION_SPEC.md section 16, J-01 and J-02.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from etf_cockpit.analysis.fixed_income_analytics import (
    CallRedemption,
    ContractualCashFlow,
    CurveNode,
    DiscountCurveEvidence,
    FixedIncomeValuationInput,
    calculate_fixed_income_analytics,
)
from etf_cockpit.analysis.fixed_income_returns import (
    FixedIncomeReturnInput,
    calculate_fixed_income_return_decomposition,
)
from etf_cockpit.analysis.fixed_income_risk import (
    CurveShock,
    FixedIncomeRiskInput,
    calculate_fixed_income_risk,
)
from etf_cockpit.data.market_calendar import DayCountConvention

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
TERMS = "terms-v1"


def _coupon(start: date, end: date) -> ContractualCashFlow:
    return ContractualCashFlow(end, Decimal("3.0"), "coupon", TERMS, start, end)


def _bond(**changes: object) -> FixedIncomeValuationInput:
    """Face 100, 6 % semi-annual, 30/360, settlement 2026-01-01, maturity 2028-01-01."""

    dates = [date(2026, 1, 1), date(2026, 7, 1), date(2027, 1, 1), date(2027, 7, 1), date(2028, 1, 1)]
    flows = tuple(_coupon(a, b) for a, b in zip(dates, dates[1:])) + (
        ContractualCashFlow(date(2028, 1, 1), Decimal("100"), "redemption", TERMS),
    )
    base = FixedIncomeValuationInput(
        instrument_id="BOND-J01",
        terms_version_id=TERMS,
        currency="USD",
        face_value=Decimal("100"),
        settlement_date=date(2026, 1, 1),
        maturity_date=date(2028, 1, 1),
        coupon_rate=Decimal("0.06"),
        coupon_frequency=2,
        day_count=DayCountConvention.THIRTY_360_US,
        cashflows=flows,
        decision_time=NOW,
        # The default 1e-6 price tolerance leaves a 3.5e-8 yield error; the spec asserts 1e-8.
        tolerance=Decimal("1e-12"),
    )
    return replace(base, **changes)


def _call(call_date: date) -> CallRedemption:
    return CallRedemption(call_date, Decimal("100"), TERMS)


# ---------------------------------------------------------------- T-J01


def test_j01_1_yield_to_call_includes_accrued_interest_at_the_call_date() -> None:
    item = _bond(clean_price=Decimal("100"), calls=(_call(date(2026, 4, 1)),))
    result = calculate_fixed_income_analytics(item)
    # 2 x (1.015^2 - 1): 1.5 accrued for three months of a 3.0 semi-annual coupon.
    assert float(result.yields_to_call[0].yield_value) == pytest.approx(0.06045, abs=1e-8)
    assert result.yields_to_call[0].call_amount == Decimal("100")


def test_j01_2_call_on_a_coupon_date_has_no_accrued_interest() -> None:
    item = _bond(clean_price=Decimal("100"), calls=(_call(date(2026, 7, 1)),))
    result = calculate_fixed_income_analytics(item)
    assert float(result.yields_to_call[0].yield_value) == pytest.approx(0.06, abs=1e-8)


def test_j01_3_consistent_price_and_yield_do_not_fail_for_a_callable_bond() -> None:
    item = _bond(
        clean_price=Decimal("100"),
        yield_to_maturity=Decimal("0.06"),
        calls=(_call(date(2026, 4, 1)),),
    )
    result = calculate_fixed_income_analytics(item)
    assert float(result.yield_to_maturity) == pytest.approx(0.06, abs=1e-8)
    assert float(result.yields_to_call[0].yield_value) == pytest.approx(0.06045, abs=1e-8)
    assert float(result.yield_to_worst) == pytest.approx(0.06, abs=1e-8)
    assert result.yield_to_worst_basis == "maturity"


def test_j01_4_accrued_call_redemption_is_a_stated_assumption() -> None:
    called = calculate_fixed_income_analytics(
        _bond(clean_price=Decimal("100"), calls=(_call(date(2026, 4, 1)),))
    )
    plain = calculate_fixed_income_analytics(_bond(clean_price=Decimal("100")))
    assert "call_redemption_includes_accrued_interest" in called.assumptions
    assert "call_redemption_includes_accrued_interest" not in plain.assumptions


# ---------------------------------------------------------------- T-J02


def _zero_with_curve(**changes: object) -> FixedIncomeValuationInput:
    """10-year zero (3650 days, exactly 10.0 on ACT/365F) on a flat 5 % annual curve."""

    maturity = date(2026, 1, 1) + timedelta(days=3650)
    curve = DiscountCurveEvidence(
        "usd-flat", "zero", "USD", "decimal", "annual", "linear_zero",
        DayCountConvention.ACT_365F,
        (CurveNode(Decimal("1"), Decimal("0.05")), CurveNode(Decimal("11"), Decimal("0.05"))),
        "fixture", "v1", "a" * 64, NOW, NOW, NOW,
    )
    base = FixedIncomeValuationInput(
        instrument_id="ZERO-J02",
        terms_version_id=TERMS,
        currency="USD",
        face_value=Decimal("100"),
        settlement_date=date(2026, 1, 1),
        maturity_date=maturity,
        coupon_rate=Decimal("0"),
        coupon_frequency=0,
        day_count=DayCountConvention.THIRTY_360_US,
        cashflows=(ContractualCashFlow(maturity, Decimal("100"), "redemption", TERMS),),
        decision_time=NOW,
        yield_to_maturity=Decimal("0.05"),
        curve=curve,
    )
    return replace(base, **changes)


def test_j02_1_spread_term_is_a_full_reprice() -> None:
    record = calculate_fixed_income_risk(
        FixedIncomeRiskInput(
            _zero_with_curve(),
            "bond",
            Decimal("100"),
            (CurveShock("flat"),),
            spread_shock_bps=Decimal("1500"),
        )
    )
    row = record.scenarios[0]
    base_value = calculate_fixed_income_analytics(_zero_with_curve()).curve_model_value
    assert row.spread_pnl is not None and base_value is not None
    # (1.05 / 1.20)^10 - 1; the linear term was -1.428571.
    assert float(row.spread_pnl / base_value) == pytest.approx(-0.736924, abs=1e-6)
    assert record.components["spread"].method == "spread_full_reprice"


def test_j02_2_local_return_below_minus_one_is_not_reported() -> None:
    result = calculate_fixed_income_return_decomposition(
        FixedIncomeReturnInput(
            _zero_with_curve(),
            horizon_days=90,
            spread_shock_bps=Decimal("1500"),
            default_probability=Decimal("0.5"),
            recovery_rate=Decimal("0"),
            fx_return=Decimal("0"),
            cost_bps=Decimal("0"),
        )
    )
    assert result.net_total_return is None
    assert "components_outside_unlevered_domain" in result.reason_codes


def test_j02_3_roll_is_labelled_as_constant_yield_pull_to_par() -> None:
    valuation = _bond(yield_to_maturity=Decimal("0.06"))
    horizon_days = 200  # past the 2026-07-01 coupon
    result = calculate_fixed_income_return_decomposition(
        FixedIncomeReturnInput(valuation, horizon_days=horizon_days)
    )
    base = calculate_fixed_income_analytics(valuation)
    future = calculate_fixed_income_analytics(
        replace(
            valuation,
            settlement_date=valuation.settlement_date + timedelta(days=horizon_days),
            yield_to_maturity=base.yield_to_maturity,
        )
    )
    future_dirty = future.clean_price + future.accrued_interest
    expected = (Decimal("3.0") + future_dirty - base.dirty_price) / base.dirty_price
    assert float(result.coupon_carry + result.pull_to_par_roll_down) == pytest.approx(
        float(expected), rel=1e-12, abs=1e-12
    )
    assert "roll_is_constant_yield_pull_to_par" in result.assumptions
