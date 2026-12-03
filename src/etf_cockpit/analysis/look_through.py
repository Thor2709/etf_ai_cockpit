"""Pure, point-in-time ETF holdings look-through calculations."""

from __future__ import annotations

from dataclasses import dataclass, field as dataclass_field
from datetime import date, datetime, timezone
import math
from typing import Mapping

import pandas as pd

from etf_cockpit.core.values import finite_real_or_none as _finite_number
from etf_cockpit.core.pandas_values import clean_text_or_empty as _clean_text
from etf_cockpit.data.event_calendar import normalise_event_decision_time
from etf_cockpit.data.fund_holdings import _authority_for_source, holdings_authority_rank, normalise_holdings
from etf_cockpit.features.overlap import _exposure_type, _normalise_snapshot, _typed_identity


_DEFAULT_MAX_HOLDINGS_AGE_DAYS = 90
_DEFAULT_MINIMUM_AGGREGATE_COVERAGE = 0.80
_RECONCILIATION_TOLERANCE = 1e-9
# Constituent metrics rolled up by weight. P/E is aggregated harmonically in _aggregate_fundamentals;
# every metric listed here is an arithmetic mean over covered weight. Missing values are never zero-filled.
_WEIGHTED_MEAN_METRICS = {
    "roic": "ROIC",
    "ebit_margin": "EBIT margin",
    "revenue_growth": "revenue growth",
    "net_debt_to_ebitda": "net debt / EBITDA",
    "dividend_yield": "dividend yield",
}
_METRIC_NAMES = ("pe_ratio", *_WEIGHTED_MEAN_METRICS)


@dataclass(frozen=True)
class LookThroughSummary:
    instrument_id: str
    status: str
    holdings_date: str | None
    analysis_date: str
    decision_time: str | None
    source: str | None
    source_id: str | None
    source_ids: tuple[str, ...]
    revision_lineage: tuple[str, ...]
    completeness: str
    freshness: str
    provider_coverage: float
    provider_coverage_weight: float
    reported_total_weight: float
    mapped_weight: float
    cash_weight: float
    derivative_weight: float
    unresolved_weight: float
    fund_weight: float
    reconciliation_delta: float
    total_weight_status: str
    concentration: Mapping[str, object]
    exposures: Mapping[str, object]
    exposure_coverage: Mapping[str, Mapping[str, object]]
    fundamental_data_coverage: Mapping[str, Mapping[str, object]]
    calculated_metrics: Mapping[str, Mapping[str, object]]
    provider_reported_metrics: Mapping[str, Mapping[str, object]]
    lineage: Mapping[str, object]
    aggregation_conventions: tuple[str, ...]
    limitations: tuple[str, ...]
    execution_allowed: bool = False
    normalized_exposures: Mapping[str, Mapping[str, float]] = dataclass_field(default_factory=dict)
    minimum_aggregate_coverage: float = _DEFAULT_MINIMUM_AGGREGATE_COVERAGE


