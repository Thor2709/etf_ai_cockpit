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
