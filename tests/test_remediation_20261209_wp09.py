"""Remediation 2026-12-09, work package WP09 (benchmark-relative report, paper-bots report, valuation calendar)."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.analysis.stock_universe import with_as_traded_factors
from etf_cockpit.portfolio import benchmark_relative_diagnostics as brd
from etf_cockpit.portfolio.benchmark_relative_diagnostics import (
    AttributionEvidence,
    BenchmarkDiagnosticsError,
    ReturnObservation,
    build_benchmark_relative_report,
    verify_benchmark_relative_report,
)

START = "2025-01-01T00:00:00Z"
END = "2025-02-01T00:00:00Z"
EFFECTIVE = "2025-02-01T00:00:00Z"
KNOWN = "2025-02-02T00:00:00Z"
CUTOFF = "2025-02-05T00:00:00Z"


def _return(kind: str, subject: str, value: float, **changes: object) -> ReturnObservation:
    values = {
        "metric": "total_return",
        "subject_kind": kind,
        "subject_id": subject,
        "currency": "EUR",
        "frequency": "daily",
        "horizon": "1m",
        "start_at": START,
        "end_at": END,
        "effective_at": EFFECTIVE,
        "known_at": KNOWN,
        "value": value,
        "source_authority": "portfolio-ledger",
        "source_id": f"{kind}-return",
        "source_checksum": ("a" if kind == "portfolio" else "b") * 64,
    }
    values.update(changes)
    return ReturnObservation(**values)  # type: ignore[arg-type]


def _evidence(dimension: str, bucket: str, contribution: float, **changes: object) -> AttributionEvidence:
    values = {
        "metric": "relative_return_contribution",
        "dimension": dimension,
        "bucket": bucket,
        "portfolio_id": "P1",
        "benchmark_id": "B1",
        "currency": "EUR",
        "frequency": "daily",
        "horizon": "1m",
        "start_at": START,
        "end_at": END,
        "effective_at": EFFECTIVE,
        "known_at": KNOWN,
        "contribution": contribution,
        "source_authority": "attribution-engine",
        "source_id": f"{dimension}-{bucket}",
        "source_checksum": (hex(len(bucket) % 15 + 1)[2:]) * 64,
        "coverage": 1.0,
    }
    values.update(changes)
    return AttributionEvidence(**values)  # type: ignore[arg-type]


def _complete() -> list[AttributionEvidence]:
    return [
        _evidence("instrument", "ETF-A", 0.008),
        _evidence("look_through", "Issuer-X", 0.008, lineage="indirect", parent_bucket="ETF-A"),
        _evidence("sector_theme", "Technology", 0.008),
        _evidence("country", "US", 0.008),
        _evidence("currency_fx", "EURUSD", 0.008),
        _evidence("factor", "Momentum", 0.008),
        _evidence("residual", "unexplained", 0.002),
    ]


def _build(evidence=None, returns=None):
    return build_benchmark_relative_report(
        portfolio_id="P1",
        benchmark_id="B1",
        cutoff_at=CUTOFF,
        returns=returns or [_return("portfolio", "P1", 0.04), _return("benchmark", "B1", 0.03)],
        evidence=_complete() if evidence is None else evidence,
    )


def _later_row(**changes: object) -> AttributionEvidence:
    """An evidence row of the next period: known after the cut-off, other horizon and dates."""
    values = {
        "bucket": "Later",
        "horizon": "1w",
        "start_at": "2025-02-01T00:00:00Z",
        "end_at": "2025-02-08T00:00:00Z",
        "effective_at": "2025-02-08T00:00:00Z",
        "known_at": "2025-02-09T00:00:00Z",
    }
    values.update(changes)
    return _evidence("instrument", str(values.pop("bucket")), 0.001, **values)


# ---- T-B07 ----------------------------------------------------------------------------------------------------

def test_b07_1_row_after_the_cutoff_with_another_horizon_does_not_change_the_report() -> None:
    assert _build(_complete() + [_later_row()]) == _build()


def test_b07_2_eligible_row_with_another_horizon_still_raises() -> None:
    row = _evidence("instrument", "ETF-B", 0.001, horizon="1w")
    with pytest.raises(BenchmarkDiagnosticsError):
        _build(_complete() + [row])


def test_b07_3_unparseable_known_at_raises() -> None:
    row = _later_row(known_at="not-a-timestamp")
    with pytest.raises(BenchmarkDiagnosticsError):
        _build(_complete() + [row])


def _bars(count: int, *, evidenced: bool = True, first_year: int = 2020, split_in: int | None = None) -> pd.DataFrame:
    years = [first_year + index for index in range(count)]
    return pd.DataFrame({
        "date": [pd.Timestamp(f"{year}-06-30") for year in years],
        "etf_id": "AAA",
        "close": 10.0,
        "stock_splits": [2.0 if year == split_in else 0.0 for year in years],
        "actions_evidenced": [True] * count if evidenced else [True] * (count - 1) + [False],
    })


def test_b07_4_as_traded_factor_depends_on_later_evidence_by_design() -> None:
    base = with_as_traded_factors(_bars(5))
    evidenced = with_as_traded_factors(_bars(6))
    unevidenced = with_as_traded_factors(_bars(6, evidenced=False))
    assert base["as_traded_split_factor"].notna().all()
    assert evidenced["as_traded_split_factor"].iloc[:5].tolist() == base["as_traded_split_factor"].tolist()
    assert np.isnan(unevidenced["as_traded_split_factor"].iloc[0])


# ---- T-C05 ----------------------------------------------------------------------------------------------------

def _coverage_returns(portfolio: float, benchmark: float) -> list[ReturnObservation]:
    return [
        _return("portfolio", "P1", 0.04, coverage=portfolio),
        _return("benchmark", "B1", 0.03, coverage=benchmark),
    ]


def test_c05_1_partial_return_coverage_makes_the_report_partial() -> None:
    report = _build(returns=_coverage_returns(0.5, 0.2))
    assert report.reconciliation_gap == pytest.approx(0.0, abs=1e-12)
    assert report.coverage == 1.0
    assert report.status == "partial"
    assert report.confidence == "limited"
    assert report.return_coverage == 0.2
    assert "return_coverage_partial" in report.limitations
    assert verify_benchmark_relative_report(report)


def test_c05_2_complete_return_coverage_stays_available() -> None:
    report = _build(returns=_coverage_returns(1.0, 1.0))
    assert report.status == "available"
    assert report.confidence == "high"
    assert report.return_coverage == 1.0
    assert "return_coverage_partial" not in report.limitations


@pytest.mark.parametrize("bad", [1.5, -0.1, float("nan"), float("inf")])
def test_c05_3_return_coverage_outside_the_unit_interval_raises(bad: float) -> None:
    with pytest.raises(BenchmarkDiagnosticsError):
        _build(returns=_coverage_returns(bad, 1.0))
    with pytest.raises(BenchmarkDiagnosticsError):
        _build(returns=_coverage_returns(1.0, bad))


def test_c05_4_the_standing_limitations_are_in_every_report() -> None:
    for report in (_build(), _build(returns=_coverage_returns(0.5, 0.2)), _build(evidence=[])):
        assert "attribution_is_supplied_evidence_not_causal_truth" in report.limitations
        assert "confidence_is_completeness_and_reconciliation_not_estimation_reliability" in report.limitations


def test_c05_verify_rejects_a_return_coverage_that_the_status_contradicts() -> None:
    report = _build(returns=_coverage_returns(0.5, 0.2))
    for forged in (
        replace(report, return_coverage=1.5),
        replace(report, return_coverage=0.2, status="available", confidence="high"),
        replace(report, return_coverage=0.2, limitations=tuple(x for x in report.limitations if x != "return_coverage_partial")),
    ):
        forged = replace(forged, report_hash=brd.canonical_report_hash(forged))
        with pytest.raises(BenchmarkDiagnosticsError):
            verify_benchmark_relative_report(forged)


# ---- snapshot frames for T-D05 and T-D08 ------------------------------------------------------------------------

def _snapshots(dates, values, *, flows=None, capital=None, calendar=None) -> pd.DataFrame:
    count = len(dates)
    flows = list(flows) if flows is not None else [0.0] * count
    capital = list(capital) if capital is not None else [values[0]] * count
    returns = [float("nan")] + [
        (values[index] - flows[index]) / values[index - 1] - 1.0 for index in range(1, count)
    ]
    frame = pd.DataFrame({
        "date": pd.to_datetime(list(dates)),
        "cash_value": [0.0] * count,
        "securities_value": [float(value) for value in values],
        "total_value": [float(value) for value in values],
        "external_flow": [float(flow) for flow in flows],
        "invested_capital": [float(value) for value in capital],
        "dividends": [0.0] * count,
        "coupons": [0.0] * count,
        "fees": [0.0] * count,
        "taxes": [0.0] * count,
        "investment_pnl": [0.0] * count,
        "period_return": returns,
        "valuation_status": ["available"] * count,
        "flow_status": ["available"] * count,
        "availability_evidence": ["timestamped"] * count,
        "missing_reasons": [""] * count,
        "execution_allowed": [False] * count,
    })
    if calendar is not None:
        frame.attrs["calendar"] = calendar
    return frame


# ---- T-D05 ----------------------------------------------------------------------------------------------------

def test_d03_4_a_month_with_a_missing_session_row_is_not_a_complete_observation() -> None:
    from etf_cockpit.portfolio.paper_bots_report import _monthly_returns

    full = pd.DataFrame({
        "date": pd.to_datetime(["2025-03-03", "2025-03-04", "2025-03-05"]),
        "period_return": [0.02, -0.10, 0.01],
    })
    assert _monthly_returns(full).iloc[0] == pytest.approx(1.02 * 0.90 * 1.01 - 1.0, rel=1e-12, abs=1e-12)
    gap = full.drop(index=1)
    assert len(_monthly_returns(gap)) == 0


def test_d05_1_benchmark_series_is_bound_to_the_strategy_dates() -> None:
    from etf_cockpit.portfolio.paper_bots_report import _series_fields

    strategy = _snapshots(["2026-01-05", "2026-01-06"], [100.0, 105.0])
    benchmark = _snapshots(["2026-01-06", "2026-01-07"], [100.0, 110.0])
    fields = _series_fields(strategy, benchmark)
    assert fields["benchmark_wealth"] == [None, 100.0]
    assert fields["relative_wealth"] == []


def test_d05_2_aligned_frames_keep_their_output() -> None:
    from etf_cockpit.portfolio.paper_bots_report import _series_fields

    strategy = _snapshots(["2026-01-05", "2026-01-06"], [100.0, 105.0])
    benchmark = _snapshots(["2026-01-05", "2026-01-06"], [100.0, 110.0])
    fields = _series_fields(strategy, benchmark)
    assert fields["dates"] == ["2026-01-05", "2026-01-06"]
    assert fields["wealth"] == [100.0, 105.0]
    assert fields["benchmark_wealth"] == [100.0, 110.0]
    assert fields["relative_wealth"] == [pytest.approx(0.0), pytest.approx(105.0 / 110.0 - 1.0)]


# ---- T-D08 ----------------------------------------------------------------------------------------------------

from etf_cockpit.portfolio.benchmark_relative_diagnostics import build_relative_performance  # noqa: E402
from etf_cockpit.portfolio.valuation import calculate_money_weighted_return  # noqa: E402

_NOT_MATCHED = "relative_wealth_unavailable:opening_capital_not_matched"
_DAYS = ["2025-03-03", "2025-03-04"]


def test_d08_1_different_opening_capital_makes_relative_wealth_unavailable() -> None:
    strategy = _snapshots(_DAYS, [120_000.0, 132_000.0], capital=[120_000.0, 120_000.0])
    benchmark = _snapshots(_DAYS, [100_000.0, 110_000.0], capital=[100_000.0, 100_000.0])
    result = build_relative_performance(strategy, benchmark)
    assert result.compounded_relative_wealth is None
    assert _NOT_MATCHED in result.reasons


def test_d08_2_funded_on_the_first_row_with_one_cent_tolerance_of_opening_value() -> None:
    strategy = _snapshots(_DAYS, [100_050.0, 110_000.0], flows=[100_000.0, 0.0], capital=[100_000.0, 100_000.0])
    benchmark = _snapshots(_DAYS, [99_990.0, 105_000.0], flows=[100_000.0, 0.0], capital=[100_000.0, 100_000.0])
    result = build_relative_performance(strategy, benchmark)
    assert result.compounded_relative_wealth == pytest.approx(110_000 / 105_000 - 1.0, rel=1e-12, abs=1e-12)
    assert _NOT_MATCHED not in result.reasons


def test_d08_3_later_window_with_equal_opening_values() -> None:
    days = ["2025-03-03", "2025-03-04", "2025-03-05"]
    strategy = _snapshots(days, [90_000.0, 100_000.0, 110_000.0], capital=[80_000.0] * 3)
    benchmark = _snapshots(days, [95_000.0, 100_000.0, 105_000.0], capital=[70_000.0] * 3)
    result = build_relative_performance(strategy, benchmark, start="2025-03-04", end="2025-03-05")
    assert result.compounded_relative_wealth == pytest.approx(110_000 / 105_000 - 1.0, rel=1e-12, abs=1e-12)


def test_d08_4_missing_invested_capital_is_canonical_evidence_missing() -> None:
    strategy = _snapshots(_DAYS, [100.0, 110.0]).drop(columns=["invested_capital"])
    benchmark = _snapshots(_DAYS, [100.0, 105.0])
    result = build_relative_performance(strategy, benchmark)
    assert result.compounded_relative_wealth is None
    assert "relative_wealth_unavailable:canonical_evidence_missing" in result.reasons


_APRIL = ["2025-04-17", "2025-04-22", "2025-04-23"]


def test_d15_1_money_weighted_return_takes_the_exchange_calendar() -> None:
    snapshots = _snapshots(_APRIL, [100.0, 105.0, 110.0])
    xpar = calculate_money_weighted_return(snapshots, calendar="XPAR")
    assert xpar["status"] == "available"
    assert xpar["value"] == pytest.approx(0.10, rel=1e-9, abs=1e-9)
    assert calculate_money_weighted_return(snapshots)["status"] == "unavailable"


def test_d15_1_summary_and_relative_performance_pass_the_calendar() -> None:
    from etf_cockpit.portfolio.valuation import summarise_portfolio_valuation_history

    snapshots = _snapshots(_APRIL, [100.0, 105.0, 110.0], calendar="XPAR")
    result = build_relative_performance(snapshots, snapshots.copy())
    assert result.strategy_mwr == pytest.approx(0.10, rel=1e-9, abs=1e-9)
    assert not any("mwr_unavailable" in reason for reason in result.reasons)
    assert summarise_portfolio_valuation_history(snapshots, calendar="XPAR")["status"] == "available"


# --- T-D10: attribution (D10-1, D10-2, D11-1, D11-2, D17-1..3) -----------------------------------------------

from etf_cockpit.portfolio.attribution import ATTRIBUTION_MODEL_VERSION, build_performance_attribution  # noqa: E402

_ATT_DATES = pd.bdate_range("2026-01-05", periods=4)


def _att_prices(**series: list[float | None]) -> pd.DataFrame:
    rows = []
    for name, values in series.items():
        for stamp, value in zip(_ATT_DATES, values):
            rows.append({"date": stamp, "etf_id": name, "adjusted_close": np.nan if value is None else value})
    return pd.DataFrame(rows)


def _att_allocation(**weights: float) -> pd.DataFrame:
    return pd.DataFrame({"etf_id": list(weights), "current_weight": list(weights.values())})


def test_d10_1_attribution_model_version_is_v2() -> None:
    assert ATTRIBUTION_MODEL_VERSION == "portfolio-attribution.v2"


def test_d10_1_a_missing_return_of_a_held_instrument_withholds_the_return_and_keeps_the_observed_figure() -> None:
    gapped = build_performance_attribution(_att_prices(A=[100.0, 110.0], B=[100.0, None]), _att_allocation(A=0.5, B=0.5))
    unpriced = build_performance_attribution(_att_prices(A=[100.0, 110.0]), _att_allocation(A=0.5, B=0.5))
    for report in (gapped, unpriced):
        assert report["time_weighted_return"] is None
        assert report["net_return_after_explicit_costs"] is None
        assert report["identity_residual"] is None
        assert report["money_weighted_return"] is None
        assert report["money_weighted_status"] == "unavailable_held_instrument_return_missing"
        assert report["diagnostics"]["gross_return_observed_cells_only"] == pytest.approx(0.05, rel=1e-12, abs=1e-12)
        assert "held_instrument_return_missing" in report["warnings"]
        assert report["coverage"]["missing_return_instruments"] == ["B"]
        assert not report["daily"].empty and not report["asset_contributions"].empty
    assert unpriced["coverage"]["first_complete_date"] is None


def test_d10_1_first_complete_date_follows_the_last_missing_cell() -> None:
    report = build_performance_attribution(
        _att_prices(A=[100.0, 110.0, 121.0, 133.1], B=[100.0, None, 100.0, 101.0]), _att_allocation(A=0.5, B=0.5)
    )
    assert report["time_weighted_return"] is None
    assert report["coverage"]["missing_return_instruments"] == ["B"]
    assert report["coverage"]["first_complete_date"] == "2026-01-08"


def test_d10_2_complete_data_keeps_the_present_result() -> None:
    report = build_performance_attribution(
        _att_prices(A=[100.0, 110.0, 121.0], B=[100.0, 100.0, 100.0]), _att_allocation(A=0.5, B=0.5)
    )
    assert report["time_weighted_return"] == pytest.approx(1.05 * 1.05 - 1.0, rel=1e-12, abs=1e-12)
    assert report["identity_residual"] == pytest.approx(0.0, abs=1e-12)
    assert report["coverage"]["missing_return_instruments"] == []
    assert "held_instrument_return_missing" not in report["warnings"]
    assert report["money_weighted_status"] == "unavailable_without_external_cashflows"


def test_d11_1_the_report_says_that_it_holds_the_snapshot_weights_constant() -> None:
    report = build_performance_attribution(
        _att_prices(A=[100.0, 150.0, 225.0], B=[100.0, 100.0, 100.0]), _att_allocation(A=0.5, B=0.5)
    )
    assert report["time_weighted_return"] == pytest.approx(0.5625, rel=1e-12, abs=1e-12)
    assert report["coverage"]["weights_basis"] == "snapshot_weights_constant"
    assert report["diagnostics"]["return_basis"] == (
        "hypothetical: the snapshot weights held constant at each observation; not the realised account return"
    )


def test_d11_2_an_allocation_with_several_dates_is_refused() -> None:
    prices = _att_prices(A=[100.0, 110.0, 121.0])
    history = pd.DataFrame({"etf_id": ["A", "A"], "current_weight": [0.5, 0.5], "date": ["2026-01-05", "2026-01-06"]})
    report = build_performance_attribution(prices, history)
    assert report["status"] == "unavailable"
    assert report["message"] == "Allocation history is not supported; pass one snapshot."
    one_date = pd.DataFrame({"etf_id": ["A", "A"], "current_weight": [0.3, 0.3], "date": ["2026-01-05", "2026-01-05"]})
    summed = build_performance_attribution(prices, one_date)
    assert summed["status"] != "unavailable"
    assert summed["time_weighted_return"] == pytest.approx(1.06 * 1.06 - 1.0, rel=1e-12, abs=1e-12)
    assert summed["cash_weight"] == pytest.approx(0.4, abs=1e-12)


def _cost_prices() -> pd.DataFrame:
    return pd.DataFrame({"date": list(_ATT_DATES[:2]), "etf_id": ["A", "A"], "adjusted_close": [100.0, 200.0]})


def _net_return(costs: pd.DataFrame) -> dict[str, object]:
    return build_performance_attribution(_cost_prices(), _att_allocation(A=1.0), costs=costs, nav_eur=100.0)


def test_d17_1_a_cost_on_the_opening_date_misses_the_later_growth() -> None:
    costs = pd.DataFrame({"category": ["commission"], "amount": [10.0], "date": ["2026-01-05"]})
    report = _net_return(costs)
    assert report["time_weighted_return"] == pytest.approx(1.0, rel=1e-12, abs=1e-12)
    assert report["net_return_after_explicit_costs"] == pytest.approx(0.80, rel=1e-12, abs=1e-12)
    assert report["diagnostics"]["explicit_cost_return"] == pytest.approx(0.20, rel=1e-12, abs=1e-12)
    assert report["diagnostics"]["cost_timing_basis"] == "deducted_at_effective_date"


def test_d17_2_a_cost_on_the_last_return_date_and_a_rebate() -> None:
    last = pd.DataFrame({"category": ["commission"], "amount": [10.0], "date": ["2026-01-06"]})
    assert _net_return(last)["net_return_after_explicit_costs"] == pytest.approx(0.90, rel=1e-12, abs=1e-12)
    rebate = pd.DataFrame({"category": ["rebate"], "amount": [-10.0], "date": ["2026-01-05"]})
    assert _net_return(rebate)["net_return_after_explicit_costs"] == pytest.approx(1.20, rel=1e-12, abs=1e-12)


def test_d17_3_an_undated_cost_is_deducted_at_the_end_with_a_warning() -> None:
    report = _net_return(pd.DataFrame({"category": ["commission"], "amount": [10.0]}))
    assert report["net_return_after_explicit_costs"] == pytest.approx(0.90, rel=1e-12, abs=1e-12)
    assert "explicit_cost_timing_unknown_deducted_at_end" in report["warnings"]
    dated = _net_return(pd.DataFrame({"category": ["commission"], "amount": [10.0], "date": ["2026-01-06"]}))
    assert "explicit_cost_timing_unknown_deducted_at_end" not in dated["warnings"]


# --- T-D13 / T-F03a: robust risk (D10-3, D13-1, D13-2, D16-1, D16-2, F03-1..3) -------------------------------

from etf_cockpit.portfolio import robust_risk  # noqa: E402
from etf_cockpit.portfolio.robust_risk import build_robust_risk_report  # noqa: E402


def _risk_prices(ids: tuple[str, ...] = ("A", "B"), periods: int = 100) -> pd.DataFrame:
    rng = np.random.default_rng(11)
    dates = pd.bdate_range("2025-01-01", periods=periods)
    common = rng.normal(0.0002, 0.007, periods)
    rows = []
    for index, name in enumerate(ids):
        values = 100 * np.exp(np.cumsum(0.8 * common + rng.normal(0.0, 0.003 + 0.0005 * index, periods)))
        rows.extend(
            {"date": stamp.date(), "etf_id": name, "adjusted_close": float(value), "close": float(value), "volume": 100_000, "currency": "EUR"}
            for stamp, value in zip(dates, values)
        )
    return pd.DataFrame(rows)


def test_d10_3_an_unpriced_holding_labels_the_priced_subset_scope() -> None:
    prices = _risk_prices()
    allocation = pd.DataFrame({"etf_id": ["A", "B", "C"], "current_weight": [0.25, 0.25, 0.5]})
    report = build_robust_risk_report(prices, allocation, bootstrap_reps=40, block_size=5)
    assert report["portfolio"]["unpriced_instruments"] == ["C"]
    assert report["bootstrap"]["scope"] == "priced_subset" and report["bootstrap"]["status"] == "partial"
    assert report["tail_risk"]["scope"] == "priced_subset" and report["tail_risk"]["status"] == "partial"
    assert set(report["regimes"]["scope"]) == {"priced_subset"}
    assert "bootstrap_uncertainty_unavailable" not in report["warnings"]
    full = build_robust_risk_report(prices, _att_allocation(A=0.5, B=0.5), bootstrap_reps=40, block_size=5)
    assert full["bootstrap"]["scope"] == "portfolio" and full["bootstrap"]["status"] == "available"
    assert full["tail_risk"]["scope"] == "portfolio" and full["tail_risk"]["status"] == "available"
    assert set(full["regimes"]["scope"]) == {"portfolio"}
    assert full["model_version"] == "robust_risk.v2" == robust_risk.ROBUST_RISK_MODEL_VERSION
    assert full["diagnostics"]["covariance_basis"] == "weights applied to the log-return covariance (linear approximation)"


def test_d13_1_the_portfolio_log_return_is_the_log_of_the_mix_of_simple_returns() -> None:
    clean = pd.DataFrame({"A": [np.log(1.2)], "B": [np.log(0.8)]})
    result = robust_risk._portfolio_log_returns(clean, np.array([0.5, 0.5]))
    assert float(result.iloc[0]) == pytest.approx(0.0, abs=1e-12)
    tail = robust_risk._tail_risk_report(
        pd.DataFrame({"A": [np.log(1.2)] * 20, "B": [np.log(0.8)] * 20}), pd.Series({"A": 0.5, "B": 0.5}), pd.DataFrame(), None
    )["portfolio"]
    assert tail["return_quantile_05"] == pytest.approx(0.0, abs=1e-12)


def test_d13_2_a_one_asset_portfolio_keeps_its_regime_and_forecast_values() -> None:
    returns = _return_frame(np.random.default_rng(5).normal(0.0003, 0.01, 90))
    weights = pd.Series({"A": 1.0})
    series = returns["A"]
    market_abs = series.abs()
    stress = market_abs >= float(market_abs.median())
    regimes = robust_risk._regime_report(returns, weights).set_index("regime")
    assert regimes.loc["stress", "portfolio_vol_ann"] == pytest.approx(float(series[stress].std(ddof=1) * np.sqrt(252.0)), rel=1e-12)
    assert regimes.loc["calm", "portfolio_vol_ann"] == pytest.approx(float(series[~stress].std(ddof=1) * np.sqrt(252.0)), rel=1e-12)
    from etf_cockpit.models.volatility_models import gjr_garch_variance_forecast

    forecast = gjr_garch_variance_forecast(series, robust_risk.VOLATILITY_FORECAST_HORIZON)
    finite = bool(np.isfinite(forecast.variance))
    expected = float(np.sqrt(forecast.variance * 252.0 / robust_risk.VOLATILITY_FORECAST_HORIZON)) if finite else None
    result = robust_risk._volatility_forecast(returns, weights, {})
    assert result["status"] == forecast.status
    assert (result["annualised_volatility"] is None) == (expected is None)
    if expected is not None:
        # The GJR-GARCH fit is a numerical optimum: two fits of the same series differ on Linux at about 1e-8 relative.
        assert result["annualised_volatility"] == pytest.approx(expected, rel=1e-6)


def _return_frame(values) -> pd.DataFrame:
    return pd.DataFrame({"A": np.asarray(values, dtype=float)}, index=pd.bdate_range("2025-01-01", periods=len(values)))


def _liquidity_inputs(currencies: dict[str, str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    dates = pd.bdate_range("2025-01-01", periods=5)
    rows = [
        {"date": stamp, "etf_id": name, "adjusted_close": 50.0, "close": 50.0, "volume": 1_000_000.0, "currency": currency}
        for name, currency in currencies.items()
        for stamp in dates
    ]
    returns = pd.DataFrame(0.001, index=dates, columns=list(currencies))
    return pd.DataFrame(rows), returns


def test_d16_1_a_holding_not_quoted_in_eur_makes_the_liquidity_proxy_unavailable() -> None:
    prices, returns = _liquidity_inputs({"A": "EUR", "B": "GBp"})
    result = robust_risk._liquidity_adjusted_risk(prices, None, returns, np.array([0.5, 0.5]))
    assert result["status"] == "unavailable"
    assert result["message"] == "The liquidity proxy needs traded value in EUR; other quote currencies: B."
    no_currency = robust_risk._liquidity_adjusted_risk(prices.drop(columns=["currency"]), None, returns, np.array([0.5, 0.5]))
    assert no_currency["status"] == "unavailable"
    assert "other quote currencies: A, B." in no_currency["message"]


def test_d16_2_eur_holdings_keep_the_present_multiplier() -> None:
    prices, returns = _liquidity_inputs({"A": "EUR", "B": "EUR"})
    result = robust_risk._liquidity_adjusted_risk(prices, None, returns, np.array([0.5, 0.5]))
    pressure = 0.5 / (50.0 * 1_000_000.0)
    assert result["status"] == "available"
    assert result["multiplier"] == pytest.approx(float(np.sqrt(1.0 + pressure * 10_000.0)), rel=1e-12)
    assert result["method"] == "sqrt(1 + mean(participation of a EUR 10,000 portfolio in average traded value))"


def test_f03_1_tail_report_uses_the_exact_tail_mass_on_simple_returns() -> None:
    logs = [np.log(0.5)] + [np.log(0.9)] * 19 + [np.log(1.01)] * 80
    tail = robust_risk._tail_risk_report(_return_frame(logs), pd.Series({"A": 1.0}), pd.DataFrame(), None)["portfolio"]
    assert robust_risk.ROBUST_RISK_MODEL_VERSION == "robust_risk.v2"
    assert tail["expected_shortfall_95"] == pytest.approx(0.18, abs=1e-9)
    assert tail["var_95"] == pytest.approx(0.10, abs=1e-9)
    assert tail["tail_return_basis"] == "simple_daily_return"
    assert tail["expected_shortfall_method"] == "exact_discrete_tail_mass"


def test_f03_2_one_tenth_loss_ties_do_not_add_mass() -> None:
    logs = [np.log(0.5)] + [np.log(0.9)] * 9 + [0.0] * 90
    tail = robust_risk._tail_risk_report(_return_frame(logs), pd.Series({"A": 1.0}), pd.DataFrame(), None)["portfolio"]
    assert tail["expected_shortfall_95"] == pytest.approx(0.18, abs=1e-9)


def test_f03_3_expected_shortfall_gives_the_remaining_fractional_mass_to_the_crossing_observation() -> None:
    five_losses = [-0.2] * 5 + [0.0] * 96
    assert robust_risk.expected_shortfall(five_losses) == pytest.approx(-0.1980198, abs=1e-7)
    assert robust_risk.expected_shortfall(five_losses * 2) == pytest.approx(-0.1980198, abs=1e-7)
    assert robust_risk.expected_shortfall([-0.1] * 5 + [0.0] * 96) == pytest.approx(-0.0990099, abs=1e-7)


# --- T-D18: cost estimates (D16-3, D16-4, D18-1, D18-2, D19-1, D20-1, D20-2, D21-1) --------------------------

from dataclasses import asdict  # noqa: E402

from etf_cockpit.core.config import load_config  # noqa: E402
from etf_cockpit.portfolio.costs import EVIDENCE_BROKER_FILL, estimate_execution_cost, estimate_rebalance_cost  # noqa: E402


def _cost_config():
    config = load_config()
    config.costs.cost_model.fx_conversion_bps = 25.0
    return config


def _without_labels(estimate) -> dict[str, object]:
    values = asdict(estimate)
    values.pop("assumptions")
    return values


def test_d16_3_composition_capacity_is_the_binding_order() -> None:
    config = load_config()
    limit = config.costs.cost_model.max_participation_rate
    advs = {"AAA": 10_000.0 / limit, "BBB": 200_000.0 / limit}
    estimate = estimate_rebalance_cost(config, 100_000.0, {"AAA": 0.5, "BBB": 0.5}, adv_eur_by_instrument=advs)
    assert estimate.capacity_eur == pytest.approx(210_000.0, rel=1e-9)
    assert estimate.composition_capacity_eur == pytest.approx(20_000.0, rel=1e-9)
    assert estimate.capacity_exceeded_instruments == ("AAA",)
    assert estimate.capacity_unknown_instruments == ()


def test_d16_4_an_order_without_adv_has_no_composition_capacity() -> None:
    config = load_config()
    estimate = estimate_rebalance_cost(config, 100_000.0, {"AAA": 0.5})
    assert estimate.composition_capacity_eur is None
    assert estimate.capacity_unknown_instruments == ("AAA",)


@pytest.mark.parametrize("bad", [float("nan"), -5.0, True])
def test_d18_1_an_invalid_fx_override_is_ignored_and_labelled(bad: object) -> None:
    config = _cost_config()
    baseline = estimate_execution_cost(config, "AAA", 10_000.0, fx_bps=None)
    estimate = estimate_execution_cost(config, "AAA", 10_000.0, fx_bps=bad)  # type: ignore[arg-type]
    assert _without_labels(estimate) == _without_labels(baseline)
    assert "invalid_fx_ignored" in estimate.assumptions
    assert "invalid_fx_ignored" not in baseline.assumptions
    gap = estimate_execution_cost(config, "AAA", 10_000.0, gap_bps=bad)  # type: ignore[arg-type]
    assert _without_labels(gap) == _without_labels(baseline)
    assert "invalid_gap_ignored" in gap.assumptions


def test_d18_2_a_zero_fx_override_is_a_real_override() -> None:
    config = _cost_config()
    zero = estimate_execution_cost(config, "AAA", 10_000.0, fx_bps=0.0)
    assert zero.fx_bps == 0.0
    assert "invalid_fx_ignored" not in zero.assumptions
    assert zero.total_cost_eur < estimate_execution_cost(config, "AAA", 10_000.0).total_cost_eur


def test_d19_1_a_negative_weight_change_is_a_sell() -> None:
    config = load_config()
    sell = estimate_rebalance_cost(config, 100_000.0, {"AAA": -0.10}).estimates[0]
    buy = estimate_rebalance_cost(config, 100_000.0, {"AAA": 0.10}).estimates[0]
    assert sell.side == "sell" and buy.side == "buy"
    assert sell.order_value_eur == pytest.approx(10_000.0)
    assert "side=sell" in sell.assumptions
    assert sell.total_cost_eur == pytest.approx(buy.total_cost_eur)


@pytest.mark.parametrize("bad", [-1.0, float("nan"), True])
def test_d20_1_an_invalid_stress_multiplier_is_ignored_and_labelled(bad: object) -> None:
    config = load_config()
    baseline = estimate_execution_cost(config, "AAA", 10_000.0, stress_multiplier=1.0)
    estimate = estimate_execution_cost(config, "AAA", 10_000.0, stress_multiplier=bad)  # type: ignore[arg-type]
    assert _without_labels(estimate) == _without_labels(baseline)
    assert "invalid_stress_multiplier_ignored" in estimate.assumptions


def test_d20_2_a_cost_relief_scenario_is_labelled_and_blocks_alpha_claims() -> None:
    config = load_config()
    calibration = {
        "evidence_class": EVIDENCE_BROKER_FILL, "spread_bps": 3.0, "slippage_bps": 2.0,
        "sample_count": 25, "source_authority": "imported_broker_fills",
    }
    normal = estimate_execution_cost(config, "AAA", 10_000.0, adv_eur=1e6, daily_volatility=0.01, calibration=calibration)
    relief = estimate_execution_cost(config, "AAA", 10_000.0, adv_eur=1e6, daily_volatility=0.01, calibration=calibration, stress_multiplier=0.75)
    assert normal.precise_alpha_claims_blocked is False
    assert relief.precise_alpha_claims_blocked is True
    assert "cost_relief_scenario_not_net_alpha_evidence" in relief.assumptions
    assert "cost_relief_scenario_not_net_alpha_evidence" not in normal.assumptions
    assert relief.total_cost_eur < normal.total_cost_eur
    assert "invalid_stress_multiplier_ignored" not in relief.assumptions


def test_d21_1_the_estimate_id_separates_side_evidence_and_data_quality() -> None:
    config = load_config()
    calibration = {
        "evidence_class": EVIDENCE_BROKER_FILL, "spread_bps": 8.0, "slippage_bps": 5.0,
        "sample_count": 25, "source_authority": "imported_broker_fills",
    }
    plain = estimate_execution_cost(config, "AAA", 10_000.0, adv_eur=1e6, daily_volatility=0.01)
    calibrated = estimate_execution_cost(config, "AAA", 10_000.0, adv_eur=1e6, daily_volatility=0.01, calibration=calibration)
    assert plain.total_cost_eur == pytest.approx(calibrated.total_cost_eur)
    assert plain.estimate_id != calibrated.estimate_id
    sell = estimate_execution_cost(config, "AAA", -10_000.0, adv_eur=1e6, daily_volatility=0.01)
    assert sell.estimate_id != plain.estimate_id
    assert estimate_execution_cost(config, "AAA", 10_000.0, adv_eur=1e6, daily_volatility=0.01).estimate_id == plain.estimate_id


# ---------------------------------------------------------------------------------------------------------------
# T-F06a, T-K13, T-D12, T-F04
# ---------------------------------------------------------------------------------------------------------------
from etf_cockpit.portfolio import factor_risk  # noqa: E402
from etf_cockpit.portfolio.expected_returns import equilibrium_returns  # noqa: E402
from etf_cockpit.portfolio.risk_analytics import drawdown_contribution  # noqa: E402
from etf_cockpit.portfolio.valuation import SNAPSHOT_COLUMNS, expected_session_dates  # noqa: E402


def _size_rows(allocation: pd.DataFrame) -> pd.DataFrame:
    exposures = factor_risk.build_factor_exposures(allocation)
    return exposures[exposures["factor"] == "size"].set_index("instrument_id")


def test_f06_1_size_reads_the_issuer_capitalisation_and_never_the_position_value() -> None:
    allocation = pd.DataFrame(
        {
            "etf_id": ["SMALLPOS", "BIGPOS", "MIDPOS"],
            "market_value_eur": [1000.0, 10000.0, 5000.0],
            "issuer_market_cap_eur": [500e9, 500e6, 5e9],
        }
    )
    size = _size_rows(allocation)
    for etf_id, capitalisation in (("SMALLPOS", 500e9), ("BIGPOS", 500e6), ("MIDPOS", 5e9)):
        assert size.loc[etf_id, "raw_value"] == pytest.approx(float(np.log1p(capitalisation)))
        assert size.loc[etf_id, "source"] == "issuer_market_capitalisation"
    assert size["exposure"].idxmax() == "SMALLPOS"
    without = _size_rows(allocation.drop(columns=["issuer_market_cap_eur"]))
    assert without["raw_value"].isna().all()
    assert (without["source"] == "unavailable").all()
    assert (without["coverage"] == 0.0).all()


def test_f06_3_factor_model_version_is_v2() -> None:
    assert factor_risk.FACTOR_MODEL_VERSION == "factor_risk.v2"


def _mwr_snapshots(dates: pd.DatetimeIndex, values: list[float], external: list[float]) -> pd.DataFrame:
    rows = {
        "date": list(dates),
        "cash_value": [0.0] * len(dates),
        "securities_value": values,
        "total_value": values,
        "external_flow": external,
        "invested_capital": [float("nan")] * len(dates),
        "dividends": [0.0] * len(dates),
        "coupons": [0.0] * len(dates),
        "fees": [0.0] * len(dates),
        "taxes": [0.0] * len(dates),
        "investment_pnl": [float("nan")] * len(dates),
        "period_return": [float("nan")] * len(dates),
        "valuation_status": ["available"] * len(dates),
        "flow_status": ["available"] * len(dates),
        "availability_evidence": ["timestamped"] * len(dates),
        "missing_reasons": [""] * len(dates),
        "execution_allowed": [False] * len(dates),
    }
    assert set(rows) == set(SNAPSHOT_COLUMNS)
    return pd.DataFrame(rows)


def test_k13_1_the_solver_decides_when_the_flows_change_sign_more_than_once() -> None:
    dates = pd.bdate_range("2026-01-05", periods=5)
    snapshots = _mwr_snapshots(dates, [1000.0, 1210.0, 1120.0, 1330.0, 1340.0], [0.0, 200.0, -100.0, 200.0, 0.0])
    result = calculate_money_weighted_return(snapshots)
    assert result["method"] == "xirr_deannualized_period_return"
    assert result["value"] == pytest.approx(0.034808500063, abs=1e-9)
    assert result["annualized_xirr"] == pytest.approx(21.697281901, abs=1e-6)


def test_k13_2_three_roots_keep_the_modified_dietz_fallback() -> None:
    dates = expected_session_dates("2021-03-01", "2024-02-29")
    values = [1000.0] * (len(dates) - 1) + [1716.0]
    external = [0.0] * len(dates)
    for day, flow in (("2022-03-01", -3600.0), ("2023-03-01", 4310.0)):
        external[list(dates).index(pd.Timestamp(day))] = flow
    result = calculate_money_weighted_return(_mwr_snapshots(dates, values, external))
    assert result["method"] == "modified_dietz_fallback"
    assert result["annualized_xirr"] is None


def test_d12_1_the_drawdown_table_says_that_it_is_a_weighted_own_peak_figure() -> None:
    allocation = pd.DataFrame({"etf_id": ["A", "B"], "name": ["A", "B"], "current_weight": [0.5, 0.5]})
    latest = pd.DataFrame(
        {"etf_id": ["A", "B"], "drawdown_current": [-0.3333333, 0.0], "drawdown_60d_max": [-0.4, -0.5], "vol_60d_ann": [0.2, 0.3]}
    )
    result = drawdown_contribution(allocation, latest)
    assert result.attrs["status"] == "available"
    assert result.attrs["basis"] == "weight x drawdown from the instrument's own peak; not a split of the portfolio drawdown"
    assert list(result.columns) == [
        "etf_id", "name", "current_weight", "drawdown_current", "drawdown_60d_max", "vol_60d_ann", "drawdown_contribution", "risk_share",
    ]


def _scaled_equilibrium(scale: float, rho: float) -> pd.Series:
    ids = ["A", "B"]
    covariance = pd.DataFrame(scale * np.array([[1.0, rho], [rho, 1.0]]), index=ids, columns=ids)
    return equilibrium_returns(covariance, pd.Series([0.5, 0.5], index=ids))


def test_f04_1_a_small_covariance_that_is_not_psd_is_rejected() -> None:
    ids = ["A", "B"]
    covariance = pd.DataFrame([[1e-9, 2e-9], [2e-9, 1e-9]], index=ids, columns=ids)
    with pytest.raises(ValueError, match="covariance must be positive semidefinite"):
        equilibrium_returns(covariance, pd.Series([0.5, 0.5], index=ids))


@pytest.mark.parametrize("scale", [1e-12, 1.0, 1e12])
def test_f04_2_the_answer_does_not_depend_on_the_scale_of_the_matrix(scale: float) -> None:
    accepted = _scaled_equilibrium(scale, 1.0)
    assert float(accepted.iloc[0]) / scale == pytest.approx(_scaled_equilibrium(1.0, 1.0).iloc[0], rel=1e-9)
    with pytest.raises(ValueError, match="positive semidefinite"):
        _scaled_equilibrium(scale, 2.0)


@pytest.mark.parametrize("scale", [1e-12, 1.0, 1e12])
def test_f04_3_the_psd_boundary_is_relative_to_the_largest_entry(scale: float) -> None:
    _scaled_equilibrium(scale, 1.0 + 5e-9)
    with pytest.raises(ValueError, match="positive semidefinite"):
        _scaled_equilibrium(scale, 1.0 + 2e-8)


# ---- T-F07a ----------------------------------------------------------------------------------------------------

from etf_cockpit.portfolio.risk_analytics import _limit_row, exposure_limit_report, underlying_holdings_exposure  # noqa: E402


def _lookthrough_rows(etf: str, date: str, parts: list[tuple[object, object, str]]) -> list[dict[str, object]]:
    return [{"etf_id": etf, "as_of_date": date, "holding_id": hid, "weight": weight, "sector": sector} for hid, weight, sector in parts]


def test_f07_1_an_exact_repeat_of_one_constituent_row_counts_once() -> None:
    holdings = pd.DataFrame(_lookthrough_rows("A", "2025-02-01", [("X", 0.2, "Tech"), ("X", 0.2, "Tech")]))
    allocation = pd.DataFrame({"etf_id": ["A"], "current_weight": [0.5], "target_weight": [0.5]})
    result = underlying_holdings_exposure(allocation, holdings, "sector")
    assert float(result.loc[result["sector"] == "Tech", "current_weight"].iloc[0]) == pytest.approx(0.1, abs=1e-12)
    assert factor_risk._lookthrough_map(holdings)["A"]["industry"]["Tech"] == pytest.approx(0.2, abs=1e-12)


def test_f07_2_a_snapshot_with_an_invalid_weight_or_duplicate_is_rejected_not_repaired() -> None:
    rows = (
        _lookthrough_rows("F", "2025-02-01", [("X", 0.2, "FSec"), ("X", 0.3, "FSec")])
        + _lookthrough_rows("G", "2025-02-01", [("Y", float("nan"), "GSec"), ("Z", 0.2, "GSec")])
        + _lookthrough_rows("H", "2025-02-01", [("P", 0.7, "HSec"), ("Q", 0.4, "HSec")])
        + _lookthrough_rows("K", "2025-01-01", [("O", 0.6, "OldSec")])
        + _lookthrough_rows("K", "2025-02-01", [("N", 0.5, "NewSec")])
    )
    holdings = pd.DataFrame(rows)
    kept, rejected = factor_risk.validated_lookthrough(holdings)
    assert rejected == {
        "F": "conflicting_duplicate_constituent",
        "G": "invalid_weight",
        "H": "weights_exceed_100_percent",
    }
    assert set(kept["etf_id"]) == {"K"}
    assert set(kept["sector"]) == {"NewSec"}
    allocation = pd.DataFrame({"etf_id": list("FGHK"), "current_weight": [0.25] * 4, "target_weight": [0.25] * 4})
    exposure = underlying_holdings_exposure(allocation, holdings, "sector")
    assert list(exposure["sector"]) == ["NewSec"]
    assert set(factor_risk._lookthrough_map(holdings)) == {"K"}


@pytest.mark.parametrize(
    ("current", "limit", "status"),
    [
        (float("nan"), 0.3, "unavailable"),
        (0.5, float("nan"), "unavailable"),
        (-0.1, 0.3, "unavailable"),
        (0.31, 0.3, "breach"),
        (0.28, 0.3, "watch"),
        (0.2, 0.3, "ok"),
        (0.2, None, "info"),
        (float("nan"), None, "unavailable"),
    ],
)
def test_f07_3_a_limit_row_with_an_invalid_input_is_unavailable(current: float, limit: float | None, status: str) -> None:
    assert _limit_row("etf", "A", current, limit)["status"] == status


def test_f07_4_a_missing_weight_makes_its_limit_rows_unavailable_and_they_sort_first() -> None:
    allocation = pd.DataFrame(
        {
            "etf_id": ["A", "B", "C", "D"],
            "current_weight": [None, 0.1, 0.2, float("nan")],
            "max_weight": [0.5, 0.5, 0.5, 0.5],
            "sector": ["S0", "S1", "S2", "S2"],
        }
    )
    report = exposure_limit_report(load_config(), allocation)
    etf = report[report["risk_type"] == "etf"].set_index("bucket")
    assert etf.loc["A", "status"] == "unavailable"
    assert etf.loc["D", "status"] == "unavailable"
    assert etf.loc["B", "status"] == "ok"
    sector = report[report["risk_type"] == "sector"].set_index("bucket")
    assert sector.loc["S2", "status"] == "unavailable"  # members 0.2 and NaN
    assert sector.loc["S1", "status"] == "ok"
    unavailable = int((report["status"] == "unavailable").sum())
    assert list(report["status"].iloc[:unavailable]) == ["unavailable"] * unavailable


# ---- T-G01 ----------------------------------------------------------------------------------------------------

from etf_cockpit.portfolio.benchmark_relative_diagnostics import (  # noqa: E402
    canonical_report_hash,
    verify_benchmark_relative_report_against_evidence,
)


def _sealed(report, **changes):
    changed = replace(report, **changes)
    return replace(changed, report_hash=canonical_report_hash(changed))


def _partial_country():
    return _build([*_complete()[:3], _evidence("country", "US", 0.008, coverage=0.5), *_complete()[4:]])


def _with_dimension(report, name: str, **changes):
    dimensions = tuple(replace(item, **changes) if item.dimension == name else item for item in report.dimensions)
    return replace(report, dimensions=dimensions)


def test_g01_1_a_forged_status_confidence_or_coverage_with_a_new_hash_is_rejected() -> None:
    report = _partial_country()
    assert (report.status, report.confidence) == ("partial", "limited")
    assert report.coverage == pytest.approx((5 + 0.5) / 6)
    forged = _with_dimension(report, "country", status="available", coverage=1.0)
    forged = _sealed(
        forged,
        status="available",
        confidence="high",
        coverage=1.0,
        limitations=tuple(item for item in report.limitations if item != "country_coverage_partial"),
    )
    with pytest.raises(BenchmarkDiagnosticsError):
        verify_benchmark_relative_report(forged)
    for field, value in (
        ("status", "available"),
        ("confidence", "high"),
        ("coverage", 1.0),
        ("limitations", tuple(item for item in report.limitations if item != "country_coverage_partial")),
        ("uncertainty", ("forged",)),
    ):
        with pytest.raises(BenchmarkDiagnosticsError, match="derived field"):
            verify_benchmark_relative_report(_sealed(report, **{field: value}))


@pytest.mark.parametrize("change", [{"status": "available"}, {"unresolved_weight": 0.3}, {"limitations": ("forged",)}])
def test_g01_2_a_dimension_that_does_not_follow_from_its_contributions_is_rejected(change: dict[str, object]) -> None:
    forged = _sealed(_with_dimension(_partial_country(), "country", **change))
    with pytest.raises(BenchmarkDiagnosticsError, match="dimension status"):
        verify_benchmark_relative_report(forged)


@pytest.mark.parametrize("field", ["known_at", "effective_at"])
def test_g01_3_nested_evidence_after_the_cutoff_is_rejected(field: str) -> None:
    report = _build()
    first = report.dimensions[0]
    late = replace(first.contributions[0], **{field: "2025-02-05T00:00:01Z"})
    forged = _sealed(_with_dimension(report, first.dimension, contributions=(late, *first.contributions[1:])))
    with pytest.raises(BenchmarkDiagnosticsError, match="later than the cut-off"):
        verify_benchmark_relative_report(forged)
    row = {**dict(report.source_evidence[0]), field: "2025-02-05T00:00:01Z"}
    forged = _sealed(report, source_evidence=(row, *report.source_evidence[1:]))
    with pytest.raises(BenchmarkDiagnosticsError, match="later than the cut-off"):
        verify_benchmark_relative_report(forged)


def test_g01_4_the_residual_has_exactly_one_source_row() -> None:
    report = _build()
    assert report.residual == pytest.approx(0.002)
    without = tuple(row for row in report.source_evidence if row["dimension"] != "residual")
    with pytest.raises(BenchmarkDiagnosticsError, match="exactly one source row"):
        verify_benchmark_relative_report(_sealed(report, source_evidence=without))
    no_residual = _build([row for row in _complete() if row.dimension != "residual"])
    assert no_residual.residual is None
    residual_row = next(row for row in report.source_evidence if row["dimension"] == "residual")
    with pytest.raises(BenchmarkDiagnosticsError, match="exactly one source row"):
        verify_benchmark_relative_report(_sealed(no_residual, source_evidence=(*no_residual.source_evidence, residual_row)))


def test_g01_5_the_report_tolerance_is_in_range() -> None:
    report = _build()
    for tolerance in (1.0, 0.0):
        with pytest.raises(BenchmarkDiagnosticsError, match="tolerance"):
            verify_benchmark_relative_report(_sealed(report, reconciliation_tolerance=tolerance))
    edge = build_benchmark_relative_report(
        portfolio_id="P1",
        benchmark_id="B1",
        cutoff_at=CUTOFF,
        returns=[_return("portfolio", "P1", 0.04), _return("benchmark", "B1", 0.03)],
        evidence=_complete(),
        tolerance=1e-8,
    )
    assert verify_benchmark_relative_report(edge) is True


def test_g01_6_the_evidence_verifier_rebuilds_the_report_from_the_supplied_evidence() -> None:
    returns = [_return("portfolio", "P1", 0.04), _return("benchmark", "B1", 0.03)]
    report = _build(returns=returns)
    assert report.model_version == "benchmark-relative-diagnostics-v2"
    assert verify_benchmark_relative_report_against_evidence(report, returns=returns, evidence=_complete()) is True
    changed = _complete()
    changed[0] = replace(changed[0], contribution=changed[0].contribution + 1e-6)
    with pytest.raises(BenchmarkDiagnosticsError, match="rebuild"):
        verify_benchmark_relative_report_against_evidence(report, returns=returns, evidence=changed)
    half = [_return("portfolio", "P1", 0.04, coverage=0.5), _return("benchmark", "B1", 0.03)]
    with pytest.raises(BenchmarkDiagnosticsError, match="rebuild"):
        verify_benchmark_relative_report_against_evidence(report, returns=half, evidence=_complete())


def test_g01_7_every_report_that_the_builder_makes_passes_the_verifier() -> None:
    not_reconciled = [*_complete()[:5], _evidence("factor", "Momentum", 0.006), _complete()[6]]
    reports = [
        _build(),
        _partial_country(),
        _build([row for row in _complete() if row.dimension != "residual"]),
        _build(not_reconciled),
    ]
    assert [report.status for report in reports] == ["available", "partial", "partial", "partial"]
    assert "contributions_do_not_reconcile" in reports[3].limitations
    for report in reports:
        assert verify_benchmark_relative_report(report) is True


# T-F05a
def _equilibrium_with_delta(delta: float) -> pd.Series:
    return equilibrium_returns(pd.DataFrame([[4.0]], index=["A"], columns=["A"]), pd.Series([1.0], index=["A"]), risk_aversion=delta)


def test_f05_1_non_finite_equilibrium_returns_are_rejected() -> None:
    with pytest.raises(ValueError, match="equilibrium returns are non-finite"):
        _equilibrium_with_delta(1e308)
    assert float(_equilibrium_with_delta(4e307).iloc[0]) == pytest.approx(1.6e308, rel=1e-12)
    with pytest.raises(ValueError, match="equilibrium returns are non-finite"):
        _equilibrium_with_delta(5e307)


# ---------------------------------------------------------------------------------------------------------------
# T-E02, T-E13, T-K14b, T-L08b
# ---------------------------------------------------------------------------------------------------------------
import itertools  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from etf_cockpit.validation.inference import circular_block_index  # noqa: E402


def _resample_means(values: np.ndarray, block: int, starts_range: range) -> np.ndarray:
    return np.array(
        [values[circular_block_index(np.array(starts), len(values), block)].mean() for starts in itertools.product(starts_range, repeat=-(-len(values) // block))]
    )


def test_e02_1_the_circular_draw_centres_the_null_and_the_non_circular_draw_does_not() -> None:
    # T-E02 (REAUDIT-013): a pin of the circular helper; it holds before and after the change.
    x = np.array([-0.12, 0.06, 0.06, 0.06, 0.06, -0.12])
    circular = _resample_means(x, 3, range(6))
    assert len(circular) == 36
    assert circular.mean() == pytest.approx(0.0, abs=1e-12)
    assert circular.min() == pytest.approx(-0.06, abs=1e-12)
    assert int(np.isclose(circular, -0.06).sum()) == 4
    assert np.quantile(circular, 0.05) == pytest.approx(-0.06, abs=1e-12)
    non_circular = _resample_means(x, 3, range(4))
    assert non_circular.mean() == pytest.approx(0.03, abs=1e-12)
    assert np.quantile(non_circular, 0.05) == pytest.approx(0.0, abs=1e-12)
    y = np.array([10.0, 0.0, 0.0, 10.0])
    assert _resample_means(y, 2, range(4)).mean() == pytest.approx(5.0, abs=1e-12)
    assert _resample_means(y, 2, range(3)).mean() == pytest.approx(3.333333, abs=1e-6)


def test_e02_2_the_volatility_bootstrap_draws_circular_blocks() -> None:
    rng = np.random.default_rng(3)
    returns = pd.DataFrame(rng.normal(0.0, 0.01, size=(30, 2)), columns=["A", "B"])
    weights = pd.Series({"A": 0.6, "B": 0.4})
    result = robust_risk._bootstrap_uncertainty(returns, weights, block_size=10, repetitions=50, seed=7)
    draw = np.random.default_rng(7)
    vector = weights.to_numpy(float)
    expected = []
    for _ in range(50):
        starts = draw.integers(0, 30, size=3)
        sample = returns.iloc[circular_block_index(starts, 30, 10)]
        expected.append(float(np.sqrt(max(0.0, vector @ (sample.cov().to_numpy(float) * robust_risk.ANNUALISATION_FACTOR) @ vector))))
    assert result["status"] == "available"
    assert result["mean"] == pytest.approx(float(np.mean(expected)), rel=1e-12, abs=1e-12)


# --- T-E13: paper-bot interval -------------------------------------------------------------------------------
from etf_cockpit.portfolio import paper_bots_execution as _execution  # noqa: E402
from etf_cockpit.portfolio.paper_bots_report import UNCONFIRMED_LABEL, _uncertainty  # noqa: E402

SERIES_G = [0.010, 0.022, 0.004, 0.018, 0.027, 0.013, -0.004, 0.006, -0.009, 0.011, 0.019, 0.003]
SERIES_G2 = [0.014, 0.019, 0.011, 0.006, 0.012, 0.021, 0.025, 0.016, 0.009, 0.004, 0.010, 0.018]


def _paired_months(excess: list[float]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Daily snapshots whose complete calendar months have the paired relative returns ``excess`` (partial first and last month)."""

    months = pd.period_range("2026-01", periods=len(excess) + 2, freq="M")
    strategy: list[tuple[pd.Timestamp, float]] = []
    benchmark: list[tuple[pd.Timestamp, float]] = []
    for month, value in zip(months, [0.0, *excess, 0.0]):
        days = pd.bdate_range(month.start_time, month.end_time)
        daily = (1.0 + value) ** (1.0 / len(days)) - 1.0
        strategy += [(day, daily) for day in days]
        benchmark += [(day, 0.0) for day in days]
    return (
        pd.DataFrame(strategy, columns=["date", "period_return"]),
        pd.DataFrame(benchmark, columns=["date", "period_return"]),
    )


