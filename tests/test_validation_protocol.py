from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from etf_cockpit.application.validation import evaluate_registered_trials
from etf_cockpit.features.training_centre import LocalTrainingRegistry
from etf_cockpit.validation.protocol import (
    ValidationSpec,
    build_walk_forward_splits,
    evaluate_trials,
    report_fingerprint,
)


def test_walk_forward_folds_purge_labels_and_embargo_future_rows() -> None:
    spec = ValidationSpec(n_splits=4, test_size=8, horizon=3, embargo=2, final_test_size=8)
    folds = build_walk_forward_splits(80, spec)

    assert len(folds) == 4
    assert all(set(fold.train_indices).isdisjoint(fold.validation_indices) for fold in folds)
    assert all(max(fold.train_indices) < min(fold.validation_indices) - spec.horizon + 1 for fold in folds)
    assert all(set(fold.train_indices).isdisjoint(fold.embargoed_indices) for fold in folds)
    assert folds[-1].validation_indices[-1] < 80 - spec.final_test_size


def test_validation_retains_discarded_trials_and_never_uses_final_test_for_selection(tmp_path) -> None:
    registry = LocalTrainingRegistry(tmp_path)
    experiment = registry.create_experiment("audited-validation")
    run = registry.create_run(
        str(experiment["experiment_id"]), dataset_hash="a" * 64, feature_hash="b" * 64,
        code_hash="c" * 64, environment_hash="d" * 64,
    )
    spec = ValidationSpec(n_splits=3, test_size=10, final_test_size=10, bootstrap_repetitions=30, seed=7)
    baseline = np.full(80, 0.10)
    challenger = np.full(80, 0.20)
    challenger[-10:] = 0.00
    baseline[-10:] = 0.50
    report = evaluate_registered_trials(
        tmp_path, str(run["run_id"]),
        {"baseline": baseline, "challenger": challenger},
        spec=spec, frozen_candidate_id="challenger", predeclared_comparator_ids=("baseline",), holdout_id="final-score-regression",
        date_labels=[date(2025, 1, 1) + timedelta(days=i) for i in range(80)],
        parameters={"baseline": {"kind": "naive"}, "challenger": {"kind": "candidate"}},
        regime_labels=["calm" if index % 2 else "stress" for index in range(80)],
        subgroup_labels=["A" if index % 3 else "B" for index in range(80)],
    )

    assert report.selected_trial_id == "challenger"
    assert report.final_test_used_for_selection is False
    assert report.final_test_score == 0.0
    assert len(report.trials) == 2
    assert any(trial.discarded_reason for trial in report.trials if trial.trial_id == "baseline")
    assert report.regime_results and report.subgroup_results
    assert report.effective_independent_trial_count >= 1
    assert report.to_dict()["report_fingerprint"] == report_fingerprint(report)


def test_insufficient_stability_blocks_promotion_for_known_noise() -> None:
    rng = np.random.default_rng(12)
    noise = rng.normal(0, 0.01, 80)  # the first draw has the higher validation mean: the noise trial is selected
    scores = {"baseline": rng.normal(0, 0.01, 80), "noise_trial": noise}
    # A selected baseline has a paired difference of exactly zero (no inference); the noise trial is the selected one here.
    report = evaluate_trials(scores, spec=ValidationSpec(n_splits=3, test_size=10, final_test_size=10, bootstrap_repetitions=20))
    assert report.selected_trial_id == "noise_trial"

    assert report.promotion_eligible is False
    assert "promotion_evidence_insufficient_or_unstable" in report.warnings
    assert report.uncertainty["status"] == "available"


def test_missing_baseline_is_visible_and_invalid_specs_fail_closed() -> None:
    report = evaluate_trials({"candidate": np.ones(80)}, spec=ValidationSpec(n_splits=3, test_size=10, final_test_size=10))
    assert "baseline_trial_missing" in report.warnings
    assert report.promotion_eligible is False

    with pytest.raises(ValueError, match="at least"):
        build_walk_forward_splits(20, ValidationSpec(n_splits=3, test_size=10, final_test_size=10))
