"""Re-audit 2026-12-07 (REAUDIT-001..013): regression tests for the residual findings."""

from __future__ import annotations

import hashlib
from datetime import date, timedelta

import numpy as np
import pytest

from etf_cockpit.application.validation import evaluate_registered_trials
from etf_cockpit.features.training_centre import LocalTrainingRegistry
from etf_cockpit.validation.protocol import ValidationSpec, _paired_block_bootstrap


def _spec(**changes: object) -> ValidationSpec:
    options: dict[str, object] = {"n_splits": 3, "test_size": 10, "final_test_size": 10, "horizon": 1,
                                  "bootstrap_repetitions": 100, "block_size": 5, "seed": 17}
    options.update(changes)
    return ValidationSpec(**options)


def _registered(root, scores, spec):
    registry = LocalTrainingRegistry(root)
    experiment = registry.create_experiment("reaudit", experiment_id="experiment-reaudit")
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()  # noqa: E731
    registry.create_run(str(experiment["experiment_id"]), run_id="run", dataset_hash=digest("data"),
                        feature_hash=digest("f"), code_hash=digest("c"), environment_hash=digest("e"))
    n = len(next(iter(scores.values())))
    return evaluate_registered_trials(root, "run", scores, spec=spec,
                                      date_labels=[date(2025, 1, 1) + timedelta(days=i) for i in range(n)])


# ----- REAUDIT-008: blocks must cover the label horizon -------------------------------------------

@pytest.mark.parametrize("n", [100, 251])
def test_008_bootstrap_is_unavailable_when_two_horizon_blocks_do_not_fit(n: int) -> None:
    result = _paired_block_bootstrap(np.random.default_rng(1).normal(size=n), _spec(horizon=126), paired_with="b")
    assert result["status"] == "unavailable"
    assert "lower_5" not in result and "p_value" not in result


def test_008_bootstrap_keeps_the_horizon_block_at_the_boundary() -> None:
    result = _paired_block_bootstrap(np.random.default_rng(1).normal(size=252), _spec(horizon=126), paired_with="b")
    assert result["status"] == "available" and result["block_size"] == 126


def test_008_short_window_cannot_be_stable_for_promotion() -> None:
    from etf_cockpit.validation.protocol import evaluate_trials

    scores = {"baseline": np.zeros(80), "candidate": np.full(80, 0.01)}
    report = evaluate_trials(scores, spec=_spec(horizon=40, n_splits=2, test_size=10, final_test_size=10))
    assert report.uncertainty["status"] == "unavailable"
    assert "promotion_evidence_insufficient_or_unstable" in report.warnings


# ----- REAUDIT-013: the bootstrap null is centred ------------------------------------------------

def test_013_block_bootstrap_mean_equals_the_sample_mean_in_expectation() -> None:
    # Moving (non-circular) blocks of [10, 0, 0, 10] have expected mean 10/3, not 5.
    values = np.array([10.0, 0.0, 0.0, 10.0])
    result = _paired_block_bootstrap(values, _spec(horizon=2, block_size=2, bootstrap_repetitions=20_000), paired_with="b")
    from etf_cockpit.validation.protocol import _bootstrap_indices

    rows = _bootstrap_indices(4, 2, 17, 20_000)
    assert values[rows].mean() == pytest.approx(5.0, abs=0.05)
    counts = np.bincount(rows.ravel(), minlength=4) / rows.size
    assert counts == pytest.approx(np.full(4, 0.25), abs=0.01)  # every date equally likely: edges included
    assert result["mean"] == 5.0


def test_013_null_rejection_is_near_nominal_for_a_zero_mean_process() -> None:
    # Calibration check, not a discriminating test. Small samples (n=40, block 4) still over-reject (~9%).
    rng = np.random.default_rng(5)
    rejections = [
        _paired_block_bootstrap(rng.normal(size=200), _spec(block_size=4, seed=seed, bootstrap_repetitions=199),
                                paired_with="b")["p_value"] <= 0.05
        for seed in range(400)
    ]
    assert 0.025 <= np.mean(rejections) <= 0.08  # nominal 5%; binomial noise on 400 runs


# ----- REAUDIT-011: DSR is withheld for overlapping labels ----------------------------------------