def _paper_config(minimum_months: int | None = None) -> dict:
    config = _execution.load_execution_config()[1]
    if minimum_months is not None:
        config = {**config, "uncertainty": {**config["uncertainty"], "minimum_months": minimum_months}}
    return config


def test_e13_1_the_interval_uses_the_canonical_standard_error() -> None:
    confirmed = _uncertainty(*_paired_months(SERIES_G), _paper_config())
    assert confirmed["status"] == "available" and confirmed["months"] == 12
    assert confirmed["lower"] == pytest.approx(0.001522157974, abs=1e-8)
    assert confirmed["upper"] == pytest.approx(0.018477842026, abs=1e-8)
    assert confirmed["standard_error"] == pytest.approx(0.003638768293, abs=1e-9)
    assert confirmed["verdict"] == "Advantage confirmed at the interval level (not proof of skill)"
    unconfirmed = _uncertainty(*_paired_months(SERIES_G2), _paper_config())
    assert unconfirmed["lower"] == pytest.approx(-0.000257153923, abs=1e-8)
    assert unconfirmed["upper"] == pytest.approx(0.027757153923, abs=1e-8)
    assert unconfirmed["verdict"] == UNCONFIRMED_LABEL


def test_e13_2_the_result_names_the_interval_and_the_retrospective_bands() -> None:
    from etf_cockpit.portfolio.paper_bots_report import _t_value

    result = _uncertainty(*_paired_months(SERIES_G), _paper_config())
    assert result["interval"] == "two_sided"
    assert result["standard_error_basis"] == "ar1_adjusted_student_t"
    assert result["bands_basis"] == "retrospective_pointwise_full_sample_volatility_independent_months_not_a_forecast"
    # The band numbers keep the independent-months formula of the present report.
    logs = np.log1p(np.array(SERIES_G))
    critical = _t_value(len(logs) - 1, float(_paper_config()["uncertainty"]["confidence"]))
    deviation = float(logs.std(ddof=1))
    cumulative = np.cumsum(logs)
    assert len(result["bands"]) == 12
    for index, band in enumerate(result["bands"], start=1):
        half = critical * deviation * np.sqrt(index)
        assert band["relative_wealth"] == pytest.approx(np.expm1(cumulative[index - 1]), abs=1e-12)
        assert band["lower"] == pytest.approx(np.expm1(cumulative[index - 1] - half), abs=1e-12)
        assert band["upper"] == pytest.approx(np.expm1(cumulative[index - 1] + half), abs=1e-12)


