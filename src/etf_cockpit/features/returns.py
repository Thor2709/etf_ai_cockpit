from __future__ import annotations

import math

import numpy as np
import pandas as pd


def _positive_finite_prices(prices: pd.Series) -> pd.Series:
    """Coerce prices to float, masking booleans, non-finite and non-positive values as NaN."""

    if pd.api.types.is_bool_dtype(prices.dtype):
        return pd.Series(np.nan, index=prices.index, dtype=float, name=prices.name)
    if prices.dtype == object:
        cleaned = prices.map(lambda item: np.nan if isinstance(item, (bool, np.bool_)) else item)
        numeric = pd.to_numeric(cleaned, errors="coerce").astype(float)
    else:
        numeric = pd.to_numeric(prices, errors="coerce").astype(float)
    arr = numeric.to_numpy(dtype=float)
    valid = np.isfinite(arr) & (arr > 0.0)
    return numeric.where(valid)


def _safe_log_ratio(current: pd.Series, previous: pd.Series) -> pd.Series:
    """Bit-exact ``log(current / previous)`` on normal positive prices, with overflow-safe fallback."""

    valid_pair = current.notna() & previous.notna()
    with np.errstate(divide="ignore", invalid="ignore", over="ignore", under="ignore"):
        ratio = current / previous
        direct = np.log(ratio)
        fallback = np.log(current) - np.log(previous)
    use_direct = valid_pair & np.isfinite(ratio) & (ratio > 0.0)
    return direct.where(use_direct, fallback).where(valid_pair)


def log_price_ratio(current: float, previous: float) -> float:
    """log(current / previous) for two positive finite prices; the log difference when the ratio leaves the float range."""

    ratio = current / previous
    return math.log(ratio) if math.isfinite(ratio) and ratio > 0.0 else math.log(current) - math.log(previous)


def daily_log_returns(prices: pd.Series) -> pd.Series:
    clean = _positive_finite_prices(prices)
    return _safe_log_ratio(clean, clean.shift(1))


def horizon_log_returns(prices: pd.Series, horizon: int) -> pd.Series:
    if isinstance(horizon, (bool, np.bool_)) or not isinstance(horizon, (int, np.integer)) or int(horizon) <= 0:
        raise ValueError("horizon must be a positive integer")
    step = int(horizon)
    clean = _positive_finite_prices(prices)
    return _safe_log_ratio(clean, clean.shift(step))


def excess_return(asset_returns: pd.Series, benchmark_returns: pd.Series) -> pd.Series:
    if asset_returns.index.has_duplicates or benchmark_returns.index.has_duplicates:
        raise ValueError("asset_returns and benchmark_returns must have unique index labels")
    asset = pd.to_numeric(asset_returns, errors="coerce").astype(float).replace([np.inf, -np.inf], np.nan)
    bench = pd.to_numeric(benchmark_returns, errors="coerce").astype(float).replace([np.inf, -np.inf], np.nan)
    aligned = pd.concat([asset, bench], axis=1, join="inner").dropna()
    result = pd.Series(np.nan, index=asset_returns.index, dtype=float, name=asset_returns.name)
    if not aligned.empty:
        result.loc[aligned.index] = aligned.iloc[:, 0] - aligned.iloc[:, 1]
    return result
