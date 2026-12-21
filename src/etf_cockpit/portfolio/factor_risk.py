"""Transparent, local-first multi-factor risk estimation.

The model deliberately uses public, inspectable descriptors and adjusted-price
returns.  It is an evidence model for research and portfolio review; it never
creates execution authority or silently fills missing exposures.
"""

from __future__ import annotations

from collections.abc import Iterable
import math

import numpy as np
import pandas as pd

from etf_cockpit.core.pandas_values import float_nan_text_or_empty as _clean_label


FACTOR_MODEL_VERSION = "factor_risk.v2"
FIT_BASIS = "huber_irls_minimum_norm_model_based_errors"
ANNUALISATION_FACTOR = 252.0
NUMERIC_FACTORS = ("size", "value", "momentum", "quality", "investment", "low_volatility")
LOOKTHROUGH_DIMENSIONS = ("industry", "country", "currency")
EXPOSURE_BASIS = "current_exposure_replay"
PIT_EXPOSURE_BASIS = "point_in_time_panel_exposure"
# Not point-in-time even with a panel: size comes from the current issuer capitalisation and the category
# one-hots from the current allocation and look-through.
_NON_PIT_DESCRIPTORS = ("size", *LOOKTHROUGH_DIMENSIONS)
_EXPOSURE_COLUMNS = (
    "instrument_id",
    "factor",
    "raw_value",
    "exposure",
    "descriptor",
    "source",
    "coverage",
)


def build_factor_exposures(
    allocation: pd.DataFrame,
    latest_features: pd.DataFrame | None = None,
    holdings: pd.DataFrame | None = None,
    *,
    as_of: object | None = None,
) -> pd.DataFrame:
    """Build inspectable numeric and categorical exposures.

    Numeric descriptors are robustly winsorised and standardised across the
    supplied universe.  Category exposures use explicit one-hot weights.  A
    missing descriptor remains missing and is reported in model coverage. ``as_of`` is the decision
    date: feature rows dated after it (or undated, when dates exist) are never used.
    """

    columns = list(_EXPOSURE_COLUMNS)
    if allocation is None or allocation.empty or "etf_id" not in allocation.columns:
        return pd.DataFrame(columns=columns)
    allocation_frame = allocation.copy()
    feature_frame = _latest_feature_rows(latest_features, as_of=as_of)
    if not feature_frame.empty:
        feature_frame = feature_frame.rename(columns={"etf_id": "instrument_id"})
        allocation_frame = allocation_frame.merge(feature_frame, left_on="etf_id", right_on="instrument_id", how="left", suffixes=("", "_feature"))
    lookthrough = _lookthrough_map(holdings)
    national_ids = _national_country_ids(holdings)
    rows: list[dict[str, object]] = []
    for _, item in allocation_frame.iterrows():
        instrument_id = str(item.get("etf_id") or "").strip()
        if not instrument_id:
            continue
        numeric_values = {
            "size": _positive_log_value(item.get("issuer_market_cap_eur")),
            "value": _first_number(item, ("value_score_10", "value_score", "stock_value_score")),
            "momentum": _first_number(item, ("momentum_120d", "momentum_60d", "return_60d_log")),
            "quality": _first_number(item, ("quality_score_10", "quality_score", "stock_quality_score")),
            "investment": _first_number(item, ("investment_score_10", "investment_score")),
            "low_volatility": _negative_number(_first_number(item, ("vol_60d_ann", "vol_120d_ann", "ewma_vol_ann"))),
        }
        rows.append(_exposure_row(instrument_id, "market", 1.0, "market_presence", "allocation", 1.0))
        for factor, value in numeric_values.items():
            rows.append(_exposure_row(instrument_id, factor, value, _descriptor_name(factor), _numeric_source(item, factor), float(pd.notna(value))))

        for dimension, allocation_column in (("industry", "sector"), ("country", "country"), ("currency", "currency")):
            mapped = lookthrough.get(instrument_id, {}).get(dimension, {})
            if mapped:
                # A country exposure comes from the national source; a regional label stands in only
                # when no national label exists and is then labelled as a proxy, never as a country.
                descriptor = "region_proxy" if dimension == "country" and instrument_id not in national_ids else dimension
                for label, weight in mapped.items():
                    rows.append(_exposure_row(instrument_id, f"{dimension}:{label}", weight, descriptor, "holdings_lookthrough", min(1.0, sum(mapped.values()))))
                continue
            label = _clean_label(item.get(allocation_column))
            descriptor = allocation_column
            if not label and dimension == "country":
                label, descriptor = _clean_label(item.get("region")), "region_proxy"
            if label:
                rows.append(_exposure_row(instrument_id, f"{dimension}:{label}", 1.0, descriptor, "allocation_metadata", 1.0))

    frame = pd.DataFrame(rows, columns=columns)
    if frame.empty:
        return pd.DataFrame(columns=columns)
    for factor in NUMERIC_FACTORS:
        mask = frame["factor"].eq(factor) & frame["raw_value"].notna()
        frame.loc[mask, "exposure"] = _robust_standardise(frame.loc[mask, "raw_value"])
    frame["coverage"] = pd.to_numeric(frame["coverage"], errors="coerce").fillna(0.0).clip(0.0, 1.0)
    return frame.sort_values(["factor", "instrument_id"], kind="stable").reset_index(drop=True)