def test_e13_3_fewer_than_nine_complete_months_have_no_interval() -> None:
    result = _uncertainty(*_paired_months(SERIES_G[:8]), _paper_config(6))
    assert result["status"] == "unavailable"
    assert result["reason"] == "Only 8 complete calendar months; at least 9 are needed."
    assert result["lower"] is None and result["upper"] is None
    assert result["verdict"] == UNCONFIRMED_LABEL


# --- T-K14b: replay report and attribution ----------------------------------------------------------------------
from tests.test_paper_bots_execution import _allow, _book, _exec_config, _history_with_columns  # noqa: E402
from tests.test_paper_bots import _rows as _bot_rows  # noqa: E402
from etf_cockpit.data.replay_membership import ListingHistory  # noqa: E402
from tests._pit_listing import SYNTHETIC_IDS, listed_since  # noqa: E402


@pytest.mark.usefixtures("readiness_pass")
def test_k14_1_the_replay_report_reads_the_prices_under_the_reconstructed_rule(tmp_path, monkeypatch) -> None:
    history_of_listings = listed_since([*(item.id for item in load_config().universe.etfs), *SYNTHETIC_IDS])
    monkeypatch.setattr(ListingHistory, "from_root", classmethod(lambda cls, _root, **_: history_of_listings))
    from etf_cockpit.portfolio.paper_bots_replay import run_historical_replay
    from etf_cockpit.portfolio.paper_bots_report import build_track_report

    october = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)
    november = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)
    history = _history_with_columns(_bot_rows(october) + _bot_rows(november, run_id="score-run-nov", snapshot="b"))
    as_of = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    config = _exec_config()
    replay_track = _execution.replay_track(tmp_path, config)
    _allow(tmp_path, replay_track)
    # The stored bars were fetched long after their session: the strict rule does not see them at the cut-off.
    frame = _book(known_at=as_of)._frame
    stored = frame.drop(columns=[column for column in frame.columns if column.startswith("_")])
    stored["known_at"] = (pd.to_datetime(stored["date"]) + pd.Timedelta(days=400)).dt.tz_localize("UTC").dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    path = tmp_path / _execution.PRICE_FILE_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    stored.to_parquet(path)
    reconstructed = _execution.PriceBook.from_root(tmp_path, reconstructed=True)
    run = run_historical_replay(as_of, root=tmp_path, history=pd.DataFrame(history), price_book=reconstructed, now=as_of)
    assert run.status in {"available", "partial"}, (run.reason, run.warnings)

    explicit = build_track_report(tmp_path, replay_track, config, as_of, price_book=reconstructed)
    default = build_track_report(tmp_path, replay_track, config, as_of)
    assert explicit["status"] in {"available", "partial"}, (explicit.get("reason"), [(bot.get("status"), bot.get("reason")) for bot in explicit.get("bots", [])])
    assert default == explicit


