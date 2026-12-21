from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from collections.abc import Mapping

import pandas as pd

from etf_cockpit.features.cash_comparison import validate_cash_comparison_result

# Conservative default: clean observations must cover at least 80% of the dates both sources report.
MIN_SOURCE_RETURN_COVERAGE = 0.8


@dataclass(frozen=True)
class AttributionResult:
    instrument_return: float | None
    benchmark_return: float | None
    beta: float | None
    correlation: float | None
    alpha_proxy: float | None
    alpha_t_stat: float | None
    sector_attribution: str
    sample_size: int
    sector_return: float | None = None
    sector_beta: float | None = None
    sector_correlation: float | None = None
    sector_relative_return: float | None = None
    sector_alpha_proxy: float | None = None
    sector_sample_size: int = 0
    theme_attribution: str = "N/A"
    theme_return: float | None = None
    theme_beta: float | None = None
    theme_correlation: float | None = None
    theme_relative_return: float | None = None
    theme_alpha_proxy: float | None = None
    theme_sample_size: int = 0
    as_of: str | None = None
    source_dataset: str = "adjusted_price_returns"
    status: str = "unavailable"
    reason: str = "Benchmark attribution unavailable."
    execution_allowed: bool = False
    cash_instrument_return: float | None = None
    cash_return: float | None = None
    excess_over_cash: float | None = None
    cash_instrument_id: str | None = None
    cash_currency: str | None = None
    cash_unit: str | None = None
    cash_dataset_kind: str | None = None
    cash_start_date: str | None = None
    cash_end_date: str | None = None
    cash_horizon_years: float | None = None
    cash_rate: float | None = None
    cash_vintage: str | None = None
    cash_comparison_status: str = "unavailable"
    cash_comparison_reason: str | None = "Cash comparison unavailable."
    cash_source_id: str | None = None
    cash_source_authority: str | None = None
    cash_source_checksum: str | None = None
    cash_source_terms: str | None = None
    cash_methodology: str | None = None
    cash_mapping_methodology: str | None = None
    cash_day_count: str | None = None
    cash_compounding: str | None = None
    cash_reinvestment: str | None = None
    cash_effective_at: str | None = None
    cash_published_at: str | None = None
    cash_available_at: str | None = None
    cash_curve_id: str | None = None
    cash_curve_version: str | None = None
    cash_curve_revision: int | None = None
    cash_curve_type: str | None = None
    cash_extrapolation_allowed: bool | None = None
    cash_fallback: bool | None = None
    cash_fallback_from: str | None = None
    cash_interpolation: str | None = None
    cash_freshness: str | None = None
    cash_freshness_status: str | None = None
    cash_decision_time: str | None = None
    cash_knowledge_cutoff: str | None = None
    inflation_context: object = None
    source_return_coverage: float | None = None
    # Estimands of the two alpha figures differ: the proxy is compounded, the t statistic tests the OLS intercept.
    alpha_intercept: float | None = None
    alpha_t_stat_estimand: str = "ols_intercept_of_period_returns"
    alpha_proxy_estimand: str = "compounded_return_less_beta_times_compounded_benchmark"

    @property
    def broad_return(self) -> float | None:
        return self.benchmark_return

    @property
    def broad_beta(self) -> float | None:
        return self.beta

    @property
    def broad_correlation(self) -> float | None:
        return self.correlation