def build_factor_risk_report(
    prices: pd.DataFrame,
    allocation: pd.DataFrame,
    latest_features: pd.DataFrame | None = None,
    holdings: pd.DataFrame | None = None,
    *,
    public_factors: pd.DataFrame | None = None,
    window: int = 252,
    as_of: object | None = None,
    exposure_panel: pd.DataFrame | None = None,
    returns: pd.DataFrame | None = None,
) -> dict[str, object]:
    """Estimate factor, specific and portfolio risk with visible limitations.

    ``exposure_panel`` (rows of ``etf_id``, ``date`` and descriptor columns) makes each cross-sectional fit use the
    latest descriptor matrix dated strictly before that date; ``None`` replays the current exposures.
    ``returns`` is the log-return matrix of ``_return_matrix(prices, window=window)`` when the caller built it
    already; ``prices`` then only gives the coverage row count (``None``: 0).
    """

    exposures = build_factor_exposures(allocation, latest_features, holdings, as_of=as_of)
    returns = _return_matrix(prices, window=window) if returns is None else returns
    empty_factor_returns = pd.DataFrame(columns=["date", "factor", "factor_return", "standard_error", "sample_count", "method"])
    empty_contributions = pd.DataFrame(columns=["factor", "portfolio_exposure", "variance_contribution", "variance_share"])
    empty_specific = pd.DataFrame(columns=["instrument_id", "specific_vol_ann", "sample_count", "coverage"])
    coverage = _coverage_report(prices, returns, exposures, holdings, allocation)
    invalid_weight_ids = _invalid_weight_ids(allocation)
    if invalid_weight_ids:
        return _unavailable_report(
            exposures,
            coverage,
            empty_factor_returns,
            empty_contributions,
            empty_specific,
            "invalid_allocation_weight: explicit allocation weights must be finite numbers "
            f"(invalid: {', '.join(invalid_weight_ids)}).",
            reason_code="invalid_allocation_weight",
        )
    if returns.empty or exposures.empty:
        return _unavailable_report(exposures, coverage, empty_factor_returns, empty_contributions, empty_specific, "Adjusted-price returns or transparent factor descriptors are unavailable.")

    matrix = exposures.pivot_table(index="instrument_id", columns="factor", values="exposure", aggfunc="sum", sort=True)
    matrix = _fill_absent_categories(exposures, matrix)
    matrix = matrix.reindex(index=sorted(set(returns.columns) & set(matrix.index)))
    if matrix.empty or len(matrix.index) < 2:
        report = _unavailable_report(exposures, coverage, empty_factor_returns, empty_contributions, empty_specific, "At least two instruments with adjusted-price history and descriptors are required.")
        report["diagnostics"]["excluded_factors"] = {}
        return report

    selected, excluded = _select_factors(matrix, returns)
    if not selected:
        return _unavailable_report(exposures, coverage, empty_factor_returns, empty_contributions, empty_specific, "No factor has enough cross-sectional coverage for estimation.") | {"excluded_factors": excluded}
    selected_exposures = matrix[selected]
    if selected_exposures.isna().to_numpy().any() or not np.isfinite(selected_exposures.to_numpy(float)).all():
        report = _unavailable_report(
            exposures,
            coverage,
            empty_factor_returns,
            empty_contributions,
            empty_specific,
            "factor_exposures_unavailable: selected factors have incomplete instrument exposures.",
            reason_code="factor_exposures_unavailable",
        )
        report["diagnostics"].update({"excluded_factors": excluded})
        return report
    panels = None if exposure_panel is None else _panel_matrices(allocation, exposure_panel, holdings, selected)
    factor_returns, residuals, fit_diagnostics = _fit_cross_sectional(returns, matrix[selected], panels)
    if factor_returns.empty:
        report = _unavailable_report(exposures, coverage, factor_returns, empty_contributions, empty_specific, "Cross-sectional factor returns are unavailable for the selected sample.")
        report["diagnostics"].update({"excluded_factors": excluded, "fit": fit_diagnostics})
        return report
    specific = _specific_risk(residuals, returns)
    weights = _weights(allocation)
    held = weights.index[weights.ne(0.0)]
    specific_volatility = specific.set_index("instrument_id")["specific_vol_ann"]
    if len(held):
        specific_volatility = specific_volatility.reindex(held)
    specific_volatility = pd.to_numeric(specific_volatility, errors="coerce")
    if specific_volatility.isna().any() or not np.isfinite(specific_volatility.to_numpy(float)).all():
        report = _unavailable_report(
            exposures,
            coverage,
            factor_returns,
            empty_contributions,
            specific,
            "specific_risk_unavailable: at least two residual observations are required for each held instrument.",
            reason_code="specific_risk_unavailable",
        )
        report["diagnostics"].update({"excluded_factors": excluded, "fit": fit_diagnostics})
        return report
    factor_covariance, covariance_diagnostics = _factor_covariance(factor_returns, selected)
    if factor_covariance.empty or covariance_diagnostics.get("status") == "unavailable":
        report = _unavailable_report(
            exposures,
            coverage,
            factor_returns,
            empty_contributions,
            empty_specific,
            "factor_covariance_unavailable: selected factors lack sufficient shared return history.",
            reason_code="factor_covariance_unavailable",
        )
        report["diagnostics"].update({"excluded_factors": excluded, "fit": fit_diagnostics, "covariance": covariance_diagnostics})
        return report
    portfolio_contributions, instrument_contributions, portfolio = _portfolio_decomposition(allocation, matrix[selected], factor_covariance, specific)
    if portfolio.get("status") == "unavailable":
        report = _unavailable_report(
            exposures,
            coverage,
            factor_returns,
            empty_contributions,
            specific,
            "factor_risk_decomposition_unavailable: a selected exposure or specific-risk input is missing.",
            reason_code=str(portfolio.get("reason_code", "factor_risk_decomposition_unavailable")),
        )
        report["diagnostics"].update({"excluded_factors": excluded, "fit": fit_diagnostics, "covariance": covariance_diagnostics})
        return report
    baseline_beta = _simple_beta_baseline(returns)
    stability = _stability_report(factor_returns)
    public_validation = validate_public_factor_series(factor_returns, public_factors)
    warnings = _warnings(coverage, excluded, specific, public_validation, covariance_diagnostics)
    status = "available" if not warnings else "partial"
    # Without a panel, cross-sectional fits apply the CURRENT descriptor matrix to every historical date, so the
    # factor returns are a replay of today's exposures, not point-in-time exposures.  Label it.
    basis = EXPOSURE_BASIS if exposure_panel is None else PIT_EXPOSURE_BASIS
    warnings = [*warnings, basis]
    diagnostics = {
        "model_version": FACTOR_MODEL_VERSION,
        "method": "iteratively reweighted cross-sectional least squares",
        "window": int(window),
        "winsorisation": "robust median/MAD; clipped at +/-3",
        "selected_factors": selected,
        "excluded_factors": excluded,
        "fit": fit_diagnostics,
        # The market column and a full set of category dummies are not separately identified (their sum is);
        # the fitted values are unique. A rank below the column count means this (T-L08b, AUD-034.d).
        "fit_basis": FIT_BASIS,
        "design_rank": int(np.linalg.matrix_rank(matrix[selected].to_numpy(float))),
        "covariance": covariance_diagnostics,
        "stability": stability,
        "public_factor_validation": public_validation,
        "baseline_beta": baseline_beta,
        "warnings": warnings,
        "exposure_basis": basis,
    }
    if exposure_panel is not None:
        diagnostics["non_point_in_time_descriptors"] = list(_NON_PIT_DESCRIPTORS)
        diagnostics["exposure_note"] = (
            "Factor returns are estimates conditional on the descriptor set; each date uses the latest panel matrix dated "
            "strictly before it. size and industry/country/currency exposures are current, not point-in-time, and the "
            "portfolio decomposition applies current exposures."
        )
    return {
        "status": status,
        "message": "Transparent factor and specific-risk evidence; execution_allowed=false.",
        "model_version": FACTOR_MODEL_VERSION,
        "execution_allowed": False,
        "factor_exposures": exposures,
        "exposure_matrix": matrix,
        "factor_returns": factor_returns,
        "factor_covariance": factor_covariance,
        "specific_risk": specific,
        "portfolio_contributions": portfolio_contributions,
        "instrument_contributions": instrument_contributions,
        "portfolio": portfolio,
        "coverage": coverage,
        "diagnostics": diagnostics,
        "warnings": warnings,
        "exposure_basis": basis,
    }