def test_k14_2_weights_above_one_make_the_attribution_unavailable() -> None:
    over = build_performance_attribution(_att_prices(A=[100.0, 110.0, 121.0], B=[100.0, 100.0, 100.0]), _att_allocation(A=0.7, B=0.5))
    assert over["status"] == "unavailable"
    assert over["message"] == "weights sum above 1"
    assert over["time_weighted_return"] is None
    ok = build_performance_attribution(_att_prices(A=[100.0, 110.0, 121.0], B=[100.0, 100.0, 100.0]), _att_allocation(A=0.6, B=0.4))
    assert ok["status"] != "unavailable"
    assert ok["time_weighted_return"] == pytest.approx(1.06 * 1.06 - 1.0, rel=1e-12, abs=1e-12)


# --- T-L08b: risk labels and pins ---------------------------------------------------------------------------------
from test_factor_risk import _fixture as _factor_fixture  # noqa: E402


def test_l08_5_the_factor_fit_reports_its_basis_and_the_rank_of_the_design() -> None:
    prices, allocation, features = _factor_fixture()
    holdings = pd.DataFrame({"instrument_id": allocation["etf_id"], "weight": 1.0, "currency": ["USD"] * 4 + ["EUR"] * 4})
    report = factor_risk.build_factor_risk_report(prices, allocation, features, holdings)
    assert report["status"] in {"available", "partial"}
    selected = report["diagnostics"]["selected_factors"]
    assert {"market", "currency:EUR", "currency:USD"} <= set(selected)
    assert report["diagnostics"]["fit_basis"] == "huber_irls_minimum_norm_model_based_errors"
    assert report["diagnostics"]["design_rank"] == len(selected) - 1
    # No value changes: the fitted values of one date equal those of a direct fit of the same design.
    returns = factor_risk._return_matrix(prices, window=252)
    exposures = report["exposure_matrix"][selected]
    day = sorted(returns.index)[-1]
    ids = [name for name in returns.columns if name in exposures.index]
    design = exposures.loc[ids].to_numpy(float)
    beta, _, _ = factor_risk._robust_fit(design, returns.loc[day, ids].to_numpy(float))
    reported = report["factor_returns"]
    reported = reported[reported["date"] == pd.Timestamp(day).date()].set_index("factor")["factor_return"].reindex(selected).to_numpy(float)
    assert design @ reported == pytest.approx(design @ beta, abs=1e-12)


