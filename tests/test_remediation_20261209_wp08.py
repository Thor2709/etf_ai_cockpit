"""Remediation 2026-12-09, work package WP08: statistical validity of the validation protocol.

Expected values come from the Rust oracles of the audit (``oracles/E/e_exact.rs``, ids OE-..), not
from the code under test. Task ids: T-E01a (E01-*, E07-2), T-E03a (E03-*), T-E04 (E04-*), T-E05a (E05-*, E07-3), T-L04a/b (L04-1..7),
T-E01b (E01-7), T-L02 (L02-*), T-L03 (L03-*), T-L04c (L04-8..10).
"""

from __future__ import annotations

import math
from datetime import date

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
        # T-L03 (AUD-029.b, AUD-029.e): the exact-dict pin gets the two new basis keys; the other values are unchanged.
        "stride_phase": 0, "annualisation": "none_ratio_per_label",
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
        monkeypatch.setattr(protocol, "_pbo_probability", lambda *args, **kwargs: (pbo, None, None))  # T-L02 (AUD-028): a third value, the split basis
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


# ----- T-L04a: the final test is read only after the development checks pass -----------------------

def _gate_run(root, *, run_id="gate"):
    import hashlib
    from etf_cockpit.features.training_centre import LocalTrainingRegistry

    registry = LocalTrainingRegistry(root)
    experiment = registry.create_experiment("wp08-l04", experiment_id="experiment-wp08-l04")
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()  # noqa: E731
    registry.create_run(str(experiment["experiment_id"]), run_id=run_id, dataset_hash=digest("data"),
                        feature_hash=digest("f"), code_hash=digest("c"), environment_hash=digest("e"))
    return registry


def _gate_options(**changes: object) -> dict[str, object]:
    from datetime import date, timedelta

    options: dict[str, object] = {
        "spec": _spec(), "date_labels": [date(2025, 1, 1) + timedelta(days=i) for i in range(80)],
        "frozen_candidate_id": "a", "predeclared_comparator_ids": ("baseline",), "holdout_id": "h1",
    }
    options.update(changes)
    return options


def test_l04_1_the_registry_reads_the_final_test_only_when_the_gate_accepts(tmp_path) -> None:
    registry = _gate_run(tmp_path)
    scores = {"baseline": np.full(80, 0.01), "a": np.full(80, 0.02)}
    refused = registry.evaluate_validation_trials("gate", scores, holdout_gate=lambda report: False, **_gate_options())
    assert registry.list_validation_holdout_uses() == ()
    assert refused.holdout_status == "unavailable" and "development_gate_not_passed" in refused.warnings
    assert refused.final_test_score is None and all(row.final_test_score is None for row in refused.trials)
    accepted = registry.evaluate_validation_trials("gate", scores, holdout_gate=lambda report: True, **_gate_options())
    uses = registry.list_validation_holdout_uses()
    assert len(uses) == 1 and uses[0]["reused"] is False
    assert accepted.holdout_status == "scored" and accepted.final_test_score == pytest.approx(0.02)


def test_l04_2_the_gate_receives_a_report_without_final_test_values(tmp_path) -> None:
    registry = _gate_run(tmp_path)
    final = np.zeros(80)
    final[-10:] = 1e6
    scores = {"baseline": np.full(80, 0.01), "a": np.full(80, 0.02) + final}
    seen = []

    def gate(report) -> bool:
        seen.append(report)
        return False

    registry.evaluate_validation_trials("gate", scores, holdout_gate=gate, **_gate_options())
    assert len(seen) == 1
    assert seen[0].final_test_score is None and all(row.final_test_score is None for row in seen[0].trials)
    assert seen[0].holdout_status != "scored"


# ----- tuner helpers (L04-3 to L04-6) --------------------------------------------------------------

def _tuner_setup(horizon: int = 1):
    from dataclasses import replace

    from etf_cockpit.validation.tuning_registry import DEFAULT_REGISTRY_PATH, load_tuning_registry
    from tests.test_tuner_null_gate import _dates

    registry = load_tuning_registry(DEFAULT_REGISTRY_PATH)
    defaults = replace(registry.defaults, split=replace(registry.defaults.split, horizon=horizon))
    return registry, defaults, _dates(480)