def validate_public_factor_series(factor_returns: pd.DataFrame, public_factors: pd.DataFrame | None) -> dict[str, object]:
    """Compare supplied public factor returns without fetching or trusting them."""

    if public_factors is None or public_factors.empty:
        return {"status": "unavailable", "message": "No public factor validation series supplied.", "rows": []}
    model = _factor_return_wide(factor_returns)
    public = _public_factor_wide(public_factors)
    common = sorted(set(model.columns) & set(public.columns))
    if not common:
        return {"status": "unavailable", "message": "Public factor series has no matching factor names.", "rows": []}
    rows: list[dict[str, object]] = []
    for factor in common:
        joined = pd.concat([model[factor], public[factor]], axis=1, join="inner").dropna()
        joined.columns = ["model", "public"]
        if len(joined) < 3:
            continue
        rows.append(
            {
                "factor": factor,
                "observations": int(len(joined)),
                "correlation": _safe_corr(joined["model"], joined["public"]),
                "mean_absolute_error": float((joined["model"] - joined["public"]).abs().mean()),
            }
        )
    return {"status": "available" if rows else "unavailable", "message": "Public factor comparison is descriptive validation only.", "rows": rows}


def _exposure_row(instrument_id: str, factor: str, value: object, descriptor: str, source: str, coverage: float) -> dict[str, object]:
    numeric = _numeric_or_nan(value)
    return {"instrument_id": instrument_id, "factor": factor, "raw_value": numeric, "exposure": numeric, "descriptor": descriptor, "source": source, "coverage": coverage}


def _latest_feature_rows(features: pd.DataFrame | None, *, as_of: object | None = None) -> pd.DataFrame:
    if features is None or features.empty or "etf_id" not in features.columns:
        return pd.DataFrame()
    frame = features.copy()
    if "date" in frame.columns:
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        # An undated row has no point-in-time standing: it must neither sort after real
        # observations and overwrite the latest nor be treated as known at the decision date.
        frame = frame[frame["date"].notna()]
        if as_of is not None:
            cutoff = pd.Timestamp(as_of)
            if cutoff.tzinfo is not None:
                cutoff = cutoff.tz_convert(None)
            frame = frame[frame["date"] <= cutoff.normalize()]
        frame = frame.sort_values(["etf_id", "date"], kind="stable")
    return frame.groupby("etf_id", as_index=False, sort=True).tail(1).reset_index(drop=True)


_IDENTITY_COLUMNS = ("holding_id", "holding_name", "security")


def validated_lookthrough(holdings: pd.DataFrame, id_column: str = "etf_id") -> tuple[pd.DataFrame, dict[str, str]]:
    """Latest look-through snapshot of each fund that passes validation, and the rejection reason of each other fund.

    A snapshot is rejected, not repaired; only an exact repeat of one constituent row (same identity and weight) counts once.
    """

    frame = holdings.dropna(subset=[id_column]).reset_index(drop=True)
    if "as_of_date" in frame.columns:
        frame = frame.assign(as_of_date=pd.to_datetime(frame["as_of_date"], errors="coerce"))
        frame = frame[frame["as_of_date"].notna() & (frame["as_of_date"] == frame.groupby(id_column)["as_of_date"].transform("max"))]
    identity = next((column for column in _IDENTITY_COLUMNS if column in frame.columns), None)
    kept: list[pd.DataFrame] = []
    rejected: dict[str, str] = {}
    for key, group in frame.groupby(id_column, sort=True):
        weights = group["weight"].map(_safe_holding_weight)
        if weights.isna().any():
            rejected[str(key)] = "invalid_weight"
            continue
        group = group.assign(weight=weights.astype(float))
        if identity is not None:
            named = group[identity].notna() & group[identity].astype(str).str.strip().ne("")
            group = group[~(named & group.duplicated(subset=[identity, "weight"]))]
            if group.loc[named.loc[group.index], identity].duplicated().any():
                rejected[str(key)] = "conflicting_duplicate_constituent"
                continue
        if math.fsum(group["weight"]) > 1.01 + 1e-9:
            rejected[str(key)] = "weights_exceed_100_percent"
            continue
        kept.append(group)
    return (pd.concat(kept) if kept else frame.iloc[0:0]), rejected


