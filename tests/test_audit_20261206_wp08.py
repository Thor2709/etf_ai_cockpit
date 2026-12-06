"""Audit 2026-12-06 WP08: forecast distributions, uncertainty, drift and volatility models (one test per record)."""

from __future__ import annotations

from datetime import date, timedelta
import math

import numpy as np
import pandas as pd
import pytest


def test_calc064_event_probabilities_use_the_same_mixture_as_quantiles() -> None:
    from etf_cockpit.models.forecast_scores import forecast_return_distributions
    from tests.test_forecast_distributions import DECISION_TIME, _forecast_row

    rows = [
        _forecast_row(model_name=name, model_id=f"model-{name}", prob_positive_return=positive, calibration_status="good",
                      probability_calibration_status="calibrated")
        for name, positive in (("a", 0.99), ("b", 0.99), ("c", 0.0))
    ]
    result = forecast_return_distributions(pd.DataFrame(rows), decision_time=DECISION_TIME)["SYNTHETIC-ETF"]
    assert result["probability_loss"] == pytest.approx((0.01 + 0.01 + 1.0) / 3)


def test_calc066_aleatoric_width_is_converted_to_one_sigma() -> None:
    from etf_cockpit.models.uncertainty import decompose_forecast_uncertainty
    from tests.test_forecast_uncertainty import SETTINGS, _distribution, _model

    result = decompose_forecast_uncertainty(_distribution([_model("first", 0.0)]), SETTINGS, base_confidence=0.8)
    assert result["aleatoric_uncertainty"] == pytest.approx(0.2 / (2 * 1.2815515655446004))  # q10..q90 width 0.2


def test_calc067_replayed_draws_put_twenty_percent_outside_q10_q90() -> None:
    from etf_cockpit.models.uncertainty import replay_scenarios

    model = {"model_name": "m", "q10_return": -0.1, "q50_return": 0.0, "q90_return": 0.1}
    draws = replay_scenarios({"scenario_seed": 7, "scenario_inputs": {
        "method": "piecewise_linear_q10_q50_q90_v2", "scenario_count": 5000, "independent_models": [model]}})
    outside = sum(value < -0.1 or value > 0.1 for value in draws) / len(draws)
    assert outside == pytest.approx(0.2, abs=0.02)


def test_new84_drift_scales_by_within_half_spread() -> None:
    from etf_cockpit.features.forecast_lab import _drift

    micro, micro_status = _drift(pd.Series([0.0] * 4 + [1e-8] * 4))
    giant, _ = _drift(pd.Series([0.0] * 4 + [1e9] * 4))
    assert micro_status == "stable"
    assert giant > micro


def test_new64_ar1_drift_is_bounded_for_explosive_fits() -> None:
    from etf_cockpit.models.model_zoo import _ar1_drift

    assert abs(_ar1_drift(pd.Series([0.01, 0.02, 0.04, 0.08]), horizon=60)) < 10


def test_new66_large_step_is_detected() -> None:
    from etf_cockpit.models.monitoring import DatedValue, assess_drift

    start = date(2026, 1, 1)
    values = [DatedValue(start + timedelta(days=day), 0.0 if day < 4 else 1e9) for day in range(8)]
    result = assess_drift("m", values, as_of=start + timedelta(days=30),
                          settings={"minimum_observations": 4, "alert_threshold": 2.5})
    assert result.status == "warning"  # the alert status; it was "stable" with score 2.0


def test_calc068_timesfm_point_is_the_median_it_is_labelled() -> None:
    from etf_cockpit.models.timesfm_adapter import timesfm_level_forecast_to_results

    deciles = [80.0, 90.0, 95.0, 100.0, 105.0, 110.0, 120.0, 140.0, 180.0]
    result = timesfm_level_forecast_to_results(
        mean_predictions=[[120.0]], quantile_predictions=[[deciles]], last_value=100.0, horizons=[1],
        etf_id="X", forecast_date=date(2026, 1, 2), run_id="r", model_version="v")[0]
    assert result.point_statistic == "median"
    assert result.expected_return == pytest.approx(result.q50_return)


def test_new65_horizon_median_is_not_the_sum_of_daily_medians() -> None:
    from etf_cockpit.models.toto_adapter import toto_quantiles_to_log_return_results

    levels = np.linspace(0.1, 0.9, 9)
    daily = -np.log(1.0 - levels) - 1.0  # zero-mean Exp(1) - 1 quantiles
    quantiles = np.repeat(daily[:, None], 100, axis=1)[:, None, None, :]
    result = toto_quantiles_to_log_return_results(
        quantiles=quantiles, horizons=[100], etf_id="X", forecast_date=date(2026, 1, 2), run_id="r", model_version="v")[0]
    assert abs(result.q50_return) < 10  # the sum of daily medians is -30.7


def test_calc043_volatility_domain_is_enforced() -> None:
    from etf_cockpit.models.volatility_models import ewma_variance_forecast, qlike

    returns = pd.Series(np.random.default_rng(1).normal(0.0, 0.01, 100))
    with pytest.raises(ValueError):
        ewma_variance_forecast(returns, -5)
    with pytest.raises(ValueError):
        qlike(np.array([-0.10]), np.array([0.01]))
    assert math.isfinite(ewma_variance_forecast(returns, 5))
