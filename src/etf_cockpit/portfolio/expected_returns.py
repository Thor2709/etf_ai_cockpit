"""Equilibrium prior and Black-Litterman posterior expected returns (annual units, numpy only).

Views are an explicit input.  No view source is wired here: forecast-derived views stay
out until a calibrated, promoted forecast contract supplies them, and without views the
posterior is exactly the validated equilibrium prior. The prior uses label-aligned
covariance and finite long-only weights that sum to one.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

DEFAULT_RISK_AVERSION = 2.5  # conservative documented default (open parameter)
DEFAULT_TAU = 0.05  # uncertainty of the prior relative to the covariance (open parameter)
_SYMMETRY_RTOL = 1e-6
_SYMMETRY_ATOL = 1e-8
_PSD_TOL = 1e-8
_WEIGHT_SUM_TOL = 1e-6
_MAX_CONDITION_NUMBER = 1e12


def _finite_real(value: object, name: str, *, positive: bool = False) -> float:
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{name} must not be a boolean")
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a finite real number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite real number")
    if positive and number <= 0.0:
        raise ValueError(f"{name} must be a positive finite number")
    return number


def _contains_bool(values: pd.Series | pd.DataFrame) -> bool:
    if isinstance(values, pd.DataFrame):
        if any(pd.api.types.is_bool_dtype(dtype) for dtype in values.dtypes):
            return True
        if any(pd.api.types.is_object_dtype(dtype) for dtype in values.dtypes):
            return any(isinstance(item, (bool, np.bool_)) for item in values.to_numpy().ravel())
        return False
    if pd.api.types.is_bool_dtype(values.dtype):
        return True
    if pd.api.types.is_object_dtype(values.dtype):
        return any(isinstance(item, (bool, np.bool_)) for item in values.to_numpy())
    return False


def _validate_covariance(covariance: pd.DataFrame) -> tuple[list[object], np.ndarray]:
    if not isinstance(covariance, pd.DataFrame) or covariance.empty:
        raise ValueError("covariance must be a finite, non-empty matrix")
    if covariance.index.has_duplicates or covariance.columns.has_duplicates:
        raise ValueError("covariance index and columns must have unique labels")
    if len(covariance.index) != len(covariance.columns) or set(covariance.index) != set(covariance.columns):
        raise ValueError("covariance index and columns must name the exact same assets")
    ids = list(covariance.index)
    aligned = covariance.reindex(index=ids, columns=ids)
    if _contains_bool(aligned):
        raise ValueError("covariance must contain real numbers, not booleans")
    try:
        sigma = aligned.to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("covariance must be numeric and finite") from exc
    if not np.isfinite(sigma).all():
        raise ValueError("covariance must be a finite, non-empty matrix")
    scale = float(np.max(np.abs(sigma)))
    if not np.allclose(sigma, sigma.T, rtol=_SYMMETRY_RTOL, atol=_SYMMETRY_ATOL * scale):
        raise ValueError("covariance must be symmetric")
    sym = 0.5 * (sigma + sigma.T)
    min_eig = float(np.linalg.eigvalsh(sym).min())
    if min_eig < -_PSD_TOL * scale:
        raise ValueError("covariance must be positive semidefinite")
    return ids, sym


@dataclass(frozen=True)
class BlackLittermanView:
    """One view: ``sum(weights[i] * mu[i]) == expected_return`` with an explicit ``variance``."""

    weights: Mapping[str, float]
    expected_return: float
    variance: float


def equilibrium_returns(covariance: pd.DataFrame, market_weights: pd.Series, *, risk_aversion: float = DEFAULT_RISK_AVERSION) -> pd.Series:
    """Reverse-optimised prior ``pi = risk_aversion * Sigma @ w`` for an annual covariance."""

    delta = _finite_real(risk_aversion, "risk_aversion", positive=True)
    ids, sigma = _validate_covariance(covariance)
    if not isinstance(market_weights, pd.Series) or market_weights.index.has_duplicates:
        raise ValueError("market_weights must be a Series with unique asset labels")
    if set(market_weights.index) != set(ids):
        raise ValueError("market_weights must name exactly the covariance assets")
    weights = market_weights.reindex(ids)
    if _contains_bool(weights):
        raise ValueError("market_weights must contain real numbers, not booleans")
    try:
        w = weights.to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("market_weights must be numeric and finite") from exc
    if not np.isfinite(w).all():
        raise ValueError("market_weights must be finite for every covariance asset")
    if (w < -_WEIGHT_SUM_TOL).any():
        raise ValueError("market_weights must be non-negative (long-only)")
    if abs(float(w.sum()) - 1.0) > _WEIGHT_SUM_TOL:
        raise ValueError("market_weights must sum to 1.0")
    result = delta * (sigma @ w)
    if not np.isfinite(result).all():
        raise ValueError("equilibrium returns are non-finite")
    return pd.Series(result, index=covariance.index, dtype=float)


def black_litterman_posterior(
    prior: pd.Series,
    covariance: pd.DataFrame,
    views: Sequence[BlackLittermanView] | None = None,
    *,
    tau: float = DEFAULT_TAU,
) -> pd.Series:
    """Posterior mean ``pi + tau S P' (P tau S P' + Omega)^-1 (q - P pi)``; the prior with no views."""

    tau_value = _finite_real(tau, "tau", positive=True)
    if not isinstance(prior, pd.Series) or prior.empty or prior.index.has_duplicates:
        raise ValueError("prior must be a non-empty Series with unique asset labels")
    if _contains_bool(prior):
        raise ValueError("prior must contain real numbers, not booleans")
    try:
        prior_values = prior.to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("prior must be numeric and finite") from exc
    if not np.isfinite(prior_values).all():
        raise ValueError("prior must be finite for every asset")

    cov_ids, _ = _validate_covariance(covariance)
    ids = list(prior.index)
    if set(cov_ids) != set(ids):
        raise ValueError("covariance and prior must name the exact same assets")
    aligned_cov = covariance.reindex(index=ids, columns=ids).to_numpy(dtype=float)
    sigma = 0.5 * (aligned_cov + aligned_cov.T)

    if not views:
        return pd.Series(prior_values.copy(), index=prior.index, dtype=float)

    id_to_pos = {asset: pos for pos, asset in enumerate(ids)}
    picks = np.zeros((len(views), len(ids)), dtype=float)
    q = np.zeros(len(views), dtype=float)
    omega = np.zeros(len(views), dtype=float)
    for row, view in enumerate(views):
        if not isinstance(view, BlackLittermanView) or not view.weights:
            raise ValueError("each view must supply non-empty asset weights")
        unknown = set(view.weights) - set(ids)
        if unknown:
            raise ValueError(f"view must name known assets only: {sorted(unknown)}")
        q[row] = _finite_real(view.expected_return, "view.expected_return")
        omega[row] = _finite_real(view.variance, "view.variance", positive=True)
        for asset, weight in view.weights.items():
            picks[row, id_to_pos[asset]] = _finite_real(weight, "view.weight")
        if not np.any(picks[row] != 0.0):
            raise ValueError("view weights must contain at least one non-zero entry")

    tau_sigma = tau_value * sigma
    system = picks @ tau_sigma @ picks.T + np.diag(omega)
    system = 0.5 * (system + system.T)
    eigs = np.linalg.eigvalsh(system)
    if float(eigs.min()) <= 0.0 or (float(eigs.max()) / float(eigs.min()) > _MAX_CONDITION_NUMBER):
        raise ValueError("Black-Litterman view uncertainty system is singular or ill-conditioned")
    try:
        solved = np.linalg.solve(system, q - picks @ prior_values)
    except np.linalg.LinAlgError as exc:
        raise ValueError("Black-Litterman linear system could not be solved") from exc
    posterior = prior_values + (tau_sigma @ picks.T @ solved)
    if not np.isfinite(posterior).all():
        raise ValueError("Black-Litterman posterior is non-finite")
    return pd.Series(posterior, index=prior.index, dtype=float)