def calculate_look_through(
    holdings: pd.DataFrame,
    *,
    instrument_id: str,
    decision_time: str | datetime,
    analysis_date: str | date | datetime | None = None,
    holdings_date: str | date | datetime | None = None,
    source: str | None = None,
    constituent_fundamentals: pd.DataFrame | None = None,
    identity_map: Mapping[str, str] | None = None,
    identity_resolution: Mapping[str, object] | None = None,
    provider_metrics: Mapping[str, object] | None = None,
    max_holdings_age_days: int = _DEFAULT_MAX_HOLDINGS_AGE_DAYS,
    minimum_aggregate_coverage: float = _DEFAULT_MINIMUM_AGGREGATE_COVERAGE,
    require_canonical_identity: bool = False,
    share_class_id: str | None = None,
) -> LookThroughSummary:
    """Calculate direct holdings exposure and covered constituent metrics.

    Holdings are normalised through the canonical holdings normaliser, then
    resolved with the same typed identifier mapper used by ETF overlap. The
    optional ``identity_map`` maps those typed identifiers to canonical issuer
    or instrument keys when the caller has an identity-master resolution. The
    strict mode is used by production views: typed securities without a
    canonical identity mapping remain unresolved.
    """
    cutoff = normalise_event_decision_time(decision_time)
    analysis = _as_date(analysis_date) if analysis_date is not None else (cutoff.date() if cutoff else None)
    provider = _provider_metrics(provider_metrics)
    conventions = _AGGREGATION_CONVENTIONS
    if cutoff is None or analysis is None or analysis > cutoff.date():
        return _empty_summary(
            instrument_id,
            analysis.isoformat() if analysis else "unavailable",
            cutoff.isoformat() if cutoff else None,
            "unavailable",
            ("A timezone-aware decision time and an analysis date no later than it are required.",),
            conventions,
            provider,
        )
    if isinstance(max_holdings_age_days, bool) or not isinstance(max_holdings_age_days, int) or max_holdings_age_days < 0:
        return _empty_summary(
            instrument_id,
            analysis.isoformat(),
            cutoff.isoformat(),
            "unavailable",
            ("Maximum holdings age must be a non-negative integer.",),
            conventions,
            provider,
        )
    if (
        isinstance(minimum_aggregate_coverage, bool)
        or not isinstance(minimum_aggregate_coverage, (int, float))
        or not math.isfinite(float(minimum_aggregate_coverage))
        or not 0.0 <= float(minimum_aggregate_coverage) <= 1.0
    ):
        return _empty_summary(
            instrument_id,
            analysis.isoformat(),
            cutoff.isoformat(),
            "unavailable",
            ("Minimum aggregate coverage must be a finite fraction between zero and one.",),
            conventions,
            provider,
        )
    minimum_aggregate_coverage = float(minimum_aggregate_coverage)
    if not isinstance(holdings, pd.DataFrame) or not holdings.columns.is_unique or holdings.empty:
        return _empty_summary(
            instrument_id,
            analysis.isoformat(),
            cutoff.isoformat(),
            "unavailable",
            ("A local holdings snapshot is unavailable or malformed.",),
            conventions,
            provider,
        )

    selected, selected_date, selected_source, selection_warning, selected_known_at = _select_holdings(
        holdings, instrument_id, cutoff, analysis, holdings_date, source, _clean_text(share_class_id) or None
    )
    if selected.empty or selected_date is None:
        return _empty_summary(
            instrument_id,
            analysis.isoformat(),
            cutoff.isoformat(),
            "unavailable",
            (selection_warning or "No holdings snapshot was available by the decision time.",),
            conventions,
            provider,
        )

    normaliser_input = selected.copy()
    if "instrument_type" not in normaliser_input.columns and "exposure_type" in normaliser_input.columns:
        normaliser_input["instrument_type"] = normaliser_input["exposure_type"]
    reported_dimensions, dimension_limitations = _reported_dimensions(normaliser_input)
    typed_identity_counts: dict[str, int] = {}
    for _, row in normaliser_input.iterrows():
        identity = _typed_identity(row)
        if identity is not None:
            typed_identity_counts[identity] = typed_identity_counts.get(identity, 0) + 1
    has_duplicate_typed_identities = any(count > 1 for count in typed_identity_counts.values())
    normalized = normalise_holdings(
        normaliser_input,
        instrument_id,
        selected_date,
        selected_source or "unknown",
        today=cutoff.date(),
        stale_after_days=max_holdings_age_days,
    )
    lineage_source_ids = _unique_text(selected.get("source_id"))
    revisions = _unique_text(selected.get("revision"))
    limitations: list[str] = []
    limitations.extend(dimension_limitations)
    if has_duplicate_typed_identities:
        limitations.append("Repeated typed holding identities were reported; duplicate rows are merged into one economic exposure after exact duplicate rows are removed.")
    if selection_warning:
        limitations.append(selection_warning)
    if selected_known_at is None:
        limitations.append("Holdings known-at time is unavailable; stored source lineage is retained without a stronger PIT claim.")
    if normalized.warnings:
        limitations.extend(normalized.warnings)
    if normalized.completeness == "invalid":
        reported = _safe_reported_total(selected)
        return _summary_from_unusable(
            instrument_id=instrument_id,
            status="invalid",
            holdings_date=selected_date.isoformat(),
            analysis_date=analysis.isoformat(),
            decision_time=cutoff.isoformat(),
            source=selected_source,
            source_id=normalized.source_id or None,
            source_ids=lineage_source_ids,
            revisions=revisions,
            completeness=normalized.completeness,
            freshness=normalized.freshness,
            reported_total=reported,
            limitations=limitations,
            conventions=conventions,
            provider=provider,
            lineage={"known_at": selected_known_at, "normaliser_source_id": normalized.source_id},
        )

    reported_total = math.fsum(float(value) for value in normalized.frame["weight"])
    overlap_frame = normalized.frame.copy()
    if "exposure_type" not in overlap_frame.columns:
        overlap_frame["exposure_type"] = overlap_frame.get("instrument_type", pd.Series("security", index=overlap_frame.index))
    coverage = _normalise_snapshot(
        instrument_id,
        selected_date.isoformat(),
        normalized.source_id,
        overlap_frame,
        selection_warning,
        cutoff.date(),
        known_at=selected_known_at,
    )
    if coverage.status == "missing" and coverage.warnings:
        limitations.extend(coverage.warnings)

    # The overlap mapper has already merged exact duplicate identifiers. Use
    # its typed identities and direct holdings as the source for all buckets.
    cash_weight = math.fsum(item.weight for item in coverage.holdings if item.exposure_type == "cash")
    derivative_weight = math.fsum(item.weight for item in coverage.holdings if item.exposure_type == "derivative")
    fund_weight = math.fsum(item.weight for item in coverage.holdings if item.exposure_type == "fund")
    security_items = [item for item in coverage.holdings if item.exposure_type == "security"]
    mapped_items = [
        item
        for item in security_items
        if not require_canonical_identity or _mapped_identity(identity_map, item.identity) is not None
    ]
    mapped_weight = math.fsum(item.weight for item in mapped_items)
    unresolved_rows = overlap_frame.loc[overlap_frame.apply(lambda row: _typed_identity(row) is None, axis=1)]
    unresolved_weight = math.fsum(float(value) for value in unresolved_rows["weight"])
    unresolved_weight += fund_weight
    untyped_cash_derivative_weight = math.fsum(
        float(row["weight"])
        for _, row in unresolved_rows.iterrows()
        if _exposure_type([row]) in {"cash", "derivative"}
    )
    unresolved_identity_items = [item for item in security_items if item not in mapped_items]
    unresolved_weight += math.fsum(item.weight for item in unresolved_identity_items)
    unresolved_weight += math.fsum(item.weight for item in coverage.holdings if item.exposure_type == "unknown")
    if unresolved_identity_items:
        limitations.append(
            "Security weight without an unambiguous canonical identity-master mapping is retained as unresolved."
        )

    # Identity-master results, when supplied, take precedence. Explicit issuer
    # claims still provide the existing economic grouping for listing variants.
    economic: dict[str, dict[str, object]] = {}
    for item in mapped_items:
        canonical = _canonical_key(item.identity, item.issuer, item.company, identity_map)
        bucket = economic.setdefault(
            canonical,
            {
                "weight": 0.0,
                "identities": [],
                "display_names": [],
                "sectors": [],
                "countries": [],
                "currencies": [],
                "industries": [],
                "domiciles": [],
                "economic_currencies": [],
                "factors": [],
                "cap_buckets": [],
            },
        )
        bucket["weight"] = float(bucket["weight"]) + item.weight
        bucket["identities"].append(item.identity)
        bucket["display_names"].append(item.display_name)
        for dimension in ("sectors", "countries", "currencies"):
            field = {"sectors": "sector", "countries": "country", "currencies": "currency"}[dimension]
            if getattr(item, field):
                bucket[dimension].append((getattr(item, field), item.weight))
        for dimension, bucket_name in {
            "industry": "industries",
            "domicile": "domiciles",
            "economic_currency": "economic_currencies",
            "factor": "factors",
            "cap_bucket": "cap_buckets",
        }.items():
            reported = reported_dimensions.get(item.identity, {}).get(dimension)
            if reported:
                reported_value, evidenced_weight = reported
                evidenced = min(item.weight, evidenced_weight)
                if evidenced > 0:
                    bucket[bucket_name].append((reported_value, evidenced))
        if not item.issuer and not item.company and not _mapped_identity(identity_map, item.identity):
            limitations.append(f"Issuer-level grouping is unavailable for {item.identity}; other listings may remain separate.")

    economic_rows = []
    for key, values in sorted(economic.items()):
        for field, dimension in {
            "industries": "industry",
            "domiciles": "domicile",
            "economic_currencies": "economic currency",
            "factors": "factor",
            "cap_buckets": "cap bucket",
        }.items():
            if len({_clean_text(value) for value, _ in values[field] if _clean_text(value)}) > 1:
                limitations.append(f"Conflicting reported {dimension} evidence across listings was excluded for {key}.")
        row = {
            "identity": key,
            "display_name": min(values["display_names"]),
            "weight": round(float(values["weight"]), 12),
            "listing_identities": tuple(sorted(set(values["identities"]))),
        }
        # Listings of one issuer may trade in different currencies; keep every listing's currency weight.
        currency_weights: dict[str, float] = {}
        for currency, listing_weight in values["currencies"]:
            label = _clean_text(currency)
            if label:
                currency_weights[label] = currency_weights.get(label, 0.0) + float(listing_weight)
        row["currency_weights"] = {label: round(amount, 12) for label, amount in sorted(currency_weights.items())}
        for dimension, field in {
            "sector": "sectors",
            "country": "countries",
            "currency": "currencies",
            "industry": "industries",
            "domicile": "domiciles",
            "economic_currency": "economic_currencies",
            "factor": "factors",
            "cap_bucket": "cap_buckets",
        }.items():
            row[dimension], row[f"{dimension}_weight"] = _single_weighted_value(values[field])
        economic_rows.append(row)
    economic_rows.sort(key=lambda row: (-row["weight"], row["identity"]))
    concentration = _concentration(
        economic_rows, mapped_weight, reported_total, minimum_aggregate_coverage
    )
    resolved_direct_holdings = tuple(
        item for item in coverage.holdings if item.exposure_type != "security" or item in mapped_items
    )
    exposures = _exposures(economic_rows, resolved_direct_holdings)
    exposure_coverage = _exposure_coverage(
        economic_rows, mapped_weight, reported_total, minimum_aggregate_coverage
    )
    normalized_exposures = _normalized_exposures(
        exposures, exposure_coverage
    )
    for dimension, evidence in exposure_coverage.items():
        if evidence["status"] == "unavailable":
            limitations.append(f"{dimension.replace('_', ' ').title()} exposure is unavailable because no unambiguous reported evidence was supplied.")
        elif evidence["status"] == "partial":
            limitations.append(f"{dimension.replace('_', ' ').title()} exposure coverage is partial; missing values were not treated as zero.")

    metrics, metric_coverage, metric_limitations = _aggregate_fundamentals(
        economic_rows,
        mapped_items,
        constituent_fundamentals,
        identity_map or {},
        cutoff,
        analysis,
        minimum_aggregate_coverage,
        reported_total,
        # Equity-only denominator: cash and derivatives are excluded; held funds stay in and count as uncovered.
        max(0.0, reported_total - cash_weight - derivative_weight - untyped_cash_derivative_weight),
    )
    limitations.extend(metric_limitations)

    unresolved_details: list[dict[str, object]] = []
    for item in coverage.holdings:
        if item.exposure_type == "security" and item not in mapped_items:
            unresolved_details.append(
                {
                    "identity": item.identity,
                    "display_name": item.display_name,
                    "weight": round(item.weight, 12),
                    "exposure_type": item.exposure_type,
                    "reason_code": "canonical_identity_mapping_unavailable_or_ambiguous",
                }
            )
        elif item.exposure_type in {"fund", "unknown"}:
            unresolved_details.append(
                {
                    "identity": item.identity,
                    "display_name": item.display_name,
                    "weight": round(item.weight, 12),
                    "exposure_type": item.exposure_type,
                    "reason_code": {
                        "fund": "recursive_fund_look_through_unavailable",
                        "unknown": "exposure_type_unavailable",
                    }[item.exposure_type],
                }
            )
    for _, row in unresolved_rows.iterrows():
        unresolved_details.append(
            {
                "identity": None,
                "display_name": _clean_text(row.get("security", row.get("name"))) or "Unidentified holding",
                "weight": round(float(row["weight"]), 12),
                "exposure_type": _clean_text(row.get("exposure_type", row.get("instrument_type"))) or "unknown",
                "source_id": _clean_text(row.get("source_id")) or None,
                "reason_code": "typed_holding_identity_unavailable",
            }
        )

    delta = math.fsum((mapped_weight, cash_weight, derivative_weight, unresolved_weight)) - reported_total
    if abs(delta) > 1e-9:
        # Preserve conservation without manufacturing a resolved exposure.
        unresolved_weight += reported_total - math.fsum((mapped_weight, cash_weight, derivative_weight, unresolved_weight))
        delta = math.fsum((mapped_weight, cash_weight, derivative_weight, unresolved_weight)) - reported_total
        limitations.append("Unclassified residual weight is retained in unresolved exposure to conserve the provider total.")
    total_weight_status = _weight_total_status(reported_total)
    if total_weight_status == "under_100":
        limitations.append("Reported holdings total is below 100%; disclosed holdings coverage is partial.")
    elif total_weight_status == "over_100":
        limitations.append("Reported holdings total is above 100%; weights are shown as reported and are not rescaled.")
    if normalized.freshness == "stale":
        limitations.append(f"Holdings are older than the configured maximum age of {max_holdings_age_days} days at decision time.")
    if fund_weight > 0:
        limitations.append("Fund-of-funds exposure is shown in unresolved weight; recursive fund look-through is unavailable.")
    if any(item.exposure_type == "derivative" for item in coverage.holdings):
        limitations.append("Derivative weights are kept separate; underlying exposure is not inferred without explicit evidence.")

    fundamentals_partial = mapped_weight > 0 and any(
        metric_coverage[name]["covered_weight"] < mapped_weight - 1e-9 for name in ("pe_ratio", "roic")
    )
    status = (
        "stale"
        if normalized.freshness == "stale"
        else "partial"
        if normalized.completeness != "full" or unresolved_weight > _RECONCILIATION_TOLERANCE
        or fundamentals_partial
        or total_weight_status == "under_100"
        or "Holdings rows not known" in (selection_warning or "")
        else "available"
    )
    if require_canonical_identity and not identity_map:
        status = "unavailable"
        limitations.append("Canonical identity-master evidence is unavailable; constituent look-through values are withheld.")
    elif require_canonical_identity and mapped_weight <= 0:
        status = "unavailable"
        limitations.append("No holdings have an unambiguous canonical identity-master mapping.")
    elif total_weight_status == "over_100":
        status = "overreported"
    return LookThroughSummary(
        instrument_id=str(instrument_id),
        status=status,
        holdings_date=selected_date.isoformat(),
        analysis_date=analysis.isoformat(),
        decision_time=cutoff.isoformat(),
        source=selected_source,
        source_id=normalized.source_id,
        source_ids=lineage_source_ids,
        revision_lineage=revisions,
        completeness=normalized.completeness,
        freshness=normalized.freshness,
        provider_coverage=min(1.0, max(0.0, reported_total)),
        provider_coverage_weight=round(reported_total, 12),
        reported_total_weight=round(reported_total, 12),
        mapped_weight=round(mapped_weight, 12),
        cash_weight=round(cash_weight, 12),
        derivative_weight=round(derivative_weight, 12),
        unresolved_weight=round(unresolved_weight, 12),
        fund_weight=round(fund_weight, 12),
        reconciliation_delta=round(delta, 12),
        total_weight_status=total_weight_status,
        concentration=concentration,
        exposures=exposures,
        exposure_coverage=exposure_coverage,
        fundamental_data_coverage=metric_coverage,
        calculated_metrics=metrics,
        provider_reported_metrics=provider,
        lineage={
            "known_at": selected_known_at,
            "normaliser_source_id": normalized.source_id,
            "source_ids": lineage_source_ids,
            "revisions": revisions,
            "authority": normalized.authority,
            "confidence": normalized.confidence,
            "identity_resolution": dict(identity_resolution or {
                "status": "supplied" if identity_map else "listing_identity_only",
                "method": "canonical identity master" if identity_map else "reported typed holding identity",
                "mapped_identity_count": len(identity_map or {}),
                "effective_at": analysis.isoformat(),
                "decision_time": cutoff.isoformat(),
            }),
            "exposure_evidence": {
                dimension: {
                    "label": "provider_reported_holdings_dimension",
                    "source": selected_source,
                    "source_ids": lineage_source_ids,
                    "as_of": selected_date.isoformat(),
                    "known_at": selected_known_at,
                    "method": "reported portfolio weight; missing values excluded",
                }
                for dimension in exposure_coverage
            },
            "unresolved_holdings": tuple(unresolved_details),
        },
        aggregation_conventions=conventions,
        limitations=tuple(dict.fromkeys(limitations)),
        normalized_exposures=normalized_exposures,
        minimum_aggregate_coverage=minimum_aggregate_coverage,
    )


