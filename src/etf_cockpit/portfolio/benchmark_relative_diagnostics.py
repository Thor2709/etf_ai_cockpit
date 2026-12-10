"""Point-in-time benchmark-relative return attribution diagnostics.

The report consumes supplied evidence.  It does not infer causality, prices,
FX conversion, recommendations, or execution authority.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import UTC, datetime
import hashlib
import json
import math
from decimal import Decimal, InvalidOperation
import re
from types import MappingProxyType
from typing import Any, Iterable, Literal, Mapping

import numpy as np
import pandas as pd

from etf_cockpit.portfolio.valuation import calculate_money_weighted_return, link_time_weighted_return

MODEL_VERSION = "benchmark-relative-diagnostics-v2"
DIMENSIONS = (
    "instrument",
    "look_through",
    "sector_theme",
    "country",
    "currency_fx",
    "factor",
)
_ALL_DIMENSIONS = frozenset((*DIMENSIONS, "residual"))
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_AUTHORITY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_TOLERANCE = 1e-12


def _reconciling_sum(relative_return: float, residual: float | None, dimension_sums: list[float]) -> float:
    """The dimension sum with the largest reconciliation gap (first on ties).

    Sector, country, factor and the other dimensions each decompose the same relative return, so each
    must reconcile with the residual on its own; adding them would count the return once per dimension.
    """

    if not dimension_sums:
        return 0.0
    return max(dimension_sums, key=lambda total: abs(relative_return - total - (residual or 0.0)))


class BenchmarkDiagnosticsError(ValueError):
    """Raised when supplied attribution evidence violates the report contract."""


@dataclass(frozen=True, slots=True)
class ReturnObservation:
    metric: Literal["adjusted_return", "total_return"]
    subject_kind: Literal["portfolio", "benchmark"]
    subject_id: str
    currency: str
    frequency: str
    horizon: str
    start_at: str
    end_at: str
    effective_at: str
    known_at: str
    value: float
    source_authority: str
    source_id: str
    source_checksum: str
    coverage: float = 1.0
    revision: int = 0


@dataclass(frozen=True, slots=True)
class AttributionEvidence:
    metric: Literal["relative_return_contribution"]
    dimension: str
    bucket: str
    portfolio_id: str
    benchmark_id: str
    currency: str
    frequency: str
    horizon: str
    start_at: str
    end_at: str
    effective_at: str
    known_at: str
    contribution: float
    source_authority: str
    source_id: str
    source_checksum: str
    coverage: float
    revision: int = 0
    lineage: Literal["direct", "indirect"] = "direct"
    parent_bucket: str | None = None
    unresolved_weight: float = 0.0
    uncertainty: str = ""
    limitations: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Contribution:
    dimension: str
    bucket: str
    contribution: float
    coverage: float
    lineage: str
    parent_bucket: str | None
    unresolved_weight: float
    uncertainty: str
    limitations: tuple[str, ...]
    effective_at: str
    known_at: str
    revision: int
    source_authority: str
    source_id: str
    source_checksum: str


@dataclass(frozen=True, slots=True)
class DimensionDiagnostic:
    dimension: str
    status: Literal["available", "partial", "unavailable"]
    coverage: float
    unresolved_weight: float
    contributions: tuple[Contribution, ...]
    limitations: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BenchmarkRelativeReport:
    model_version: str
    status: Literal["available", "partial", "unavailable"]
    portfolio_id: str
    benchmark_id: str
    currency: str
    frequency: str
    horizon: str
    start_at: str
    end_at: str
    cutoff_at: str
    portfolio_return: float
    benchmark_return: float
    relative_return: float
    component_sum: float
    residual: float | None
    reconciliation_gap: float
    reconciliation_tolerance: float
    dimensions: tuple[DimensionDiagnostic, ...]
    coverage: float  # equal-weight mean of the lowest evidence coverage in each dimension; not capital-weighted and not return coverage
    return_coverage: float
    confidence: Literal["high", "limited", "unavailable"]
    uncertainty: tuple[str, ...]
    limitations: tuple[str, ...]
    source_evidence: tuple[Mapping[str, object], ...]
    execution_allowed: Literal[False]
    report_hash: str


def build_benchmark_relative_report(
    *,
    portfolio_id: str,
    benchmark_id: str,
    cutoff_at: str,
    returns: Iterable[ReturnObservation],
    evidence: Iterable[AttributionEvidence],
    tolerance: float = _TOLERANCE,
) -> BenchmarkRelativeReport:
    """Build a deterministic read-only report from point-in-time evidence."""

    portfolio_id = _text(portfolio_id, "portfolio_id")
    benchmark_id = _text(benchmark_id, "benchmark_id")
    if portfolio_id == benchmark_id:
        raise BenchmarkDiagnosticsError("portfolio_id and benchmark_id must differ")
    cutoff = _timestamp(cutoff_at, "cutoff_at")
    tolerance = _number(tolerance, "tolerance")
    if tolerance <= 0 or tolerance > 1e-8:
        raise BenchmarkDiagnosticsError(
            "tolerance must be positive and no greater than 1e-8"
        )

    selected_returns = _select_returns(
        tuple(returns), portfolio_id, benchmark_id, cutoff
    )
    portfolio = selected_returns["portfolio"]
    benchmark = selected_returns["benchmark"]
    _aligned_returns(portfolio, benchmark)

    selected = _select_evidence(
        tuple(evidence),
        portfolio_id=portfolio_id,
        benchmark_id=benchmark_id,
        cutoff=cutoff,
        template=portfolio,
    )

    relative_return = portfolio.value - benchmark.value
    residual_rows = [row for row in selected if row.dimension == "residual"]
    if len(residual_rows) > 1:
        raise BenchmarkDiagnosticsError(
            "exactly one residual contribution is permitted"
        )
    residual = residual_rows[0].contribution if residual_rows else None
    component_sum = _reconciling_sum(
        relative_return,
        residual,
        [
            math.fsum(row.contribution for row in selected if row.dimension == dimension)
            for dimension in DIMENSIONS
            if any(row.dimension == dimension for row in selected)
        ],
    )
    reconciliation_gap = relative_return - component_sum - (residual or 0.0)

    diagnostics: list[DimensionDiagnostic] = []
    for dimension in DIMENSIONS:
        rows = sorted(
            (row for row in selected if row.dimension == dimension),
            key=lambda row: (
                row.bucket.casefold(),
                row.source_authority,
                row.source_id,
            ),
        )
        diagnostics.append(
            _dimension_diagnostic(
                dimension, tuple(_contribution(row) for row in rows), tolerance
            )
        )
    return_coverage = min(portfolio.coverage, benchmark.coverage)
    summary = _derived_summary(
        diagnostics,
        reconciliation_gap=reconciliation_gap,
        residual=residual,
        tolerance=tolerance,
        return_coverage=return_coverage,
    )

    source_evidence = tuple(
        MappingProxyType(
            {
                "metric": row.metric,
                "dimension": row.dimension,
                "bucket": row.bucket,
                "portfolio_id": row.portfolio_id,
                "benchmark_id": row.benchmark_id,
                "currency": row.currency,
                "horizon": row.horizon,
                "start_at": row.start_at,
                "end_at": row.end_at,
                "effective_at": row.effective_at,
                "known_at": row.known_at,
                "source_authority": row.source_authority,
                "source_id": row.source_id,
                "source_checksum": row.source_checksum,
                "coverage": row.coverage,
            }
        )
        for row in sorted(selected, key=_evidence_order)
    )
    report = BenchmarkRelativeReport(
        model_version=MODEL_VERSION,
        status=summary["status"],  # type: ignore[arg-type]
        portfolio_id=portfolio_id,
        benchmark_id=benchmark_id,
        currency=portfolio.currency,
        frequency=portfolio.frequency,
        horizon=portfolio.horizon,
        start_at=portfolio.start_at,
        end_at=portfolio.end_at,
        cutoff_at=_iso(cutoff),
        portfolio_return=portfolio.value,
        benchmark_return=benchmark.value,
        relative_return=relative_return,
        component_sum=component_sum,
        residual=residual,
        reconciliation_gap=reconciliation_gap,
        reconciliation_tolerance=tolerance,
        dimensions=tuple(diagnostics),
        coverage=summary["coverage"],  # type: ignore[arg-type]
        return_coverage=return_coverage,
        confidence=summary["confidence"],  # type: ignore[arg-type]
        uncertainty=summary["uncertainty"],  # type: ignore[arg-type]
        limitations=summary["limitations"],  # type: ignore[arg-type]
        source_evidence=source_evidence,
        execution_allowed=False,
        report_hash="",
    )
    return replace(report, report_hash=canonical_report_hash(report))


def _dimension_diagnostic(
    dimension: str, contributions: tuple[Contribution, ...], tolerance: float
) -> DimensionDiagnostic:
    """The one rule for the status of a dimension; the builder and the verifier both call it."""

    if not contributions:
        return DimensionDiagnostic(
            dimension, "unavailable", 0.0, 0.0, (), (f"{dimension}_evidence_unavailable",)
        )
    coverage = min(item.coverage for item in contributions)
    unresolved = math.fsum(item.unresolved_weight for item in contributions)
    partial = (
        coverage < 1.0
        or unresolved > tolerance
        or any(item.limitations for item in contributions)
    )
    limits = tuple(sorted({text for item in contributions for text in item.limitations}))
    return DimensionDiagnostic(
        dimension,
        "partial" if partial else "available",
        coverage,
        unresolved,
        contributions,
        limits,
    )


def _derived_summary(
    diagnostics: Iterable[DimensionDiagnostic],
    *,
    reconciliation_gap: float,
    residual: float | None,
    tolerance: float,
    return_coverage: float,
) -> dict[str, object]:
    """The five report fields that follow from the dimensions; the builder and the verifier both call it."""

    diagnostics = tuple(diagnostics)
    limitations = {
        "attribution_is_supplied_evidence_not_causal_truth",
        "confidence_is_completeness_and_reconciliation_not_estimation_reliability",
    }
    for item in diagnostics:
        if item.status != "available":
            limitations.add(
                f"{item.dimension}_"
                f"{'evidence_unavailable' if item.status == 'unavailable' else 'coverage_partial'}"
            )
    reconciled = abs(reconciliation_gap) <= tolerance
    if not reconciled:
        limitations.add("contributions_do_not_reconcile")
    if residual is None:
        limitations.add("explicit_residual_unavailable")
    if return_coverage < 1.0:
        limitations.add("return_coverage_partial")
    available = (
        reconciled
        and residual is not None
        and return_coverage >= 1.0
        and all(item.status == "available" for item in diagnostics)
    )
    return {
        "status": "available" if available else "partial",
        "confidence": "high" if available else "limited",
        "coverage": math.fsum(item.coverage for item in diagnostics) / len(DIMENSIONS),
        "limitations": tuple(sorted(limitations)),
        "uncertainty": tuple(
            sorted(
                {
                    c.uncertainty
                    for item in diagnostics
                    for c in item.contributions
                    if c.uncertainty
                }
            )
        ),
    }


def canonical_report_hash(report: BenchmarkRelativeReport) -> str:
    payload = _plain(report)
    payload["report_hash"] = ""
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def verify_benchmark_relative_report(report: BenchmarkRelativeReport) -> bool:
    """Strictly verify nested structure, authority, identity, arithmetic, derived fields and hash.

    Proves internal consistency and hash integrity. A forged report with consistent content passes; use
    ``verify_benchmark_relative_report_against_evidence`` for authenticity.
    """

    if not isinstance(report, BenchmarkRelativeReport):
        raise BenchmarkDiagnosticsError("report must be a BenchmarkRelativeReport")
    if report.execution_allowed is not False or report.model_version != MODEL_VERSION:
        raise BenchmarkDiagnosticsError("unsafe report authority or model version")
    _text(report.portfolio_id, "portfolio_id")
    _text(report.benchmark_id, "benchmark_id")
    if report.portfolio_id == report.benchmark_id:
        raise BenchmarkDiagnosticsError("report identities conflict")
    for name in (
        "portfolio_return",
        "benchmark_return",
        "relative_return",
        "component_sum",
        "reconciliation_gap",
        "reconciliation_tolerance",
        "coverage",
    ):
        _number(getattr(report, name), name)
    if report.residual is not None:
        _number(report.residual, "residual")
    _proportion(report.return_coverage, "return_coverage")
    partial_return = report.return_coverage < 1.0
    if partial_return and (report.status == "available" or report.confidence == "high"):
        raise BenchmarkDiagnosticsError("partial return coverage cannot be available or high confidence")
    if partial_return != ("return_coverage_partial" in report.limitations):
        raise BenchmarkDiagnosticsError("return coverage and its limitation disagree")
    if report.relative_return != report.portfolio_return - report.benchmark_return:
        raise BenchmarkDiagnosticsError("relative return identity failed")
    expected_gap = (
        report.relative_return - report.component_sum - (report.residual or 0.0)
    )
    if not math.isclose(
        report.reconciliation_gap, expected_gap, rel_tol=0.0, abs_tol=1e-15
    ):
        raise BenchmarkDiagnosticsError("reconciliation identity failed")
    if tuple(item.dimension for item in report.dimensions) != DIMENSIONS:
        raise BenchmarkDiagnosticsError("dimension structure is malformed")
    dimension_sums: list[float] = []
    for dimension in report.dimensions:
        if not isinstance(dimension, DimensionDiagnostic):
            raise BenchmarkDiagnosticsError("nested dimension is malformed")
        contributions: list[float] = []
        for item in dimension.contributions:
            if (
                not isinstance(item, Contribution)
                or item.dimension != dimension.dimension
            ):
                raise BenchmarkDiagnosticsError("nested contribution is malformed")
            _authority(item.source_authority, "source_authority")
            _text(item.source_id, "source_id")
            _checksum(item.source_checksum)
            _number(item.contribution, "contribution")
            _proportion(item.coverage, "coverage")
            _proportion(item.unresolved_weight, "unresolved_weight")
            contributions.append(item.contribution)
        if contributions:
            dimension_sums.append(math.fsum(contributions))
    # Same exactly-rounded summation and dimension choice as the builder, so the identity check
    # cannot fail or pass on accumulation order.
    contribution_sum = _reconciling_sum(report.relative_return, report.residual, dimension_sums)
    if not math.isclose(
        contribution_sum, report.component_sum, rel_tol=0.0, abs_tol=1e-15
    ):
        raise BenchmarkDiagnosticsError(
            "component sum does not match nested contributions"
        )
    for source in report.source_evidence:
        if not isinstance(source, Mapping):
            raise BenchmarkDiagnosticsError("nested source evidence is malformed")
        if (
            source.get("portfolio_id") != report.portfolio_id
            or source.get("benchmark_id") != report.benchmark_id
        ):
            raise BenchmarkDiagnosticsError("nested source identity mismatch")
        _authority(source.get("source_authority"), "source_authority")
        _checksum(source.get("source_checksum"))
    tolerance = report.reconciliation_tolerance
    if not 0 < tolerance <= 1e-8:
        raise BenchmarkDiagnosticsError("report tolerance is out of range")
    cutoff = _timestamp(report.cutoff_at, "cutoff_at")
    stamped = [c for d in report.dimensions for c in d.contributions]
    if any(
        _timestamp(c.known_at, "known_at") > cutoff
        or _timestamp(c.effective_at, "effective_at") > cutoff
        for c in stamped
    ) or any(
        _timestamp(s.get(k), k) > cutoff
        for s in report.source_evidence
        for k in ("known_at", "effective_at")
    ):
        raise BenchmarkDiagnosticsError("nested evidence is later than the cut-off")
    for dimension in report.dimensions:
        if dimension != _dimension_diagnostic(
            dimension.dimension, dimension.contributions, tolerance
        ):
            raise BenchmarkDiagnosticsError(
                "dimension status does not match its contributions"
            )
    residual_rows = sum(
        1 for s in report.source_evidence if s.get("dimension") == "residual"
    )
    if residual_rows != (0 if report.residual is None else 1):
        raise BenchmarkDiagnosticsError("residual must have exactly one source row")
    summary = _derived_summary(
        report.dimensions,
        reconciliation_gap=report.reconciliation_gap,
        residual=report.residual,
        tolerance=tolerance,
        return_coverage=report.return_coverage,
    )
    for name, value in summary.items():
        if getattr(report, name) != value:
            raise BenchmarkDiagnosticsError(
                f"derived field {name} does not match the report content"
            )
    if (
        not _SHA256.fullmatch(report.report_hash)
        or canonical_report_hash(report) != report.report_hash
    ):
        raise BenchmarkDiagnosticsError("report hash verification failed")
    return True


def verify_benchmark_relative_report_against_evidence(
    report: BenchmarkRelativeReport,
    *,
    returns: Iterable[ReturnObservation],
    evidence: Iterable[AttributionEvidence],
) -> bool:
    """Prove that the report is what the builder makes from this evidence."""

    verify_benchmark_relative_report(report)
    rebuilt = build_benchmark_relative_report(
        portfolio_id=report.portfolio_id,
        benchmark_id=report.benchmark_id,
        cutoff_at=report.cutoff_at,
        returns=returns,
        evidence=evidence,
        tolerance=report.reconciliation_tolerance,
    )
    if _plain(rebuilt) != _plain(report):
        raise BenchmarkDiagnosticsError(
            "report does not match a rebuild from the supplied evidence"
        )
    return True


def _select_returns(
    rows: tuple[ReturnObservation, ...],
    portfolio_id: str,
    benchmark_id: str,
    cutoff: datetime,
) -> dict[str, ReturnObservation]:
    wanted = {"portfolio": portfolio_id, "benchmark": benchmark_id}
    selected: dict[str, ReturnObservation] = {}
    for kind, subject_id in wanted.items():
        candidates = []
        for row in rows:
            _validate_return(row)
            if row.subject_kind == kind and row.subject_id == subject_id:
                if (
                    _timestamp(row.known_at, "known_at") <= cutoff
                    and _timestamp(row.effective_at, "effective_at") <= cutoff
                ):
                    candidates.append(row)
        if not candidates:
            raise BenchmarkDiagnosticsError(
                f"{kind} adjusted/total-return evidence is unavailable at cutoff"
            )
        selected[kind] = _latest(candidates, _return_identity)
    return selected


def _select_evidence(
    rows: tuple[AttributionEvidence, ...],
    *,
    portfolio_id: str,
    benchmark_id: str,
    cutoff: datetime,
    template: ReturnObservation,
) -> tuple[AttributionEvidence, ...]:
    grouped: dict[
        tuple[str, str, str, str, str, str, str, str, str, str],
        list[AttributionEvidence],
    ] = {}
    for row in rows:
        if not isinstance(row, AttributionEvidence):
            _validate_evidence(row)  # raises for a foreign type
        # A malformed stamp raises for any row; a row after the cut-off is skipped before the contract checks.
        if (
            _timestamp(row.known_at, "known_at") > cutoff
            or _timestamp(row.effective_at, "effective_at") > cutoff
        ):
            continue
        _validate_evidence(row)
        if row.portfolio_id != portfolio_id or row.benchmark_id != benchmark_id:
            raise BenchmarkDiagnosticsError("attribution evidence identity mismatch")
        if (
            row.horizon != template.horizon
            or row.frequency != template.frequency
            or row.start_at != template.start_at
            or row.end_at != template.end_at
        ):
            raise BenchmarkDiagnosticsError(
                "attribution evidence horizon/frequency mismatch"
            )
        # No FX conversion happens here, so no dimension (currency_fx included) may be summed
        # across a different currency than the report's measurement currency.
        if row.currency != template.currency:
            raise BenchmarkDiagnosticsError("attribution evidence currency mismatch")
        key = (
            row.metric,
            row.dimension,
            row.bucket,
            row.portfolio_id,
            row.benchmark_id,
            row.currency,
            row.frequency,
            row.horizon,
            row.start_at,
            row.end_at,
        )
        grouped.setdefault(key, []).append(row)
    return tuple(_latest(group, _evidence_identity) for group in grouped.values())


def _latest(rows: list[Any], identity: Any) -> Any:
    latest_effective = max(_timestamp(row.effective_at, "effective_at") for row in rows)
    period = [
        row
        for row in rows
        if _timestamp(row.effective_at, "effective_at") == latest_effective
    ]
    latest_known = max(_timestamp(row.known_at, "known_at") for row in period)
    vintage = [
        row for row in period if _timestamp(row.known_at, "known_at") == latest_known
    ]
    revision = max(row.revision for row in vintage)
    finalists = [row for row in vintage if row.revision == revision]
    identities = {identity(row) for row in finalists}
    if len(identities) != 1:
        raise BenchmarkDiagnosticsError(
            "conflicting evidence at the same effective/known/revision vintage"
        )
    return sorted(
        finalists,
        key=lambda row: (row.source_authority, row.source_id, row.source_checksum),
    )[0]


def _aligned_returns(
    portfolio: ReturnObservation, benchmark: ReturnObservation
) -> None:
    if portfolio.metric not in {
        "adjusted_return",
        "total_return",
    } or benchmark.metric not in {
        "adjusted_return",
        "total_return",
    }:
        raise BenchmarkDiagnosticsError("raw-close return inference is forbidden")
    if portfolio.currency != benchmark.currency:
        raise BenchmarkDiagnosticsError(
            "portfolio and benchmark returns require the same measurement currency"
        )
    fields = ("frequency", "horizon", "start_at", "end_at")
    if any(getattr(portfolio, field) != getattr(benchmark, field) for field in fields):
        raise BenchmarkDiagnosticsError(
            "portfolio and benchmark returns require the identical dated horizon"
        )


def _validate_return(row: ReturnObservation) -> None:
    if not isinstance(row, ReturnObservation):
        raise BenchmarkDiagnosticsError(
            "returns must contain ReturnObservation instances"
        )
    _text(row.subject_id, "subject_id")
    _text(row.currency, "currency")
    _text(row.frequency, "frequency")
    _text(row.horizon, "horizon")
    _chronology(row.start_at, row.end_at, row.effective_at, row.known_at)
    _number(row.value, "value")
    _proportion(row.coverage, "coverage")
    _revision(row.revision)
    _authority(row.source_authority, "source_authority")
    _text(row.source_id, "source_id")
    _checksum(row.source_checksum)


def _validate_evidence(row: AttributionEvidence) -> None:
    if not isinstance(row, AttributionEvidence):
        raise BenchmarkDiagnosticsError(
            "evidence must contain AttributionEvidence instances"
        )
    if (
        row.metric != "relative_return_contribution"
        or row.dimension not in _ALL_DIMENSIONS
    ):
        raise BenchmarkDiagnosticsError("unsupported evidence metric or dimension")
    for value, name in (
        (row.bucket, "bucket"),
        (row.portfolio_id, "portfolio_id"),
        (row.benchmark_id, "benchmark_id"),
        (row.currency, "currency"),
        (row.frequency, "frequency"),
        (row.horizon, "horizon"),
        (row.source_id, "source_id"),
    ):
        _text(value, name)
    _chronology(row.start_at, row.end_at, row.effective_at, row.known_at)
    _number(row.contribution, "contribution")
    _proportion(row.coverage, "coverage")
    _proportion(row.unresolved_weight, "unresolved_weight")
    _revision(row.revision)
    _authority(row.source_authority, "source_authority")
    _checksum(row.source_checksum)
    if row.dimension == "look_through" and row.lineage not in {"direct", "indirect"}:
        raise BenchmarkDiagnosticsError(
            "look-through lineage must be direct or indirect"
        )
    if row.dimension != "look_through" and (
        row.parent_bucket is not None or row.unresolved_weight
    ):
        raise BenchmarkDiagnosticsError(
            "look-through lineage fields are restricted to look_through evidence"
        )
    if not isinstance(row.limitations, tuple) or any(
        not isinstance(item, str) or not item for item in row.limitations
    ):
        raise BenchmarkDiagnosticsError(
            "limitations must be non-empty strings in a tuple"
        )


def _chronology(start: str, end: str, effective: str, known: str) -> None:
    start_at = _timestamp(start, "start_at")
    end_at = _timestamp(end, "end_at")
    effective_at = _timestamp(effective, "effective_at")
    known_at = _timestamp(known, "known_at")
    if start_at >= end_at:
        raise BenchmarkDiagnosticsError("start_at must precede end_at")
    if end_at > effective_at:
        raise BenchmarkDiagnosticsError("effective_at cannot precede end_at")
    if effective_at > known_at:
        raise BenchmarkDiagnosticsError("known_at cannot precede effective_at")


def _return_identity(row: ReturnObservation) -> tuple[object, ...]:
    return (
        row.metric,
        row.value,
        row.currency,
        row.source_authority,
        row.source_id,
        row.source_checksum,
        row.coverage,
    )


def _evidence_identity(row: AttributionEvidence) -> tuple[object, ...]:
    return (
        row.contribution,
        row.coverage,
        row.lineage,
        row.parent_bucket,
        row.unresolved_weight,
        row.uncertainty,
        row.limitations,
        row.source_authority,
        row.source_id,
        row.source_checksum,
    )


def _evidence_order(row: AttributionEvidence) -> tuple[object, ...]:
    return (
        row.dimension,
        row.bucket.casefold(),
        row.effective_at,
        row.known_at,
        row.revision,
        row.source_id,
    )


def _contribution(row: AttributionEvidence) -> Contribution:
    return Contribution(
        dimension=row.dimension,
        bucket=row.bucket,
        contribution=row.contribution,
        coverage=row.coverage,
        lineage=row.lineage,
        parent_bucket=row.parent_bucket,
        unresolved_weight=row.unresolved_weight,
        uncertainty=row.uncertainty,
        limitations=row.limitations,
        effective_at=row.effective_at,
        known_at=row.known_at,
        revision=row.revision,
        source_authority=row.source_authority,
        source_id=row.source_id,
        source_checksum=row.source_checksum,
    )


def _plain(value: object) -> dict[str, Any]:
    result = _json_value(value)
    if not isinstance(result, dict):
        raise BenchmarkDiagnosticsError("report payload is malformed")
    return result


def _json_value(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _json_value(getattr(value, field.name))
            for field in fields(value)
        }
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def _timestamp(value: object, name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise BenchmarkDiagnosticsError(f"{name} must be an ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BenchmarkDiagnosticsError(
            f"{name} must be an ISO-8601 timestamp"
        ) from exc
    if parsed.tzinfo is None:
        raise BenchmarkDiagnosticsError(f"{name} must include a timezone")
    return parsed.astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _text(value: object, name: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or any(ord(char) < 32 for char in value)
    ):
        raise BenchmarkDiagnosticsError(f"{name} must be a non-empty safe string")
    return value.strip()


def _authority(value: object, name: str) -> str:
    text = _text(value, name)
    if not _SAFE_AUTHORITY.fullmatch(text) or ".." in text or "://" in text:
        raise BenchmarkDiagnosticsError(f"{name} is unsafe")
    return text


def _checksum(value: object) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise BenchmarkDiagnosticsError(
            "source_checksum must be a lowercase SHA-256 digest"
        )
    return value


def _number(value: object, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise BenchmarkDiagnosticsError(f"{name} must be a finite non-boolean number")
    return float(value)


def _proportion(value: object, name: str) -> float:
    number = _number(value, name)
    if not 0.0 <= number <= 1.0:
        raise BenchmarkDiagnosticsError(f"{name} must be between 0 and 1")
    return number


def _revision(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BenchmarkDiagnosticsError("revision must be a non-negative integer")
    return value


PERIOD_EXCESS_LABEL = "Period excess return R_p - R_b (arithmetic difference of period returns; not compounded)"
RELATIVE_WEALTH_LABEL = "Compounded relative wealth W_p / W_b - 1 (cash-flow-matched end values)"


@dataclass(frozen=True, slots=True)
class RelativePerformance:
    """Strategy versus cash-flow-matched benchmark, with each measure separately labelled.

    ``strategy_twr`` / ``benchmark_twr`` measure the strategy independent of investor flow timing;
    ``strategy_mwr`` / ``benchmark_mwr`` are the period returns from ``calculate_money_weighted_return``, which
    already de-annualises XIRR over the window (or falls back to Modified Dietz, also a period return), so they
    are like-for-like with the TWR period returns and ``investor_timing_gap = MWR - TWR`` needs no conversion.
    The excess return and the relative wealth are different quantities and are never merged.
    """

    status: Literal["available", "partial", "unavailable"]
    reasons: tuple[str, ...]
    period_excess_return: float | None
    period_excess_return_label: str
    compounded_relative_wealth: float | None
    compounded_relative_wealth_label: str
    strategy_twr: float | None
    benchmark_twr: float | None
    strategy_mwr: float | None
    benchmark_mwr: float | None
    investor_timing_gap: float | None
    execution_allowed: Literal[False] = False


def build_relative_performance(
    strategy_snapshots: pd.DataFrame | None,
    benchmark_snapshots: pd.DataFrame | None,
    *,
    start: object = None,
    end: object = None,
) -> RelativePerformance:
    """Compare a strategy with its cash-flow-matched benchmark from canonical daily snapshots.

    Both inputs are standard valuation snapshots and flow through the canonical TWR and XIRR functions. Relative
    wealth additionally requires identical dates and external flows in both accounts; otherwise it is unavailable
    rather than approximated.
    """

    reasons: list[str] = []
    calendar_p = strategy_snapshots.attrs.get("calendar", "XNYS") if isinstance(strategy_snapshots, pd.DataFrame) else "XNYS"
    calendar_b = benchmark_snapshots.attrs.get("calendar", "XNYS") if isinstance(benchmark_snapshots, pd.DataFrame) else "XNYS"
    twr_p = link_time_weighted_return(strategy_snapshots, start=start, end=end, calendar=calendar_p)
    twr_b = link_time_weighted_return(benchmark_snapshots, start=start, end=end, calendar=calendar_b)
    mwr_p = calculate_money_weighted_return(strategy_snapshots, start=start, end=end, calendar=calendar_p)
    mwr_b = calculate_money_weighted_return(benchmark_snapshots, start=start, end=end, calendar=calendar_b)

    def value(result: dict[str, object], label: str) -> float | None:
        if result.get("status") != "available" or not isinstance(result.get("value"), (int, float)):
            reasons.append(f"{label}_unavailable:{result.get('reason')}")
            return None
        return float(result["value"])  # type: ignore[arg-type]

    strategy_twr = value(twr_p, "strategy_twr")
    benchmark_twr = value(twr_b, "benchmark_twr")
    strategy_mwr = value(mwr_p, "strategy_mwr")
    benchmark_mwr = value(mwr_b, "benchmark_mwr")
    excess = None if strategy_twr is None or benchmark_twr is None else strategy_twr - benchmark_twr
    timing_gap = None if strategy_mwr is None or strategy_twr is None else strategy_mwr - strategy_twr
    wealth, wealth_reason = _relative_wealth(strategy_snapshots, benchmark_snapshots, start, end)
    if wealth_reason:
        reasons.append(wealth_reason)
    results = (excess, wealth)
    status: Literal["available", "partial", "unavailable"] = (
        "unavailable" if all(item is None for item in results) else "available" if not reasons else "partial"
    )
    return RelativePerformance(
        status,
        tuple(dict.fromkeys(reasons)),
        excess,
        PERIOD_EXCESS_LABEL,
        wealth,
        RELATIVE_WEALTH_LABEL,
        strategy_twr,
        benchmark_twr,
        strategy_mwr,
        benchmark_mwr,
        timing_gap,
    )


def _starts_at_inception(frame: pd.DataFrame) -> bool:
    """No capital before the first selected row: the opening capital is the first row's own funding flow."""

    capital = pd.to_numeric(frame["invested_capital"], errors="coerce").iloc[0]
    flow = pd.to_numeric(frame["external_flow"], errors="coerce").iloc[0]
    return bool(np.isfinite(capital) and abs(capital - flow) <= 0.01)


