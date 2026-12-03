from __future__ import annotations

import etf_kernels
import numpy as np
import pandas as pd


def traded_turnover(price: pd.Series, volume: pd.Series) -> pd.Series:
    """Monetary turnover (quote-currency price x volume) per observation.

    ``price`` must be the unadjusted traded close paired with the volume as quoted: a share
    split rescales both and leaves turnover unchanged. Missing, non-finite, negative or
    non-positive price and negative or non-finite volume are unavailable (NaN), never
    clipped or zero-filled. Zero volume with a valid price is a real no-trade day (0).
    """

    px_raw = price.map(lambda v: np.nan if isinstance(v, (bool, np.bool_)) else v) if price.dtype == object else price
    vol_raw = volume.map(lambda v: np.nan if isinstance(v, (bool, np.bool_)) else v) if volume.dtype == object else volume
    px = pd.Series(np.nan, index=price.index, dtype=float) if pd.api.types.is_bool_dtype(price.dtype) else pd.to_numeric(px_raw, errors="coerce").astype(float)
    vol = pd.Series(np.nan, index=volume.index, dtype=float) if pd.api.types.is_bool_dtype(volume.dtype) else pd.to_numeric(vol_raw, errors="coerce").astype(float)
    with np.errstate(over="ignore", invalid="ignore"):
        product = px * vol
    valid = np.isfinite(px) & np.isfinite(vol) & (px > 0) & (vol >= 0) & np.isfinite(product)
    return product.where(valid)


def liquidity_score(
    volume: pd.Series,
    window: int = 60,
    *,
    price: pd.Series | None = None,
    offsets: np.ndarray | None = None,
) -> pd.Series:
    """Liquidity z-score of log money turnover against its rolling median, clipped to [-1, 1].

    Share volume alone is not economically comparable across a split, so without a traded
    ``price`` the score is unavailable (all NaN) rather than a share-volume score. Invalid
    observations are unavailable and excluded from the rolling median (computed by the compiled kernel).
    ``offsets`` splits a frame sorted by (id, date) into instrument groups ``[offsets[g], offsets[g + 1])``.
    """

    if price is None:
        return pd.Series(float("nan"), index=volume.index, dtype=float)
    turnover = traded_turnover(price, volume)
    values = np.ascontiguousarray(turnover.to_numpy(dtype=float))
    bounds = np.array([0, len(values)], dtype=np.int64) if offsets is None else offsets
    rolling = pd.Series(etf_kernels.rolling_median(values, bounds, window, 20), index=turnover.index, name=turnover.name)
    z = np.log1p(turnover) - np.log1p(rolling)
    return z.clip(-3, 3) / 3
