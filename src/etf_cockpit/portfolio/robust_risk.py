"""Robust covariance and tail-risk evidence for the local Risk workspace."""

from __future__ import annotations

import math
from decimal import Decimal

import numpy as np
import pandas as pd

from etf_cockpit.analysis.fixed_income_risk import FixedIncomeRiskRecord
from etf_cockpit.models.volatility_models import gjr_garch_variance_forecast
from etf_cockpit.portfolio.factor_risk import _condition_number
from etf_cockpit.validation.inference import circular_block_index


ROBUST_RISK_MODEL_VERSION = "robust_risk.v2"
ANNUALISATION_FACTOR = 252.0
EQUAL_WEIGHT_FALLBACK_BASIS = "equal_weight_illustrative_fallback_no_allocation_evidence"
FACTOR_MODEL_VALIDATION_NOTE = "factor_model_excluded_from_oos_selection_fit_window_not_training_only"
ESTIMATOR_NAMES = ("sample", "ewma", "shrinkage", "robust", "diagonal", "oas", "factor_model")
VOLATILITY_FORECAST_HORIZON = 20
MIN_VOLATILITY_FORECAST_OBSERVATIONS = 60


def build_robust_risk_report(
    prices: pd.DataFrame,
    allocation: pd.DataFrame | None = None,
    *,
    factor_report: dict[str, object] | None = None,
    fixed_income_records: tuple[FixedIncomeRiskRecord, ...] = (),
    window: int = 252,
    ewma_lambda: float = 0.97,
    shrinkage_alpha: float = 0.10,
    bootstrap_reps: int = 100,
    block_size: int = 5,
    seed: int = 42,
) -> dict[str, object]:
    """Build versioned covariance, tail-risk and uncertainty evidence."""

    returns = _return_matrix(prices, window=window)
    fixed_income = integrate_fixed_income_risk(fixed_income_records)
    ids = list(returns.columns)
    invalid_weight_ids = _invalid_weight_ids(allocation)
    if invalid_weight_ids:
        report = _unavailable_report(
            "invalid_allocation_weight: explicit allocation weights must be finite numbers "
            f"(invalid: {', '.join(invalid_weight_ids)}).",
            returns,
            weights=None,
        )
        report["reason_code"] = "invalid_allocation_weight"
        report["fixed_income_risk"] = fixed_income
        return report
    weights, weights_basis = _weights(allocation, ids)
    coverage = _weight_coverage(allocation, ids, weights_basis)
    if returns.empty or len(ids) < 2:
        report = _unavailable_report("At least two instruments with adjusted-price returns are required.", returns, weights)
        report["portfolio"].update(coverage)
        report["fixed_income_risk"] = fixed_income
        return report
    if len(returns.dropna(how="any")) < 2:
        report = _unavailable_report(
            "shared_return_history_unavailable: at least two complete return observations are required.",
            returns,
            weights,
        )
        report["portfolio"].update(coverage)
        report["fixed_income_risk"] = fixed_income
        report["reason_code"] = "shared_return_history_unavailable"
        return report
    covariances, estimator_meta = _covariance_estimators(returns, factor_report, ewma_lambda=ewma_lambda, shrinkage_alpha=shrinkage_alpha)
    comparison, selected, validation_warnings = _out_of_sample_selection(returns, factor_report, ewma_lambda=ewma_lambda, shrinkage_alpha=shrinkage_alpha)
    selected_covariance = covariances.get(selected, pd.DataFrame()).reindex(index=ids, columns=ids)
    if selected_covariance.empty:
        selected = "sample"
        selected_covariance = covariances["sample"]
        validation_warnings.append("selected_estimator_unavailable_fallback_sample")
    contribution, portfolio = _portfolio_contributions(selected_covariance, weights)
    portfolio["weights_basis"] = weights_basis
    portfolio.update(coverage)
    if coverage["unpriced_instruments"]:
        # Unpriced holdings carry risk that cannot be measured: the headline volatility is withheld
        # (never the priced-subset figure presented as the whole portfolio) and the report is partial.
        portfolio["priced_annualised_volatility"] = portfolio.get("annualised_volatility")
        portfolio["annualised_volatility"] = None
    # With an unpriced holding these three describe the priced subset only, and say so.
    scope = "priced_subset" if coverage["unpriced_instruments"] else "portfolio"
    bootstrap = _with_scope(_bootstrap_uncertainty(returns, weights, block_size=block_size, repetitions=bootstrap_reps, seed=seed), scope)
    regimes = _regime_report(returns, weights)
    regimes["scope"] = scope
    tail_risk = _with_scope(_tail_risk_report(returns, weights, prices, allocation), scope)
    diagnostics = {
        "model_version": ROBUST_RISK_MODEL_VERSION,
        "window": int(window),
        "ewma_lambda": float(ewma_lambda),
        "shrinkage_alpha": float(shrinkage_alpha),
        "block_size": int(block_size),
        "bootstrap_repetitions": int(bootstrap_reps),
        "estimators": estimator_meta,
        "out_of_sample": comparison.to_dict("records"),
        "selection_method": "lowest validation covariance Frobenius error; sample baseline if validation is unavailable",
        "weights_basis": weights_basis,
        "covariance_basis": "weights applied to the log-return covariance (linear approximation)",
        "weight_coverage": coverage,
        "factor_model_validation": FACTOR_MODEL_VALIDATION_NOTE if not covariances["factor_model"].empty else None,
        "warnings": validation_warnings,
    }
    warnings = [*validation_warnings]
    if coverage["unpriced_instruments"]:
        warnings.append("unpriced_holdings_excluded")
    if weights_basis == EQUAL_WEIGHT_FALLBACK_BASIS:
        warnings.append(EQUAL_WEIGHT_FALLBACK_BASIS)
    if bootstrap.get("status") not in {"available", "partial"}:
        warnings.append("bootstrap_uncertainty_unavailable")
    if tail_risk.get("liquidity_adjusted", {}).get("status") != "available":
        warnings.append("liquidity_adjusted_risk_unavailable")
    if len(returns) < 60:
        warnings.append("short_return_history")
    status = "available" if not warnings else "partial"
    return {
        "status": status,
        "message": "Covariance, tail-risk and estimator-selection evidence; execution_allowed=false.",
        "model_version": ROBUST_RISK_MODEL_VERSION,
        "execution_allowed": False,
        "returns": returns,
        "covariances": covariances,
        "estimator_comparison": comparison,
        "selected_estimator": selected,
        "portfolio_contributions": contribution,
        "portfolio": portfolio,
        "bootstrap": bootstrap,
        "regimes": regimes,
        "tail_risk": tail_risk,
        "volatility_forecast": _volatility_forecast(returns, weights, coverage),
        "diagnostics": diagnostics,
        "warnings": warnings,
        "fixed_income_risk": fixed_income,
    }


