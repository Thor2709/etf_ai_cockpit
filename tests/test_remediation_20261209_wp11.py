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


# ----- T-F11 -------------------------------------------------------------------------------------------


def _audit_fixture() -> tuple[pd.Series, pd.Series]:
    """100 values 0.1 on one date and 0.5 on four more dates (five consecutive sessions)."""

    sessions = pd.bdate_range("2026-01-05", periods=5, tz="UTC")
    values = pd.Series([0.1] * 100 + [0.5] * 4, dtype=float)
    dates = pd.Series([sessions[0]] * 100 + list(sessions[1:]))
    return values, dates


def _origins_and_targets(count: int, horizon: int) -> tuple[pd.Series, pd.Series]:
    origins = pd.bdate_range("2026-01-05", periods=count, tz="UTC")
    targets = origins + pd.offsets.BDay(horizon)
    return pd.Series(origins), pd.Series(targets)


def test_f11_1_date_balanced_mean_pairs_the_mean_and_the_standard_error() -> None:
    from etf_cockpit.models.calibration import _date_balanced_mean, _independent_date_count

    values, dates = _audit_fixture()
    targets = dates + pd.offsets.BDay(1)
    assert _independent_date_count(dates, targets) == 5
    mean, spread = _date_balanced_mean(values, dates, 5)
    assert mean == pytest.approx(0.42, abs=1e-9)
    assert spread == pytest.approx(0.08, abs=1e-9)


def test_f11_2_overlapping_horizon_counts_the_non_overlapping_windows() -> None:
    from etf_cockpit.models.calibration import _date_balanced_mean, _independent_date_count

    origins, targets = _origins_and_targets(20, 5)
    values = pd.Series([(k % 4) * 0.01 for k in range(20)])
    count = _independent_date_count(origins, targets)
    assert count == 4
    mean, spread = _date_balanced_mean(values, origins, count)
    assert mean == pytest.approx(0.015, abs=1e-9)
    assert spread == pytest.approx(0.0057354, abs=1e-7)


def test_f11_3_missing_targets_and_one_window_give_no_standard_error() -> None:
    from etf_cockpit.models.calibration import _date_balanced_mean, _independent_date_count

    origins, _ = _origins_and_targets(20, 5)
    values = pd.Series([(k % 4) * 0.01 for k in range(20)])
    mean, spread = _date_balanced_mean(values, origins, None)
    assert mean == pytest.approx(0.015, abs=1e-9) and spread is None
    assert _date_balanced_mean(values, origins, 1)[1] is None
    weekly = pd.Series(pd.date_range("2026-01-05", periods=8, freq="7D", tz="UTC"))
    assert _independent_date_count(weekly, weekly + pd.offsets.BDay(5)) == 8


def _scored_frame(with_targets: bool = True) -> pd.DataFrame:
    origins, targets = _origins_and_targets(20, 5)
    frame = pd.DataFrame({
        "forecast_date": origins,
        "horizon_days": 5,
        "actual": [0.2 if k % 4 == 3 else 0.0 for k in range(20)],
        "q10_return": -0.1,
        "q50_return": 0.0,
        "q90_return": 0.1,
    })
    if with_targets:
        frame["target_date"] = targets
    return frame


def test_f11_4_horizon_scores_publish_independent_dates_and_the_matching_standard_error() -> None:
    from etf_cockpit.models.calibration import horizon_calibration_scores

    scores = horizon_calibration_scores(_scored_frame())
    row = scores.iloc[0]
    assert list(scores.columns).index("independent_dates") == list(scores.columns).index("effective_dates") + 1
    assert row["coverage_80"] == pytest.approx(0.75, abs=1e-12)
    assert row["coverage_se"] == pytest.approx(0.222131, abs=1e-6)
    assert row["effective_dates"] == 20 and row["independent_dates"] == 4
    assert row["status"] == "ok"
    bare = horizon_calibration_scores(_scored_frame(with_targets=False)).iloc[0]
    assert bare["independent_dates"] is None and bare["coverage_se"] is None and bare["status"] == "ok"


# ----- T-F12 -------------------------------------------------------------------------------------------


def test_f12_1_target_id_names_currency_calendar_and_benchmark() -> None:
    from etf_cockpit.models.calibration import adjusted_log_return_target

    eur = adjusted_log_return_target(60, currency="EUR", benchmark_id="VWCE").target_id
    usd = adjusted_log_return_target(60, currency="USD", benchmark_id="SP500").target_id
    assert eur == "adj_close_log_return_60d[EUR|instrument_sessions|VWCE]"
    assert usd != eur
    assert adjusted_log_return_target(60, calendar="XNYS").target_id == "adj_close_log_return_60d[listing|XNYS|none]"


@pytest.mark.parametrize("horizon", [5, 20, 60, 120, 180, 504, 1260])
def test_f12_2_default_ids_are_unchanged_and_registered(horizon: int) -> None:
    from etf_cockpit.models.calibration import adjusted_log_return_target, target_matches_evaluation

    target_id = adjusted_log_return_target(horizon).target_id
    assert target_id == f"adj_close_log_return_{horizon}d"
    assert target_matches_evaluation(target_id, horizon) is True


