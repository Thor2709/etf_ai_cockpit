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
# Floats are rounded to 10 significant digits: the 12,000-draw sums differ between Linux and Windows in the last bits.
_PRESENT_DIGEST = "060fb3a9fcf20afab1d2cb036fbce411154c12ecddace6679dd056168f4466d9"


def _strip(value: object, *, top: bool = False) -> object:
    if isinstance(value, dict):
        cleaned = {key: _strip(item) for key, item in value.items() if key not in _REMOVED_KEYS}
        if "pairs" in cleaned and "method" in cleaned:  # a tail_dependence block
            cleaned.pop("basis", None)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_strip(item) for item in value]
    if isinstance(value, float):
        return float(f"{value:.10g}")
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


# ----- T-F14b, T-F15, T-F16 ----------------------------------------------------------------------------


def _unc_distribution(models: list[dict[str, object]], **overrides: object) -> dict[str, object]:
    from tests.test_forecast_uncertainty import _distribution as uncertainty_distribution

    return {**uncertainty_distribution(models), **overrides}


def test_f14_3_replay_extends_the_log_return_tails_and_stays_above_minus_one_as_a_simple_return() -> None:
    from etf_cockpit.models.calibration import log_to_simple_return
    from etf_cockpit.models.uncertainty import replay_scenarios

    record = {
        "scenario_seed": 1,
        "scenario_inputs": {
            "method": "piecewise_linear_q10_q50_q90_v2",
            "scenario_count": 20000,
            "independent_models": [{
                "model_name": "m", "model_id": "m", "q10_return": -0.9, "q50_return": 0.0, "q90_return": 0.3,
                "forecast_date": "2026-06-01T00:00:00+00:00",
            }],
        },
    }
    minimum = min(replay_scenarios(record))
    assert minimum >= -1.125  # F14-3 (CONSOL-045): the tail slope extends in log-return units
    assert log_to_simple_return(minimum) > -1
    from etf_cockpit.models import uncertainty

    for function in (uncertainty.generate_scenarios, uncertainty.replay_scenarios):
        assert "log return" in " ".join((function.__doc__ or "").split())


def test_f14_4_a_median_outside_the_band_is_unavailable() -> None:
    from etf_cockpit.models.uncertainty import decompose_forecast_uncertainty, uncertainty_gate_reasons
    from tests.test_forecast_uncertainty import SETTINGS, _model

    models = [_model("first", 0.0)]
    crossed = decompose_forecast_uncertainty(
        _unc_distribution(models, q10_return=-0.1, q50_return=0.3, q90_return=0.1), SETTINGS, base_confidence=0.8
    )
    assert crossed["status"] == "unavailable"
    assert crossed["reason"] == "Distribution quantiles are not ordered."
    assert crossed["aleatoric_uncertainty"] is None
    assert uncertainty_gate_reasons(crossed, SETTINGS, effective_confidence=0.8) == ["forecast_uncertainty_unavailable"]
    ordered = decompose_forecast_uncertainty(
        _unc_distribution(models, q10_return=-0.1, q50_return=0.0, q90_return=0.1), SETTINGS, base_confidence=0.8
    )
    assert ordered["status"] == "available"
    assert ordered["aleatoric_uncertainty"] == pytest.approx(0.0780304, abs=1e-7)


def test_f15_1_two_forecasts_for_one_model_id_fail_closed() -> None:
    from etf_cockpit.models.uncertainty import decompose_forecast_uncertainty, generate_scenarios, uncertainty_gate_reasons
    from tests.test_forecast_uncertainty import SETTINGS, _model

    distribution = _unc_distribution([_model("a", 0.05, model_id="shared"), _model("b", -0.20, model_id="shared")])
    result = decompose_forecast_uncertainty(distribution, SETTINGS, base_confidence=0.8)
    assert result["status"] == "unavailable"
    assert result["reason"] == "Conflicting forecasts for model id: shared."
    assert uncertainty_gate_reasons(result, SETTINGS, effective_confidence=0.8) == ["forecast_uncertainty_unavailable"]
    scenarios = generate_scenarios(distribution, SETTINGS)
    assert scenarios["status"] == "unavailable"
    assert scenarios["reason"] == "Conflicting forecasts for model id: shared."


