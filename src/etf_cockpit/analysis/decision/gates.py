"""Critical-evidence gates and separate score-authority flags (#939).

Required evidence per asset class lives in ``configs/decision_domains_v1.yaml`` under ``critical_evidence``.
A failed gate blocks Buy-type labels and makes the dependent score group ``insufficient_evidence``; it never
raises the weight of the remaining inputs, and a coverage shrink can never turn a failed gate into a pass.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import lru_cache
import math
from pathlib import Path
from typing import Collection, Iterable, Mapping

import yaml

from etf_cockpit.analysis.decision.contracts import CriticalGateResult, ScoreAuthorityFlags
from etf_cockpit.core.paths import CONFIG_DIR

POLICY_PATH = CONFIG_DIR / "decision_domains_v1.yaml"
INSUFFICIENT_LABEL = "insufficient_evidence"
_NOT_APPLICABLE_STATUSES = frozenset({"n/a", "na", "not_applicable", "inapplicable"})
_STOCK_TYPES = frozenset({"stock", "equity", "certificate", "stock_like"})
_BANK_MODELS = frozenset({"bank", "sparebank", "savings_bank", "equity_certificate", "ec", "egenkapitalbevis"})
_NO_DATE = frozenset({"", "nan", "nat", "none", "<na>"})

# Unavailable reasons of the single score gate (a score with either reason shows no 0-10 value and no ranking).
REASON_CRITICAL_DOMAIN = "critical_domain_insufficient"
REASON_COVERAGE = "insufficient_coverage"
GATE_REASON_STALE = "CRITICAL_EVIDENCE_STALE"
GATE_REASON_INVALID = "CRITICAL_EVIDENCE_INVALID"
GATE_REASON_UNMAPPED = "ASSET_CLASS_UNMAPPED"
GATE_REASON_NOT_AVAILABLE = "EVIDENCE_NOT_AVAILABLE_NON_BLOCKING"


class CriticalEvidenceError(ValueError):
    """Raised when the critical-evidence policy is missing or malformed."""


@dataclass(frozen=True)
class GateDefinition:
    gate_id: str
    evidence_any_of: tuple[str, ...]
    group: str | None = None
    max_age_days: int | None = None  # None = static metadata without an age limit
    blocking_when_missing: bool = True  # False: never-collected evidence passes visibly; present stale/invalid still fails


@dataclass(frozen=True)
class CriticalEvidencePolicy:
    version: str
    quality_minimum_inputs: int
    quality_configured_inputs: int
    buy_labels: frozenset[str]
    gates: Mapping[str, tuple[GateDefinition, ...]]
    inapplicable_inputs: Mapping[str, frozenset[str]]
    minimum_coverage: float = 0.5
    price_only_components: frozenset[str] = frozenset()


@lru_cache(maxsize=8)
def _policy_for_content(content: bytes) -> CriticalEvidencePolicy:
    try:
        parsed = yaml.safe_load(content.replace(b"\r\n", b"\n").decode("utf-8")) or {}
        section = parsed["critical_evidence"]
        minimum = section["quality_minimum_inputs"]
        quality_minimum = int(minimum["minimum"])
        quality_configured = int(minimum["configured"])
        if quality_minimum < 1 or quality_configured < quality_minimum:
            raise CriticalEvidenceError("quality_minimum_inputs must satisfy 1 <= minimum <= configured")
        gates: dict[str, tuple[GateDefinition, ...]] = {}
        inapplicable: dict[str, frozenset[str]] = {}
        for asset_class, body in section["asset_classes"].items():
            definitions = []
            for gate_id, raw in body["gates"].items():
                evidence = tuple(str(item) for item in raw["evidence_any_of"])
                if not evidence:
                    raise CriticalEvidenceError(f"gate {gate_id} lists no evidence ids")
                group = raw.get("group")
                if "max_age_days" not in raw:
                    raise CriticalEvidenceError(f"gate {gate_id} has no max_age_days (use null for static evidence)")
                max_age = raw["max_age_days"]
                if max_age is not None and (isinstance(max_age, bool) or int(max_age) != max_age or int(max_age) < 1):
                    raise CriticalEvidenceError(f"gate {gate_id} max_age_days must be a positive integer or null")
                blocking = raw.get("blocking_when_missing", True)
                if not isinstance(blocking, bool):
                    raise CriticalEvidenceError(f"gate {gate_id} blocking_when_missing must be a boolean")
                definitions.append(
                    GateDefinition(
                        str(gate_id),
                        evidence,
                        None if group is None else str(group),
                        None if max_age is None else int(max_age),
                        blocking,
                    )
                )
            gates[str(asset_class).upper()] = tuple(definitions)
            inapplicable[str(asset_class).upper()] = frozenset(str(item) for item in body.get("inapplicable_inputs", ()))
        availability = section["score_availability"]
        minimum_coverage = float(availability["minimum_coverage"])
        if not math.isfinite(minimum_coverage) or not 0.0 < minimum_coverage <= 1.0:
            raise CriticalEvidenceError("score_availability.minimum_coverage must be in (0, 1]")
        price_only = frozenset(str(item) for item in availability["price_only_components"])
        if not price_only:
            raise CriticalEvidenceError("score_availability.price_only_components lists no component keys")
        return CriticalEvidencePolicy(
            str(section["version"]),
            quality_minimum,
            quality_configured,
            frozenset(str(item) for item in section["buy_labels"]),
            gates,
            inapplicable,
            minimum_coverage,
            price_only,
        )
    except CriticalEvidenceError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, yaml.YAMLError) as exc:
        raise CriticalEvidenceError(f"critical_evidence policy is invalid: {type(exc).__name__}") from exc


def load_critical_evidence_policy(path: Path = POLICY_PATH) -> CriticalEvidencePolicy:
    from etf_cockpit.signals.canonical_scoring import snapshot_policy  # late import: canonical scoring imports this module late

    return snapshot_policy(("critical_evidence", str(path)), lambda: _read_critical_evidence_policy(path))


def _read_critical_evidence_policy(path: Path) -> CriticalEvidencePolicy:
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise CriticalEvidenceError(f"critical_evidence policy is unreadable: {type(exc).__name__}") from exc
    return _policy_for_content(content)


def critical_asset_class(asset_type: object, business_model: object = None) -> str | None:
    """Map an asset type (and optional business model) to a configured gate class; ``None`` when unmapped."""

    model = str(business_model or "").strip().casefold().replace("-", "_").replace(" ", "_")
    kind = str(asset_type or "").strip().casefold().replace("-", "_").replace(" ", "_")
    if kind in _STOCK_TYPES and kind != "certificate" and model == "bank":
        return "BANK_STOCK"  # joint-stock bank: capital gate of BANK, owner claim by shares like STOCK (AUD-019.b)
    if kind in {"equity_certificate", "ec", "egenkapitalbevis"} or model in _BANK_MODELS:
        return "BANK"
    if kind == "etf":
        return "ETF"
    if kind in _STOCK_TYPES:
        return "STOCK"
    return None


def _as_instant(value: object) -> datetime | None:
    """Parse an as-of value to a UTC instant; a bare date is the start of that UTC day, a naive time is read as UTC.

    ``None`` when the value is missing or unparseable (never a calendar-date truncation of a timestamp).
    """

    if value is None:
        return None
    if isinstance(value, datetime):
        if value != value:  # pandas NaT
            return None
        moment = value
    elif isinstance(value, date):
        moment = datetime(value.year, value.month, value.day)
    else:
        text = str(value).strip()
        if text.casefold() in _NO_DATE:
            return None
        try:
            if len(text) <= 10:
                parsed = date.fromisoformat(text)
                moment = datetime(parsed.year, parsed.month, parsed.day)
            else:
                moment = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
        except ValueError:
            return None
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def _is_undated(value: object) -> bool:
    return value is None or (not isinstance(value, (datetime, date)) and str(value).strip().casefold() in _NO_DATE)


def evidence_as_of(evidence: Iterable[str] | Mapping[str, object]) -> dict[str, object]:
    """Evidence ids with their as-of date; plain ids carry no date (``None``)."""

    if isinstance(evidence, Mapping):
        return {str(key): value for key, value in evidence.items()}
    return {str(item): None for item in evidence}


def _evidence_state(definition: GateDefinition, as_of: object, decision: datetime | None) -> str:
    """``fresh`` / ``stale`` / ``invalid`` for one present evidence id.

    Dated evidence is checked at full UTC timestamp precision: evidence observed after the decision instant is
    invalid for every gate, static (``max_age_days`` null) gates included. Only undated static evidence is fresh.
    """

    observed = _as_instant(as_of)
    if definition.max_age_days is None:
        if _is_undated(as_of):
            return "fresh"
        return "invalid" if observed is None or decision is None or observed > decision else "fresh"
    if observed is None or decision is None or observed > decision:
        return "invalid"
    return "fresh" if (decision - observed).total_seconds() <= definition.max_age_days * 86400 else "stale"


def evaluate_critical_gates(
    asset_class: str | None,
    evidence: Iterable[str] | Mapping[str, object],
    *,
    decision_time: object = None,
    policy: CriticalEvidencePolicy | None = None,
) -> tuple[CriticalGateResult, ...]:
    """Evaluate every required-evidence gate against the decision date; an unmapped asset class fails closed.

    ``evidence`` is a mapping of evidence id to its as-of date (plain ids are undated). A gate passes only on
    evidence that is no older than its ``max_age_days`` at ``decision_time`` and not dated after it; present but
    stale or invalid evidence fails the gate with a distinct reason, it is never treated as a pass.
    """

    selected = policy or load_critical_evidence_policy()
    if asset_class is None or asset_class.upper() not in selected.gates:
        return (CriticalGateResult("asset_class", "INSUFFICIENT_EVIDENCE", ("asset_class",), GATE_REASON_UNMAPPED),)
    present = evidence_as_of(evidence)
    decision = _as_instant(decision_time)
    results = []
    for definition in selected.gates[asset_class.upper()]:
        states = [_evidence_state(definition, present[item], decision) for item in definition.evidence_any_of if item in present]
        if "fresh" in states:
            results.append(CriticalGateResult(definition.gate_id, "PASS", (), "EVIDENCE_PRESENT", definition.group))
            continue
        if not states and not definition.blocking_when_missing:
            # Owner decision D2: evidence never collected is non-blocking but stays visible (missing lists the ids).
            results.append(
                CriticalGateResult(definition.gate_id, "PASS", definition.evidence_any_of, GATE_REASON_NOT_AVAILABLE, definition.group)
            )
            continue
        reason = GATE_REASON_STALE if "stale" in states else GATE_REASON_INVALID if states else "CRITICAL_EVIDENCE_MISSING"
        results.append(
            CriticalGateResult(definition.gate_id, "INSUFFICIENT_EVIDENCE", definition.evidence_any_of, reason, definition.group)
        )
    return tuple(results)


@dataclass(frozen=True)
class ScoreGateDecision:
    """Outcome of the single score gate: failed gates, and whether the score may be shown at all."""

    gates: tuple[CriticalGateResult, ...]
    coverage: float | None
    unavailable_reason: str | None

    @property
    def available(self) -> bool:
        return self.unavailable_reason is None

    @property
    def blocks_buy_label(self) -> bool:
        return self.unavailable_reason is not None or blocks_buy_label(self.gates)


def evaluate_score_gate(
    asset_class: str | None,
    evidence: Iterable[str] | Mapping[str, object],
    *,
    decision_time: object,
    coverage: float | None = None,
    eligible_components: Collection[str] | None = None,
    policy: CriticalEvidencePolicy | None = None,
) -> ScoreGateDecision:
    """The one gate every score path calls before a 0-10 value is shown.

    Unavailable with ``critical_domain_insufficient`` when a critical gate holds only stale or invalid evidence (or the
    asset class is unmapped); then with ``insufficient_coverage`` when ``coverage`` is below the policy minimum or no
    eligible non-price component exists. ``coverage`` / ``eligible_components`` of ``None`` skip that check (label-only
    callers without a canonical score). Missing evidence keeps the group-level insufficient-evidence handling.
    """

    selected = policy or load_critical_evidence_policy()
    results = evaluate_critical_gates(asset_class, evidence, decision_time=decision_time, policy=selected)
    reason: str | None = None
    domain_reasons = {GATE_REASON_STALE, GATE_REASON_INVALID, GATE_REASON_UNMAPPED}
    if any(not result.passed and result.reason_code in domain_reasons for result in results):
        reason = REASON_CRITICAL_DOMAIN
    elif coverage is not None and (not math.isfinite(coverage) or coverage < selected.minimum_coverage):
        reason = REASON_COVERAGE
    elif eligible_components is not None and not any(key not in selected.price_only_components for key in eligible_components):
        reason = REASON_COVERAGE
    return ScoreGateDecision(results, coverage, reason)


def failed_gates(results: Iterable[CriticalGateResult]) -> tuple[CriticalGateResult, ...]:
    return tuple(result for result in results if not result.passed)


def failed_gate_groups(results: Iterable[CriticalGateResult]) -> dict[str, tuple[str, ...]]:
    """Score groups made insufficient by failed gates, with the gate ids responsible."""

    groups: dict[str, list[str]] = {}
    for result in failed_gates(results):
        if result.group:
            groups.setdefault(result.group, []).append(result.gate_id)
    return {group: tuple(ids) for group, ids in groups.items()}


def blocks_buy_label(results: Iterable[CriticalGateResult]) -> bool:
    return bool(failed_gates(results))


def is_buy_label(label: object, *, policy: CriticalEvidencePolicy | None = None) -> bool:
    selected = policy or load_critical_evidence_policy()
    return str(label or "").strip() in selected.buy_labels


def is_not_applicable(status: object) -> bool:
    return str(status or "").strip().casefold() in _NOT_APPLICABLE_STATUSES


def inapplicable_inputs(asset_class: str | None, *, policy: CriticalEvidencePolicy | None = None) -> frozenset[str]:
    """Inputs the sector definition forbids; only these may leave a denominator when not applicable."""

    if asset_class is None:
        return frozenset()
    return (policy or load_critical_evidence_policy()).inapplicable_inputs.get(asset_class.upper(), frozenset())


@dataclass(frozen=True)
class InputCompleteness:
    status: str  # "complete" | "partial" | "unavailable"
    used: int
    applicable: int
    required: int
    coverage: float
    missing: tuple[str, ...]


def input_completeness(
    configured: Collection[str],
    used: Collection[str],
    *,
    not_applicable: Collection[str] = (),
    asset_class: str | None = None,
    minimum: int | None = None,
    policy: CriticalEvidencePolicy | None = None,
) -> InputCompleteness:
    """Completeness of one component's inputs (quality: default 4 of 6, recorded in the policy).

    Inputs reported not applicable leave the denominator only when the sector definition forbids them;
    any other missing input stays in the denominator. Fewer than the minimum is ``partial``, never complete.
    """

    selected = policy or load_critical_evidence_policy()
    forbidden = inapplicable_inputs(asset_class, policy=selected)
    exempt = {item for item in not_applicable if item in forbidden}
    applicable = [item for item in configured if item not in exempt]
    used_set = {item for item in used if item in set(applicable)}
    floor = selected.quality_minimum_inputs if minimum is None else int(minimum)
    required = min(floor, len(applicable))
    coverage = len(used_set) / len(applicable) if applicable else 0.0
    missing = tuple(item for item in applicable if item not in used_set)
    if not used_set or not applicable:
        status = "unavailable"
    elif len(used_set) >= required:
        status = "complete"
    else:
        status = "partial"
    return InputCompleteness(status, len(used_set), len(applicable), required, round(coverage, 6), missing)


def score_authority_flags(
    gates: Iterable[CriticalGateResult],
    *,
    score_present: bool,
    quality_status: str | None = None,
    forecast_calibrated: bool = False,
    benchmark_eligible: bool = False,
) -> ScoreAuthorityFlags:
    """Derive the separate authority flags; unknown inputs stay False (fail closed)."""

    results = tuple(gates)
    gates_pass = bool(results) and all(result.passed for result in results)
    quality_ok = quality_status in (None, "complete")
    # A partial quality score stays rankable (research status "partial"); unavailable or unknown quality never ranks.
    quality_scoreable = quality_status in (None, "complete", "partial")
    rankable = bool(score_present and gates_pass and quality_scoreable)
    safety = bool(gates_pass and quality_ok and quality_status is not None)
    if not score_present:
        status = INSUFFICIENT_LABEL
    elif not gates_pass or not quality_scoreable:
        status = INSUFFICIENT_LABEL
    elif not quality_ok:
        status = "partial"
    else:
        status = "eligible"
    return ScoreAuthorityFlags(
        score_rankable=rankable,
        financial_safety_verified=safety,
        forecast_calibrated=bool(forecast_calibrated),
        benchmark_eligible=bool(benchmark_eligible),
        research_decision_status=status,
    )


def owner_claim_gate(claim_state: object) -> CriticalGateResult:
    """Sparebank owner-claim gate: the eierbrøk must be confirmed (reported or reconstructed) and the claim resolved."""

    def number(name: str) -> float | None:
        value = claim_state.get(name) if isinstance(claim_state, Mapping) else getattr(claim_state, name, None)
        if isinstance(value, bool):
            return None
        try:
            result = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        return result if math.isfinite(result) else None

    status = claim_state.get("claim_status") if isinstance(claim_state, Mapping) else getattr(claim_state, "claim_status", None)
    share = number("reconstructed_eierbrok")
    if share is None:
        share = number("reported_eierbrok")
    confirmed = share is not None and 0.0 < share <= 1.0 and str(status or "") == "resolved"
    if confirmed:
        return CriticalGateResult("owner_claim", "PASS", (), "EVIDENCE_PRESENT", "attractiveness")
    return CriticalGateResult(
        "owner_claim", "INSUFFICIENT_EVIDENCE", ("eierbrok", "equity_certificates"), "OWNER_CLAIM_NOT_CONFIRMED", "attractiveness"
    )


__all__ = [
    "CriticalEvidenceError",
    "CriticalEvidencePolicy",
    "GateDefinition",
    "INSUFFICIENT_LABEL",
    "GATE_REASON_INVALID",
    "GATE_REASON_STALE",
    "InputCompleteness",
    "REASON_COVERAGE",
    "REASON_CRITICAL_DOMAIN",
    "ScoreGateDecision",
    "blocks_buy_label",
    "critical_asset_class",
    "evaluate_critical_gates",
    "evaluate_score_gate",
    "evidence_as_of",
    "failed_gate_groups",
    "failed_gates",
    "inapplicable_inputs",
    "input_completeness",
    "is_buy_label",
    "is_not_applicable",
    "load_critical_evidence_policy",
    "owner_claim_gate",
    "score_authority_flags",
]