def build_benchmark_attribution(
    instrument_returns: pd.Series,
    broad_returns: pd.Series,
    sector_returns: pd.Series | None = None,
    theme_returns: pd.Series | None = None,
    cash_comparison: Mapping[str, object] | None = None,
    *,
    instrument_currency: str | None = None,
    instrument_id: str | None = None,
) -> AttributionResult:
    """Return descriptive broad and sector-relative attribution evidence.

    Returns are expected to be period returns, not prices. Values are aligned
    by timestamp where available, and no interpolation or forward-fill is
    performed. The result is informational and never execution authority.
    """

    for label, supplied in (
        ("instrument", instrument_returns),
        ("broad", broad_returns),
        ("sector", sector_returns),
        ("theme", theme_returns),
    ):
        if supplied is not None and _has_conflicting_duplicates(supplied):
            return _unavailable(
                f"The {label} return series has duplicate dates with conflicting values.",
                cash_fields=_cash_fields(
                    cash_comparison,
                    expected_currency=instrument_currency,
                    expected_instrument_id=instrument_id,
                ),
            )
    cash = _cash_fields(
        cash_comparison,
        expected_currency=instrument_currency,
        expected_instrument_id=instrument_id,
    )
    for label, supplied in (
        ("instrument", instrument_returns),
        ("broad", broad_returns),
        ("sector", sector_returns),
        ("theme", theme_returns),
    ):
        if supplied is not None and _has_non_simple_returns(supplied):
            return _unavailable(
                f"The {label} series holds values that are not simple period returns (at or below -100%).",
                cash_fields=cash,
            )
    broad_frame = pd.concat(
        [
            _clean_series(instrument_returns, "instrument"),
            _clean_series(broad_returns, "broad"),
        ],
        axis=1,
        join="inner",
    ).dropna()
    coverage = _source_coverage(instrument_returns, broad_returns, len(broad_frame))
    if coverage is not None and coverage < MIN_SOURCE_RETURN_COVERAGE:
        return _unavailable(
            f"Source-return coverage {coverage:.0%} is below the {MIN_SOURCE_RETURN_COVERAGE:.0%} minimum: "
            "too many shared dates hold missing or non-finite returns.",
            cash_fields=cash,
        )
    if len(broad_frame) < 2:
        return _unavailable(
            "Fewer than two clean overlapping instrument/broad return observations are available.",
            cash_fields=cash,
        )

    instrument_return = _compound(broad_frame["instrument"])
    benchmark_return = _compound(broad_frame["broad"])
    beta, correlation = _beta_corr(broad_frame["instrument"], broad_frame["broad"])
    alpha_proxy = _alpha(instrument_return, benchmark_return, beta)
    alpha_t_stat = _alpha_t_stat(broad_frame["instrument"], broad_frame["broad"], beta)
    alpha_intercept = _alpha_intercept(broad_frame["instrument"], broad_frame["broad"], beta)

    sector_return = sector_beta = sector_correlation = sector_relative_return = sector_alpha_proxy = None
    sector_sample_size = 0
    sector_status = "N/A"
    if sector_returns is not None:
        sector_frame = pd.concat(
            [
                _clean_series(instrument_returns, "instrument"),
                _clean_series(sector_returns, "sector"),
            ],
            axis=1,
            join="inner",
        ).dropna()
        sector_sample_size = len(sector_frame)
        if sector_sample_size >= 2:
            sector_status = "available"
            sector_return = _compound(sector_frame["sector"])
            sector_instrument_return = _compound(sector_frame["instrument"])
            sector_relative_return = sector_instrument_return - sector_return if sector_return is not None and sector_instrument_return is not None else None
            sector_beta, sector_correlation = _beta_corr(sector_frame["instrument"], sector_frame["sector"])
            sector_alpha_proxy = _alpha(sector_instrument_return, sector_return, sector_beta)

    theme_return = theme_beta = theme_correlation = theme_relative_return = theme_alpha_proxy = None
    theme_sample_size = 0
    theme_status = "N/A"
    if theme_returns is not None:
        theme_frame = pd.concat(
            [
                _clean_series(instrument_returns, "instrument"),
                _clean_series(theme_returns, "theme"),
            ],
            axis=1,
            join="inner",
        ).dropna()
        theme_sample_size = len(theme_frame)
        if theme_sample_size >= 2:
            theme_status = "available"
            theme_return = _compound(theme_frame["theme"])
            theme_instrument_return = _compound(theme_frame["instrument"])
            theme_relative_return = theme_instrument_return - theme_return if theme_instrument_return is not None and theme_return is not None else None
            theme_beta, theme_correlation = _beta_corr(theme_frame["instrument"], theme_frame["theme"])
            theme_alpha_proxy = _alpha(theme_instrument_return, theme_return, theme_beta)

    as_of = _as_of(broad_frame.index)
    return AttributionResult(
        instrument_return=instrument_return,
        benchmark_return=benchmark_return,
        beta=beta,
        correlation=correlation,
        alpha_proxy=alpha_proxy,
        alpha_t_stat=alpha_t_stat,
        sector_attribution=sector_status,
        sample_size=len(broad_frame),
        sector_return=sector_return,
        sector_beta=sector_beta,
        sector_correlation=sector_correlation,
        sector_relative_return=sector_relative_return,
        sector_alpha_proxy=sector_alpha_proxy,
        sector_sample_size=sector_sample_size,
        theme_attribution=theme_status,
        theme_return=theme_return,
        theme_beta=theme_beta,
        theme_correlation=theme_correlation,
        theme_relative_return=theme_relative_return,
        theme_alpha_proxy=theme_alpha_proxy,
        theme_sample_size=theme_sample_size,
        as_of=as_of,
        status="available",
        reason="Broad benchmark attribution computed from overlapping clean returns.",
        source_return_coverage=coverage,
        alpha_intercept=alpha_intercept,
        **cash,
    )


