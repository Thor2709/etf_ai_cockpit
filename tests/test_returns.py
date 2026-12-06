from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.features.drawdown import drawdown, rolling_max_drawdown
from etf_cockpit.features.momentum import momentum
from etf_cockpit.features.returns import daily_log_returns, excess_return, horizon_log_returns
from etf_cockpit.features.volatility import realised_volatility


def test_log_returns_use_adjusted_close_series() -> None:
    adjusted = pd.Series([100.0, 105.0, 110.25])
    returns = daily_log_returns(adjusted)
    assert math.isclose(returns.iloc[1], math.log(1.05), rel_tol=1e-12)
    assert math.isclose(returns.iloc[2], math.log(1.05), rel_tol=1e-12)


def test_momentum_and_horizon_return_match() -> None:
    prices = pd.Series([100.0, 101.0, 103.0, 106.0])
    assert math.isclose(momentum(prices, 3).iloc[-1], horizon_log_returns(prices, 3).iloc[-1])


def test_volatility_and_drawdown_outputs() -> None:
    prices = pd.Series([100, 110, 105, 120, 90, 95], dtype=float)
    returns = daily_log_returns(prices)
    assert realised_volatility(returns, 3).dropna().iloc[-1] > 0
    assert drawdown(prices).iloc[-2] == -0.25
    assert rolling_max_drawdown(prices, 3).dropna().iloc[-1] <= -0.25


def test_f05_nonpositive_and_extreme_prices_log_returns() -> None:
    neg = daily_log_returns(pd.Series([-100.0, -90.0]))
    assert not np.isfinite(neg.iloc[-1])

    zero_path = daily_log_returns(pd.Series([100.0, 0.0, 100.0]))
    assert zero_path.isna().all()

    extreme = daily_log_returns(pd.Series([1e-300, 1e300]))
    expected = math.log(1e300) - math.log(1e-300)
    assert extreme.iloc[1] == pytest.approx(expected, rel=1e-12)


def test_f06_nonpositive_or_bool_horizon_rejected() -> None:
    s = pd.Series([100.0, 110.0, 120.0])
    for bad in (-1, 0, True, False, 1.5):
        with pytest.raises(ValueError):
            horizon_log_returns(s, bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        momentum(s, True, skip=False)  # type: ignore[arg-type]


def test_f07_excess_return_rejects_duplicate_indices_deterministically() -> None:
    idx = pd.DatetimeIndex(["2025-01-02", "2025-01-03"])
    dup = pd.DatetimeIndex(["2025-01-02", "2025-01-02", "2025-01-03"])
    asset = pd.Series([0.01, 0.02], index=idx)
    bench_dup = pd.Series([0.005, 0.006, 0.01], index=dup)
    with pytest.raises(ValueError, match="duplicate|unique"):
        excess_return(asset, bench_dup)
    with pytest.raises(ValueError, match="duplicate|unique"):
        excess_return(bench_dup, asset)

    # Positive control: unique indices align cleanly.
    bench = pd.Series([0.005, 0.01], index=idx)
    out = excess_return(asset, bench)
    np.testing.assert_allclose(out.to_numpy(), [0.005, 0.01], rtol=1e-12, atol=1e-12)
