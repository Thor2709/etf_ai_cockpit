"""One inference of a mean: Student t with an AR(1) variance factor, on non-overlapping values.

Every lower bound, t statistic, p-value and minimum detectable effect of a mean comes from
``mean_inference``. The method and the minimum of 9 values come from the Monte Carlo comparison in
the remediation specification (rule E-0).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping, Sequence

import numpy as np

MINIMUM_OBSERVATIONS = 9
MAX_AUTOCORRELATION = 0.7
S02_VERSION = "s02-inference-v1"  # inference protocol S-02: a change of a constant below is a new version
LEVEL, POWER = 0.95, 0.80


def _student_t():
    from scipy.stats import t  # lazy: scipy.stats is slow to import and most callers never infer

    return t


@dataclass(frozen=True)
class MeanInference:
    status: str  # "available" | "unavailable"
    reason: str | None
    observations: int  # values used, after the stride
    mean: float | None = None
    standard_error: float | None = None
    degrees_of_freedom: float | None = None
    autocorrelation: float | None = None  # r: lag 1, bias-corrected, in [0, MAX_AUTOCORRELATION]
    variance_factor: float | None = None  # f = (1 + r) / (1 - r)

    def t_statistic(self) -> float:
        return self.mean / self.standard_error

    def lower(self, level: float = 0.95) -> float:
        return self.mean - float(_student_t().ppf(level, self.degrees_of_freedom)) * self.standard_error

    def upper(self, level: float = 0.95) -> float:
        return self.mean + float(_student_t().ppf(level, self.degrees_of_freedom)) * self.standard_error

    def p_value(self) -> float:
        """One-sided, H0: mean <= 0."""
        return float(_student_t().sf(self.t_statistic(), self.degrees_of_freedom))

    def minimum_detectable_effect(self, level: float = 0.95, power: float = 0.80, critical: float | None = None) -> float:
        first = float(_student_t().ppf(level, self.degrees_of_freedom)) if critical is None else critical
        return (first + float(_student_t().ppf(power, self.degrees_of_freedom))) * self.standard_error


def mean_inference(values: Sequence[float], *, stride: int = 1) -> MeanInference:
    x = np.asarray(values, dtype=float)[:: max(1, int(stride))]
    n = int(x.size)
    if n and not np.isfinite(x).all():
        return MeanInference("unavailable", "non_finite_value", n)
    if n < MINIMUM_OBSERVATIONS:
        return MeanInference("unavailable", f"at_least_{MINIMUM_OBSERVATIONS}_observations_required", n)
    mean = float(x.mean())
    centred = x - mean
    total = float(centred @ centred)
    if total <= 0.0:
        return MeanInference("unavailable", "zero_variance", n)
    r1 = float(centred[1:] @ centred[:-1]) / total
    r = min(max(r1 + (1.0 + 3.0 * r1) / n, 0.0), MAX_AUTOCORRELATION)
    factor = (1.0 + r) / (1.0 - r)
    return MeanInference(
        "available", None, n, mean, math.sqrt(total / (n - 1) * factor / n),
        max(n / factor - 1.0, 1.0), r, factor,
    )


def circular_block_index(starts: np.ndarray, n: int, block: int) -> np.ndarray:
    """Row index of one circular block resample (shared by the protocol bootstrap and the rank bootstrap)."""
    return ((np.asarray(starts)[:, None] + np.arange(block)) % n).ravel()[:n]


def evaluate_claim(excess: Mapping[str, Sequence[float | None]], *, level: float = LEVEL) -> dict[str, object]:
    """The claim "better than every benchmark" of one stage (S-02). ``excess``: benchmark id -> d_k in period order.

    Intersection-union test: the joint bound is the smallest bound, the joint p-value the largest p-value, so
    two benchmarks need no further adjustment. One reason makes the claim not evaluable; no value is filled and
    no period is dropped.
    """

    results = {}
    for benchmark, values in excess.items():
        if any(value is None for value in values):
            return {"status": "not_evaluable", "reason": f"period_without_return:{benchmark}"}
        results[benchmark] = mean_inference(values)
        if results[benchmark].status != "available":
            return {"status": "not_evaluable", "reason": f"{results[benchmark].reason}:{benchmark}"}
    joint_lower = min(item.lower(level) for item in results.values())
    return {
        "status": "supported" if joint_lower > 0 else "not_supported", "level": level,
        "joint_lower": joint_lower, "joint_p": max(item.p_value() for item in results.values()),
        "benchmarks": {
            key: {
                "mean": item.mean, "lower": item.lower(level), "p": item.p_value(), "periods": item.observations,
                "standard_error": item.standard_error, "degrees_of_freedom": item.degrees_of_freedom,
                "mde": item.minimum_detectable_effect(level, POWER),
                "mde_basis": "approximate_small_sample" if item.observations < 26 else "formula",
            }
            for key, item in results.items()
        },
    }


def select_trial(development: Mapping[str, Mapping[str, object]], holding: Mapping[str, int]) -> str | None:
    """development: trial id -> ``evaluate_claim`` at level 0.95. Largest annualised joint bound; tie: smaller id."""

    rows = [
        (-float(claim["joint_lower"]) * 252.0 / holding[trial], trial)  # simple scaling, only to compare holdings
        for trial, claim in development.items() if claim["status"] != "not_evaluable"
    ]
    return min(rows)[1] if rows else None