def test_f12_3_a_non_default_id_is_not_an_evaluation_target() -> None:
    from etf_cockpit.models.calibration import (
        TargetMismatchError,
        adjusted_log_return_target,
        require_same_target,
        target_matches_evaluation,
    )

    target_id = adjusted_log_return_target(60, currency="EUR", benchmark_id="VWCE").target_id
    assert target_matches_evaluation(target_id, 60) is False
    with pytest.raises(TargetMismatchError):
        require_same_target(target_id, target_id)


# ----- T-F10 -------------------------------------------------------------------------------------------


def _exp_deciles(days: int) -> np.ndarray:
    deciles = np.asarray([-math.log(1.0 - level) - 1.0 for level in np.linspace(0.1, 0.9, 9)])
    return np.repeat(deciles[:, None, None, None], days, axis=3)


def test_f10_1_uncertainty_scale_and_total_are_labelled() -> None:
    from etf_cockpit.models.uncertainty import decompose_forecast_uncertainty
    from tests.test_forecast_uncertainty import SETTINGS, _distribution as uncertainty_distribution, _model

    distribution = {
        **uncertainty_distribution([_model("first", 0.0)]),
        "q10_return": -0.8,
        "q50_return": 0.0,
        "q90_return": 0.8,
        "coverage_ratio": 1.0,
    }
    result = decompose_forecast_uncertainty(distribution, SETTINGS, base_confidence=0.8)
    assert result["aleatoric_uncertainty"] == pytest.approx(0.624243, abs=1e-6)
    assert result["total_uncertainty"] == pytest.approx(result["aleatoric_uncertainty"], abs=1e-12)
    assert result["aleatoric_basis"] == "normal_equivalent_scale_q10_q90"
    assert result["total_basis"] == "heuristic_scale_not_variance"
    from etf_cockpit.models import uncertainty

    doc = " ".join((uncertainty.__doc__ or "").split())
    assert "orthogonal" not in doc
    assert "not a variance decomposition" in doc


def test_f10_2_toto_multi_day_median_is_the_simulated_statistic() -> None:
    one, two = toto_quantiles_to_log_return_results(
        quantiles=_exp_deciles(2),
        horizons=[1, 2],
        etf_id="A",
        forecast_date=date(2025, 1, 9),
        run_id="r",
        model_version="m",
    )
    assert two.q50_return == pytest.approx(-0.321653, abs=0.03)
    assert two.q50_return != pytest.approx(-0.613706, abs=0.05)  # the sum of the two daily medians
    assert one.point_statistic == "median"
    assert two.point_statistic == POINT_STATISTIC_TOTO_SIMULATED


def test_f10_3_forecast_vol_is_the_labelled_normal_equivalent_scale() -> None:
    from etf_cockpit.models.timesfm_adapter import _quantile_vol_proxy

    (one,) = toto_quantiles_to_log_return_results(
        quantiles=_exp_deciles(1),
        horizons=[1],
        etf_id="A",
        forecast_date=date(2025, 1, 9),
        run_id="r",
        model_version="m",
    )
    assert one.forecast_vol == pytest.approx((one.q90_return - one.q10_return) / 2 / 1.2816, abs=1e-12)
    assert one.forecast_vol == pytest.approx(0.857219, abs=1e-6)
    assert "Normal-equivalent" in (_quantile_vol_proxy.__doc__ or "")


# ----- T-F13 -------------------------------------------------------------------------------------------


def _admission_frame() -> pd.DataFrame:
    sessions = pd.bdate_range("2026-01-05", periods=16, tz="UTC")  # sessions 1 to 15 plus the last target
    rows: list[tuple[int, float, int]] = []  # (session, probability, outcome)
    for session, count in zip((1, 2, 3, 4), (3, 3, 2, 2)):
        rows.extend((session, 0.7, 1) for _ in range(count))
    rows = [(s, p, 0 if index in (0, 1, 2) else 1) for index, (s, p, _) in enumerate(rows)]  # 7 hits of 10
    rows.append((5, 0.7, 1))
    rows.extend((6, 0.9, 1) for _ in range(100))
    rows.extend((session, 0.9, 0) for session in (7, 8, 9, 10))
    rows.extend((session, 0.99, 1) for session in (11, 12, 13, 14, 15))
    return pd.DataFrame({
        "forecast_date": [sessions[session - 1] for session, _, _ in rows],
        "target_date": [sessions[session] for session, _, _ in rows],
        "probability": [p for _, p, _ in rows],
        "outcome": [o for _, _, o in rows],
    })


def test_f13_1_fold_details_report_the_date_balanced_scores() -> None:
    from etf_cockpit.models.calibration import probability_admission

    result = probability_admission(_admission_frame())
    fold = result["folds"][1]
    assert fold["brier"] == pytest.approx(0.0407692, abs=1e-7)
    assert fold["base_rate_brier"] == pytest.approx(0.1053846, abs=1e-7)
    assert fold["date_balanced_brier"] == pytest.approx(0.65, abs=1e-7)
    assert fold["date_balanced_base_rate_brier"] == pytest.approx(0.41, abs=1e-7)
    assert result["folds"][0]["date_balanced_base_rate_brier"] is None


def test_f13_2_admission_status_is_unchanged_and_declares_row_weighting() -> None:
    from etf_cockpit.models.calibration import PROBABILITY_CALIBRATED, probability_admission

    result = probability_admission(_admission_frame())
    assert result["status"] == PROBABILITY_CALIBRATED, result
    assert result["weighting"] == "rows"
