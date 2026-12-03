"""Independent regression suite for audit findings F01-F14 (2026-12-03).

Every expected value comes from an independent mathematical derivation or
separate reference implementation, never from the code under test.
"""

from __future__ import annotations

import json
import math
from datetime import date

import numpy as np
import pandas as pd
import pytest

import etf_kernels
from etf_cockpit.analysis.decision.rank_validation import price_momentum_risk_evidence
from etf_cockpit.analysis.stock_labels import country_label, sector_label
from etf_cockpit.backtest.metrics import max_drawdown, performance_metrics
from etf_cockpit.core.config import load_config
from etf_cockpit.core.types import DataQualityReport
from etf_cockpit.features.liquidity import traded_turnover
from etf_cockpit.features.momentum import momentum
from etf_cockpit.features.returns import daily_log_returns, excess_return, horizon_log_returns
from etf_cockpit.portfolio.costs import average_daily_value_eur, fill_feasibility
from etf_cockpit.portfolio.expected_returns import (
    BlackLittermanView,
    black_litterman_posterior,
    equilibrium_returns,
)
from etf_cockpit.portfolio.holdings import portfolio_value, portfolio_value_with_coverage
from etf_cockpit.portfolio.risk import projected_weight_allowed
from etf_cockpit.signals.gates import evaluate_risk_gates


# --- F01: Terminal loss / ruin handling --------------------------------------


def test_f01_terminal_zero_equity_reports_total_loss_not_positive_cagr() -> None:
    report = performance_metrics(pd.Series([100.0, 110.0, 120.0, 0.0]))
    assert report["max_drawdown"] == -1.0
    assert report["cagr"] == -1.0
    assert report["total_return"] == -1.0
    assert report["calmar"] == -1.0
    assert report["sharpe"] is None
    assert report["sortino"] is None
    assert report["volatility"] is None
    assert report["performance_status"] == "insolvent_terminal_loss"
    # Must serialize as strict JSON with no NaN/Inf.
    json.dumps(report, allow_nan=False, default=str)


def test_f01_short_terminal_zero_and_negative_nav_report_total_loss() -> None:
    short_ruin = performance_metrics(pd.Series([100.0, 110.0, 0.0]))
    assert short_ruin["max_drawdown"] == -1.0
    assert short_ruin["cagr"] == -1.0
    assert short_ruin["calmar"] == -1.0
    assert short_ruin["sharpe"] is None

    repeated_zero = performance_metrics(
        pd.Series([100.0, 80.0, 0.0, 0.0], index=pd.bdate_range("2025-01-01", periods=4))
    )
    assert repeated_zero["max_drawdown"] == -1.0
    assert repeated_zero["cagr"] == -1.0
    assert repeated_zero["calmar"] == -1.0
    assert repeated_zero["sharpe"] is None

    negative_nav = performance_metrics(pd.Series([100.0, 50.0, -10.0]))
    assert negative_nav["max_drawdown"] == -1.0
    assert negative_nav["cagr"] == -1.0
    assert negative_nav["calmar"] == -1.0
    assert negative_nav["performance_status"] == "insolvent_terminal_loss"


def test_f01_intermediate_ruin_without_external_flows_cannot_fabricate_flattering_ratios() -> None:
    report = performance_metrics(pd.Series([100.0, 110.0, 0.0, 130.0, 140.0]))
    assert report["max_drawdown"] == -1.0
    assert report["performance_status"] == "insolvent_intermediate_ruin"
    assert report["sharpe"] is None
    assert report["cagr"] == -1.0
    assert report["calmar"] == -1.0


def test_f01_positive_control_ordinary_daily_equity_preserved() -> None:
    index = pd.bdate_range("2025-01-02", periods=6)
    returns = np.array([0.01, -0.005, 0.02, -0.01, 0.015])
    equity = pd.Series(100.0 * np.exp(np.r_[0.0, np.cumsum(returns)]), index=index)
    report = performance_metrics(equity)
    expected_vol = float(returns.std(ddof=1) * math.sqrt(252))
    expected_sharpe = float((returns.mean() * 252) / expected_vol)
    assert report["volatility"] == pytest.approx(expected_vol, rel=1e-12)
    assert report["sharpe"] == pytest.approx(expected_sharpe, rel=1e-12)
    assert report["performance_status"] == "available"


