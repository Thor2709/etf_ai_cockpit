"""Audit 2026-12-06 WP02: ordinary-share valuation inputs (one test per record)."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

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