def test_f15_2_equal_forecasts_of_one_model_id_stay_a_clone() -> None:
    from etf_cockpit.models.uncertainty import decompose_forecast_uncertainty
    from tests.test_forecast_uncertainty import SETTINGS, _model

    result = decompose_forecast_uncertainty(
        _unc_distribution([_model("a", 0.0, model_id="shared"), _model("b", 0.0, model_id="shared")]),
        SETTINGS,
        base_confidence=0.8,
    )
    assert (result["raw_model_count"], result["effective_model_count"], result["status"]) == (2, 1, "available")


def test_f15_3_the_model_count_is_labelled_as_distinct_forecasts() -> None:
    from etf_cockpit.models import uncertainty
    from tests.test_forecast_uncertainty import SETTINGS, _model

    models = [_model(f"m{index}", 0.05 * index) for index in range(5)]
    result = uncertainty.decompose_forecast_uncertainty(_unc_distribution(models), SETTINGS, base_confidence=0.8)
    assert result["effective_model_count"] == 5
    assert result["model_count_basis"] == "distinct_forecasts_not_independent_errors"
    assert "distinct forecasts" in " ".join((uncertainty.decompose_forecast_uncertainty.__doc__ or "").split())


def _degenerate_models() -> list[dict[str, object]]:
    return [
        {
            "model_name": name, "model_id": name, "q10_return": 0.05, "q50_return": 0.05, "q90_return": 0.05,
            "forecast_date": "2026-06-01T00:00:00+00:00",
        }
        for name in ("a", "b")
    ]


def test_f16_1_a_zero_interval_width_is_unavailable() -> None:
    from etf_cockpit.models.uncertainty import decompose_forecast_uncertainty, uncertainty_gate_reasons
    from tests.test_forecast_uncertainty import SETTINGS

    distribution = _unc_distribution(
        _degenerate_models(), q10_return=0.05, q50_return=0.05, q90_return=0.05, coverage_ratio=0.1,
        decision_time="2026-06-06T00:00:00+00:00",
    )
    result = decompose_forecast_uncertainty(distribution, SETTINGS, base_confidence=0.8)
    assert result["status"] == "unavailable"
    assert result["reason"] == "Distribution q10/q90 width is zero or unavailable."
    assert uncertainty_gate_reasons(result, SETTINGS, effective_confidence=0.8) == ["forecast_uncertainty_unavailable"]


def test_f16_2_the_smallest_positive_width_is_available() -> None:
    from etf_cockpit.models.uncertainty import decompose_forecast_uncertainty
    from tests.test_forecast_uncertainty import SETTINGS

    distribution = _unc_distribution(
        _degenerate_models(), q10_return=0.05, q50_return=0.05, q90_return=0.05 + 1e-9, coverage_ratio=0.1,
        decision_time="2026-06-06T00:00:00+00:00",
    )
    assert decompose_forecast_uncertainty(distribution, SETTINGS, base_confidence=0.8)["status"] == "available"


# ----- T-F14c ------------------------------------------------------------------------------------------


def _quantile_frame(**levels: float) -> pd.DataFrame:
    return pd.DataFrame({
        "forecast_date": pd.bdate_range("2026-03-02", periods=6, tz="UTC"),
        "horizon_days": 1,
        "actual": levels.pop("actual", 0.0),
        **{field: value for field, value in levels.items()},
    })