def _lookthrough_map(holdings: pd.DataFrame | None) -> dict[str, dict[str, dict[str, float]]]:
    result: dict[str, dict[str, dict[str, float]]] = {}
    if holdings is None or holdings.empty:
        return result
    id_column = "instrument_id" if "instrument_id" in holdings.columns else "etf_id" if "etf_id" in holdings.columns else None
    if id_column is None or "weight" not in holdings.columns:
        return result
    frame, _ = validated_lookthrough(holdings, id_column)
    for instrument_id, group in frame.groupby(id_column, sort=True):
        dimensions: dict[str, dict[str, float]] = {}
        for dimension, column in (("industry", "sector"), ("country", _geo_column(group)), ("currency", "currency")):
            if column not in group.columns:
                continue
            labels = group[column].map(_clean_label)
            valid = group.loc[labels.ne("")].copy()
            if valid.empty:
                continue
            valid["label"] = labels.loc[valid.index]
            weighted = valid.groupby("label", sort=True)["weight"].sum()
            dimensions[dimension] = {str(label): float(weight) for label, weight in weighted.items() if float(weight) > 0}
        if dimensions:
            result[str(instrument_id)] = dimensions
    return result


def _geo_column(group: pd.DataFrame) -> str:
    """National ``country`` column when it carries labels, else the regional ``region`` proxy."""

    if "country" in group.columns and group["country"].map(_clean_label).ne("").any():
        return "country"
    return "region"


def _national_country_ids(holdings: pd.DataFrame | None) -> set[str]:
    if holdings is None or holdings.empty or "country" not in holdings.columns:
        return set()
    id_column = "instrument_id" if "instrument_id" in holdings.columns else "etf_id" if "etf_id" in holdings.columns else None
    if id_column is None:
        return set()
    labelled = holdings["country"].map(_clean_label).ne("")
    return {str(item) for item in holdings.loc[labelled, id_column].dropna()}


def _safe_holding_weight(value: object) -> float | None:
    if pd.api.types.is_bool(value):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and 0 <= number <= 1 else None


def _descriptor_name(factor: str) -> str:
    return {"low_volatility": "negative_realised_volatility"}.get(factor, factor)


def _numeric_source(item: pd.Series, factor: str) -> str:
    if factor in {"momentum", "low_volatility"} and any(column in item.index for column in ("momentum_120d", "momentum_60d", "vol_60d_ann", "vol_120d_ann", "ewma_vol_ann")):
        return "adjusted_price_features"
    if factor == "size" and pd.notna(item.get("issuer_market_cap_eur")):
        return "issuer_market_capitalisation"
    return "fundamental_descriptors" if factor in {"value", "quality", "investment"} else "unavailable"


def _positive_log_value(value: object) -> float | None:
    number = _numeric_or_nan(value)
    return None if not np.isfinite(number) or number <= 0 else float(np.log1p(number))


def _negative_number(value: object) -> float | None:
    number = _numeric_or_nan(value)
    return None if not np.isfinite(number) else -number


def _first_number(item: pd.Series, columns: Iterable[str]) -> float | None:
    for column in columns:
        value = _numeric_or_nan(item.get(column))
        if np.isfinite(value):
            return value
    return None


def _numeric_or_nan(value: object) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float("nan")
    return number if math.isfinite(number) else float("nan")