def _clean_series(series: pd.Series, name: str) -> pd.Series:
    if not isinstance(series, pd.Series):
        return pd.Series(dtype=float, name=name)
    result = pd.to_numeric(series, errors="coerce").replace([float("inf"), float("-inf")], pd.NA).dropna()
    # Identical duplicate dates collapse to one observation; conflicting ones are rejected by the caller.
    result = result[~result.index.duplicated(keep="first")]
    result.name = name
    return result


def _has_conflicting_duplicates(series: object) -> bool:
    if not isinstance(series, pd.Series) or series.index.is_unique:
        return False
    values = pd.to_numeric(series, errors="coerce")
    grouped = values.groupby(level=0, sort=False)
    return bool((grouped.nunique(dropna=False) > 1).any())


def _has_non_simple_returns(series: object) -> bool:
    """A finite value at or below -100% cannot be a simple period return (mixed metric, price or percent units)."""

    if not isinstance(series, pd.Series):
        return False
    values = pd.to_numeric(series, errors="coerce")
    finite = values[values.map(lambda value: isinstance(value, float) and isfinite(value))]
    return bool((finite <= -1.0).any())


def _source_coverage(instrument: object, broad: object, clean_overlap: int) -> float | None:
    """Clean overlapping observations over the dates both sources report (None when they share none)."""

    if not isinstance(instrument, pd.Series) or not isinstance(broad, pd.Series):
        return None
    shared = instrument.index.drop_duplicates().intersection(broad.index.drop_duplicates())
    return None if len(shared) == 0 else min(1.0, clean_overlap / len(shared))


def _compound(series: pd.Series) -> float | None:
    if series.empty:
        return None
    return float((1.0 + series.astype(float)).prod() - 1.0)


def _beta_corr(instrument: pd.Series, benchmark: pd.Series) -> tuple[float | None, float | None]:
    if len(instrument) < 2:
        return None, None
    variance = float(benchmark.var())
    beta = None if not isfinite(variance) or variance <= 0 else float(instrument.cov(benchmark) / variance)
    correlation = float(instrument.corr(benchmark))
    if not isfinite(correlation):
        correlation = None
    return beta, correlation


def _alpha(instrument_return: float | None, benchmark_return: float | None, beta: float | None) -> float | None:
    if instrument_return is None or benchmark_return is None or beta is None:
        return None
    return float(instrument_return - beta * benchmark_return)


def _alpha_intercept(instrument: pd.Series, benchmark: pd.Series, beta: float | None) -> float | None:
    if beta is None:
        return None
    return float(instrument.mean()) - beta * float(benchmark.mean())


