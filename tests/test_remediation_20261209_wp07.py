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