def _robust_standardise(values: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    median = float(numeric.median())
    mad = float((numeric - median).abs().median())
    scale = 1.4826 * mad
    if not np.isfinite(scale) or scale <= 1e-12:
        scale = float(numeric.std(ddof=0))
    if not np.isfinite(scale) or scale <= 1e-12:
        return pd.Series(0.0, index=values.index)
    return ((numeric - median) / scale).clip(-3.0, 3.0)


def _return_matrix(prices: pd.DataFrame, *, window: int) -> pd.DataFrame:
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
    returns = np.log(pivot / pivot.shift(1)).replace([np.inf, -np.inf], np.nan).dropna(how="all")
    if window > 0:
        returns = returns.tail(int(window))
    return returns.dropna(axis=1, how="all")


def _select_factors(matrix: pd.DataFrame, returns: pd.DataFrame) -> tuple[list[str], dict[str, str]]:
    available = [column for column in matrix.columns if column == "market" or column in NUMERIC_FACTORS or str(column).split(":", 1)[0] in LOOKTHROUGH_DIMENSIONS]
    selected: list[str] = ["market"] if "market" in available else []
    excluded: dict[str, str] = {}
    candidates = [column for column in available if column != "market"]
    for factor in candidates:
        values = matrix[factor].dropna()
        if len(values) < 3:
            excluded[str(factor)] = "fewer_than_three_exposures"
            continue
        if values.nunique(dropna=True) < 2:
            excluded[str(factor)] = "constant_exposure"
            continue
        if ":" in str(factor) and matrix.loc[matrix.index.intersection(returns.columns), factor].isna().any():
            excluded[str(factor)] = "incomplete_category_exposure"
            continue
        proposed = [*selected, factor]
        valid_instruments = matrix[proposed].dropna().index.intersection(returns.columns)
        minimum = max(5, 2 * len(proposed))
        if len(valid_instruments) < minimum:
            excluded[str(factor)] = f"insufficient_cross_section:{len(valid_instruments)}<{minimum}"
            continue
        selected.append(str(factor))
    return selected, excluded


def _panel_matrices(allocation: pd.DataFrame, panel: pd.DataFrame, holdings: pd.DataFrame | None, factors: list[str]) -> list[tuple[pd.Timestamp, pd.DataFrame]]:
    """One exposure matrix per panel date, built only from panel rows known on or before that date."""

    if panel.empty or not {"etf_id", "date"}.issubset(panel.columns):
        return []
    panel = panel.assign(date=pd.to_datetime(panel["date"], errors="coerce", utc=True).dt.tz_localize(None))
    # Descriptors come from the dated panel only; an allocation column of the same name would win the merge.
    descriptors = ("value_score_10", "value_score", "stock_value_score", "momentum_120d", "momentum_60d", "return_60d_log", "quality_score_10", "quality_score", "stock_quality_score", "investment_score_10", "investment_score", "vol_60d_ann", "vol_120d_ann", "ewma_vol_ann")
    allocation = allocation.drop(columns=list(descriptors), errors="ignore")
    matrices: list[tuple[pd.Timestamp, pd.DataFrame]] = []
    for day in sorted(panel["date"].dropna().dt.normalize().unique()):
        exposures = build_factor_exposures(allocation, panel, holdings, as_of=day)
        if exposures.empty:
            continue
        matrix = exposures.pivot_table(index="instrument_id", columns="factor", values="exposure", aggfunc="sum", sort=True)
        matrices.append((pd.Timestamp(day), _fill_absent_categories(exposures, matrix).reindex(columns=factors)))
    return matrices


def _fit_cross_sectional(returns: pd.DataFrame, exposures: pd.DataFrame, panels: list[tuple[pd.Timestamp, pd.DataFrame]] | None = None) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, object]]:
    """Per date, the robust fit of the instruments with a return and every exposure, in ``returns`` column order.

    Each exposure matrix is aligned to the return columns once. The fit gets the rows a per-date pandas join
    gave, in that join's memory order (BLAS results can depend on it), so ``_robust_fit`` sees identical inputs.
    """

    factor_names = list(exposures.columns)
    factor_rows: list[dict[str, object]] = []
    residual_parts: list[tuple[object, pd.Index, np.ndarray, np.ndarray, np.ndarray]] = []
    dates = sorted(returns.index)
    usable_dates = 0
    values = returns.to_numpy(dtype=float)
    row_of = {dt: position for position, dt in enumerate(returns.index)}
    aligned: dict[int, tuple[np.ndarray, pd.Index, np.ndarray, np.ndarray]] = {}
    fortran: dict[tuple[int, bool], bool] = {}
    minimum = max(5, 2 * len(factor_names))
    for dt in dates:
        matrix = exposures
        if panels is not None:
            known = [item for day, item in panels if day < pd.Timestamp(dt).normalize()]
            if not known:
                continue
            matrix = known[-1]
        if id(matrix) not in aligned:
            columns = np.flatnonzero(returns.columns.isin(matrix.index))
            ids = returns.columns[columns]
            x_values = matrix.loc[ids, factor_names].to_numpy(dtype=float)
            aligned[id(matrix)] = columns, ids, x_values, ~np.isnan(x_values).any(axis=1)
        columns, ids, x_values, complete = aligned[id(matrix)]
        observed = values[row_of[dt], columns]
        keep = complete & ~np.isnan(observed)
        if keep.sum() < minimum:
            continue
        order = (id(matrix), bool(keep.all()))
        if order not in fortran:  # the join's layout depends on the matrix blocks and on whether rows drop
            joined = pd.concat([returns.loc[[dt]].T.rename(columns={dt: "observed_return"}), matrix], axis=1, join="inner")
            joined = joined.dropna(subset=["observed_return", *factor_names])
            fortran[order] = bool(joined[factor_names].to_numpy(float).flags.f_contiguous)
        x_date = np.asfortranarray(x_values[keep]) if fortran[order] else np.ascontiguousarray(x_values[keep])
        beta, standard_error, residual = _robust_fit(x_date, observed[keep])
        usable_dates += 1
        day = pd.Timestamp(dt).date()
        for index, factor in enumerate(factor_names):
            factor_rows.append({"date": day, "factor": factor, "factor_return": float(beta[index]), "standard_error": float(standard_error[index]), "sample_count": int(keep.sum()), "method": "robust_cross_sectional"})
        residual_parts.append((day, ids[keep], observed[keep], x_date @ beta, residual))
    factor_columns = ["date", "factor", "factor_return", "standard_error", "sample_count", "method"]
    residual_columns = ["date", "instrument_id", "observed_return", "fitted_return", "residual"]
    residuals = pd.DataFrame([], columns=residual_columns)
    if residual_parts:
        residuals = pd.DataFrame(
            {
                "date": np.array([day for day, ids, *_ in residual_parts for _ in ids], dtype=object),
                "instrument_id": np.array([str(item) for _, ids, *_ in residual_parts for item in ids], dtype=object),
                "observed_return": np.concatenate([part[2] for part in residual_parts]),
                "fitted_return": np.concatenate([part[3] for part in residual_parts]),
                "residual": np.concatenate([part[4] for part in residual_parts]),
            },
            columns=residual_columns,
        )
    return pd.DataFrame(factor_rows, columns=factor_columns), residuals, {"candidate_dates": len(dates), "usable_dates": usable_dates, "factor_count": len(factor_names)}