_AGGREGATION_CONVENTIONS = (
    "Holdings are normalised with data.fund_holdings.normalise_holdings; exact duplicate rows are removed by that contract.",
    "Typed ISIN, namespace-qualified identifier, and explicit cash identities reuse features.overlap identity mapping.",
    "Economic concentration merges typed listings sharing an explicit issuer/company key or a supplied identity-map key.",
    "Industry, domicile, economic-currency, factor, and cap-bucket exposures use only unambiguous values explicitly reported on selected holdings rows; no classifications or factor scores are inferred.",
    "Provider-reported dimensions retain the selected holdings source, as-of date, known-at time, weight coverage, and an explicit minimum aggregate coverage gate.",
    "Covered-weight-normalised exposures and constituent aggregates are withheld below 80% of both mapped operating-company weight and total portfolio weight by default; the threshold is configurable from zero to one.",
    "Reported exposure coverage is measured against mapped operating-company weight; missing dimension values are omitted and reported as unavailable or partial.",
    "Mapped, cash, derivative, and unresolved weights use reported portfolio weights; reconciliation tolerance is 1e-9 and no category is renormalised.",
    "Any total differing from 100% by more than 1e-9 is explicitly flagged, even inside the holdings normaliser's acceptance band.",
    "Any total differing from 100% by more than 1e-9 is explicitly flagged, even inside the holdings normaliser's acceptance band.",
    "Funds are included in unresolved weight and separately disclosed as fund weight; recursive look-through is not calculated.",
    "Top holding shares are gross portfolio weights; HHI normalises mapped operating-company economic weights to mapped weight, and effective holdings = 1 / HHI.",
    "Look-through P/E is covered weight divided by weighted earnings yield, where each constituent yield is 1 / P/E; negative P/E contributes negative earnings yield, zero P/E is excluded, and nonpositive aggregate yield has no P/E result.",
    "ROIC is an arithmetic weight-average over mapped constituents with finite, point-in-time ROIC evidence only.",
    "Fundamental coverage is reported per metric against both mapped operating-company weight and total reported portfolio weight.",
    "Facts with an available-at/known-at after decision time or an as-of date after analysis date are excluded.",
    "Provider headline metrics remain provider-reported and are never used as calculated constituent results.",
)