def test_f14_5_rows_with_crossing_quantile_levels_are_not_scored() -> None:
    from etf_cockpit.models.calibration import horizon_calibration_scores

    frame = _quantile_frame(q05_return=0.2, q10_return=-0.1, q50_return=0.0, q90_return=0.1, q95_return=0.15)
    row = horizon_calibration_scores(frame).iloc[0]
    assert row["forecasts"] == 0
    assert row["invalid_quantile_rows"] == 6
    assert row["pinball"] is None
    assert row["status"] == "insufficient_effective_dates"


def test_f14_6_ordered_rows_keep_their_scores_and_the_crps_matches_the_closed_form() -> None:
    from etf_cockpit.models.calibration import horizon_calibration_scores

    ordered = horizon_calibration_scores(
        _quantile_frame(q05_return=-0.15, q10_return=-0.1, q50_return=0.0, q90_return=0.1, q95_return=0.15)
    ).iloc[0]
    assert ordered["invalid_quantile_rows"] == 0 and ordered["forecasts"] == 6
    assert ordered["pinball"] == pytest.approx(0.007, abs=1e-6)
    assert ordered["crps"] == pytest.approx(0.0213333, abs=1e-6)
    uniform = horizon_calibration_scores(
        _quantile_frame(
            actual=0.3,
            **{f"q{level:02d}_return": level / 100.0 for level in (5, 10, 25, 50, 75, 90, 95)},
        )
    ).iloc[0]
    assert uniform["crps"] == pytest.approx(0.1233333, abs=1e-6)  # y^2 - y + 1/3 at y = 0.3


# ----- T-L06a ------------------------------------------------------------------------------------------


def _uncertainty_settings(**overrides: object) -> dict[str, object]:
    from tests.test_forecast_uncertainty import SETTINGS

    return {**SETTINGS, **overrides}


def test_l06_1_scenario_support_and_tail_statistics_are_stated() -> None:
    from etf_cockpit.models.uncertainty import generate_scenarios
    from tests.test_forecast_uncertainty import _model

    z90 = NormalDist().inv_cdf(0.9)
    model = {**_model("only", 0.0), "q10_return": -z90, "q50_return": 0.0, "q90_return": z90}
    result = generate_scenarios(_unc_distribution([model]), _uncertainty_settings(scenario_count=20_000))
    assert result["status"] == "available"
    assert result["scenario_inputs"]["method"] == "piecewise_linear_q10_q50_q90_v2"
    support = result["scenario_support"]
    assert support["basis"] == "linear_extension_of_q10_q50_q90"
    assert support["lower"] == pytest.approx(-1.6019394569, abs=1e-9)
    assert support["upper"] == pytest.approx(1.6019394569, abs=1e-9)
    scenarios = result["scenario_returns"]
    assert len(scenarios) == 20_000
    assert min(scenarios) >= support["lower"] - 1e-12 and max(scenarios) <= support["upper"] + 1e-12
    assert result["tail_statistics"] == "unavailable_bounded_support"


def test_l06_2_replay_of_a_stored_record_and_the_input_keys_are_unchanged() -> None:
    from etf_cockpit.models.uncertainty import generate_scenarios, replay_scenarios
    from tests.test_forecast_uncertainty import _model

    result = generate_scenarios(_unc_distribution([_model("a", 0.02), _model("b", -0.03)]), _uncertainty_settings())
    stored = json.loads(json.dumps({"scenario_seed": result["scenario_seed"], "scenario_inputs": result["scenario_inputs"]}))
    assert replay_scenarios(stored) == result["scenario_returns"]
    assert set(result["scenario_inputs"]) == {"method", "scenario_count", "independent_models"}  # pinned
    docs = " ".join(" ".join((function.__doc__ or "").split()) for function in (generate_scenarios, replay_scenarios))
    assert "expected shortfall" in docs and "outside the support" in docs


