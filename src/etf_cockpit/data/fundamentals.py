"""Strict, non-executable fundamental evidence contracts and local stores.

Fundamentals are useful context, but they are not an action authority.  This
module deliberately distinguishes a missing metric from a measured negative
metric and preserves vendor limitations in the clean evidence row.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping

import pandas as pd

from etf_cockpit.core.atomic_io import AtomicWriteRequest, atomic_write_bytes, atomic_write_group, parquet_payload, validate_parquet_file
from etf_cockpit.core.file_guard import persistent_file_guard
from etf_cockpit.core.paths import CLEAN_DIR, RAW_DIR
from etf_cockpit.data.contracts import SourceAuthority
from etf_cockpit.data.provenance import sha256_dataframe
from etf_cockpit.data.source_conflicts import MetricClaim, MetricPolicy, resolve_conflicts


FUNDAMENTAL_SCHEMA_VERSION = "fundamental_evidence.v4"
FUNDAMENTAL_CLEAN_PATH = CLEAN_DIR / "fundamentals.parquet"
FUNDAMENTAL_RAW_DIR = RAW_DIR / "fundamentals"
# Per-constituent metric vintages (ISSUE-0211) read by the look-through roll-up: one row per instrument and known_at.
CONSTITUENT_METRICS_PATH = CLEAN_DIR / "constituent_metrics.parquet"
# roll-up column -> stock-evidence metric key; every metric stays NaN (unavailable) unless the evidence build derived it
CONSTITUENT_METRIC_KEYS = {
    "pe_ratio": "pe",
    "roic": "roic",
    "ebit_margin": "ebit_margin",
    "revenue_growth": "revenue_cagr",
    "net_debt_to_ebitda": "net_debt_to_ebitda",
    "dividend_yield": "dividend_yield",
}
_FIELDS = ("valuation", "profitability", "leverage", "growth", "shareholder_return")


@dataclass(frozen=True)
class FundamentalEvidence:
    instrument_id: str
    as_of: str
    values: Mapping[str, float]
    missing_fields: tuple[str, ...]
    warnings: tuple[str, ...]
    eligibility: str
    source_authority: str
    available_at: str | None = None
    source_id: str = "vendor_unofficial"
    manual_review: bool = False
    merge_status: str = "single_source"
    rejected_source_count: int = 0
    sections: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    sector_relative_status: str = "unavailable"
    sector_relative_value: float | None = None
    sector_relative_peer: str = ""
    sector_relative_benchmark: str = ""
    sector_relative_delta: float | None = None
    sector_relative_limitation: str = "No sector-relative comparison evidence supplied."
    source: str = "vendor"
    limitations: tuple[str, ...] = ()
    stale_fields: tuple[str, ...] = ()
    executable_authority: bool = False
    schema_version: str = FUNDAMENTAL_SCHEMA_VERSION

    @property
    def score_eligible(self) -> bool:
        return self.eligibility in {"eligible", "eligible_negative_evidence"}

    @property
    def source_limitations(self) -> tuple[str, ...]:
        return self.limitations


@dataclass(frozen=True)
class FundamentalPersistenceResult:
    raw_path: Path
    clean_path: Path
    audit_path: Path
    rows: int
    checksum: str
    idempotent: bool = False


@dataclass(frozen=True)
class FundamentalRowAssessment:
    score_eligible: bool
    freshness_status: str
    freshness_days: int | None
    values: Mapping[str, float | None]
    sections: Mapping[str, Mapping[str, Any]]
    reasons: tuple[str, ...]


def build_fundamental_evidence(
    claims: Mapping[str, object],
    instrument_id: str | Mapping[str, object],
    as_of: str,
    *,
    source_authority: str | None = None,
    source: str | None = None,
    source_id: str | None = None,
    available_at: str | None = None,
    sector_relative: Mapping[str, object] | None = None,
    stale_after_days: int = 120,
    today: date | None = None,
) -> FundamentalEvidence:
    """Build a typed evidence row without inventing absent fields.

    The positional signature remains compatible with the first implementation.
    Values may be supplied directly under one of the five section names or as
    ``sections`` mappings containing a ``value`` key.
    """

    canonical_instrument_id = _instrument_id_from_identity(instrument_id)
    claimed_authority = _first_claim_text(claims, ("source_authority", "source"))
    authority = str(source_authority or claimed_authority or source or "vendor_unofficial").strip().lower() or "vendor_unofficial"
    source_name = str(source or claimed_authority or authority).strip().lower() or "vendor"
    resolved_source_id = _first_claim_text(claims, ("source_id",)) or str(source_id or source_name).strip() or "unavailable"
    resolved_available_at = (
        str(available_at).strip()
        if available_at is not None and str(available_at).strip()
        else _first_claim_text(claims, ("available_at", "availability_date", "published_at", "publication_date", "filing_date"))
        or None
    )
    values: dict[str, float] = {}
    missing: list[str] = []
    sections: dict[str, Mapping[str, Any]] = {}
    raw_sections = claims.get("sections") if isinstance(claims, Mapping) else None
    for field_name in _FIELDS:
        raw_value: object = claims.get(field_name)
        metadata: Mapping[str, Any] = {}
        if isinstance(raw_sections, Mapping) and field_name in raw_sections:
            section_value = raw_sections[field_name]
            if isinstance(section_value, Mapping):
                metadata = dict(section_value)
                raw_value = metadata.get("value", metadata.get("score", raw_value))
            elif raw_value is None:
                raw_value = section_value
        try:
            if pd.api.types.is_bool(raw_value) or raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
                raise ValueError
            value = float(raw_value)
            if pd.isna(value) or not math.isfinite(value):
                raise ValueError
            values[field_name] = value
            sections[field_name] = {
                **metadata,
                "value": value,
                "period_end": str(metadata.get("period_end") or as_of),
                "source_id": str(metadata.get("source_id") or resolved_source_id),
                "source_authority": str(metadata.get("source_authority") or authority),
            }
        except (TypeError, ValueError):
            missing.append(field_name)
            sections[field_name] = {
                **metadata,
                "value": None,
                "period_end": str(metadata.get("period_end") or as_of),
                "source_id": str(metadata.get("source_id") or resolved_source_id),
                "source_authority": str(metadata.get("source_authority") or authority),
                "status": "missing",
            }

    parsed_as_of = _parse_date(as_of)
    reference_date = today or date.today()
    stale_fields: list[str] = []
    warnings: list[str] = []
    temporal_valid = True
    availability_reason = _availability_reason(resolved_available_at, reference_date)
    if availability_reason:
        warnings.append(availability_reason)
        temporal_valid = False
    if parsed_as_of is None:
        warnings.append("ambiguous_as_of")
        temporal_valid = False
    elif parsed_as_of > reference_date:
        warnings.append("future_as_of")
        temporal_valid = False
    elif (reference_date - parsed_as_of).days > max(0, stale_after_days):
        stale_fields.extend(values.keys())
        warnings.append("stale_fundamentals")
        temporal_valid = False
    if missing:
        warnings.append("missing_fundamental_fields")
    sector_data = _normalise_sector_relative(sector_relative)
    sector_status = "available" if sector_data["status"] == "available" else "unavailable"
    if sector_status == "unavailable":
        warnings.append("sector_relative_unavailable")

    limitations = _limitations_for_source(authority)
    raw_manual_review = claims.get("manual_review", False)
    manual_review = bool(raw_manual_review) if pd.api.types.is_bool(raw_manual_review) else "manual_review" in claims
    try:
        rejected_source_count = max(0, int(claims.get("rejected_source_count", 0)))
    except (TypeError, ValueError):
        rejected_source_count = 1
        manual_review = True
    merge_status = _scalar_text(claims.get("merge_status")) or "single_source"
    if rejected_source_count or merge_status in {"manual_review", "conflict", "unavailable"}:
        manual_review = True

    # Strict records need all five sections.  Missing sections are unavailable,
    # not negative evidence; only a complete five-section row may be eligible.
    if not missing and temporal_valid and not manual_review:
        eligibility = "eligible_negative_evidence" if any(value < 0 for value in values.values()) else "eligible"
    else:
        eligibility = "not_score_eligible"
    return FundamentalEvidence(
        instrument_id=canonical_instrument_id,
        as_of=str(as_of),
        available_at=resolved_available_at,
        values=values,
        missing_fields=tuple(missing),
        warnings=tuple(dict.fromkeys(warnings)),
        eligibility=eligibility,
        source_authority=authority,
        source_id=resolved_source_id,
        manual_review=manual_review,
        merge_status=merge_status,
        rejected_source_count=rejected_source_count,
        sections=sections,
        sector_relative_status=sector_status,
        sector_relative_value=sector_data["value"],
        sector_relative_peer=sector_data["peer"],
        sector_relative_benchmark=sector_data["benchmark"],
        sector_relative_delta=sector_data["delta"],
        sector_relative_limitation=sector_data["limitation"],
        source=source_name,
        limitations=limitations,
        stale_fields=tuple(stale_fields),
        executable_authority=False,
    )


def persist_fundamental_evidence(
    evidence: FundamentalEvidence,
    *,
    raw_dir: Path = FUNDAMENTAL_RAW_DIR,
    clean_path: Path = FUNDAMENTAL_CLEAN_PATH,
    audit_path: Path | None = None,
) -> FundamentalPersistenceResult:
    """Persist an immutable raw generation and idempotent clean/audit rows."""

    raw_dir = Path(raw_dir)
    clean_path = Path(clean_path)
    audit_path = Path(audit_path or clean_path.with_name(clean_path.stem + "_audit.json"))
    payload = _evidence_payload(evidence)
    checksum = _payload_checksum(payload)
    raw_path = raw_dir / f"{_safe_id(evidence.instrument_id)}-{checksum}.json"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_payload = (json.dumps(payload, sort_keys=True, indent=2, default=str) + "\n").encode("utf-8")

    existing = _read_clean(clean_path)
    row = _clean_row(evidence, checksum)
    combined = pd.concat([existing, pd.DataFrame([row])], ignore_index=True)
    if not combined.empty:
        combined = combined.drop_duplicates(subset=["instrument_id", "evidence_checksum"], keep="last")
        combined = sort_fundamental_evidence(combined)
    audit_payload = {
        "schema_version": FUNDAMENTAL_SCHEMA_VERSION,
        "dataset_type": "fundamentals",
        "raw_path": str(raw_path),
        "clean_path": str(clean_path),
        "checksum": sha256_dataframe(combined),
        "rows": len(combined),
        "source_authority": evidence.source_authority,
        "source_id": evidence.source_id,
        "available_at": evidence.available_at,
        "manual_review": evidence.manual_review,
        "merge_status": evidence.merge_status,
        "rejected_source_count": evidence.rejected_source_count,
        "executable_authority": False,
        "limitations": list(evidence.limitations),
        "sector_relative": {
            "status": evidence.sector_relative_status,
            "value": evidence.sector_relative_value,
            "peer": evidence.sector_relative_peer or "unavailable",
            "benchmark": evidence.sector_relative_benchmark or "unavailable",
            "delta": evidence.sector_relative_delta,
            "limitation": evidence.sector_relative_limitation,
        },
    }
    csv_path = clean_path.with_suffix(".csv")
    requests = [
        AtomicWriteRequest(clean_path, parquet_payload(combined), validate_parquet_file),
        AtomicWriteRequest(csv_path, combined.to_csv(index=False).encode("utf-8"), lambda path: pd.read_csv(path)),
        AtomicWriteRequest(audit_path, (json.dumps(audit_payload, indent=2, sort_keys=True) + "\n").encode("utf-8"), lambda path: json.loads(path.read_text(encoding="utf-8"))),
    ]
    # A raw generation is immutable.  New raw bytes must be published in the
    # same transaction as the clean and audit mirrors so a failed generation
    # cannot leave an orphan raw file behind.
    if not raw_path.exists():
        requests.append(
            AtomicWriteRequest(
                raw_path,
                raw_payload,
                lambda path: json.loads(path.read_text(encoding="utf-8")),
            )
        )
    atomic_write_group(tuple(requests))
    return FundamentalPersistenceResult(raw_path, clean_path, audit_path, len(combined), checksum, len(existing) == len(combined))


def merge_fundamental_sources(
    *sources: Mapping[str, object],
    decision_time: str | None = None,
    policy: MetricPolicy | None = None,
) -> dict[str, object]:
    """Merge claims with deterministic authority precedence.

    Official SEC facts outrank vendor values when both provide a metric.  The
    function keeps source/limitation metadata visible rather than silently
    coercing a conflict into a score.
    """

    if not sources:
        return {
            "source_authority": "unavailable",
            "source": "unavailable",
            "limitations": "No fundamental sources supplied.",
            "rejected_source_count": 0,
            "merge_status": "unavailable",
            "manual_review": True,
            "executable_authority": False,
        }

    claims: list[MetricClaim] = []
    claim_sections: dict[tuple[str, str, str, str, str], dict[str, object]] = {}
    rejected = 0
    for source in sources:
        source_instrument = _first_claim_text(source, ("instrument_id", "id", "ticker", "symbol"))
        source_as_of = _first_claim_text(source, ("as_of_date", "as_of"))
        if not source_instrument or not source_as_of:
            rejected += 1
            continue
        authority_label = str(source.get("source_authority") or source.get("source") or "vendor").strip().lower()
        authority = _canonical_source_authority(authority_label)
        source_id = _first_claim_text(source, ("source_id",))
        available_at = _first_claim_text(
            source,
            ("available_at", "availability_date", "published_at", "publication_date", "filing_date"),
        )
        raw_sections = source.get("sections")
        for key in _FIELDS:
            value = source.get(key)
            section: Mapping[str, object] = {}
            if isinstance(raw_sections, Mapping) and isinstance(raw_sections.get(key), Mapping):
                section = raw_sections[key]  # type: ignore[assignment]
                value = section.get("value", section.get("score", value))
            if value is None:
                continue
            claim_source_id = str(section.get("source_id") or source_id)
            claim = MetricClaim(
                instrument_id=source_instrument,
                field=key,
                value=value,
                source=authority_label,
                authority=authority,
                source_id=claim_source_id,
                unit=str(section.get("unit") or source.get("unit") or "score_0_10"),
                period=str(section.get("period_end") or source_as_of),
                as_of=source_as_of,
                freshness_status=str(section.get("freshness_status") or source.get("freshness_status") or "unknown"),
                confidence=section.get("confidence", source.get("confidence")),
                currency=str(section.get("currency") or source.get("currency") or "N/A"),
                restatement_id=str(section.get("restatement_id") or source.get("restatement_id") or "") or None,
                available_at=str(section.get("available_at") or available_at or "") or None,
                revision=int(section.get("revision") or source.get("revision") or 1),
            )
            claims.append(claim)
            claim_sections[_fundamental_claim_key(key, source_instrument, str(claim.period), claim_source_id, value)] = {
                **dict(section),
                "value": value,
                "period_end": str(section.get("period_end") or source_as_of),
                "source_id": claim_source_id,
                "source_authority": authority_label,
            }

    if not claims:
        return {
            "source_authority": "unavailable",
            "source": "unavailable",
            "limitations": "No source supplied a metric with a canonical instrument and reporting period.",
            "rejected_source_count": rejected,
            "candidate_count": 0,
            "merge_status": "unavailable",
            "manual_review": True,
            "executable_authority": False,
            "execution_allowed": False,
        }

    resolution = resolve_conflicts(claims, decision_time=decision_time, policy=policy)
    instruments = tuple(sorted({item.instrument_id for item in resolution.claims}))
    periods = tuple(sorted({str(item.period or "") for item in resolution.claims}))
    flat_context_available = rejected == 0 and len(instruments) == 1 and len(periods) == 1
    canonical_instrument = instruments[0] if flat_context_available else None
    canonical_as_of = periods[0] if flat_context_available else None
    selected: dict[str, object] = {}
    selected_sections: dict[str, dict[str, object]] = {}
    selected_claims: list[MetricClaim] = []
    for key in _FIELDS:
        claim = resolution.selected.get(key) if flat_context_available else None
        if claim is None:
            continue
        selected[key] = claim.value
        selected_claims.append(claim)
        selected_sections[key] = dict(
            claim_sections.get(
                _fundamental_claim_key(key, claim.instrument_id, str(claim.period or ""), claim.source_id, claim.value),
                {
                    "value": claim.value,
                    "period_end": claim.period or canonical_as_of,
                    "source_id": claim.source_id,
                    "source_authority": claim.source,
                },
            )
        )
        selected_sections[key].update(
            {
                "canonical_decision_id": resolution.decision_id,
                "canonical_policy_id": resolution.policy_id,
                "canonical_policy_sha256": resolution.policy_sha256,
            }
        )
        field_conflicts = [item for item in resolution.conflicts if item.field == key]
        if field_conflicts:
            selected_sections[key]["conflict_ids"] = [item.conflict_id for item in field_conflicts]
            selected_sections[key]["conflict_state"] = max(
                (item.state for item in field_conflicts),
                key=lambda state: {"pass": 0, "warn": 1, "quarantine": 2, "block": 3}.get(state, 3),
            )
    if canonical_instrument:
        selected["instrument_id"] = canonical_instrument
    if canonical_as_of:
        selected["as_of_date"] = canonical_as_of
    contributing_authorities = sorted({selected_sections[item.field].get("source_authority", item.source) for item in selected_claims})
    contributing_source_ids = sorted({item.source_id for item in selected_claims})
    contributing_availability = [item.available_at for item in selected_claims]
    if contributing_availability and all(contributing_availability):
        parsed_availability = pd.to_datetime(pd.Series(contributing_availability), errors="coerce", utc=True)
        if parsed_availability.notna().all():
            selected["available_at"] = contributing_availability[int(parsed_availability.argmax())]
    selected["source_authority"] = contributing_authorities[0] if len(contributing_authorities) == 1 else ("mixed" if contributing_authorities else "unavailable")
    selected["source_id"] = contributing_source_ids[0] if len(contributing_source_ids) == 1 else ("|".join(contributing_source_ids) if contributing_source_ids else "unavailable")
    selected["source"] = selected["source_authority"]
    selected["sections"] = selected_sections
    base_limitation = "The canonical context-aware resolver retains every candidate and applies versioned source authority." if selected_claims else "No single instrument/reporting-period context is available for the legacy flat projection; every valid candidate remains retained."
    selected["limitations"] = base_limitation + (f" {rejected} source record(s) lacked required identity or period context." if rejected else "")
    selected["rejected_source_count"] = rejected
    selected["candidate_count"] = len(resolution.claims) + len(resolution.excluded_claims)
    selected["excluded_candidate_count"] = len(resolution.excluded_claims)
    context_conflict = rejected == 0 and bool(resolution.claims) and not flat_context_available
    context_conflict_id = hashlib.sha256(
        json.dumps(
            {"instruments": instruments, "periods": periods, "candidate_count": len(claims)},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:20]
    selected["conflict_ids"] = [item.conflict_id for item in resolution.conflicts] + ([context_conflict_id] if context_conflict else [])
    selected["conflict_reason_codes"] = sorted(
        {item.reason_code for item in resolution.conflicts}
        | ({"incompatible_metric_context"} if context_conflict else set())
    )
    selected["canonical_decision_id"] = resolution.decision_id
    selected["canonical_policy_id"] = resolution.policy_id
    selected["canonical_policy_sha256"] = resolution.policy_sha256
    selected["canonical_invalidation_token"] = resolution.invalidation_token
    if rejected:
        merge_status = "unavailable"
    elif context_conflict or resolution.state in {"block", "quarantine"}:
        merge_status = "conflict"
    elif rejected or not selected_claims or resolution.requires_manual_review:
        merge_status = "manual_review"
    elif resolution.state == "warn":
        merge_status = "merged_with_warnings"
    else:
        merge_status = "merged"
    selected["merge_status"] = merge_status
    selected["manual_review"] = bool(rejected or resolution.requires_manual_review or merge_status in {"conflict", "manual_review"})
    selected["executable_authority"] = False
    selected["execution_allowed"] = False
    return selected


def _canonical_source_authority(value: str) -> SourceAuthority:
    aliases = {
        "official": SourceAuthority.OFFICIAL,
        "official_filing": SourceAuthority.OFFICIAL,
        "official_regulator": SourceAuthority.OFFICIAL,
        "sec": SourceAuthority.OFFICIAL,
        "sec_edgar": SourceAuthority.OFFICIAL,
        "issuer": SourceAuthority.ISSUER,
        "issuer_document": SourceAuthority.ISSUER,
        "vendor": SourceAuthority.VENDOR,
        "vendor_unofficial": SourceAuthority.VENDOR,
        "vendor_verified": SourceAuthority.VENDOR,
        "community": SourceAuthority.COMMUNITY,
        "manual": SourceAuthority.MANUAL,
        "manual_context": SourceAuthority.MANUAL,
        "model": SourceAuthority.MODEL,
        "model_advisory": SourceAuthority.MODEL,
    }
    return aliases.get(value.strip().lower(), SourceAuthority.MODEL)


def _fundamental_claim_key(
    field_name: str,
    instrument_id: str,
    period: str,
    source_id: str,
    value: object,
) -> tuple[str, str, str, str, str]:
    return (
        field_name,
        instrument_id,
        period,
        source_id,
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str),
    )


def load_fundamental_evidence(path: Path = FUNDAMENTAL_CLEAN_PATH) -> pd.DataFrame:
    return sort_fundamental_evidence(_read_clean(Path(path)))


def load_constituent_metrics(path: Path | None = None) -> pd.DataFrame:
    """Constituent metric vintages for the roll-up; a missing or unreadable store is empty (unavailable), never zero."""

    target = Path(path or CONSTITUENT_METRICS_PATH)
    try:
        return pd.read_parquet(target) if target.is_file() else pd.DataFrame()
    except (OSError, ValueError, ImportError):
        return pd.DataFrame()


def _metric_digest_path(target: Path) -> Path:
    return target.with_name(target.stem + ".inputs.json")


def load_constituent_metric_digests(path: Path | None = None) -> dict[str, str]:
    """The input digest of each instrument's stored vintages; empty when the digest file is missing, unreadable or
    was not written together with the stored file (another write changed the file since)."""

    target = Path(path or CONSTITUENT_METRICS_PATH)
    try:
        record = json.loads(_metric_digest_path(target).read_bytes())
        if record["output_sha256"] == hashlib.sha256(target.read_bytes()).hexdigest():
            return {str(key): str(value) for key, value in record["digests"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return {}


def write_constituent_metrics(
    rows: list[dict[str, Any]], instrument_ids: Iterable[str], path: Path | None = None,
    *, digests: Mapping[str, str] | None = None,
) -> None:
    """Replace the stored vintages of ``instrument_ids`` with ``rows``; other instruments are kept.

    One cross-process guard covers the whole read-merge-write, so concurrent refreshes of different
    instruments cannot overwrite each other's vintages. ``digests``: the input digest of each instrument in
    ``instrument_ids``, stored beside the file with the kept instruments' digests; a write without them removes
    the digest file, so no stored digest ever describes vintages that another write replaced.
    """

    target = Path(path or CONSTITUENT_METRICS_PATH)
    with persistent_file_guard(target.with_name(target.name + ".lock"), timeout_seconds=60.0):
        if not target.is_file() and not rows:
            return
        kept_digests = load_constituent_metric_digests(target) if digests is not None else {}
        existing = pd.read_parquet(target) if target.is_file() else pd.DataFrame(columns=["instrument_id", "known_at"])  # a corrupt store raises instead of being overwritten
        replaced = {str(item) for item in instrument_ids}
        kept = existing[~existing["instrument_id"].astype(str).isin(replaced)]
        frames = [frame for frame in (kept, pd.DataFrame(rows)) if not frame.empty]
        merged = pd.concat(frames, ignore_index=True).sort_values(["instrument_id", "known_at"]) if frames else kept
        payload = parquet_payload(merged.reset_index(drop=True))
        if digests is None:
            _metric_digest_path(target).unlink(missing_ok=True)
        atomic_write_bytes(target, payload, validate_parquet_file)
        if digests is not None:  # written after the file: a crash in between leaves digests of another file, never used
            record = {"output_sha256": hashlib.sha256(payload).hexdigest(),
                      "digests": {**{key: value for key, value in kept_digests.items() if key not in replaced}, **digests}}
            atomic_write_bytes(_metric_digest_path(target), json.dumps(record, sort_keys=True).encode("utf-8"),
                               lambda candidate: json.loads(candidate.read_bytes()))


def assess_fundamental_row(
    row: Mapping[str, object],
    *,
    today: date | None = None,
    stale_after_days: int = 120,
) -> FundamentalRowAssessment:
    """Validate one persisted/UI row against the shared fail-closed contract."""

    reasons: list[str] = []
    values: dict[str, float | None] = {}
    for field_name in _FIELDS:
        raw_value = row.get(field_name)
        if pd.api.types.is_bool(raw_value):
            values[field_name] = None
            reasons.append(f"invalid_{field_name}")
            continue
        try:
            number = float(raw_value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            number = math.nan
        if not math.isfinite(number):
            values[field_name] = None
            reasons.append(f"invalid_{field_name}")
        else:
            values[field_name] = number

    eligibility = _scalar_text(row.get("eligibility")).casefold()
    if eligibility not in {"eligible", "eligible_negative_evidence"}:
        reasons.append("ineligible_status")
    score_flag = row.get("score_eligible")
    if not pd.api.types.is_bool(score_flag) or not bool(score_flag):
        reasons.append("score_flag_false_or_invalid")
    manual_review = row.get("manual_review", False)
    if not pd.api.types.is_bool(manual_review) or bool(manual_review):
        reasons.append("manual_review_required")
    rejected_count = row.get("rejected_source_count", 0)
    if pd.api.types.is_bool(rejected_count):
        reasons.append("invalid_rejected_source_count")
    else:
        try:
            if int(rejected_count) != 0:
                reasons.append("rejected_sources_present")
        except (TypeError, ValueError):
            reasons.append("invalid_rejected_source_count")
    merge_status = _scalar_text(row.get("merge_status")) or "single_source"
    if merge_status in {"manual_review", "conflict", "unavailable"}:
        reasons.append("unresolved_merge_status")

    source_id = _scalar_text(row.get("source_id"))
    source_authority = _scalar_text(row.get("source_authority")) or _scalar_text(row.get("source"))
    if source_id.casefold() in {"", "unavailable", "unknown"}:
        reasons.append("source_id_unavailable")
    if source_authority.casefold() in {"", "unavailable", "unknown"}:
        reasons.append("source_authority_unavailable")

    as_of = _parse_date(row.get("as_of_date", row.get("as_of")))
    reference_date = today or date.today()
    freshness_days: int | None = None
    if as_of is None:
        freshness_status = "unavailable"
        reasons.append("ambiguous_as_of")
    elif as_of > reference_date:
        freshness_status = "future"
        freshness_days = (reference_date - as_of).days
        reasons.append("future_as_of")
    else:
        freshness_days = (reference_date - as_of).days
        if freshness_days > max(0, stale_after_days):
            freshness_status = "stale"
            reasons.append("stale_fundamentals")
        else:
            freshness_status = "fresh"

    availability_reason = _availability_reason(row.get("available_at"), reference_date)
    if availability_reason:
        reasons.append(availability_reason)
        freshness_status = "future" if availability_reason == "future_available_at" else "unavailable"

    sections = _row_sections(row.get("sections_json"))
    for field_name in _FIELDS:
        section = sections.get(field_name)
        if not isinstance(section, Mapping):
            reasons.append(f"missing_{field_name}_provenance")
            continue
        section_value = section.get("value")
        if pd.api.types.is_bool(section_value):
            reasons.append(f"invalid_{field_name}_provenance_value")
        else:
            try:
                section_number = float(section_value)  # type: ignore[arg-type]
                if not math.isfinite(section_number):
                    raise ValueError
            except (TypeError, ValueError):
                reasons.append(f"invalid_{field_name}_provenance_value")
            else:
                row_number = values.get(field_name)
                if row_number is None or not math.isclose(section_number, row_number, rel_tol=0.0, abs_tol=1e-12):
                    reasons.append(f"mismatched_{field_name}_provenance_value")
        period_end = _parse_date(section.get("period_end"))
        if period_end is None or (as_of is not None and period_end > as_of):
            reasons.append(f"invalid_{field_name}_period")
        section_source_id = _scalar_text(section.get("source_id"))
        if section_source_id.casefold() in {"", "unavailable", "unknown"}:
            reasons.append(f"invalid_{field_name}_source_id")
        section_source_authority = _scalar_text(section.get("source_authority"))
        if section_source_authority.casefold() in {"", "unavailable", "unknown"}:
            reasons.append(f"invalid_{field_name}_source_authority")

    warning_text = _scalar_text(row.get("warnings"))
    warnings = {item for item in warning_text.split("|") if item}
    for warning in sorted(warnings & {"ambiguous_as_of", "future_as_of", "stale_fundamentals"}):
        reasons.append(warning)

    unique_reasons = tuple(dict.fromkeys(reasons))
    return FundamentalRowAssessment(
        score_eligible=not unique_reasons,
        freshness_status=freshness_status,
        freshness_days=freshness_days,
        values=values,
        sections={key: dict(value) for key, value in sections.items() if isinstance(value, Mapping)},
        reasons=unique_reasons,
    )


def sort_fundamental_evidence(frame: pd.DataFrame) -> pd.DataFrame:
    """Return deterministic chronological fundamentals without mutating ``frame``."""

    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return frame.copy() if isinstance(frame, pd.DataFrame) else pd.DataFrame()
    result = frame.copy()
    result["_as_of_sort"] = pd.to_datetime(
        result.get("as_of_date", pd.Series(index=result.index)),
        errors="coerce",
        format="mixed",
    )
    # Known-time ordering: of several vintages of one period the one published last sorts last.
    result["_known_sort"] = pd.to_datetime(
        result.get("available_at", pd.Series(index=result.index)),
        errors="coerce",
        format="mixed",
        utc=True,
    )
    result["_instrument_sort"] = result.get("instrument_id", pd.Series(index=result.index)).astype(str)
    result["_checksum_sort"] = result.get("evidence_checksum", pd.Series(index=result.index)).astype(str)
    result["_row_sort"] = result.apply(_stable_row_digest, axis=1)
    result = result.sort_values(
        ["_as_of_sort", "_known_sort", "_instrument_sort", "_checksum_sort", "_row_sort"],
        kind="stable",
        na_position="first",
    )
    return result.drop(columns=["_as_of_sort", "_known_sort", "_instrument_sort", "_checksum_sort", "_row_sort"]).reset_index(drop=True)


def latest_fundamental_rows(
    frame: pd.DataFrame, *, decision_time: str | date | pd.Timestamp | None = None,
) -> pd.DataFrame:
    """Select one latest row per instrument, optionally as known at a cutoff.

    Without a cutoff this is the legacy storage projection, not score eligibility.
    Date-only cutoffs mean midnight UTC, so intraday publications wait for an
    explicit timestamp (or the following date).
    """

    candidates = frame
    if decision_time is not None and not frame.empty:
        cutoff = pd.to_datetime(decision_time, errors="raise", utc=True)
        if pd.isna(cutoff):
            raise ValueError("decision_time must be a valid timestamp")
        known = pd.to_datetime(
            frame.get("available_at", pd.Series(index=frame.index, dtype=object)),
            errors="coerce", format="mixed", utc=True,
        )
        periods = pd.to_datetime(
            frame.get("as_of_date", pd.Series(index=frame.index, dtype=object)),
            errors="coerce", format="mixed", utc=True,
        )
        candidates = frame.loc[known.notna() & (known <= cutoff) & periods.notna() & (periods <= cutoff)]
    ordered = sort_fundamental_evidence(candidates)
    if ordered.empty or "instrument_id" not in ordered.columns:
        return ordered
    return ordered.groupby(ordered["instrument_id"].astype(str), sort=True, as_index=False, group_keys=False).tail(1).reset_index(drop=True)


def _normalise_sector_relative(value: Mapping[str, object] | None) -> dict[str, object]:
    if not isinstance(value, Mapping) or not value:
        return {
            "status": "unavailable",
            "value": None,
            "peer": "unavailable",
            "benchmark": "unavailable",
            "delta": None,
            "limitation": "No sector-relative comparison evidence supplied.",
        }
    def _number(*keys: str) -> float | None:
        for key in keys:
            raw = value.get(key)
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                continue
            try:
                number = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                return number
        return None
    def _text(*keys: str) -> str:
        for key in keys:
            raw = str(value.get(key) or "").strip()
            if raw:
                return raw
        return "unavailable"
    peer = _text("peer", "peer_group", "peer_set", "peer_label")
    benchmark = _text("benchmark", "benchmark_id", "benchmark_label")
    comparison_value = _number("value", "instrument_value", "comparison_value", "metric_value")
    delta = _number("delta", "relative_delta", "difference", "alpha")
    limitation = _text("limitation", "limitations", "reason")
    meaningful = comparison_value is not None or delta is not None or peer != "unavailable" or benchmark != "unavailable"
    return {
        "status": "available" if meaningful else "unavailable",
        "value": comparison_value,
        "peer": peer,
        "benchmark": benchmark,
        "delta": delta,
        "limitation": limitation if limitation != "unavailable" else "No sector-relative comparison evidence supplied.",
    }


def _evidence_payload(evidence: FundamentalEvidence) -> dict[str, Any]:
    payload = asdict(evidence)
    payload["values"] = dict(evidence.values)
    payload["sections"] = {key: dict(value) for key, value in evidence.sections.items()}
    payload["missing_fields"] = list(evidence.missing_fields)
    payload["warnings"] = list(evidence.warnings)
    payload["limitations"] = list(evidence.limitations)
    payload["stale_fields"] = list(evidence.stale_fields)
    payload["executable_authority"] = False
    return payload


def _clean_row(evidence: FundamentalEvidence, checksum: str) -> dict[str, Any]:
    row: dict[str, Any] = {
        "schema_version": evidence.schema_version,
        "instrument_id": evidence.instrument_id,
        "as_of_date": evidence.as_of,
        "available_at": evidence.available_at,
        "eligibility": evidence.eligibility,
        "score_eligible": evidence.score_eligible,
        "missing_fields": "|".join(evidence.missing_fields),
        "warnings": "|".join(evidence.warnings),
        "stale_fields": "|".join(evidence.stale_fields),
        "sector_relative_status": evidence.sector_relative_status,
        "sector_relative_value": evidence.sector_relative_value,
        "sector_relative_peer": evidence.sector_relative_peer or "unavailable",
        "sector_relative_benchmark": evidence.sector_relative_benchmark or "unavailable",
        "sector_relative_delta": evidence.sector_relative_delta,
        "sector_relative_limitation": evidence.sector_relative_limitation,
        "source": evidence.source,
        "source_authority": evidence.source_authority,
        "source_id": evidence.source_id,
        "manual_review": evidence.manual_review,
        "merge_status": evidence.merge_status,
        "rejected_source_count": evidence.rejected_source_count,
        "limitations": "|".join(evidence.limitations),
        "sections_json": json.dumps(
            {key: dict(value) for key, value in evidence.sections.items()},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ),
        "executable_authority": False,
        "evidence_checksum": checksum,
    }
    row.update(evidence.values)
    return row


def _read_clean(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    frame = pd.read_parquet(path)
    if "executable_authority" in frame.columns:
        frame["executable_authority"] = False
    defaults: dict[str, object] = {
        "sections_json": "{}",
        "manual_review": False,
        "merge_status": "single_source",
        "rejected_source_count": 0,
        "sector_relative_status": "unavailable",
        "sector_relative_value": None,
        "sector_relative_peer": "unavailable",
        "sector_relative_benchmark": "unavailable",
        "sector_relative_delta": None,
        "sector_relative_limitation": "No sector-relative comparison evidence supplied.",
        "available_at": None,
    }
    for column, default in defaults.items():
        if column not in frame.columns:
            frame[column] = default
        elif default is not None:
            frame[column] = frame[column].fillna(default)
    return frame


def _limitations_for_source(authority: str) -> tuple[str, ...]:
    if authority in {"official", "sec_edgar", "sec"}:
        return ("Official SEC facts outrank vendor fundamentals when identity and period match.",)
    return (
        "Vendor fundamentals may be partial, revised or stale.",
        "Missing metrics remain unavailable and are not treated as negative values.",
        "Fundamentals are context-only and cannot authorise an action.",
    )


def _availability_reason(value: object, reference_date: date) -> str | None:
    """A date reference is midnight UTC; never infer a publication timestamp."""

    if pd.api.types.is_bool(value):
        return "ambiguous_available_at"
    try:
        available = pd.to_datetime(value, errors="coerce", utc=True)
        if pd.isna(available):
            return "ambiguous_available_at"
        if available > pd.Timestamp(reference_date, tz="UTC"):
            return "future_available_at"
    except (TypeError, ValueError):
        return "ambiguous_available_at"
    return None


def _parse_date(value: object) -> date | None:
    try:
        parsed = pd.to_datetime(value, errors="coerce")
        if pd.isna(parsed):
            return None
        return parsed.date() if hasattr(parsed, "date") else None
    except Exception:
        return None


def _payload_checksum(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _safe_id(value: str) -> str:
    return "".join(char if char.isalnum() or char in "-_" else "_" for char in str(value)) or "unknown"


def _instrument_id_from_identity(identity: str | Mapping[str, object]) -> str:
    if isinstance(identity, Mapping):
        for key in ("instrument_id", "id", "ticker", "symbol"):
            value = str(identity.get(key) or "").strip()
            if value:
                return value
        return "unknown"
    return str(identity).strip()


def _first_claim_text(claims: Mapping[str, object], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = claims.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _scalar_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _row_sections(value: object) -> dict[str, Mapping[str, Any]]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items() if isinstance(item, Mapping)}
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, Mapping):
        return {}
    return {str(key): item for key, item in parsed.items() if isinstance(item, Mapping)}


def _stable_row_digest(row: pd.Series) -> str:
    payload = {
        str(key): value
        for key, value in row.to_dict().items()
        if not str(key).startswith("_")
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


persist_fundamentals = persist_fundamental_evidence
write_fundamental_evidence = persist_fundamental_evidence


__all__ = [
    "FUNDAMENTAL_CLEAN_PATH",
    "FUNDAMENTAL_RAW_DIR",
    "FUNDAMENTAL_SCHEMA_VERSION",
    "FundamentalEvidence",
    "FundamentalPersistenceResult",
    "FundamentalRowAssessment",
    "assess_fundamental_row",
    "build_fundamental_evidence",
    "load_fundamental_evidence",
    "latest_fundamental_rows",
    "merge_fundamental_sources",
    "persist_fundamental_evidence",
    "persist_fundamentals",
    "sort_fundamental_evidence",
    "write_fundamental_evidence",
]
