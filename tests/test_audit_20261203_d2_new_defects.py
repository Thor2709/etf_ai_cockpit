"""Stage D2 adversarial audit regressions for newly confirmed live defects N01-N05."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
import math
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.analysis.decision.rank_validation import (
    load_rank_validation_policy,
    rank_validation_metrics,
)
from etf_cockpit.application.ui_views import portfolio as portfolio_view
from etf_cockpit.data.fx_data import _parse_currency_pairs
from etf_cockpit.features.regime import _candidate_pct_above_sma200
from etf_cockpit.portfolio.attribution import _xirr as attribution_xirr
from etf_cockpit.portfolio.valuation import _xirr as valuation_xirr


# --- N01: regime._candidate_pct_above_sma200 duplicate-row double-counting ---


def test_n01_candidate_breadth_deduplicates_instruments_and_uses_latest_vintage() -> None:
    # 9 duplicate True rows for AAA + 1 False row for BBB -> breadth must be 0.5, not 0.9.
    rows = [
        {
            "instrument_id": "AAA",
            "sma200_signal": True,
            "effective_at": "2026-01-05",
            "known_at": "2026-01-05T18:00:00Z",
            "source_id": "local",
        }
        for _ in range(9)
    ] + [
        {
            "instrument_id": "BBB",
            "sma200_signal": False,
            "effective_at": "2026-01-05",
            "known_at": "2026-01-05T18:00:00Z",
            "source_id": "local",
        }
    ]
    breadth = _candidate_pct_above_sma200(pd.DataFrame(rows), decision_time="2026-01-10")
    assert breadth == pytest.approx(0.5)

    # Newer vintage for AAA flips True -> False: AAA must count once as False, not both True and False.
    vintages = pd.DataFrame([
        {"etf_id": "AAA", "sma200_signal": True, "effective_at": "2026-01-02", "known_at": "2026-01-02T18:00:00Z", "source_id": "local"},
        {"etf_id": "AAA", "sma200_signal": False, "effective_at": "2026-01-05", "known_at": "2026-01-05T18:00:00Z", "source_id": "local"},
    ])
    assert _candidate_pct_above_sma200(vintages, decision_time="2026-01-10") == pytest.approx(0.0)


# --- N02: portfolio UI series_stats, window_return, and non-return insight ---


def test_n02_series_stats_rejects_negative_and_non_return_metrics_and_handles_ruin() -> None:
    # Negative series (-100 -> -200) must never claim +100% return.
    neg = portfolio_view.series_stats([-100.0, -200.0])
    assert neg.range_return is None and neg.max_drawdown is None and neg.volatility is None

    # Terminal ruin (100 -> 110 -> 0) must report -100% total return and drawdown, no bogus vol.
    ruin = portfolio_view.series_stats([100.0, 110.0, 0.0])
    assert ruin.range_return == pytest.approx(-1.0)
    assert ruin.max_drawdown == pytest.approx(-1.0)
    assert ruin.volatility is None

    # Non-index metric (portfolio_value / deposit-only cash) must not claim a ratio investment return.
    dep = portfolio_view.series_stats([10_000.0, 20_000.0], metric="portfolio_value")
    assert dep.range_return is None

    # window_return must reject negative adjusted closes instead of (-200/-100 - 1) = +1.0.
    prices = pd.DataFrame([
        {"etf_id": "BAD", "date": "2025-01-01", "adjusted_close": -100.0},
        {"etf_id": "BAD", "date": "2026-01-02", "adjusted_close": -200.0},
    ])
    assert portfolio_view.window_return(prices, "BAD", "1Y", date(2026, 1, 2)) is None


def test_n02_performance_insight_never_labels_deposits_or_drawdown_as_return() -> None:
    pts_deposit = (
        SimpleNamespace(period_end=date(2026, 1, 1), value=10_000.0),
        SimpleNamespace(period_end=date(2026, 2, 1), value=20_000.0),
    )
    deposit_series = SimpleNamespace(
        metric="portfolio_value", status="available", currency="EUR", unit="currency", reason="", points=pts_deposit
    )
    msg_dep = portfolio_view.performance_insight(deposit_series, None, "1M")
    assert "+100.0%" not in msg_dep
    assert "not an investment return" in msg_dep.lower() or "portfolio value" in msg_dep.lower()

    pts_dd = (
        SimpleNamespace(period_end=date(2026, 1, 1), value=-0.02),
        SimpleNamespace(period_end=date(2026, 2, 1), value=-0.10),
    )
    dd_series = SimpleNamespace(
        metric="drawdown", status="available", currency="EUR", unit="percent", reason="", points=pts_dd
    )
    msg_dd = portfolio_view.performance_insight(dd_series, None, "1M")
    assert "+400.0%" not in msg_dd

    pts_twr = (
        SimpleNamespace(period_end=date(2026, 1, 1), value=100.0),
        SimpleNamespace(period_end=date(2026, 2, 1), value=110.0),
    )
    twr_series = SimpleNamespace(
        metric="twr_index", status="available", currency="EUR", unit="index", reason="", points=pts_twr
    )
    msg_twr = portfolio_view.performance_insight(twr_series, None, "1M")
    assert "+10.0%" in msg_twr


# --- N03: rank_validation Newey-West HAC t-stat for overlapping horizons -----


def test_n03_rank_validation_t_stat_uses_hac_for_overlapping_decision_dates() -> None:
    policy = replace(
        load_rank_validation_policy(),
        holding_period_sessions=21,
        minimum_universe_support=2,
        top_n=1,
        bottom_n=1,
        minimum_decision_dates=2,
        subperiod_count=2,
        minimum_stable_subperiods=1,
        minimum_group_support=1,
    )
    # Construct 80 consecutive daily decision dates where a 21-day overlapping moving average of
    # small noisy daily shocks yields a high naive IID t-stat (~4+) but a modest HAC t-stat (< 2.5).
    rng = np.random.default_rng(42)
    daily_shock = rng.normal(0.0004, 0.003, 120)
    # Rolling 21-day sum has strong positive autocorrelation (MA(20)) matching 21-session overlap.
    overlap_spread = np.convolve(daily_shock, np.ones(21), mode="valid")[:80]
    naive_t = float(overlap_spread.mean() / (overlap_spread.std(ddof=1) / math.sqrt(len(overlap_spread))))
    assert naive_t > 3.0, f"fixture must have inflated naive IID t > 3.0, got {naive_t}"

    dates = pd.bdate_range("2025-01-02", periods=len(overlap_spread))
    rows = []
    for dt, spread in zip(dates, overlap_spread):
        ts = dt.strftime("%Y-%m-%dT23:59:59Z")
        rows.append({
            "ranker": "QV", "decision_time": ts, "instrument_id": "A",
            "score": 1.0, "net_return": float(spread),
            "benchmark_net_return": 0.0, "cash_net_return": 0.0, "round_trip_cost_bps": 10.0,
        })
        rows.append({
            "ranker": "QV", "decision_time": ts, "instrument_id": "B",
            "score": 0.0, "net_return": 0.0,
            "benchmark_net_return": 0.0, "cash_net_return": 0.0, "round_trip_cost_bps": 10.0,
        })
    metrics = rank_validation_metrics(pd.DataFrame(rows), "QV", policy=policy)
    hac_t = metrics["top_minus_bottom_t"]
    assert hac_t is not None and math.isfinite(hac_t)
    # Independent textbook Newey-West (1987) Bartlett-kernel oracle at lag = 20.
    n = len(overlap_spread)
    xc = overlap_spread - overlap_spread.mean()
    lrv = float(np.dot(xc, xc) / n)
    L = 20
    for lag in range(1, L + 1):
        w = 1.0 - lag / (L + 1)
        lrv += 2.0 * w * float(np.dot(xc[lag:], xc[:-lag]) / n)
    expected_hac_t = float(overlap_spread.mean() / math.sqrt((lrv * (n / (n - 1))) / n))
    assert metrics["t_stat_method"] == "newey_west_hac"
    assert metrics["t_stat_hac_lag"] == 20
    assert hac_t == pytest.approx(expected_hac_t, rel=1e-9)
    # Naive IID t (9.40) falsely cleared policy.significance_t (3.0); HAC t (2.75) blocks false promotion.
    assert hac_t < policy.significance_t
    assert hac_t < naive_t * 0.5

    # Non-overlapping control (dates spaced 35 calendar days apart > 21 sessions): lag = 0, exact classical t.
    non_overlap_dates = [pd.Timestamp("2020-01-01", tz="UTC") + pd.Timedelta(days=35 * i) for i in range(10)]
    vals = [0.01, 0.02, -0.005, 0.015, 0.025, 0.01, 0.03, 0.005, 0.02, 0.012]
    no_rows = []
    for dt, sp in zip(non_overlap_dates, vals):
        ts = dt.strftime("%Y-%m-%dT23:59:59Z")
        no_rows.append({"ranker": "QV", "decision_time": ts, "instrument_id": "A", "score": 1.0, "net_return": sp, "benchmark_net_return": 0.0, "cash_net_return": 0.0, "round_trip_cost_bps": 10.0})
        no_rows.append({"ranker": "QV", "decision_time": ts, "instrument_id": "B", "score": 0.0, "net_return": 0.0, "benchmark_net_return": 0.0, "cash_net_return": 0.0, "round_trip_cost_bps": 10.0})
    no_metrics = rank_validation_metrics(pd.DataFrame(no_rows), "QV", policy=policy)
    arr = np.asarray(vals, dtype=float)
    assert no_metrics["t_stat_hac_lag"] == 0
    assert no_metrics["top_minus_bottom_t"] == pytest.approx(float(arr.mean() / (arr.std(ddof=1) / math.sqrt(len(arr)))), rel=1e-9)


# --- N04: fx_data._parse_currency_pairs rejects minor-unit currencies --------


def test_n04_fx_parse_currency_pairs_rejects_minor_unit_gbp_pence() -> None:
    for frame in (
        pd.DataFrame([{"pair": "GBp/EUR", "rate": 0.012}]),
        pd.DataFrame([{"pair": "GBX/EUR", "rate": 0.012}]),
        pd.DataFrame([{"base_currency": "GBp", "quote_currency": "EUR", "rate": 0.012}]),
        pd.DataFrame([{"base_currency": "EUR", "quote_currency": "ZAc", "rate": 2000.0}]),
    ):
        parsed = _parse_currency_pairs(frame)
        assert parsed.errors, f"minor-unit currency must be rejected, got no errors for {frame.to_dict('records')}"

    ok = _parse_currency_pairs(pd.DataFrame([{"pair": "GBP/EUR", "rate": 1.18}]))
    assert not ok.errors
    assert ok.base_currency.iloc[0] == "GBP" and ok.quote_currency.iloc[0] == "EUR"


# --- N05: XIRR canonical ACT/365F, overflow safety, and multi-root rejection -


def test_n05_xirr_canonical_act365_parity_and_multi_root_rejection() -> None:
    # Known exact root: -1000 on 2020-01-01, +1100 on 2020-12-31 (365 days) -> exact 10.0% ACT/365F.
    t0 = pd.Timestamp("2020-01-01", tz="UTC")
    t1 = t0 + pd.Timedelta(days=365)
    v_rate = valuation_xirr([(t0, -1000.0), (t1, 1100.0)], 365)
    a_rate = attribution_xirr([(t0, -1000.0), (t1, 1100.0)])
    assert v_rate == pytest.approx(0.10, abs=1e-9)
    assert a_rate == pytest.approx(0.10, abs=1e-9)
    assert abs(v_rate - a_rate) < 1e-9

    # 10-year (3650 days) known root: -1000 -> +1000 * (1.08 ** 10) -> exact 8.0%, no overflow!
    t10 = t0 + pd.Timedelta(days=3650)
    v10 = valuation_xirr([(t0, -1000.0), (t10, 1000.0 * (1.08 ** 10))], 3650)
    a10 = attribution_xirr([(t0, -1000.0), (t10, 1000.0 * (1.08 ** 10))])
    assert v10 == pytest.approx(0.08, abs=1e-8)
    assert a10 == pytest.approx(0.08, abs=1e-8)

    # Ambiguous multi-root sequence: -100, +350, -400, +150 at 0, 1, 2, 3 years has roots at
    # r=0% (exact: -100+350-400+150=0) AND r=50% (-100 + 350/1.5 - 400/2.25 + 150/3.375 = 0)
    # AND r=100% (-100 + 350/2 - 400/4 + 150/8 = -6.25 -> crosses between 0, 0.5, etc. — let's use exact roots 0%, 50%, 100%:
    # (x - 1)(x - 1.5)(x - 2) = x^3 - 4.5x^2 + 6.5x - 3 -> cashflows [-1, +4.5, -6.5, +3] at t=0,1,2,3!
    # Wait: x = 1/(1+r), so roots in x at 1/1.1, 1/1.25, 1/1.5 give positive rates r = 10%, 25%, 50%!
    x1, x2, x3 = 1.0 / 1.10, 1.0 / 1.25, 1.0 / 1.50
    c0 = 1.0
    c1 = -(x1 + x2 + x3)
    c2 = x1 * x2 + x2 * x3 + x1 * x3
    c3 = -(x1 * x2 * x3)
    # Polynomial c3*x^3 + c2*x^2 + c1*x + c0 has 3 exact positive roots r = 10%, 25%, 50%!
    multi = [
        (t0, c0 * 1000.0),
        (t0 + pd.Timedelta(days=365), c1 * 1000.0),
        (t0 + pd.Timedelta(days=730), c2 * 1000.0),
        (t0 + pd.Timedelta(days=1095), c3 * 1000.0),
    ]
    assert valuation_xirr(multi, 1095) is None
    assert attribution_xirr(multi) is None

    # Positive control: 3 sign changes with a SINGLE unique positive root sitting right on grid point r = 0.10.
    # f(r) = -100 + 50/(1.1) - 10/(1.1^2) + c3/(1.1^3) = 0 -> c3 = (100 - 50/1.1 + 10/1.21) * 1.331 = 83.6
    c3_exact = (100.0 - 50.0 / 1.1 + 10.0 / 1.21) * 1.331
    unique_on_grid = [
        (t0, -100.0),
        (t0 + pd.Timedelta(days=365), 50.0),
        (t0 + pd.Timedelta(days=730), -10.0),
        (t0 + pd.Timedelta(days=1095), c3_exact),
    ]
    assert valuation_xirr(unique_on_grid, 1095) == pytest.approx(0.10, abs=1e-9)
    assert attribution_xirr(unique_on_grid) == pytest.approx(0.10, abs=1e-9)


# --- N06: CSV formula injection neutralization in export_table ---------------


def test_n06_csv_export_neutralizes_formula_injection_and_preserves_numbers(tmp_path) -> None:
    from etf_cockpit.data.export_tables import export_table

    dest = tmp_path / "safe.csv"
    df = pd.DataFrame([
        {
            "ticker": "=CMD|' /C calc'!A0",
            "note": "+SUM(A1:A2)",
            "link": '@HYPERLINK("http://evil")',
            "expr": "-2+3",
            "tab_formula": "\t=1+1",
            "negative_num": -12.34,
            "signed_pct_str": "-5.2%",
            "normal": "VWCE",
        }
    ])
    res = export_table("sec_test", df, dest)
    assert res.ok
    loaded = pd.read_csv(dest)
    for col in ("ticker", "note", "link", "expr", "tab_formula"):
        val = str(loaded[col].iloc[0])
        assert val.startswith("'"), f"{col} must be neutralized with leading quote, got {val!r}"
    assert loaded["negative_num"].iloc[0] == pytest.approx(-12.34)
    assert loaded["signed_pct_str"].iloc[0] == "-5.2%"
    assert loaded["normal"].iloc[0] == "VWCE"
