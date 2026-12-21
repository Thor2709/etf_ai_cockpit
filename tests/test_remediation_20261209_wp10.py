"""Remediation burst 2026-12-09, lane WP10: optimiser tasks T-D17, T-E07, T-F01a, T-F01b, T-F02, T-F03b, T-E12, T-L07a, T-L07b."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.portfolio import optimiser as optimiser_module
from etf_cockpit.portfolio.optimiser import OptimiserConstraints, OptimiserSolution, PortfolioOptimiser


def _fixed_weight_solution(weights: dict[str, float]):
    def solve(self, method, *, constraints=None, current_weights=None, expected_returns=None):
        series = pd.Series(weights, dtype=float)
        return OptimiserSolution(str(method), series, "success", True, None, {"feasible": True, "warnings": ()})

    return solve


def _d17_frame(rows: int = 6) -> pd.DataFrame:
    # 6 rows: the training head is the first 4 and the validation tail the last 2.
    return pd.DataFrame({"A": [0.01, 0.02, -0.01, 0.0, 0.5, 0.5], "B": [0.0, 0.01, 0.0, 0.01, 0.0, 0.0]})


def test_D17_4_validation_path_is_one_buy_and_hold_trade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PortfolioOptimiser, "solve", _fixed_weight_solution({"A": 0.5, "B": 0.5}))
    optimiser = PortfolioOptimiser(_d17_frame())
    free = optimiser.compare(["equal_weight"], cost_bps=0.0).iloc[0]
    assert free["validation_observations"] == 2
    assert free["validation_return_ann"] == pytest.approx(math.log(1.625) * 126, abs=1e-6)
    assert free["validation_return_ann"] == pytest.approx(61.173985, abs=1e-6)
    costly = optimiser.compare(["equal_weight"], cost_bps=100.0).iloc[0]
    assert costly["turnover"] == pytest.approx(1.0)
    assert costly["validation_return_net_ann"] == pytest.approx(math.log(0.99 * 1.625) * 126, abs=1e-6)
    assert costly["validation_return_net_ann"] == pytest.approx(59.907642, abs=1e-6)


def test_D17_5_missing_validation_return_of_a_held_instrument_gives_no_figures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PortfolioOptimiser, "solve", _fixed_weight_solution({"A": 0.5, "B": 0.5}))
    optimiser = PortfolioOptimiser(_d17_frame())
    optimiser.returns.iloc[-1, 0] = np.nan
    row = optimiser.compare(["equal_weight"], cost_bps=0.0).iloc[0]
    assert row["reason_code"] == "validation_returns_incomplete"
    assert row["validation_return_ann"] is None or pd.isna(row["validation_return_ann"])
    assert row["validation_vol_ann"] is None or pd.isna(row["validation_vol_ann"])
    assert row["validation_return_net_ann"] is None or pd.isna(row["validation_return_net_ann"])


def test_E07_1_skfolio_methods_are_stated_as_risk_objectives() -> None:
    from etf_cockpit.portfolio import optimiser_skfolio

    assert optimiser_skfolio.SKFOLIO_METHODS == ("sk_mean_variance", "sk_min_cvar", "sk_hrp")
    assert "Risk objectives only" in (optimiser_skfolio.__doc__ or "")


# ----- T-F01a / T-F01b / T-F02: one feasible set, one validator, robust ratio -----------------------------

def _square_wave_returns(scales: list[float], rows: int = 304) -> pd.DataFrame:
    # Mutually orthogonal zero-mean square waves: the sample covariance is proportional to diag(scales**2).
    columns = {f"A{index}": scale * 0.01 * np.where((np.arange(rows) // 2**index) % 2 == 0, 1.0, -1.0) for index, scale in enumerate(scales)}
    return pd.DataFrame(columns, index=pd.bdate_range("2024-01-01", periods=rows))


def _held(values: list[float], ids: list[str]) -> pd.Series:
    return pd.Series(values, index=ids, dtype=float)


def _plain(returns: pd.DataFrame) -> PortfolioOptimiser:
    return PortfolioOptimiser(returns, covariance_shrinkage="none")


def test_F01_1_minimum_variance_is_the_optimum_inside_the_turnover_limit() -> None:
    returns = _square_wave_returns([1.0, 2.0, 3.0])
    constraints = OptimiserConstraints(turnover_limit=0.2)
    solution = _plain(returns).solve("minimum_variance", constraints=constraints, current_weights=_held([1 / 3] * 3, list(returns.columns)))
    assert optimiser_module.OPTIMISER_MODEL_VERSION == "portfolio-optimiser.v3"
    assert solution.status == "success" and solution.feasible
    assert solution.weights.to_numpy() == pytest.approx([13 / 30, 1 / 3, 7 / 30], abs=1e-6)


def test_F01_2_rule_method_gives_the_nearest_feasible_point() -> None:
    returns = _square_wave_returns([1.0, 2.0, 3.0])
    ids = list(returns.columns)
    constraints = OptimiserConstraints(min_weight=0.1, turnover_limit=0.2)
    solution = _plain(returns).solve("equal_weight", constraints=constraints, current_weights=_held([0.7, 0.3, 0.0], ids))
    assert solution.status == "success"
    assert solution.weights.to_numpy() == pytest.approx([0.6, 0.3, 0.1], abs=1e-6)
    assert solution.feasible is True
    assert solution.diagnostics["turnover"] == pytest.approx(0.2, abs=1e-6)


def test_F01_3_cvar_has_the_turnover_limit_inside_the_linear_programme() -> None:
    shock = np.linspace(-0.006, 0.006, 240)
    returns = pd.DataFrame({"A0": shock, "A1": shock - 0.02, "A2": shock - 0.10}, index=pd.bdate_range("2024-01-01", periods=240))
    constraints = OptimiserConstraints(turnover_limit=0.2)
    solution = _plain(returns).solve("cvar", constraints=constraints, current_weights=_held([1 / 3] * 3, list(returns.columns)))
    assert solution.status == "success" and solution.feasible
    assert solution.weights.to_numpy() == pytest.approx([13 / 30, 1 / 3, 7 / 30], abs=1e-6)
    assert solution.objective == pytest.approx(0.0357238494, abs=1e-8)


def test_F01_4_maximum_diversification_is_the_exact_optimum_with_and_without_the_limit() -> None:
    returns = _square_wave_returns([1.0, 2.0, 3.0])
    ids = list(returns.columns)
    free = _plain(returns).solve("maximum_diversification")
    assert free.weights.to_numpy() == pytest.approx([6 / 11, 3 / 11, 2 / 11], abs=1e-5)
    assert free.objective == pytest.approx(1.7320508, abs=1e-6)
    limited = _plain(returns).solve("maximum_diversification", constraints=OptimiserConstraints(turnover_limit=0.2), current_weights=_held([1 / 3] * 3, ids))
    assert limited.weights.to_numpy() == pytest.approx([13 / 30, 1 / 3, 7 / 30], abs=1e-5)
    assert limited.objective == pytest.approx(1.699155, abs=1e-5)


def test_F01_5_an_empty_feasible_set_is_unavailable_with_its_cause() -> None:
    returns = _square_wave_returns([1.0, 2.0, 3.0])
    ids = list(returns.columns)
    optimiser = _plain(returns)
    narrow = optimiser.solve("minimum_variance", constraints=OptimiserConstraints(min_weight=0.1, turnover_limit=0.05), current_weights=_held([0.7, 0.3, 0.0], ids))
    assert narrow.status == "unavailable"
    assert narrow.diagnostics["reason_code"] == "turnover_limit_infeasible"
    assert narrow.diagnostics["minimum_turnover"] == pytest.approx(0.2, abs=1e-9)
    boxed = optimiser.solve("minimum_variance", constraints=OptimiserConstraints(max_weight=0.3))
    assert boxed.status == "unavailable"
    assert boxed.diagnostics["reason_code"] == "constraints_infeasible"
    grouped = OptimiserConstraints(turnover_limit=0.1, group_labels={"A0": "g", "A1": "g"}, group_max_weights={"g": 0.5})
    capped = optimiser.solve("minimum_variance", constraints=grouped, current_weights=_held([0.5, 0.4, 0.1], ids))
    assert capped.status == "unavailable"
    assert capped.diagnostics["reason_code"] == "turnover_limit_infeasible"
    assert capped.diagnostics["minimum_turnover"] == pytest.approx(0.8, abs=1e-9)


def test_F01_6_an_uncertified_optimum_falls_back_visibly(monkeypatch: pytest.MonkeyPatch) -> None:
    returns = _square_wave_returns([1.0, 2.0, 3.0])
    monkeypatch.setattr(optimiser_module, "OPTIMALITY_GAP_TOLERANCE", -1.0)
    solution = _plain(returns).solve("minimum_variance", constraints=OptimiserConstraints(turnover_limit=0.2), current_weights=_held([1 / 3] * 3, list(returns.columns)))
    assert solution.status == "fallback"
    assert any("optimality not certified" in warning for warning in solution.warnings)


def _problem(rng: np.random.Generator) -> tuple[pd.DataFrame, OptimiserConstraints, pd.Series]:
    n = int(rng.integers(3, 26))
    ids = [f"A{index}" for index in range(n)]
    factors = rng.normal(size=(300, 3))
    values = (factors @ rng.normal(size=(3, n)) + 0.5 * rng.normal(size=(300, n))) * 0.01
    returns = pd.DataFrame(values, columns=ids, index=pd.bdate_range("2024-01-01", periods=300))
    members = ids[: max(1, n // 2)]
    constraints = OptimiserConstraints(turnover_limit=float(rng.uniform(0.1, 0.8)), group_labels={name: "g" for name in members}, group_max_weights={"g": 0.6})
    return returns, constraints, pd.Series(rng.dirichlet(np.ones(n)), index=ids)


def test_F01_6_every_success_is_feasible_and_inside_the_certificate() -> None:
    rng = np.random.default_rng(7)
    successes = 0
    for _ in range(20):
        returns, constraints, current = _problem(rng)
        optimiser = _plain(returns)
        ids, held = optimiser.ids, current.to_numpy(float)
        matrix = optimiser.covariance.to_numpy(float)
        scaled = matrix / float(np.mean(np.diag(matrix)))
        rows = optimiser_module._feasible_rows(constraints, ids, held)
        unit = np.sqrt(np.diag(scaled))
        unit = unit / unit.max()
        target = optimiser_module._project_feasible(np.full(len(ids), 1.0 / len(ids)), constraints, ids)

        def minimum_variance(w):
            return float(w @ scaled @ w), 2.0 * (scaled @ w)

        def equal_weight(w):
            return float((w - target) @ (w - target)), 2.0 * (w - target)

        def diversification(w):
            volatility = math.sqrt(float(w @ scaled @ w))
            return -float(unit @ w) / volatility, -(unit / volatility - float(unit @ w) * (scaled @ w) / volatility**3)

        for method, objective in (("minimum_variance", minimum_variance), ("maximum_diversification", diversification), ("equal_weight", equal_weight)):
            solution = optimiser.solve(method, constraints=constraints, current_weights=current)
            if solution.status != "success":
                assert solution.status == "unavailable"
                continue
            successes += 1
            weights = solution.weights.to_numpy(float)
            assert solution.feasible
            assert float(np.abs(weights - held).sum()) <= constraints.turnover_limit + 1e-7
            assert float(weights[: max(1, len(ids) // 2)].sum()) <= 0.6 + 1e-7
            assert float(weights.sum()) == pytest.approx(1.0, abs=1e-6) and (weights >= -1e-9).all()
            value, gradient = objective(weights)
            gap = float(gradient @ weights - optimiser_module._linear_minimum(gradient, rows).fun)
            assert gap <= optimiser_module.OPTIMALITY_GAP_TOLERANCE * max(1.0, abs(value))
    assert successes >= 10


def test_F01_7_diagnostics_use_the_full_constraint_set() -> None:
    returns = _square_wave_returns([1.0, 2.0, 3.0])
    ids = list(returns.columns)
    covariance = _plain(returns).covariance
    grouped = OptimiserConstraints(group_labels={"A0": "g", "A1": "g"}, group_max_weights={"g": 0.5})
    found = optimiser_module._diagnostics(_held([0.4, 0.4, 0.2], ids), covariance, grouped, None)
    assert found["feasible"] is False and found["violations"] == ("group_max_weights",)
    moved = optimiser_module._diagnostics(_held([1 / 3] * 3, ids), covariance, OptimiserConstraints(turnover_limit=0.2), _held([1.0, 0.0, 0.0], ids))
    assert moved["feasible"] is False and moved["violations"] == ("turnover_limit",)


def test_F01_8_compare_reports_an_infeasible_candidate_without_figures(monkeypatch: pytest.MonkeyPatch) -> None:
    real = PortfolioOptimiser.solve

    def solve(self, method, **kwargs):
        solution = real(self, method, **kwargs)
        return optimiser_module.replace(solution, feasible=False) if method == "minimum_variance" else solution

    monkeypatch.setattr(PortfolioOptimiser, "solve", solve)
    optimiser = _plain(_square_wave_returns([1.0, 2.0, 3.0]))
    table = optimiser.compare(["minimum_variance"], cost_bps=0.0).set_index("method")
    assert table.loc["minimum_variance", "reason_code"] == "constraints_violated"
    assert table.loc["minimum_variance", "validation_return_ann"] is None or pd.isna(table.loc["minimum_variance", "validation_return_ann"])
    assert not pd.isna(table.loc["equal_weight", "validation_return_ann"])
    monkeypatch.undo()
    reference = optimiser.compare([], constraints=OptimiserConstraints(max_weight=0.5), core_id="A0", cost_bps=0.0).set_index("method")
    assert bool(reference.loc["core_only", "feasible"]) is False
    assert not pd.isna(reference.loc["core_only", "validation_return_ann"])
    assert "reference_portfolio_breaches_constraints" in reference.loc["core_only", "warnings"]


def test_F01_9_infeasible_resamples_do_not_count_as_successes(monkeypatch: pytest.MonkeyPatch) -> None:
    real = PortfolioOptimiser.solve
    calls = {"count": 0}

    def solve(self, method, **kwargs):
        solution = real(self, method, **kwargs)
        calls["count"] += 1
        return optimiser_module.replace(solution, feasible=False) if 2 <= calls["count"] <= 6 else solution

    monkeypatch.setattr(PortfolioOptimiser, "solve", solve)
    result = _plain(_square_wave_returns([1.0, 2.0, 3.0])).weight_stability("equal_weight", repetitions=8)
    assert result["status"] == "unavailable"
    assert result["reason_code"] == "insufficient_successful_resamples"
    assert result["rejected_resamples"] == 5


def test_F01_10_fallback_respects_the_turnover_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(*args, **kwargs):
        raise np.linalg.LinAlgError("forced")

    monkeypatch.setattr(optimiser_module, "_minimum_variance", failing)
    returns = _square_wave_returns([1.0, 2.0, 3.0])
    solution = _plain(returns).solve("minimum_variance", constraints=OptimiserConstraints(min_weight=0.1, turnover_limit=0.2), current_weights=_held([0.7, 0.3, 0.0], list(returns.columns)))
    assert solution.status == "fallback"
    assert solution.diagnostics["turnover"] is not None and solution.diagnostics["turnover"] <= 0.2 + 1e-7
    assert solution.feasible is True


def _robust(means: list[float], matrix: np.ndarray, **kwargs):
    ids = [f"A{index}" for index in range(len(means))]
    returns = pd.DataFrame(np.zeros((1260, len(ids))), columns=ids, index=pd.bdate_range("2020-01-01", periods=1260))
    optimiser = _plain(returns)
    optimiser.covariance = pd.DataFrame(matrix, index=ids, columns=ids)
    return optimiser.solve("robust_mean_risk", expected_returns=pd.Series(means, index=ids), **kwargs)


def test_F02_1_reported_objective_is_the_optimised_ratio() -> None:
    solution = _robust([0.10, 0.05], np.diag([0.04, 0.04]))
    assert solution.weights.to_numpy() == pytest.approx([0.912832, 0.087168], abs=1e-5)
    assert solution.diagnostics["objective_name"] == "robust_mean_to_volatility_ratio"
    assert solution.objective == pytest.approx(0.277651, abs=1e-5)
    assert solution.diagnostics["expected_return"] == pytest.approx(0.0956416, abs=1e-6)
    assert solution.diagnostics["estimation_penalty"] == pytest.approx(0.0447214, abs=1e-6)
    assert solution.diagnostics["mean_variance_utility"] == pytest.approx(0.0788244, abs=1e-6)


def test_F02_2_correlated_assets_get_the_exact_ratio_maximiser() -> None:
    matrix = np.diag([0.04, 0.04, 0.04])
    matrix[0, 1] = matrix[1, 0] = 0.9 * 0.04
    solution = _robust([0.105, 0.095, 0.065], matrix)
    assert solution.weights.to_numpy() == pytest.approx([0.748271, 0.0, 0.251729], abs=1e-5)
    assert solution.objective == pytest.approx(0.317991, abs=1e-5)


def test_F02_3_unavailable_and_constrained_cases() -> None:
    matrix = np.diag([0.04, 0.04])
    negative = _robust([0.02, 0.01], matrix)
    assert negative.status == "unavailable" and negative.diagnostics["reason_code"] == "no_positive_robust_score"
    capped = _robust([0.10, 0.05], matrix, constraints=OptimiserConstraints(max_weight=0.6))
    assert capped.weights.to_numpy() == pytest.approx([0.6, 0.4], abs=1e-5)
    assert capped.objective == pytest.approx(0.244613, abs=1e-5)
    moved = _robust([0.10, 0.05], matrix, constraints=OptimiserConstraints(turnover_limit=0.2), current_weights=pd.Series([0.5, 0.5], index=["A0", "A1"]))
    assert moved.weights.to_numpy() == pytest.approx([0.6, 0.4], abs=1e-5)


# ----- T-F03b: CVaR on the exact tail mass ------------------------------------------------------------------

def _tail_returns(rows: int) -> pd.DataFrame:
    x = np.zeros(rows)
    x[:5] = -0.1
    return pd.DataFrame({"X": x, "Y": x - 0.001}, index=pd.bdate_range("2024-01-01", periods=rows))


def test_F03_4_cvar_objective_is_the_exact_tail_mass_value() -> None:
    solution = _plain(_tail_returns(101)).solve("cvar")
    assert optimiser_module.OPTIMISER_MODEL_VERSION == "portfolio-optimiser.v3"
    assert solution.status == "success"
    assert solution.weights.to_numpy() == pytest.approx([1.0, 0.0], abs=1e-6)
    assert solution.objective == pytest.approx(0.0990099, abs=1e-7)
    assert solution.diagnostics["objective_name"] == "cvar_daily_loss_5pct"


def test_F03_5_cvar_guard_of_five_tail_observations_is_unchanged() -> None:
    rng = np.random.default_rng(3)

    def frame(rows: int) -> pd.DataFrame:
        return pd.DataFrame(rng.normal(0.0, 0.01, size=(rows, 2)), columns=["X", "Y"], index=pd.bdate_range("2024-01-01", periods=rows))

    short = _plain(frame(80)).solve("cvar")
    assert short.status == "unavailable" and short.diagnostics["reason_code"] == "insufficient_tail_sample"
    assert _plain(frame(81)).solve("cvar").status == "success"


# ----- T-E12: stability needs at least half of the resamples (rounded up); circular block draw ---------------

def _stability_with_successes(monkeypatch: pytest.MonkeyPatch, successes: int, repetitions: int) -> dict[str, object]:
    monkeypatch.undo()  # the helper runs several times in one test: wrap the real solve each time
    real = PortfolioOptimiser.solve
    calls = {"count": 0}

    def solve(self, method, **kwargs):
        solution = real(self, method, **kwargs)
        calls["count"] += 1
        # call 1 is the base solution; the resamples are calls 2 ...
        if calls["count"] >= 2 and calls["count"] - 1 > successes:
            return optimiser_module.replace(solution, status="unavailable")
        return solution

    monkeypatch.setattr(PortfolioOptimiser, "solve", solve)
    return _plain(_square_wave_returns([1.0, 2.0, 3.0])).weight_stability("equal_weight", repetitions=repetitions)


def test_E12_1_stability_needs_at_least_half_of_the_resamples_rounded_up(monkeypatch: pytest.MonkeyPatch) -> None:
    four = _stability_with_successes(monkeypatch, 4, 9)
    assert four["status"] == "unavailable" and four["reason_code"] == "insufficient_successful_resamples"
    assert _stability_with_successes(monkeypatch, 5, 9)["status"] == "available"
    two = _stability_with_successes(monkeypatch, 2, 5)
    assert two["status"] == "unavailable" and two["reason_code"] == "insufficient_successful_resamples"
    assert _stability_with_successes(monkeypatch, 3, 5)["status"] == "available"


def test_E12_2_stability_draws_circular_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    from etf_cockpit.validation.inference import circular_block_index

    seen: list[tuple[np.ndarray, int, int]] = []

    def spy(starts, n, block):
        seen.append((np.asarray(starts).copy(), n, block))
        return circular_block_index(starts, n, block)

    monkeypatch.setattr(optimiser_module, "circular_block_index", spy, raising=False)
    returns = _square_wave_returns([1.0, 2.0, 3.0])
    result = _plain(returns).weight_stability("equal_weight", repetitions=9, block_size=10)
    assert result["status"] == "available"
    assert len(seen) == 9
    observations = len(returns)
    assert all(n == observations and block == 10 for _, n, block in seen)
    starts = np.concatenate([item[0] for item in seen])
    assert starts.min() >= 0 and starts.max() < observations
    assert starts.max() > observations - 10


# ----- T-L07a: holdings contract ---------------------------------------------------------------------------

def test_L07_1_missing_holdings_with_a_turnover_limit_fail_closed() -> None:
    optimiser = _plain(_square_wave_returns([1.0, 2.0, 3.0]))
    limited = optimiser.solve("minimum_variance", constraints=OptimiserConstraints(turnover_limit=0.2), current_weights=None)
    assert limited.status == "unavailable"
    assert limited.diagnostics["reason_code"] == "current_weights_required_for_turnover_limit"
    free = optimiser.solve("minimum_variance", current_weights=None)
    assert free.status == "success"
    assert free.weights.to_numpy() == pytest.approx([36 / 49, 9 / 49, 4 / 49], abs=1e-5)
    assert free.diagnostics["turnover"] is None


def test_L07_2_holdings_outside_the_universe_fail_closed() -> None:
    returns = _square_wave_returns([1.0, 2.0]).set_axis(["A", "C"], axis=1)
    optimiser = _plain(returns)
    for constraints in (OptimiserConstraints(turnover_limit=0.5), OptimiserConstraints()):
        solution = optimiser.solve("minimum_variance", constraints=constraints, current_weights={"A": 0.5, "B": 0.5})
        assert solution.status == "unavailable"
        assert solution.diagnostics["reason_code"] == "current_weights_outside_universe"
        assert solution.diagnostics["detail"] == ["B"]
    skfolio = optimiser.solve("sk_hrp", current_weights={"A": 0.5, "B": 0.5})
    assert skfolio.status == "unavailable" and skfolio.diagnostics["reason_code"] == "current_weights_outside_universe"
    assert optimiser.solve("minimum_variance", current_weights={"A": 0.5, "C": 0.5, "B": 0.0}).status == "success"


def test_L07_3_holdings_inside_the_universe_report_the_full_turnover() -> None:
    returns = _square_wave_returns([1.0, 2.0, 3.0])
    ids = list(returns.columns)
    solution = _plain(returns).solve("minimum_variance", constraints=OptimiserConstraints(turnover_limit=0.9), current_weights=_held([0.2, 0.3, 0.5], ids))
    assert solution.status == "success" and solution.feasible
    expected = float(np.abs(solution.weights.to_numpy() - np.array([0.2, 0.3, 0.5])).sum())
    assert solution.diagnostics["turnover"] == pytest.approx(expected, abs=1e-9)


# ----- T-L07b: equal risk contribution --------------------------------------------------------------------

def _erc(vols: list[float], correlations: dict[tuple[int, int], float]) -> PortfolioOptimiser:
    count = len(vols)
    optimiser = _plain(_square_wave_returns([1.0] * count))
    corr = np.eye(count)
    for (row, column), value in correlations.items():
        corr[row, column] = corr[column, row] = value
    matrix = corr * np.outer(vols, vols)
    optimiser.covariance = pd.DataFrame(matrix, index=optimiser.ids, columns=optimiser.ids)
    return optimiser


def test_L07_4_equal_risk_contribution_is_exact_where_the_iteration_did_not_converge() -> None:
    optimiser = _erc([0.2, 0.2, 0.1], {(0, 1): -0.9, (0, 2): -0.9, (1, 2): 0.7})
    solution = optimiser.solve("equal_risk_contribution")
    assert solution.weights.to_numpy() == pytest.approx([0.378793, 0.207069, 0.414138], abs=1e-6)
    weights = solution.weights.to_numpy()
    shares = weights * (optimiser.covariance.to_numpy() @ weights)
    assert shares / shares.sum() == pytest.approx([1 / 3] * 3, abs=1e-8)


def test_L07_5_equal_risk_contribution_keeps_a_converged_case() -> None:
    solution = _erc([0.2, 0.2, 0.1], {(0, 1): 0.5, (0, 2): -0.6, (1, 2): -0.6}).solve("equal_risk_contribution")
    assert solution.status == "success"
    assert solution.weights.to_numpy() == pytest.approx([0.1952398935, 0.1952398935, 0.6095202129], abs=1e-8)


def test_L07_6_equal_risk_contribution_without_convergence_is_a_visible_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    optimiser = _erc([0.2, 0.2, 0.1], {(0, 1): 0.5, (0, 2): -0.6, (1, 2): -0.6})
    monkeypatch.setattr(np.linalg, "solve", lambda a, b: np.zeros_like(b))
    solution = optimiser.solve("equal_risk_contribution")
    assert solution.status == "fallback"
    assert any("equal risk contribution did not converge" in warning for warning in solution.warnings)


def test_L07_7_sensitivity_names_the_shocked_asset() -> None:
    returns = _square_wave_returns([1.0, 2.0, 3.0])
    optimiser = _plain(returns)
    result = optimiser.sensitivity("minimum_variance", shock=0.1)
    assert result["shocked_asset"] == optimiser.ids[0]
    assert result["basis"] == "first_asset_only"
    shocked = returns.copy()
    shocked.iloc[:, 0] = shocked.iloc[:, 0] * 1.1
    movement = _plain(shocked).solve("minimum_variance").weights - optimiser.solve("minimum_variance").weights
    assert result["max_abs_weight_change"] == pytest.approx(float(movement.abs().max()), abs=1e-9)


def test_L07_3_an_unknown_holding_weight_fails_closed() -> None:
    # Batch review B4 (2026-12-11): a NaN holding was read as a zero holding.
    optimiser = _plain(_square_wave_returns([1.0, 2.0]).set_axis(["A", "B"], axis=1))
    for current in ({"A": math.nan, "B": 0.5}, {"A": 0.5, "C": math.nan}, {"A": None, "B": 0.5}):
        solution = optimiser.solve("minimum_variance", current_weights=current)
        assert solution.status == "unavailable"
        assert solution.diagnostics["reason_code"] == "current_weights_unknown"