_PLANTED_SHAPE = {"level": 6.0, "scale": 4.0}


def _planted_target(registry) -> dict[str, float]:
    return dict(registry.current_values()) | {"score.etf.headline.risk": 0.4583, "score.etf.headline.liquidity_cost": 0.2417}


def _tuner_run(root, name, registry, defaults, dates, *, target=None, provenance="synthetic", cutoffs=None, **shape):
    from etf_cockpit.validation.optimisation import run_walk_forward_tuning
    from tests.test_tuner_null_gate import _objective

    evaluate = _objective(0, len(dates), registry, target, **shape)
    return run_walk_forward_tuning(root, name, registry, evaluate, dates, data_provenance=provenance,
                                   defaults=defaults, model_cutoffs=cutoffs)


def test_l04_3_the_tuner_seals_the_final_test_until_the_development_checks_pass(tmp_path) -> None:
    from etf_cockpit.features.training_centre import LocalTrainingRegistry

    registry, defaults, dates = _tuner_setup()
    noise = _tuner_run(tmp_path, "noise-0", registry, defaults, dates)
    assert noise.out_of_sample is not None and noise.out_of_sample["selected_trial_id"] != "baseline"
    assert noise.decision == "keep_current" and noise.reasons == ("development_checks_not_passed",)
    assert noise.out_of_sample["final_test"] == "sealed_development_checks_not_passed"
    assert LocalTrainingRegistry(tmp_path).list_validation_holdout_uses() == ()
    planted = _tuner_run(tmp_path, "planted-0", registry, defaults, dates, target=_planted_target(registry), **_PLANTED_SHAPE)
    assert planted.decision == "propose_change"
    assert planted.out_of_sample["holdout_status"] == "scored"
    uses = LocalTrainingRegistry(tmp_path).list_validation_holdout_uses()
    assert len(uses) == 1 and uses[0]["reused"] is False


# ----- T-L04b: actionable flag, unit and guard labels, refinement in value order -------------------

def test_l04_4_actionable_needs_promotion_grade_evidence(tmp_path) -> None:
    from etf_cockpit.validation.optimisation import render_tuning_report

    registry, defaults, dates = _tuner_setup()
    target = _planted_target(registry)
    synthetic = _tuner_run(tmp_path / "s", "planted", registry, defaults, dates, target=target, **_PLANTED_SHAPE)
    assert synthetic.decision == "propose_change"
    assert synthetic.to_dict()["actionable"] is False
    assert "- Actionable: no" in render_tuning_report(synthetic)
    cutoffs = {model: date(2000, 1, 1) for model in registry.models_in_scope()}
    market = _tuner_run(tmp_path / "m", "planted", registry, defaults, dates, target=target, provenance="market",
                        cutoffs=cutoffs, **_PLANTED_SHAPE)
    assert market.decision == "propose_change" and market.evidence["promotion_evidence_eligible"] is True
    assert market.to_dict()["actionable"] is True
    assert "- Actionable: yes" in render_tuning_report(market)
    noise = _tuner_run(tmp_path / "n", "noise", registry, defaults, dates)
    assert noise.decision == "keep_current" and noise.to_dict()["actionable"] is False
    assert "- Actionable: no" in render_tuning_report(noise)


def test_l04_5_the_edge_and_the_penalty_are_published_in_yearly_units(tmp_path) -> None:
    registry, defaults, dates = _tuner_setup()
    proposal = _tuner_run(tmp_path, "planted", registry, defaults, dates, target=_planted_target(registry), **_PLANTED_SHAPE)
    oos = proposal.out_of_sample
    assert oos is not None and proposal.candidate is not None
    periods_per_year = (len(dates) - 1) * 365.25 / (dates[-1] - dates[0]).days
    horizon = defaults.split.horizon
    mean_margin = oos["paired_inference"]["mean"]
    distance = registry.distance_from_current(proposal.candidate)
    assert oos["annualised_edge"] == pytest.approx(mean_margin * periods_per_year / horizon, abs=1e-12)
    assert oos["change_penalty_per_year"] == pytest.approx(defaults.guards.change_penalty * distance * periods_per_year / horizon, abs=1e-12)
    assert oos["annualised_edge"] + oos["change_penalty_per_year"] == pytest.approx(oos["annualised_edge_before_penalty"], abs=1e-12)
    assert oos["annualisation_basis"] == "mean_margin_per_label_times_rows_per_year_over_horizon_rows"
    assert 0.02 * 0.25 * 252 / 20 == pytest.approx(0.063)  # the example of the record: 6.3 % a year at distance 0.25


