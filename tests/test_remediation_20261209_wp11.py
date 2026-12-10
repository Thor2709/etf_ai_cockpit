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


