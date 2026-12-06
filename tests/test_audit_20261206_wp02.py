"""Audit 2026-12-06 WP02: ordinary-share valuation inputs (one test per record)."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import pytest

from etf_cockpit.analysis import stock_metrics as sm
from etf_cockpit.analysis import stock_universe as su
from etf_cockpit.data import stock_fundamentals as store
from etf_cockpit.data.stock_fundamentals import load_stock_config

UTC = timezone.utc
DECISION = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)
CONFIG = load_stock_config()
NO_FX = pd.DataFrame(columns=store.FX_COLUMNS)


def _daily(start: str, end: str, close: float | list[float] = 50.0) -> pd.DataFrame:
    dates = pd.bdate_range(start, end)
    closes = close if isinstance(close, list) else [close] * len(dates)
    return pd.DataFrame({
        "etf_id": "T", "date": dates, "close": closes, "currency": "EUR",
        "dividends": 0.0, "stock_splits": 0.0, "actions_evidenced": True,
    })


def test_calc003_roe_rejects_boolean_income() -> None:
    assert sm.roe(True, 100.0, 100.0).status != sm.OK


def test_calc007_negative_dividend_is_not_a_yield() -> None:
    assert sm.dividend_yield(-2.0, 100.0).status != sm.OK


def test_calc008_implied_growth_is_finite_for_a_huge_pe() -> None:
    metric = sm.implied_growth_from_pe(1e308, 1e308, 2.0)  # (r*P/E - payout)/(P/E + payout) was inf/inf
    assert metric.status != sm.OK or (metric.value is not None and metric.value == metric.value)


def test_calc009_cagr_overflow_is_not_ok() -> None:
    metric = sm.cagr(1e-200, 1e200, 0.5, key="g", label="g")
    assert metric.status != sm.OK


def test_vq07_dividend_year_with_a_missing_quarter_is_incomplete() -> None:
    prices = _daily("2025-09-01", "2026-10-08")
    prices = prices[~prices["date"].between("2026-02-01", "2026-04-30")].reset_index(drop=True)
    market = su.market_inputs(prices, None, "EUR", DECISION, NO_FX, CONFIG)
    assert market.dividends_per_share_12m is None
    assert "incomplete_dividend_year" in str(market.dividend_reason)


def test_vq07_fully_observed_year_of_zero_dividends_is_a_verified_zero() -> None:
    market = su.market_inputs(_daily("2025-09-01", "2026-10-08"), None, "EUR", DECISION, NO_FX, CONFIG)
    assert market.dividends_per_share_12m == 0.0


def test_vq05_dated_provider_cap_is_moved_to_the_price_date() -> None:
    dates = pd.bdate_range("2026-06-01", "2026-10-08")
    prices = _daily("2026-06-01", "2026-10-08", [100.0] * (len(dates) - 1) + [150.0])
    snapshot = {"known_at": "2026-07-01T00:00:00Z", "market_cap_provider": 10e9, "shares_outstanding": 1e8, "quote_currency": "EUR"}
    market = su.market_inputs(prices, snapshot, "EUR", DECISION, NO_FX, CONFIG)
    assert abs(market.market_cap_provider - 15e9) < 1.0
    assert sm.price_shares_consistency(150.0, 1e8, market.market_cap_provider)[0] is True


def test_new56_steady_rd_amortisation_equals_capitalised_spend() -> None:
    from etf_cockpit.data import capital_efficiency as ce

    periods = [{"research_and_development": 100.0, "advertising_expense": 0.0, "operating_income": 50.0, "invested_capital": 500.0}] * 6
    assumptions = {"research_years": 3, "research_capitalisation_rate": 1.0, "advertising_years": 1, "advertising_capitalisation_rate": 0.0}
    latest = ce._adjusted_history(periods, 0.2, assumptions)[-1]
    assert latest["amortisation"] == 100.0


def test_new57_ratio_of_two_negatives_is_unavailable() -> None:
    from etf_cockpit.data import capital_efficiency as ce

    assert ce._divide(-10.0, -100.0) is None


def test_new61_sustainable_roe_needs_positive_owner_book() -> None:
    from etf_cockpit.analysis.sparebank.book_calcs import sustainable_roe

    assert sustainable_roe(-10.0, -100.0) is None


def test_new86_negative_multiples_get_no_peer_direction() -> None:
    from etf_cockpit.analysis.stock_text import peer_sentence

    assert peer_sentence("P/E", -5.0, -10.0, 4, 0.1) == ""


def test_new63_dilution_needs_share_counts_from_one_period() -> None:
    from dataclasses import replace

    from tests.test_innovation_sector_adapters import _build, _metric

    built = _build("software", (
        replace(_metric("basic_shares", "software", 100, unit="shares"), period="FY2024"),
        replace(_metric("diluted_shares", "software", 120, unit="shares"), period="FY2025"),
    ))
    assert next(row for row in built.metrics if row.metric == "dilution_rate").status == "unavailable"
    assert "dilution_reconciliation:period_mismatch" in built.limitations


def test_final01_preferred_claims_leave_ordinary_share_multiples() -> None:
    from tests.test_stock_evidence import _evidence, _period

    years = (2022, 2023, 2024, 2025)
    plain = _evidence([_period(y) for y in years]).metrics
    ni = 100.0 * 1.1**3
    preferred = _evidence([_period(y, preferred_equity=400.0, preferred_dividends=40.0) for y in years]).metrics
    assert preferred["pb"].value == pytest.approx(500.0 / (1200.0 - 400.0))
    assert preferred["ev"].value == pytest.approx(plain["ev"].value + 400.0)
    assert preferred["pe"].value == pytest.approx(500.0 / (ni - 40.0))
    unreported = _evidence([_period(y, preferred_equity=400.0) for y in years]).metrics
    assert unreported["pe"].value is None and "preferred_claim_unverified" in str(unreported["pe"].reason)


def test_final02_filed_shares_take_the_price_date_split_basis() -> None:
    from datetime import date

    from tests.test_stock_evidence import _evidence, _market, _period

    years = (2022, 2023, 2024, 2025)
    periods = [_period(y) for y in years]  # 10 shares filed at 2025-12-31
    split = _market(price=50.0, splits=((date(2026, 3, 2), 2.0),), splits_evidenced_from=date.min)
    assert _evidence(periods, market=split).metrics["market_cap"].value == pytest.approx(50.0 * 20)
    reverse = _market(price=50.0, splits=((date(2026, 3, 2), 0.1),), splits_evidenced_from=date.min)
    assert _evidence(periods, market=reverse).metrics["market_cap"].value == pytest.approx(50.0 * 1)
    unverified = _market(price=50.0, splits=(), splits_evidenced_from=date(2026, 6, 1))
    assert _evidence(periods, market=unverified).metrics["market_cap"].value is None


def test_final07_pure_split_is_not_dilution() -> None:
    from datetime import date

    from tests.test_stock_evidence import _evidence, _market, _period

    periods = [_period(2022), _period(2023), _period(2024, shares_outstanding=10.0), _period(2025, shares_outstanding=20.0)]
    split = _market(splits=((date(2025, 6, 2), 2.0),), splits_evidenced_from=date.min)
    assert _evidence(periods, market=split).metrics["dilution"].value == pytest.approx(0.0)
    issuance = [*periods[:3], _period(2025, shares_outstanding=22.0)]
    assert _evidence(issuance, market=split).metrics["dilution"].value == pytest.approx(0.1)


def test_vq08_reverse_dcf_needs_the_market_value_currency() -> None:
    from etf_cockpit.data.stock_research import valuation_analysis
    from tests.test_stock_research import _statements

    assumptions = {"forecast_years": 5, "discount_rate": 0.10, "terminal_growth": 0.02}
    frame = _statements().assign(currency="EUR", consolidation_scope="consolidated")
    unstated = valuation_analysis(frame, instrument_id="ACME", market_inputs={"market_cap": 300.0}, assumptions=assumptions)
    assert unstated["reverse_dcf"]["status"] == "unavailable"
    assert "currency is not stated" in unstated["reverse_dcf"]["reason"]
    stated = valuation_analysis(frame, instrument_id="ACME", market_inputs={"market_cap": 300.0, "reporting_currency": "EUR"}, assumptions=assumptions)
    assert "currency is not stated" not in str(stated["reverse_dcf"].get("reason"))