def test_l04_6_the_block_win_fraction_is_labelled_descriptive(tmp_path) -> None:
    registry, defaults, dates = _tuner_setup()
    proposal = _tuner_run(tmp_path, "planted", registry, defaults, dates, target=_planted_target(registry), **_PLANTED_SHAPE)
    assert proposal.out_of_sample["block_win_fraction_basis"] == "descriptive_not_a_gate"
    assert proposal.guards["min_block_win_fraction_enforced"] is False
    assert "win_fraction" not in proposal.out_of_sample["checks"]


@pytest.mark.parametrize("seed", range(50))
def test_l04_7_refinement_steps_in_value_order(seed) -> None:
    from etf_cockpit.validation.optimisation import _refined_parameters
    from etf_cockpit.validation.tuning_registry import TunableParameter

    point = TunableParameter("k", "f.yaml", ("k",), 0.1, 0.9, 0.2, 0.5)
    assert point.grid() == (0.5, 0.1, 0.3, 0.7, 0.9)  # current first: unchanged
    values = {"k": (0.5, 0.1, 0.9, 0.3, 0.7)}

    def best(at: float):
        return {"t": {"trial_id": "t", "status": "completed", "score": 1.0, "parameters": {"k": at}}}

    assert _refined_parameters(values, best(0.5), seed, 1)["k"] in (0.3, 0.7)
    assert _refined_parameters(values, best(0.9), seed, 1)["k"] == 0.7
    assert _refined_parameters(values, best(0.1), seed, 1)["k"] == 0.3


# ----- T-E09: walk-forward splits state and pin their purge and embargo ----------------------------

def _accepted_splits():
    import itertools

    from etf_cockpit.validation.protocol import build_walk_forward_splits

    for n_splits, test_size, horizon, embargo, expanding, strict in itertools.product(
        (2, 3, 5), (5, 12, 20), (1, 5, 20), (0, 2, 5), (True, False), (False, True),
    ):
        spec = ValidationSpec(n_splits=n_splits, test_size=test_size, horizon=horizon, embargo=embargo,
                              final_test_size=20, expanding=expanding, train_size=None if expanding else 60)
        try:
            folds = build_walk_forward_splits(400, spec, strict_label_purge=strict)
        except ValueError:
            continue
        yield spec, strict, folds


def test_e09_1_no_training_label_reaches_the_validation_block() -> None:
    seen = 0
    for spec, strict, folds in _accepted_splits():
        seen += 1
        previous_end = -1
        for fold in folds:
            first = min(fold.validation_indices)
            blocked = set(fold.purged_indices) | set(fold.embargoed_indices) | set(fold.validation_indices)
            assert fold.train_indices and max(fold.train_indices) + spec.horizon <= first
            assert not blocked.intersection(fold.train_indices)
            assert first > previous_end  # folds are in time order
            previous_end = max(fold.validation_indices)
    assert seen > 100


def test_e09_2_an_embargoed_row_trains_a_later_fold_only_with_complete_labels() -> None:
    for spec, strict, folds in _accepted_splits():
        for fold, later in zip(folds, folds[1:]):
            first = min(later.validation_indices)
            for row in set(fold.embargoed_indices).intersection(later.train_indices):
                assert row + spec.horizon <= first
        if strict:
            assert max(folds[-1].validation_indices) + spec.horizon < 400 - spec.final_test_size


# ----- T-S02a: inference protocol S-02, pure functions ---------------------------------------------