def _with_scope(report: dict[str, object], scope: str) -> dict[str, object]:
    """Label what a section describes; an available section of a priced subset is partial."""

    labelled = {**report, "scope": scope}
    if scope == "priced_subset" and labelled.get("status") == "available":
        labelled["status"] = "partial"
    return labelled


def expected_shortfall(returns, alpha: float = 0.05) -> float:
    """Exact discrete expected shortfall (Acerbi-Tasche): the mean return of the worst `alpha` share of the sample.

    The observation that crosses the tail probability enters with the remaining fractional mass.
    """

    ordered = np.sort(np.asarray(returns, dtype=float))
    mass = float(alpha) * len(ordered)
    whole = min(int(math.floor(mass + 1e-9)), len(ordered))
    tail = float(ordered[:whole].sum())
    if whole < len(ordered) and mass > whole:
        tail += (mass - whole) * float(ordered[whole])
    return tail / mass


def _portfolio_log_returns(clean: pd.DataFrame, vector: np.ndarray) -> pd.Series:
    """Log return of the mix of simple returns (weights restored at each observation)."""

    return np.log1p(np.expm1(clean) @ vector)


def integrate_fixed_income_risk(
    records: tuple[FixedIncomeRiskRecord, ...],
) -> dict[str, object]:
    """Ingest debt component/scenario evidence without converting unknowns to zero."""

    if not records:
        return {
            "status": "unavailable",
            "components": [],
            "marginal_contributions": [],
            "scenarios": [],
            "reason_codes": ["fixed_income_records_unavailable"],
            "execution_allowed": False,
        }
    components = []
    marginal = []
    for record in records:
        for name, component in record.components.items():
            components.append(
                {
                    "instrument_id": record.instrument_id,
                    "component": name,
                    "value": component.value,
                    "unit": component.unit,
                    "coverage": component.coverage,
                    "unknown_amount": component.unknown_amount,
                    "support": component.support,
                }
            )
        marginal.append(
            {
                "instrument_id": record.instrument_id,
                "position_face_value": record.position_face_value,
                "scenario_known_pnl": {
                    row.scenario_id: row.known_component_total for row in record.scenarios
                },
                "scenario_total_pnl": {
                    row.scenario_id: row.total_pnl for row in record.scenarios
                },
                "unit": next((row.unit for row in record.scenarios), None),
                "coverage": (
                    sum((row.coverage for row in record.scenarios), Decimal("0"))
                    / Decimal(len(record.scenarios))
                    if record.scenarios
                    else Decimal("0")
                ),
            }
        )
    scenario_ids = sorted({row.scenario_id for record in records for row in record.scenarios})
    if not scenario_ids:
        return {
            "status": "unavailable",
            "components": components,
            "marginal_contributions": marginal,
            "scenarios": [],
            "reason_codes": ["fixed_income_scenarios_unavailable"],
            "execution_allowed": False,
        }
    scenarios = []
    for scenario_id in scenario_ids:
        matched = [
            (record, next((row for row in record.scenarios if row.scenario_id == scenario_id), None))
            for record in records
        ]
        units = {row.unit for _, row in matched if row is not None}
        missing = [record.instrument_id for record, row in matched if row is None]
        unknown = sorted(
            {
                name
                for _, row in matched
                if row is not None
                for name in row.unknown_components
            }
        )
        # Known P&L is only summable inside one unit; mixed units stay unknown, never added.
        known = (
            sum(
                (row.known_component_total for _, row in matched if row is not None),
                Decimal("0"),
            )
            if len(units) == 1
            else None
        )
        reconciled = not missing and not unknown and len(units) == 1
        scenarios.append(
            {
                "scenario_id": scenario_id,
                "known_component_total": known,
                "total_pnl": known if reconciled else None,
                "unit": next(iter(units)) if len(units) == 1 else None,
                # Component coverage (missing instruments count as zero), not instrument presence.
                "coverage": sum(
                    (row.coverage for _, row in matched if row is not None), Decimal("0")
                )
                / Decimal(len(records)),
                "missing_instruments": missing,
                "unknown_components": unknown,
                "reconciled": reconciled,
            }
        )
    partial = any(row["total_pnl"] is None for row in scenarios)
    return {
        "status": "partial" if partial else "available",
        "components": components,
        "marginal_contributions": marginal,
        "scenarios": scenarios,
        "execution_allowed": False,
    }