# --- F02: Non-daily annualisation & benchmark alignment ----------------------


@pytest.mark.parametrize(("freq", "periods_per_year"), [("W", 52), ("ME", 12), ("QE", 4)])
def test_f02_non_daily_equity_uses_matching_period_annualisation(freq: str, periods_per_year: int) -> None:
    returns = np.array([0.01, -0.02, 0.03, -0.01, 0.04, 0.01, -0.02, 0.03, 0.01, -0.01])
    bench_returns = np.array([0.005, -0.01, 0.02, -0.005, 0.02, 0.005, -0.01, 0.015, 0.005, -0.005])
    index = pd.date_range("2023-01-01", periods=len(returns) + 1, freq=freq)
    equity = pd.Series(100.0 * np.exp(np.r_[0.0, np.cumsum(returns)]), index=index)
    benchmark = pd.Series(100.0 * np.exp(np.r_[0.0, np.cumsum(bench_returns)]), index=index)

    report = performance_metrics(equity, benchmark=benchmark)

    expected_vol = float(returns.std(ddof=1) * math.sqrt(periods_per_year))
    expected_sharpe = float((returns.mean() * periods_per_year) / expected_vol)
    expected_downside = float(math.sqrt(np.mean(np.minimum(returns, 0.0) ** 2)) * math.sqrt(periods_per_year))
    expected_sortino = float((returns.mean() * periods_per_year) / expected_downside)
    active = returns - bench_returns
    expected_te = float(active.std(ddof=1) * math.sqrt(periods_per_year))
    expected_ir = float((active.mean() * periods_per_year) / expected_te)

    assert report["periods_per_year"] == pytest.approx(float(periods_per_year), rel=1e-12)
    assert report["volatility"] == pytest.approx(expected_vol, rel=1e-9)
    assert report["sharpe"] == pytest.approx(expected_sharpe, rel=1e-9)
    assert report["sortino"] == pytest.approx(expected_sortino, rel=1e-9)
    assert report["information_ratio"] == pytest.approx(expected_ir, rel=1e-9)


def test_f02_wildly_irregular_dates_do_not_fabricate_252_annualisation() -> None:
    dates = pd.DatetimeIndex(["2023-01-01", "2023-01-10", "2023-06-15", "2023-06-22", "2025-03-01"])
    equity = pd.Series([100.0, 102.0, 110.0, 108.0, 125.0], index=dates)
    report = performance_metrics(equity)
    assert report["periods_per_year"] is None
    assert report["volatility"] is None
    assert report["sharpe"] is None


# --- F03 & F04: Black-Litterman axis alignment and input validation ----------


def test_f03_equilibrium_returns_invariant_to_axis_and_weight_permutations() -> None:
    cov = pd.DataFrame([[0.04, 0.01], [0.01, 0.09]], index=["A", "B"], columns=["A", "B"])
    weights = pd.Series([0.8, 0.2], index=["A", "B"])
    # Hand calculation: 2.5 * [0.04*0.8 + 0.01*0.2, 0.01*0.8 + 0.09*0.2] = [0.085, 0.065]
    expected = pd.Series({"A": 0.085, "B": 0.065})
    for cov_perm in (cov, cov[["B", "A"]], cov.loc[["B", "A"], ["A", "B"]], cov.loc[["B", "A"], ["B", "A"]]):
        for w_perm in (weights, weights.loc[["B", "A"]]):
            actual = equilibrium_returns(cov_perm, w_perm, risk_aversion=2.5)
            np.testing.assert_allclose(actual.reindex(["A", "B"]), expected.reindex(["A", "B"]), rtol=1e-12, atol=1e-12)