_NEWER_SKIPPED = (
    "Newer holdings snapshots not yet known by the decision time or not matching the requested source were skipped."
)
_SEVERAL_SHARE_CLASSES = "Holdings carry several share classes and none was requested; a parent cannot be formed."
_NO_KNOWN_AT = "Holdings known-at time is unavailable; point-in-time availability cannot be established."


def _scope_to_parent(frame: pd.DataFrame, instrument_id: str, share_class_id: str | None) -> pd.DataFrame:
    """Keep rows owned by ``instrument_id``; legacy ``etf_id``-only rows are scoped the same way.

    A row whose ``instrument_id`` and ``etf_id`` disagree has an ambiguous parent and is excluded, so two
    ETFs can never be mixed into one parent. A share-class filter keeps rows of that class and rows
    that carry no share class (a parent-level portfolio).
    """
    parents = [name for name in ("instrument_id", "etf_id") if name in frame.columns]
    if parents:
        named = pd.Series(False, index=frame.index)
        foreign = pd.Series(False, index=frame.index)
        for name in parents:
            values = frame[name].map(lambda value: value.strip() if isinstance(value, str) else "")
            named |= values.eq(instrument_id)
            foreign |= values.ne("") & values.ne(instrument_id)
        frame = frame.loc[named & ~foreign]
    if share_class_id and "share_class_id" in frame.columns:
        classes = frame["share_class_id"].map(_clean_text)
        frame = frame.loc[classes.eq("") | classes.eq(share_class_id)]
    return frame.copy()


def _select_holdings(
    holdings: pd.DataFrame,
    instrument_id: str,
    cutoff: datetime,
    analysis: date,
    holdings_date: str | date | datetime | None,
    source: str | None,
    share_class_id: str | None = None,
) -> tuple[pd.DataFrame, date | None, str | None, str | None, str | None]:
    """Select one acquisition: authority first, then vintage, within the point-in-time window.

    A usable row satisfies ``as_of <= known_at <= decision time``; rows without ``known_at`` or known
    before their own as-of date are invalid. Rows are grouped by ``source_id`` (one acquisition) and
    never combined across groups, with or without an explicit ``source``.
    """
    frame = _scope_to_parent(holdings, instrument_id, share_class_id)
    if frame.empty:
        return frame, None, source, None, None
    if not share_class_id and "share_class_id" in frame.columns:
        classes = {value for value in frame["share_class_id"].map(_clean_text) if value}
        if len(classes) > 1:
            return frame.iloc[0:0], None, source, _SEVERAL_SHARE_CLASSES, None
    date_column = next((name for name in ("as_of", "as_of_date") if name in frame.columns), None)
    if date_column is None:
        return frame.iloc[0:0], None, source, "The holdings snapshot has no as-of date.", None
    if not any(name in frame.columns for name in ("known_at", "available_at")):
        return frame.iloc[0:0], None, source, _NO_KNOWN_AT, None
    requested_date = _as_date(holdings_date) if holdings_date is not None else None

    work = frame.assign(
        _lt_date=frame[date_column].map(_as_date),
        _lt_known=[
            normalise_event_decision_time(_first_present(record, "known_at", "available_at"))
            for record in frame.to_dict("records")
        ],
    )
    work = work.loc[work["_lt_date"].notna()]
    if work.empty:
        return frame.iloc[0:0], None, source, "The holdings snapshot has no as-of date.", None
    if requested_date is not None:
        work = work.loc[work["_lt_date"].eq(requested_date)]
        if work.empty:
            return frame.iloc[0:0], requested_date, source, "No holdings snapshot is dated on the requested date.", None
    work = work.loc[work["_lt_date"].map(lambda value: value <= analysis)]
    if work.empty:
        return frame.iloc[0:0], None, source, "No holdings snapshot dated on or before the analysis date exists.", None

    known_values = list(work["_lt_known"])
    row_dates = list(work["_lt_date"])
    visible = pd.Series(
        [known is not None and known.date() >= row_date and known <= cutoff for row_date, known in zip(row_dates, known_values)],
        index=work.index,
    )
    latest_date = max(row_dates)
    usable = work.loc[visible]
    if source is not None and "source" in usable.columns:
        usable = usable.loc[usable["source"].map(_clean_text).eq(source)]
    if usable.empty:
        if all(known is None for known in known_values):
            reason = _NO_KNOWN_AT
        elif any(known is not None and known.date() < row_date for row_date, known in zip(row_dates, known_values)) and not visible.any():
            reason = "Holdings known before their as-of date are invalid chronology and were excluded."
        elif visible.any():
            reason = "No holdings rows match the requested source."
        else:
            reason = "No holdings rows were known by the decision time."
        return frame.iloc[0:0], latest_date, source, reason, None

    group_column = "source_id" if "source_id" in usable.columns else None
    authorities = usable["authority"] if "authority" in usable.columns else pd.Series("", index=usable.index)
    row_sources = usable["source"] if "source" in usable.columns else pd.Series("", index=usable.index)
    keyed = usable.assign(
        _lt_group=usable[group_column].map(_clean_text) if group_column else "",
        _lt_rank=[
            holdings_authority_rank(_clean_text(authority) or _authority_for_source(_clean_text(row_source) or _clean_text(source)))
            for authority, row_source in zip(authorities, row_sources)
        ],
    )
    ordered: list[tuple[tuple[int, int, float, str], pd.DataFrame]] = []
    for (key_group, key_date), rows in keyed.groupby(["_lt_group", "_lt_date"], sort=True):
        latest_known = max(rows["_lt_known"])
        ordered.append(((int(rows["_lt_rank"].min()), -key_date.toordinal(), -latest_known.timestamp(), str(key_group)), rows))
    ordered.sort(key=lambda item: item[0])
    best_key, chosen_rows = ordered[0]
    if len(ordered) > 1 and ordered[1][0][:3] == best_key[:3]:
        return frame.iloc[0:0], latest_date, None, "Equal-authority holdings snapshots conflict for the selected date.", None
    chosen_date = chosen_rows["_lt_date"].iloc[0]
    chosen_group = chosen_rows["_lt_group"].iloc[0]
    # Lineage is computed from the selected acquisition only (never an excluded vendor group).
    known_at = max(chosen_rows["_lt_known"]).isoformat()

    warnings: list[str] = []
    same_acquisition = work["_lt_date"].eq(chosen_date)
    if group_column:
        same_acquisition &= work[group_column].map(_clean_text).eq(chosen_group)
    if bool((same_acquisition & ~visible).any()):
        warnings.append("Holdings rows not known by the decision time were excluded.")
    if latest_date > chosen_date:
        warnings.append(_NEWER_SKIPPED)
    if len(ordered) > 1:
        warnings.append("A lower-authority or older holdings snapshot was excluded.")

    selected = chosen_rows.drop(columns=["_lt_date", "_lt_known", "_lt_group", "_lt_rank"])
    if source is not None:
        selected_source = source
    else:
        source_values = sorted({_clean_text(value) for value in selected.get("source", pd.Series(dtype=object)) if _clean_text(value)})
        selected_source = source_values[0] if len(source_values) == 1 else None
    return selected, chosen_date, selected_source, "; ".join(warnings) or None, known_at


