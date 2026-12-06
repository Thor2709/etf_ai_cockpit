from __future__ import annotations

import math

import numpy as np
import pandas as pd

from etf_cockpit.data.duckdb_store import load_holdings


def current_holdings() -> pd.DataFrame:
    return load_holdings()


def portfolio_value_with_coverage(holdings: pd.DataFrame | None) -> dict[str, object]:
    """Sum EUR market values without treating a missing value as zero.

    ``status`` is ``available`` only when every holding has a finite value;
    otherwise ``value`` is ``None`` and ``partial_value`` carries the sum of the
    priced holdings next to the ``missing_count`` that makes it incomplete.
    """
    if holdings is None or "market_value_eur" not in holdings.columns:
        return {"status": "unavailable", "value": None, "partial_value": None, "priced_count": 0, "missing_count": 0,
                "reason": "market_value_eur is unavailable."}
    raw_col = holdings["market_value_eur"]
    if pd.api.types.is_bool_dtype(raw_col.dtype):
        values = pd.Series(np.nan, index=raw_col.index, dtype=float)
    elif raw_col.dtype == object:
        cleaned = raw_col.map(lambda v: np.nan if isinstance(v, (bool, np.bool_)) else v)
        values = pd.to_numeric(cleaned, errors="coerce")
    else:
        values = pd.to_numeric(raw_col, errors="coerce")
    if values.empty:  # an empty, correctly shaped frame is explicit evidence of no positions
        return {"status": "available", "value": 0.0, "partial_value": 0.0, "priced_count": 0, "missing_count": 0, "reason": None}
    arr = values.to_numpy(dtype=float)
    finite = np.isfinite(arr)
    priced = int(finite.sum())
    missing = int(len(arr) - priced)
    if priced == 0:
        return {"status": "unavailable", "value": None, "partial_value": None, "priced_count": 0, "missing_count": missing,
                "reason": "No holding has a finite market value."}
    try:
        partial_value = float(math.fsum(arr[finite].tolist()))
    except OverflowError:
        return {"status": "unavailable", "value": None, "partial_value": None, "priced_count": priced, "missing_count": missing,
                "reason": "Portfolio market value sum overflows finite IEEE-754 bounds."}
    if not math.isfinite(partial_value):
        return {"status": "unavailable", "value": None, "partial_value": None, "priced_count": priced, "missing_count": missing,
                "reason": "Portfolio market value sum overflows finite IEEE-754 bounds."}
    if missing == 0:
        return {"status": "available", "value": partial_value, "partial_value": partial_value, "priced_count": priced,
                "missing_count": 0, "reason": None}
    return {"status": "partial", "value": None, "partial_value": partial_value, "priced_count": priced,
            "missing_count": missing, "reason": f"{missing} holding(s) have a missing or invalid market value."}


def portfolio_value(holdings: pd.DataFrame) -> float | None:
    """Total EUR value, or ``None`` when any component value is missing."""
    value = portfolio_value_with_coverage(holdings)["value"]
    return float(value) if isinstance(value, float) else None
