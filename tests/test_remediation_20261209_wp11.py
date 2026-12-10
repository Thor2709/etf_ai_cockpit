"""Remediation 2026-12-09, work package WP11: forecast labels, scenario aggregation, overflow-safe log ratio."""

from __future__ import annotations

from copy import deepcopy
import dataclasses
from datetime import date
import hashlib
import json
import math
from statistics import NormalDist

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.models.calibration import _actual_horizon_return, calibrate_forecast_distribution
from etf_cockpit.models.toto_adapter import POINT_STATISTIC_TOTO_SIMULATED, toto_quantiles_to_log_return_results
from etf_cockpit.portfolio import forecast_aggregation as fa
from etf_cockpit.portfolio.forecast_aggregation import build_portfolio_forecast_snapshot
from tests.test_portfolio_forecast_aggregation import _CONFIG, _build, _inputs
from tests.test_forecast_calibration import _distribution, _forecasts, _prices, _settings


# ----- T-F09 -------------------------------------------------------------------------------------------


def test_f09_1_toto_horizon_width_is_the_independent_sum_and_labelled() -> None:
    levels = np.linspace(0.1, 0.9, 9)
    deciles = np.asarray([NormalDist(0.0, 0.01).inv_cdf(float(level)) for level in levels])
    quantiles = np.repeat(deciles[:, None, None, None], 10, axis=3)
    one, ten = toto_quantiles_to_log_return_results(
        quantiles=quantiles,
        horizons=[1, 10],
        etf_id="A",
        forecast_date=date(2025, 1, 9),
        run_id="r",
        model_version="m",
    )
    assert one.point_statistic == "median"
    assert ten.point_statistic == POINT_STATISTIC_TOTO_SIMULATED == "median_of_sum_of_independent_daily_draws"
    ratio = (ten.q90_return - ten.q10_return) / (one.q90_return - one.q10_return)
    assert 2.6 < ratio < 3.3  # independent sum; a 0.2 pairwise correlation would give 5.29


def test_f09_2_tail_dependence_is_model_implied_and_labelled() -> None:
    rng = np.random.default_rng(42)
    left = rng.standard_normal(10_000)
    right = 0.5 * left + math.sqrt(1.0 - 0.25) * rng.standard_normal(10_000)
    result = fa._tail_dependence(["A", "B"], np.column_stack([left, right]))
    assert result["pairs"]["A|B"]["lower_tail_dependence_ratio"] == pytest.approx(0.2438, abs=0.03)
    assert result["basis"] == "model_implied_by_scenario_copula"
    assumptions = _build(_inputs()).assumptions
    assert assumptions["tail_dependence_model"] == "gaussian_copula_no_asymptotic_tail_dependence"


# ----- T-F14a ------------------------------------------------------------------------------------------


def test_f14_1_clamped_tails_are_labelled() -> None:
    assumptions = _build(_inputs()).assumptions
    assert assumptions["expected_shortfall"]["status"] == "unavailable"
    assert assumptions["volatility_basis"] == "scenario_sd_with_tails_clamped_at_q05_q95"


def test_f14_2_marginal_scenarios_clamp_at_q05() -> None:
    quantiles = {
        field: value
        for field, value in zip(
            fa._QUANTILE_FIELDS, (-0.20, -0.12, -0.05, 0.02, 0.10, 0.21, 0.32), strict=True
        )
    }
    positions = {"A": {"gate_quantiles": quantiles}, "B": {"gate_quantiles": quantiles}}
    normal = np.asarray([[-3.0, -2.0]])
    scenarios = fa._marginal_scenarios(["A", "B"], positions, "gate_quantiles", normal)
    assert scenarios is not None
    assert scenarios[0, 0] == pytest.approx(-0.20, rel=1e-12, abs=1e-12)
    assert scenarios[0, 1] == pytest.approx(-0.20, rel=1e-12, abs=1e-12)


# ----- T-L05 -------------------------------------------------------------------------------------------


def test_l05_1_covariance_horizon_is_in_sessions_over_252() -> None:
    weights = np.array([1.0])
    covariance = np.array([[0.04]])
    assert fa._covariance_variance(weights, covariance, 252) == pytest.approx(0.04, rel=1e-12, abs=1e-12)
    assert fa._covariance_variance(weights, covariance, 20) == pytest.approx(0.04 * 20 / 252, rel=1e-12, abs=1e-12)