def _robust_fit(x_values: np.ndarray, y_values: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Huber IRLS; ``lstsq`` returns the minimum-norm solution, the errors are model-based (no sandwich) with ``dof = max(1, n - columns)``."""

    weights = np.ones(len(y_values), dtype=float)
    beta = np.linalg.lstsq(x_values, y_values, rcond=None)[0]
    for _ in range(6):
        root_weights = np.sqrt(weights)
        beta = np.linalg.lstsq(x_values * root_weights[:, None], y_values * root_weights, rcond=None)[0]
        residual = y_values - x_values @ beta
        scale = 1.4826 * float(np.median(np.abs(residual - np.median(residual))))
        if not np.isfinite(scale) or scale <= 1e-12:
            break
        limit = 1.345 * scale
        absolute = np.abs(residual)
        weights = np.where(absolute <= limit, 1.0, limit / np.maximum(absolute, 1e-12))
    residual = y_values - x_values @ beta
    gram = x_values.T @ (weights[:, None] * x_values)
    covariance = np.linalg.pinv(gram)
    degrees_of_freedom = max(1, len(y_values) - x_values.shape[1])
    variance = float(np.sum(weights * residual**2) / degrees_of_freedom)
    standard_error = np.sqrt(np.maximum(0.0, np.diag(covariance) * variance))
    return beta, standard_error, residual


def _factor_covariance(factor_returns: pd.DataFrame, selected: list[str]) -> tuple[pd.DataFrame, dict[str, object]]:
    wide = _factor_return_wide(factor_returns).reindex(columns=selected)
    complete = wide.dropna(how="any")
    if len(complete) < 2:
        return pd.DataFrame(), {
            "status": "unavailable",
            "reason_code": "factor_covariance_shared_history_unavailable",
            "observations": int(len(complete)),
        }
    covariance_frame = complete.cov(min_periods=2).reindex(index=selected, columns=selected)
    if covariance_frame.isna().to_numpy().any() or not np.isfinite(covariance_frame.to_numpy(float)).all():
        return pd.DataFrame(), {
            "status": "unavailable",
            "reason_code": "factor_covariance_inputs_incomplete",
            "observations": int(len(complete)),
        }
    covariance = covariance_frame.to_numpy(float)
    covariance = (covariance + covariance.T) / 2.0
    if not np.isfinite(covariance).all():
        return pd.DataFrame(), {
            "status": "unavailable",
            "reason_code": "factor_covariance_inputs_incomplete",
            "observations": int(len(complete)),
        }
    eigenvalues, eigenvectors = np.linalg.eigh(covariance)
    floor = max(float(np.nanmax(np.diag(covariance))) * 1e-8 if covariance.size else 0.0, 1e-12)
    regularised = bool(np.any(eigenvalues < floor))
    eigenvalues = np.maximum(eigenvalues, floor)
    covariance = eigenvectors @ np.diag(eigenvalues) @ eigenvectors.T
    diagnostics = {
        "status": "available",
        "observations": int(len(complete)),
        "condition_number": _condition_number(covariance),
        "minimum_eigenvalue": float(np.min(eigenvalues)) if len(eigenvalues) else None,
        "regularised": regularised,
        "annualised": False,
    }
    return pd.DataFrame(covariance, index=selected, columns=selected), diagnostics


def _specific_risk(residuals: pd.DataFrame, returns: pd.DataFrame) -> pd.DataFrame:
    ids = sorted(map(str, returns.columns))
    rows: list[dict[str, object]] = []
    positions = residuals.groupby("instrument_id", sort=False).indices if not residuals.empty else {}
    for instrument_id in ids:
        values = residuals["residual"].iloc[positions[instrument_id]] if instrument_id in positions else pd.Series(dtype=float)
        values = pd.to_numeric(values, errors="coerce").dropna()
        volatility = float(values.std(ddof=1) * np.sqrt(ANNUALISATION_FACTOR)) if len(values) >= 2 else float("nan")
        rows.append({"instrument_id": instrument_id, "specific_vol_ann": volatility, "sample_count": int(len(values)), "coverage": float(len(values) / max(1, len(returns)))})
    return pd.DataFrame(rows)


def _portfolio_decomposition(
    allocation: pd.DataFrame,
    exposures: pd.DataFrame,
    covariance: pd.DataFrame,
    specific: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, object]]:
    factor_names = list(covariance.columns)
    allocation_weights = _weights(allocation)
    held = allocation_weights.index[allocation_weights.ne(0.0)]
    instruments = list(held) if len(held) else list(exposures.index)
    exposure_matrix = exposures.reindex(index=instruments, columns=factor_names)
    specific_lookup = specific.set_index("instrument_id")["specific_vol_ann"] if not specific.empty else pd.Series(dtype=float)
    specific_values = pd.to_numeric(specific_lookup.reindex(instruments), errors="coerce")
    if (
        covariance.empty
        or exposure_matrix.isna().to_numpy().any()
        or specific_values.isna().any()
        or not np.isfinite(covariance.to_numpy(float)).all()
        or not np.isfinite(exposure_matrix.to_numpy(float)).all()
        or not np.isfinite(specific_values.to_numpy(float)).all()
    ):
        return pd.DataFrame(), pd.DataFrame(), {
            "status": "unavailable",
            "reason_code": "factor_risk_decomposition_inputs_incomplete",
            "annualised_volatility": None,
            "component_share_sum": None,
        }
    weights = allocation_weights.reindex(instruments).fillna(0.0).to_numpy(float)
    matrix = exposure_matrix.to_numpy(float)
    portfolio_exposure = weights @ matrix
    annual_covariance = covariance.to_numpy(float) * ANNUALISATION_FACTOR
    factor_variance_contributions = portfolio_exposure * (annual_covariance @ portfolio_exposure)
    specific_vol = specific_values.to_numpy(float)
    specific_instrument_contribution = weights**2 * specific_vol**2
    factor_variance = float(np.sum(factor_variance_contributions))
    specific_variance = float(np.sum(specific_instrument_contribution))
    total_variance = max(0.0, factor_variance + specific_variance)
    denominator = total_variance if total_variance > 0 else 1.0
    factor_rows = [
        {"factor": factor, "portfolio_exposure": float(portfolio_exposure[index]), "variance_contribution": float(factor_variance_contributions[index]), "variance_share": float(factor_variance_contributions[index] / denominator)}
        for index, factor in enumerate(factor_names)
    ]
    factor_rows.append({"factor": "specific", "portfolio_exposure": None, "variance_contribution": specific_variance, "variance_share": specific_variance / denominator})
    instrument_covariance_contribution = weights * (matrix @ (annual_covariance @ portfolio_exposure))
    instrument_variance_contribution = instrument_covariance_contribution + specific_instrument_contribution
    instrument_rows = [
        {"instrument_id": instrument_id, "weight": float(weights[index]), "variance_contribution": float(instrument_variance_contribution[index]), "variance_share": float(instrument_variance_contribution[index] / denominator)}
        for index, instrument_id in enumerate(instruments)
    ]
    return pd.DataFrame(factor_rows), pd.DataFrame(instrument_rows).sort_values("variance_share", ascending=False).reset_index(drop=True), {
        "status": "available",
        "annualised_volatility": float(np.sqrt(total_variance)),
        "factor_variance": factor_variance,
        "specific_variance": specific_variance,
        "total_variance": total_variance,
        "factor_share": factor_variance / denominator,
        "specific_share": specific_variance / denominator,
        "component_share_sum": float(sum(row["variance_share"] for row in factor_rows)),
    }


def _fill_absent_categories(exposures: pd.DataFrame, matrix: pd.DataFrame) -> pd.DataFrame:
    """Absent look-through bucket = 0 exposure for instruments whose look-through maps that dimension.

    An instrument without a look-through mapping in a dimension keeps NaN (unknown, never 0).
    """

    if exposures.empty or "source" not in exposures.columns:
        return matrix
    result = matrix.copy()
    mapped = exposures.loc[exposures["exposure"].notna() & exposures["source"].eq("holdings_lookthrough"), ["instrument_id", "factor"]]
    for column in result.columns:
        dimension, separator, _ = str(column).partition(":")
        if not separator:
            continue
        classified = set(mapped.loc[mapped["factor"].astype(str).str.startswith(f"{dimension}:"), "instrument_id"])
        mask = result.index.isin(classified) & result[column].isna()
        result.loc[mask, column] = 0.0
    return result


def _invalid_weight_ids(allocation: pd.DataFrame) -> list[str]:
    """Explicit weights that are missing, non-numeric or non-finite are invalid, never 0."""

    if allocation is None or allocation.empty or "etf_id" not in allocation.columns:
        return []
    column = "current_weight" if "current_weight" in allocation.columns else "target_weight" if "target_weight" in allocation.columns else None
    if column is None:
        return []
    values = pd.to_numeric(allocation[column], errors="coerce")
    return sorted({str(item) for item in allocation.loc[~np.isfinite(values.to_numpy(float)), "etf_id"]})


def _weights(allocation: pd.DataFrame) -> pd.Series:
    if allocation is None or allocation.empty or "etf_id" not in allocation.columns:
        return pd.Series(dtype=float)
    column = "current_weight" if "current_weight" in allocation.columns else "target_weight" if "target_weight" in allocation.columns else None
    if column is None:
        return pd.Series(0.0, index=allocation["etf_id"].astype(str), dtype=float)
    values = pd.to_numeric(allocation[column], errors="coerce").fillna(0.0)
    return pd.Series(values.to_numpy(float), index=allocation["etf_id"].astype(str)).groupby(level=0).sum()


def _simple_beta_baseline(returns: pd.DataFrame) -> list[dict[str, object]]:
    if returns.empty:
        return []
    market = returns.mean(axis=1, skipna=True)
    rows: list[dict[str, object]] = []
    for instrument_id in returns.columns:
        joined = pd.concat([returns[instrument_id], market], axis=1).dropna()
        variance = float(joined.iloc[:, 1].var(ddof=1)) if len(joined) >= 3 else float("nan")  # same dates as the covariance
        beta = float(joined.iloc[:, 0].cov(joined.iloc[:, 1]) / variance) if len(joined) >= 3 and variance > 0 else float("nan")
        rows.append({"instrument_id": str(instrument_id), "beta": beta, "observations": int(len(joined)), "method": "equal_weight_market_beta"})
    return rows


def _stability_report(factor_returns: pd.DataFrame) -> dict[str, object]:
    wide = _factor_return_wide(factor_returns)
    if len(wide) < 6:
        return {"status": "unavailable", "message": "At least six factor-return observations are required for split-sample stability."}
    midpoint = len(wide) // 2
    first, second = wide.iloc[:midpoint], wide.iloc[midpoint:]
    rows = []
    for factor in wide.columns:
        first_mean, second_mean = float(first[factor].mean()), float(second[factor].mean())
        rows.append({"factor": factor, "first_mean": first_mean, "second_mean": second_mean, "sign_agreement": bool(first_mean == 0 or second_mean == 0 or np.sign(first_mean) == np.sign(second_mean))})
    return {"status": "available", "split_index": midpoint, "rows": rows}


def _coverage_report(prices: pd.DataFrame, returns: pd.DataFrame, exposures: pd.DataFrame, holdings: pd.DataFrame | None, allocation: pd.DataFrame | None = None) -> dict[str, object]:
    instrument_count = int(len(set(returns.columns) | set(exposures["instrument_id"].unique())))
    factor_coverage = []
    if not exposures.empty:
        for factor, group in exposures.groupby("factor", sort=True):
            factor_coverage.append({"factor": str(factor), "instrument_count": int(group["exposure"].notna().sum()), "coverage": float(group["exposure"].notna().mean()), "sources": sorted(set(group["source"].astype(str)))})
    return {
        "instrument_count": instrument_count,
        "price_observations": int(len(prices)) if prices is not None else 0,
        "return_observations": int(len(returns)),
        "return_instrument_count": int(len(returns.columns)),
        "factor_coverage": factor_coverage,
        "lookthrough": _lookthrough_coverage(holdings, _positive_weight_ids(allocation)),
    }


def _positive_weight_ids(allocation: pd.DataFrame | None) -> list[str] | None:
    if allocation is None or allocation.empty or "etf_id" not in allocation.columns:
        return None
    weights = _weights(allocation)
    return sorted(str(item) for item in weights[weights > 0].index)


def _lookthrough_coverage(holdings: pd.DataFrame | None, instruments: list[str] | None = None) -> dict[str, object]:
    """Look-through coverage; ``instruments`` (positive-weight holdings) is the denominator when given."""

    if holdings is None or holdings.empty:
        return {"status": "unavailable", "instrument_count": 0, "dimensions": {}}
    mapped = _lookthrough_map(holdings)
    expected = list(instruments) if instruments else sorted(mapped)
    dimensions: dict[str, dict[str, object]] = {}
    for dimension in LOOKTHROUGH_DIMENSIONS:
        coverage_values: list[float] = []
        for instrument in expected:
            total = sum(mapped.get(instrument, {}).get(dimension, {}).values())
            coverage_values.append(min(1.0, float(total)) if total > 0 else 0.0)
        considered = coverage_values if instruments else [value for value in coverage_values if value > 0]
        dimensions[dimension] = {
            "instrument_count": sum(1 for value in coverage_values if value > 0),
            "expected_instrument_count": len(expected),
            "mean_coverage": float(np.mean(considered)) if considered else 0.0,
            "full_coverage": bool(considered and min(considered) >= 0.99),
        }
    return {"status": "available" if mapped else "unavailable", "instrument_count": len(mapped), "dimensions": dimensions}


def _warnings(coverage: dict[str, object], excluded: dict[str, str], specific: pd.DataFrame, public_validation: dict[str, object], covariance: dict[str, object]) -> list[str]:
    warnings: list[str] = []
    if int(coverage.get("return_observations", 0)) < 60:
        warnings.append("short_return_history")
    if excluded:
        warnings.append("some_factors_excluded_for_coverage_or_rank")
    if specific.empty or (pd.to_numeric(specific.get("sample_count", pd.Series(dtype=float)), errors="coerce") < 20).any():
        warnings.append("specific_risk_sample_sufficiency")
    if public_validation.get("status") != "available":
        warnings.append("public_factor_validation_unavailable")
    if covariance.get("regularised"):
        warnings.append("factor_covariance_regularised")
    lookthrough = coverage.get("lookthrough", {})
    if lookthrough.get("status") != "available":
        warnings.append("etf_lookthrough_unavailable")
    return warnings


def _unavailable_report(exposures: pd.DataFrame, coverage: dict[str, object], factor_returns: pd.DataFrame, contributions: pd.DataFrame, specific: pd.DataFrame, message: str, *, reason_code: str = "factor_risk_inputs_unavailable") -> dict[str, object]:
    return {
        "status": "unavailable",
        "message": message,
        "reason_code": reason_code,
        "model_version": FACTOR_MODEL_VERSION,
        "execution_allowed": False,
        "factor_exposures": exposures,
        "exposure_matrix": pd.DataFrame(),
        "factor_returns": factor_returns,
        "factor_covariance": pd.DataFrame(),
        "specific_risk": specific,
        "portfolio_contributions": contributions,
        "instrument_contributions": pd.DataFrame(),
        "portfolio": {"annualised_volatility": None, "component_share_sum": None},
        "coverage": coverage,
        "diagnostics": {"model_version": FACTOR_MODEL_VERSION, "reason_code": reason_code, "warnings": [message]},
        "warnings": [message],
    }


def _factor_return_wide(factor_returns: pd.DataFrame) -> pd.DataFrame:
    if factor_returns is None or factor_returns.empty or not {"date", "factor", "factor_return"}.issubset(factor_returns.columns):
        return pd.DataFrame()
    return factor_returns.pivot_table(index="date", columns="factor", values="factor_return", aggfunc="last").sort_index()


def _public_factor_wide(public_factors: pd.DataFrame) -> pd.DataFrame:
    frame = public_factors.copy()
    if "date" not in frame.columns:
        return pd.DataFrame()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.date
    if "factor" in frame.columns and "factor_return" in frame.columns:
        return frame.pivot_table(index="date", columns="factor", values="factor_return", aggfunc="last").sort_index()
    return frame.set_index("date").apply(pd.to_numeric, errors="coerce").sort_index()


def _safe_corr(left: pd.Series, right: pd.Series) -> float | None:
    value = left.corr(right)
    return None if pd.isna(value) else float(value)


def _condition_number(matrix: np.ndarray) -> float | None:
    try:
        value = float(np.linalg.cond(matrix))
    except np.linalg.LinAlgError:
        return None
    return value if np.isfinite(value) else None


__all__ = [
    "ANNUALISATION_FACTOR",
    "EXPOSURE_BASIS",
    "FACTOR_MODEL_VERSION",
    "LOOKTHROUGH_DIMENSIONS",
    "NUMERIC_FACTORS",
    "PIT_EXPOSURE_BASIS",
    "build_factor_exposures",
    "build_factor_risk_report",
    "validate_public_factor_series",
]
