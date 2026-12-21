"""Typed, local-only financial-institution metrics and deterministic stresses."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Mapping, Sequence

from etf_cockpit.analysis.peer_cohorts import (
    AdapterDefinition,
    AdapterRegistry,
    PeerCohortError,
)
from etf_cockpit.core.values import is_finite_number as _finite
from etf_cockpit.data.classification import InstrumentContextV2
from etf_cockpit.data.contracts import PRIMARY_SOURCE_AUTHORITIES, SourceAuthority


FINANCIAL_ADAPTER_CONTRACT = "financial-institution-adapter.v1"
FINANCIAL_FORMULA_VERSION = "financial-formulas.v1"
FINANCIAL_ADAPTER_ID = "sector:financials"
_PROHIBITED = frozenset(
    {
        "industrial_leverage",
        "free_cash_flow",
        "fcf",
        "dcf_value",
        "dcf",
        "altman_z",
        "altman_score",
        "pe_ratio",
        "generic_pe",
        "current_ratio",
        "quick_ratio",
        "roic",
        "invested_capital_roic",
    }
)
_METRICS = {
    "bank": frozenset(
        {
            "cet1_ratio",
            "total_capital_ratio",
            "capital_requirement",
            "capital_headroom",
            "leverage_ratio",
            "net_stable_funding_ratio",
            "tangible_book_value",
            "net_interest_margin",
            "fee_income_mix",
            "other_income_mix",
            "cost_income_ratio",
            "roe",
            "loan_growth",
            "deposit_growth",
            "loan_deposit_ratio",
            "npl_ratio",
            "stage_3_exposure",
            "stage_2_exposure",
            "cost_of_risk",
            "coverage_ratio",
            "provision_ratio",
            "npl_coverage_ratio",
            "liquidity_coverage_ratio",
            "wholesale_funding_ratio",
            "covered_bond_concentration",
            "dividends",
            "retained_earnings",
            "issuance_dilution",
            "payout_headroom",
            "residual_income_input",
            "price_to_book",
            "price_to_tangible_book",
            "rote",
        }
    ),
    "insurer": frozenset(
        {
            "combined_ratio",
            "loss_ratio",
            "expense_ratio",
            "solvency_capital_ratio",
            "reserve_adequacy",
            "premium_growth",
            "investment_yield",
            "reinsurance_exposure",
        }
    ),
    "diversified": frozenset(
        {
            "funding_cost",
            "credit_loss_ratio",
            "capital_ratio",
            "fee_income_mix",
            "interest_income_mix",
        }
    ),
}
_DIRECTIONS = {
    "cost_income_ratio": "lower_is_better",
    "loan_deposit_ratio": "lower_is_better",
    "npl_ratio": "lower_is_better",
    "combined_ratio": "lower_is_better",
    "loss_ratio": "lower_is_better",
    "expense_ratio": "lower_is_better",
    "reinsurance_exposure": "lower_is_better",
    "funding_cost": "lower_is_better",
    "credit_loss_ratio": "lower_is_better",
    "capital_requirement": "lower_is_better",
    "capital_headroom": "higher_is_better",
    "leverage_ratio": "higher_is_better",
    "net_stable_funding_ratio": "higher_is_better",
    "covered_bond_concentration": "lower_is_better",
    "stage_2_exposure": "lower_is_better",
    "stage_3_exposure": "lower_is_better",
    "cost_of_risk": "lower_is_better",
    "coverage_ratio": "higher_is_better",
    "wholesale_funding_ratio": "lower_is_better",
    "payout_headroom": "higher_is_better",
    "price_to_book": "lower_is_better",
    "price_to_tangible_book": "lower_is_better",
    "issuance_dilution": "lower_is_better",
}
# IFRS 9 stage split: a disclosure of the annual report, so the IFRS category counts as well as Pillar 3.
_STAGE_METRICS = frozenset({"stage_2_exposure", "stage_3_exposure"})
_REGULATORY = frozenset(
    {
        "cet1_ratio",
        "total_capital_ratio",
        "liquidity_coverage_ratio",
        "net_stable_funding_ratio",
        "leverage_ratio",
        "capital_requirement",
        "capital_headroom",
        "stage_2_exposure",
        "stage_3_exposure",
        "solvency_capital_ratio",
        "capital_ratio",
    }
)
# Regulatory capital older than this at the decision is stale (annual Pillar 3
# cadence plus filing lag); stale evidence is unavailable, never scored.
_REGULATORY_MAX_AGE_DAYS = 400


class FinancialAdapterError(ValueError):
    """Raised when financial evidence or classification is incompatible."""


@dataclass(frozen=True)
class FinancialFormulaDefinition:
    metric: str
    business_model: str
    direction: str
    allowed_units: tuple[str, ...]
    formula_version: str = FINANCIAL_FORMULA_VERSION
    missing_policy: str = "unavailable"
    execution_allowed: bool = False


@dataclass(frozen=True)
class FinancialMetricEvidence:
    metric: str
    value: float | None
    unit: str
    period: str
    reporting_standard: str
    jurisdiction: str
    business_model: str
    source_id: str
    source_authority: SourceAuthority
    as_of: str
    known_at: str
    limitations: tuple[str, ...] = ()
    direction: str | None = None
    execution_allowed: bool = False
    fact_category: str = "ifrs"
    definition: str = ""
    scope: str = ""
    coverage: str = ""
    source: str = ""


@dataclass(frozen=True)
class FinancialMetricResult:
    metric: str
    status: str
    value: float | None
    unit: str
    direction: str
    period: str
    reporting_standard: str
    jurisdiction: str
    business_model: str
    source_id: str
    source_authority: str
    as_of: str
    known_at: str
    confidence: float
    authority_label: str
    limitations: tuple[str, ...]
    fact_category: str = "ifrs"
    definition: str = ""
    scope: str = ""
    coverage: str = ""
    source: str = ""
    formula_version: str = FINANCIAL_FORMULA_VERSION
    execution_allowed: bool = False


@dataclass(frozen=True)
class FinancialStressResult:
    shock: str
    status: str
    shock_size: float | None
    capital_impact: float | None
    unit: str
    formula: str
    inputs: Mapping[str, float]
    reason_code: str
    execution_allowed: bool = False


@dataclass(frozen=True)
class FinancialInstitutionProjection:
    contract: str
    status: str
    instrument_id: str
    business_model: str
    adapter_id: str
    adapter_version: str
    variant_path: tuple[str, ...]
    parent_fallback: str
    aggregate_confidence: float
    authority_status: str
    metrics: tuple[FinancialMetricResult, ...]
    stresses: tuple[FinancialStressResult, ...]
    solvency_asset_quality_history: tuple[Mapping[str, object], ...]
    rationale: tuple[str, ...]
    lineage: Mapping[str, object]
    limitations: tuple[str, ...]
    result_hash: str
    execution_allowed: bool = False
    share_class_identity: Mapping[str, object] = ()
    metrics_available: int = 0
    metrics_configured: int = 0


def financial_adapter_definition() -> AdapterDefinition:
    return AdapterDefinition(
        FINANCIAL_ADAPTER_ID,
        "1",
        frozenset().union(*_METRICS.values()),
    )


def financial_formula_registry() -> tuple[FinancialFormulaDefinition, ...]:
    """Return the complete typed and versioned formula/applicability registry."""

    return tuple(
        FinancialFormulaDefinition(
            metric=metric,
            business_model=model,
            direction=_DIRECTIONS.get(metric, "higher_is_better"),
            allowed_units=(
                ("currency_per_share",)
                if metric == "tangible_book_value"
                else ("currency", "currency_per_share", "shares")
                if metric in {"dividends", "retained_earnings", "issuance_dilution", "residual_income_input"}
                else ("ratio", "percent")
            ),
        )
        for model, metrics in sorted(_METRICS.items())
        for metric in sorted(metrics)
    )


def build_financial_institution_projection(
    context: InstrumentContextV2,
    evidence: Sequence[FinancialMetricEvidence],
    *,
    registry: AdapterRegistry,
    decision_time: str,
    shocks: Mapping[str, object],
) -> FinancialInstitutionProjection:
    """Build reproducible evidence without generic industrial substitutions."""

    model = _business_model(context)
    try:
        selection = registry.select(context)
    except PeerCohortError as exc:
        raise FinancialAdapterError(str(exc)) from exc
    if str(context.sector or "").casefold() != "financials" or selection.adapter_id != FINANCIAL_ADAPTER_ID:
        raise FinancialAdapterError("financial adapter requires classified financials")
    decision = _time(decision_time)
    if (
        context.execution_allowed
        or _time(context.decision_time) != decision
        or context.classification_status in {"unresolved", "manual_review"}
    ):
        raise FinancialAdapterError(
            "financial classification must match the exact decision cutoff"
        )
    formulas = {
        item.metric: item
        for item in financial_formula_registry()
        if item.business_model == model
    }
    allowed = frozenset(formulas)
    results: list[FinancialMetricResult] = []
    limitations: set[str] = set()
    seen: set[str] = set()
    for item in sorted(
        evidence, key=lambda row: (row.metric, row.known_at, row.source_id)
    ):
        _validate_evidence(item, model, decision)
        if item.metric in _PROHIBITED:
            limitations.add(f"{item.metric}:inapplicable")
            continue
        if item.metric not in allowed:
            raise FinancialAdapterError(
                f"metric {item.metric!r} is invalid for {model}"
            )
        if item.metric in seen:
            raise FinancialAdapterError("duplicate financial metric evidence")
        seen.add(item.metric)
        formula = formulas[item.metric]
        if item.unit not in formula.allowed_units or (
            item.direction is not None and item.direction != formula.direction
        ):
            raise FinancialAdapterError(
                f"metric {item.metric!r} unit or direction is incompatible"
            )
        confidence = min(1.0, item.source_authority.rank / 100)
        if item.metric in _REGULATORY and item.source_authority not in {
            SourceAuthority.OFFICIAL,
            SourceAuthority.ISSUER,
        }:
            confidence = min(confidence, 0.55)
            limitations.add(f"{item.metric}:weak_regulatory_authority")
        stale = (
            item.metric in _REGULATORY
            and (decision - _time(item.as_of)).days > _REGULATORY_MAX_AGE_DAYS
        )
        regulatory_category_ok = not (
            item.metric in _REGULATORY
            and item.fact_category.casefold()
            not in (("pillar3", "ifrs") if item.metric in _STAGE_METRICS else ("pillar3",))
        )
        available = (
            item.value is not None
            and _finite(item.value)
            and regulatory_category_ok
            and not stale
        )
        item_limitations = tuple(
            sorted(
                {
                    *item.limitations,
                    *(() if available or stale else ("missing_value",)),
                    *(("stale",) if stale else ()),
                    *(() if regulatory_category_ok else ("regulatory_fact_required",)),
                }
            )
        )
        limitations.update(f"{item.metric}:{value}" for value in item_limitations)
        results.append(
            FinancialMetricResult(
                metric=item.metric,
                status="available" if available else "unavailable",
                value=float(item.value) if available else None,
                unit=item.unit,
                direction=formula.direction,
                period=item.period,
                reporting_standard=item.reporting_standard,
                jurisdiction=item.jurisdiction,
                business_model=model,
                source_id=item.source_id,
                source_authority=item.source_authority.value,
                as_of=_iso(_time(item.as_of)),
                known_at=_iso(_time(item.known_at)),
                confidence=confidence,
                authority_label=(
                    "high"
                    if confidence >= 0.8
                    and item.source_authority
                    in PRIMARY_SOURCE_AUTHORITIES
                    else "limited"
                ),
                limitations=item_limitations,
                fact_category=item.fact_category,
                definition=item.definition,
                scope=item.scope,
                coverage=item.coverage,
                source=item.source or item.source_id,
            )
        )
    missing = sorted(allowed - seen)
    limitations.update(f"{metric}:missing" for metric in missing)
    stress_results = tuple(
        _stress(name, shocks.get(name)) for name in ("credit_loss", "funding", "market")
    )
    available_results = [item for item in results if item.status == "available"]
    critical = {
        "bank": {"cet1_ratio", "total_capital_ratio"},
        "insurer": {"solvency_capital_ratio"},
        "diversified": {"capital_ratio"},
    }[model]
    critical_results = [item for item in results if item.metric in critical]
    critical_usable = [
        item
        for item in critical_results
        if item.status == "available" and item.authority_label == "high"
    ]
    # Confidence reflects evidence coverage: unavailable and undisclosed metrics
    # of the model's formula set pull it down instead of being ignored.
    aggregate_confidence = (
        sum(item.confidence for item in available_results) / len(allowed)
        if available_results
        else 0.0
    )
    if not critical_usable:
        aggregate_confidence = min(
            aggregate_confidence, 0.55 if critical_results else 0.45
        )
    authority_status = (
        "high" if aggregate_confidence >= 0.8 and critical_usable else "limited"
    )
    country = context.operating_country or context.regulatory_country or "global"
    variant_path = (
        f"financials:{model}:{country.lower()}",
        f"financials:{model}",
        "financials",
    )
    history = tuple(
        {
            "metric": item.metric,
            "value": item.value,
            "unit": item.unit,
            "as_of": item.as_of,
            "known_at": item.known_at,
            "source_id": item.source_id,
        }
        for item in results
        if item.metric in _REGULATORY
        or item.metric
        in {"npl_ratio", "npl_coverage_ratio", "combined_ratio", "reserve_adequacy"}
    )
    rationale = (
        f"{model} formulas only; industrial leverage/FCF/DCF/Altman/P-E are N/A",
        f"variant={variant_path[0]}; parent fallback stays within financials",
    )
    lineage = {
        "classification_version": context.version_id,
        "classification_token": context.score_invalidation_token,
        "adapter_lineage": selection.lineage_hash,
        "formula_version": FINANCIAL_FORMULA_VERSION,
        "decision_time": _iso(decision),
        "sources": tuple(sorted({item.source_id for item in results})),
    }
    equity_certificate = any(
        "equity_certificate" in str(value).casefold().replace("-", "_")
        or str(value).casefold() in {"ec", "equity certificate", "certificate"}
        for value in (*context.special_structures, *context.business_model_tags)
    ) or str(context.instrument_id).upper() == "MING"
    share_class_identity = {
        "instrument_type": "equity_certificate" if equity_certificate else context.instrument_type or "stock",
        "share_class": "equity_certificate" if equity_certificate else context.share_class_id or "ordinary",
        "per_unit_basis": "ownership_unit" if equity_certificate else "share",
        "distribution_and_dilution_evidence": "available" if any(
            item.metric in {"dividends", "issuance_dilution"} and item.status == "available"
            for item in results
        ) else "unavailable",
        "limitation": (
            "EC ownership and valuation formulas are delegated to the native Sparebank suite."
            if equity_certificate
            else "not_applicable"
        ),
    }
    provisional = {
        "contract": FINANCIAL_ADAPTER_CONTRACT,
        "status": (
            "available"
            if available_results and len(available_results) == len(results)
            else "partial"
            if available_results
            else "unavailable"
        ),
        "instrument_id": context.instrument_id,
        "business_model": model,
        "adapter_id": selection.adapter_id,
        "adapter_version": selection.adapter_version,
        "variant_path": variant_path,
        "parent_fallback": variant_path[-1],
        "aggregate_confidence": aggregate_confidence,
        "authority_status": authority_status,
        "metrics": tuple(results),
        "stresses": stress_results,
        "solvency_asset_quality_history": history,
        "rationale": rationale,
        "lineage": lineage,
        "limitations": tuple(sorted(limitations)),
        "execution_allowed": False,
        "share_class_identity": share_class_identity,
        "metrics_available": len(available_results),
        "metrics_configured": len(allowed),
    }
    return FinancialInstitutionProjection(
        **provisional,
        result_hash=_hash(provisional),
    )


def unavailable_financial_projection(
    instrument_id: str, reason_code: str = "financial_evidence_unavailable"
) -> dict[str, object]:
    return {
        "contract": FINANCIAL_ADAPTER_CONTRACT,
        "status": "unavailable",
        "instrument_id": str(instrument_id),
        "reason_code": reason_code,
        "aggregate_confidence": 0.0,
        "authority_status": "unavailable",
        "metrics": (),
        "stresses": (),
        "solvency_asset_quality_history": (),
        "rationale": (),
        "lineage": {},
        "limitations": ("local financial evidence unavailable",),
        "execution_allowed": False,
        "share_class_identity": {},
    }


def projection_payload(
    projection: FinancialInstitutionProjection,
) -> dict[str, object]:
    return asdict(projection)


def financial_result_hash(
    value: FinancialInstitutionProjection | Mapping[str, object],
) -> str:
    payload = (
        asdict(value)
        if isinstance(value, FinancialInstitutionProjection)
        else dict(value)
    )
    payload.pop("result_hash", None)
    return _hash(payload)


def verify_financial_projection(
    value: FinancialInstitutionProjection | Mapping[str, object],
) -> dict[str, object]:
    payload = (
        projection_payload(value)
        if isinstance(value, FinancialInstitutionProjection)
        else dict(value)
    )
    required = {
        item.name
        for item in FinancialInstitutionProjection.__dataclass_fields__.values()
    }
    if (
        set(payload) != required
        or payload.get("contract") != FINANCIAL_ADAPTER_CONTRACT
        or payload.get("execution_allowed") is not False
        or payload.get("result_hash") != financial_result_hash(payload)
        or _has_execution_authority(payload)
    ):
        raise FinancialAdapterError("financial projection verification failed")
    return payload


def bank_metric_acceptance_report(
    value: FinancialInstitutionProjection | Mapping[str, object],
) -> dict[str, object]:
    """List which bank metrics were available, from which sources, and which stayed unavailable.

    Read-only summary of a verified projection (the PR acceptance table); it adds no values.
    """

    payload = verify_financial_projection(value)
    if payload.get("business_model") != "bank":
        raise FinancialAdapterError("acceptance report requires a bank projection")
    rows = {str(item["metric"]): item for item in payload["metrics"]}
    available: dict[str, dict[str, object]] = {}
    unavailable: dict[str, str] = {}
    for metric in sorted(_METRICS["bank"]):
        row = rows.get(metric)
        if row is None:
            unavailable[metric] = "missing"
        elif row["status"] != "available":
            unavailable[metric] = ",".join(row["limitations"]) or "unavailable"
        else:
            available[metric] = {
                "value": row["value"],
                "unit": row["unit"],
                "fact_category": row["fact_category"],
                "period": row["period"],
                "known_at": row["known_at"],
                "source": row["source"],
            }
    return {
        "instrument_id": payload["instrument_id"],
        "available": available,
        "unavailable": unavailable,
        "industrial_inapplicable": sorted(
            item.split(":", 1)[0] for item in payload["limitations"] if item.endswith(":inapplicable")
        ),
        "execution_allowed": False,
    }


def _has_execution_authority(value: object) -> bool:
    if isinstance(value, Mapping):
        if value.get("execution_allowed") is True:
            return True
        return any(_has_execution_authority(item) for item in value.values())
    if isinstance(value, (tuple, list)):
        return any(_has_execution_authority(item) for item in value)
    return False


def _business_model(context: InstrumentContextV2) -> str:
    tags = {item.casefold() for item in context.business_model_tags}
    matches = [
        model
        for model, aliases in {
            "bank": {"bank", "banking", "deposit_taking"},
            "insurer": {"insurer", "insurance"},
            "diversified": {"diversified", "diversified_financials"},
        }.items()
        if tags.intersection(aliases)
    ]
    if len(matches) != 1:
        sector_labels = {
            str(context.sector or "").casefold(),
            str(context.industry or "").casefold(),
            str(context.issuer_sector or "").casefold(),
            str(context.issuer_type or "").casefold(),
        }
        if any(label in {"bank", "banks", "banking", "savings_bank", "savings banks"} for label in sector_labels):
            return "bank"
        raise FinancialAdapterError(
            "financial business model must resolve to bank, insurer, or diversified"
        )
    return matches[0]


def _validate_evidence(
    item: FinancialMetricEvidence, model: str, decision: datetime
) -> None:
    valid_categories = {"ifrs", "pillar3", "market", "issuer_apm", "calculated"}
    if (
        item.execution_allowed
        or item.business_model != model
        or not item.unit.strip()
        or not item.period.strip()
        or not item.reporting_standard.strip()
        or not item.jurisdiction.strip()
        or not item.source_id.strip()
        or item.fact_category.casefold() not in valid_categories
        or _time(item.known_at) > decision
        or _time(item.as_of) > decision
        or _time(item.as_of) > _time(item.known_at)
    ):
        raise FinancialAdapterError("financial metric lineage is invalid")


def _stress(name: str, value: object) -> FinancialStressResult:
    formula = "-(abs(shock_rate) * exposed_amount / capital_base)"
    if not isinstance(value, Mapping):
        return FinancialStressResult(
            name,
            "unavailable",
            None,
            None,
            "ratio",
            formula,
            {},
            "SHOCK_INPUT_MISSING",
        )
    try:
        rate = float(value["shock_rate"])
        exposure = float(value["exposed_amount"])
        capital = float(value["capital_base"])
    except (KeyError, TypeError, ValueError):
        return FinancialStressResult(
            name,
            "unavailable",
            None,
            None,
            "ratio",
            formula,
            {},
            "SHOCK_BASIS_MISSING",
        )
    inputs = {
        "shock_rate": rate,
        "exposed_amount": exposure,
        "capital_base": capital,
    }
    if (
        not all(_finite(item) for item in inputs.values())
        or exposure < 0
        or capital <= 0
    ):
        return FinancialStressResult(
            name,
            "unavailable",
            None,
            None,
            "ratio",
            formula,
            {},
            "SHOCK_BASIS_INVALID",
        )
    impact = -(abs(rate) * exposure / capital)
    return FinancialStressResult(
        name,
        "available",
        rate,
        impact,
        "ratio",
        formula,
        inputs,
        "DETERMINISTIC_CAPITAL_IMPACT",
    )


def _time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise FinancialAdapterError("financial timestamps are invalid") from exc
    if parsed.tzinfo is None:
        raise FinancialAdapterError("financial timestamps require timezone")
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            default=lambda item: (
                asdict(item)
                if hasattr(item, "__dataclass_fields__")
                else item.value
                if isinstance(item, SourceAuthority)
                else str(item)
            ),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()
