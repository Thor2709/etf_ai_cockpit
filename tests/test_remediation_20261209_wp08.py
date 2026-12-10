"""Remediation 2026-12-09, work package WP08: statistical validity of the validation protocol.

Expected values come from the Rust oracles of the audit (``oracles/E/e_exact.rs``, ids OE-..), not
from the code under test. Task ids: T-E01a (E01-*, E07-2), T-E03a (E03-*), T-E04 (E04-*), T-E05a (E05-*, E07-3).
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from etf_cockpit.validation.protocol import ValidationSpec

SERIES_A = [0.021, -0.013, 0.034, 0.008, -0.027, 0.015, 0.042, -0.006, 0.019, -0.031, 0.027, 0.011]
SERIES_B = [0.030, 0.012, 0.025, 0.018, 0.004, 0.022, 0.035, 0.009, 0.027, 0.001, 0.031, 0.016]
SERIES_B2 = [value - 0.004 for value in SERIES_B]
SERIES_D = [0.004, -0.006, 0.009, 0.001, -0.008, 0.005, 0.007, -0.003, 0.002, -0.007, 0.006, 0.002]
SERIES_G = [0.010, 0.022, 0.004, 0.018, 0.027, 0.013, -0.004, 0.006, -0.009, 0.011, 0.019, 0.003]
SERIES_W = [0.01 * math.sin(0.55 * i) + 0.004 * (((7 * i) % 5) - 2) / 2 for i in range(24)]


def _spec(**changes: object) -> ValidationSpec:
    options: dict[str, object] = {"n_splits": 3, "test_size": 10, "final_test_size": 10, "horizon": 1}
    options.update(changes)
    return ValidationSpec(**options)  # type: ignore[arg-type]


# ----- T-E01a: one inference of a mean ------------------------------------------------------------

def test_e01_1_canonical_inference_matches_the_oracle() -> None:
    from etf_cockpit.validation.inference import mean_inference

    g = mean_inference(SERIES_G)
    assert g.status == "available" and g.observations == 12
    assert g.mean == pytest.approx(0.010000000000, abs=1e-9)
    assert g.autocorrelation == pytest.approx(0.167602996255, abs=1e-9)
    assert g.variance_factor == pytest.approx(1.402699662542, abs=1e-9)
    assert g.standard_error == pytest.approx(0.003638768293, abs=1e-9)
    assert g.degrees_of_freedom == pytest.approx(7.554931836, abs=1e-9)
    assert g.lower(0.95) == pytest.approx(0.003181495231, abs=1e-9)
    assert g.upper(0.95) == pytest.approx(0.016818504769, abs=1e-9)
    assert g.p_value() == pytest.approx(0.013267787561, abs=1e-8)
    a = mean_inference(SERIES_A)
    assert a.variance_factor == pytest.approx(1.0, abs=1e-12)
    assert a.degrees_of_freedom == pytest.approx(11.0, abs=1e-9)
    assert a.lower(0.95) == pytest.approx(-0.003696238200, abs=1e-9)


def test_e01_2_availability() -> None:
    from etf_cockpit.validation.inference import mean_inference

    short = mean_inference([0.01, 0.02, -0.01, 0.0, 0.03, 0.01, 0.02, -0.02])
    assert (short.status, short.reason) == ("unavailable", "at_least_9_observations_required")
    nan = mean_inference([0.01, 0.02, -0.01, 0.0, 0.03, 0.01, 0.02, -0.02, float("nan")])
    assert (nan.status, nan.reason) == ("unavailable", "non_finite_value")
    flat = mean_inference([0.01] * 9)
    assert (flat.status, flat.reason) == ("unavailable", "zero_variance")
    empty = mean_inference([])
    assert (empty.status, empty.reason) == ("unavailable", "at_least_9_observations_required")


def test_e01_3_paired_mean_inference_uses_non_overlapping_labels() -> None:
    from etf_cockpit.validation.inference import mean_inference
    from etf_cockpit.validation.protocol import _paired_mean_inference

    rng = np.random.default_rng(3)
    spec = _spec(horizon=20)
    short = _paired_mean_inference(rng.normal(0.001, 0.01, 120), spec, paired_with="baseline")
    assert short["status"] == "unavailable" and short["independent_observations"] == 6
    assert "lower_5" not in short and "p_value" not in short
    values = rng.normal(0.001, 0.01, 180)
    result = _paired_mean_inference(values, spec, paired_with="baseline")
    expected = mean_inference(values[::20])
    assert result["status"] == "available"
    assert result["observations"] == 180 and result["independent_observations"] == 9
    assert result["paired_with"] == "baseline"
    assert result["mean"] == pytest.approx(expected.mean)
    assert result["standard_error"] == pytest.approx(expected.standard_error)
    assert result["degrees_of_freedom"] == pytest.approx(expected.degrees_of_freedom)
    assert result["variance_factor"] == pytest.approx(expected.variance_factor)
    assert result["lower_5"] == pytest.approx(expected.lower(0.95))
    assert result["upper_95"] == pytest.approx(expected.upper(0.95))
    assert result["p_value"] == pytest.approx(expected.p_value())
    assert "repetitions" not in result and "block_size" not in result and "seed" not in result


def test_e01_4_autocorrelation_is_capped() -> None:
    from etf_cockpit.validation.inference import mean_inference

    w = mean_inference(SERIES_W)
    assert w.observations == 24
    assert w.autocorrelation == pytest.approx(0.7, abs=1e-12)
    assert w.variance_factor == pytest.approx(5.666666666667, abs=1e-9)
    assert w.degrees_of_freedom == pytest.approx(3.235294118, abs=1e-8)
    assert w.standard_error == pytest.approx(0.003746361832, abs=1e-8)
    assert w.lower(0.95) == pytest.approx(-0.008624540440, abs=1e-8)


def test_e01_5_calibration_on_short_ar1_series() -> None:
    from etf_cockpit.validation.inference import mean_inference

    rng = np.random.default_rng(20261209)
    sets, rows, warm = 4000, 27, 100
    noise = rng.standard_normal((sets, warm + rows))
    series = np.empty_like(noise)
    series[:, 0] = noise[:, 0]
    for column in range(1, warm + rows):
        series[:, column] = 0.3 * series[:, column - 1] + noise[:, column]
    rejections = sum(mean_inference(row).lower(0.95) > 0 for row in series[:, warm:])
    assert rejections / sets <= 0.075


def test_e01_6_overlapping_labels_calibration() -> None:
    from etf_cockpit.validation.protocol import _paired_mean_inference

    rng = np.random.default_rng(20261209)
    spec = _spec(horizon=20)
    sets = 2000
    rows = rng.standard_normal((sets, 519))
    sums = np.cumsum(rows, axis=1)
    padded = np.concatenate([np.zeros((sets, 1)), sums], axis=1)
    labels = padded[:, 20:] - padded[:, :-20]  # 500 labels, each the sum of 20 rows
    assert labels.shape == (sets, 500)
    rejections = 0
    for row in labels:
        result = _paired_mean_inference(row, spec, paired_with="baseline")
        rejections += result["status"] == "available" and result["lower_5"] > 0
    assert rejections / sets <= 0.065


def test_e07_2_the_interval_is_labelled_one_sided() -> None:
    from etf_cockpit.validation.protocol import _paired_mean_inference

    values = np.random.default_rng(5).normal(0.002, 0.01, 40)
    result = _paired_mean_inference(values, _spec(horizon=1), paired_with="baseline")
    assert result["status"] == "available"
    assert result["confidence_level"] == 0.95 and result["sidedness"] == "one_sided"
    assert result["upper_95"] - result["mean"] == pytest.approx(result["mean"] - result["lower_5"], abs=1e-12)


def test_e07_2_training_centre_text_names_the_one_sided_bound() -> None:
    import pandas as pd

    from etf_cockpit.app.pages import training_centre

    dates = pd.date_range("2025-01-01", periods=400)
    prices = pd.DataFrame({"date": dates, "etf_id": "AAA", "adjusted_close": [100 + index * 0.2 for index in range(400)]})
    panel = training_centre._validation_panel(None, prices)

    def texts(control: object):
        value = getattr(control, "value", None)
        if isinstance(value, str):
            yield value
        content = getattr(control, "content", None)
        if content is not None:
            yield from texts(content)
        for child in getattr(control, "controls", ()) or ():
            yield from texts(child)

    joined = "\n".join(texts(panel))
    assert "one-sided 95 % lower bound" in joined
    assert " CI " not in joined


def test_e01_protocol_version_is_v2() -> None:
    from etf_cockpit.validation.protocol import VALIDATION_PROTOCOL_VERSION

    assert VALIDATION_PROTOCOL_VERSION == "validation-protocol.v2"


# ----- shared helpers of the later tasks -----------------------------------------------------------

def _registered(root, scores, spec, **options):
    import hashlib
    from datetime import date, timedelta

    from etf_cockpit.application.validation import evaluate_registered_trials
    from etf_cockpit.features.training_centre import LocalTrainingRegistry

    registry = LocalTrainingRegistry(root)
    experiment = registry.create_experiment("wp08", experiment_id="experiment-wp08")
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()  # noqa: E731
    registry.create_run(str(experiment["experiment_id"]), run_id="run", dataset_hash=digest("data"),
                        feature_hash=digest("f"), code_hash=digest("c"), environment_hash=digest("e"))
    n = len(next(iter(scores.values())))
    return evaluate_registered_trials(root, "run", scores, spec=spec,
                                      date_labels=[date(2025, 1, 1) + timedelta(days=i) for i in range(n)], **options)


SHARPES_ABD = [0.359133940826, 1.738076869776, 0.174317928887]  # per period, oracle OE-03d


# ----- T-E03a: deflated Sharpe ratio ---------------------------------------------------------------

def test_e03_1_published_formula_matches_the_paper_example() -> None:
    from etf_cockpit.validation.protocol import deflated_sharpe_probability

    sharpe = 2.5 / math.sqrt(250)
    value = deflated_sharpe_probability(sharpe, -3.0, 10.0, 1250, 0.5 / 250, 100)
    assert value == pytest.approx(0.900397, abs=1e-6)
    assert deflated_sharpe_probability(sharpe, 0.0, 3.0, 1250, 0.5 / 250, 100) == pytest.approx(0.942771, abs=1e-6)


def test_e03_2_deflated_sharpe_on_the_oracle_fixture() -> None:
    from etf_cockpit.validation.protocol import _deflated_sharpe

    assert _deflated_sharpe(np.array(SERIES_B), 3, 12, SHARPES_ABD) == pytest.approx(0.990224695675, abs=1e-9)


def test_e03_3_minimum_of_nine_non_overlapping_labels(tmp_path) -> None:
    from etf_cockpit.validation.protocol import _deflated_sharpe

    assert _deflated_sharpe(np.array(SERIES_B[:8]), 3, 12, SHARPES_ABD) is None
    rng = np.random.default_rng(7)
    baseline = rng.normal(0.0005, 0.01, 220)
    scores = {"baseline": baseline, "candidate": baseline + rng.normal(0.001, 0.003, 220), "other": rng.normal(0.0, 0.01, 220)}
    spec = _spec(n_splits=3, test_size=40, final_test_size=20, horizon=20, periods_per_year=12)
    report = _registered(tmp_path, scores, spec)
    assert report.deflated_sharpe is None
    assert report.uncertainty["unavailable_reasons"]["deflated_sharpe"] == "deflated_sharpe_needs_9_non_overlapping_observations"
    assert report.uncertainty["deflated_sharpe_basis"]["observations"] == 6


def test_e03_4_the_basis_and_the_assumption_are_published(tmp_path) -> None:
    rng = np.random.default_rng(8)
    baseline = rng.normal(0.0005, 0.01, 150)
    scores = {"baseline": baseline, "candidate": baseline + rng.normal(0.001, 0.003, 150), "other": rng.normal(0.0, 0.01, 150)}
    spec = _spec(n_splits=3, test_size=30, final_test_size=10, horizon=5, periods_per_year=52)
    report = _registered(tmp_path, scores, spec)
    assert report.deflated_sharpe is not None
    assert report.uncertainty["deflated_sharpe_basis"] == {
        "observations": 18, "stride": 5, "trials": 3,
        "trial_count_basis": "registered_trials_no_dependence_discount",
        "assumption": "non_overlapping_labels_are_serially_independent",
    }


# ----- T-E04: promotion thresholds -----------------------------------------------------------------

def test_e04_1_the_gate_reads_the_selected_q_value() -> None:
    from etf_cockpit.validation.protocol import _by_adjusted, promotion_threshold_checks

    assert promotion_threshold_checks(0.97, 0.1, 0.11)["false_discovery_rate"] is False
    assert promotion_threshold_checks(0.97, 0.1, 0.10)["false_discovery_rate"] is True
    assert _by_adjusted([0.04, 0.001, 0.2]) == pytest.approx([0.11, 0.0055, 0.3666667], abs=1e-7)


def test_e04_2_adjusted_values_keep_identity_and_ties() -> None:
    from etf_cockpit.validation.protocol import _by_adjusted

    expected = [0.0083333, 0.0833333, 0.5555556, 1.0]
    assert _by_adjusted([0.001, 0.02, 0.2, 0.8]) == pytest.approx(expected, abs=1e-7)
    order = [2, 0, 3, 1]
    shuffled = _by_adjusted([[0.001, 0.02, 0.2, 0.8][i] for i in order])
    assert shuffled == pytest.approx([expected[i] for i in order], abs=1e-7)
    tied = _by_adjusted([0.01, 0.01, 0.5])
    assert tied[0] == tied[1]


@pytest.mark.parametrize("q_value", [None, float("nan")])
def test_e04_3_a_missing_selected_q_value_fails_the_check(q_value) -> None:
    from etf_cockpit.validation.protocol import evaluate_trials, promotion_threshold_checks

    checks = promotion_threshold_checks(0.97, 0.1, q_value)
    assert checks == {"deflated_sharpe": True, "probability_of_backtest_overfitting": True, "false_discovery_rate": False}
    rng = np.random.default_rng(1)
    baseline = rng.normal(0, 0.01, 80)
    report = evaluate_trials({"baseline": baseline, "candidate": baseline + rng.normal(0.01, 0.002, 80)}, spec=_spec())
    failed = [warning for warning in report.warnings if warning.startswith("promotion_threshold_failed:")]
    assert failed and "false_discovery_rate" in failed[0]
    assert report.promotion_eligible is False


def test_e04_4_the_protocol_applies_the_thresholds(tmp_path, monkeypatch) -> None:
    from etf_cockpit.validation import protocol

    rng = np.random.default_rng(21)
    baseline = rng.normal(0.0, 0.01, 80)
    candidate = baseline + rng.normal(0.01, 0.002, 80)
    candidate[-10:] = baseline[-10:] + 0.02
    scores = {"baseline": baseline, "candidate": candidate}
    spec = _spec(periods_per_year=12)
    options = dict(frozen_candidate_id="candidate", predeclared_comparator_ids=("baseline",), holdout_id="wp08-e04")

    def run(root, dsr, pbo, q):
        monkeypatch.setattr(protocol, "_deflated_sharpe", lambda *args, **kwargs: dsr)
        monkeypatch.setattr(protocol, "_pbo_probability", lambda *args, **kwargs: (pbo, None))
        monkeypatch.setattr(protocol, "_by_adjusted", lambda p_values: [q] * len(p_values))
        return _registered(root, scores, spec, **options)

    passing = run(tmp_path / "pass", 0.97, 0.10, 0.05)
    assert passing.promotion_eligible is True  # control: every other condition is true
    failing = run(tmp_path / "fail", 0.10, 0.90, 0.80)
    assert failing.promotion_eligible is False
    assert any(
        warning == "promotion_threshold_failed:deflated_sharpe,probability_of_backtest_overfitting,false_discovery_rate"
        for warning in failing.warnings
    )
    assert failing.uncertainty["promotion_thresholds"] == protocol.PROMOTION_THRESHOLDS
    assert failing.uncertainty["promotion_threshold_checks"] == {
        "deflated_sharpe": False, "probability_of_backtest_overfitting": False, "false_discovery_rate": False,
    }


def test_e04_5_the_tuner_uses_the_protocol_thresholds(tmp_path) -> None:
    from test_gap_262 import DEFAULTS, PLANTED, _registry  # same fixtures as the tuner tests

    from etf_cockpit.validation import optimisation
    from etf_cockpit.validation.optimisation import run_walk_forward_tuning, synthetic_tuning_fixture
    from etf_cockpit.validation.protocol import PROMOTION_THRESHOLDS

    assert not hasattr(optimisation, "_GATE_MAX_FDR")
    registry, _ = _registry(tmp_path)
    dates, evaluate = synthetic_tuning_fixture(registry, PLANTED, n_samples=500, noise=0.02)
    proposal = run_walk_forward_tuning(tmp_path / "store", "plant", registry, evaluate, dates, data_provenance="synthetic", defaults=DEFAULTS)
    thresholds = proposal.out_of_sample["thresholds"]
    assert {key: thresholds[key] for key in PROMOTION_THRESHOLDS} == PROMOTION_THRESHOLDS
    assert "useful_edge_per_year" in thresholds and "useful_edge_units" in thresholds
    assert proposal.out_of_sample["selection_statistic"] == "mean_of_validation_scores"  # E07-3, tuner output


# ----- T-E05a: family-adjusted bound ---------------------------------------------------------------

def _family_report(selected_difference, *, others: int = 8, **options):
    """Twelve validation rows (rows 4 to 15 of 20) with the given paired difference for the selected trial."""
    from etf_cockpit.validation.protocol import _evaluate_trials

    baseline = np.zeros(20)
    chosen = baseline.copy()
    chosen[4:16] = selected_difference
    scores = {"baseline": baseline, "selected": chosen}
    scores.update({f"weak{index}": baseline - 0.01 for index in range(others)})
    spec = _spec(n_splits=3, test_size=4, final_test_size=4)
    return _evaluate_trials(scores, spec=spec, **options)


def test_e05_1_family_adjusted_bound_of_the_selected_trial() -> None:
    strong = _family_report(SERIES_B2, others=7)  # baseline, selected and 7 weak trials: 9 trials, 8 against the baseline
    assert strong.selected_trial_id == "selected" and strong.total_trial_count == 9
    u = strong.uncertainty
    assert u["family_size"] == 8
    assert u["lower_5"] == pytest.approx(0.009449702553, abs=1e-8)
    assert u["lower_5_family_adjusted"] == pytest.approx(0.005677449689, abs=1e-8)
    assert u["p_value_family_adjusted"] == pytest.approx(0.002343962660, abs=1e-8)
    assert "promotion_evidence_insufficient_or_unstable" not in strong.warnings
    weak = _family_report(SERIES_G, others=7)
    assert weak.uncertainty["lower_5"] == pytest.approx(0.003181495231, abs=1e-8)
    assert weak.uncertainty["lower_5_family_adjusted"] == pytest.approx(-0.001856154844, abs=1e-8)
    assert "promotion_evidence_insufficient_or_unstable" in weak.warnings


def test_e05_2_family_size_counts_prior_and_external_trials() -> None:
    one = _family_report(SERIES_B2, others=0)
    u = one.uncertainty
    assert u["family_size"] == 1
    assert u["lower_5_family_adjusted"] == pytest.approx(u["lower_5"], abs=1e-15)
    assert u["p_value_family_adjusted"] == pytest.approx(u["p_value"], abs=1e-15)
    prior = {"p1": np.zeros(20) - 0.02, "p2": np.zeros(20) - 0.03}
    many = _family_report(SERIES_B2, others=0, prior_trial_scores=prior, external_trial_count=1)
    assert many.total_trial_count == 5 and many.uncertainty["family_size"] == 4


def test_e05_5_and_e07_3_labels_of_the_trial_count_and_the_selection_statistic() -> None:
    from etf_cockpit.validation.optimisation import OptimisationSummary

    u = _family_report(SERIES_B2, others=3).uncertainty
    assert u["trial_count_basis"] == "registered_trials_no_dependence_discount"
    assert u["selection_statistic"] == "mean_of_validation_scores"
    summary = OptimisationSummary(
        run_id="r", status="completed", trial_count=3, completed_count=3, pruned_count=0, failed_count=0,
        cancelled_count=0, best_trial_id="t", best_score=1.0, baseline_score=0.0, effective_independent_trial_count=3.0,
        parameter_importance={}, peak_memory_mb=1.0, elapsed_seconds=1.0, stop_reason="done",
    )
    assert summary.to_dict()["trial_count_basis"] == "all_rows_no_dependence_discount"


def test_a_trial_identical_to_the_baseline_gets_p_one_not_an_unavailable_family(tmp_path) -> None:
    rng = np.random.default_rng(31)
    baseline = rng.normal(0.0, 0.01, 80)
    scores = {"baseline": baseline, "same": baseline.copy(), "better": baseline + rng.normal(0.01, 0.002, 80)}
    report = _registered(tmp_path, scores, _spec(periods_per_year=12))
    assert report.false_discovery_rate is not None
    assert report.uncertainty["false_discovery_q_values"]["same"] == 1.0