def test_l05_2_scale_and_stress_draw_labels() -> None:
    assumptions = _build(_inputs()).assumptions
    assert assumptions["horizon_covariance_scale"] == "sessions_over_252"
    assert assumptions["stress_draws"] == "independent_of_base_draws"


def _cash_snapshot(cash_return: float | None):
    portfolio, analysis, risk = _inputs()
    portfolio["total_value"] = 100_000.0
    portfolio["cash_weight"] = 0.2
    portfolio["positions"] = {
        "AAA": {"weight": 0.4, "market_value": 40_000.0},
        "BBB": {"weight": 0.4, "market_value": 40_000.0},
    }
    analysis["cash_weight"] = 0.2
    analysis["target_weights"] = {"AAA": 0.4, "BBB": 0.4}
    analysis["cash_return"] = cash_return
    return build_portfolio_forecast_snapshot(
        portfolio, analysis, risk, horizon_days=30, output_currency="EUR", config=_CONFIG
    )


@pytest.mark.parametrize("view", ["current", "target"])
def test_l05_3_cash_return_enters_the_gain_scenarios(view: str) -> None:
    with_cash = getattr(_cash_snapshot(0.01), view)["net"]
    without_cash = getattr(_cash_snapshot(0.0), view)["net"]
    gain_with = with_cash["expected_gain_loss"]["value"]
    gain_without = without_cash["expected_gain_loss"]["value"]
    assert gain_with - gain_without == pytest.approx(200.0, abs=1e-6)
    assert gain_with == pytest.approx(100_000.0 * with_cash["expected_return"]["value"], rel=1e-6)


_REMOVED_KEYS = {"variance_from_covariance"}
_REMOVED_ASSUMPTIONS = {
    "horizon_covariance_scale",
    "stress_draws",
    "tail_dependence_model",
    "expected_shortfall",
    "volatility_basis",
}
# sha256 of the default snapshot of tests/test_portfolio_forecast_aggregation.py before T-F09, T-F14a and T-L05,
# without the keys that these tasks add or move (the cells variance_from_covariance, the labels, tail_dependence.basis).
_PRESENT_DIGEST = "5967cb920f0ed2d768dc411835e4a5ba316ccb006d76a4d04c4ecbd430df99b3"


def _strip(value: object, *, top: bool = False) -> object:
    if isinstance(value, dict):
        cleaned = {key: _strip(item) for key, item in value.items() if key not in _REMOVED_KEYS}
        if "pairs" in cleaned and "method" in cleaned:  # a tail_dependence block
            cleaned.pop("basis", None)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_strip(item) for item in value]
    return value


def _digest(snapshot) -> str:
    payload = dataclasses.asdict(snapshot)
    payload["assumptions"] = {k: v for k, v in payload["assumptions"].items() if k not in _REMOVED_ASSUMPTIONS}
    text = json.dumps(_strip(payload), sort_keys=True, default=repr)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_l05_4_production_call_keeps_every_other_value() -> None:
    snapshot = _build(_inputs())  # cash_return is None, as in application/portfolio_views.py
    assert _digest(snapshot) == _PRESENT_DIGEST


# ----- T-F05b ------------------------------------------------------------------------------------------


def test_f05_2_log_price_ratio_survives_an_underflowing_ratio() -> None:
    from etf_cockpit.features.returns import log_price_ratio

    assert log_price_ratio(1e-200, 1e200) == pytest.approx(-921.034037198, abs=1e-9)
    assert log_price_ratio(1e200, 1e-200) == pytest.approx(921.034037198, abs=1e-9)
    assert log_price_ratio(110.0, 100.0) == math.log(110.0 / 100.0)


def test_f05_3_actual_horizon_return_uses_the_overflow_safe_ratio() -> None:
    series = pd.Series([1e200, 1e-200], index=pd.bdate_range("2026-01-01", periods=2))
    assert _actual_horizon_return(series, series.index[0], 1) == pytest.approx(-921.034037, abs=1e-6)


def test_f05_3_matured_outcome_loop_uses_the_overflow_safe_ratio() -> None:
    prices = _prices(12)
    prices.loc[0, "adjusted_close"] = 1e200
    prices.loc[1, "adjusted_close"] = 1e-200
    forecasts = _forecasts(prices, 2)
    calibrated = calibrate_forecast_distribution(
        forecasts,
        prices,
        _distribution(),
        instrument_id="AAA",
        decision_time=prices["date"].iloc[6],
        settings=_settings(minimum=2),
    )
    assert calibrated["conformal_calibration"]["sample_count"] == 2, calibrated["conformal_calibration"]