def _aggregate_fundamentals(
    economic_rows: list[dict[str, object]],
    mapped_items: list[object],
    fundamentals: pd.DataFrame | None,
    identity_map: Mapping[str, str],
    cutoff: datetime,
    analysis: date,
    minimum_aggregate_coverage: float,
    reported_total: float,
    equity_weight: float,
) -> tuple[dict[str, dict[str, object]], dict[str, dict[str, object]], list[str]]:
    mapped_weight = math.fsum(float(row["weight"]) for row in economic_rows)
    portfolio_denominator = max(1.0, reported_total)
    empty_coverage: dict[str, dict[str, object]] = {
        name: {
            "covered_weight": 0.0,
            "mapped_weight": round(mapped_weight, 12),
            "coverage_fraction": 0.0,
            "portfolio_coverage_fraction": 0.0,
            "portfolio_weight_denominator": round(portfolio_denominator, 12),
            "equity_coverage_fraction": 0.0,
            "minimum_coverage": minimum_aggregate_coverage,
            "status": "unavailable",
        }
        for name in _METRIC_NAMES
    }
    metrics: dict[str, dict[str, object]] = {
        "pe_ratio": {
            "status": "unavailable",
            "value": None,
            "method": "covered_weight / weighted_earnings_yield",
            "reason_code": "constituent_fundamental_evidence_unavailable",
            "coverage_fraction": 0.0,
            "portfolio_coverage_fraction": 0.0,
            "minimum_coverage": minimum_aggregate_coverage,
        },
    }
    for name in _WEIGHTED_MEAN_METRICS:
        metrics[name] = {
            "status": "unavailable",
            "value": None,
            "method": "covered-constituent arithmetic weight average",
            "reason_code": "constituent_fundamental_evidence_unavailable",
            "coverage_fraction": 0.0,
            "portfolio_coverage_fraction": 0.0,
            "minimum_coverage": minimum_aggregate_coverage,
        }
    limitations: list[str] = []
    if fundamentals is None or not isinstance(fundamentals, pd.DataFrame) or fundamentals.empty or not fundamentals.columns.is_unique:
        limitations.append("Constituent fundamental evidence is unavailable; provider headline metrics remain separate.")
        return metrics, empty_coverage, limitations

    rows: list[dict[str, object]] = []
    for row in fundamentals.to_dict("records"):
        known = _fundamental_known_at(row)
        effective = _as_date(row.get("as_of_date", row.get("as_of")))
        if known is None or known > cutoff or effective is None or effective > analysis:
            continue
        if not _clean_text(row.get("source_id")):
            limitations.append("Constituent fundamental rows without source lineage were excluded.")
            continue
        rows.append(row)

    holdings_by_key: dict[str, list[object]] = {}
    for holding in mapped_items:
        key = _canonical_key(holding.identity, holding.issuer, holding.company, identity_map)
        holdings_by_key.setdefault(key, []).append(holding)
    selected_metrics: dict[str, list[tuple[float, float, object, Mapping[str, object]]]] = {
        name: [] for name in _METRIC_NAMES
    }
    covered_weights = {name: 0.0 for name in _METRIC_NAMES}
    weighted_sums = {name: 0.0 for name in _WEIGHTED_MEAN_METRICS}
    weighted_yield = 0.0
    for economic in economic_rows:
        key = str(economic["identity"])
        # Resolve each listing separately: different listing prices can produce
        # different P/Es for one issuer without contradictory evidence.
        for holding in holdings_by_key.get(key, []):
            holding_keys = {key, holding.identity}
            if holding.issuer:
                holding_keys.add(holding.issuer)
            if holding.company:
                holding_keys.add(holding.company)
            holding_keys = {value.casefold() for value in holding_keys}
            holding_identities = {holding.identity.casefold()}
            matches = [row for row in rows if _fundamental_matches(row, holding_keys, holding_identities)]
            if not matches:
                continue
            matches.sort(key=_vintage_sort_key)
            weight = float(holding.weight)
            # P/E and ROIC are dimensionless; reporting/listing currencies do
            # not exclude them. Keep listing identity in contributor lineage.
            listing = holding.identity
            pe_row, pe_conflict = _latest_metric_row(matches, "pe_ratio", analysis)
            if pe_conflict:
                limitations.append(f"Conflicting same-vintage constituent P/E evidence was excluded for {listing}.")
            for name, label in _WEIGHTED_MEAN_METRICS.items():
                metric_row, conflict = _latest_metric_row(matches, name, analysis)
                if conflict:
                    limitations.append(f"Conflicting same-vintage constituent {label} evidence was excluded for {listing}.")
                value = _finite_number(metric_row.get(name)) if metric_row is not None else None
                if value is not None:
                    covered_weights[name] += weight
                    weighted_sums[name] += weight * value
                    selected_metrics[name].append((weight, value, listing, metric_row))
            pe = _finite_number(pe_row.get("pe_ratio")) if pe_row is not None else None
            if pe is not None:
                if pe == 0:
                    limitations.append(f"Zero P/E evidence was excluded to avoid division by zero for {listing}.")
                else:
                    yld = 1.0 / pe
                    if math.isfinite(yld):
                        covered_weights["pe_ratio"] += weight
                        weighted_yield += weight * yld
                        selected_metrics["pe_ratio"].append((weight, pe, listing, pe_row))
                    else:
                        limitations.append(f"Nonfinite earnings yield was excluded for {listing}.")

    pe_covered = covered_weights["pe_ratio"]
    for name in _METRIC_NAMES:
        covered = covered_weights[name]
        empty_coverage[name] = {
            "covered_weight": round(covered, 12),
            "mapped_weight": round(mapped_weight, 12),
            "coverage_fraction": round(covered / mapped_weight, 12) if mapped_weight > 0 else 0.0,
            "portfolio_coverage_fraction": round(covered / portfolio_denominator, 12),
            "portfolio_weight_denominator": round(portfolio_denominator, 12),
            "equity_coverage_fraction": round(covered / equity_weight, 12) if equity_weight > 0 else 0.0,
            "minimum_coverage": minimum_aggregate_coverage,
            "status": "available" if mapped_weight > 0 and covered / mapped_weight >= minimum_aggregate_coverage and covered / portfolio_denominator >= minimum_aggregate_coverage else "partial" if covered > 0 else "unavailable",
        }
    if pe_covered > 0 and math.isfinite(weighted_yield) and weighted_yield > 0:
        pe_value = pe_covered / weighted_yield
        if math.isfinite(pe_value):
            metrics["pe_ratio"] = {
                "status": "available",
                "value": pe_value,
                "covered_weight": round(pe_covered, 12),
                "weighted_earnings_yield": weighted_yield / pe_covered,
                "method": "covered_weight / weighted_earnings_yield",
                "negative_earnings_convention": "Negative P/E contributes its negative earnings yield; nonpositive aggregate yield has no reported P/E.",
                "contributors": tuple(
                    {
                        "identity": key,
                        "weight": round(weight, 12),
                        "pe_ratio": value,
                        "source_id": _clean_text(row.get("source_id")),
                        "as_of_date": _as_date(row.get("as_of_date", row.get("as_of"))).isoformat(),
                        "available_at": _fundamental_known_at(row).isoformat(),
                        "known_at": _fundamental_known_at(row).isoformat(),
                    }
                    for weight, value, key, row in selected_metrics["pe_ratio"]
                ),
            }
    elif pe_covered > 0:
        metrics["pe_ratio"] = {
            "status": "unavailable",
            "value": None,
            "covered_weight": round(pe_covered, 12),
            "weighted_earnings_yield": weighted_yield / pe_covered if math.isfinite(weighted_yield) else None,
            "method": "covered_weight / weighted_earnings_yield",
            "negative_earnings_convention": "Negative P/E contributes its negative earnings yield; nonpositive aggregate yield has no reported P/E.",
            "reason_code": "nonpositive_aggregate_earnings_yield" if math.isfinite(weighted_yield) else "nonfinite_aggregate_earnings_yield",
        }
        if math.isfinite(weighted_yield):
            limitations.append("Aggregate earnings yield is zero or negative; calculated look-through P/E is unavailable.")
        else:
            limitations.append("Aggregate earnings yield is nonfinite; calculated look-through P/E is unavailable.")
    for name, label in _WEIGHTED_MEAN_METRICS.items():
        covered = covered_weights[name]
        if covered > 0 and math.isfinite(weighted_sums[name]):
            metrics[name] = {
                "status": "available",
                "value": weighted_sums[name] / covered,
                "covered_weight": round(covered, 12),
                "method": "covered-constituent arithmetic weight average",
                "contributors": tuple(
                    {
                        "identity": key,
                        "weight": round(weight, 12),
                        name: value,
                        "source_id": _clean_text(row.get("source_id")),
                        "as_of_date": _as_date(row.get("as_of_date", row.get("as_of"))).isoformat(),
                        "available_at": _fundamental_known_at(row).isoformat(),
                        "known_at": _fundamental_known_at(row).isoformat(),
                    }
                    for weight, value, key, row in selected_metrics[name]
                ),
            }
        elif covered > 0:
            metrics[name]["reason_code"] = f"nonfinite_weighted_{name}"
            limitations.append(f"Weighted {label} arithmetic was nonfinite; the aggregate is unavailable.")
    if any(covered_weights[name] < mapped_weight for name in ("pe_ratio", "roic")):
        limitations.append("Missing or unusable constituent metrics lower fundamental-data coverage; missing values were not treated as zero.")
    for name, covered in covered_weights.items():
        fraction = covered / mapped_weight if mapped_weight > 0 else 0.0
        portfolio_fraction = covered / portfolio_denominator
        metrics[name]["coverage_fraction"] = fraction
        metrics[name]["portfolio_coverage_fraction"] = portfolio_fraction
        metrics[name]["equity_coverage_fraction"] = covered / equity_weight if equity_weight > 0 else 0.0
        metrics[name]["minimum_coverage"] = minimum_aggregate_coverage
        if metrics[name].get("status") == "available" and (
            fraction < minimum_aggregate_coverage or portfolio_fraction < minimum_aggregate_coverage
        ):
            metrics[name].update(
                status="unavailable",
                value=None,
                reason_code="minimum_aggregate_coverage_not_met",
            )
            limitations.append(
                f"Calculated {name.replace('_', ' ')} is withheld because mapped coverage is {fraction:.1%} and portfolio coverage is {portfolio_fraction:.1%}; the minimum is {minimum_aggregate_coverage:.1%}."
            )
        elif metrics[name].get("status") == "unavailable" and covered <= 0:
            metrics[name]["reason_code"] = "no_usable_pit_constituent_metric"
    return metrics, empty_coverage, limitations