def _alpha_t_stat(instrument: pd.Series, benchmark: pd.Series, beta: float | None) -> float | None:
    if beta is None or len(instrument) < 3:
        return None
    count = len(instrument)
    mean_benchmark = float(benchmark.mean())
    centered_benchmark = benchmark - mean_benchmark
    slope_variation = float((centered_benchmark ** 2).sum())
    if not isfinite(slope_variation) or slope_variation <= 0:
        return None
    intercept = _alpha_intercept(instrument, benchmark, beta)
    residuals = (instrument - instrument.mean()) - beta * centered_benchmark
    residual_variance = float((residuals ** 2).sum()) / (count - 2)
    intercept_variance = residual_variance * (1.0 / count + (mean_benchmark * mean_benchmark) / slope_variation)
    if not isfinite(intercept_variance) or intercept_variance <= 0:
        return None
    statistic = intercept / (intercept_variance ** 0.5)
    return statistic if isfinite(statistic) else None


def _as_of(index: pd.Index) -> str | None:
    if len(index) == 0:
        return None
    parsed = pd.to_datetime(index, errors="coerce")
    if len(parsed) == 0 or pd.isna(parsed.max()):
        return None
    return parsed.max().date().isoformat()


def _unavailable(
    reason: str,
    *,
    cash_fields: Mapping[str, object] | None = None,
) -> AttributionResult:
    return AttributionResult(
        None,
        None,
        None,
        None,
        None,
        None,
        "N/A",
        0,
        reason=reason,
        **(dict(cash_fields) if cash_fields is not None else {}),
    )


def _cash_fields(
    value: Mapping[str, object] | None,
    *,
    expected_currency: str | None = None,
    expected_instrument_id: str | None = None,
) -> dict[str, object]:
    if value is not None and expected_currency is None:
        value = {
            "status": "unavailable",
            "reason": "instrument currency is unavailable for cash comparison",
        }
    value = validate_cash_comparison_result(
        value,
        expected_currency=expected_currency,
        expected_instrument_id=expected_instrument_id,
    ).as_dict()
    return {
        "cash_instrument_return": _optional_float(value.get("instrument_return")),
        "cash_return": _optional_float(value.get("cash_return")),
        "excess_over_cash": _optional_float(value.get("excess_over_cash")),
        "cash_instrument_id": value.get("instrument_id"),
        "cash_currency": value.get("currency"),
        "cash_unit": value.get("unit"),
        "cash_dataset_kind": value.get("dataset_kind"),
        "cash_start_date": value.get("start_date"),
        "cash_end_date": value.get("end_date"),
        "cash_horizon_years": _optional_float(value.get("horizon_years")),
        "cash_rate": _optional_float(value.get("rate")),
        "cash_vintage": value.get("vintage"),
        "cash_comparison_status": str(value.get("status", "unavailable")),
        "cash_comparison_reason": value.get("reason") if value else "Cash comparison unavailable.",
        "cash_source_id": value.get("source_id"),
        "cash_source_authority": value.get("source_authority"),
        "cash_source_checksum": value.get("source_checksum"),
        "cash_source_terms": value.get("source_terms"),
        "cash_methodology": value.get("methodology"),
        "cash_mapping_methodology": value.get("mapping_methodology"),
        "cash_day_count": value.get("day_count"),
        "cash_compounding": value.get("compounding"),
        "cash_reinvestment": value.get("reinvestment"),
        "cash_effective_at": value.get("effective_at"),
        "cash_published_at": value.get("published_at"),
        "cash_available_at": value.get("available_at"),
        "cash_curve_id": value.get("curve_id"),
        "cash_curve_version": value.get("curve_version"),
        "cash_curve_revision": value.get("curve_revision"),
        "cash_curve_type": value.get("curve_type"),
        "cash_extrapolation_allowed": value.get("extrapolation_allowed"),
        "cash_fallback": value.get("fallback"),
        "cash_fallback_from": value.get("fallback_from"),
        "cash_interpolation": value.get("interpolation"),
        "cash_freshness": value.get("freshness"),
        "cash_freshness_status": value.get("freshness_status"),
        "cash_decision_time": value.get("decision_time"),
        "cash_knowledge_cutoff": value.get("knowledge_cutoff"),
        "inflation_context": value.get("inflation_context"),
    }


def _optional_float(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None