def _relative_wealth(
    strategy: pd.DataFrame | None,
    benchmark: pd.DataFrame | None,
    start: object,
    end: object,
) -> tuple[float | None, str | None]:
    """Return ``W_p / W_b - 1`` exactly (Decimal) when both accounts have matched dates and flows."""

    frames = []
    for frame in (strategy, benchmark):
        if not isinstance(frame, pd.DataFrame) or frame.empty or not {"date", "total_value", "external_flow"}.issubset(frame.columns):
            return None, "relative_wealth_unavailable:snapshots_missing"
        selected = frame.copy()
        selected["date"] = pd.to_datetime(selected["date"]).dt.normalize()
        if start is not None:
            selected = selected.loc[selected["date"] >= pd.Timestamp(start)]
        if end is not None:
            selected = selected.loc[selected["date"] <= pd.Timestamp(end)]
        if not {"valuation_status", "flow_status", "availability_evidence", "invested_capital"}.issubset(selected.columns):
            return None, "relative_wealth_unavailable:canonical_evidence_missing"
        if (not selected["valuation_status"].eq("available").all()
                or not selected["flow_status"].eq("available").all()
                or not selected["availability_evidence"].eq("timestamped").all()):
            return None, "relative_wealth_unavailable:canonical_evidence_unavailable"
        frames.append(selected.sort_values("date").reset_index(drop=True))
    left, right = frames
    if left.empty or len(left) != len(right) or not (left["date"] == right["date"]).all():
        return None, "relative_wealth_unavailable:dates_not_matched"
    flows_left = pd.to_numeric(left["external_flow"], errors="coerce")
    flows_right = pd.to_numeric(right["external_flow"], errors="coerce")
    if flows_left.isna().any() or flows_right.isna().any() or not (flows_left == flows_right).all():
        return None, "relative_wealth_unavailable:cash_flows_not_matched"
    same_opening = abs(float(left["total_value"].iloc[0]) - float(right["total_value"].iloc[0])) <= 0.01
    if not ((_starts_at_inception(left) and _starts_at_inception(right)) or same_opening):
        return None, "relative_wealth_unavailable:opening_capital_not_matched"
    try:
        w_p = Decimal(repr(float(left["total_value"].iloc[-1])))
        w_b = Decimal(repr(float(right["total_value"].iloc[-1])))
    except (InvalidOperation, ValueError, TypeError):
        return None, "relative_wealth_unavailable:end_value_invalid"
    if not w_p.is_finite() or not w_b.is_finite() or w_b <= 0 or w_p < 0:
        return None, "relative_wealth_unavailable:end_value_invalid"
    return float(w_p / w_b - Decimal(1)), None


__all__ = [
    "AttributionEvidence",
    "BenchmarkDiagnosticsError",
    "BenchmarkRelativeReport",
    "Contribution",
    "DimensionDiagnostic",
    "MODEL_VERSION",
    "PERIOD_EXCESS_LABEL",
    "RELATIVE_WEALTH_LABEL",
    "RelativePerformance",
    "ReturnObservation",
    "build_benchmark_relative_report",
    "build_relative_performance",
    "canonical_report_hash",
    "verify_benchmark_relative_report",
    "verify_benchmark_relative_report_against_evidence",
]
