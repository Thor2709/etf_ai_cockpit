"""Stage D2 Hypothesis property-based & Python/Rust FFI differential suite."""

from __future__ import annotations

import math

import etf_kernels
from hypothesis import given, settings, strategies as st
import numpy as np
import pandas as pd
import pytest

from etf_cockpit.portfolio.costs import fill_feasibility
from etf_cockpit.portfolio.expected_returns import (
    BlackLittermanView,
    black_litterman_posterior,
    equilibrium_returns,
)


# --- 1. Black-Litterman permutation invariance & precision-form oracle -------


@settings(max_examples=120, deadline=None)
@given(
    n=st.integers(min_value=2, max_value=12),
    seed=st.integers(min_value=0, max_value=100_000),
)
def test_property_black_litterman_permutation_and_precision_oracle(n: int, seed: int) -> None:
    rng = np.random.default_rng(seed)
    A = rng.normal(0.0, 0.15, size=(n, n))
    sigma_np = A @ A.T / n + np.eye(n) * 0.02
    ids = [f"AST{i:02d}" for i in range(n)]
    cov = pd.DataFrame(sigma_np, index=ids, columns=ids)
    raw_w = rng.uniform(0.05, 1.0, size=n)
    w = pd.Series(raw_w / raw_w.sum(), index=ids)
    delta = float(rng.uniform(0.5, 5.0))
    tau = float(rng.uniform(0.01, 0.25))

    # Permute rows, columns, and weights independently.
    p_rows = list(rng.permutation(ids))
    p_cols = list(rng.permutation(ids))
    p_w = list(rng.permutation(ids))

    eq_base = equilibrium_returns(cov, w, risk_aversion=delta)
    eq_perm = equilibrium_returns(cov.loc[p_rows, p_cols], w.loc[p_w], risk_aversion=delta)
    np.testing.assert_allclose(eq_perm.loc[ids].to_numpy(), eq_base.loc[ids].to_numpy(), rtol=1e-11, atol=1e-12)

    # Independent precision-form BL posterior oracle with 1 relative view (AST00 - AST01 = q).
    q_val = float(rng.uniform(-0.05, 0.05))
    omega_val = float(rng.uniform(0.001, 0.05))
    views = [BlackLittermanView(weights={"AST00": 1.0, "AST01": -1.0}, expected_return=q_val, variance=omega_val)]
    post = black_litterman_posterior(eq_perm.loc[p_w], cov.loc[p_rows, p_cols], views=views, tau=tau)

    # Analytical precision form: mu_BL = ((tau Sigma)^-1 + P^T Omega^-1 P)^-1 ((tau Sigma)^-1 pi + P^T Omega^-1 Q)
    pi = delta * (sigma_np @ w.to_numpy())
    P = np.zeros((1, n))
    P[0, 0], P[0, 1] = 1.0, -1.0
    tau_sig_inv = np.linalg.inv(tau * sigma_np)
    lhs = tau_sig_inv + (P.T @ P) / omega_val
    rhs = tau_sig_inv @ pi + (P.T.ravel() * (q_val / omega_val))
    oracle = np.linalg.solve(lhs, rhs)
    np.testing.assert_allclose(post.loc[ids].to_numpy(), oracle, rtol=1e-9, atol=1e-11)


# --- 2. Fill feasibility conservation across randomized parameters -----------


@settings(max_examples=250, deadline=None)
@given(
    order_eur=st.floats(min_value=1.0, max_value=1e7, allow_nan=False, allow_infinity=False),
    adv_eur=st.floats(min_value=100.0, max_value=1e9, allow_nan=False, allow_infinity=False),
    day_vol=st.floats(min_value=0.0, max_value=1e6, allow_nan=False, allow_infinity=False),
    price=st.floats(min_value=1.0, max_value=1e4, allow_nan=False, allow_infinity=False),
    part=st.floats(min_value=0.001, max_value=0.25, allow_nan=False, allow_infinity=False),
)
def test_property_fill_feasibility_conservation_and_days_lower_bound(
    order_eur: float, adv_eur: float, day_vol: float, price: float, part: float
) -> None:
    res = fill_feasibility(
        order_eur,
        day_volume_shares=day_vol,
        price_eur=price,
        adv_eur=adv_eur,
        participation_rate=part,
    )
    # Conservation: fillable + unfilled == order_eur.
    assert res.fillable_eur >= 0.0 and res.unfilled_eur >= 0.0
    assert res.fillable_eur + res.unfilled_eur == pytest.approx(order_eur, rel=1e-9, abs=1e-6)
    if res.status == "full":
        assert res.unfilled_eur == pytest.approx(0.0, abs=1e-6)
        assert res.days_to_fill == 1.0
    elif res.status == "partial":
        assert res.fillable_eur > 0.0 and res.unfilled_eur > 0.0
        assert res.days_to_fill is not None and res.days_to_fill >= 2.0
        expected = 1.0 + math.ceil(res.unfilled_eur / (adv_eur * part))
        assert res.days_to_fill == pytest.approx(expected)