def test_011_dsr_is_withheld_when_labels_overlap(tmp_path) -> None:
    values = np.resize(np.array([-0.01, 0.00, 0.01, 0.02, -0.005, 0.015]), 120)
    scores = {"baseline": values - 0.004, "candidate": values}
    spec = _spec(n_splits=2, test_size=30, final_test_size=10, horizon=5, periods_per_year=52)
    report = _registered(tmp_path, scores, spec)
    assert report.deflated_sharpe is None
    assert "overlapping_labels" in report.uncertainty["unavailable_reasons"]["deflated_sharpe"]


# ----- REAUDIT-012: per-candidate BY q-values ------------------------------------------------------

def test_012_selected_candidate_gets_its_own_adjusted_q_value(tmp_path) -> None:
    rng = np.random.default_rng(29)
    baseline = np.zeros(80)
    scores = {"baseline": baseline, "strong": baseline + 0.01, "weak": rng.normal(0.0, 0.02, 80)}
    report = _registered(tmp_path, scores, _spec())
    q_values = report.uncertainty["false_discovery_q_values"]
    assert set(q_values) == {"strong", "weak"}
    assert report.false_discovery_rate == pytest.approx(min(q_values.values()))
    selected = next(trial.trial_id for trial in report.trials if trial.selected)
    assert report.uncertainty["selected_false_discovery_q_value"] == q_values.get(selected)


def test_012_by_adjustment_matches_the_exact_example() -> None:
    from etf_cockpit.validation.protocol import _by_adjusted

    adjusted = _by_adjusted([0.040, 0.001, 0.200])
    assert adjusted == pytest.approx([0.11, 0.0055, 0.2 * 3 * (1 + 1 / 2 + 1 / 3) / 3])


# ----- REAUDIT-005: minimum variance optimises under the turnover limit -----------------------------