def test_l08_6_the_ewma_covariance_is_the_weighted_mean_removed_without_a_small_sample_factor() -> None:
    # T-L08b (AUD-034.e): a pin of the documented normalisation (the factor-corrected value would be 0.5).
    value = robust_risk._ewma_covariance(pd.DataFrame({"a": [0.0, 1.0]}), 0.94).iloc[0, 0]
    assert value == pytest.approx(0.94 / 1.94**2, abs=1e-12)
    assert value == pytest.approx(0.249760867255, abs=1e-12)
    assert "1 / (1 - sum" in (robust_risk._ewma_covariance.__doc__ or "")


def test_l08_7_a_duplicate_date_and_instrument_row_fails_closed() -> None:
    # T-L08b (AUD-034.f): a pin.
    from etf_cockpit.portfolio.risk_analytics import return_correlation_matrix

    rows = [
        {"date": "2026-01-02", "etf_id": "A", "adjusted_close": 100.0},
        {"date": "2026-01-02", "etf_id": "A", "adjusted_close": 101.0},
        {"date": "2026-01-02", "etf_id": "B", "adjusted_close": 50.0},
        {"date": "2026-01-05", "etf_id": "A", "adjusted_close": 102.0},
        {"date": "2026-01-05", "etf_id": "B", "adjusted_close": 51.0},
    ]
    with pytest.raises(ValueError):
        return_correlation_matrix(pd.DataFrame(rows), ["A", "B"])


