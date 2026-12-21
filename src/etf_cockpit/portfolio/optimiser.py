"""Local, deterministic portfolio optimiser contracts.

The optimiser is deliberately dependency-light.  It consumes returns built
from adjusted prices, keeps cash outside the invested weights, and never
creates a broker instruction.  Numerical methods are bounded and every
solution carries feasibility, fallback and binding-constraint evidence.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import math
from typing import Iterable, Mapping

import numpy as np
import pandas as pd

from etf_cockpit.portfolio.optimiser_skfolio import SKFOLIO_METHODS, SkfolioUnavailable, solve_skfolio
from etf_cockpit.portfolio.robust_risk import _covariance_estimators, _out_of_sample_selection, _psd_repair, _return_matrix, expected_shortfall, ledoit_wolf_covariance
from etf_cockpit.validation.inference import circular_block_index

OPTIMISER_MODEL_VERSION = "portfolio-optimiser.v3"
METHODS = (
    "equal_weight",
    "inverse_volatility",
    "minimum_variance",
    "equal_risk_contribution",
    "hrp_like",
    "maximum_diversification",
    "cvar",
    "robust_mean_risk",
)
# ``hrp`` was a heuristic (nearest-neighbour ordering + recursive bisection), not
# canonical hierarchical risk parity.  The old id stays accepted but is reported.
METHOD_ALIASES = {"hrp": "hrp_like"}
ANNUALISATION = 252.0
# Conservative documented defaults (open parameters of #947).
MIN_COVARIANCE_OBSERVATIONS = 20  # fewer shared rows: covariance status is insufficient_sample
RETURN_SHRINKAGE_PRIOR_OBSERVATIONS = 252  # mean shrunk toward zero by n / (n + prior)
CVAR_ALPHA = 0.05
OPTIMALITY_GAP_TOLERANCE = 1e-5  # Frank-Wolfe gap on an objective scaled to O(1)
MIN_CVAR_TAIL_OBSERVATIONS = 5
ROBUST_ESTIMATION_ERROR_Z = 0.5  # penalty = z x standard error of the annual mean (the mean is already shrunk toward zero)
COVARIANCE_SHRINKAGE_MODES = ("ledoit_wolf", "none", "oos_selected")
DEFAULT_COST_BPS = 10.0


class _MethodUnavailable(ValueError):
    """A method cannot be solved from the evidence; never replaced by equal weight."""

    def __init__(self, reason_code: str, message: str, details: Mapping[str, object] | None = None) -> None:
        super().__init__(f"{reason_code}: {message}")
        self.reason_code = reason_code
        self.details = dict(details or {})


@dataclass(frozen=True)
class OptimiserConstraints:
    """Long-only constraints for invested weights.

    ``cash_weight`` is fixed and therefore invested weights sum to its
    complement.  Group labels can represent sector, country, currency or a
    caller-defined factor bucket.  A group cap is advisory unless supplied.
    """

    cash_weight: float = 0.0
    min_weight: float = 0.0
    max_weight: float = 1.0
    turnover_limit: float | None = None
    group_labels: Mapping[str, str] | None = None
    group_max_weights: Mapping[str, float] | None = None


@dataclass(frozen=True)
class OptimiserSolution:
    method: str
    weights: pd.Series
    status: str
    feasible: bool
    objective: float | None
    diagnostics: Mapping[str, object]
    warnings: tuple[str, ...] = ()
    model_version: str = OPTIMISER_MODEL_VERSION
    execution_allowed: bool = False

    @property
    def weight_sum(self) -> float:
        return float(self.weights.sum())


def returns_from_adjusted_prices(prices: pd.DataFrame, *, window: int = 252) -> pd.DataFrame:
    """Build a clean return matrix from explicitly adjusted prices.

    Raw close is never substituted.  A missing adjusted-price column is a
    visible unavailable state rather than a silent change in methodology.
    """

    return _return_matrix(prices, window=window, log=False)


class PortfolioOptimiser:
    """Solve transparent local portfolio candidates with bounded fallbacks."""

    def __init__(self, returns: pd.DataFrame, *, seed: int = 42, covariance_shrinkage: str = "ledoit_wolf") -> None:
        if covariance_shrinkage not in COVARIANCE_SHRINKAGE_MODES:
            raise ValueError(f"covariance_shrinkage must be one of {COVARIANCE_SHRINKAGE_MODES}")
        self.covariance_shrinkage = covariance_shrinkage
        self.input_issues: list[str] = []
        self.returns = _clean_returns(returns, self.input_issues)
        self.seed = int(seed)
        self.ids = list(self.returns.columns)
        # Annual units throughout: mean = daily mean x 252 and covariance = daily covariance x 252,
        # estimated on the supplied (training) window only.
        self.covariance, self.covariance_diagnostics = _covariance(self.returns, covariance_shrinkage)
        self.historical_mean_annual = self.returns.mean() * ANNUALISATION if not self.returns.empty else pd.Series(dtype=float)
        # A historical mean is not an expected alpha: it is shrunk toward the zero active baseline.
        # Promoted Part 3 forecasts (#811) enter only through the explicit ``expected_returns`` argument.
        self.return_shrinkage_factor = _return_shrinkage_factor(len(self.returns))
        self.expected_returns = self.historical_mean_annual * self.return_shrinkage_factor
        self.expected_return_basis = "historical_mean_shrunk_toward_zero_baseline"

    def solve(
        self,
        method: str,
        *,
        constraints: OptimiserConstraints | None = None,
        current_weights: Mapping[str, float] | pd.Series | None = None,
        expected_returns: Mapping[str, float] | pd.Series | None = None,
    ) -> OptimiserSolution:
        """Solve one method.  Turnover is the full L1 distance to ``current_weights``.

        Every holding must be in the universe and a turnover limit needs the holdings: both fail closed
        (``unavailable``).  Without a limit, ``None`` holdings solve and the reported turnover is ``None``.
        """

        requested = str(method).strip().lower()
        alias_warnings: tuple[str, ...] = ()
        if requested in METHOD_ALIASES:
            alias_warnings = (f"deprecated_method_alias:{requested}->{METHOD_ALIASES[requested]}",)
            requested = METHOD_ALIASES[requested]
        ignored = (f"expected_returns_ignored:{requested}",) if expected_returns is not None and requested != "robust_mean_risk" else ()
        alias_warnings = (*alias_warnings, *ignored)
        constraints = constraints or OptimiserConstraints()
        current_for_fallback: pd.Series | None = None
        try:
            _validate_constraints(constraints)
        except (TypeError, ValueError) as exc:
            warning = f"invalid_constraints:{exc}"
            return OptimiserSolution(
                requested,
                pd.Series(dtype=float),
                "unavailable",
                False,
                None,
                {"feasible": False, "reason_code": "invalid_constraints", "warnings": [warning]},
                (warning,),
            )
        try:
            self._validate_inputs()
            # L07: unknown holdings are not zero holdings, and a holding outside the universe is not dropped.
            if current_weights is None and constraints.turnover_limit is not None:
                raise _MethodUnavailable("current_weights_required_for_turnover_limit", "a turnover limit needs the current holdings")
            outside = sorted(str(key) for key, value in dict({} if current_weights is None else current_weights).items() if str(key) not in self.ids and abs(float(value)) > 1e-12)
            if outside:
                raise _MethodUnavailable("current_weights_outside_universe", f"holdings outside the optimiser universe: {', '.join(outside)}", {"detail": outside})
            held = pd.to_numeric(pd.Series(dict({} if current_weights is None else current_weights), dtype=object), errors="coerce")
            unknown = sorted(str(key) for key in held.index[~np.isfinite(held.to_numpy(dtype=float))])
            if unknown:
                raise _MethodUnavailable("current_weights_unknown", f"holdings without a known weight: {', '.join(unknown)}", {"detail": unknown})
            if requested in SKFOLIO_METHODS:
                solution = self._solve_skfolio(requested, constraints, current_weights)
                return replace(solution, warnings=(*ignored, *solution.warnings))
            if requested not in METHODS:
                raise ValueError(f"unsupported optimiser method: {requested}")
            current = None if current_weights is None else _normalise_series(current_weights, self.ids, default=0.0)
            current_for_fallback = current
            if requested == "robust_mean_risk" and expected_returns is not None:
                try:
                    expected = pd.Series(expected_returns, dtype=float).reindex(self.ids)
                except (TypeError, ValueError) as exc:
                    raise ValueError("expected_returns_unavailable: expected means must be numeric") from exc
                if expected.isna().any() or not np.isfinite(expected.to_numpy(float)).all():
                    raise ValueError("expected_returns_unavailable: missing_expected_returns")
            else:
                expected = _normalise_series(expected_returns, self.ids, default=None)
            weights = self._solve_method(requested, constraints, current, expected)
            weights = _project_weights(weights, constraints, self.ids, current)
            diagnostics = _diagnostics(weights, self.covariance, constraints, current)
            diagnostics.update(self._method_context(requested))
            objective, objective_name = _objective(requested, weights, self.returns, self.covariance, expected, self.expected_returns)
            diagnostics["objective_name"] = objective_name
            if requested == "robust_mean_risk":
                terms = _robust_terms(weights, self.returns, self.covariance, expected, self.expected_returns)
                if terms is not None:
                    diagnostics.update({key: terms[key] for key in ("expected_return", "estimation_penalty", "mean_variance_utility")})
            return OptimiserSolution(
                requested,
                weights,
                "success",
                bool(diagnostics["feasible"]),
                objective,
                diagnostics,
                (*alias_warnings, *diagnostics["warnings"]),
            )
        except _MethodUnavailable as exc:
            return OptimiserSolution(
                requested,
                pd.Series(dtype=float),
                "unavailable",
                False,
                None,
                {"feasible": False, "reason_code": exc.reason_code, "warnings": [str(exc)], **exc.details},
                (*alias_warnings, str(exc)),
            )
        except (FloatingPointError, KeyError, TypeError, ValueError, np.linalg.LinAlgError) as exc:
            if str(exc).startswith(("covariance_unavailable:", "expected_returns_unavailable:")):
                reason_code = str(exc).split(":", 1)[0]
                reason_detail = str(exc).split(":", 1)[1].strip()
                return OptimiserSolution(
                    requested,
                    pd.Series(dtype=float),
                    "unavailable",
                    False,
                    None,
                    {"feasible": False, "reason_code": reason_code, "reason_detail": reason_detail, "warnings": [str(exc)]},
                    (*alias_warnings, str(exc)),
                )
            # A numerical failure must be visible.  A feasible equal-weight
            # candidate is safer than arbitrary solver output and is marked as
            # a fallback so it cannot be mistaken for the requested method.
            try:
                fallback = _project_weights(_equal_weights(self.ids, constraints), constraints, self.ids, current_for_fallback)
            except (TypeError, ValueError) as fallback_exc:
                return OptimiserSolution(
                    requested,
                    pd.Series(dtype=float),
                    "unavailable",
                    False,
                    None,
                    {"feasible": False, "warnings": [f"solver_failure:{exc}", f"fallback_unavailable:{fallback_exc}"]},
                    (f"solver_failure:{exc}", f"fallback_unavailable:{fallback_exc}"),
                )
            diagnostics = _diagnostics(fallback, self.covariance, constraints, current_for_fallback)
            warning = f"solver_failure:{type(exc).__name__}:{exc}"
            warnings = tuple([warning, "visible_equal_weight_fallback", *diagnostics["warnings"]])
            return OptimiserSolution(
                requested,
                fallback,
                "fallback",
                bool(diagnostics["feasible"]),
                _objective("equal_weight", fallback, self.returns, self.covariance, None, self.expected_returns)[0],
                {**diagnostics, "fallback_method": "equal_weight"},
                (*alias_warnings, *warnings),
            )

    def compare(
        self,
        methods: Iterable[str] = METHODS,
        *,
        constraints: OptimiserConstraints | None = None,
        current_weights: Mapping[str, float] | pd.Series | None = None,
        core_id: str | None = None,
        core_weight: float = 0.8,
        cost_bps: float = DEFAULT_COST_BPS,
        stability_repetitions: int = 8,
        stability_block_size: int = 10,
    ) -> pd.DataFrame:
        """Compare candidates on a held-out tail while retaining equal weight.

        Every row uses the same training head, validation tail and cost
        assumption (``cost_bps`` per unit of turnover versus ``current_weights``,
        charged once, at the trade).  The validation path is one trade at the
        start of the validation tail and no later rebalance (buy and hold of
        the simple returns); figures are log returns per year.  ``core_id`` adds the core-only and core + sleeve
        reference portfolios (e.g. VWCE).  ``weight_stability_*`` reports how far
        the weights move under date-block resampling of the training head.
        """

        names = list(dict.fromkeys(["equal_weight", *(METHOD_ALIASES.get(str(item).strip().lower(), str(item)) for item in methods)]))
        split = max(1, int(len(self.returns) * 0.7))
        validation = self.returns.iloc[split:]
        # Candidate weights are fitted on the training head only; the validation
        # tail must never influence the covariance/returns behind the weights.
        training = PortfolioOptimiser(self.returns.iloc[:split], seed=self.seed, covariance_shrinkage=self.covariance_shrinkage)
        effective = constraints or OptimiserConstraints()
        current = _normalise_series(current_weights, self.ids, default=0.0)
        candidates: list[tuple[str, OptimiserSolution]] = [(name, training.solve(name, constraints=constraints, current_weights=current_weights)) for name in names]
        if core_id is not None:
            candidates.extend(_reference_solutions(self.ids, str(core_id), float(core_weight), effective, training.covariance, current))
        rows: list[dict[str, object]] = []
        for name, solution in candidates:
            available = solution.status in {"success", "fallback"} and not solution.weights.empty
            # A candidate that breaks a constraint has no validation figure; a reference portfolio is a comparator and keeps its figures.
            usable = available and bool(solution.feasible or solution.diagnostics.get("reference_portfolio"))
            row: dict[str, object] = {
                "method": name,
                "status": solution.status,
                "feasible": solution.feasible,
                "weight_sum": solution.weight_sum if usable else None,
                "validation_observations": 0,
                "validation_return_ann": None,
                "validation_vol_ann": None,
                "turnover": None,
                "cost_bps": float(cost_bps),
                "validation_return_net_ann": None,
                "max_weight": float(solution.weights.max()) if usable else None,
                "binding_constraints": ",".join(solution.diagnostics.get("binding_constraints", ())),
                "reason_code": "constraints_violated" if available and not usable else solution.diagnostics.get("reason_code"),
                "warnings": ";".join(solution.warnings),
                "fingerprint": optimiser_fingerprint(solution),
                "weight_stability_status": "unavailable",
                "weight_stability_mean_shift": None,
                "weight_stability_max_shift": None,
            }
            if usable:
                # An unavailable solver has no weights: its validation figures stay None, never 0.
                held = solution.weights.reindex(self.ids).fillna(0.0)
                active = [identifier for identifier in self.ids if held[identifier] != 0]
                window = validation.reindex(columns=self.ids)[active]
                row["validation_observations"] = int(len(window))
                turnover = float(np.abs(held.to_numpy(float) - current.to_numpy(float)).sum())
                row["turnover"] = turnover
                if window.isna().any().any():
                    row["reason_code"] = "validation_returns_incomplete"
                elif len(window):
                    path = ((1.0 + window).cumprod() * held[active]).sum(axis=1) + (1.0 - float(held.sum()))  # cash at 0
                    steps_count, cost = len(path), turnover * float(cost_bps) / 10_000.0
                    steps = np.log(path / path.shift(1).fillna(1.0))
                    row["validation_return_ann"] = math.log(path.iloc[-1]) * ANNUALISATION / steps_count
                    row["validation_vol_ann"] = float(steps.std(ddof=1) * math.sqrt(ANNUALISATION)) if steps_count > 1 else None
                    row["validation_return_net_ann"] = math.log((1.0 - cost) * path.iloc[-1]) * ANNUALISATION / steps_count
                if name in METHODS or name == "equal_weight":
                    stability = training.weight_stability(
                        name,
                        constraints=constraints,
                        current_weights=current_weights,
                        block_size=stability_block_size,
                        repetitions=stability_repetitions,
                    )
                    row["weight_stability_status"] = stability["status"]
                    row["weight_stability_mean_shift"] = stability.get("mean_weight_shift")
                    row["weight_stability_max_shift"] = stability.get("max_weight_shift")
            rows.append(row)
        return pd.DataFrame(rows)

    def weight_stability(
        self,
        method: str,
        *,
        constraints: OptimiserConstraints | None = None,
        current_weights: Mapping[str, float] | pd.Series | None = None,
        block_size: int = 10,
        repetitions: int = 20,
    ) -> dict[str, object]:
        """Weight movement under seeded date-block resampling of the fitting window.

        ``mean_weight_shift`` is the mean half-L1 distance (share of the book
        that would move) between the base and the resampled solutions.  Fewer
        than half successful resamples is ``unavailable``, never a zero shift.
        """

        base = self.solve(method, constraints=constraints, current_weights=current_weights)
        if base.status != "success":
            return {"status": "unavailable", "reason_code": base.diagnostics.get("reason_code", "base_solution_unavailable"), "method": base.method}
        if not base.feasible:
            return {"status": "unavailable", "reason_code": "base_solution_infeasible", "method": base.method}
        count = int(repetitions)
        observations = len(self.returns)
        block = max(1, min(int(block_size), observations))
        if count < 2:
            return {"status": "unavailable", "reason_code": "stability_repetitions_below_two", "method": base.method}
        generator = np.random.default_rng(self.seed)
        blocks = int(math.ceil(observations / block))
        shifts: list[float] = []
        samples: list[np.ndarray] = []
        base_vector = base.weights.reindex(self.ids).to_numpy(float)
        for _ in range(count):
            starts = generator.integers(0, observations, size=blocks)
            index = circular_block_index(starts, observations, block)
            resampled = PortfolioOptimiser(self.returns.iloc[index].reset_index(drop=True), seed=self.seed, covariance_shrinkage=self.covariance_shrinkage)
            solution = resampled.solve(method, constraints=constraints, current_weights=current_weights)
            if solution.status != "success" or not solution.feasible:
                continue
            vector = solution.weights.reindex(self.ids).to_numpy(float)
            samples.append(vector)
            shifts.append(0.5 * float(np.abs(vector - base_vector).sum()))
        if len(shifts) < max(2, math.ceil(count / 2)):
            return {"status": "unavailable", "reason_code": "insufficient_successful_resamples", "method": base.method, "successful_resamples": len(shifts), "rejected_resamples": count - len(shifts), "repetitions": count}
        return {
            "status": "available",
            "method": base.method,
            "repetitions": count,
            "successful_resamples": len(shifts),
            "rejected_resamples": count - len(shifts),
            "block_size": block,
            "mean_weight_shift": float(np.mean(shifts)),
            "max_weight_shift": float(np.max(shifts)),
            "asset_weight_std": {identifier: float(value) for identifier, value in zip(self.ids, np.std(np.vstack(samples), axis=0, ddof=0))},
        }

    def sensitivity(self, method: str, *, constraints: OptimiserConstraints | None = None, shock: float = 0.05) -> dict[str, object]:
        """Report deterministic weight movement under a return perturbation."""

        if not math.isfinite(float(shock)) or not 0 <= float(shock) <= 1:
            raise ValueError("shock must be between 0 and 1")
        base = self.solve(method, constraints=constraints)
        shocked_returns = self.returns.copy()
        if not shocked_returns.empty:
            shocked_returns.iloc[:, 0] = shocked_returns.iloc[:, 0] * (1.0 + float(shock))
        shocked = PortfolioOptimiser(shocked_returns, seed=self.seed, covariance_shrinkage=self.covariance_shrinkage).solve(method, constraints=constraints)
        movement = shocked.weights.reindex(self.ids).fillna(0.0) - base.weights.reindex(self.ids).fillna(0.0)
        return {
            "method": str(method),
            "shock": float(shock),
            "shocked_asset": self.ids[0] if self.ids else None,
            "basis": "first_asset_only",
            "base_status": base.status,
            "shocked_status": shocked.status,
            "max_abs_weight_change": float(movement.abs().max()) if not movement.empty else 0.0,
            "weight_change": {str(key): float(value) for key, value in movement.items()},
        }

    def _validate_inputs(self) -> None:
        if self.input_issues:
            # Distinct instruments that collapse to one identifier must never be silently dropped.
            raise ValueError(f"covariance_unavailable: {self.input_issues[0]}")
        if len(self.ids) < 1:
            raise ValueError("at least one adjusted-price return series is required")
        if self.returns.empty:
            raise ValueError("covariance_unavailable: no_shared_return_history")
        if len(self.returns) < 2:
            raise ValueError("covariance_unavailable: insufficient_shared_return_history")
        if len(self.returns) < MIN_COVARIANCE_OBSERVATIONS:
            raise ValueError(f"covariance_unavailable: insufficient_sample:{len(self.returns)}<{MIN_COVARIANCE_OBSERVATIONS}")
        if not np.isfinite(self.returns.to_numpy(float)).all():
            raise ValueError("returns contain non-finite values")
        if self.covariance.empty or not np.isfinite(self.covariance.to_numpy(float)).all():
            raise ValueError("covariance_unavailable: covariance_inputs_incomplete")

    def _solve_method(self, method: str, constraints: OptimiserConstraints, current: pd.Series, expected: pd.Series) -> pd.Series:
        if method == "equal_weight":
            return _equal_weights(self.ids, constraints)
        if method == "inverse_volatility":
            volatility = self.returns.std(ddof=1).replace(0.0, np.nan).fillna(np.inf)
            return _normalise_positive(1.0 / volatility, self.ids, constraints)
        if method == "minimum_variance":
            return _minimum_variance(self.covariance, constraints, self.ids, current)
        if method == "equal_risk_contribution":
            return _equal_risk_contribution(self.covariance, constraints, self.ids)
        if method == "hrp_like":
            return _hrp_like(self.covariance, constraints, self.ids)
        if method == "maximum_diversification":
            return _maximum_diversification(self.covariance, constraints, self.ids, current)
        if method == "cvar":
            return _cvar(self.returns, constraints, self.ids, current)
        if method == "robust_mean_risk":
            means = expected if not expected.empty else self.expected_returns
            return _robust_mean_risk(means, self.covariance, len(self.returns), constraints, self.ids, current)
        raise ValueError(f"unsupported optimiser method: {method}")

    def _solve_skfolio(self, method: str, constraints: OptimiserConstraints, current_weights: Mapping[str, float] | pd.Series | None) -> OptimiserSolution:
        """Optional skfolio backend: every failure is ``unavailable``, never an equal-weight stand-in."""

        try:
            current = _normalise_series(current_weights, self.ids, default=0.0)
        except (TypeError, ValueError) as exc:
            raise _MethodUnavailable("invalid_current_weights", str(exc)) from exc
        try:
            weights, model_version = solve_skfolio(
                method,
                self.returns,
                cash_weight=float(constraints.cash_weight),
                min_weight=float(constraints.min_weight),
                max_weight=float(constraints.max_weight),
                group_masks=_group_masks(constraints, self.ids),
                turnover_limit=constraints.turnover_limit,
                current=current,
                covariance_shrinkage=self.covariance_shrinkage,
            )
        except SkfolioUnavailable as exc:
            raise _MethodUnavailable(exc.reason_code, str(exc)) from exc
        violations = _constraint_violations(weights, constraints, self.ids, current)
        if violations:
            raise _MethodUnavailable("skfolio_solution_infeasible", f"skfolio weights break the constraints: {', '.join(violations)}", {"violations": violations})
        diagnostics = _diagnostics(weights, self.covariance, constraints, current)
        diagnostics.update(self._method_context(method))
        diagnostics["backend"] = "skfolio"
        diagnostics["method_note"] = "skfolio minimum-risk objective on skfolio's own covariance estimate; expected returns are not used"
        native_equivalent = {"sk_mean_variance": "minimum_variance", "sk_min_cvar": "cvar", "sk_hrp": "hrp_like"}[method]
        objective, objective_name = _objective(native_equivalent, weights, self.returns, self.covariance, None, self.expected_returns)
        diagnostics["objective_name"] = objective_name
        return OptimiserSolution(method, weights, "success", bool(diagnostics["feasible"]), objective, diagnostics, tuple(diagnostics["warnings"]), model_version=model_version)

    def _method_context(self, method: str) -> dict[str, object]:
        context: dict[str, object] = {
            "covariance": dict(self.covariance_diagnostics),
            "observations": int(len(self.returns)),
            "expected_return_basis": self.expected_return_basis,
            "return_shrinkage_factor": self.return_shrinkage_factor,
        }
        if method == "cvar":
            context["tail_alpha"] = CVAR_ALPHA
            context["tail_observations"] = _cvar_tail_size(len(self.returns))
            context["minimum_tail_observations"] = MIN_CVAR_TAIL_OBSERVATIONS
        if method == "robust_mean_risk":
            context["penalty"] = "estimation_error_standard_error"
            context["estimation_error_z"] = ROBUST_ESTIMATION_ERROR_Z
        if method == "hrp_like":
            context["method_note"] = "heuristic: nearest-neighbour ordering and recursive bisection, not canonical hierarchical risk parity"
        return context


def _clean_returns(returns: pd.DataFrame, issues: list[str] | None = None) -> pd.DataFrame:
    if returns is None or returns.empty:
        return pd.DataFrame()
    frame = returns.copy()
    labels = [str(column) for column in frame.columns]
    duplicated = sorted({label for label in labels if labels.count(label) > 1})
    if duplicated and issues is not None:
        issues.append(f"duplicate_instrument_ids:{','.join(duplicated)}")
    frame.columns = labels
    frame = frame.apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna(how="any")
    return frame.loc[:, ~frame.columns.duplicated()].sort_index()


def _return_shrinkage_factor(observations: int) -> float:
    """Weight kept on the historical mean; the rest shrinks toward the zero active baseline."""

    count = max(int(observations), 0)
    return count / (count + RETURN_SHRINKAGE_PRIOR_OBSERVATIONS)


def _covariance(returns: pd.DataFrame, shrinkage: str = "ledoit_wolf") -> tuple[pd.DataFrame, dict[str, object]]:
    """Annual covariance of the supplied training window with PSD repair.

    ``ledoit_wolf`` shrinks toward a scaled identity; ``none`` is the plain
    sample covariance; ``oos_selected`` is the matrix of the estimator that
    ``_out_of_sample_selection`` picks on this window (already annual).  Fewer than ``MIN_COVARIANCE_OBSERVATIONS`` rows is an
    ``insufficient_sample`` status and no matrix.
    """

    if len(returns) < 2:
        return pd.DataFrame(), {"status": "unavailable", "reason_code": "insufficient_shared_return_history", "observations": int(len(returns))}
    if len(returns) < MIN_COVARIANCE_OBSERVATIONS:
        return pd.DataFrame(), {"status": "insufficient_sample", "reason_code": "insufficient_sample", "observations": int(len(returns)), "minimum_observations": MIN_COVARIANCE_OBSERVATIONS}
    estimator = shrinkage
    if shrinkage == "oos_selected":
        _, estimator, selection_warnings = _out_of_sample_selection(returns, None, ewma_lambda=0.97, shrinkage_alpha=0.10)
        if selection_warnings:
            return pd.DataFrame(), {"status": "unavailable", "reason_code": selection_warnings[0], "observations": int(len(returns))}
        matrix, intensity = _covariance_estimators(returns, None, ewma_lambda=0.97, shrinkage_alpha=0.10)[0][estimator], None
    else:
        if shrinkage == "ledoit_wolf":
            daily, details = ledoit_wolf_covariance(returns)
            intensity = float(details.get("shrinkage_intensity", 0.0)) if details.get("status") == "available" else None
        else:
            daily, intensity = returns.cov(), 0.0
        matrix = daily * ANNUALISATION if not daily.empty else daily
    if matrix.empty or matrix.isna().to_numpy().any() or not np.isfinite(matrix.to_numpy(float)).all():
        return pd.DataFrame(), {"status": "unavailable", "reason_code": "covariance_inputs_incomplete", "observations": int(len(returns))}
    repaired_frame, repair = _psd_repair(matrix, list(matrix.columns))
    repaired = repaired_frame.to_numpy(float)
    repaired = (repaired + repaired.T) / 2.0
    diagnostics = {
        "status": "available",
        "estimator": estimator,
        "shrinkage_intensity": intensity,
        "observations": int(len(returns)),
        "annualisation": ANNUALISATION,
        "positive_semidefinite": bool(np.linalg.eigvalsh(repaired).min() >= -1e-10),
        "minimum_eigenvalue_before_repair": repair["minimum_eigenvalue_before"],
        "minimum_eigenvalue": repair["minimum_eigenvalue_after"],
        "psd_repaired": repair["regularised"],
    }
    if shrinkage == "oos_selected":
        diagnostics["covariance_mode"] = shrinkage
    return pd.DataFrame(repaired, index=matrix.index, columns=matrix.columns), diagnostics


def _validate_constraints(constraints: OptimiserConstraints) -> None:
    values = (constraints.cash_weight, constraints.min_weight, constraints.max_weight)
    if any(not math.isfinite(float(value)) for value in values):
        raise ValueError("cash and weight constraints must be finite")
    if not 0 <= constraints.cash_weight < 1:
        raise ValueError("cash_weight must be between 0 and 100% exclusive")
    if not 0 <= constraints.min_weight <= constraints.max_weight <= 1:
        raise ValueError("weight bounds must satisfy 0 <= min <= max <= 1")
    if constraints.turnover_limit is not None and not 0 <= float(constraints.turnover_limit) <= 2:
        raise ValueError("turnover_limit must be between 0 and 2")
    for group, limit in (constraints.group_max_weights or {}).items():
        if not 0 < float(limit) <= 1:
            raise ValueError(f"group limit for {group} must be between 0 and 100%")


def _normalise_series(values: Mapping[str, float] | pd.Series | None, ids: list[str], default: float | None) -> pd.Series:
    """Values on the universe ids; a missing id is 0.  ``solve`` rejects holdings outside the universe before this."""

    if values is None:
        if default is None:
            return pd.Series(dtype=float)
        return pd.Series(float(default), index=ids, dtype=float)
    frame = pd.Series(values, dtype=float).reindex(ids).fillna(0.0)
    if not np.isfinite(frame.to_numpy(float)).all():
        raise ValueError("weights or expected returns contain non-finite values")
    return frame


def _equal_weights(ids: list[str], constraints: OptimiserConstraints) -> pd.Series:
    invested = 1.0 - float(constraints.cash_weight)
    if not ids or invested < len(ids) * constraints.min_weight - 1e-9 or invested > len(ids) * constraints.max_weight + 1e-9:
        raise ValueError("weight bounds cannot satisfy the invested total")
    return pd.Series(invested / len(ids), index=ids, dtype=float)


def _normalise_positive(values: pd.Series, ids: list[str], constraints: OptimiserConstraints) -> pd.Series:
    values = values.replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(lower=0.0)
    if float(values.sum()) <= 0:
        return _equal_weights(ids, constraints)
    return _project_weights(values / float(values.sum()) * (1.0 - constraints.cash_weight), constraints, ids, None)


def _feasible_rows(constraints: OptimiserConstraints, ids: list[str], held: np.ndarray | None):
    """F as rows in x = (w, t): A x <= b, sum(w) = invested, bounds. t exists only with a turnover limit and holdings."""

    n = len(ids)
    turnover = constraints.turnover_limit is not None and held is not None
    width = 2 * n if turnover else n
    rows: list[np.ndarray] = []
    limits: list[float] = []
    for members, cap in _group_masks(constraints, ids):
        rows.append(np.r_[members.astype(float), np.zeros(width - n)])
        limits.append(cap)
    if turnover:
        eye = np.eye(n)
        rows += [*np.hstack([eye, -eye]), *np.hstack([-eye, -eye]), np.r_[np.zeros(n), np.ones(n)]]
        limits += [*held, *(-held), float(constraints.turnover_limit)]
    bounds = [(float(constraints.min_weight), float(constraints.max_weight))] * n + [(0.0, None)] * (width - n)
    return (
        np.array(rows, dtype=float).reshape(-1, width),
        np.array(limits, dtype=float),
        np.r_[np.ones(n), np.zeros(width - n)][None, :],
        np.array([1.0 - float(constraints.cash_weight)]),
        bounds,
    )


def _linear_minimum(cost: np.ndarray, rows):
    from scipy.optimize import linprog  # lazy; scipy ships with scikit-learn, a base dependency

    upper, limits, total, invested, bounds = rows
    return linprog(
        np.r_[cost, np.zeros(total.shape[1] - len(cost))],
        A_ub=upper if len(limits) else None,
        b_ub=limits if len(limits) else None,
        A_eq=total,
        b_eq=invested,
        bounds=bounds,
        method="highs",
    )


def _require_feasible(constraints: OptimiserConstraints, ids: list[str], held: np.ndarray | None):
    """Rows of F and one point of it. An empty F is `_MethodUnavailable`, never a repaired or interpolated point."""

    n = len(ids)
    rows = _feasible_rows(constraints, ids, held)
    point = _linear_minimum(np.zeros(n), rows)
    if point.status == 0:
        return rows, point.x
    if _linear_minimum(np.zeros(n), _feasible_rows(constraints, ids, None)).status != 0:
        raise _MethodUnavailable("constraints_infeasible", "the weight bounds, group caps and invested total have no common point")
    loose = _feasible_rows(replace(constraints, turnover_limit=2.0 + float(np.abs(held).sum())), ids, held)
    least = float(_linear_minimum(np.r_[np.zeros(n), np.ones(n)], loose).fun)
    raise _MethodUnavailable(
        "turnover_limit_infeasible",
        f"the constraints need a turnover of {least:.6f}; the limit is {float(constraints.turnover_limit):.6f}",
        {"minimum_turnover": least, "turnover_limit": float(constraints.turnover_limit)},
    )


def _certified_minimum(value, gradient, rows, start: np.ndarray, n: int) -> np.ndarray:
    """Minimise a smooth function on F (SLSQP, at most three warm starts); accept only a certified point."""

    from scipy.optimize import LinearConstraint, minimize

    upper, limits, total, invested, bounds = rows
    conditions = [LinearConstraint(total, invested, invested)] + ([LinearConstraint(upper, -np.inf, limits)] if len(limits) else [])
    point, gap = np.asarray(start, dtype=float), math.inf
    for _ in range(3):
        result = minimize(
            lambda x: value(x[:n]),
            point,
            jac=lambda x: np.r_[gradient(x[:n]), np.zeros(len(x) - n)],
            method="SLSQP",
            bounds=bounds,
            constraints=conditions,
            options={"ftol": 1e-15, "maxiter": 1000},
        )
        if not np.isfinite(result.x).all():
            break
        point = result.x
        slope = gradient(point[:n])
        gap = float(slope @ point[:n] - _linear_minimum(slope, rows).fun)
        if gap <= OPTIMALITY_GAP_TOLERANCE * max(1.0, abs(value(point[:n]))):
            return point[:n]
    raise np.linalg.LinAlgError(f"optimality not certified: Frank-Wolfe gap {gap:.3e}")


def _held(current: pd.Series | None, ids: list[str]) -> np.ndarray | None:
    return None if current is None else current.reindex(ids).fillna(0.0).to_numpy(float)


def _minimum_variance(covariance: pd.DataFrame, constraints: OptimiserConstraints, ids: list[str], current: pd.Series | None = None) -> pd.Series:
    """Minimum variance on F (box, invested total, group caps and the L1 turnover limit), with a Frank-Wolfe certificate."""

    matrix = covariance.reindex(index=ids, columns=ids).to_numpy(float)
    scaled = matrix / max(float(np.mean(np.diag(matrix))), 1e-300)  # O(1) objective for the solver tolerance
    rows, start = _require_feasible(constraints, ids, _held(current, ids))
    return pd.Series(_certified_minimum(lambda w: float(w @ scaled @ w), lambda w: 2.0 * (scaled @ w), rows, start, len(ids)), index=ids)


def _maximum_ratio(score: np.ndarray, covariance: pd.DataFrame, constraints: OptimiserConstraints, ids: list[str], current: pd.Series | None, reason: str) -> pd.Series:
    """argmax (score.w) / sqrt(w'Sw) on F; `_MethodUnavailable(reason)` when no feasible portfolio has a positive score."""

    matrix = covariance.reindex(index=ids, columns=ids).to_numpy(float)
    scaled = matrix / max(float(np.mean(np.diag(matrix))), 1e-300)
    unit = np.asarray(score, dtype=float) / max(float(np.max(np.abs(score))), 1e-300)
    rows, _ = _require_feasible(constraints, ids, _held(current, ids))
    best = _linear_minimum(-unit, rows)
    if best.status != 0 or -float(best.fun) <= 0.0:
        raise _MethodUnavailable(reason, "no feasible portfolio has a positive score")

    def volatility(w: np.ndarray) -> float:
        return math.sqrt(max(float(w @ scaled @ w), 1e-300))

    def value(w: np.ndarray) -> float:
        return -float(unit @ w) / volatility(w)

    def gradient(w: np.ndarray) -> np.ndarray:
        return -(unit / volatility(w) - float(unit @ w) * (scaled @ w) / volatility(w) ** 3)

    return pd.Series(_certified_minimum(value, gradient, rows, best.x, len(ids)), index=ids)


def _equal_risk_weights(matrix: np.ndarray) -> np.ndarray:
    """Equal risk contributions: w = y / sum(y), y = argmin 0.5 y'Cy - (1/n) sum(log y) (strictly convex, y > 0)."""

    n = len(matrix)
    y = 1.0 / np.sqrt(np.diag(matrix))
    for _ in range(100):
        gradient = matrix @ y - 1.0 / (n * y)
        if float(np.max(np.abs(gradient) * y)) < 1e-13:
            break
        step = np.linalg.solve(matrix + np.diag(1.0 / (n * y * y)), gradient)
        scale = 1.0
        while np.any(y - scale * step <= 0.0):
            scale *= 0.5
        y = y - scale * step
    weights = y / y.sum()
    shares = weights * (matrix @ weights)
    if not np.isfinite(weights).all() or float(np.max(np.abs(shares / shares.sum() - 1.0 / n))) > 1e-8:
        raise np.linalg.LinAlgError("equal risk contribution did not converge")
    return weights


def _equal_risk_contribution(covariance: pd.DataFrame, constraints: OptimiserConstraints, ids: list[str]) -> pd.Series:
    matrix = covariance.reindex(index=ids, columns=ids).to_numpy(float)
    weights = _equal_risk_weights(matrix)
    return _project_weights(pd.Series(weights * (1.0 - constraints.cash_weight), index=ids), constraints, ids, None)


def _hrp_like(covariance: pd.DataFrame, constraints: OptimiserConstraints, ids: list[str]) -> pd.Series:
    universe, ids = ids, sorted(ids)  # the ordering seeds from the first id: sort so column order cannot matter
    matrix = covariance.reindex(index=ids, columns=ids).to_numpy(float)
    volatility = np.sqrt(np.maximum(np.diag(matrix), 1e-12))
    correlation = matrix / np.outer(volatility, volatility)
    # HRP-like, not canonical HRP: a deterministic nearest-neighbour order replaces
    # agglomerative linkage + quasi-diagonalisation, then recursive bisection by
    # cluster variance.  The result is labelled as a heuristic everywhere.
    remaining = list(range(len(ids)))
    order = [remaining.pop(0)]
    while remaining:
        last = order[-1]
        chosen = min(remaining, key=lambda index: (1.0 - correlation[last, index], ids[index]))
        remaining.remove(chosen)
        order.append(chosen)
    weights = np.ones(len(ids), dtype=float)
    clusters = [order]
    while clusters:
        next_clusters: list[list[int]] = []
        for cluster in clusters:
            if len(cluster) <= 1:
                continue
            midpoint = len(cluster) // 2
            left, right = cluster[:midpoint], cluster[midpoint:]
            left_var = _cluster_variance(matrix, left)
            right_var = _cluster_variance(matrix, right)
            left_share = right_var / max(left_var + right_var, 1e-12)
            weights[right] *= 1.0 - left_share
            weights[left] *= left_share
            next_clusters.extend((left, right))
        clusters = next_clusters
    return _project_weights(pd.Series(weights * (1.0 - constraints.cash_weight), index=ids).reindex(universe), constraints, universe, None)


def _cluster_variance(matrix: np.ndarray, cluster: list[int]) -> float:
    values = np.ones(len(cluster), dtype=float) / len(cluster)
    subset = matrix[np.ix_(cluster, cluster)]
    return max(float(values @ subset @ values), 1e-12)


def _maximum_diversification(covariance: pd.DataFrame, constraints: OptimiserConstraints, ids: list[str], current: pd.Series | None = None) -> pd.Series:
    volatility = np.sqrt(np.maximum(np.diag(covariance.reindex(index=ids, columns=ids).to_numpy(float)), 1e-12))
    return _maximum_ratio(volatility, covariance, constraints, ids, current, "diversification_unavailable")


def _cvar_tail_size(observations: int, alpha: float = CVAR_ALPHA) -> int:
    return int(math.ceil(float(alpha) * int(observations) - 1e-12))


def _cvar(returns: pd.DataFrame, constraints: OptimiserConstraints, ids: list[str], current: pd.Series | None = None) -> pd.Series:
    held = _held(current, ids)
    _require_feasible(constraints, ids, held)
    matrix = returns.reindex(columns=ids).to_numpy(float)
    tail_size = _cvar_tail_size(len(matrix))
    if tail_size < MIN_CVAR_TAIL_OBSERVATIONS:
        # No equal-weight stand-in: a CVaR from a handful of tail points is not a CVaR solution.
        raise _MethodUnavailable(
            "insufficient_tail_sample",
            f"cvar tail has {tail_size} observations at alpha {CVAR_ALPHA:.0%}; at least {MIN_CVAR_TAIL_OBSERVATIONS} required",
            {
                "sample_status": "insufficient",
                "tail_observations": tail_size,
                "minimum_tail_observations": MIN_CVAR_TAIL_OBSERVATIONS,
                "tail_alpha": CVAR_ALPHA,
                "observations": int(len(matrix)),
            },
        )
    from scipy import sparse
    from scipy.optimize import linprog  # lazy; scipy ships with scikit-learn, a base dependency

    # min z + sum(u) / (alpha T) subject to u_t >= -r_t.w - z, u >= 0: the exact expected shortfall at alpha (Rockafellar-Uryasev).
    # With a turnover limit the columns t (cost 0) and the rows t_i >= |w_i - held_i|, sum(t) <= limit join the problem.
    observations, count = matrix.shape
    turnover = constraints.turnover_limit is not None and held is not None
    extra = count if turnover else 0
    cost = np.concatenate([np.zeros(count), [1.0], np.full(observations, 1.0 / (CVAR_ALPHA * observations)), np.zeros(extra)])
    tail_rows = sparse.hstack([sparse.csr_matrix(-matrix), sparse.csr_matrix(-np.ones((observations, 1))), -sparse.identity(observations), sparse.csr_matrix((observations, extra))])
    masks = _group_masks(constraints, ids)
    group_rows = [sparse.hstack([sparse.csr_matrix(members.astype(float)), sparse.csr_matrix((1, 1 + observations + extra))]) for members, _ in masks]
    blocks = [tail_rows, *group_rows]
    limits = [np.zeros(observations), np.array([limit for _, limit in masks])]
    bounds = [(float(constraints.min_weight), float(constraints.max_weight))] * count + [(None, None)] + [(0.0, None)] * (observations + extra)
    if turnover:
        eye = sparse.identity(count)
        empty = sparse.csr_matrix((count, 1 + observations))
        blocks += [sparse.hstack([eye, empty, -eye]), sparse.hstack([-eye, empty, -eye]), sparse.hstack([sparse.csr_matrix((1, count + 1 + observations)), sparse.csr_matrix(np.ones((1, count)))])]
        limits += [held, -held, np.array([float(constraints.turnover_limit)])]
    upper = sparse.vstack(blocks).tocsr()
    upper_bounds = np.concatenate(limits)
    total = sparse.hstack([sparse.csr_matrix(np.ones((1, count))), sparse.csr_matrix((1, 1 + observations + extra))]).tocsr()
    result = linprog(cost, A_ub=upper, b_ub=upper_bounds, A_eq=total, b_eq=[1.0 - float(constraints.cash_weight)], bounds=bounds, method="highs")
    if result.status != 0 or result.x is None:
        raise np.linalg.LinAlgError(f"cvar linear programme did not solve: {result.message}")
    return pd.Series(result.x[:count], index=ids)


def _robust_mean_risk(means: pd.Series, covariance: pd.DataFrame, observations: int, constraints: OptimiserConstraints, ids: list[str], current: pd.Series | None = None) -> pd.Series:
    expected_series = pd.to_numeric(means.reindex(ids), errors="coerce")
    if expected_series.isna().any() or not np.isfinite(expected_series.to_numpy(float)).all():
        raise ValueError("expected_returns_unavailable: missing_expected_returns")
    expected = expected_series.to_numpy(float)
    matrix = covariance.reindex(index=ids, columns=ids).to_numpy(float)
    # Explicit estimation-error term: z x standard error of the annual mean, with the
    # standard error taken from the sample length in years (sigma / sqrt(T_years)).
    years = max(int(observations), 1) / ANNUALISATION
    standard_error = np.sqrt(np.maximum(np.diag(matrix), 1e-12) / years)
    score = expected - ROBUST_ESTIMATION_ERROR_Z * standard_error
    if not (score > 0).any():
        raise _MethodUnavailable(
            "no_positive_robust_score",
            "no instrument has a positive mean after the estimation-error penalty; no equal-weight stand-in is produced",
            {"robust_scores": {identifier: float(value) for identifier, value in zip(ids, score)}},
        )
    return _maximum_ratio(score, covariance, constraints, ids, current, "no_positive_robust_score")


def _project_weights(values: pd.Series, constraints: OptimiserConstraints, ids: list[str], current: pd.Series | None) -> pd.Series:
    vector = _project_array(values.reindex(ids).fillna(0.0).to_numpy(float), constraints, current, ids)
    return pd.Series(vector, index=ids, dtype=float)


def _group_masks(constraints: OptimiserConstraints, ids: list[str]) -> list[tuple[np.ndarray, float]]:
    labels = constraints.group_labels or {}
    masks: list[tuple[np.ndarray, float]] = []
    for group, limit in (constraints.group_max_weights or {}).items():
        members = np.array([labels.get(identifier) == group for identifier in ids], dtype=bool)
        if members.any():
            masks.append((members, float(limit)))
    return masks


def _project_feasible(values: np.ndarray, constraints: OptimiserConstraints, ids: list[str]) -> np.ndarray:
    """Project onto box + invested total + group caps in one fixed-point loop.

    Group caps and the total are enforced together (cap excess is taken from the
    weight above the minimum, the deficit is spread only over headroom that
    respects every cap), so the result does not depend on the order in which the
    constraints are applied and a feasible allocation is never rejected.
    """

    invested = 1.0 - constraints.cash_weight
    low, high = float(constraints.min_weight), float(constraints.max_weight)
    groups = _group_masks(constraints, ids)
    reachable = high * len(ids)
    for members, limit in groups:
        reachable -= max(0.0, high * int(members.sum()) - limit)
    if invested > reachable + 1e-9:
        raise ValueError("maximum weights and group caps cannot reach the invested total")
    if invested < low * len(ids) - 1e-9:
        raise ValueError("minimum weights cannot reach the invested total")
    for members, limit in groups:
        if low * int(members.sum()) > limit + 1e-9:
            raise ValueError("group cap is below the minimum weights of its members")
    weights = np.clip(values, low, high)
    for _ in range(1000):
        for members, limit in groups:
            total = float(weights[members].sum())
            if total > limit:
                reducible = weights[members] - low
                weights[members] -= reducible * min(1.0, (total - limit) / max(float(reducible.sum()), 1e-300))
        difference = invested - float(weights.sum())
        if abs(difference) < 1e-12:
            break
        if difference > 0:
            room = high - weights
            for members, limit in groups:
                spare = max(limit - float(weights[members].sum()), 0.0)
                available = float(room[members].sum())
                if available > spare:
                    room[members] *= spare / max(available, 1e-300)
            capacity = float(room.sum())
            if capacity <= 1e-15:
                raise ValueError("maximum weights cannot reach the invested total")
            weights += room * min(1.0, difference / capacity)
        else:
            room = weights - low
            capacity = float(room.sum())
            if capacity <= 1e-15:
                raise ValueError("minimum weights cannot reach the invested total")
            weights -= room * min(1.0, -difference / capacity)
        weights = np.clip(weights, low, high)
    return weights


def _project_array(values: np.ndarray, constraints: OptimiserConstraints, current: pd.Series | None, ids: list[str]) -> np.ndarray:
    if len(values) != len(ids):
        raise ValueError("weight vector does not match the instrument universe")
    invested = 1.0 - constraints.cash_weight
    values = np.nan_to_num(np.asarray(values, dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    weights = _project_feasible(values, constraints, ids)
    held = None if current is None else current.reindex(ids).fillna(0.0).to_numpy(float)
    # A point already within the turnover limit of the actual holdings is kept: moving it is not projection.
    # Otherwise the result is the nearest point of F (least squares), never a relaxed or interpolated one.
    if constraints.turnover_limit is not None and held is not None and float(np.abs(weights - held).sum()) > float(constraints.turnover_limit) + 1e-9:
        target = weights
        rows, start = _require_feasible(constraints, ids, held)
        weights = _certified_minimum(lambda w: float((w - target) @ (w - target)), lambda w: 2.0 * (w - target), rows, start, len(ids))
    for members, limit in _group_masks(constraints, ids):
        if float(weights[members].sum()) > limit + 1e-7:
            raise ValueError("group constraint remains infeasible")
    if constraints.turnover_limit is not None and current is not None:
        turnover = float(np.abs(weights - current.reindex(ids).fillna(0.0).to_numpy(float)).sum())
        if turnover > float(constraints.turnover_limit) + 1e-7:
            raise ValueError("turnover constraint remains infeasible")
    if not math.isclose(float(weights.sum()), invested, abs_tol=1e-6):
        raise ValueError("projected weights do not reconcile to the invested total")
    return weights


def _constraint_violations(weights: pd.Series, constraints: OptimiserConstraints, ids: list[str], current: pd.Series | None) -> list[str]:
    """The one feasibility check of every consumer (diagnostics, fallback, references, backend weights); nothing is repaired.

    ``current`` may be ``None``: then the turnover limit is not tested.
    """

    values = weights.reindex(ids).to_numpy(float)
    found: list[str] = []
    if not np.isfinite(values).all() or not math.isclose(float(values.sum()), 1.0 - constraints.cash_weight, abs_tol=1e-6):
        found.append("invested_total")
    if (values < constraints.min_weight - 1e-7).any() or (values > constraints.max_weight + 1e-7).any():
        found.append("weight_bounds")
    if any(float(values[members].sum()) > limit + 1e-7 for members, limit in _group_masks(constraints, ids)):
        found.append("group_max_weights")
    if constraints.turnover_limit is not None and current is not None and float(np.abs(values - current.reindex(ids).fillna(0.0).to_numpy(float)).sum()) > float(constraints.turnover_limit) + 1e-7:
        found.append("turnover_limit")
    return found


def _diagnostics(weights: pd.Series, covariance: pd.DataFrame, constraints: OptimiserConstraints, current: pd.Series | None) -> dict[str, object]:
    values = weights.to_numpy(float)
    invested = 1.0 - constraints.cash_weight
    warnings: list[str] = []
    binding: list[str] = []
    if abs(float(values.sum()) - invested) > 1e-6:
        warnings.append("weight_reconciliation_failed")
    if any(abs(value - constraints.min_weight) <= 1e-7 for value in values):
        binding.append("min_weight")
    if any(abs(value - constraints.max_weight) <= 1e-7 for value in values):
        binding.append("max_weight")
    turnover = None
    if current is not None:
        turnover = float(np.abs(values - current.reindex(weights.index).fillna(0.0).to_numpy(float)).sum())
        if constraints.turnover_limit is not None and turnover >= float(constraints.turnover_limit) - 1e-6:
            binding.append("turnover_limit")
    for group, limit in (constraints.group_max_weights or {}).items():
        group_total = sum(float(weight) for identifier, weight in weights.items() if (constraints.group_labels or {}).get(identifier) == group)
        if group_total >= float(limit) - 1e-6:
            binding.append(f"group:{group}")
    violations = _constraint_violations(weights, constraints, list(weights.index), current)
    return {"feasible": not violations, "violations": tuple(violations), "weight_sum": float(values.sum()), "invested_weight": invested, "turnover": turnover, "binding_constraints": tuple(dict.fromkeys(binding)), "warnings": tuple(warnings)}


def _objective(
    method: str,
    weights: pd.Series,
    returns: pd.DataFrame,
    covariance: pd.DataFrame,
    expected: pd.Series | None,
    default_expected: pd.Series | None = None,
) -> tuple[float | None, str]:
    """Value of the method's own criterion and its name (variance only where it is the criterion)."""

    if weights.empty:
        return None, "unavailable"
    vector = weights.reindex(covariance.index).fillna(0.0).to_numpy(float)
    matrix = covariance.to_numpy(float)
    variance = float(max(0.0, vector @ matrix @ vector))
    if method == "cvar":
        portfolio = returns.reindex(columns=covariance.index).to_numpy(float) @ vector
        if _cvar_tail_size(len(portfolio)) < MIN_CVAR_TAIL_OBSERVATIONS:
            return None, "cvar_daily_loss_5pct"
        return float(-expected_shortfall(portfolio, CVAR_ALPHA)), "cvar_daily_loss_5pct"
    if method == "maximum_diversification":
        volatility = np.sqrt(np.maximum(np.diag(matrix), 0.0))
        denominator = math.sqrt(variance)
        if denominator <= 1e-12:
            return None, "diversification_ratio"
        return float(vector @ volatility / denominator), "diversification_ratio"
    if method in {"minimum_variance", "equal_risk_contribution", "hrp_like", "inverse_volatility", "equal_weight"}:
        return variance, "annual_variance"
    terms = _robust_terms(weights, returns, covariance, expected, default_expected)
    if terms is None or terms["volatility"] <= 1e-12:
        return None, "robust_mean_to_volatility_ratio"
    return float((terms["expected_return"] - terms["estimation_penalty"]) / terms["volatility"]), "robust_mean_to_volatility_ratio"


def _robust_terms(
    weights: pd.Series,
    returns: pd.DataFrame,
    covariance: pd.DataFrame,
    expected: pd.Series | None,
    default_expected: pd.Series | None,
) -> dict[str, float] | None:
    """Mean, estimation penalty and volatility of a robust-method portfolio; ``None`` when a mean is missing."""

    vector = weights.reindex(covariance.index).fillna(0.0).to_numpy(float)
    matrix = covariance.to_numpy(float)
    given = expected if expected is not None and not expected.empty else default_expected
    if given is None or given.empty:
        given = returns.mean() * ANNUALISATION
    means = given.reindex(covariance.index)
    if means.isna().any() or not np.isfinite(means.to_numpy(float)).all():
        return None
    years = max(len(returns), 1) / ANNUALISATION
    mean = float(vector @ means.to_numpy(float))
    variance = float(max(0.0, vector @ matrix @ vector))
    penalty = ROBUST_ESTIMATION_ERROR_Z * float(vector @ np.sqrt(np.maximum(np.diag(matrix), 1e-12) / years))
    return {"expected_return": mean, "estimation_penalty": penalty, "mean_variance_utility": mean - 0.5 * variance, "volatility": math.sqrt(variance)}


def _reference_solutions(ids: list[str], core_id: str, core_weight: float, constraints: OptimiserConstraints, covariance: pd.DataFrame, current: pd.Series | None = None) -> list[tuple[str, OptimiserSolution]]:
    """Core-only and core + equal-weight sleeve references on the same universe."""

    results: list[tuple[str, OptimiserSolution]] = []
    for name in ("core_only", "core_sleeve"):
        reason = None
        if core_id not in ids:
            reason = "core_instrument_not_in_universe"
        elif not 0.0 < core_weight <= 1.0:
            reason = "invalid_core_weight"
        elif name == "core_sleeve" and len(ids) < 2:
            reason = "core_sleeve_needs_two_instruments"
        if reason is not None:
            results.append((name, OptimiserSolution(name, pd.Series(dtype=float), "unavailable", False, None, {"feasible": False, "reason_code": reason, "warnings": [reason]}, (reason,))))
            continue
        invested = 1.0 - constraints.cash_weight
        weights = pd.Series(0.0, index=ids)
        if name == "core_only":
            weights[core_id] = invested
        else:
            weights[:] = invested * (1.0 - core_weight) / (len(ids) - 1)
            weights[core_id] = invested * core_weight
        # Reference portfolios are not optimised: a breach of the user constraints is reported, not repaired.
        diagnostics = _diagnostics(weights, covariance, constraints, current)
        feasible = bool(diagnostics["feasible"])
        warnings = (*diagnostics["warnings"], *(("reference_portfolio_breaches_constraints",) if not feasible else ()))
        results.append((name, OptimiserSolution(name, weights, "success", feasible, None, {**diagnostics, "feasible": feasible, "reference_portfolio": True}, warnings)))
    return results


def optimiser_fingerprint(solution: OptimiserSolution) -> str:
    """Return a stable audit fingerprint for solver/method/weights."""

    payload = f"{solution.model_version}|{solution.method}|{solution.status}|" + ",".join(f"{key}:{value:.12f}" for key, value in solution.weights.items())
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


__all__ = [
    "METHODS",
    "SKFOLIO_METHODS",
    "METHOD_ALIASES",
    "OPTIMISER_MODEL_VERSION",
    "OptimiserConstraints",
    "OptimiserSolution",
    "PortfolioOptimiser",
    "optimiser_fingerprint",
    "returns_from_adjusted_prices",
]