def _concentration(
    rows: list[dict[str, object]],
    mapped_weight: float,
    reported_total: float,
    minimum_aggregate_coverage: float,
) -> dict[str, object]:
    if mapped_weight <= 0:
        return {
            "top_holdings": (), "top_5_share": None, "top_10_share": None, "top_5_share_covered": None,
            "top_10_share_covered": None, "hhi": None, "hhi_gross_weight_squared": None,
            "effective_number_of_holdings": None, "denominator_weight": 0.0,
            "denominator": "mapped operating-company weight", "coverage_fraction": 0.0,
            "mapped_to_reported_weight_fraction": 0.0, "minimum_coverage": minimum_aggregate_coverage,
            "status": "unavailable", "reason_code": "look_through_evidence_unavailable",
        }
    square_sum = math.fsum(float(row["weight"]) ** 2 for row in rows)
    hhi = square_sum / (mapped_weight**2) if mapped_weight > 0 else 0.0
    top_5 = math.fsum(float(row["weight"]) for row in rows[:5])
    top_10 = math.fsum(float(row["weight"]) for row in rows[:10])
    coverage_fraction = mapped_weight / max(1.0, reported_total)
    # Normalised aggregates are published only at or above the coverage gate;
    # gross weights and coverage stay visible so the gap itself is evidenced.
    covered = coverage_fraction >= minimum_aggregate_coverage
    return {
        "top_holdings": tuple(rows[:10]),
        "top_5_share": round(top_5, 12),
        "top_10_share": round(top_10, 12),
        "top_5_share_covered": round(top_5 / mapped_weight, 12) if covered else None,
        "top_10_share_covered": round(top_10 / mapped_weight, 12) if covered else None,
        "hhi": round(hhi, 12) if covered else None,
        "hhi_gross_weight_squared": round(square_sum, 12),
        "effective_number_of_holdings": round(1.0 / hhi, 12) if covered and hhi > 0 else None,
        "denominator_weight": round(mapped_weight, 12),
        "denominator": "mapped operating-company weight",
        "coverage_fraction": round(coverage_fraction, 12),
        "mapped_to_reported_weight_fraction": round(mapped_weight / reported_total, 12) if reported_total > 0 else 0.0,
        "minimum_coverage": minimum_aggregate_coverage,
        "status": "available" if covered else "partial",
        **({} if covered else {"reason_code": "minimum_aggregate_coverage_not_met"}),
    }


# Columns the holdings normaliser keeps when it removes exact duplicate rows.
# Rows identical on these columns are one holding, so they are one evidence row.
_NORMALISER_SECURITY_COLUMNS = (
    "security", "holding_name", "security_name", "name", "ticker", "symbol", "isin", "holding_id", "security_id",
)
_NORMALISER_WEIGHT_COLUMNS = ("weight", "weight_decimal", "weight_percent", "weight_pct")
_NORMALISER_ROW_COLUMNS = (
    "isin", "ticker", "sector", "region", "country", "currency", "issuer", "company", "holding_id",
    "holding_id_namespace", "security_id", "security_id_namespace", "exchange", "venue", "identity_type",
    "identity_namespace", "identity_value", "instrument_type", "field_name", "field", "value", "page",
    "source_page", "status", "confidence",
)


def _reported_dimensions(
    frame: pd.DataFrame,
) -> tuple[dict[str, dict[str, tuple[str, float]]], list[str]]:
    """Return each typed identity's unambiguous label and the weight that reports it.

    Rows that repeat a typed identity are merged later, so a label reported by
    only some of them evidences only that share of the merged weight. Exact
    duplicate rows (as removed by the holdings normaliser) count once.
    """
    fields = ("industry", "domicile", "economic_currency", "factor", "cap_bucket", "currency")
    security_column = next((c for c in _NORMALISER_SECURITY_COLUMNS if c in frame.columns), None)
    weight_column = next((c for c in _NORMALISER_WEIGHT_COLUMNS if c in frame.columns), None)
    scale = 0.01 if weight_column in {"weight_percent", "weight_pct"} else 1.0
    key_columns = list(
        dict.fromkeys(
            c for c in (security_column, weight_column, *_NORMALISER_ROW_COLUMNS) if c and c in frame.columns
        )
    )
    # One entry per deduplicated holding: its weight counts once and every
    # dimension claim it carries is kept, so row order cannot pick a label.
    holdings: dict[tuple[str, ...], tuple[str, float, dict[str, set[str]]]] = {}
    for _, row in frame.iterrows():
        identity = _typed_identity(row)
        if identity is None:
            continue
        key = tuple(_clean_text(row.get(column)) for column in key_columns)
        if key not in holdings:
            raw_weight = pd.to_numeric(row.get(weight_column), errors="coerce") if weight_column else math.nan
            weight = float(raw_weight) * scale if math.isfinite(raw_weight) else 0.0
            holdings[key] = (identity, weight, {field: set() for field in fields})
        claims = holdings[key][2]
        for field in fields:
            value = _clean_text(row.get(field))
            if field == "currency":
                value = value.upper()
            if value:
                claims[field].add(value)
    grouped: dict[str, dict[str, dict[str, float]]] = {}
    limitations: list[str] = []
    for identity, weight, claims in holdings.values():
        values = grouped.setdefault(identity, {field: {} for field in fields})
        for field, labels in claims.items():
            if len(labels) == 1:
                value = next(iter(labels))
                values[field][value] = values[field].get(value, 0.0) + weight
            elif len(labels) > 1 and field != "currency":
                message = f"Conflicting reported {field.replace('_', ' ')} evidence was excluded for {identity}."
                if message not in limitations:
                    limitations.append(message)
    result: dict[str, dict[str, tuple[str, float]]] = {}
    for identity, values in grouped.items():
        resolved: dict[str, tuple[str, float]] = {}
        for field, entries in values.items():
            if len(entries) == 1:
                value, evidenced = next(iter(entries.items()))
                resolved[field] = (value, evidenced)
            elif len(entries) > 1 and field != "currency":
                limitations.append(f"Conflicting reported {field.replace('_', ' ')} evidence was excluded for {identity}.")
        result[identity] = resolved
    return result, limitations


