"""Audit 2026-12-06 WP05: portfolio risk, attribution, optimiser and ledger views (one test per record)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest


def _returns(columns: dict[str, float], rows: int = 400, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return pd.DataFrame({name: rng.normal(0.0, scale, rows) for name, scale in columns.items()},
                        index=pd.bdate_range("2024-01-01", periods=rows))


def test_calc041_volatility_enters_cluster_risk_contribution() -> None:
    from etf_cockpit.features.crowding import _cluster_risk_contributions

    returns = _returns({"HIGH": 0.4 / 16, "LOW": 0.01 / 16})
    result = _cluster_risk_contributions(returns, {"a": ["HIGH"], "b": ["LOW"]}, {"HIGH": 0.5, "LOW": 0.5}, 20)
    assert result["cluster_HIGH"] > 0.99 and result["cluster_LOW"] < 0.01  # weight-only split was 0.5 each


def test_new39_untargeted_holding_is_kept_with_unknown_target() -> None:
    from etf_cockpit.core.config import load_config
    from etf_cockpit.portfolio.allocation import allocation_frame

    holdings = pd.DataFrame([{"etf_id": "ZZZ-UNTARGETED", "current_weight": 0.4, "market_value_eur": 4_000.0}])
    frame = allocation_frame(load_config(), holdings).set_index("etf_id")
    assert frame.loc["ZZZ-UNTARGETED", "current_weight"] == 0.4
    assert pd.isna(frame.loc["ZZZ-UNTARGETED", "target_weight"])
    assert frame.loc["ZZZ-UNTARGETED", "drift_status"] == "untargeted"


def test_calc032_money_weighted_return_uses_monetary_nav() -> None:
    from etf_cockpit.portfolio.attribution import build_performance_attribution

    prices = pd.DataFrame({"date": ["2025-01-01", "2026-01-01"], "etf_id": "A", "adjusted_close": [100.0, 110.0]})
    report = build_performance_attribution(prices, pd.DataFrame({"etf_id": ["A"], "current_weight": [1.0]}), nav_eur=1_000.0,
                                           cashflows=pd.DataFrame({"date": ["2025-06-01"], "amount": [0.0]}))
    assert report["money_weighted_return"] == pytest.approx(0.10, abs=1e-6)


def test_new72_alternative_decompositions_reconcile_per_dimension() -> None:
    from tests.test_benchmark_relative_diagnostics import _build, _evidence

    report = _build([_evidence("instrument", "ETF-A", 0.008), _evidence("sector_theme", "Technology", 0.008),
                     _evidence("residual", "unexplained", 0.002)])
    assert report.component_sum == pytest.approx(0.008)
    assert report.reconciliation_gap == pytest.approx(0.0, abs=1e-12)


def test_calc040_simple_beta_uses_one_date_mask() -> None:
    from etf_cockpit.portfolio.factor_risk import _simple_beta_baseline

    rng = np.random.default_rng(3)
    a = rng.normal(0, 0.01, 60)
    returns = pd.DataFrame({"A": a, "B": a.copy()})
    returns.loc[:29, "A"] = np.nan  # A sees only the second half of the market's dates
    beta = {row["instrument_id"]: row["beta"] for row in _simple_beta_baseline(returns)}
    assert beta["A"] == pytest.approx(1.0)


def _forecast_inputs(cash_return: float):
    from tests.test_portfolio_forecast_aggregation import _distribution, _inputs, _quantiles

    portfolio, analysis, risk = _inputs()
    portfolio.update(cash_weight=0.5, positions={"AAA": {"weight": 0.5, "market_value": 500.0}})
    distribution = _distribution()
    flat = _quantiles(tuple(0.041 + step * 1e-7 for step in range(-3, 4)))
    distribution.update(gross_quantiles=flat, net_quantiles=flat)
    analysis.update(distributions={"AAA": distribution}, target_weights={"AAA": 0.5}, cash_weight=0.5, cash_return=cash_return)
    return portfolio, analysis, risk


def test_new73a_cash_leg_enters_the_portfolio_scenario_return() -> None:
    from tests.test_portfolio_forecast_aggregation import _build

    gross = _build(_forecast_inputs(0.04)).current["gross"]
    assert gross["expected_return"]["value"] == pytest.approx(0.0405, abs=1e-5)
    assert gross["probabilities"]["beat_cash"]["value"] == 1.0


def test_new73b_rounding_above_one_is_a_valid_correlation() -> None:
    from etf_cockpit.portfolio.forecast_aggregation import _correlation_matrix

    matrix = _correlation_matrix(np.array([[0.021, 0.021], [0.021, 0.021]]))
    assert matrix is not None and np.allclose(matrix, 1.0)


def test_new74_nan_position_weight_blocks_the_position_cap() -> None:
    from etf_cockpit.portfolio.goals_constraints import PortfolioPolicy, evaluate_constraints

    analysis = SimpleNamespace(candidate=None, allocations=(SimpleNamespace(instrument_id="A", target_weight=float("nan")),
                                                            SimpleNamespace(instrument_id="B", target_weight=0.3)))
    results = {item.constraint_id: item for item in evaluate_constraints(PortfolioPolicy("p", 1, max_position_weight=0.5), analysis, None)}
    assert results["max_position_weight:A"].status != "pass"
    assert results["max_position_weight:A"].blocking is True


def _optimiser(covariance: np.ndarray, rows: int = 600, seed: int = 5):
    from etf_cockpit.portfolio.optimiser import PortfolioOptimiser

    rng = np.random.default_rng(seed)
    draws = rng.multivariate_normal(np.zeros(len(covariance)), covariance / 252.0, rows)
    returns = pd.DataFrame(draws, columns=[f"A{i}" for i in range(len(covariance))], index=pd.bdate_range("2022-01-03", periods=rows))
    return PortfolioOptimiser(returns, covariance_shrinkage="none")


def test_calc045_minimum_variance_is_the_constrained_optimum() -> None:
    covariance = np.array([[0.04, 0.05, 0.0], [0.05, 0.09, 0.0], [0.0, 0.0, 0.06]])
    optimiser = _optimiser(covariance)
    solution = optimiser.solve("minimum_variance")
    matrix = optimiser.covariance.to_numpy(float)
    variance = float(solution.weights.to_numpy() @ matrix @ solution.weights.to_numpy())
    grid = [np.array([a, b, 1.0 - a - b]) for a in np.linspace(0, 1, 101) for b in np.linspace(0, 1, 101) if a + b <= 1.0 + 1e-12]
    assert variance <= min(float(w @ matrix @ w) for w in grid) + 1e-9
    assert solution.weights.min() >= -1e-9 and solution.weights.sum() == pytest.approx(1.0)


def test_calc046_cvar_is_the_lp_optimum() -> None:
    from etf_cockpit.portfolio.optimiser import PortfolioOptimiser
    from etf_cockpit.portfolio.robust_risk import expected_shortfall as _tail_mean  # T-F03b (CONSOL-061): _tail_mean is deleted; the exact expected shortfall equals it at n = 500 (tail mass 25)

    rng = np.random.default_rng(11)
    returns = pd.DataFrame({"SAFE": rng.normal(0.0002, 0.001, 500), "RISKY": rng.normal(0.0005, 0.03, 500)},
                           index=pd.bdate_range("2022-01-03", periods=500))
    solution = PortfolioOptimiser(returns, covariance_shrinkage="none").solve("cvar")
    assert solution.weights["SAFE"] > 0.95
    best = max(_tail_mean(returns.to_numpy() @ np.array([w, 1.0 - w])) for w in np.linspace(0, 1, 1001))
    assert _tail_mean(returns.to_numpy() @ solution.weights.reindex(["SAFE", "RISKY"]).to_numpy()) >= best - 1e-6


def test_calc047_hrp_weights_do_not_depend_on_column_order() -> None:
    from etf_cockpit.portfolio.optimiser import PortfolioOptimiser

    returns = _returns({"A": 0.01, "B": 0.02, "C": 0.015, "D": 0.03}, rows=300)
    first = PortfolioOptimiser(returns, covariance_shrinkage="none").solve("hrp_like").weights
    second = PortfolioOptimiser(returns[["D", "B", "A", "C"]], covariance_shrinkage="none").solve("hrp_like").weights
    assert (first - second.reindex(first.index)).abs().max() < 1e-9


def test_new37_ignored_expected_returns_are_flagged() -> None:
    returns = _returns({"A": 0.01, "B": 0.02}, rows=300)
    from etf_cockpit.portfolio.optimiser import PortfolioOptimiser

    solution = PortfolioOptimiser(returns, covariance_shrinkage="none").solve("minimum_variance", expected_returns={"A": 0.5, "B": -0.5})
    assert "expected_returns_ignored:minimum_variance" in solution.warnings


def test_new36_skfolio_turnover_aligns_current_weights_by_label() -> None:
    pytest.importorskip("skfolio")
    try:
        import cvxpy  # noqa: F401
    except ImportError:
        pytest.skip("could not import 'skfolio': its solver backend cvxpy is missing")
    from etf_cockpit.portfolio.optimiser_skfolio import solve_skfolio

    returns = _returns({"A": 0.005, "B": 0.03, "C": 0.02}, rows=300)
    current = pd.Series({"C": 0.1, "B": 0.1, "A": 0.8})
    weights, _ = solve_skfolio("sk_mean_variance", returns, cash_weight=0.0, min_weight=0.0, max_weight=1.0, group_masks=(),
                               turnover_limit=0.2, current=current, covariance_shrinkage="none")
    assert float((weights.reindex(current.index) - current).abs().sum()) <= 0.2 + 1e-6


def _ledger(tmp_path):
    from etf_cockpit.portfolio.paper_trading import PaperLedger
    from tests.test_paper_trading import _proposal

    ledger = PaperLedger(tmp_path)
    ledger.open_account(initial_cash=1_000)
    return ledger, _proposal


def test_new77_deposit_does_not_dilute_drawdown(tmp_path) -> None:
    from tests.test_fix_ledger_20261023 import _day, _policy_account, _proposal

    ledger = _policy_account(tmp_path)
    ledger.record_external_flow(flow_id="c1", kind="contribution", amount=1_000, flow_at=_day(0), source_authority="t", source_checksum="a" * 64)
    order = ledger.accept_proposal(_proposal(source="dd"), execution_price=100, occurred_at=_day(1))
    ledger.record_fill(str(order["order_id"]), quantity=10, price=100, fee=0, reference_price=100, occurred_at=_day(1))
    ledger.mark("VWCE", adjusted_close=50, source_checksum="b" * 64, occurred_at=_day(2))
    ledger.record_external_flow(flow_id="c2", kind="contribution", amount=9_000, flow_at=_day(3), source_authority="t", source_checksum="c" * 64)
    assert ledger.snapshot().drawdown == pytest.approx(-0.5)


def test_new76_payoff_ratio_is_mean_win_over_mean_loss(tmp_path) -> None:
    ledger, proposal = _ledger(tmp_path)
    order = ledger.accept_proposal(proposal(source="buy"), execution_price=10)
    ledger.record_fill(str(order["order_id"]), quantity=10, price=10)
    for source, quantity, price in (("w1", 1.0, 11), ("w2", 1.0, 11), ("l1", 2.0, 9)):
        sell = ledger.accept_proposal(proposal(quantity_delta=-quantity, source=source), execution_price=price)
        ledger.record_fill(str(sell["order_id"]), quantity=quantity, price=price)
    assert ledger.snapshot().payoff_ratio == pytest.approx(0.5)


def test_calc039_zero_max_weight_is_a_zero_cap_and_prices_must_be_positive() -> None:
    from etf_cockpit.core.config import load_config
    from etf_cockpit.portfolio.risk_analytics import exposure_limit_report, return_correlation_matrix

    report = exposure_limit_report(load_config(), pd.DataFrame([{"etf_id": "A", "current_weight": 0.1, "max_weight": 0.0}]))
    row = report[(report["risk_type"] == "etf") & (report["bucket"] == "A")].iloc[0]
    assert row["limit"] == 0.0 and row["status"] == "breach"
    dates = pd.bdate_range("2026-01-01", periods=6)
    prices = pd.DataFrame({"date": list(dates) * 2, "etf_id": ["A"] * 6 + ["B"] * 6,
                           "adjusted_close": [-1.0, -2.0, -1.5, -3.0, -2.0, -2.5] + [1.0, 2.0, 1.5, 3.0, 2.0, 2.5]})
    assert return_correlation_matrix(prices).loc["A", "B"] != pytest.approx(1.0)


def test_calc036_tail_risk_compounds_the_weighted_simple_returns() -> None:
    from etf_cockpit.portfolio.robust_risk import _tail_risk_report

    returns = pd.DataFrame({"A": [np.log(1.1), np.log(1 / 1.1)] * 10, "B": [0.0, 0.0] * 10})
    report = _tail_risk_report(returns, pd.Series({"A": 0.5, "B": 0.5}), pd.DataFrame(), None)
    assert report["portfolio"]["max_drawdown"] == pytest.approx(0.5 / 1.1 - 0.5)  # one rebalanced period at -4.545%


def test_calc042_bond_rate_hike_reverse_stress() -> None:
    from etf_cockpit.portfolio.stress_testing import reverse_stress

    allocation = pd.DataFrame([{"instrument_id": "BOND", "weight": 1.0, "asset_class": "bond"}])
    exposures = pd.DataFrame([{"instrument_id": "BOND", "factor": "rates", "exposure": -8.0}])
    result = reverse_stress(allocation, shock_name="rates", loss_limit=10_000, factor_exposures=exposures, notional=100_000)
    assert result["status"] == "available"
    assert result["threshold"] == pytest.approx(0.0125, abs=1e-8)
    assert result["shock"] == pytest.approx(0.0125, abs=1e-8)


def test_new38_marginal_active_risk_reads_covariance_by_label() -> None:
    from etf_cockpit.portfolio.top_n_selection import marginal_active_risk

    ids = ["C", "B"]
    covariance = pd.DataFrame([[0.04, 0.01], [0.01, 0.01]], index=ids, columns=ids)
    permuted = covariance.loc[["B", "C"]]
    assert marginal_active_risk(permuted, {"C": 0.5}, "C", "B") == pytest.approx(marginal_active_risk(covariance, {"C": 0.5}, "C", "B"))


def test_calc031_negative_prior_nav_gives_no_return() -> None:
    from etf_cockpit.portfolio.valuation import build_daily_portfolio_snapshots

    snapshots = build_daily_portfolio_snapshots(
        pd.DataFrame({"date": ["2026-01-05", "2026-01-06"], "instrument_id": "AAA", "quantity": [0.0, 0.0]}),
        pd.DataFrame({"date": ["2026-01-05", "2026-01-06"], "instrument_id": "AAA", "price": [1.0, 1.0]}),
        pd.DataFrame({"date": ["2026-01-05", "2026-01-06"], "cash_value": [-100.0, -110.0]}),
        pd.DataFrame({"date": pd.Series([], dtype=object), "event_type": [], "amount": []}),
        decision_time="2026-01-07",
    )
    assert snapshots["period_return"].isna().all()


def test_new81_holdings_reconcile_within_float_rounding() -> None:
    from tests.test_portfolio_holdings_table import _build, _inputs

    rows = [{"instrument_id": name, "asset_type": "stock", "quantity": 1, "currency": "EUR", "market_value_eur": value, "current_weight": 0.5}
            for name, value in (("AAA", 100.1), ("BBB", 200.2))]
    inputs = _inputs(rows)
    inputs["performance_snapshot"]["securities_value"] = 300.3
    assert _build(inputs)["performance_snapshot"]["reconciliation"]["value"] is True


def test_new40_replay_sorts_mixed_lot_ids(monkeypatch, tmp_path) -> None:
    from etf_cockpit.data.local_storage import TransactionalStore
    from etf_cockpit.portfolio import ledger as ledger_module
    from etf_cockpit.portfolio.ledger import Ledger, LedgerPosting
    from etf_cockpit.portfolio.ledger_projection import replay_ledger

    monkeypatch.setattr(ledger_module, "_utc_now", lambda: "2026-09-30T12:00:00.000000Z")
    with TransactionalStore(tmp_path / "ledger") as store:
        ledger = Ledger(store.connection)
        ledger.create_account("positions", name="Positions", account_type="asset", authority="paper", account_role="position")
        ledger.create_account("offset", name="Offset", account_type="equity", authority="paper")
        for entry, lot in (("e1", None), ("e2", "lot-1")):
            ledger.post(entry, authority="paper", effective_at="2026-09-28T12:00:00Z", postings=(
                LedgerPosting("positions", None, instrument_id="AAA", quantity_delta=Decimal("1"), lot_id=lot),
                LedgerPosting("offset", None, instrument_id="AAA", quantity_delta=Decimal("-1"), lot_id=lot)))
        replay = replay_ledger(store.connection, authority="paper", as_of="2026-09-30T23:59:59Z", known_at="2026-10-01T00:00:00Z")
    assert len(replay.positions) == 2


def test_new75_bond_lots_are_summed_and_fixed_rate_bonds_kept() -> None:
    from etf_cockpit.portfolio.maturity_ladder import build_portfolio_maturity_ladder

    holdings = [{"instrument_id": "B1", "asset_type": "bond", "quantity": "1", "market_value_eur": "100"},
                {"instrument_id": "B1", "asset_type": "bond", "quantity": "2", "market_value_eur": "200"},
                {"instrument_id": "B2", "asset_type": "fixed_rate_bond", "quantity": "1", "market_value_eur": "50"}]
    terms = {name: {"status": "available", "terms": {"issuer_id": issuer}} for name, issuer in (("B1", "ISS_A"), ("B2", "ISS_B"))}
    ladder = build_portfolio_maturity_ladder(None, holdings=holdings, terms_projections=terms)
    issuers = {row["label"]: row["market_value_eur"] for row in ladder["exposures"]["issuer_id"]["rows"]}
    assert issuers == {"ISS_A": Decimal("300"), "ISS_B": Decimal("50")}
    assert ladder["coverage"]["held_bond_count"] == 2
