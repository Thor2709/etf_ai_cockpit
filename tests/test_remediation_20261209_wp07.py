"""Remediation 2026-12-09, work package WP07: tasks T-D04, T-D06 and T-G07.

Test ids follow the spec: D03-1 .. D14-4 and G07-1 .. G07-3.
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import flet as ft
import numpy as np
import pandas as pd
import pytest

from etf_cockpit.app.pages import backtests
from etf_cockpit.backtest import benchmarks
from etf_cockpit.backtest.engine import ai_added_value_vs_baseline
from etf_cockpit.backtest.metrics import (
    _empty_tail_diagnostics,
    _observed_returns,
    performance_metrics,
    tail_event_diagnostics,
)


def _days(count: int, start: str = "2025-01-02") -> pd.DatetimeIndex:
    return pd.bdate_range(start, periods=count)


def _series(values, start: str = "2025-01-02") -> pd.Series:
    return pd.Series(list(values), index=_days(len(list(values)), start), dtype=float)


def _from_log_returns(log_returns, start: str = "2025-01-02") -> pd.Series:
    values = 100.0 * np.exp(np.concatenate([[0.0], np.cumsum(list(log_returns))]))
    return pd.Series(values, index=_days(len(values), start), dtype=float)


# ---------------------------------------------------------------------------
# T-D04: D-03 matched intervals
# ---------------------------------------------------------------------------


def test_D03_1_benchmark_missing_on_a_day_gives_no_information_ratio() -> None:
    portfolio = _series([100, 105, 110, 115, 120, 125])
    benchmark = portfolio.iloc[[0, 2, 4, 5]]
    assert performance_metrics(portfolio, benchmark=benchmark)["information_ratio"] is None


def test_D03_2_identical_or_absent_benchmark_gives_none() -> None:
    portfolio = _from_log_returns([0.02, 0.01, 0.01, 0.03, 0.01])
    assert performance_metrics(portfolio, benchmark=portfolio.copy())["information_ratio"] is None
    assert performance_metrics(portfolio)["information_ratio"] is None


def test_D03_3_information_ratio_on_matched_intervals() -> None:
    bench_log = [0.01, 0.02, -0.01, 0.03, 0.0]
    active = [0.01, -0.01, 0.02, 0.0, 0.01]
    portfolio = _from_log_returns([b + a for b, a in zip(bench_log, active, strict=True)])
    benchmark = _from_log_returns(bench_log)
    expected = 8.353718656060625
    assert performance_metrics(portfolio, benchmark=benchmark)["information_ratio"] == pytest.approx(expected, abs=1e-6)

    extra = pd.concat(
        [benchmark, pd.Series([50.0], index=[portfolio.index[3] - pd.Timedelta(hours=12)])]
    ).sort_index()
    assert performance_metrics(portfolio, benchmark=extra)["information_ratio"] == pytest.approx(expected, abs=1e-6)


# ---------------------------------------------------------------------------
# T-D04: D-04 calendar time, duplicates
# ---------------------------------------------------------------------------


def _growth_series() -> pd.Series:
    index = pd.bdate_range("2025-01-01", periods=253)
    return pd.Series([100.0 * 1.1 ** (k / 252) for k in range(253)], index=index)


def test_D04_1_sparse_daily_series_uses_calendar_time() -> None:
    full = _growth_series()
    result = performance_metrics(full)
    assert result["cagr"] == pytest.approx(0.1, abs=1e-6)
    assert result["annualisation_basis"] == "sessions_252"
    expected = 1.1 ** (365.25 / 352) - 1
    for step in (2, 3):
        sparse = performance_metrics(full.iloc[::step])
        assert sparse["cagr"] == pytest.approx(expected, abs=1e-6)
        assert sparse["annualisation_basis"] == "calendar_time"


def test_D04_2_complete_short_series_keeps_the_session_convention() -> None:
    index = pd.bdate_range("2025-01-01", periods=60)
    wobble = [1.0 + 0.002 * ((-1) ** k) for k in range(60)]
    series = pd.Series(100.0 * np.cumprod([1.001 * w for w in wobble]), index=index)
    assert performance_metrics(series)["annualisation_basis"] == "sessions_252"


def test_D04_3_duplicate_session_labels_are_unavailable_not_an_exception() -> None:
    index = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-03", "2025-01-06"])
    series = pd.Series([100.0, 120.0, 90.0, 100.0], index=index)
    result = performance_metrics(series)
    for key in ("cagr", "volatility", "sharpe", "sortino", "calmar", "information_ratio", "max_drawdown"):
        assert result[key] is None, key
    assert result["unavailable_reason"] == "duplicate_session_labels"
    assert tail_event_diagnostics(series) == _empty_tail_diagnostics()


def test_D13_3_sharpe_is_mean_log_return_over_volatility_with_zero_target() -> None:
    series = _from_log_returns([0.01, -0.01, 0.02, 0.0, 0.01])
    returns = np.array([0.01, -0.01, 0.02, 0.0, 0.01])
    expected = returns.mean() * 252 / (returns.std(ddof=1) * math.sqrt(252))
    assert expected == pytest.approx(8.353719, abs=1e-6)
    assert performance_metrics(series)["sharpe"] == pytest.approx(expected, abs=1e-6)


# ---------------------------------------------------------------------------
# T-D04: D-14 ruin
# ---------------------------------------------------------------------------


def test_D14_1_a_fall_to_zero_is_a_minus_one_return() -> None:
    values = _series([100, 0])
    assert _observed_returns(values).iloc[1] == -1.0
    assert tail_event_diagnostics(values)["worst_1d_return"] == -1.0


def test_D14_2_ruin_after_a_fall_is_the_worst_day() -> None:
    diagnostics = tail_event_diagnostics(_series([100, 110, 99, 0]))
    assert diagnostics["worst_1d_return"] == -1.0
    assert diagnostics["largest_negative_period_return"] == -1.0


def test_D14_3_a_value_after_zero_has_no_return() -> None:
    returns = _observed_returns(_series([100, 0, 50])).dropna()
    assert list(returns) == [-1.0]


# ---------------------------------------------------------------------------
# T-D04: G-07 unavailable values
# ---------------------------------------------------------------------------

_SIX = ("cagr", "volatility", "sharpe", "sortino", "calmar", "information_ratio")


def test_G07_1_unavailable_metrics_are_none_with_a_reason() -> None:
    two = performance_metrics(_series([100, 101]))
    assert all(two[key] is None for key in _SIX)
    assert two["max_drawdown"] == 0.0
    assert two["unavailable_reason"] == "fewer_than_three_valid_observations"
    assert two["ratio_unavailable_reasons"] == ""

    fall = performance_metrics(_series([100, 90]))
    assert fall["max_drawdown"] == pytest.approx(-0.10, rel=1e-12, abs=1e-12)
    assert fall["calmar"] is None

    assert performance_metrics(_series([100]))["max_drawdown"] is None

    gapped = performance_metrics(_series([100, np.nan, 101, np.nan, 102]))
    assert all(gapped[key] is None for key in _SIX)
    assert gapped["unavailable_reason"] == "fewer_than_two_adjacent_returns"
    assert gapped["max_drawdown"] == 0.0

    assert ai_added_value_vs_baseline(None, -0.5) is False


def test_G07_2_zero_denominators_are_none_with_names() -> None:
    result = performance_metrics(_series([100, 101, 102.01, 103.0301]))
    assert result["sharpe"] is None and result["sortino"] is None and result["calmar"] is None
    assert result["ratio_unavailable_reasons"] == "calmar:no_drawdown;sharpe:zero_volatility;sortino:no_downside"
    assert result["cagr"] is not None and math.isfinite(result["cagr"])
    assert result["unavailable_reason"] is None


def test_G07_available_path_has_the_new_keys() -> None:
    result = performance_metrics(_from_log_returns([0.01, -0.02, 0.015, -0.005, 0.01, 0.002]))
    assert result["unavailable_reason"] is None
    assert result["ratio_unavailable_reasons"] == ""
    assert result["annualisation_basis"] == "sessions_252"


# ---------------------------------------------------------------------------
# T-D06: benchmark helpers
# ---------------------------------------------------------------------------


def _config(**targets: float) -> SimpleNamespace:
    positions = {key: SimpleNamespace(target_weight=value) for key, value in targets.items()}
    return SimpleNamespace(targets=SimpleNamespace(positions=positions))


def test_D06_1_duplicate_ids_are_refused() -> None:
    scores = pd.Series([0.9, 0.8, 0.7], index=["A", "A", "B"])
    with pytest.raises(ValueError):
        benchmarks.long_only_top_n_weights(scores, 1)


def test_D06_2_bad_targets_are_refused() -> None:
    with pytest.raises(ValueError):
        benchmarks.target_weights(_config(A=1.2, B=-0.2), ["A", "B"])
    with pytest.raises(ValueError):
        benchmarks.target_weights(_config(A=float("inf")), ["A", "B"])
    weights = benchmarks.target_weights(_config(A=1.0), ["B", "C"])
    assert list(weights) == [0.5, 0.5]


def test_D06_3_empty_columns_are_refused() -> None:
    with pytest.raises(ValueError):
        benchmarks.equal_weights([])
    with pytest.raises(ValueError):
        benchmarks.target_weights(_config(A=1.0), [])


def test_D06_4_long_only_weights_must_not_sum_above_one() -> None:
    with pytest.raises(ValueError):
        benchmarks.assert_long_only(pd.Series([1.0, 1.0, 0.0]))
    benchmarks.assert_long_only(pd.Series([0.3, 0.3]))


def _summary(payload: dict[str, object]) -> dict[str, object]:
    return benchmarks.investable_comparator_summary(
        {"quality_only": payload},
        initial_value_eur=10_000.0,
        vwce=None,
        universe=["A"],
        start="2025-01-02",
        end="2025-06-30",
        cost_regime="test",
        cost_model_id="test",
    )


def test_D07_1_payload_cannot_overwrite_reserved_keys() -> None:
    with pytest.raises(ValueError):
        _summary({"strategy": "B", "final_value_eur": 1.0})
    normal = {"final_value_eur": 10_500.0, "cost_eur": 12.0, "turnover": 0.4}
    entry = _summary(normal)["baselines"]["QV"]
    assert entry == {"strategy": "quality_only", "status": "available", **normal}


def test_D09_1_cash_is_labelled_nominal() -> None:
    summary = _summary({"final_value_eur": 1.0})
    assert summary["cash_basis"] == "nominal_eur_no_interest"
    assert summary["cash"] == 10_000.0


def test_D14_4_long_only_return_below_minus_one_is_impossible() -> None:
    unavailable = benchmarks.investable_comparison(-1.5)
    assert unavailable["status"] == "unavailable"
    assert unavailable["short_leg_included"] is False
    comparison = benchmarks.investable_comparison(-1.0, benchmark_return=-0.1)
    assert comparison["excess_vs_benchmark"] == pytest.approx(-0.9, rel=1e-12, abs=1e-12)
    assert benchmarks.investable_comparison(0.1, benchmark_return=-1.5)["excess_vs_benchmark"] is None


# ---------------------------------------------------------------------------
# T-G07: page reads NaN as unavailable
# ---------------------------------------------------------------------------


def test_G07_3_nan_metrics_are_not_plotted_and_the_insight_is_unavailable(tmp_path, monkeypatch) -> None:
    written = pd.DataFrame(
        [
            {"strategy_name": "signal_strategy", "cagr": None, "max_drawdown": None, "sharpe": None},
            {"strategy_name": "equal_weight", "cagr": 0.05, "max_drawdown": -0.1, "sharpe": 0.8},
        ]
    )
    path = tmp_path / "backtest_results.csv"
    written.to_csv(path, index=False)
    results = pd.read_csv(path)
    assert math.isnan(results.loc[0, "cagr"])

    captured: dict[str, object] = {}

    def fake_scatter(points, **kwargs):
        captured["points"] = list(points)
        captured["insight"] = kwargs.get("insight")
        return ft.Container()

    tables: list[list[dict]] = []
    real_table = backtests.DataTable

    def spy_table(columns, rows, *args, **kwargs):
        tables.append(list(rows))
        return real_table(columns, rows, *args, **kwargs)

    monkeypatch.setattr(backtests.ck, "scatter_bubble", fake_scatter)
    monkeypatch.setattr(backtests, "DataTable", spy_table)
    report = SimpleNamespace(
        results=results,
        quality_label="medium",
        ai_added_value=None,
        equity_curves=pd.DataFrame(),
        operational_evidence=pd.DataFrame(),
        trade_log=pd.DataFrame(),
    )
    page = SimpleNamespace(update=lambda: None)
    backtests.backtests_page(page, SimpleNamespace(snapshot=SimpleNamespace(backtest=report, config=None)))

    points = captured["points"]
    assert len(points) == 1
    assert math.isfinite(points[0].x) and math.isfinite(points[0].y)
    assert str(captured["insight"]).startswith("Unavailable:")
    cells = [row["cagr"] for rows in tables for row in rows if isinstance(row.get("cagr"), ft.Text)]
    assert [cell.value for cell in cells] == ["Unavailable"]