# --- 3. Rust etf_kernels differential & adversarial boundary checks ----------


@settings(max_examples=100, deadline=None)
@given(
    seed=st.integers(min_value=0, max_value=50_000),
    n=st.integers(min_value=12, max_value=100),
)
def test_property_rust_kernels_match_python_and_reject_nonfinite_prices(seed: int, n: int) -> None:
    rng = np.random.default_rng(seed)
    px = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, n)))
    px[1] = np.nan
    px[3] = np.inf
    px[5] = -np.inf
    px[7] = 0.0
    px[9] = -5.0

    # trailing_price_ratios: single kept instrument with adversarial prices (NaN, +-inf, 0, negative).
    days = np.arange(n, dtype=np.int64)
    ids = np.zeros(n, dtype=np.int64)
    known = days.copy()
    keep = np.array([True], dtype=bool)
    pos, ratios = etf_kernels.trailing_price_ratios(days, days, ids, known, px, keep, int(n), int(n), n, 0)
    # Every emitted ratio must come from strictly finite positive consecutive closes!
    for idx_row in range(len(pos)):
        r_idx = int(pos[idx_row])
        val = float(ratios[idx_row, 0])
        assert math.isfinite(val) and val > 0.0
        assert math.isfinite(px[r_idx]) and px[r_idx] > 0.0
        assert math.isfinite(px[r_idx - 1]) and px[r_idx - 1] > 0.0
        assert val == pytest.approx(px[r_idx] / px[r_idx - 1], rel=1e-12)

    # nancorr: thread counts 1, 2, 4 must be bit-identical and bounded in [-1, 1] or NaN.
    mat = rng.normal(0.0, 0.02, size=(n, 5))
    mat[0, 0] = np.nan
    mat[1, 2] = np.inf
    c1 = etf_kernels.nancorr(mat, 3, 1)
    c2 = etf_kernels.nancorr(mat, 3, 2)
    c4 = etf_kernels.nancorr(mat, 3, 4)
    np.testing.assert_array_equal(c1, c2)
    np.testing.assert_array_equal(c1, c4)
    finite_vals = c1[np.isfinite(c1)]
    assert np.all((finite_vals >= -1.0 - 1e-12) & (finite_vals <= 1.0 + 1e-12))


def test_rust_csv_rows_unicode_signed_zero_and_nonfinite_parity() -> None:
    floats = np.array([0.0, -0.0, 1.25, 1e-5, 1e16, float("nan"), float("inf"), float("-inf")], dtype=np.float64)
    ints = np.array([0, -1, 42, 999_999, -42, 1, 2, 3], dtype=np.int64)
    labels = ["EUR", "Zürich", "Øslo", "東京"]
    codes = np.array([0, 1, 2, 3, 0, 1, 2, 3], dtype=np.int64)
    raw = etf_kernels.csv_rows([("f", floats), ("i", ints), ("c", codes, labels)], "\n")
    expected_lines = [
        f"{repr(float(f))},{int(i)},{labels[int(c)]}"
        for f, i, c in zip(floats, ints, codes)
    ]
    assert raw.decode("utf-8") == "\n".join(expected_lines) + "\n"


def test_rust_pit_and_as_traded_bounds_validation() -> None:
    with pytest.raises(ValueError):
        etf_kernels.rolling_mean(np.array([1.0, 2.0]), np.array([0, 5], dtype=np.int64), 2)
    with pytest.raises(ValueError):
        etf_kernels.rolling_median(np.array([1.0, 2.0]), np.array([0, 2], dtype=np.int64), 2, 5)
    with pytest.raises(ValueError):
        etf_kernels.ewm_mean(np.array([1.0, 2.0]), np.array([0, 2], dtype=np.int64), 0.0)
    with pytest.raises(ValueError):
        etf_kernels.pit_cost_lookup(
            np.array([1, 2], dtype=np.int64),
            np.array([10.0], dtype=np.float64),
            np.array([0, 2], dtype=np.int64),
            np.array([0], dtype=np.int64),
            np.array([2], dtype=np.int64),
        )
    with pytest.raises(ValueError):
        etf_kernels.as_traded_month_end_series(
            np.array([10.0, 11.0]),
            np.array([0.0, 0.0]),
            np.array([True, True]),
            np.array([1, 2], dtype=np.int64),
            np.array([1], dtype=np.int64),
            np.array([2], dtype=np.int64),
            np.array([3], dtype=np.int64),
        )