def covariance_estimators(
    returns: pd.DataFrame,
    *,
    factor_report: dict[str, object] | None = None,
    ewma_lambda: float = 0.97,
    shrinkage_alpha: float = 0.10,
) -> dict[str, pd.DataFrame]:
    """Public covariance-estimator contract used by optimisers and tests."""

    return _covariance_estimators(returns, factor_report, ewma_lambda=ewma_lambda, shrinkage_alpha=shrinkage_alpha)[0]


def ledoit_wolf_covariance(returns: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, object]]:
    """Ledoit-Wolf (2004) shrinkage toward a scaled identity, numpy only.

    ``returns`` must be the training window only.  The result is the *daily*
    unbiased-scaled covariance; callers annualise it.  The shrinkage intensity
    is estimated from the same window (no outside information, no look-ahead).
    An unavailable status is returned for fewer than two complete rows.
    """

    complete = returns.dropna(how="any") if returns is not None else pd.DataFrame()
    observations, assets = complete.shape
    if observations < 2 or assets < 1:
        return pd.DataFrame(), {"status": "unavailable", "reason_code": "insufficient_sample", "observations": int(observations)}
    values = complete.to_numpy(float)
    if not np.isfinite(values).all():
        return pd.DataFrame(), {"status": "unavailable", "reason_code": "non_finite_returns", "observations": int(observations)}
    centred = values - values.mean(axis=0)
    sample = centred.T @ centred / observations
    mean_variance = float(np.trace(sample) / assets)
    dispersion = float(np.sum((sample - mean_variance * np.eye(assets)) ** 2))
    fourth = float(np.sum(np.sum(centred**2, axis=1) ** 2)) / observations**2
    estimation = max(fourth - float(np.sum(sample**2)) / observations, 0.0)
    intensity = 1.0 if dispersion <= 1e-18 else float(min(estimation, dispersion) / dispersion)
    shrunk = intensity * mean_variance * np.eye(assets) + (1.0 - intensity) * sample
    shrunk = shrunk * observations / (observations - 1.0)
    shrunk = (shrunk + shrunk.T) / 2.0
    frame = pd.DataFrame(shrunk, index=complete.columns, columns=complete.columns)
    return frame, {
        "status": "available",
        "estimator": "ledoit_wolf_scaled_identity",
        "shrinkage_intensity": intensity,
        "observations": int(observations),
        "assets": int(assets),
    }


def _return_matrix(prices: pd.DataFrame, *, window: int, log: bool = True) -> pd.DataFrame:
    """Adjusted-close returns (log by default, simple when ``log`` is False); the one builder for both."""

    if prices is None or prices.empty or not {"date", "etf_id", "adjusted_close"}.issubset(prices.columns):
        return pd.DataFrame()
    frame = prices[["date", "etf_id", "adjusted_close"]].copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame["adjusted_close"] = pd.to_numeric(frame["adjusted_close"], errors="coerce")
    frame = frame.dropna(subset=["date", "etf_id", "adjusted_close"])
    frame = frame[frame["adjusted_close"] > 0]
    if frame.empty:
        return pd.DataFrame()
    pivot = frame.pivot_table(index="date", columns="etf_id", values="adjusted_close", aggfunc="last").sort_index()
    ratio = pivot / pivot.shift(1)
    result = (np.log(ratio) if log else ratio - 1.0).replace([np.inf, -np.inf], np.nan).dropna(how="all")
    return result.tail(int(window)) if window > 0 else result


