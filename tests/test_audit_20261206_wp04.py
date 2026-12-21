"""Audit 2026-12-06 WP04: return windows, risk statistics and calibration (one test per record)."""

from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest


def test_new60_sub_year_tracking_difference_is_not_annualised(tmp_path) -> None:
    from etf_cockpit.analysis.fund_peers import calculate_fund_benchmark_metrics
    from tests.test_fund_peer_cohorts import START, _benchmark_series, _record

    end, middle = START + timedelta(days=30), START + timedelta(days=15)
    window = _record("FUND", "CLASS", Decimal("0.10"), start=START, end=end, benchmark_id="IDX")
    periods = (_record("FUND", "CLASS", Decimal("0.10"), start=START, end=middle, benchmark_id="IDX"),
               _record("FUND", "CLASS", Decimal("0.00"), start=middle, end=end, benchmark_id="IDX"))
    benchmark = _benchmark_series("IDX", START, end, {START: 100.0, middle: 100.0, end: 105.0}, coverage_directory=tmp_path / "c")
    result = calculate_fund_benchmark_metrics(window, benchmark, decision_time=datetime(2025, 1, 2, tzinfo=timezone.utc),
                                              mandate="index", periodic_fund_returns=periods, tracking_minimum_periods=2)
    assert abs(float(result.tracking_difference.value)) < 0.10


def test_calc062_mase_scale_ignores_prices_after_the_forecasts() -> None:
    from etf_cockpit.models.calibration import adjusted_log_return_target, evaluate_forecast_calibration

    rng = np.random.default_rng(7)
    dates = pd.bdate_range("2025-01-01", periods=120)
    closes = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.01, len(dates))))
    prices = pd.DataFrame({"etf_id": "A", "date": dates, "adjusted_close": closes})
    forecasts = pd.DataFrame({"model_name": "m", "etf_id": "A", "forecast_date": dates[60:80].strftime("%Y-%m-%d"),
                              "horizon_days": 5, "expected_return": 0.001, "status": "ok",
                              "target_id": adjusted_log_return_target(5).target_id})
    later = pd.DataFrame({"etf_id": "A", "date": pd.bdate_range(dates[-1] + pd.Timedelta(days=1), periods=200),
                          "adjusted_close": np.linspace(closes[-1], closes[-1] * 5, 200)})
    base = evaluate_forecast_calibration(forecasts, prices)["oos_mase"].iloc[0]
    extended = evaluate_forecast_calibration(forecasts, pd.concat([prices, later]))["oos_mase"].iloc[0]
    assert base is not None and abs(base - extended) < 1e-9


def test_new70_momentum_reads_the_full_lookbacks() -> None:
    from etf_cockpit.backtest.benchmarks import momentum_weights

    a = [100.0] * 181
    a[-181] = 50.0  # 180 sessions before the last close
    b = [100.0] * 180 + [101.0]
    weights = momentum_weights(pd.DataFrame({"A": a, "B": b}), ["A", "B"])
    assert weights["A"] > weights["B"]


def test_calc030_drawdown_duration_days_are_calendar_days() -> None:
    from etf_cockpit.backtest.metrics import tail_event_diagnostics

    index = pd.to_datetime(["2025-01-31", "2025-02-28", "2025-03-31", "2025-04-30", "2025-05-31"])
    result = tail_event_diagnostics(pd.Series([100.0, 90.0, 85.0, 80.0, 100.0], index=index))
    assert result["worst_drawdown_duration_days"] == 89
    assert result["worst_drawdown_duration_sessions"] == 4


def test_sup14_sequence_adjusted_close_is_never_a_price_only_total_return() -> None:
    from etf_cockpit.data.market_adjustments import apply_total_return_adjustments
    from tests.test_bug_dq2_corporate_actions import _action

    result = apply_total_return_adjustments(prices=(100.0, 100.0), actions=(_action("d", "cash_dividend", amount=5.0),))
    assert result.total_return == pytest.approx(0.05)
    adjusted = result.frame["adjusted_close"]
    assert adjusted.isna().all() or adjusted.iloc[-1] / adjusted.iloc[0] - 1.0 == pytest.approx(result.total_return)


def test_calc035_drawdown_is_undefined_for_non_positive_prices() -> None:
    from etf_cockpit.features.drawdown import drawdown

    assert drawdown(pd.Series([-10.0, -20.0])).isna().all()


def test_new85_twenty_day_return_needs_twenty_one_bars() -> None:
    from etf_cockpit.features.macro import _proxy_summary

    pivot = pd.DataFrame({"EQ": [100.0, 105.0]}, index=pd.to_datetime(["2026-01-02", "2026-01-05"]))
    summary = _proxy_summary("equity", pivot, pivot.pct_change(), {}, None)
    assert summary["period_return_20d"] is None


def test_calc063_crps_integrates_the_uneven_quantile_grid() -> None:
    from etf_cockpit.models.calibration import horizon_calibration_scores
    from etf_cockpit.models.distribution_store import QUANTILE_FIELDS, QUANTILE_LEVELS

    row = {"forecast_date": "2026-01-02", "horizon_days": 5, "actual": 0.5}
    row.update({field: level / 100.0 for field, level in zip(QUANTILE_FIELDS, QUANTILE_LEVELS)})  # U(0, 1) quantiles
    scores = horizon_calibration_scores(pd.DataFrame([row]), minimum_dates=1)
    assert scores["crps"].iloc[0] == pytest.approx(1.0 / 12.0, abs=1e-4)


def test_new82_student_t_critical_value() -> None:
    from etf_cockpit.portfolio.paper_bots_report import _t_value

    assert _t_value(2, 0.99) == pytest.approx(9.9248, abs=1e-3)


def test_new33_performance_series_uses_the_portfolio_calendar() -> None:
    from etf_cockpit.portfolio.performance_series import build_portfolio_performance_series
    from tests.test_portfolio_performance_series import _snapshots

    snapshots = _snapshots(pd.to_datetime(["2024-05-16", "2024-05-21"]), [100.0, 102.0])
    series = build_portfolio_performance_series(snapshots, metric="twr_return", aggregation="day", calendar="XOSL")
    last = series.points[-1]
    assert last.value == pytest.approx(0.02)


def test_new69_parameter_importance_is_between_group_variance() -> None:
    from etf_cockpit.validation.optimisation import _parameter_importance

    rows = [{"parameters": {"x": x, "y": y}, "score": float(x)} for x in (0, 1, 2) for y in (0, 1, 2)]
    importance = _parameter_importance(rows)
    assert importance["x"] > importance["y"]


def test_new20_pbo_splits_purge_and_embargo() -> None:
    from etf_cockpit.validation.protocol import _pbo_probability

    assert {"purge", "embargo"} <= set(inspect.signature(_pbo_probability).parameters)
    scores = {"a": np.arange(8, dtype=float), "b": np.arange(8, dtype=float)[::-1].copy()}
    assert _pbo_probability(scores, purge=0, embargo=0)[0] is not None
    # T-L02 (AUD-028.b): the function returns a third value, the split basis; the value and the reason are unchanged.
    probability, reason, basis = _pbo_probability(scores, purge=8, embargo=8)
    assert (probability, reason) == (None, "purge_embargo_leaves_no_training_dates")
    assert basis["splits_used"] == 0 and basis["splits_total"] == 70