def test_f03_equilibrium_returns_random_permutations_up_to_50_assets() -> None:
    rng = np.random.default_rng(20261203)
    for n in (2, 5, 20, 50):
        raw = rng.normal(size=(n, n))
        mat = (raw @ raw.T + np.eye(n)) * 0.01
        ids = [f"A{i}" for i in range(n)]
        w = rng.dirichlet(np.ones(n))
        delta = 2.5
        oracle = pd.Series(delta * (mat @ w), index=ids)
        row_perm = rng.permutation(ids).tolist()
        col_perm = rng.permutation(ids).tolist()
        w_perm = rng.permutation(ids).tolist()
        cov_df = pd.DataFrame(mat, index=ids, columns=ids).loc[row_perm, col_perm]
        w_s = pd.Series(w, index=ids).loc[w_perm]
        actual = equilibrium_returns(cov_df, w_s, risk_aversion=delta)
        np.testing.assert_allclose(actual.reindex(ids), oracle, rtol=1e-12, atol=1e-12)


def test_f03_f04_equilibrium_and_posterior_reject_invalid_inputs() -> None:
    cov = pd.DataFrame([[0.04, 0.01], [0.01, 0.09]], index=["A", "B"], columns=["A", "B"])
    w = pd.Series([0.8, 0.2], index=["A", "B"])
    prior = pd.Series([0.085, 0.065], index=["A", "B"])

    # Wrong column labels
    with pytest.raises(ValueError):
        equilibrium_returns(pd.DataFrame([[0.04, 0.01], [0.01, 0.09]], index=["A", "B"], columns=["C", "D"]), w)
    # Duplicate labels
    with pytest.raises(ValueError):
        equilibrium_returns(pd.DataFrame([[0.04, 0.01], [0.01, 0.09]], index=["A", "A"], columns=["A", "A"]), pd.Series([0.5, 0.5], index=["A", "A"]))
    # Asymmetric covariance
    with pytest.raises(ValueError):
        equilibrium_returns(pd.DataFrame([[0.04, 0.05], [0.01, 0.09]], index=["A", "B"], columns=["A", "B"]), w)
    # Indefinite covariance (eigenvalue < 0)
    with pytest.raises(ValueError):
        equilibrium_returns(pd.DataFrame([[0.04, 0.10], [0.10, 0.04]], index=["A", "B"], columns=["A", "B"]), w)
    # Weight sum != 1 (200%) and negative weights
    with pytest.raises(ValueError):
        equilibrium_returns(cov, pd.Series([1.0, 1.0], index=["A", "B"]))
    with pytest.raises(ValueError):
        equilibrium_returns(cov, pd.Series([1.2, -0.2], index=["A", "B"]))
    # Boolean risk_aversion / weights
    with pytest.raises(ValueError):
        equilibrium_returns(cov, w, risk_aversion=True)  # type: ignore[arg-type]

    # Posterior with NO views must still validate prior, covariance, and tau!
    with pytest.raises(ValueError):
        black_litterman_posterior(pd.Series([float("nan"), 0.05], index=["A", "B"]), cov, None)
    with pytest.raises(ValueError):
        black_litterman_posterior(prior, cov, None, tau=-0.05)
    with pytest.raises(ValueError):
        black_litterman_posterior(prior, pd.DataFrame([[0.04, 0.10], [0.10, 0.04]], index=["A", "B"], columns=["A", "B"]), [])
    with pytest.raises(ValueError):
        black_litterman_posterior(prior, cov, [BlackLittermanView({"A": 0.0, "B": 0.0}, 0.05, 0.01)])
    with pytest.raises(ValueError):
        black_litterman_posterior(prior, cov, [BlackLittermanView({"A": True}, 0.05, 0.01)])  # type: ignore[dict-item]


# --- F05, F06, F07: Price returns, negative horizon, duplicate benchmark -----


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


# --- F08 & F09: Risk concentration and signal gate fail-closed ---------------