def _covariance_estimators(
    returns: pd.DataFrame,
    factor_report: dict[str, object] | None,
    *,
    ewma_lambda: float,
    shrinkage_alpha: float,
) -> tuple[dict[str, pd.DataFrame], dict[str, dict[str, object]]]:
    ids = list(returns.columns)
    complete = returns.dropna(how="any")
    if len(complete) < 2:
        unavailable = {name: pd.DataFrame() for name in ESTIMATOR_NAMES}
        return unavailable, {
            "sample": {"status": "unavailable", "reason_code": "shared_return_history_unavailable"}
        }
    sample_daily = complete.cov().reindex(index=ids, columns=ids)
    ewma_daily = _ewma_covariance(complete, ewma_lambda)
    diagonal_daily = pd.DataFrame(np.diag(np.diag(sample_daily.to_numpy(float))), index=ids, columns=ids)
    target_daily = diagonal_daily
    shrinkage_daily = (1.0 - float(shrinkage_alpha)) * sample_daily + float(shrinkage_alpha) * target_daily
    clipped = _winsorise(complete)
    robust_daily = clipped.cov().reindex(index=ids, columns=ids)
    oas_daily = _oas_covariance(complete)
    raw_matrices = {
        "sample": sample_daily * ANNUALISATION_FACTOR,
        "ewma": ewma_daily * ANNUALISATION_FACTOR,
        "shrinkage": shrinkage_daily * ANNUALISATION_FACTOR,
        "robust": robust_daily * ANNUALISATION_FACTOR,
        "diagonal": diagonal_daily * ANNUALISATION_FACTOR,
        "oas": oas_daily * ANNUALISATION_FACTOR,
    }
    matrices: dict[str, pd.DataFrame] = {}
    repair_metadata: dict[str, dict[str, object]] = {}
    for name, raw_matrix in raw_matrices.items():
        matrices[name], repair_metadata[name] = _psd_repair(raw_matrix, ids)
    factor_matrix = _factor_covariance(factor_report, ids)
    if factor_matrix is not None:
        matrices["factor_model"], repair_metadata["factor_model"] = _psd_repair(factor_matrix, ids)
    else:
        matrices["factor_model"] = pd.DataFrame()
        repair_metadata["factor_model"] = {
            "status": "unavailable",
            "reason_code": "factor_model_inputs_incomplete",
        }
    meta = {name: _covariance_diagnostics(matrix, len(complete), name) for name, matrix in matrices.items() if not matrix.empty}
    for name, matrix in matrices.items():
        if matrix.empty:
            meta[name] = dict(repair_metadata[name])
    for name, details in repair_metadata.items():
        if name in meta:
            meta[name].update(details)
    if "ewma" in meta:
        meta["ewma"]["effective_sample"] = _ewma_effective_sample(len(complete), ewma_lambda)
    return matrices, meta


def _oas_covariance(returns: pd.DataFrame) -> pd.DataFrame:
    """Oracle approximating shrinkage (Chen et al. 2010), daily, unbiased-scaled like ``cov()``."""

    from sklearn.covariance import oas

    values = returns.to_numpy(float)
    if not np.isfinite(values).all():
        return pd.DataFrame(np.nan, index=returns.columns, columns=returns.columns)
    shrunk, _ = oas(values)
    scaled = shrunk * len(returns) / (len(returns) - 1.0)
    return pd.DataFrame(scaled, index=returns.columns, columns=returns.columns)


def _ewma_covariance(returns: pd.DataFrame, lambda_: float) -> pd.DataFrame:
    """EWMA covariance: weights that sum to 1, the weighted mean removed, no factor 1 / (1 - sum w^2).

    This is the usual EWMA definition. At lambda 0.94 and 252 rows the unbiased factor would be 1.0319
    (effective rows 32.3), so the variance is 3.1 % below it; a change moves every stored risk value.
    """

    value = float(np.clip(lambda_, 0.0, 0.9999))
    observations = len(returns)
    if observations == 0:
        return pd.DataFrame()
    weights = (1.0 - value) * value ** np.arange(observations - 1, -1, -1)
    weights = weights / max(float(weights.sum()), 1e-12)
    centre = np.average(returns.to_numpy(float), axis=0, weights=weights)
    demeaned = returns.to_numpy(float) - centre
    covariance = (demeaned * weights[:, None]).T @ demeaned
    return pd.DataFrame(covariance, index=returns.columns, columns=returns.columns)


def _ewma_effective_sample(observations: int, lambda_: float) -> float:
    """Kish effective sample size (sum w)^2 / sum w^2 of the EWMA weights actually applied."""

    value = float(np.clip(lambda_, 0.0, 0.9999))
    weights = value ** np.arange(max(int(observations), 0) - 1, -1, -1)
    squares = float((weights**2).sum())
    return float(weights.sum() ** 2 / squares) if squares > 0 else 0.0


def _winsorise(returns: pd.DataFrame) -> pd.DataFrame:
    frame = returns.copy()
    for column in frame.columns:
        series = pd.to_numeric(frame[column], errors="coerce")
        median = float(series.median())
        scale = 1.4826 * float((series - median).abs().median())
        scale = scale if np.isfinite(scale) and scale > 1e-12 else float(series.std(ddof=0))
        if np.isfinite(scale) and scale > 1e-12:
            frame[column] = series.clip(median - 3.0 * scale, median + 3.0 * scale)
    return frame


