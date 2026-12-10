"""WP16 (fixed income): T-J01 yield to call.

Spec: audit/2026-12-09/REMEDIATION_SPEC.md section 16, J-01.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from etf_cockpit.analysis.fixed_income_analytics import (
    CallRedemption,
    ContractualCashFlow,
    FixedIncomeValuationInput,
    calculate_fixed_income_analytics,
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