@pytest.mark.parametrize("bad_weight", [-0.1, float("nan"), float("-inf"), float("inf"), True, False, 1.5])
def test_f08_projected_weight_allowed_fails_closed_on_invalid_weights(bad_weight: object) -> None:
    config = load_config()
    etf_id = config.universe.etfs[0].id
    ok, reason = projected_weight_allowed(config, etf_id, bad_weight)  # type: ignore[arg-type]
    assert ok is False
    assert reason is not None


def test_f09_signal_gates_reject_nan_disagreement_bool_edge_and_positive_drawdown() -> None:
    config = load_config()
    report = DataQualityReport(as_of_date=date(2026, 6, 26), issues=[])
    base = {
        "etf_id": "WORLD_CORE",
        "trend_200": 1.0,
        "drawdown_60d_max": -0.05,
        "expected_edge_60d": 0.05,
        "cost_bps": 10.0,
        "current_weight": 0.05,
    }

    # NaN / -inf / negative / bool model disagreement must fail closed.
    for bad_dis in (float("nan"), float("-inf"), -0.1, True):
        blocked, _ = evaluate_risk_gates(
            config, pd.Series(base), report, candidate_action="buy", projected_weight=0.10, cash_weight=0.20,
            model_disagreement=bad_dis,  # type: ignore[arg-type]
        )
        assert any("model_disagreement" in code for code in blocked), f"escaped for {bad_dis!r}: {blocked}"

    # Boolean expected_edge must not coerce True -> 1.0.
    blocked_bool, _ = evaluate_risk_gates(
        config, pd.Series({**base, "expected_edge_60d": True}), report,
        candidate_action="buy", projected_weight=0.10, cash_weight=0.20,
    )
    assert "edge_inputs_unavailable" in blocked_bool

    # Positive drawdown violates signed drawdown domain [-1, 0].
    blocked_dd, _ = evaluate_risk_gates(
        config, pd.Series({**base, "drawdown_60d_max": 0.10}), report,
        candidate_action="buy", projected_weight=0.10, cash_weight=0.20,
    )
    assert any("drawdown" in code for code in blocked_dd)


# --- F10: Country & sector canonicalisation ----------------------------------


def test_f10_country_and_sector_canonicalisation_handles_us_aliases_and_nan() -> None:
    assert {country_label(v) for v in ("us", "US", "USA", "U.S.", "U.S.A.", "United States", "United States of America", "  united   states ")} == {"United States"}
    assert {country_label(v) for v in ("uk", "UK", "GB", "Great Britain", "United Kingdom")} == {"United Kingdom"}
    for missing in (None, float("nan"), np.nan, pd.NA, "", "   ", "Unknown", "N/A", "unclassified"):
        assert country_label(missing) == ""  # type: ignore[arg-type]
        assert sector_label(missing) == ""  # type: ignore[arg-type]


# --- F11: Monetary turnover & portfolio market value overflow ----------------


def test_f11_turnover_and_portfolio_value_handle_overflow_without_infinity() -> None:
    t = traded_turnover(pd.Series([1e308, 100.0]), pd.Series([10.0, 5.0]))
    assert pd.isna(t.iloc[0])
    assert t.iloc[1] == pytest.approx(500.0)

    cov = portfolio_value_with_coverage(pd.DataFrame({"market_value_eur": [1e308, 1e308]}))
    assert cov["status"] == "unavailable"
    assert cov["value"] is None
    assert cov["partial_value"] is None
    assert "overflow" in str(cov["reason"]).lower()
    assert portfolio_value(pd.DataFrame({"market_value_eur": [1e308, 1e308]})) is None
    json.dumps(cov, allow_nan=False)


# --- F12 & F13: Partial fill duration and explicit missing currency ----------