def _exposures(economic_rows: list[dict[str, object]], direct_holdings: tuple[object, ...]) -> dict[str, object]:
    result: dict[str, dict[str, float]] = {
        name: {}
        for name in (
            "issuer", "sector", "country", "currency", "listing", "industry", "domicile",
            "economic_currency", "factor", "cap_bucket",
        )
    }
    for row in economic_rows:
        result["issuer"][str(row["identity"])] = round(float(row["weight"]), 12)
        for label, amount in row.get("currency_weights", {}).items():
            result["currency"][label] = round(result["currency"].get(label, 0.0) + float(amount), 12)
        for dimension in (
            "sector", "country", "industry", "domicile", "economic_currency", "factor", "cap_bucket"
        ):
            bucket = row[dimension]
            if bucket:
                result[dimension][str(bucket)] = round(
                    result[dimension].get(str(bucket), 0.0) + float(row[f"{dimension}_weight"]), 12
                )
    for item in direct_holdings:
        if item.exposure_type == "security":
            result["listing"][item.identity] = round(result["listing"].get(item.identity, 0.0) + item.weight, 12)
    return {name: dict(sorted(values.items())) for name, values in result.items()}


def _exposure_coverage(
    economic_rows: list[dict[str, object]],
    mapped_weight: float,
    reported_total: float,
    minimum_aggregate_coverage: float,
) -> dict[str, dict[str, object]]:
    dimensions = (
        "issuer", "sector", "country", "currency", "listing", "industry", "domicile",
        "economic_currency", "factor", "cap_bucket",
    )
    result: dict[str, dict[str, object]] = {}
    for dimension in dimensions:
        covered_weight = (
            mapped_weight
            if dimension in {"issuer", "listing"}
            else math.fsum(float(amount) for row in economic_rows for amount in row.get("currency_weights", {}).values())
            if dimension == "currency"
            else math.fsum(
                float(row[f"{dimension}_weight"])
                for row in economic_rows
                if _clean_text(row.get(dimension))
            )
        )
        if mapped_weight <= 0 or covered_weight <= 0:
            status = "unavailable"
            reason = "reported_dimension_evidence_unavailable"
        elif covered_weight < mapped_weight - 1e-9:
            status = "partial"
            reason = "reported_dimension_coverage_partial"
        else:
            status = "available"
            reason = None
        result[dimension] = {
            "status": status,
            "reason_code": reason,
            "covered_weight": round(covered_weight, 12),
            "mapped_weight": round(mapped_weight, 12),
            "coverage_fraction": round(covered_weight / mapped_weight, 12) if mapped_weight > 0 else 0.0,
            "portfolio_coverage_fraction": round(covered_weight / max(1.0, reported_total), 12),
            "portfolio_weight_denominator": round(max(1.0, reported_total), 12),
            "minimum_aggregate_coverage": minimum_aggregate_coverage,
            "aggregate_status": (
                "unavailable"
                if mapped_weight <= 0 or covered_weight <= 0
                else "available"
                if covered_weight / mapped_weight >= minimum_aggregate_coverage
                and covered_weight / max(1.0, reported_total) >= minimum_aggregate_coverage
                else "partial"
            ),
        }
    return result


def _normalized_exposures(
    exposures: Mapping[str, Mapping[str, float]],
    coverage: Mapping[str, Mapping[str, object]],
) -> dict[str, dict[str, float]]:
    result: dict[str, dict[str, float]] = {}
    for dimension, values in exposures.items():
        evidence = coverage.get(dimension, {})
        covered_weight = _finite_number(evidence.get("covered_weight")) or 0.0
        if covered_weight <= 0 or evidence.get("aggregate_status") != "available":
            result[dimension] = {}
            continue
        result[dimension] = {
            bucket: round(float(weight) / covered_weight, 12)
            for bucket, weight in values.items()
        }
    return result


def _canonical_key(identity: str, issuer: str | None, company: str | None, identity_map: Mapping[str, str] | None) -> str:
    if identity_map:
        mapped = _mapped_identity(identity_map, identity)
        if mapped and str(mapped).strip():
            return str(mapped).strip().casefold()
    issuer_key = (issuer or company or "").strip()
    return issuer_key.casefold() if issuer_key else identity


def _mapped_identity(identity_map: Mapping[str, str] | None, identity: str) -> str | None:
    if not identity_map:
        return None
    return next(
        (str(value) for key, value in identity_map.items() if str(key).casefold() == identity.casefold() and str(value).strip()),
        None,
    )


def _fundamental_keys(row: Mapping[str, object]) -> set[str]:
    result = set()
    for column in ("identity", "instrument_id", "issuer", "company"):
        value = _clean_text(row.get(column))
        if value:
            result.add(value.casefold())
    typed = _typed_identity(pd.Series(row))
    if typed:
        result.add(typed.casefold())
    return result


def _fundamental_known_at(row: Mapping[str, object]) -> datetime | None:
    """Point-in-time visibility of a constituent fact: ``known_at``; ``available_at`` only as a fallback."""
    known = normalise_event_decision_time(row.get("known_at"))
    return known if known is not None else normalise_event_decision_time(row.get("available_at"))


def _vintage_key(row: Mapping[str, object]) -> tuple[date | None, datetime | None]:
    return _as_date(row.get("as_of_date", row.get("as_of"))), _fundamental_known_at(row)


def _vintage_sort_key(row: Mapping[str, object]) -> tuple[date, datetime, str]:
    effective, known = _vintage_key(row)
    return (
        effective or date.min,
        known or datetime.min.replace(tzinfo=timezone.utc),
        _clean_text(row.get("source_id")),
    )


def _fundamental_matches(
    row: Mapping[str, object], holding_keys: set[str], holding_identities: set[str]
) -> bool:
    """Match a fact to a holding; a typed identity on the fact must equal a holding's typed identity.

    Issuer/company names never override a contradictory typed identifier.
    """
    typed = _typed_identity(pd.Series(row))
    if typed:
        return typed.casefold() in holding_identities
    return bool(holding_keys.intersection(_fundamental_keys(row)))