def test_s02_constants() -> None:
    from etf_cockpit.validation.inference import LEVEL, POWER, S02_VERSION

    assert (S02_VERSION, LEVEL, POWER) == ("s02-inference-v1", 0.95, 0.80)


def test_s02_1_two_benchmarks_not_supported() -> None:
    from etf_cockpit.validation.inference import evaluate_claim

    claim = evaluate_claim({"VWCE": SERIES_A, "VUSA": SERIES_B})
    assert claim["benchmarks"]["VWCE"]["lower"] == pytest.approx(-0.003696238200, abs=1e-9)
    assert claim["benchmarks"]["VUSA"]["lower"] == pytest.approx(0.013449702553, abs=1e-9)
    assert claim["joint_lower"] == pytest.approx(-0.003696238200, abs=1e-9)
    assert claim["joint_p"] == pytest.approx(0.119664485381, abs=1e-9)
    assert claim["status"] == "not_supported"


def test_s02_2_two_benchmarks_supported_and_annualised() -> None:
    from etf_cockpit.validation.inference import evaluate_claim

    claim = evaluate_claim({"VWCE": SERIES_B, "VUSA": SERIES_B2})
    assert claim["joint_lower"] == pytest.approx(0.009449702553, abs=1e-9)
    assert claim["joint_p"] == pytest.approx(0.000292995332, abs=1e-9)
    assert claim["status"] == "supported"
    assert claim["joint_lower"] * 252.0 / 21 == pytest.approx(0.113396430631, abs=1e-9)
    assert claim["joint_lower"] * 252.0 / 63 == pytest.approx(0.037798810210, abs=1e-9)


def test_s02_3_family_of_eight() -> None:
    from etf_cockpit.validation.inference import evaluate_claim

    level = 1 - 0.05 / 8
    claim = evaluate_claim({"VWCE": SERIES_B, "VUSA": SERIES_B2}, level=level)
    assert claim["benchmarks"]["VWCE"]["lower"] == pytest.approx(0.009677449689, abs=1e-9)
    assert claim["benchmarks"]["VUSA"]["lower"] == pytest.approx(0.005677449689, abs=1e-9)
    assert min(1.0, 8 * claim["joint_p"]) == pytest.approx(0.002343962660, abs=1e-9)
    plain = evaluate_claim({"VWCE": SERIES_G, "VUSA": SERIES_G})
    assert plain["joint_lower"] == pytest.approx(0.003181495231, abs=1e-9)
    adjusted = evaluate_claim({"VWCE": SERIES_G, "VUSA": SERIES_G}, level=level)
    assert adjusted["joint_lower"] == pytest.approx(-0.001856154844, abs=1e-9)
    assert adjusted["status"] == "not_supported"


def test_s02_4_not_evaluable_cases_fill_and_drop_nothing() -> None:
    from etf_cockpit.validation.inference import evaluate_claim

    short = evaluate_claim({"VWCE": SERIES_A[:8], "VUSA": SERIES_B})
    assert short == {"status": "not_evaluable", "reason": "at_least_9_observations_required:VWCE"}
    gap = evaluate_claim({"VWCE": SERIES_A, "VUSA": [*SERIES_B[:5], None, *SERIES_B[6:]]})
    assert gap == {"status": "not_evaluable", "reason": "period_without_return:VUSA"}
    flat = evaluate_claim({"VWCE": [0.25] * 12, "VUSA": SERIES_B})
    assert flat["status"] == "not_evaluable" and flat["reason"].startswith("zero_variance")


def test_s02_5_select_trial_takes_the_largest_annualised_bound() -> None:
    from etf_cockpit.validation.inference import select_trial

    claims = {name: {"status": "not_supported", "joint_lower": bound} for name, bound in (("b", 0.004), ("c", 0.010), ("a", 0.004))}
    holding = {"a": 21, "b": 21, "c": 63}
    assert select_trial(claims, holding) == "a"
    claims["a"] = {"status": "not_evaluable", "reason": "period_without_return:VUSA"}
    assert select_trial(claims, holding) == "b"
    assert select_trial({"a": claims["a"]}, holding) is None
    assert select_trial({}, holding) is None