def _factor_covariance(factor_report: dict[str, object] | None, ids: list[str]) -> pd.DataFrame | None:
    if not isinstance(factor_report, dict):
        return None
    covariance = factor_report.get("factor_covariance")
    exposures = factor_report.get("exposure_matrix")
    specific = factor_report.get("specific_risk")
    if not isinstance(covariance, pd.DataFrame) or covariance.empty or not isinstance(exposures, pd.DataFrame) or exposures.empty:
        return None
    factors = list(covariance.columns)
    if not factors or any(factor not in exposures.columns for factor in factors):
        return None
    exposure_matrix = exposures.reindex(index=ids, columns=factors)
    factor_matrix = covariance.reindex(index=factors, columns=factors)
    if exposure_matrix.isna().to_numpy().any() or factor_matrix.isna().to_numpy().any():
        return None
    matrix = exposure_matrix.to_numpy(float)
    factor_covariance = factor_matrix.to_numpy(float) * ANNUALISATION_FACTOR
    if not np.isfinite(matrix).all() or not np.isfinite(factor_covariance).all():
        return None
    result = matrix @ factor_covariance @ matrix.T
    if not isinstance(specific, pd.DataFrame) or not {"instrument_id", "specific_vol_ann"}.issubset(specific.columns):
        return None
    specific_vol = pd.to_numeric(specific.set_index("instrument_id")["specific_vol_ann"], errors="coerce").reindex(ids)
    if specific_vol.isna().any() or not np.isfinite(specific_vol.to_numpy(float)).all():
        return None
    result = result + np.diag(specific_vol.to_numpy(float) ** 2)
    return pd.DataFrame(result, index=ids, columns=ids)


def _psd_repair(matrix: pd.DataFrame, ids: list[str]) -> tuple[pd.DataFrame, dict[str, object]]:
    numeric = matrix.reindex(index=ids, columns=ids).to_numpy(float)
    if not np.isfinite(numeric).all():
        return pd.DataFrame(), {"regularised": False, "status": "unavailable", "reason_code": "non_finite_covariance"}
    numeric = (numeric + numeric.T) / 2.0
    if not numeric.size:
        return pd.DataFrame(index=ids, columns=ids, dtype=float), {"regularised": False}
    raw_eigenvalues, eigenvectors = np.linalg.eigh(numeric)
    scale = max(float(np.nanmax(np.diag(numeric))), 0.0)
    floor = max(scale * 1e-10, 1e-12)
    repaired_eigenvalues = np.maximum(raw_eigenvalues, floor)
    repaired = eigenvectors @ np.diag(repaired_eigenvalues) @ eigenvectors.T
    return pd.DataFrame(repaired, index=ids, columns=ids), {"regularised": bool(np.any(raw_eigenvalues < floor)), "minimum_eigenvalue_before": float(raw_eigenvalues.min()), "minimum_eigenvalue_after": float(repaired_eigenvalues.min())}


def _covariance_diagnostics(matrix: pd.DataFrame, sample_count: int, estimator: str) -> dict[str, object]:
    values = matrix.to_numpy(float)
    eigenvalues = np.linalg.eigvalsh((values + values.T) / 2.0) if values.size else np.array([])
    condition = _condition_number(values)
    return {
        "estimator": estimator,
        "sample_count": int(sample_count),
        "effective_sample": float(sample_count),
        "condition_number": condition,
        "minimum_eigenvalue": float(eigenvalues.min()) if len(eigenvalues) else None,
        "maximum_eigenvalue": float(eigenvalues.max()) if len(eigenvalues) else None,
        "positive_semidefinite": bool(len(eigenvalues) == 0 or eigenvalues.min() >= -1e-10),
        "stable": bool(condition is None or condition < 1e10),
    }


def _out_of_sample_selection(returns: pd.DataFrame, factor_report: dict[str, object] | None, *, ewma_lambda: float, shrinkage_alpha: float) -> tuple[pd.DataFrame, str, list[str]]:
    if len(returns) < 30:
        return pd.DataFrame(columns=["estimator", "validation_error", "validation_observations", "selected"]), "sample", ["out_of_sample_validation_unavailable"]
    split = max(10, int(len(returns) * 0.7))
    train, validation = returns.iloc[:split], returns.iloc[split:]
    unavailable = (pd.DataFrame(columns=["estimator", "validation_error", "validation_observations", "selected"]), "sample", ["out_of_sample_validation_unavailable"])
    if len(validation.dropna(how="any")) < 2:
        return unavailable
    # The factor report is fitted on the full window supplied by the caller, so its covariance
    # and specific risk already contain the validation observations. Scoring it against that same
    # validation window would be look-ahead: only estimators fitted on ``train`` are compared.
    train_matrices, _ = _covariance_estimators(train, None, ewma_lambda=ewma_lambda, shrinkage_alpha=shrinkage_alpha)
    realised = validation.dropna(how="any").cov() * ANNUALISATION_FACTOR
    realised, _ = _psd_repair(realised, list(returns.columns))
    if realised.empty:
        return unavailable
    denominator = max(float(np.linalg.norm(realised.to_numpy(float), ord="fro")), 1e-12)
    rows: list[dict[str, object]] = []
    for estimator, matrix in train_matrices.items():
        if matrix.empty or not np.isfinite(matrix.to_numpy(float)).all():
            continue
        error = float(np.linalg.norm(matrix.reindex(index=returns.columns, columns=returns.columns).to_numpy(float) - realised.to_numpy(float), ord="fro") / denominator)
        rows.append({"estimator": estimator, "validation_error": error, "validation_observations": int(len(validation.dropna(how="any"))), "selected": False})
    if not rows:
        return pd.DataFrame(columns=["estimator", "validation_error", "validation_observations", "selected"]), "sample", ["out_of_sample_estimators_unavailable"]
    selected_index = int(np.argmin([float(row["validation_error"]) for row in rows]))
    rows[selected_index]["selected"] = True
    return pd.DataFrame(rows).sort_values("validation_error", kind="stable").reset_index(drop=True), str(rows[selected_index]["estimator"]), []