def _orthogonal_returns(scales: list[float], rows: int = 304) -> "pd.DataFrame":
    import pandas as pd

    # Zero-mean, mutually orthogonal square waves: the sample covariance is diag(scales**2) up to one factor.
    columns = {f"A{index}": scale * 0.01 * np.where((np.arange(rows) // 2**index) % 2 == 0, 1.0, -1.0)
               for index, scale in enumerate(scales)}
    return pd.DataFrame(columns, index=pd.bdate_range("2024-01-01", periods=rows))


def test_005_minimum_variance_is_optimal_inside_the_turnover_limit() -> None:
    import pandas as pd

    from etf_cockpit.portfolio.optimiser import OptimiserConstraints, PortfolioOptimiser

    returns = _orthogonal_returns([1.0, 2.0, 3.0])  # covariance proportional to diag(1, 4, 9)
    current = pd.Series(1 / 3, index=returns.columns)
    constraints = OptimiserConstraints(cash_weight=0.0, min_weight=0.0, max_weight=1.0, turnover_limit=0.2)
    solution = PortfolioOptimiser(returns, covariance_shrinkage="none").solve(
        "minimum_variance", constraints=constraints, current_weights=current)
    assert solution.status == "success"
    # Interpolation toward the unconstrained optimum gives (0.4333, 0.2960, 0.2706): 6.7% more variance.
    assert solution.weights.to_numpy() == pytest.approx([13 / 30, 1 / 3, 7 / 30], abs=1e-5)
    assert float((solution.weights - current).abs().sum()) <= 0.2 + 1e-7


@pytest.mark.parametrize("seed", range(5))
def test_005_turnover_optimum_beats_every_sampled_feasible_portfolio(seed: int) -> None:
    import pandas as pd

    from etf_cockpit.portfolio.optimiser import OptimiserConstraints, PortfolioOptimiser

    rng = np.random.default_rng(seed)
    returns = pd.DataFrame(rng.normal(size=(300, 5)) @ rng.normal(size=(5, 5)) * 0.01,
                           columns=list("ABCDE"), index=pd.bdate_range("2024-01-01", periods=300))
    current = pd.Series(rng.dirichlet(np.ones(5)), index=returns.columns)
    constraints = OptimiserConstraints(cash_weight=0.0, min_weight=0.0, max_weight=0.6, turnover_limit=0.15,
                                       group_labels={"A": "g", "B": "g"}, group_max_weights={"g": max(0.5, float(current[["A", "B"]].sum()))})
    optimiser = PortfolioOptimiser(returns, covariance_shrinkage="none")
    solution = optimiser.solve("minimum_variance", constraints=constraints, current_weights=current)
    assert solution.status == "success"  # seed 3 holds A above the 0.6 cap: the feasible intersection still exists
    assert float((solution.weights - current).abs().sum()) <= 0.15 + 1e-7
    sigma = optimiser.covariance.to_numpy()
    best = float(solution.weights.to_numpy() @ sigma @ solution.weights.to_numpy())
    base = current.to_numpy()
    for target in rng.dirichlet(np.ones(5), size=2000):
        step = target - base
        candidate = base + step * min(1.0, 0.15 / max(float(np.abs(step).sum()), 1e-12))
        if candidate.max() <= 0.6 and candidate[:2].sum() <= constraints.group_max_weights["g"]:
            assert best <= float(candidate @ sigma @ candidate) + 1e-10


# ----- REAUDIT-009/010: one strict, domain-aware validator on the signal intent -----------------------

_VALID = {"attractiveness": 0.9, "risk_implementation": 0.9, "evidence_confidence": 0.9, "coverage": 0.9, "forecast_weight": 0.0}


def _intent(distribution=None, **scalars):
    from etf_cockpit.core.config import load_config
    from etf_cockpit.signals.actions import preliminary_action

    options = {"confidence": 1.0, "current_weight": 0.0, "drift": 0.0, "hard_band": 0.05, "trend_200": 0.0, **scalars}
    return preliminary_action(load_config(), score_distribution=distribution, **options)


def test_009_valid_distribution_keeps_its_analytical_intent() -> None:
    assert _intent(dict(_VALID)) == "buy"
    assert _intent({**_VALID, "forecast_weight": 0.0, "expected_return": None}) == "buy"  # disabled forecast: no veto
    assert _intent({**_VALID, "forecast_weight": 0.5, "expected_return": 0.8}) == "buy"


_BAD = (True, False, np.bool_(True), float("nan"), float("inf"), float("-inf"), "0.9", None)


@pytest.mark.parametrize("field", ["attractiveness", "risk_implementation", "evidence_confidence", "coverage"])
@pytest.mark.parametrize("value", _BAD)
def test_009_malformed_score_fields_fail_closed(field: str, value: object) -> None:
    assert _intent({**_VALID, field: value}) == "hold"


@pytest.mark.parametrize("value", _BAD)
def test_009_malformed_enabled_forecast_and_confidence_fail_closed(value: object) -> None:
    assert _intent({**_VALID, "forecast_weight": 0.5, "expected_return": value}) == "hold"
    assert _intent({**_VALID, "forecast_weight": value}) == "hold"
    assert _intent(dict(_VALID), confidence=value) == "hold"


@pytest.mark.parametrize("field,value", [
    ("attractiveness", 10.0), ("attractiveness", -0.01), ("risk_implementation", 2.0), ("evidence_confidence", 2.0),
    ("coverage", 5.0), ("coverage", 1.0001), ("forecast_weight", -0.1),
])
def test_010_out_of_domain_scores_fail_closed(field: str, value: float) -> None:
    assert _intent({**_VALID, field: value}) == "hold"


def test_010_boundaries_are_inside_the_domain() -> None:
    assert _intent({**_VALID, "attractiveness": 1.0, "coverage": 1.0, "evidence_confidence": 1.0, "risk_implementation": 1.0}) == "buy"
    assert _intent({**_VALID, "forecast_weight": 0.5, "expected_return": 1.5}) == "hold"
    assert _intent(dict(_VALID), confidence=1.5) == "hold"


@pytest.mark.parametrize("scalar", ["confidence", "current_weight", "drift", "hard_band", "trend_200"])
def test_009_legacy_path_rejects_boolean_scalars(scalar: str) -> None:
    from etf_cockpit.core.config import load_config
    from etf_cockpit.signals.actions import preliminary_action

    options = {"confidence": 1.0, "current_weight": 0.0, "drift": 0.0, "hard_band": 0.05, "trend_200": 0.0, scalar: True}
    assert preliminary_action(load_config(), total_score=0.9, **options) == "hold"
    options[scalar] = {"confidence": 1.0, "hard_band": 0.05}.get(scalar, 0.0)
    assert preliminary_action(load_config(), total_score=0.9, **options) == "buy"