def test_s02_10_minimum_detectable_effect() -> None:
    from etf_cockpit.validation.inference import evaluate_claim

    claim = evaluate_claim({"VWCE": SERIES_A, "VUSA": SERIES_B})
    assert claim["benchmarks"]["VWCE"]["mde"] == pytest.approx(0.017894229663, abs=1e-9)
    assert claim["benchmarks"]["VWCE"]["mde"] * 12 == pytest.approx(0.214730755953, abs=1e-9)
    assert claim["benchmarks"]["VUSA"]["mde"] == pytest.approx(0.008504099131, abs=1e-9)
    assert claim["benchmarks"]["VWCE"]["mde_basis"] == "approximate_small_sample"
    long = [*SERIES_A, *SERIES_B, 0.01, 0.02]
    assert len(long) == 26
    assert evaluate_claim({"VWCE": long, "VUSA": long})["benchmarks"]["VWCE"]["mde_basis"] == "formula"


# ----- T-E01b: the percentile block bootstrap is gone ----------------------------------------------

def test_e01_7_the_bootstrap_functions_are_deleted_and_the_version_is_v2() -> None:
    from etf_cockpit.validation import protocol

    assert not hasattr(protocol, "_paired_block_bootstrap") and not hasattr(protocol, "_bootstrap_indices")
    assert protocol.VALIDATION_PROTOCOL_VERSION == "validation-protocol.v2"


def test_e01_7_the_tuner_does_not_reuse_a_judgement_written_under_v1(tmp_path, monkeypatch) -> None:
    from etf_cockpit.data.local_storage import TransactionalStore
    from etf_cockpit.validation import optimisation

    registry, defaults, dates = _tuner_setup()
    target = _planted_target(registry)
    _tuner_run(tmp_path, "planted", registry, defaults, dates, target=target, **_PLANTED_SHAPE)
    with TransactionalStore(tmp_path) as store:
        keys = {row.entity_id for row in store.list(optimisation._ENTITY_JUDGEMENT)}
    assert len(keys) == 1
    monkeypatch.setattr(optimisation, "VALIDATION_PROTOCOL_VERSION", "validation-protocol.v1")
    _tuner_run(tmp_path, "planted", registry, defaults, dates, target=target, **_PLANTED_SHAPE)
    with TransactionalStore(tmp_path) as store:
        assert len({row.entity_id for row in store.list(optimisation._ENTITY_JUDGEMENT)}) == 2


# ----- T-L02: CSCV purge on both sides --------------------------------------------------------------

def _cscv_sets(rows: int, purge: int, embargo: int) -> list[np.ndarray]:
    from itertools import combinations

    from etf_cockpit.validation.protocol import _cscv_training_rows

    blocks = np.array_split(np.arange(rows), 10)
    return [_cscv_training_rows(blocks, chosen, purge, embargo) for chosen in combinations(range(10), 5)]


def test_l02_1_training_rows_of_the_252_splits() -> None:
    short = [rows for rows in _cscv_sets(120, 19, 0) if rows.size]
    assert len(short) == 130 and min(map(len, short)) == 5
    assert np.mean([len(rows) for rows in short]) == pytest.approx(11.69, abs=0.01)
    long = _cscv_sets(400, 19, 0)
    assert all(rows.size for rows in long) and len(long) == 252
    assert min(map(len, long)) == 29 and np.mean([len(rows) for rows in long]) == pytest.approx(105.0, abs=1e-9)


@pytest.mark.parametrize("rows", [40, 120, 400])
@pytest.mark.parametrize("horizon", [1, 5, 20])
@pytest.mark.parametrize("embargo", [0, 3, 30])
def test_l02_2_no_label_links_a_training_row_and_a_test_row(rows, horizon, embargo) -> None:
    from itertools import combinations

    from etf_cockpit.validation.protocol import _cscv_training_rows

    blocks = np.array_split(np.arange(rows), 10)
    for chosen in combinations(range(10), 5):
        train = _cscv_training_rows(blocks, chosen, horizon - 1, embargo)
        test = np.concatenate([blocks[index] for index in range(10) if index not in chosen])
        for row in train:
            before = test[test < row]
            after = test[test > row]
            if after.size:
                assert after.min() - row >= horizon
            if before.size:
                assert row - before.max() >= max(horizon, embargo + 1)


