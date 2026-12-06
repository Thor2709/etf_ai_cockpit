"""ISSUE-0193 (INT-12): OOS-selected optimiser covariance and Black-Litterman with no views."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.portfolio.expected_returns import (
    BlackLittermanView,
    black_litterman_posterior,
    equilibrium_returns,
)
from etf_cockpit.portfolio.optimiser import COVARIANCE_SHRINKAGE_MODES, PortfolioOptimiser
from etf_cockpit.portfolio.robust_risk import ANNUALISATION_FACTOR, _covariance_estimators, _out_of_sample_selection


def _returns(rows: int = 160, assets: int = 4, seed: int = 11) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    scales = np.linspace(0.008, 0.02, assets)
    common = rng.normal(0.0, 0.006, size=(rows, 1))
    data = rng.normal(0.0004, scales, size=(rows, assets)) + common
    index = pd.bdate_range("2024-01-01", periods=rows)
    return pd.DataFrame(data, index=index, columns=[f"E{i}" for i in range(assets)])


def test_oos_selected_covariance_names_the_selected_estimator_and_is_not_annualised_twice() -> None:
    assert "oos_selected" in COVARIANCE_SHRINKAGE_MODES
    returns = _returns()
    cutoff = returns.index[119]
    window = returns.loc[:cutoff]

    optimiser = PortfolioOptimiser(window, covariance_shrinkage="oos_selected")
    expected_name = _out_of_sample_selection(window, None, ewma_lambda=0.97, shrinkage_alpha=0.10)[1]
    assert optimiser.covariance_diagnostics["status"] == "available"
    assert optimiser.covariance_diagnostics["estimator"] == expected_name
    assert optimiser.covariance_diagnostics["covariance_mode"] == "oos_selected"
    chosen = _covariance_estimators(window, None, ewma_lambda=0.97, shrinkage_alpha=0.10)[0][expected_name]
    np.testing.assert_allclose(optimiser.covariance.to_numpy(float), chosen.to_numpy(float), rtol=1e-8)
    # Already annualised: the 252 factor is not applied a second time.
    assert float(np.trace(optimiser.covariance)) < ANNUALISATION_FACTOR * 0.05 * len(window.columns)

    short = PortfolioOptimiser(returns.iloc[:25], covariance_shrinkage="oos_selected")
    assert short.covariance.empty and short.covariance_diagnostics["status"] != "available"


def test_black_litterman_with_no_views_returns_the_equilibrium_prior() -> None:
    covariance = _returns().cov() * ANNUALISATION_FACTOR
    weights = pd.Series([0.4, 0.3, 0.2, 0.1], index=covariance.index)
    prior = equilibrium_returns(covariance, weights, risk_aversion=2.5)
    np.testing.assert_allclose(prior.to_numpy(float), 2.5 * covariance.to_numpy(float) @ weights.to_numpy(float))

    for no_views in (None, ()):
        posterior = black_litterman_posterior(prior, covariance, no_views)
        pd.testing.assert_series_equal(posterior, prior)

    view = BlackLittermanView(weights={"E0": 1.0}, expected_return=float(prior["E0"]) + 0.05, variance=1e-4)
    moved = black_litterman_posterior(prior, covariance, [view])
    assert moved["E0"] > prior["E0"]
    with pytest.raises(ValueError):
        black_litterman_posterior(prior, covariance, [BlackLittermanView({"E0": 1.0}, 0.1, 0.0)])


def test_skfolio_backend_refuses_oos_selected_instead_of_using_another_covariance() -> None:
    pytest.importorskip("skfolio")
    solution = PortfolioOptimiser(_returns(), covariance_shrinkage="oos_selected").solve("sk_mean_variance")
    assert solution.status == "unavailable"
    assert "covariance_mode_unsupported:oos_selected" in str(solution.diagnostics)


def test_f03_equilibrium_returns_invariant_to_axis_and_weight_permutations() -> None:
    cov = pd.DataFrame([[0.04, 0.01], [0.01, 0.09]], index=["A", "B"], columns=["A", "B"])
    weights = pd.Series([0.8, 0.2], index=["A", "B"])
    # Hand calculation: 2.5 * [0.04*0.8 + 0.01*0.2, 0.01*0.8 + 0.09*0.2] = [0.085, 0.065]
    expected = pd.Series({"A": 0.085, "B": 0.065})
    for cov_perm in (cov, cov[["B", "A"]], cov.loc[["B", "A"], ["A", "B"]], cov.loc[["B", "A"], ["B", "A"]]):
        for w_perm in (weights, weights.loc[["B", "A"]]):
            actual = equilibrium_returns(cov_perm, w_perm, risk_aversion=2.5)
            np.testing.assert_allclose(actual.reindex(["A", "B"]), expected.reindex(["A", "B"]), rtol=1e-12, atol=1e-12)


def test_f03_equilibrium_returns_random_permutations_up_to_50_assets() -> None:
    rng = np.random.default_rng(20261203)
    for n in (2, 5, 20, 50):
        raw = rng.normal(size=(n, n))
        mat = (raw @ raw.T + np.eye(n)) * 0.01
        ids = [f"A{i}" for i in range(n)]
        w = rng.dirichlet(np.ones(n))
        delta = 2.5
        oracle = pd.Series(delta * (mat @ w), index=ids)
        row_perm = rng.permutation(ids).tolist()
        col_perm = rng.permutation(ids).tolist()
        w_perm = rng.permutation(ids).tolist()
        cov_df = pd.DataFrame(mat, index=ids, columns=ids).loc[row_perm, col_perm]
        w_s = pd.Series(w, index=ids).loc[w_perm]
        actual = equilibrium_returns(cov_df, w_s, risk_aversion=delta)
        np.testing.assert_allclose(actual.reindex(ids), oracle, rtol=1e-12, atol=1e-12)


def test_f03_f04_equilibrium_and_posterior_reject_invalid_inputs() -> None:
    cov = pd.DataFrame([[0.04, 0.01], [0.01, 0.09]], index=["A", "B"], columns=["A", "B"])
    w = pd.Series([0.8, 0.2], index=["A", "B"])
    prior = pd.Series([0.085, 0.065], index=["A", "B"])

    # Wrong column labels
    with pytest.raises(ValueError):
        equilibrium_returns(pd.DataFrame([[0.04, 0.01], [0.01, 0.09]], index=["A", "B"], columns=["C", "D"]), w)
    # Duplicate labels
    with pytest.raises(ValueError):
        equilibrium_returns(pd.DataFrame([[0.04, 0.01], [0.01, 0.09]], index=["A", "A"], columns=["A", "A"]), pd.Series([0.5, 0.5], index=["A", "A"]))
    # Asymmetric covariance
    with pytest.raises(ValueError):
        equilibrium_returns(pd.DataFrame([[0.04, 0.05], [0.01, 0.09]], index=["A", "B"], columns=["A", "B"]), w)
    # Indefinite covariance (eigenvalue < 0)
    with pytest.raises(ValueError):
        equilibrium_returns(pd.DataFrame([[0.04, 0.10], [0.10, 0.04]], index=["A", "B"], columns=["A", "B"]), w)
    # Weight sum != 1 (200%) and negative weights
    with pytest.raises(ValueError):
        equilibrium_returns(cov, pd.Series([1.0, 1.0], index=["A", "B"]))
    with pytest.raises(ValueError):
        equilibrium_returns(cov, pd.Series([1.2, -0.2], index=["A", "B"]))
    # Boolean risk_aversion / weights
    with pytest.raises(ValueError):
        equilibrium_returns(cov, w, risk_aversion=True)  # type: ignore[arg-type]

    # Posterior with NO views must still validate prior, covariance, and tau!
    with pytest.raises(ValueError):
        black_litterman_posterior(pd.Series([float("nan"), 0.05], index=["A", "B"]), cov, None)
    with pytest.raises(ValueError):
        black_litterman_posterior(prior, cov, None, tau=-0.05)
    with pytest.raises(ValueError):
        black_litterman_posterior(prior, pd.DataFrame([[0.04, 0.10], [0.10, 0.04]], index=["A", "B"], columns=["A", "B"]), [])
    with pytest.raises(ValueError):
        black_litterman_posterior(prior, cov, [BlackLittermanView({"A": 0.0, "B": 0.0}, 0.05, 0.01)])
    with pytest.raises(ValueError):
        black_litterman_posterior(prior, cov, [BlackLittermanView({"A": True}, 0.05, 0.01)])  # type: ignore[dict-item]
