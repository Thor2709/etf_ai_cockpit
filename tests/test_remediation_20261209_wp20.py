"""WP20 remediation tests (REMEDIATION_SPEC 2026-12-09): K-06 feature kernels."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.features.benchmark_attribution import build_benchmark_attribution
from etf_cockpit.features.crowding import build_correlation_clusters


def _long_prices(columns: dict[str, pd.Series]) -> pd.DataFrame:
    frames = [
        pd.DataFrame({"etf_id": name, "date": series.index, "adjusted_close": series.to_numpy()})
        for name, series in columns.items()
    ]
    return pd.concat(frames, ignore_index=True)


def test_k06_3_crowding_drops_instrument_first_listed_after_cutoff() -> None:
    index = pd.date_range("2026-01-01", periods=150, freq="D")
    base = np.linspace(100, 120, len(index)) + np.sin(np.arange(len(index)))
    cutoff = index[119]
    base_columns = {"A": pd.Series(base, index=index), "B": pd.Series(base * 1.01, index=index)}
    late = pd.Series([100.0, 101.0, 102.0], index=index[-3:])
    with_late = _long_prices({**base_columns, "LATE": late})
    without_late = _long_prices(base_columns)

    report = build_correlation_clusters(with_late, window=60, as_of=cutoff)
    reference = build_correlation_clusters(without_late, window=60, as_of=cutoff)

    assert {row.instrument_id for row in report.rows} == {"A", "B"}
    assert report.sample_size == reference.sample_size
    counts = {row.instrument_id: (row.sample_size, row.pair_sample_size) for row in report.rows}
    assert counts == {row.instrument_id: (row.sample_size, row.pair_sample_size) for row in reference.rows}


def _alpha_series() -> tuple[pd.Series, pd.Series]:
    index = pd.date_range("2026-01-01", periods=4, freq="D")
    instrument = pd.Series([0.31, -0.25, 0.29, -0.25], index=index)
    broad = pd.Series([0.02, -0.02, 0.02, -0.02], index=index)
    return instrument, broad


def test_k06_4_alpha_intercept_t_stat_and_estimand_labels() -> None:
    instrument, broad = _alpha_series()
    result = build_benchmark_attribution(instrument, broad)

    assert result.alpha_intercept == pytest.approx(0.025, abs=1e-9)
    assert result.alpha_t_stat == pytest.approx(5.0, abs=1e-9)
    assert result.alpha_proxy == pytest.approx(-0.03843345, abs=1e-9)
    assert result.alpha_t_stat_estimand == "ols_intercept_of_period_returns"
    assert result.alpha_proxy_estimand == "compounded_return_less_beta_times_compounded_benchmark"


def test_k06_5_etf_economics_proxy_spread_keeps_its_label() -> None:
    from etf_cockpit.core.config import load_config
    from etf_cockpit.features.etf_economics import calculate_etf_liquidity

    dates = pd.date_range("2026-04-01", periods=80, freq="B")
    close = pd.Series(range(100, 180), dtype=float)
    prices = pd.DataFrame(
        {
            "date": dates,
            "etf_id": "VWCE",
            "open": close - 0.25,
            "high": close + 0.50,
            "low": close - 0.50,
            "close": close,
            "adjusted_close": close,
            "volume": 10_000.0,
            "currency": "EUR",
        }
    )
    report = calculate_etf_liquidity(load_config(), prices, "VWCE")

    assert report.spread_source == "high_low_proxy"


# --- T-K01a (AUD-011.a/c/d, X-20): feature store vintages, horizon and benchmark interval ---------------
def _excess_store(tmp_path, horizon: int):
    from etf_cockpit.features.feature_store import LocalFeatureStore, TargetDefinition

    store = LocalFeatureStore(tmp_path)
    store.register_target(TargetDefinition("ex1", horizon, kind="excess_return"))
    return store


def test_k01_1_benchmark_withdrawal_gives_no_excess_target(tmp_path) -> None:
    store = _excess_store(tmp_path, 1)
    instrument = pd.DataFrame(
        {"etf_id": "A", "date": ["2026-01-01", "2026-01-02"], "adjusted_close": [100.0, 110.0]}
    )
    benchmark = pd.DataFrame(
        {
            "date": ["2026-01-01", "2026-01-01", "2026-01-02"],
            "adjusted_close": [100.0, float("nan"), 110.0],
            "known_at": ["2026-01-01 18:00", "2026-01-01 20:00", "2026-01-02 18:00"],
        }
    )
    targets = store.build_targets(instrument, ["2026-01-01 23:00"], benchmark_prices=benchmark)

    assert len(targets) == 1
    assert pd.isna(targets.loc[0, "ex1"])  # K01-1: the later NaN row withdraws the 100


def test_k01_2_same_stamp_conflict_gives_no_target_and_no_feature(tmp_path) -> None:
    from etf_cockpit.features.feature_store import FeatureDefinition, LocalFeatureStore, TargetDefinition

    store = LocalFeatureStore(tmp_path)
    store.register_target(TargetDefinition("fwd1", 1))
    prices = pd.DataFrame(
        {
            "etf_id": "A",
            "date": ["2026-01-01", "2026-01-02", "2026-01-02"],
            "adjusted_close": [100.0, 100.0, 101.0],
            "known_at": ["2026-01-01 18:00", "2026-01-02 18:00", "2026-01-02 18:00"],
        }
    )
    targets = store.build_targets(prices, ["2026-01-01 23:00"])
    assert pd.isna(targets.loc[0, "fwd1"])
    assert targets.loc[0, "fwd1__reason"] == "ambiguous_price_vintage"

    features = pd.DataFrame(
        {
            "etf_id": "A",
            "date": ["2026-01-01", "2026-01-01"],
            "available_at": ["2026-01-01", "2026-01-01"],
            "signal": [100.0, 101.0],
        }
    )
    store.register_feature(FeatureDefinition("signal", "signal"))
    matrix = store.materialise(features, ["2026-01-02"], feature_ids=["signal"])
    assert bool(matrix.loc[0, "missing_signal"])
    assert pd.isna(matrix.loc[0, "signal"])


def test_k01_3_horizon_counts_sessions_of_the_union_calendar(tmp_path) -> None:
    from etf_cockpit.features.feature_store import LocalFeatureStore, TargetDefinition

    store = LocalFeatureStore(tmp_path)
    store.register_target(TargetDefinition("fwd2", 2))
    days = pd.date_range("2026-01-05", periods=5, freq="D")
    a = pd.DataFrame({"etf_id": "A", "date": days[[0, 1, 3, 4]], "adjusted_close": [100.0, 101.0, 103.0, 104.0]})
    b = pd.DataFrame({"etf_id": "B", "date": days, "adjusted_close": [50.0, 51.0, 52.0, 53.0, 54.0]})
    targets = store.build_targets(pd.concat([a, b], ignore_index=True), [days[0]])

    by_id = targets.set_index("etf_id")
    assert by_id.loc["B", "fwd2"] == pytest.approx(52.0 / 50.0 - 1.0)
    assert pd.isna(by_id.loc["A", "fwd2"])  # session 3 has no bar of A


def test_k01_4_excess_return_uses_one_interval_for_instrument_and_benchmark(tmp_path) -> None:
    store = _excess_store(tmp_path, 2)
    instrument = pd.DataFrame({"etf_id": "A", "date": ["2026-01-01", "2026-01-05"], "adjusted_close": [50.0, 55.0]})
    benchmark = pd.DataFrame(
        {"date": ["2026-01-01", "2026-01-02", "2026-01-05"], "adjusted_close": [100.0, 110.0, 121.0]}
    )
    targets = store.build_targets(instrument, ["2026-01-02"], benchmark_prices=benchmark)

    assert targets.loc[0, "ex1"] == pytest.approx(0.10 - 0.21, abs=1e-12)  # O-K01-1


def test_k06_1_nancorr_stays_inside_minus_one_and_one() -> None:
    import etf_kernels

    x = np.array([0.345584192064786, 0.8216181435011584, 0.33043707618338714, -1.303157231604361, 0.9053558666731177])
    pair = np.ascontiguousarray(np.column_stack([x, 1.13 * x]))
    corr = etf_kernels.nancorr(pair, 3, 1)
    finite = corr[np.isfinite(corr)]
    assert np.all((finite >= -1.0) & (finite <= 1.0))
    assert corr[0, 1] == 1.0 and corr[1, 0] == 1.0
    # Parity with the clipped pandas oracle: 300 rows, seed 11, minimum 20 pairs.
    rng = np.random.default_rng(11)
    base = rng.normal(0.0, 0.01, 300)
    frame = pd.DataFrame({name: base * scale + rng.normal(0.0, 0.002, 300) for name, scale in (("A", 1.0), ("B", 0.5), ("C", -1.0), ("D", 3.0))})
    oracle = frame.corr(min_periods=20).clip(-1, 1).to_numpy()
    got = etf_kernels.nancorr(np.ascontiguousarray(frame.to_numpy()), 20, 1)
    assert np.nanmax(np.abs(got - oracle)) <= 1e-12


def test_k06_2_rolling_max_drawdown_wrapper_masks_non_positive_prices() -> None:
    from etf_cockpit.features.drawdown import rolling_max_drawdown

    assert np.isnan(rolling_max_drawdown(pd.Series([-10.0, -2.0, -5.0]), 3).iloc[-1])
    assert np.isnan(rolling_max_drawdown(pd.Series([10.0, 0.0, 5.0]), 3).iloc[-1])
