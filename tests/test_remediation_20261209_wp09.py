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