def _portfolio_contributions(covariance: pd.DataFrame, weights: pd.Series) -> tuple[pd.DataFrame, dict[str, object]]:
    if covariance.empty:
        return pd.DataFrame(columns=["instrument_id", "weight", "variance_contribution", "variance_share"]), {"annualised_volatility": None, "component_share_sum": None}
    ids = list(covariance.index)
    vector = weights.reindex(ids).fillna(0.0).to_numpy(float)
    matrix = covariance.to_numpy(float)
    contributions = vector * (matrix @ vector)
    total = float(vector @ matrix @ vector)
    total = max(0.0, total)
    denominator = total if total > 0 else 1.0
    frame = pd.DataFrame({"instrument_id": ids, "weight": vector, "variance_contribution": contributions, "variance_share": contributions / denominator})
    return frame.sort_values("variance_share", ascending=False).reset_index(drop=True), {"annualised_volatility": float(np.sqrt(total)), "variance": total, "component_share_sum": float((contributions / denominator).sum()), "weight_sum": float(vector.sum())}


def _bootstrap_uncertainty(returns: pd.DataFrame, weights: pd.Series, *, block_size: int, repetitions: int, seed: int) -> dict[str, object]:
    clean = returns.dropna(how="any")
    if len(clean) < max(20, block_size * 2) or repetitions <= 0:
        return {"status": "unavailable", "observations": int(len(clean)), "repetitions": int(repetitions)}
    if repetitions < 2:
        return {
            "status": "unavailable",
            "reason_code": "bootstrap_repetitions_insufficient",
            "message": "At least two bootstrap repetitions are required for a standard deviation.",
            "observations": int(len(clean)),
            "repetitions": int(repetitions),
        }
    vector = weights.reindex(clean.columns).fillna(0.0).to_numpy(float)
    rng = np.random.default_rng(seed)
    block = max(1, min(int(block_size), len(clean)))
    values: list[float] = []
    blocks = -(-len(clean) // block)
    for _ in range(int(repetitions)):
        # Circular blocks: every row has the same inclusion probability (T-E02, REAUDIT-013).
        starts = rng.integers(0, len(clean), size=blocks)
        sample = clean.iloc[circular_block_index(starts, len(clean), block)]
        covariance = sample.cov().to_numpy(float) * ANNUALISATION_FACTOR
        values.append(float(np.sqrt(max(0.0, vector @ covariance @ vector))))
    distribution = np.asarray(values, dtype=float)
    if not np.isfinite(distribution).all() or not np.isfinite(distribution.std(ddof=1)):
        return {"status": "unavailable", "reason_code": "bootstrap_distribution_non_finite", "observations": int(len(clean)), "repetitions": int(repetitions)}
    return {"status": "available", "observations": int(len(clean)), "repetitions": int(repetitions), "seed": int(seed), "block_size": int(block), "mean": float(distribution.mean()), "lower_5": float(np.quantile(distribution, 0.05)), "upper_95": float(np.quantile(distribution, 0.95)), "standard_deviation": float(distribution.std(ddof=1))}


def _volatility_forecast(returns: pd.DataFrame, weights: pd.Series, coverage: dict[str, object]) -> dict[str, object]:
    """INT-14 shadow challenger: GJR-GARCH(1,1) annualised volatility of the weighted log return, next 20 sessions."""

    base: dict[str, object] = {"model": "gjr_garch", "horizon_sessions": VOLATILITY_FORECAST_HORIZON, "annualised_volatility": None}
    if coverage.get("unpriced_instruments"):
        return base | {"status": "unavailable", "reason": "unpriced holdings carry unmeasured risk"}
    held = [instrument for instrument in returns.columns if weights.get(instrument, 0.0) != 0.0]
    if not held:
        return base | {"status": "unavailable", "reason": "no invested weight to forecast"}
    clean = returns[held].dropna(how="any")
    if len(clean) < MIN_VOLATILITY_FORECAST_OBSERVATIONS:
        return base | {"status": "unavailable", "reason": f"at least {MIN_VOLATILITY_FORECAST_OBSERVATIONS} shared return observations are required"}
    portfolio = _portfolio_log_returns(clean, weights.reindex(held).to_numpy(float))
    forecast = gjr_garch_variance_forecast(portfolio, VOLATILITY_FORECAST_HORIZON)
    volatility = float(np.sqrt(forecast.variance * ANNUALISATION_FACTOR / VOLATILITY_FORECAST_HORIZON)) if np.isfinite(forecast.variance) else None
    return base | {"annualised_volatility": volatility, "status": forecast.status, "reason": forecast.reason}


def _regime_report(returns: pd.DataFrame, weights: pd.Series) -> pd.DataFrame:
    clean = returns.dropna(how="any")
    if clean.empty:
        return pd.DataFrame(columns=["regime", "observations", "portfolio_vol_ann", "market_abs_return_median"])
    market_abs = clean.mean(axis=1).abs()
    threshold = float(market_abs.median())
    regimes = np.where(market_abs >= threshold, "stress", "calm")
    portfolio = _portfolio_log_returns(clean, weights.reindex(clean.columns).fillna(0.0).to_numpy(float))
    rows = []
    for regime in ("calm", "stress"):
        values = portfolio[pd.Series(regimes, index=clean.index) == regime]
        rows.append({"regime": regime, "observations": int(len(values)), "portfolio_vol_ann": float(values.std(ddof=1) * np.sqrt(ANNUALISATION_FACTOR)) if len(values) >= 2 else None, "market_abs_return_median": threshold})
    return pd.DataFrame(rows)


def _tail_risk_report(returns: pd.DataFrame, weights: pd.Series, prices: pd.DataFrame, allocation: pd.DataFrame | None) -> dict[str, object]:
    clean = returns.dropna(how="any")
    if clean.empty:
        return {"status": "unavailable", "portfolio": {}, "tail_dependence": {}, "liquidity_adjusted": {"status": "unavailable"}}
    vector = weights.reindex(clean.columns).fillna(0.0).to_numpy(float)
    portfolio = _portfolio_log_returns(clean, vector)
    simple = np.expm1(portfolio)
    threshold = float(simple.quantile(0.05))
    # Wealth starts at 1.0 before the first return so an immediate loss is a drawdown.
    cumulative = np.concatenate([[1.0], np.exp(portfolio.cumsum().to_numpy(float))])
    drawdown = cumulative / np.maximum.accumulate(cumulative) - 1.0
    # Loss-positive convention: VaR/ES are loss magnitudes floored at 0; the raw signed 5% quantile
    # return stays visible so a positive-only sample is not reported as a negative "loss".
    shortfall = float(max(0.0, -expected_shortfall(simple.to_numpy(float))))
    tail_dependence = _tail_dependence(clean)
    liquidity = _liquidity_adjusted_risk(prices, allocation, clean, vector)
    return {
        "status": "available",
        "portfolio": {
            "observations": int(len(portfolio)),
            # Downside deviation against a zero target over ALL observations (non-losses contribute 0).
            "downside_vol_ann": float(np.sqrt(np.mean(np.minimum(portfolio.to_numpy(float), 0.0) ** 2) * ANNUALISATION_FACTOR)) if len(portfolio) >= 2 else None,
            "downside_target": 0.0,
            "var_sign_convention": "loss_positive_floored_at_zero",
            "var_95": float(max(0.0, -threshold)),
            "return_quantile_05": float(threshold),
            "expected_shortfall_95": shortfall,
            "tail_return_basis": "simple_daily_return",
            "expected_shortfall_method": "exact_discrete_tail_mass",
            "max_drawdown": float(drawdown.min()),
        },
        "tail_dependence": tail_dependence,
        "liquidity_adjusted": liquidity,
    }


def _tail_dependence(returns: pd.DataFrame) -> dict[str, object]:
    if returns.shape[1] < 2:
        return {"status": "unavailable", "mean_lower_tail_dependence": None, "pairs": 0}
    # Exactly k tail events per asset (rank-based, ties broken by time order), so both conditioning
    # denominators are equal and the estimate does not depend on column order or tied quantiles.
    tail_count = max(1, int(np.ceil(0.05 * len(returns))))
    events = returns.rank(method="first").le(tail_count)
    values: list[float] = []
    for left_index, left in enumerate(returns.columns):
        for right in returns.columns[left_index + 1 :]:
            values.append(float((events[left] & events[right]).sum() / tail_count))
    values = [value for value in values if np.isfinite(value)]
    return {"status": "available" if values else "unavailable", "mean_lower_tail_dependence": float(np.mean(values)) if values else None, "pairs": len(values), "quantile": 0.05}


def _liquidity_adjusted_risk(prices: pd.DataFrame, allocation: pd.DataFrame | None, returns: pd.DataFrame, weights: np.ndarray) -> dict[str, object]:
    required = {"date", "etf_id", "adjusted_close", "volume"}
    if prices is None or prices.empty or not required.issubset(prices.columns):
        return {"status": "unavailable", "message": "Volume and adjusted-price fields are required for the transparent liquidity proxy."}
    frame = prices.copy()
    # Same lookback as the return window: only price rows on the dates the returns cover.
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    if returns.empty:
        return {"status": "unavailable", "message": "No return window is available to bound the liquidity proxy."}
    frame = frame[frame["date"].between(pd.Timestamp(returns.index.min()), pd.Timestamp(returns.index.max()))]
    # The proxy is the participation of a EUR 10,000 portfolio: the traded value must be in EUR (no FX input here).
    held = [name for name, weight in zip(returns.columns, weights) if weight != 0.0]
    if "currency" in frame.columns:
        in_eur = frame["currency"].eq("EUR").groupby(frame["etf_id"]).all()
        other = [name for name in held if name in in_eur.index and not bool(in_eur[name])]
    else:
        other = held
    if other:
        return {"status": "unavailable", "message": f"The liquidity proxy needs traded value in EUR; other quote currencies: {', '.join(sorted(str(name) for name in other))}."}
    value_column = "close" if "close" in frame.columns else "adjusted_close"
    frame[value_column] = pd.to_numeric(frame[value_column], errors="coerce")
    frame["volume"] = pd.to_numeric(frame["volume"], errors="coerce")
    frame["dollar_volume"] = frame[value_column] * frame["volume"]
    average = frame.groupby("etf_id")["dollar_volume"].mean().reindex(returns.columns)
    if not np.isfinite(average.to_numpy(dtype=float)).all() or (average <= 0).any():
        return {"status": "unavailable", "message": "At least one instrument lacks a positive average traded-value proxy."}
    # Short positions also need to be traded: pressure uses the absolute weight.
    pressure = np.abs(weights) / np.maximum(average.to_numpy(float), 1e-12)
    multiplier = float(np.sqrt(1.0 + np.mean(np.clip(pressure * 10_000.0, 0.0, 100.0))))
    return {"status": "available", "method": "sqrt(1 + mean(participation of a EUR 10,000 portfolio in average traded value))", "mean_pressure": float(np.mean(pressure)), "multiplier": multiplier, "portfolio_vol_multiplier": multiplier}


def _weight_column(allocation: pd.DataFrame) -> str | None:
    return "current_weight" if "current_weight" in allocation.columns else "target_weight" if "target_weight" in allocation.columns else None


def _weights(allocation: pd.DataFrame | None, ids: list[str]) -> tuple[pd.Series, str]:
    """Return portfolio weights and their basis.

    Explicit allocation evidence is honoured as given, including an all-zero (cash-only)
    allocation. Equal weight is used only when no allocation weights are supplied at all
    and is labelled as an illustrative fallback.
    """

    equal = pd.Series(1.0 / max(1, len(ids)), index=ids, dtype=float)
    if allocation is None or allocation.empty or "etf_id" not in allocation.columns:
        return equal, EQUAL_WEIGHT_FALLBACK_BASIS
    column = _weight_column(allocation)
    if column is None:
        return equal, EQUAL_WEIGHT_FALLBACK_BASIS
    frame = allocation[["etf_id", column]].copy()
    frame[column] = pd.to_numeric(frame[column], errors="raise")
    weights = frame.groupby("etf_id")[column].sum().reindex(ids, fill_value=0.0)
    return weights.astype(float), "allocation_weights"


def _invalid_weight_ids(allocation: pd.DataFrame | None) -> list[str]:
    """Allocation rows whose explicit weight is missing, non-numeric or non-finite (never read as 0)."""

    if allocation is None or allocation.empty or "etf_id" not in allocation.columns:
        return []
    column = _weight_column(allocation)
    if column is None:
        return []
    values = pd.to_numeric(allocation[column], errors="coerce")
    invalid = ~np.isfinite(values.to_numpy(float))
    return sorted({str(item) for item in allocation.loc[invalid, "etf_id"]})


def _weight_coverage(allocation: pd.DataFrame | None, ids: list[str], weights_basis: str) -> dict[str, object]:
    """Share of gross allocation weight that has an adjusted-price return series."""

    empty: dict[str, object] = {"weight_coverage": 1.0, "unpriced_instruments": [], "unpriced_weight": 0.0}
    if weights_basis != "allocation_weights" or allocation is None:
        return empty
    column = _weight_column(allocation)
    held = pd.to_numeric(allocation[column], errors="coerce").groupby(allocation["etf_id"].astype(str)).sum()
    held = held[held.abs() > 0]
    gross = float(held.abs().sum())
    if gross <= 0:
        return empty
    unpriced = held[~held.index.isin([str(item) for item in ids])]
    unpriced_weight = float(unpriced.abs().sum())
    return {
        "weight_coverage": float(1.0 - unpriced_weight / gross),
        "unpriced_instruments": sorted(unpriced.index),
        "unpriced_weight": unpriced_weight,
    }


def _unavailable_report(message: str, returns: pd.DataFrame, weights: pd.Series | None) -> dict[str, object]:
    return {
        "status": "unavailable",
        "message": message,
        "volatility_forecast": {
            "model": "gjr_garch", "horizon_sessions": VOLATILITY_FORECAST_HORIZON, "annualised_volatility": None,
            "status": "unavailable", "reason": message,
        },
        "model_version": ROBUST_RISK_MODEL_VERSION,
        "execution_allowed": False,
        "returns": returns,
        "covariances": {name: pd.DataFrame() for name in ESTIMATOR_NAMES},
        "estimator_comparison": pd.DataFrame(columns=["estimator", "validation_error", "validation_observations", "selected"]),
        "selected_estimator": "sample",
        "portfolio_contributions": pd.DataFrame(columns=["instrument_id", "weight", "variance_contribution", "variance_share"]),
        "portfolio": {"annualised_volatility": None, "component_share_sum": None, "weight_sum": None if weights is None else float(weights.sum())},
        "bootstrap": {"status": "unavailable"},
        "regimes": pd.DataFrame(),
        "tail_risk": {"status": "unavailable"},
        "diagnostics": {"model_version": ROBUST_RISK_MODEL_VERSION, "warnings": [message]},
        "warnings": [message],
    }


__all__ = ["ANNUALISATION_FACTOR", "ESTIMATOR_NAMES", "ROBUST_RISK_MODEL_VERSION", "build_robust_risk_report", "covariance_estimators", "integrate_fixed_income_risk", "ledoit_wolf_covariance"]