def _latest_metric_row(
    matches: list[Mapping[str, object]], field: str, analysis: date | None = None
) -> tuple[Mapping[str, object] | None, bool]:
    """Latest vintage declaring ``field``; conflicting same-vintage values return (None, True).

    A vintage declares a metric with a finite value, a ``<field>_as_of`` date, an explicit
    ``<field>_status``, a non-finite infinity value, or an explicit missing value on a record
    that carries no finite observation for another metric (preserving partial-schema updates
    such as a ROIC-only record without carrying stale P/E across an explicit retraction).
    A declared metric dated after ``analysis`` is skipped. If the winning latest vintage has
    a non-finite/unavailable value for ``field``, returns ``(None, False)``.
    """
    ordered = sorted(matches, key=_vintage_sort_key)
    candidates = []
    for row in ordered:
        effective = _as_date(row.get(f"{field}_as_of"))
        if analysis is not None and effective is not None and effective > analysis:
            continue
        raw_value = row.get(field)
        explicit_status = _clean_text(row.get(f"{field}_status"))
        has_other_finite_metric = any(
            other != field and _finite_number(row.get(other)) is not None for other in _METRIC_NAMES
        )
        explicit_inf = isinstance(raw_value, float) and math.isinf(raw_value)
        explicit_missing_retraction = (
            field in row
            and _finite_number(raw_value) is None
            and not has_other_finite_metric
        )
        if (
            effective is not None
            or _finite_number(raw_value) is not None
            or bool(explicit_status)
            or explicit_inf
            or explicit_missing_retraction
        ):
            candidates.append(row)
    if not candidates:
        return None, False
    latest_key = _vintage_key(candidates[-1])
    latest = [row for row in candidates if _vintage_key(row) == latest_key]
    if len({_finite_number(row.get(field)) for row in latest}) > 1:
        return None, True
    winner = latest[-1]
    if _finite_number(winner.get(field)) is None:
        return None, False
    return winner, False


def _provider_metrics(values: Mapping[str, object] | None) -> dict[str, dict[str, object]]:
    if not isinstance(values, Mapping):
        return {}
    return {
        str(name): {"label": "provider_reported", "value": value}
        for name, value in values.items()
        if pd.api.types.is_scalar(value) and not (not isinstance(value, (str, bytes)) and pd.isna(value))
    }


def _summary_from_unusable(
    *,
    instrument_id: str,
    status: str,
    holdings_date: str,
    analysis_date: str,
    decision_time: str,
    source: str | None,
    source_id: str | None,
    source_ids: tuple[str, ...],
    revisions: tuple[str, ...],
    completeness: str,
    freshness: str,
    reported_total: float,
    limitations: list[str],
    conventions: tuple[str, ...],
    provider: Mapping[str, Mapping[str, object]],
    lineage: Mapping[str, object],
) -> LookThroughSummary:
    total_status = _weight_total_status(reported_total) if reported_total > 0 else "unavailable"
    if status == "invalid":
        limitations = [*limitations, "Holdings failed the shared normalisation contract; reported weight is retained as unresolved."]
    if reported_total > 0 and total_status != "within_tolerance":
        limitations.append(f"Reported holdings total is {total_status.replace('_', ' ')}.")
    return LookThroughSummary(
        instrument_id, status, holdings_date, analysis_date, decision_time, source, source_id, source_ids, revisions,
        completeness, freshness, min(1.0, max(0.0, reported_total)), reported_total, round(reported_total, 12),
        0.0, 0.0, 0.0, round(reported_total, 12), 0.0, 0.0, total_status,
        {"top_holdings": (), "top_5_share": None, "top_10_share": None, "top_5_share_covered": None,
         "top_10_share_covered": None, "hhi": None, "hhi_gross_weight_squared": None,
         "effective_number_of_holdings": None, "denominator_weight": 0.0, "denominator": "mapped operating-company weight",
         "coverage_fraction": 0.0, "minimum_coverage": _DEFAULT_MINIMUM_AGGREGATE_COVERAGE,
         "status": "unavailable", "reason_code": "look_through_evidence_unavailable"},
        {
            name: {}
            for name in (
                "issuer", "sector", "country", "currency", "listing", "industry", "domicile",
                "economic_currency", "factor", "cap_bucket",
            )
        },
        {
            name: {
                "status": "unavailable",
                "reason_code": "reported_dimension_evidence_unavailable",
                "covered_weight": 0.0,
                "mapped_weight": 0.0,
                "coverage_fraction": 0.0,
                "portfolio_coverage_fraction": 0.0,
                "portfolio_weight_denominator": 1.0,
                "minimum_aggregate_coverage": _DEFAULT_MINIMUM_AGGREGATE_COVERAGE,
                "aggregate_status": "unavailable",
            }
            for name in (
                "issuer", "sector", "country", "currency", "listing", "industry", "domicile",
                "economic_currency", "factor", "cap_bucket",
            )
        },
        {
            name: {
                "covered_weight": 0.0,
                "mapped_weight": 0.0,
                "coverage_fraction": 0.0,
                "portfolio_coverage_fraction": 0.0,
                "portfolio_weight_denominator": max(1.0, reported_total),
                "minimum_coverage": _DEFAULT_MINIMUM_AGGREGATE_COVERAGE,
                "status": "unavailable",
            }
            for name in ("pe_ratio", "roic")
        },
        {
            "pe_ratio": {"status": "unavailable", "value": None, "reason_code": "look_through_evidence_unavailable"},
            "roic": {"status": "unavailable", "value": None, "reason_code": "look_through_evidence_unavailable"},
        },
        provider, lineage, conventions, tuple(dict.fromkeys(limitations)), False,
    )


def _empty_summary(
    instrument_id: str,
    analysis_date: str,
    decision_time: str | None,
    status: str,
    limitations: tuple[str, ...],
    conventions: tuple[str, ...],
    provider: Mapping[str, Mapping[str, object]],
) -> LookThroughSummary:
    return _summary_from_unusable(
        instrument_id=instrument_id,
        status=status,
        holdings_date="",
        analysis_date=analysis_date,
        decision_time=decision_time or "",
        source=None,
        source_id=None,
        source_ids=(),
        revisions=(),
        completeness="unavailable",
        freshness="unknown",
        reported_total=0.0,
        limitations=list(limitations),
        conventions=conventions,
        provider=provider,
        lineage={},
    )


def _safe_reported_total(frame: pd.DataFrame) -> float:
    column = next((name for name in ("weight", "weight_decimal", "weight_percent", "weight_pct") if name in frame), None)
    if column is None:
        return 0.0
    values = []
    for value in frame[column]:
        number = _finite_number(value)
        if number is None or number < 0:
            return 0.0
        values.append(number)
    total = math.fsum(values)
    if column in {"weight_percent", "weight_pct"}:
        total /= 100.0
    return total


def _weight_total_status(total: float) -> str:
    if total > 1.0 + _RECONCILIATION_TOLERANCE:
        return "over_100"
    if total < 1.0 - _RECONCILIATION_TOLERANCE:
        return "under_100"
    return "within_tolerance"


def _as_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _single_weighted_value(entries: list[tuple[object, float]]) -> tuple[str | None, float]:
    """Return the unambiguous value and only the listing weight that evidences it."""
    unique = {_clean_text(value) for value, _ in entries if _clean_text(value)}
    if len(unique) != 1:
        return None, 0.0
    return next(iter(unique)), round(math.fsum(float(weight) for value, weight in entries if _clean_text(value)), 12)


def _unique_text(values: object) -> tuple[str, ...]:
    if not isinstance(values, pd.Series):
        return ()
    return tuple(sorted({_clean_text(value) for value in values if _clean_text(value)}))


def _first_present(row: Mapping[str, object], *names: str) -> object:
    """First of ``names`` that is present and non-empty (``None``/blank/NaN/NaT count as empty)."""

    for name in names:
        value = row.get(name)
        if value is None or (isinstance(value, str) and not value.strip()) or (not isinstance(value, str) and pd.isna(value)):
            continue
        return value
    return None


def _available_or_known(row: Mapping[str, object]) -> object:
    """``available_at``, falling back to ``known_at`` when it is absent *or empty*."""

    return _first_present(row, "available_at", "known_at")
