"""Readiness-gate fixes of 2026-12-16 (research: GATE-90-RESEARCH-20261216)."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

import etf_cockpit.application.feature_service as feature_service
from etf_cockpit.core.config import load_config

AS_OF = date(2026, 12, 11)
WINDOW = {"start_date": "2025-12-11", "end_date": "2026-12-11", "decision_time": "2026-12-11T23:59:59+00:00"}


# --- fix 1 (T-A01): rolling features get warm-up history before the declared window -----------------------------------


def _thin_etf() -> pd.DataFrame:
    """600 sessions; a peak of 200 before the window start, then 150 inside it (fewer than 200 rows in the window)."""

    dates = pd.bdate_range(end="2026-12-11", periods=600)
    closes = np.where(dates < pd.Timestamp("2025-12-11"), np.linspace(100.0, 200.0, len(dates)), 150.0)
    inside = dates >= pd.Timestamp("2025-12-11")
    closes[inside] = np.linspace(140.0, 160.0, int(inside.sum()))
    keep = ~inside | (np.arange(len(dates)) % 2 == 0)  # thin trading: every other session inside the window
    return pd.DataFrame({
        "date": dates[keep], "etf_id": "VWCE", "adjusted_close": closes[keep], "close": closes[keep],
        "volume": 1000.0, "currency": "EUR", "source": "yfinance",
    })


def test_fix1_thin_etf_gets_200_session_trend_from_warm_up_rows(monkeypatch) -> None:
    prices = _thin_etf()
    monkeypatch.setattr(feature_service, "_calculation_window", lambda *_: dict(WINDOW))
    service = feature_service.FeatureService(load_config(), fx_rates=pd.DataFrame())
    features = service.compute_features(AS_OF, prices, publish=False)

    assert pd.to_datetime(features["date"]).min() >= pd.Timestamp(WINDOW["start_date"])  # warm-up rows are not output
    latest = features.loc[pd.to_datetime(features["date"]).idxmax()]
    closes = prices["adjusted_close"].to_numpy()
    assert latest["sma_200"] == pytest.approx(closes[-200:].mean())
    assert latest["trend_200"] == 1.0 and np.isfinite(latest["momentum_180d"])
    # path-dependent features keep the declared window: the running peak is 160 (inside), not 200 (warm-up)
    assert latest["drawdown_current"] == pytest.approx(0.0)
    inside = prices[pd.to_datetime(prices["date"]) >= pd.Timestamp(WINDOW["start_date"])]
    first = features.loc[pd.to_datetime(features["date"]).idxmin()]
    assert first["drawdown_current"] == pytest.approx(0.0) and np.isnan(first["ewma_vol_ann"])
    assert len(features) == len(inside)
    # the feature cache is bound to the warm-up rows, so the signal service's check matches it
    warm = feature_service._feature_window(WINDOW)
    assert features.attrs["price_binding"] == feature_service._price_snapshot_binding(prices, calculation_window=warm)


# --- fix 2 (T-J08c): the earnings window accepts net income to common -------------------------------------------------


def test_fix2_filer_with_only_income_to_common_gets_earnings_yield_and_pe() -> None:
    from tests.test_stock_evidence import _evidence, _period

    periods = []
    for year in (2022, 2023, 2024, 2025):
        period = _period(year)
        values = dict(period.values)
        values["net_income_common"] = values.pop("net_income_parent")  # e.g. only NetIncomeLossAvailableToCommonStockholdersBasic
        periods.append(type(period)(period.period_end, period.period_type, period.known_at, period.currency, period.source,
                                    values, field_sources=period.field_sources))
    ev = _evidence(periods)
    common = 100.0 * 1.1**3
    assert ev.metrics["earnings_yield"].value == pytest.approx(common / 500.0)
    assert ev.metrics["pe"].value == pytest.approx(500.0 / common)
    # a period with neither figure still has no earnings window
    periods[-1] = type(periods[-1])(periods[-1].period_end, "FY", periods[-1].known_at, "EUR", "sec_edgar",
                                    {k: v for k, v in periods[-1].values.items() if k != "net_income_common"},
                                    field_sources=periods[-1].field_sources)
    assert _evidence(periods).metrics["earnings_yield"].value is None


# --- fix 3 (T-A16d, OD-9): banks, insurers and lenders score on their configured metric sets ---------------------------

_VALUE_SET = ["earnings_yield", "ptbv", "pe_history_percentile", "pe_vs_peers_discount", "dividend_yield"]


@pytest.mark.parametrize("industry, quality", [
    ("Banks - Regional", ["roe", "rote", "credit_cost", "nii_to_assets"]),
    ("Insurance - Life", ["roe", "rote", "combined_ratio", "revenue_cagr"]),
    ("Credit Services", ["roe", "rote", "revenue_cagr", "credit_cost"]),
])
def test_fix3_shipped_sets_route_banks_insurers_and_lenders(industry: str, quality: list[str]) -> None:
    from etf_cockpit.analysis.stock_universe import FINANCIAL_SET_NOT_BUILT, financial_route_reason
    from tests.test_stock_metrics_20261123 import CONFIG, _build

    assert financial_route_reason("Financial Services", industry) is None
    assert financial_route_reason("Financial Services", industry, {}) == FINANCIAL_SET_NOT_BUILT  # no set: fails closed
    components = _build("Financial Services", industry, config=CONFIG).components
    assert [item.key for item in components["stock_value"].inputs] == _VALUE_SET
    assert [item.key for item in components["stock_quality"].inputs] == quality


def test_fix3_a_financial_industry_without_a_set_still_fails_closed() -> None:
    from etf_cockpit.analysis.stock_universe import FINANCIAL_SET_NOT_BUILT, financial_route_reason

    assert financial_route_reason("Financial Services", "Shell Companies") == FINANCIAL_SET_NOT_BUILT


# --- fix 4: filed weighted diluted shares when no usable cover-page count exists -----------------------------------------


def _without_cover_count(years):
    from tests.test_stock_evidence import _period

    periods = []
    for year in years:
        period = _period(year)
        values = {k: v for k, v in period.values.items() if k != "shares_outstanding"}
        values["shares_diluted"] = 10.0
        periods.append(type(period)(period.period_end, "FY", period.known_at, period.currency, period.source, values))
    return periods


def test_fix4_filer_without_cover_count_gets_market_cap_from_diluted_shares() -> None:
    from datetime import datetime, timezone

    from tests.test_stock_evidence import _evidence, _market

    checked = _market(shares_fallback=10.5, shares_fallback_known_at=datetime(2026, 10, 8, tzinfo=timezone.utc))
    ev = _evidence(_without_cover_count((2022, 2023, 2024, 2025)), checked)
    assert ev.metrics["market_cap"].value == pytest.approx(500.0)
    assert "diluted" in str(ev.metrics["market_cap"].source)
    # the latest diluted count was published more than 400 days before the decision: no market cap
    assert _evidence(_without_cover_count((2022, 2023, 2024)), checked).metrics["market_cap"].value is None
    # a one-class provider count far from the all-class diluted count: blocked without a provider market cap ...
    far = _market(shares_fallback=5.0, shares_fallback_known_at=datetime(2026, 10, 8, tzinfo=timezone.utc))
    assert _evidence(_without_cover_count((2022, 2023, 2024, 2025)), far).metrics["market_cap"].value is None
    # ... and checked against the provider market cap when one is known (multi-class filers)
    capped = _market(shares_fallback=5.0, shares_fallback_known_at=datetime(2026, 10, 8, tzinfo=timezone.utc), market_cap_provider=520.0)
    assert _evidence(_without_cover_count((2022, 2023, 2024, 2025)), capped).metrics["market_cap"].value == pytest.approx(500.0)
    wrong = _market(shares_fallback=5.0, shares_fallback_known_at=datetime(2026, 10, 8, tzinfo=timezone.utc), market_cap_provider=250.0)
    assert _evidence(_without_cover_count((2022, 2023, 2024, 2025)), wrong).metrics["market_cap"].value is None
