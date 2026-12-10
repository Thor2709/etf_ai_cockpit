"""Remediation 2026-12-09, work package WP07: tasks T-D04, T-D06, T-G07 (stage 2) and T-B06, T-B14, T-B17, T-D03 (stage 3).

Test ids follow the spec: D03-1 .. D14-4, G07-1 .. G07-3, B06-1 .. B06-7, B14-1 .. B14-3, B17-1/2, D03-5, D16-5, D17-6.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import flet as ft
import numpy as np
import pandas as pd
import pytest

import etf_cockpit.application.backtest_service as backtest_service
import etf_cockpit.application.reference_context as reference_context
import etf_cockpit.backtest.engine as engine
from etf_cockpit.analysis import stock_universe
from etf_cockpit.app.pages import backtests
from etf_cockpit.backtest import benchmarks
from etf_cockpit.backtest.engine import ai_added_value_vs_baseline
from etf_cockpit.core.config import load_config
from etf_cockpit.data.etf_structure import LocalStructuralEvidence
from etf_cockpit.data.fx_data import sample_fx_rates
from etf_cockpit.data.sample_data import generate_sample_prices
from etf_cockpit.features.feature_pipeline import _resolve_quote_currencies
from etf_cockpit.portfolio import benchmark_reference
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


_END = date(2026, 6, 26)


@pytest.fixture(scope="module")
def sample_panel():
    config = load_config()
    return config, generate_sample_prices(config, periods=340, end_date=_END)


@pytest.fixture(scope="module")
def _small_report(sample_panel):
    config, prices = sample_panel
    return engine.run_backtest(config, prices, rebalance_frequency_days=42)


# ---------------------------------------------------------------------------
# T-B06: rows known after the cut-off are not decision evidence
# ---------------------------------------------------------------------------

_WINDOW = {"start_date": "2025-01-01", "end_date": "2025-01-10"}


def _stamped(rows: list[tuple[str, str, float, str | None]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["date", "etf_id", "adjusted_close", "known_at"])


_LATE_ROW = ("2025-01-01", "A", 100.0, "2025-01-10T00:00:00Z")


def test_B06_1_clip_drops_a_row_known_after_the_cutoff() -> None:
    frame = _stamped([_LATE_ROW])
    early = benchmark_reference.clip_to_decision_window(frame, **_WINDOW, decision_time="2025-01-03T23:59:59Z")
    assert early.empty
    later = benchmark_reference.clip_to_decision_window(frame, **_WINDOW, decision_time="2025-01-10T00:00:00Z")
    assert len(later) == 1


def test_B06_2_prices_as_of_drops_a_row_known_after_the_session_end() -> None:
    frame = _stamped([_LATE_ROW, ("2025-01-02", "A", 101.0, "2025-01-02T21:00:00Z")])
    kept = backtest_service._prices_as_of(frame, date(2025, 1, 3))
    assert kept["date"].tolist() == ["2025-01-02"]


def _binding(frame: pd.DataFrame, decision_time: str = "2025-01-03T23:59:59Z"):
    window = {**_WINDOW, "decision_time": decision_time}
    return benchmark_reference.adjusted_price_snapshot_binding(frame, calculation_window=window)


def test_B06_3_rows_known_after_the_cutoff_change_neither_the_clip_nor_the_binding() -> None:
    base = _stamped([("2025-01-02", "A", 100.0, "2025-01-02T21:00:00Z"), ("2025-01-03", "A", 101.0, "2025-01-03T21:00:00Z")])
    extended = pd.concat(
        [base, _stamped([("2025-01-02", "B", 50.0, "2025-01-09T00:00:00Z"), ("2025-01-03", "A", 99.0, "2025-01-09T00:00:00Z")])],
        ignore_index=True,
    )
    window = {**_WINDOW, "decision_time": "2025-01-03T23:59:59Z"}
    pd.testing.assert_frame_equal(
        benchmark_reference.clip_to_decision_window(base, **window).reset_index(drop=True),
        benchmark_reference.clip_to_decision_window(extended, **window).reset_index(drop=True),
    )
    benchmark_reference._BINDING_CACHE.clear()
    binding_base = _binding(base)
    assert binding_base is not None
    assert _binding(extended) == binding_base


def test_B06_4_bindings_of_frames_that_differ_only_in_known_at_differ() -> None:
    rows = [("2025-01-02", "A", 100.0, "2025-01-02T21:00:00Z"), ("2025-01-03", "A", 101.0, "2025-01-03T21:00:00Z")]
    early = _stamped(rows)
    late = _stamped([rows[0], (*rows[1][:3], "2025-01-10T00:00:00Z")])
    assert early[["date", "etf_id", "adjusted_close"]].equals(late[["date", "etf_id", "adjusted_close"]])
    benchmark_reference._BINDING_CACHE.clear()
    first = _binding(early)
    second = _binding(late)
    assert first is not None and second is not None
    assert first["price_snapshot_checksum"] != second["price_snapshot_checksum"]


def test_B06_5_rows_without_known_at_stay_in_both_helpers() -> None:
    frame = _stamped([("2025-01-02", "A", 100.0, None), ("2025-01-03", "A", 101.0, "")])
    clipped = benchmark_reference.clip_to_decision_window(frame, **_WINDOW, decision_time="2025-01-03T23:59:59Z")
    assert len(clipped) == 2
    assert len(backtest_service._prices_as_of(frame, date(2025, 1, 3))) == 2


def test_B06_6_unavailable_reference_hands_the_runner_no_later_date(monkeypatch, tmp_path) -> None:
    config = load_config()
    prices = generate_sample_prices(config, periods=60, end_date=date(2026, 6, 26))
    seen: dict[str, pd.Timestamp] = {}

    def fake_regimes(_config, run_prices, **_kwargs):
        seen["last_session"] = pd.to_datetime(run_prices["date"]).max()
        raise engine.BacktestDataUnavailableError("stop after capturing the price window")

    as_of = pd.Timestamp(sorted(pd.to_datetime(prices["date"]).unique())[30]).date()
    monkeypatch.setattr(backtest_service, "BACKTESTS_DIR", tmp_path)
    monkeypatch.setattr(backtest_service, "load_prices", lambda **_kwargs: prices.copy())
    monkeypatch.setattr(backtest_service, "load_fundamental_evidence", pd.DataFrame)
    monkeypatch.setattr(
        backtest_service,
        "_load_local_structural_evidence",
        lambda: LocalStructuralEvidence(pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame()),
    )
    monkeypatch.setattr(backtest_service, "_open_backtest_calendar_identity_resolver", lambda: (None, None))
    monkeypatch.setattr(backtest_service, "run_backtest_cost_regimes", fake_regimes)
    service = backtest_service.BacktestService(config, universe_revision="b06")
    assert service.reference_context.resolution is None  # the reference is unavailable
    service.run_backtest(as_of_date=as_of)
    assert seen["last_session"].date() <= as_of


def test_B06_7_live_decision_time_and_an_explicit_universe_decision_time() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    assert stock_universe.live_decision_time((now - timedelta(days=4)).date(), now) == now
    stale = (now - timedelta(days=6)).date()
    assert stock_universe.live_decision_time(stale, now) == datetime(stale.year, stale.month, stale.day, 23, 59, 59, tzinfo=timezone.utc)
    assert "A replay passes its decision time explicitly" in (stock_universe.live_decision_time.__doc__ or "")
    stamp = datetime(2025, 3, 1, 9, 30, tzinfo=timezone.utc)
    result = stock_universe.build_universe_evidence([], pd.DataFrame(), stamp, config={"sources": {"chain": ["sec_edgar"]}})
    assert result.decision_time == stamp


def test_B06_8_report_metadata_states_the_price_vintage(_small_report) -> None:
    assert _small_report.metadata["price_vintage_basis"] == "latest_vintage_known_at_decision_cutoff"


# ---------------------------------------------------------------------------
# T-B14: no EUR default for an instrument without a currency
# ---------------------------------------------------------------------------

_ID = "KOG"


class _PivotCaptured(Exception):
    pass


def _capture_fx_pivot(monkeypatch) -> dict[str, pd.DataFrame]:
    real = engine._fx_rate_pivot
    captured: dict[str, pd.DataFrame] = {}

    def spy(*args, **kwargs):
        captured["pivot"] = real(*args, **kwargs)
        raise _PivotCaptured

    monkeypatch.setattr(engine, "_fx_rate_pivot", spy)
    return captured


def _run_to_fx_pivot(monkeypatch, config, panel, fx) -> pd.Series:
    captured = _capture_fx_pivot(monkeypatch)
    with pytest.raises(_PivotCaptured):
        engine.run_backtest(config, panel, rebalance_frequency_days=42, fx_rates=fx)
    return captured["pivot"][_ID]


def _config_with_currency(config, *, stated: str | None):
    changed = config.model_copy(deep=True)
    item = next(entry for entry in changed.universe.etfs if entry.id == _ID)
    if stated is None:
        item.currency = "EUR"  # the model default
        item.model_fields_set.discard("currency")
    else:
        item.currency = stated
        item.model_fields_set.add("currency")
    return changed


def test_B14_1_an_entry_without_a_currency_and_rows_without_one_is_unavailable_not_eur(sample_panel, monkeypatch) -> None:
    config, prices = sample_panel
    panel = prices.drop(columns="currency")
    unknown = _resolve_quote_currencies(panel, {})[1]
    assert "the quote currency is unknown" in unknown[_ID]
    column = _run_to_fx_pivot(monkeypatch, _config_with_currency(config, stated=None), panel, pd.DataFrame())
    assert column.isna().all()


def test_B14_2_an_entry_that_states_eur_is_rate_one(sample_panel, monkeypatch) -> None:
    config, prices = sample_panel
    column = _run_to_fx_pivot(
        monkeypatch, _config_with_currency(config, stated="EUR"), prices.drop(columns="currency"), pd.DataFrame()
    )
    assert (column == 1.0).all()


def test_B14_3_an_entry_without_a_currency_takes_the_quote_currency_of_its_rows(sample_panel, monkeypatch) -> None:
    config, prices = sample_panel
    panel = prices.copy()
    panel.loc[panel["etf_id"] == _ID, "currency"] = "USD"
    fx = sample_fx_rates(panel)
    column = _run_to_fx_pivot(monkeypatch, _config_with_currency(config, stated=None), panel, fx)
    usd = fx[fx["base_currency"] == "USD"]["rate"]
    assert column.notna().any()
    assert column.dropna().between(usd.min(), usd.max()).all()  # the USD/EUR rate, never 1.0


# ---------------------------------------------------------------------------
# T-B17: reference window on finite positive prices
# ---------------------------------------------------------------------------


def _reference_window_start(monkeypatch, first_close: float) -> str:
    dates = pd.bdate_range("2025-01-01", periods=6)
    rows = [
        {"date": day, "etf_id": etf_id, "adjusted_close": first_close if (day == dates[0] and etf_id == "A") else 100.0}
        for day in dates
        for etf_id in ("A", "B")
    ]
    seen: dict[str, str] = {}
    monkeypatch.setattr(
        reference_context, "resolve_canonical_reference", lambda *_args, **kwargs: seen.update(start=kwargs["start_date"])
    )
    declaration = SimpleNamespace(
        decision_time="2025-12-31T00:00:00+00:00", purpose="test", instrument_id="A", currency="EUR", reference_portfolio_ids=()
    )
    base = SimpleNamespace(registry=None, resolution=SimpleNamespace(declaration=declaration), instrument={"id": "A"})
    config = SimpleNamespace(universe=SimpleNamespace(enabled_ids=["A", "B"]))
    reference_context._backtest_calculation_context(config, base, pd.DataFrame(rows))
    return seen["start"]


@pytest.mark.parametrize("bad", [0.0, float("inf"), -5.0])
def test_B17_1_the_reference_window_starts_where_every_price_is_usable(monkeypatch, bad) -> None:
    assert _reference_window_start(monkeypatch, bad) == "2025-01-02"


def test_B17_2_valid_prices_keep_the_window(monkeypatch) -> None:
    assert _reference_window_start(monkeypatch, 100.0) == "2025-01-01"


# ---------------------------------------------------------------------------
# T-D03: alignment guard, cost-stress label, capacity pin
# ---------------------------------------------------------------------------


def test_D03_5_drift_to_execution_refuses_a_different_index_order() -> None:
    weights = pd.Series({"A": 0.8, "B": 0.2})
    with pytest.raises(ValueError, match="share one index order"):
        engine._drift_to_execution(weights, pd.Series({"B": 0.1, "A": 0.0}))
    drifted, portfolio_return = engine._drift_to_execution(weights, pd.Series({"A": 0.0, "B": 0.1}))
    assert portfolio_return == pytest.approx(0.02, abs=1e-12)
    assert drifted["A"] == pytest.approx(0.8 / 1.02, abs=1e-12)


def test_D16_5_a_blocked_sell_leaves_the_target_cash_as_a_binding_reserve() -> None:
    current = pd.Series({"A": 0.4, "B": 0.0})
    target = pd.Series({"A": 0.2, "B": 0.3})
    executed, _info = engine._apply_capacity_limits(
        current,
        target,
        notional_eur=10_000.0,
        volume_row=pd.Series({"A": 1e9, "B": 1e9}),
        price_row=pd.Series({"A": 1.0, "B": 1.0}),
        adv_by_instrument={"A": 1e12, "B": 1e12},
        participation=0.1,
        manual_quote_ids=set(),
        checked_ids={"B"},  # A is unverifiable: the sell does not fill
    )
    assert executed["A"] == pytest.approx(0.4, abs=1e-12)
    assert executed["B"] == pytest.approx(0.1, abs=1e-12)
    assert 1.0 - float(executed.sum()) == pytest.approx(0.5, abs=1e-12)


def test_D17_6_report_metadata_labels_the_cost_stress_method(_small_report) -> None:
    assert _small_report.metadata["cost_stress_method"] == "fixed_path_doubled_cost_approximation"
    assert "positions, fills and capacity are not recomputed" in (engine._doubled_cost_final_value.__doc__ or "")


# ---------------------------------------------------------------------------
# T-G02: input checksum binds FX, two config files and a result revision; content key for operational evidence
# ---------------------------------------------------------------------------

import hashlib
import inspect
import threading

from etf_cockpit.backtest.engine import BacktestReport


def _evidence_report(rows: list[dict]) -> BacktestReport:
    empty = pd.DataFrame()
    return BacktestReport(empty, empty, empty, empty, False, metadata={"operational_evidence_rows": rows})


def test_G02_1_a_change_inside_a_row_reaches_the_next_read() -> None:
    rows = [{"instrument_id": "A", "execution_delay_sessions": 1}]
    report = _evidence_report(rows)
    assert report.operational_evidence["execution_delay_sessions"].tolist() == [1]
    rows[0]["execution_delay_sessions"] = 5  # a nested change keeps the list object and its length
    assert report.operational_evidence["execution_delay_sessions"].tolist() == [5]
    rows.append({"instrument_id": "B", "execution_delay_sessions": 2})
    assert report.operational_evidence["instrument_id"].tolist() == ["A", "B"]
    rows[1] = {"instrument_id": "C", "execution_delay_sessions": 2}
    assert report.operational_evidence["instrument_id"].tolist() == ["A", "C"]
    rows[0], rows[1] = rows[1], rows[0]
    assert report.operational_evidence["instrument_id"].tolist() == ["C", "A"]


def test_G02_2_a_caller_changes_only_its_own_copy() -> None:
    report = _evidence_report([{"instrument_id": "A", "execution_delay_sessions": 1}])
    frame = report.operational_evidence
    frame.loc[0, "execution_delay_sessions"] = 9
    again = report.operational_evidence
    assert again.loc[0, "execution_delay_sessions"] == 1
    other = report.operational_evidence
    pd.testing.assert_frame_equal(again, other)
    assert again is not other


def test_G02_3_threads_read_one_value_or_the_other_and_the_last_read_follows() -> None:
    rows = [{"instrument_id": f"I{n}", "execution_delay_sessions": 1} for n in range(40)]
    report = _evidence_report(rows)
    seen: list[set] = []
    errors: list[BaseException] = []
    stop = threading.Event()

    def reader() -> None:
        try:
            while not stop.is_set():
                seen.append(set(report.operational_evidence["execution_delay_sessions"].tolist()))
        except BaseException as exc:  # noqa: BLE001 - the test reports it
            errors.append(exc)

    readers = [threading.Thread(target=reader) for _ in range(8)]
    for thread in readers:
        thread.start()
    for row in rows:
        row["execution_delay_sessions"] = 5
    stop.set()
    for thread in readers:
        thread.join()
    assert not errors
    assert all(values <= {1, 5} for values in seen)
    assert set(report.operational_evidence["execution_delay_sessions"].tolist()) == {5}


@pytest.fixture()
def _checksum_inputs(sample_panel, tmp_path, monkeypatch):
    config, prices = sample_panel
    ids = list(config.universe.enabled_ids)[:3]
    panel = prices[prices["etf_id"].isin(ids)].copy()
    fx = sample_fx_rates(panel)
    fx = fx if not fx.empty else pd.DataFrame(
        {"as_of_date": [date(2026, 6, 25)], "base_currency": ["USD"], "quote_currency": ["EUR"], "rate": [0.9], "source": ["s"], "ingested_at": ["2026-06-25T00:00:00Z"]}
    )
    default = tmp_path / "backtest_default.yaml"
    default.write_bytes(engine._BACKTEST_DEFAULT_PATH.read_bytes())
    policy = tmp_path / "score_engine_v3.yaml"
    policy.write_bytes(engine.FORMULA_PATH.read_bytes())
    monkeypatch.setattr(engine, "_BACKTEST_DEFAULT_PATH", default)
    monkeypatch.setattr(engine, "FORMULA_PATH", policy)
    return config, panel, fx, default, policy


def test_G02_4_the_checksum_binds_fx_two_files_and_the_revision(_checksum_inputs, monkeypatch) -> None:
    config, panel, fx, default, policy = _checksum_inputs

    def checksum(frame=fx) -> str:
        return engine.backtest_input_checksum(config, panel, None, fx_rates=frame)

    base = checksum()
    assert checksum() == base
    changed_rate = fx.copy()
    changed_rate.loc[changed_rate.index[0], "rate"] = float(changed_rate["rate"].iloc[0]) * 1.001
    assert checksum(changed_rate) != base
    changed_stamp = fx.copy()
    changed_stamp["ingested_at"] = changed_stamp["ingested_at"].astype(str)
    changed_stamp.loc[changed_stamp.index[0], "ingested_at"] = "2030-01-01T00:00:00+00:00"
    assert checksum(changed_stamp) != base
    default_bytes = default.read_bytes()
    default.write_bytes(default_bytes + b"#")
    assert checksum() != base
    default.write_bytes(default_bytes.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))  # CRLF copy of the same file
    assert checksum() == base
    default.write_bytes(default_bytes.replace(b"\r\n", b"\n"))  # LF copy
    assert checksum() == base
    policy_bytes = policy.read_bytes()
    policy.write_bytes(policy_bytes + b"#")
    assert checksum() != base
    policy.write_bytes(policy_bytes)
    assert checksum() == base
    monkeypatch.setattr(engine, "BACKTEST_INPUT_CHECKSUM_REVISION", engine.BACKTEST_INPUT_CHECKSUM_REVISION + 1)
    assert checksum() != base


def _cache_service(tmp_path, monkeypatch, prices: pd.DataFrame):
    from etf_cockpit.application import (
        data_service,
        derived_cache,
        economics_inputs,
        feature_service,
        forecast_service,
        signal_service,
        structural_evidence,
    )
    config = load_config()
    identity_path = tmp_path / "absent-identity-root" / "data" / "clean" / "instrument_identity.parquet"
    monkeypatch.setattr(backtest_service, "IDENTITY_PATH", identity_path)
    monkeypatch.setattr(economics_inputs, "IDENTITY_PATH", identity_path)
    monkeypatch.setattr(backtest_service, "BACKTESTS_DIR", tmp_path)
    for module in (signal_service, data_service, backtest_service, feature_service, forecast_service):
        monkeypatch.setattr(module, "load_prices", lambda **_kwargs: prices.copy())
    monkeypatch.setattr(backtest_service, "load_fundamental_evidence", pd.DataFrame)
    empty = LocalStructuralEvidence(pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame())
    monkeypatch.setattr(backtest_service, "_load_local_structural_evidence", lambda: empty)
    monkeypatch.setattr(structural_evidence, "_load_local_structural_evidence", lambda: empty)
    for module in (backtest_service, feature_service, forecast_service):
        monkeypatch.setattr(module, "ensure_run_manifest", lambda *_args, **_kwargs: {})
    calls: list[int] = []
    real = backtest_service.run_backtest

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    counting.__signature__ = inspect.signature(real)
    monkeypatch.setattr(backtest_service, "run_backtest", counting)
    return backtest_service.BacktestService(config, universe_revision="test-revision"), calls


def test_G02_5_a_changed_fx_row_or_config_file_misses_the_cache(sample_panel, tmp_path, monkeypatch) -> None:
    _config, prices = sample_panel
    service, calls = _cache_service(tmp_path, monkeypatch, prices)
    default = tmp_path / "backtest_default.yaml"
    default.write_bytes(engine._BACKTEST_DEFAULT_PATH.read_bytes())
    monkeypatch.setattr(engine, "_BACKTEST_DEFAULT_PATH", default)
    service.load_or_run_backtest()
    per_run = len(calls)  # one service run calls the runner more than once (comparison variants)
    assert per_run >= 1
    service.load_or_run_backtest()
    assert len(calls) == per_run  # hit
    real_fx = engine.fx_rates_for_prices

    def changed_fx(frame):
        fx = real_fx(frame).copy()
        if fx.empty:
            return fx
        fx.loc[fx.index[0], "rate"] = float(fx["rate"].iloc[0]) * 1.01
        return fx

    monkeypatch.setattr(engine, "fx_rates_for_prices", changed_fx)
    assert service._load_cached_backtest() is None
    service.load_or_run_backtest()
    assert len(calls) == 2 * per_run
    assert service._load_cached_backtest() is not None
    default.write_bytes(default.read_bytes() + b"\n# one byte more\n")
    assert service._load_cached_backtest() is None
    service.load_or_run_backtest()
    assert len(calls) == 3 * per_run


# ---------------------------------------------------------------------------
# T-E03b: names that say what the code computes
# ---------------------------------------------------------------------------


def test_E03_5_sharpe_noise_margin_and_the_renamed_columns(_small_report) -> None:
    assert engine._sharpe_noise_margin(2.0, 1, 252) == 2.0
    assert engine._sharpe_noise_margin(3.0, 20, 252) == pytest.approx(1.328289, abs=1e-6)
    assert engine._sharpe_noise_margin(1.0, 5, 3) is None
    assert "sharpe_noise_margin" in _small_report.results.columns
    assert "deflated_sharpe" not in _small_report.results.columns


def test_E03_6_probabilistic_sharpe_needs_independent_evidence_to_say_anything() -> None:
    assert engine._probabilistic_sharpe(pd.Series([0.01, 0.02, -0.01])) is None
    assert engine._probabilistic_sharpe(pd.Series([0.01] * 10)) is None


def test_E03_7_page_rows_and_model_context_use_the_new_names() -> None:
    from etf_cockpit.app.pages import backtests as page
    from etf_cockpit.audit import local_llm

    page_source = inspect.getsource(page)
    for source in (page_source, inspect.getsource(local_llm)):
        assert "sharpe_noise_margin" in source
        assert "subperiod_cost_stability_status" in source
        assert "deflated_sharpe" not in source
        assert "parameter_sensitivity_status" not in source
    assert "Sharpe noise margin (annual, not a probability)" in page_source
    assert "Probabilistic Sharpe (assumes independent daily returns)" in page_source
    assert "Subperiod and cost stability (absolute returns, no benchmark)" in page_source
    assert "Deflated Sharpe" not in page_source and "Parameter sensitivity" not in page_source
    assert page._format_number(None) == "n/a"


def test_E06_5_subperiod_cost_stability_reads_no_benchmark() -> None:
    index = pd.bdate_range("2025-01-02", periods=80)
    steps = np.repeat([0.03, 0.02, 0.04, 0.01], 20) / 20 + np.tile([0.0005, -0.0005], 40)
    equity = pd.DataFrame({"s": 1000.0 * np.cumprod(1.0 + steps)}, index=index)
    equity["bench"] = 1000.0 * np.cumprod(1.0 + np.repeat([0.06, 0.05, 0.07, 0.04], 20) / 20)  # gains more in every fold
    assert engine._subperiod_cost_stability_status(equity, [], ["s"]) == {"s": "stable"}


def test_E12_3_results_carry_the_renamed_status_and_unchanged_labels(_small_report) -> None:
    results = _small_report.results
    assert "parameter_sensitivity_status" not in results.columns
    assert set(results["subperiod_cost_stability_status"]) <= {"stable", "mixed", "fragile", "insufficient_history", "not_available"}
    for _, row in results.iterrows():
        pbo = row["pbo_probability_backtest_overfitting"]
        status = row["subperiod_cost_stability_status"]
        assert row["overfitting_warning"] == engine._overfitting_warning(pbo, status)
        assert row["backtest_quality"] == engine._backtest_quality_label(pbo, status, int(row["n_walk_forward_periods"]))


# ---------------------------------------------------------------------------
# T-K11a: FX cut-off at the end of the session day; holding period unavailable; PBO method label
# ---------------------------------------------------------------------------


def _usd_fx(*rows: tuple[str, float, str]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"as_of_date": day, "base_currency": "USD", "quote_currency": "EUR", "rate": rate, "source": "test", "ingested_at": stamp}
            for day, rate, stamp in rows
        ]
    )


def _usd_value_on(fx: pd.DataFrame, day: str = "2025-03-04") -> float:
    session = pd.DatetimeIndex([day])
    pivot = engine._fx_rate_pivot(session, ["U"], {"U": "USD"}, fx, pd.Timestamp("2025-03-10T00:00:00Z"))
    return float(100.0 * pivot.loc[session[0], "U"])


def test_K11_1_the_rate_of_the_session_day_converts_the_close_of_that_day() -> None:
    previous = ("2025-03-03", 0.90, "2025-03-03T15:00:00+00:00")
    same_day = ("2025-03-04", 0.92, "2025-03-04T15:00:00+00:00")
    next_day = ("2025-03-04", 0.95, "2025-03-05T01:00:00+00:00")
    assert _usd_value_on(_usd_fx(previous, same_day)) == pytest.approx(92.0)
    assert _usd_value_on(_usd_fx(previous, next_day)) == pytest.approx(90.0)  # known after the session day: not used


def test_K11_2_results_state_no_holding_period_the_rebalance_interval_and_the_pbo_method(_small_report) -> None:
    results = _small_report.results
    assert results["median_holding_period_days"].isna().all()
    assert (results["rebalance_interval_days"] == 42).all()
    assert (results["pbo_method"] == "4-fold rank proxy, no purge; not CSCV").all()


# ---------------------------------------------------------------------------
# T-K11b: payoff basis and no one-session return over a skipped session
# ---------------------------------------------------------------------------


def test_K11_3_payoff_states_its_basis_and_the_mean_of_all_periods() -> None:
    from etf_cockpit.backtest.metrics import _payoff_diagnostics

    result = _payoff_diagnostics(pd.Series([0.10, -0.02, 0.0, 0.0]))
    assert result["expected_value_per_period"] == pytest.approx(0.04, abs=1e-12)
    assert result["expected_value_all_periods"] == pytest.approx(0.02, abs=1e-12)
    assert result["active_period_fraction"] == pytest.approx(0.5, abs=1e-12)
    assert result["payoff_basis"] == "active_periods"
    zero = _payoff_diagnostics(pd.Series([0.0, 0.0, 0.0]))
    assert (zero["expected_value_per_period"], zero["expected_value_all_periods"], zero["active_period_fraction"]) == (None, 0.0, 0.0)


def test_K11_4_a_return_over_a_skipped_session_is_not_a_one_session_return() -> None:
    sessions = pd.DatetimeIndex(["2025-01-06", "2025-01-07", "2025-01-08"])  # Monday to Wednesday
    equity = pd.Series([100.0, 81.0], index=pd.DatetimeIndex(["2025-01-06", "2025-01-08"]))
    tail = tail_event_diagnostics(equity, sessions=sessions)
    assert tail["worst_1d_return"] is None
    assert tail["multi_session_return_count"] == 1
    assert performance_metrics(equity, sessions=sessions)["max_drawdown"] == pytest.approx(-0.19)
    friday_monday = pd.Series([100.0, 81.0], index=pd.DatetimeIndex(["2025-01-03", "2025-01-06"]))
    over_weekend = tail_event_diagnostics(friday_monday, sessions=pd.DatetimeIndex(["2025-01-03", "2025-01-06"]))
    assert over_weekend["worst_1d_return"] == pytest.approx(-0.19)
    assert over_weekend["multi_session_return_count"] == 0


def test_K11_5_without_sessions_a_nan_row_is_read_as_today() -> None:
    equity = _series([100.0, 101.0, float("nan"), 90.0, 91.0])
    tail = tail_event_diagnostics(equity)
    assert tail["worst_1d_return"] == pytest.approx(0.01)
    assert tail["multi_session_return_count"] == 0


def test_K11_6_the_engine_equity_already_holds_a_nan_row_at_a_skipped_session(sample_panel) -> None:
    # The spec calls the one-session return over a skipped session reachable through the engine; at this head the engine
    # reindexes the equity to the full session grid (engine.py diagnostic_index), so the gap is a NaN row and the count stays 0.
    config, prices = sample_panel
    dates = sorted(prices["date"].unique())
    skipped = dates[-60]  # inside the equity window (it starts after 260 sessions)
    gapped = prices[~((prices["date"] == skipped) & (prices["etf_id"] == prices["etf_id"].iloc[0]))]
    report = engine.run_backtest(config, gapped, rebalance_frequency_days=42)
    assert report.metadata["missing_observation_rows"] == 1
    assert pd.Timestamp(skipped) in report.equity_curves.index
    assert report.equity_curves.loc[pd.Timestamp(skipped)].isna().all()
    assert (report.results["multi_session_return_count"] == 0).all()