def _noise_family(rows: int):
    base = np.random.default_rng(7).normal(size=(12, 419))
    return {f"t{index:02d}": np.convolve(base[index], np.ones(20), mode="valid")[:rows] for index in range(12)}


def test_l02_3_the_probability_on_the_noise_fixture() -> None:
    from etf_cockpit.validation.protocol import _pbo_probability

    assert _pbo_probability(_noise_family(120), purge=19, embargo=0)[0] == pytest.approx(30 / 130, abs=1e-12)
    assert _pbo_probability(_noise_family(400), purge=19, embargo=0)[0] == pytest.approx(145 / 252, abs=1e-12)
    assert _pbo_probability(_noise_family(400), purge=0, embargo=0)[0] == pytest.approx(136 / 252, abs=1e-12)


def test_l02_4_the_basis_of_the_split_is_published(tmp_path) -> None:
    from etf_cockpit.validation.protocol import _pbo_probability

    probability, reason, basis = _pbo_probability(_noise_family(120), purge=19, embargo=0)
    assert reason is None and probability is not None
    assert basis == {"purge_rows_each_side": 19, "embargo_rows": 0, "splits_total": 252, "splits_used": 130,
                     "minimum_training_rows": 5}
    rng = np.random.default_rng(8)
    baseline = rng.normal(0.0005, 0.01, 150)
    scores = {"baseline": baseline, "candidate": baseline + rng.normal(0.001, 0.003, 150), "other": rng.normal(0.0, 0.01, 150)}
    report = _registered(tmp_path, scores, _spec(n_splits=3, test_size=30, final_test_size=10, horizon=5, periods_per_year=52))
    published = report.uncertainty["pbo_basis"]
    assert set(published) == {"purge_rows_each_side", "embargo_rows", "splits_total", "splits_used", "minimum_training_rows"}
    assert published["purge_rows_each_side"] == 4 and published["embargo_rows"] == 0 and published["splits_total"] == 252


# ----- T-L03: stride phase and annualisation labels -----------------------------------------------

def _dsr_report(root, periods_per_year):
    rng = np.random.default_rng(8)
    baseline = rng.normal(0.0005, 0.01, 150)
    scores = {"baseline": baseline, "candidate": baseline + rng.normal(0.001, 0.003, 150), "other": rng.normal(0.0, 0.01, 150)}
    return _registered(root, scores, _spec(n_splits=3, test_size=30, final_test_size=10, horizon=5, periods_per_year=periods_per_year))


def test_l03_1_the_basis_names_the_phase_and_the_annualisation(tmp_path) -> None:
    report = _dsr_report(tmp_path, 52)
    assert report.deflated_sharpe is not None
    basis = report.uncertainty["deflated_sharpe_basis"]
    assert basis["stride_phase"] == 0 and basis["annualisation"] == "none_ratio_per_label"


def test_l03_2_the_ratio_does_not_depend_on_the_annualisation(tmp_path) -> None:
    twelve = _dsr_report(tmp_path / "a", 12)
    daily = _dsr_report(tmp_path / "b", 252)
    assert twelve.deflated_sharpe is not None and twelve.deflated_sharpe == pytest.approx(daily.deflated_sharpe, abs=1e-15)
    missing = _dsr_report(tmp_path / "c", None)
    assert missing.deflated_sharpe is None
    assert missing.uncertainty["unavailable_reasons"]["deflated_sharpe"] == "periods_per_year_required"


# ----- T-L04c: the registry fails closed -----------------------------------------------------------