def test_f12_partial_fill_duration_counts_current_plus_remaining_sessions() -> None:
    r = fill_feasibility(5000.0, day_volume_shares=1.0, price_eur=100.0, adv_eur=1_000_000.0, participation_rate=0.01)
    assert r.status == "partial_fill"
    assert r.fillable_eur == pytest.approx(1.0)
    assert r.unfilled_eur == pytest.approx(4999.0)
    assert r.days_to_fill == 2  # session 1 fills 1 EUR; remainder 4999 EUR at 10,000/day takes 1 more session

    # Randomized conservation + duration oracle across 1,000 cases.
    rng = np.random.default_rng(1212)
    for _ in range(1000):
        order = float(rng.uniform(100.0, 500_000.0))
        vol = float(rng.uniform(1.0, 50_000.0))
        price = float(rng.uniform(1.0, 500.0))
        adv = float(rng.uniform(10_000.0, 10_000_000.0))
        rate = float(rng.uniform(0.01, 0.25))
        res = fill_feasibility(order, day_volume_shares=vol, price_eur=price, adv_eur=adv, participation_rate=rate)
        assert res.fillable_eur + res.unfilled_eur == pytest.approx(res.order_value_eur, abs=1e-6)
        cap = vol * price * rate
        if order <= cap:
            assert res.status == "full_fill" and res.days_to_fill == 1
        else:
            expected_days = 1 + math.ceil((order - cap) / (adv * rate))
            assert res.status == "partial_fill" and res.days_to_fill == expected_days and res.days_to_fill >= 2


def test_f13_explicit_unknown_or_empty_currency_is_never_assumed_eur() -> None:
    for unknown in (None, "", "   "):
        assert average_daily_value_eur([20] * 20, [100] * 20, currency=unknown) is None  # type: ignore[arg-type]
    # Positive control: explicit EUR and converted USD work.
    assert average_daily_value_eur([20] * 20, [100] * 20, currency="EUR") == pytest.approx(2000.0)
    assert average_daily_value_eur([20] * 20, [100] * 20, currency="USD", fx_to_eur=0.9) == pytest.approx(1800.0)
    assert average_daily_value_eur([20] * 20, [100] * 20, currency="USD") is None
    # Overflow in product must return None rather than silently dropping the session.
    assert average_daily_value_eur([1e308] + [20.0] * 19, [10.0] + [100.0] * 19, currency="EUR") is None


# --- F14: Rust kernel finiteness and negative-price ratio parity -------------


def test_f14_rust_momentum_kernel_rejects_positive_infinity_as_invalid() -> None:
    day = np.array([1, 2, 3, 4], dtype=np.int64)
    known = np.array([10, 20, 30, 40], dtype=np.int64)
    close = np.array([100.0, float("inf"), 102.0, 103.0], dtype=np.float64)
    offsets = np.array([0, 4], dtype=np.int64)
    cut_day = np.array([4], dtype=np.int64)
    cut_stamp = np.array([50], dtype=np.int64)
    rows, status = etf_kernels.momentum_risk_at_cutoffs(day, known, close, offsets, cut_day, cut_stamp, 3, 7)
    assert status[0, 0] == 3  # INVALID
    assert rows[0, 0] == -1


def test_f14_rust_trailing_price_ratios_rejects_negative_and_infinite_prices() -> None:
    key = np.array([1, 2], dtype=np.int64)
    day = np.array([1, 2], dtype=np.int64)
    ids = np.array([0, 0], dtype=np.int64)
    known = np.array([10, 20], dtype=np.int64)
    close = np.array([-100.0, -90.0], dtype=np.float64)
    keep = np.array([True], dtype=bool)
    rows, ratios = etf_kernels.trailing_price_ratios(key, day, ids, known, close, keep, 2, 30, 2, 10)
    assert len(rows) == 0 and ratios.size == 0


def test_f14_python_rank_validation_rejects_inf_close_consistently_with_rust() -> None:
    dates = pd.bdate_range("2024-01-02", periods=200).date
    rows = [
        {"instrument_id": "INF_TEST", "date": d, "known_at": f"{d.isoformat()}T23:59:59Z", "adjusted_close": 100.0}
        for d in dates
    ]
    rows[100]["adjusted_close"] = float("inf")
    cutoff = f"{dates[-1].isoformat()}T23:59:59Z"
    evidence, skipped = price_momentum_risk_evidence(pd.DataFrame(rows), [cutoff])
    assert evidence.empty
    assert skipped[cutoff]["INF_TEST"] == "invalid_price_rows"