def test_l06_3_the_uncertainty_result_does_not_depend_on_the_input_order() -> None:
    from itertools import permutations

    from etf_cockpit.models.uncertainty import decompose_forecast_uncertainty, generate_scenarios
    from tests.test_forecast_uncertainty import _model

    models = [_model("a", 0.05), _model("b", -0.02), _model("c", 0.01)]
    settings = _uncertainty_settings()
    reference_decomposition = decompose_forecast_uncertainty(_unc_distribution(models), settings, base_confidence=0.8)
    reference_scenarios = generate_scenarios(_unc_distribution(models), settings)
    assert reference_decomposition["status"] == "available" and reference_scenarios["status"] == "available"
    for order in permutations(models):
        distribution = _unc_distribution(list(order))
        assert decompose_forecast_uncertainty(distribution, settings, base_confidence=0.8) == reference_decomposition
        assert generate_scenarios(distribution, settings) == reference_scenarios


# ----- T-L06b ------------------------------------------------------------------------------------------


def _ensemble_calibration() -> dict[str, object]:
    prices = _prices(14)
    first = _forecasts(prices, 8)
    second = first.assign(
        model_id="model-B", prediction_id=[f"prediction-b-{index}" for index in range(len(first))]
    )
    members = [
        {"model_name": "baseline", "model_id": identifier, "model_version": "v1", "target_id": "target-1"}
        for identifier in ("model-A", "model-B")
    ]
    return calibrate_forecast_distribution(
        pd.concat([first, second], ignore_index=True),
        prices,
        _distribution(per_model_distributions=members),
        instrument_id="AAA",
        decision_time=prices["date"].iloc[10],
        settings=_settings(minimum=2),
    )


def test_l06_4_calibration_labels_the_band_basis_and_the_widening_scope() -> None:
    calibrated = _ensemble_calibration()
    evidence = calibrated["conformal_calibration"]
    assert evidence["status"] == "calibrated", evidence
    assert evidence["nonconformity_band_basis"] == "median_of_member_bands"
    assert evidence["widening_scope"] == "one_adjustment_from_the_q10_q90_band_applied_to_every_level"
    assert evidence["adjustment"] == 0.0  # the stored bands cover every outcome: the quantiles stay as they were
    for field, value in _distribution().items():
        if field.endswith("_return"):
            assert calibrated[field] == pytest.approx(value, abs=1e-12)


def _long_prices(sessions: int = 3700, instruments: int = 4) -> pd.DataFrame:
    rng = np.random.default_rng(11)
    days = pd.bdate_range("2005-01-03", periods=sessions)
    return pd.concat(
        [
            pd.DataFrame(
                {"etf_id": f"E{index}", "date": days, "adjusted_close": 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.01, sessions)))}
            )
            for index in range(instruments)
        ],
        ignore_index=True,
    )


def _toto_promotion(prices: pd.DataFrame, step: int):
    from etf_cockpit.core.config import ModelPromotionSettings
    from etf_cockpit.models.model_promotion import evaluate_model_promotions
    from tests.test_work_q_promotion import _forecasts as promotion_forecasts

    sessions = pd.DatetimeIndex(sorted(prices["date"].unique()))
    origins = [sessions[10 + step * index].date().isoformat() for index in range(60)]
    history = promotion_forecasts(prices, {"toto": origins})
    history["created_at"] = (pd.Timestamp(origins[0]) - pd.Timedelta(days=3)).isoformat()
    return evaluate_model_promotions(history, prices, prices["date"].max().date(), ModelPromotionSettings())["toto"]


def test_l06_5_promotion_evidence_publishes_the_independent_origin_count() -> None:
    prices = _long_prices()
    overlapping = _toto_promotion(prices, step=1)
    spaced = _toto_promotion(prices, step=60)
    assert overlapping.forecast_origins == 60 and spaced.forecast_origins == 60
    assert overlapping.independent_origins == 1
    assert spaced.independent_origins == 60
    assert overlapping.state == spaced.state  # the status is not changed by the count
    assert "independent_origins" in __import__("etf_cockpit.models.model_promotion", fromlist=["x"]).PROMOTION_COLUMNS