def test_l04_8_a_holdout_use_needs_its_window(tmp_path) -> None:
    from etf_cockpit.features.training_centre import TrainingRegistryError

    registry = _gate_run(tmp_path, run_id="record")
    with pytest.raises(TypeError):
        registry.record_validation_holdout_use("h", run_id="record", candidate_id="a", comparator_ids=("b",))
    for bad in ([], ["not-a-date"]):
        with pytest.raises(TrainingRegistryError):
            registry.record_validation_holdout_use("h", run_id="record", candidate_id="a", comparator_ids=("b",), holdout_dates=bad)
    row = registry.record_validation_holdout_use(
        "h", run_id="record", candidate_id="a", comparator_ids=("b",), holdout_dates=["2026-01-05", "2026-01-06"])
    assert row["holdout_dates"] == ["2026-01-05", "2026-01-06"] and row["holdout_fingerprint"]
    other = registry.create_experiment("other-experiment")
    registry.create_run(str(other["experiment_id"]), run_id="later", dataset_hash="e" * 64, feature_hash="b" * 64,
                        code_hash="c" * 64, environment_hash="d" * 64)
    scores = {"baseline": np.full(80, 0.01), "a": np.full(80, 0.02)}
    later = registry.evaluate_validation_trials("later", scores, **_gate_options(holdout_id="h2"))
    assert later.holdout_status == "scored"
    assert not any(warning.startswith("holdout_window") for warning in later.warnings)


def test_l04_9_a_stored_row_without_dates_blocks_later_holdouts(tmp_path) -> None:
    from etf_cockpit.data.local_storage import TransactionalStore
    from etf_cockpit.features.training_centre import _ENTITY_RUN

    registry = _gate_run(tmp_path, run_id="legacy")
    with TransactionalStore(tmp_path) as store, store.transaction() as connection:  # a row as old code wrote it
        registry._append_holdout_use(store, connection, store.get(_ENTITY_RUN, "legacy").payload, "old", "a", ("b",))
    other = registry.create_experiment("other-experiment")
    registry.create_run(str(other["experiment_id"]), run_id="later", dataset_hash="e" * 64, feature_hash="b" * 64,
                        code_hash="c" * 64, environment_hash="d" * 64)
    scores = {"baseline": np.full(80, 0.01), "a": np.full(80, 0.02)}
    blocked = registry.evaluate_validation_trials("later", scores, **_gate_options(holdout_id="new"))
    assert blocked.holdout_status == "unavailable" and "holdout_window_history_unverifiable" in blocked.warnings


def test_l04_10_trial_ids_must_be_strings(tmp_path) -> None:
    from etf_cockpit.features.training_centre import _ENTITY_VALIDATION_TRIAL
    from etf_cockpit.validation.protocol import _evaluate_trials

    rng = np.random.default_rng(4)
    first, second, third = (rng.normal(0.0, 0.01, 80) for _ in range(3))
    with pytest.raises(ValueError, match="trial ids must be strings"):
        _evaluate_trials({1: first, "1": second, "2": third}, spec=_spec())
    registry = _gate_run(tmp_path, run_id="ids")
    with pytest.raises(ValueError, match="trial ids must be strings"):
        registry.evaluate_validation_trials("ids", {1: first, "1": second}, **_gate_options())
    assert registry._list(_ENTITY_VALIDATION_TRIAL) == ()
    report = _evaluate_trials({"1": first, "2": third}, spec=_spec())
    assert [trial.trial_id for trial in report.trials] == ["1", "2"]


def test_l04_11_a_holdout_use_stores_its_window_sorted_and_unique(tmp_path) -> None:
    # Batch review B1 (2026-12-11): a window stored as given made every later holdout unverifiable.
    registry = _gate_run(tmp_path, run_id="record")
    row = registry.record_validation_holdout_use(
        "h", run_id="record", candidate_id="a", comparator_ids=("b",), holdout_dates=["2026-01-06", "2026-01-05", "2026-01-06"])
    assert row["holdout_dates"] == ["2026-01-05", "2026-01-06"]
    other = registry.create_experiment("other-experiment")
    registry.create_run(str(other["experiment_id"]), run_id="later", dataset_hash="e" * 64, feature_hash="b" * 64,
                        code_hash="c" * 64, environment_hash="d" * 64)
    scores = {"baseline": np.full(80, 0.01), "a": np.full(80, 0.02)}
    later = registry.evaluate_validation_trials("later", scores, **_gate_options(holdout_id="h2"))
    assert later.holdout_status == "scored"