def test_l08_8_a_maturity_known_after_the_cutoff_is_not_in_the_evidence() -> None:
    # T-L08b (AUD-034.g): a pin.
    from etf_cockpit.data.event_calendar import CalendarEvent, events_available_as_of
    from etf_cockpit.portfolio.calendar import build_portfolio_calendar
    from etf_cockpit.portfolio.goals_constraints import _maturity_constraint
    from test_event_calendar import _canonical_row

    event = CalendarEvent(
        event_id="bond-redemption", instrument_id="BOND", event_type="corporate_action", event_date="2026-12-31",
        available_at="2026-07-02T09:00:00+00:00", ingested_at="2026-07-02T09:01:00+00:00", source_id="issuer-calendar",
        source_authority="issuer", source_url="https://example.invalid/events/bond", title="Bond maturity", risk_level="high",
    )
    frame = pd.DataFrame([_canonical_row(event)])
    cutoff = datetime(2026, 6, 30, 23, 59, tzinfo=timezone.utc)
    assert events_available_as_of(frame, cutoff).empty
    assert len(events_available_as_of(frame, datetime(2026, 7, 3, tzinfo=timezone.utc))) == 1
    calendar = build_portfolio_calendar(
        pd.DataFrame([{"instrument_id": "BOND", "quantity": "3", "asset_type": "bond"}]),
        decision_time=cutoff, event_rows=frame, fx_rates=pd.DataFrame(),
    )
    assert not [row for row in calendar["events"] if row["instrument_id"] == "BOND"]
    snapshot = SimpleNamespace(holdings=pd.DataFrame([{"etf_id": "BOND", "asset_type": "bond", "asset_class": "bond"}]))
    analysis = SimpleNamespace(snapshot_binding=SimpleNamespace(as_of="2026-06-30"))
    result = _maturity_constraint(3650, {"BOND": 1.0}, analysis, snapshot, {"calendar": calendar})
    assert result.status == "unavailable"
    assert result.explanation == "point_in_time_maturity_unavailable_for:BOND"