# ----- T-L09 -------------------------------------------------------------------------------------------


def _decile_quantiles(deciles: list[float]) -> np.ndarray:
    return np.asarray(deciles, dtype=float).reshape(9, 1, 1, 1)


def test_l09_1_toto_deciles_must_not_decrease() -> None:
    unordered = [-0.03, -0.01, -0.02, 0.0, 0.01, 0.02, 0.03, 0.04, 0.05]
    with pytest.raises(ValueError, match="decreasing"):
        toto_quantiles_to_log_return_results(
            quantiles=_decile_quantiles(unordered), horizons=[1], etf_id="A",
            forecast_date=date(2025, 1, 9), run_id="r", model_version="m",
        )
    (flat,) = toto_quantiles_to_log_return_results(
        quantiles=_decile_quantiles([0.01] * 9), horizons=[1], etf_id="A",
        forecast_date=date(2025, 1, 9), run_id="r", model_version="m",
    )
    assert flat.q10_return == flat.q90_return == 0.01
    ordered = toto_quantiles_to_log_return_results(
        quantiles=_decile_quantiles([-0.04, -0.03, -0.02, -0.01, 0.0, 0.01, 0.02, 0.03, 0.04]), horizons=[1],
        etf_id="A", forecast_date=date(2025, 1, 9), run_id="r", model_version="m",
    )
    assert ordered[0].q10_return == -0.04 and ordered[0].q90_return == 0.04


def test_l09_2_adapters_report_no_excess_return_without_a_benchmark() -> None:
    from etf_cockpit.models.timesfm_adapter import timesfm_level_forecast_to_results

    (toto,) = toto_quantiles_to_log_return_results(
        quantiles=_exp_deciles(1), horizons=[1], etf_id="A",
        forecast_date=date(2025, 1, 9), run_id="r", model_version="m",
    )
    deciles = [80.0, 90.0, 95.0, 100.0, 105.0, 110.0, 120.0, 140.0, 180.0]
    (timesfm,) = timesfm_level_forecast_to_results(
        mean_predictions=[[120.0]], quantile_predictions=[[deciles]], last_value=100.0, horizons=[1],
        etf_id="A", forecast_date=date(2026, 1, 2), run_id="r", model_version="v",
    )
    for result in (toto, timesfm):
        assert result.expected_excess_return is None
        assert result.expected_return == result.q50_return


def _flat_or_trending(last_bar: date, prices: list[float] | None = None) -> pd.Series:
    index = pd.bdate_range(end=pd.Timestamp(last_bar), periods=100)
    return pd.Series(prices if prices is not None else [100.0] * 100, index=index)


def test_l09_3_baseline_keeps_the_date_of_the_last_observed_bar() -> None:
    from etf_cockpit.models.baseline_models import baseline_forecast

    series = _flat_or_trending(date(2026, 12, 7), list(100 * np.exp(np.cumsum(0.001 + 0.01 * np.sin(np.arange(100))))))
    results = baseline_forecast("A", series, [20], date(2026, 12, 9), "r")
    assert [row.forecast_date for row in results] == [date(2026, 12, 7)]  # pinned (AUD-035.c)


def test_l09_4_baseline_has_no_probability_at_zero_volatility() -> None:
    from etf_cockpit.models.baseline_models import baseline_forecast

    (flat,) = baseline_forecast("A", _flat_or_trending(date(2026, 12, 7)), [20], date(2026, 12, 7), "r")
    assert flat.forecast_vol == 0.0
    assert flat.heuristic_probability_positive is None
    rising = pd.Series(
        list(100 * np.exp(np.cumsum(0.001 + 0.01 * np.sin(np.arange(100))))), index=_flat_or_trending(date(2026, 12, 7)).index
    )
    (moving,) = baseline_forecast("A", rising, [20], date(2026, 12, 7), "r")
    assert moving.forecast_vol > 0 and 0.0 < moving.heuristic_probability_positive < 1.0
