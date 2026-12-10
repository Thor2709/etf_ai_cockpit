"""One inference of a mean: Student t with an AR(1) variance factor, on non-overlapping values.

Every lower bound, t statistic, p-value and minimum detectable effect of a mean comes from
``mean_inference``. The method and the minimum of 9 values come from the Monte Carlo comparison in
the remediation specification (rule E-0).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

import numpy as np

MINIMUM_OBSERVATIONS = 9
MAX_AUTOCORRELATION = 0.7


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
