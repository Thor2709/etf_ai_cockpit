"""Point-in-time corporate-action, total-return and FX services.

The module deliberately keeps raw prices separate from immutable action and FX
observations.  Derived series are reproducible projections: corrections append
new revisions, decision-time queries never see later knowledge, and no result
has execution authority.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict, deque
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Mapping, Sequence, cast

import numpy as np
import pandas as pd

from etf_cockpit.data.bitemporal import BitemporalError, BitemporalObservation, BitemporalStore


_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_ACTION_DATASET = "market.corporate_actions.v1"
_ACTION_COVERAGE_DATASET = "market.corporate_action_coverage.v1"
_FX_DATASET = "market.fx_observations.v1"
_TOTAL_RETURN_CONVENTIONS = {"reinvest_on_ex_date", "cash_on_payable_date", "price_plus_reinvested_income", "split_adjusted"}


class MarketAdjustmentError(ValueError):
    """Raised when market evidence cannot be used without inventing facts."""


class CorporateActionType(StrEnum):
    SPLIT = "split"
    DIVIDEND = "dividend"
    CASH_DIVIDEND = "cash_dividend"
    STOCK_DIVIDEND = "stock_dividend"
    CAPITAL_GAIN = "capital_gain"
    DISTRIBUTION = "distribution"
    INTEREST = "interest"
    RIGHTS = "rights"
    SPIN_OFF = "spin_off"
    MERGER = "merger"
    SYMBOL_CHANGE = "symbol_change"
    CURRENCY_CHANGE = "currency_change"
    COUPON = "coupon"
    ACCRUED_SETTLEMENT = "accrued_settlement"
    PRINCIPAL_REDEMPTION = "principal_redemption"
    REDEMPTION = "redemption"
    CALL = "call"
    PUT = "put"
    AMORTISATION = "amortisation"
    TENDER = "tender"
    EXCHANGE = "exchange"
    DEFAULT = "default"
    RECOVERY = "recovery"


_INCOME_ACTIONS = {
    CorporateActionType.DIVIDEND,
    CorporateActionType.CASH_DIVIDEND,
    CorporateActionType.CAPITAL_GAIN,
    CorporateActionType.DISTRIBUTION,
    CorporateActionType.COUPON,
    CorporateActionType.INTEREST,
    CorporateActionType.ACCRUED_SETTLEMENT,
    CorporateActionType.RECOVERY,
}
_PRINCIPAL_ACTIONS = {
    CorporateActionType.PRINCIPAL_REDEMPTION,
    CorporateActionType.REDEMPTION,
    CorporateActionType.CALL,
    CorporateActionType.PUT,
    CorporateActionType.AMORTISATION,
    CorporateActionType.TENDER,
}
_CASH_ACTIONS = _INCOME_ACTIONS | _PRINCIPAL_ACTIONS


def _utc(value: str | datetime, field_name: str) -> str:
    try:
        parsed = pd.Timestamp(value)
    except Exception as exc:
        raise MarketAdjustmentError(f"{field_name} must be an ISO timestamp") from exc
    if pd.isna(parsed):
        raise MarketAdjustmentError(f"{field_name} must be an ISO timestamp")
    if parsed.tzinfo is None:
        parsed = parsed.tz_localize("UTC")
    else:
        parsed = parsed.tz_convert("UTC")
    return parsed.isoformat().replace("+00:00", "Z")


def _optional_utc(value: str | datetime | None, field_name: str) -> str | None:
    return None if value is None or str(value).strip() == "" else _utc(value, field_name)


def _text(value: object, field_name: str) -> str:
    result = str(value).strip()
    if not result:
        raise MarketAdjustmentError(f"{field_name} is required")
    return result


_MINOR_UNIT_CURRENCIES = frozenset({"GBp", "GBX", "ILA", "ZAc"})


def _currency(value: str | None, *, required: bool = False) -> str | None:
    if value is None or str(value).strip() == "":
        if required:
            raise MarketAdjustmentError("currency is required")
        return None
    raw = str(value).strip()
    if raw in _MINOR_UNIT_CURRENCIES:
        raise MarketAdjustmentError(f"minor-unit currency code requires major-unit conversion: {raw}")
    result = raw.upper()
    if not _CURRENCY_RE.fullmatch(result):
        raise MarketAdjustmentError(f"invalid currency code: {value}")
    return result


def _checksum(value: str) -> str:
    result = str(value).lower()
    if result.startswith("sha256:"):
        return hashlib.sha256(result.encode("utf-8")).hexdigest()
    if not _SHA256_RE.fullmatch(result):
        raise MarketAdjustmentError("source_checksum must be a 64-character SHA-256 value")
    return result


@dataclass(frozen=True)
class CorporateAction:
    action_id: str
    instrument_id: str
    action_type: str
    announced_at: str
    effective_at: str
    ex_date: str | None
    payable_at: str | None
    known_at: str
    revision: int
    source: str
    source_id: str
    source_checksum: str
    ratio: float | None = None
    amount: float | None = None
    currency: str | None = None
    withholding_rate: float = 0.0
    status: str = "active"
    terms: Mapping[str, object] = field(default_factory=dict)
    execution_allowed: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "action_id", _text(self.action_id, "action_id"))
        object.__setattr__(self, "instrument_id", _text(self.instrument_id, "instrument_id"))
        object.__setattr__(self, "source", _text(self.source, "source"))
        object.__setattr__(self, "source_id", _text(self.source_id, "source_id"))
        object.__setattr__(self, "action_type", str(self.action_type).strip().lower())
        object.__setattr__(self, "source_checksum", _checksum(self.source_checksum))
        if int(self.revision) < 1:
            raise MarketAdjustmentError("revision must be positive")
        object.__setattr__(self, "revision", int(self.revision))
        object.__setattr__(self, "announced_at", _utc(self.announced_at, "announced_at"))
        object.__setattr__(self, "effective_at", _utc(self.effective_at, "effective_at"))
        object.__setattr__(self, "known_at", _utc(self.known_at, "known_at"))
        object.__setattr__(self, "ex_date", None if self.ex_date is None else str(self.ex_date)[:10])
        object.__setattr__(self, "payable_at", _optional_utc(self.payable_at, "payable_at"))
        if pd.Timestamp(self.known_at) < pd.Timestamp(self.announced_at):
            raise MarketAdjustmentError("known_at cannot precede announced_at")
        ratio = None if self.ratio is None else float(self.ratio)
        amount = None if self.amount is None else float(self.amount)
        withholding = float(self.withholding_rate)
        object.__setattr__(self, "ratio", ratio)
        object.__setattr__(self, "amount", amount)
        object.__setattr__(self, "withholding_rate", withholding)
        object.__setattr__(self, "currency", _currency(self.currency))
        if self.status not in {"active", "superseded", "retracted"}:
            raise MarketAdjustmentError(f"unsupported action status: {self.status}")
        object.__setattr__(self, "terms", dict(self.terms))

    @property
    def event_at(self) -> str:
        return self.ex_date or self.effective_at

    @property
    def quantity_factor(self) -> float:
        return 1.0 if self.ratio is None else self.ratio

    @property
    def cash_amount(self) -> float:
        return 0.0 if self.amount is None else self.amount

    @property
    def external_flow(self) -> bool:
        return False

    @property
    def cash_flow_classification(self) -> str:
        kind = CorporateActionType(self.action_type)
        if kind in _INCOME_ACTIONS:
            return "investment_income"
        if kind in _PRINCIPAL_ACTIONS:
            return "security_principal"
        if kind is CorporateActionType.DEFAULT:
            return "credit_loss"
        return "non_cash_security_event"

    @property
    def net_cash_amount(self) -> float:
        return self.cash_amount * (1.0 - self.withholding_rate)

    def validate(self) -> None:
        try:
            kind = CorporateActionType(self.action_type)
        except ValueError as exc:
            raise MarketAdjustmentError(f"unsupported corporate action: {self.action_type}") from exc
        if self.ratio is not None and (not math.isfinite(self.ratio) or self.ratio <= 0):
            raise MarketAdjustmentError("ratio must be positive")
        if self.amount is not None and (not math.isfinite(self.amount) or self.amount < 0):
            raise MarketAdjustmentError("amount cannot be negative")
        if not math.isfinite(self.withholding_rate) or not 0 <= self.withholding_rate <= 1:
            raise MarketAdjustmentError("withholding_rate must be between zero and one")
        if kind is CorporateActionType.SPLIT and (self.ratio is None or math.isclose(self.ratio, 1.0)):
            raise MarketAdjustmentError("split requires a non-unit ratio")
        if kind in _CASH_ACTIONS and (self.amount is None or self.amount <= 0):
            raise MarketAdjustmentError(f"{kind.value} requires a positive amount")
        if self.cash_amount > 0 and self.currency is None:
            raise MarketAdjustmentError("cash corporate actions require currency")

    def as_dict(self) -> dict[str, object]:
        value = asdict(self)
        value["cash_flow_classification"] = self.cash_flow_classification
        value["net_cash_amount"] = self.net_cash_amount
        return value


@dataclass(frozen=True)
class CorporateActionCoverage:
    instrument_id: str
    coverage_through: str
    published_at: str
    retrieved_at: str
    known_at: str
    revision: int
    source: str
    source_id: str
    source_checksum: str
    status: str = "active"
    _canonical_evidence_digest: str = field(default="", init=False, repr=False, compare=False)
    execution_allowed: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "instrument_id", _text(self.instrument_id, "instrument_id"))
        object.__setattr__(self, "coverage_through", _utc(self.coverage_through, "coverage_through"))
        object.__setattr__(self, "published_at", _utc(self.published_at, "published_at"))
        object.__setattr__(self, "retrieved_at", _utc(self.retrieved_at, "retrieved_at"))
        object.__setattr__(self, "known_at", _utc(self.known_at, "known_at"))
        object.__setattr__(self, "source", _text(self.source, "source"))
        object.__setattr__(self, "source_id", _text(self.source_id, "source_id"))
        object.__setattr__(self, "source_checksum", _checksum(self.source_checksum))
        if int(self.revision) < 1:
            raise MarketAdjustmentError("revision must be positive")
        object.__setattr__(self, "revision", int(self.revision))
        if pd.Timestamp(self.retrieved_at) < pd.Timestamp(self.published_at):
            raise MarketAdjustmentError("retrieved_at cannot precede published_at")
        if pd.Timestamp(self.known_at) < max(pd.Timestamp(self.published_at), pd.Timestamp(self.retrieved_at)):
            raise MarketAdjustmentError("known_at cannot precede publication or retrieval")
        if pd.Timestamp(self.known_at) < pd.Timestamp(self.coverage_through):
            raise MarketAdjustmentError("known_at cannot precede coverage_through")
        if self.status not in {"active", "superseded", "retracted"}:
            raise MarketAdjustmentError(f"unsupported coverage status: {self.status}")

    def as_dict(self) -> dict[str, object]:
        value = asdict(self)
        value.pop("_canonical_evidence_digest", None)
        return value


def _coverage_evidence_digest(coverage: CorporateActionCoverage) -> str:
    payload = json.dumps(
        coverage.as_dict(),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _mark_canonical_coverage(coverage: CorporateActionCoverage) -> CorporateActionCoverage:
    object.__setattr__(coverage, "_canonical_evidence_digest", _coverage_evidence_digest(coverage))
    return coverage


def is_canonical_corporate_action_coverage(value: object) -> bool:
    """Return whether coverage came through the append-only canonical store unchanged."""

    return (
        isinstance(value, CorporateActionCoverage)
        and bool(value._canonical_evidence_digest)
        and value._canonical_evidence_digest == _coverage_evidence_digest(value)
    )


def _fx_rate_float(rate: object) -> float:
    """Return a usable FX rate or raise: not bool, finite, positive, above the subnormal guard, invertible."""

    if isinstance(rate, (bool, np.bool_)):
        raise MarketAdjustmentError("FX rate must be numeric, not boolean")
    try:
        value = float(str(rate).strip() if isinstance(rate, str) else rate)  # type: ignore[arg-type]
    except (TypeError, ValueError, ArithmeticError) as exc:
        raise MarketAdjustmentError("FX rate must be numeric") from exc
    if not math.isfinite(value) or value <= 0:
        raise MarketAdjustmentError("FX rate must be positive")
    # Subnormal rates lose precision and their inverse overflows; reject both ends.
    if value < sys.float_info.min or not math.isfinite(1.0 / value) or 1.0 / value < sys.float_info.min:
        raise MarketAdjustmentError("FX rate is outside the supported range")
    return value


@dataclass(frozen=True)
class FXObservation:
    observation_id: str
    base_currency: str
    quote_currency: str
    rate: object
    valid_at: str
    published_at: str
    retrieved_at: str
    known_at: str
    revision: int
    source: str
    source_id: str
    source_checksum: str
    is_reference: bool = True
    executable: bool = False
    authority: str = "official"
    status: str = "active"
    execution_allowed: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "observation_id", _text(self.observation_id, "observation_id"))
        object.__setattr__(self, "base_currency", _currency(self.base_currency, required=True))
        object.__setattr__(self, "quote_currency", _currency(self.quote_currency, required=True))
        if self.base_currency == self.quote_currency:
            raise MarketAdjustmentError("FX base and quote currencies must differ")
        _fx_rate_float(self.rate)
        object.__setattr__(self, "valid_at", _utc(self.valid_at, "valid_at"))
        object.__setattr__(self, "published_at", _utc(self.published_at, "published_at"))
        object.__setattr__(self, "retrieved_at", _utc(self.retrieved_at, "retrieved_at"))
        object.__setattr__(self, "known_at", _utc(self.known_at, "known_at"))
        object.__setattr__(self, "source", _text(self.source, "source"))
        object.__setattr__(self, "source_id", _text(self.source_id, "source_id"))
        object.__setattr__(self, "source_checksum", _checksum(self.source_checksum))
        if int(self.revision) < 1:
            raise MarketAdjustmentError("revision must be positive")
        object.__setattr__(self, "revision", int(self.revision))
        if self.authority not in {"official", "regulated", "provider", "broker", "manual"}:
            raise MarketAdjustmentError(f"unsupported FX authority: {self.authority}")
        if self.status not in {"active", "superseded", "retracted"}:
            raise MarketAdjustmentError(f"unsupported FX status: {self.status}")
        if pd.Timestamp(self.retrieved_at) < pd.Timestamp(self.published_at):
            raise MarketAdjustmentError("retrieved_at cannot precede published_at")
        if pd.Timestamp(self.known_at) < max(pd.Timestamp(self.published_at), pd.Timestamp(self.retrieved_at)):
            raise MarketAdjustmentError("known_at cannot precede publication or retrieval")

    @property
    def pair(self) -> str:
        return f"{self.base_currency}/{self.quote_currency}"

    @property
    def valuation_at(self) -> str:
        return self.valid_at

    @property
    def available_at(self) -> str:
        return self.known_at

    @property
    def rate_label(self) -> str:
        return "reference" if self.is_reference else "executable" if self.executable else "indicative"

    def validate(self) -> None:
        _fx_rate_float(self.rate)
        if self.is_reference and self.executable:
            raise MarketAdjustmentError("a reference FX rate cannot be executable")

    def as_dict(self) -> dict[str, object]:
        value = asdict(self)
        value["rate"] = str(self.rate)
        value["pair"] = self.pair
        value["valuation_at"] = self.valuation_at
        value["rate_label"] = self.rate_label
        return value


class _ObservationStore:
    dataset_id: str

    def __init__(self, root: Path):
        self.root = Path(root)
        self._store = BitemporalStore(self.root)

    def close(self) -> None:
        self._store.close()

    def __enter__(self) -> _ObservationStore:
        return self

    def __exit__(self, _exc_type: object, _exc: object, _traceback: object) -> None:
        self.close()

    def _append(self, *, entity_id: str, stable_id: str, value: Mapping[str, object], revision: int, source_id: str, source_checksum: str, valid_from: str, known_at: str, published_at: str, status: str) -> BitemporalObservation:
        history = [item for item in self._store.observations(self.dataset_id, entity_id=entity_id) if item.stable_id == stable_id]
        if history:
            maximum = max(item.revision for item in history)
            if revision <= maximum:
                raise MarketAdjustmentError(f"revision must advance beyond {maximum} for {stable_id}")
            latest_known_at = max(pd.Timestamp(item.available_at) for item in history)
            if pd.Timestamp(known_at) < latest_known_at:
                raise MarketAdjustmentError(f"known_at cannot move backwards for {stable_id}")
        try:
            return self._store.record_observation(
                dataset_id=self.dataset_id,
                entity_id=entity_id,
                stable_id=stable_id,
                run_id=f"{self.dataset_id}:{source_id}:{revision}",
                value=dict(value),
                source_id=source_id,
                source_checksum=source_checksum,
                revision=revision,
                valid_from=valid_from,
                available_at=known_at,
                observed_at=known_at,
                published_at=published_at,
                status=status,
                require_revision_advance=True,
            )
        except BitemporalError as exc:
            raise MarketAdjustmentError(str(exc)) from exc

    def _values(self, *, entity_id: str | None = None, decision_time: str | datetime | None = None) -> list[dict[str, object]]:
        if decision_time is None:
            observations = self._store.observations(self.dataset_id, entity_id=entity_id)
            return [dict(item.value) for item in observations]
        # valid_from is an event/coverage time here (an announced action may take effect after the
        # knowledge cutoff); every caller applies its own effective/coverage cutoff to the result.
        frame = self._store.as_of(self.dataset_id, _utc(decision_time, "decision_time"), entity_id=entity_id, effective_validity=False)
        if frame.empty:
            return []
        return [dict(value) for value in frame["value"].tolist()]


class CorporateActionStore(_ObservationStore):
    """Append-only action/cash-flow store using the shared bitemporal ledger."""

    dataset_id = _ACTION_DATASET

    def append(self, action: CorporateAction) -> CorporateAction:
        if not isinstance(action, CorporateAction):
            raise TypeError("append requires CorporateAction")
        action.validate()
        self._append(
            entity_id=action.instrument_id,
            stable_id=f"{action.action_id}:{action.source_id}",
            value=action.as_dict(),
            revision=action.revision,
            source_id=action.source_id,
            source_checksum=action.source_checksum,
            valid_from=action.effective_at,
            known_at=action.known_at,
            published_at=action.announced_at,
            status=action.status,
        )
        return action

    record = append

    def query(self, instrument_id: str | None = None) -> tuple[CorporateAction, ...]:
        return tuple(_action_from_value(value) for value in self._values(entity_id=instrument_id))

    def as_of(self, instrument_id: str, decision_time: str | datetime | None = None, *, known_at: str | datetime | None = None) -> tuple[CorporateAction, ...]:
        cutoff_value = known_at or decision_time
        if cutoff_value is None:
            raise MarketAdjustmentError("known_at is required")
        values = self._values(entity_id=instrument_id, decision_time=cutoff_value)
        actions = [_action_from_value(value) for value in values]
        cutoff = pd.Timestamp(_utc(cutoff_value, "known_at"))
        return tuple(sorted((item for item in actions if pd.Timestamp(item.known_at) <= cutoff and item.status == "active"), key=lambda item: (item.event_at, item.action_id, item.source_id)))

    def replay(self, instrument_id: str, *, effective_at: str | datetime, known_at: str | datetime) -> tuple[CorporateAction, ...]:
        cutoff = pd.Timestamp(_utc(effective_at, "effective_at"))
        return tuple(item for item in self.as_of(instrument_id, known_at=known_at) if pd.Timestamp(item.effective_at) <= cutoff)


class CorporateActionCoverageStore(_ObservationStore):
    """Persist explicit source coverage so unknown actions never mean no actions."""

    dataset_id = _ACTION_COVERAGE_DATASET

    def append(self, coverage: CorporateActionCoverage) -> CorporateActionCoverage:
        if not isinstance(coverage, CorporateActionCoverage):
            raise TypeError("append requires CorporateActionCoverage")
        self._append(
            entity_id=coverage.instrument_id,
            stable_id=f"{coverage.instrument_id}:{coverage.source_id}",
            value=coverage.as_dict(),
            revision=coverage.revision,
            source_id=coverage.source_id,
            source_checksum=coverage.source_checksum,
            valid_from=coverage.coverage_through,
            known_at=coverage.known_at,
            published_at=coverage.published_at,
            status=coverage.status,
        )
        return _mark_canonical_coverage(coverage)

    record = append

    def as_of(self, instrument_id: str, *, valid_at: str | datetime, known_at: str | datetime) -> tuple[CorporateActionCoverage, ...]:
        values = self._values(entity_id=instrument_id, decision_time=known_at)
        valid_cutoff = pd.Timestamp(_utc(valid_at, "valid_at"))
        known_cutoff = pd.Timestamp(_utc(known_at, "known_at"))
        rows = [_mark_canonical_coverage(_coverage_from_value(value)) for value in values]
        return tuple(
            sorted(
                (
                    item
                    for item in rows
                    if item.status == "active"
                    and pd.Timestamp(item.known_at) <= known_cutoff
                    and pd.Timestamp(item.coverage_through) >= valid_cutoff
                ),
                key=lambda item: (item.coverage_through, item.source_id),
            )
        )


class FXObservationStore(_ObservationStore):
    """Append-only dated FX store with source and reference/executable labels."""

    dataset_id = _FX_DATASET

    def append(self, observation: FXObservation) -> FXObservation:
        if not isinstance(observation, FXObservation):
            raise TypeError("append requires FXObservation")
        observation.validate()
        self._append(
            entity_id=observation.pair,
            stable_id=f"{observation.observation_id}:{observation.source_id}",
            value=observation.as_dict(),
            revision=observation.revision,
            source_id=observation.source_id,
            source_checksum=observation.source_checksum,
            valid_from=observation.valuation_at,
            known_at=observation.known_at,
            published_at=observation.published_at,
            status=observation.status,
        )
        return observation

    record = append

    def query(self, base_currency: str | None = None, quote_currency: str | None = None) -> tuple[FXObservation, ...]:
        pair = None
        if base_currency is not None and quote_currency is not None:
            pair = f"{_currency(base_currency, required=True)}/{_currency(quote_currency, required=True)}"
        elif base_currency is not None:
            pair = str(base_currency)
        return tuple(_fx_from_value(value) for value in self._values(entity_id=pair))

    def snapshot(self, *, known_at: str | datetime) -> tuple[FXObservation, ...]:
        """Return one active revision per stable lineage at a knowledge cutoff."""

        return tuple(_fx_from_value(value) for value in self._values(decision_time=known_at))

    def as_of(self, base_currency: str, quote_currency: str, *, valid_at: str | datetime, known_at: str | datetime) -> tuple[FXObservation, ...]:
        pair = f"{_currency(base_currency, required=True)}/{_currency(quote_currency, required=True)}"
        values = self._values(entity_id=pair, decision_time=known_at)
        cutoff = pd.Timestamp(_utc(known_at, "known_at"))
        valid_cutoff = pd.Timestamp(_utc(valid_at, "valid_at"))
        rows = [_fx_from_value(value) for value in values]
        eligible = [item for item in rows if pd.Timestamp(item.known_at) <= cutoff and pd.Timestamp(item.valid_at) <= valid_cutoff and item.status == "active"]
        if not eligible:
            return ()
        latest_valid = max(pd.Timestamp(item.valid_at) for item in eligible)
        return tuple(sorted((item for item in eligible if pd.Timestamp(item.valid_at) == latest_valid), key=lambda item: (item.valid_at, item.source_id)))

    replay = as_of


@dataclass(frozen=True)
class ProviderReconciliation:
    status: str
    observations: tuple[CorporateAction | FXObservation, ...]
    discrepancies: tuple[str, ...]
    selected_source_id: str | None
    tolerance: float
    execution_allowed: bool = False

    @property
    def available(self) -> bool:
        return self.status == "reconciled"

    @property
    def candidates(self) -> tuple[Mapping[str, object], ...]:
        return tuple(item.as_dict() for item in self.observations)


def _event_date(action: CorporateAction) -> str:
    return pd.Timestamp(_utc(action.event_at, "action_event_at")).date().isoformat()


def _candidate_signature(action: CorporateAction) -> tuple[float, float, str | None, float, str]:
    if action.action_type == CorporateActionType.SPLIT.value:
        # A split is a pure quantity event: provider cash/currency fields are irrelevant.
        return (action.quantity_factor, 0.0, None, 0.0, _event_date(action))
    return (action.quantity_factor, action.cash_amount, action.currency, action.withholding_rate, _event_date(action))


def reconcile_provider_observations(*groups: Sequence[CorporateAction | FXObservation], tolerance: float = 1e-8) -> ProviderReconciliation:
    """Retain all provider candidates and quarantine material disagreement."""

    if tolerance < 0:
        raise MarketAdjustmentError("tolerance cannot be negative")
    observations = tuple(item for group in groups for item in group)
    if not observations:
        return ProviderReconciliation("unavailable", (), ("no_provider_observations",), None, tolerance)
    discrepancies: list[str] = []
    first = observations[0]
    for other in observations[1:]:
        if isinstance(first, CorporateAction) and isinstance(other, CorporateAction):
            left = _candidate_signature(first)
            right = _candidate_signature(other)
            if left[2:] != right[2:] or not math.isclose(left[0], right[0], rel_tol=tolerance, abs_tol=tolerance) or not math.isclose(left[1], right[1], rel_tol=tolerance, abs_tol=tolerance):
                discrepancies.append(f"{first.source_id}!={other.source_id}:action_terms")
        elif isinstance(first, FXObservation) and isinstance(other, FXObservation):
            if first.pair != other.pair or first.valuation_at != other.valuation_at or not math.isclose(float(str(first.rate)), float(str(other.rate)), rel_tol=tolerance, abs_tol=0.0):
                discrepancies.append(f"{first.source_id}!={other.source_id}:fx_rate")
        else:
            discrepancies.append("mixed_observation_types")
    if discrepancies:
        return ProviderReconciliation("quarantined", observations, tuple(discrepancies), None, tolerance)
    ranked = sorted(observations, key=lambda item: (_authority_rank(getattr(item, "authority", "provider")), item.source_id))
    return ProviderReconciliation("reconciled", observations, (), ranked[0].source_id, tolerance)


@dataclass(frozen=True)
class AdjustmentResult:
    status: str
    frame: pd.DataFrame
    convention: str
    action_reconciliation: tuple[ProviderReconciliation, ...]
    warnings: tuple[str, ...] = ()
    price_return: float | None = None
    income_return: float | None = None
    total_return: float | None = None
    adjusted_prices: tuple[float, ...] = ()
    action_ids: tuple[str, ...] = ()
    applied_ratio: float = 1.0
    raw_prices: tuple[float, ...] = ()
    execution_allowed: bool = False
    _canonical_derivation_digest: str = field(default="", init=False, repr=False, compare=False)

    @property
    def available(self) -> bool:
        return self.status == "available"

    def round_trip(self, _raw_prices: Sequence[float] | None = None) -> tuple[float, ...]:
        if self.raw_prices:
            return self.raw_prices
        return tuple(float(value) for value in (_raw_prices or ()))


def _adjustment_frame_digest(frame: pd.DataFrame) -> str:
    payload = frame.to_json(
        orient="split",
        date_format="iso",
        date_unit="ns",
        double_precision=15,
        index=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _adjustment_derivation_digest(result: AdjustmentResult) -> str:
    payload = {
        "status": result.status,
        "frame_sha256": _adjustment_frame_digest(result.frame),
        "convention": result.convention,
        "action_reconciliation": [asdict(item) for item in result.action_reconciliation],
        "warnings": list(result.warnings),
        "price_return": result.price_return,
        "income_return": result.income_return,
        "total_return": result.total_return,
        "adjusted_prices": list(result.adjusted_prices),
        "action_ids": list(result.action_ids),
        "applied_ratio": result.applied_ratio,
        "raw_prices": list(result.raw_prices),
        "execution_allowed": result.execution_allowed,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _mark_canonical_adjustment(result: AdjustmentResult) -> AdjustmentResult:
    object.__setattr__(result, "_canonical_derivation_digest", _adjustment_derivation_digest(result))
    return result


def is_canonical_adjustment_result(value: object) -> bool:
    """Return whether the canonical adjustment generator issued this unchanged result."""

    return (
        isinstance(value, AdjustmentResult)
        and bool(value._canonical_derivation_digest)
        and value._canonical_derivation_digest == _adjustment_derivation_digest(value)
    )


def _applied_date(action: CorporateAction, convention: str) -> pd.Timestamp:
    """Use the ex-date except for cash-only actions under the payable-date convention."""

    if convention == "cash_on_payable_date" and action.ratio is None:
        value = action.payable_at or action.event_at
    else:
        value = action.event_at
    return pd.Timestamp(_utc(value, "action_event_at")).normalize()


def _action_group_key(action: CorporateAction) -> tuple[str, ...]:
    if action.action_type == CorporateActionType.SPLIT.value:
        # Providers name the same split differently: identity is (instrument, ex-date).
        return ("split", action.instrument_id, _event_date(action))
    # A cash action has no provider id in its key: two providers name one payment differently.
    return (action.action_type, action.instrument_id, _event_date(action), action.currency or "")


def _claim_terms(action: CorporateAction) -> tuple[float, float, float]:
    return (action.cash_amount, action.quantity_factor, action.withholding_rate)


@dataclass(frozen=True)
class _ResolvedActions:
    selected: tuple[CorporateAction, ...]
    reconciliations: tuple[ProviderReconciliation, ...]
    warnings: tuple[str, ...]
    conflicts: tuple[tuple[CorporateAction, ...], ...]


def _resolve_actions(actions: Sequence[CorporateAction], tolerance: float) -> _ResolvedActions:
    """Deduplicate actions across providers; disagreeing candidates are conflicts, never summed."""

    selected: list[CorporateAction] = []
    reconciliations: list[ProviderReconciliation] = []
    warnings: list[str] = []
    conflicts: list[tuple[CorporateAction, ...]] = []

    def quarantine(candidates: Sequence[CorporateAction], report: ProviderReconciliation) -> None:
        reconciliations.append(report)
        warnings.append(f"quarantined_action:{candidates[0].action_id}")
        conflicts.append(tuple(candidates))

    # One provider id names one event: an id whose rows disagree (ex-date or terms) is quarantined whole.
    by_id: dict[tuple[str, str], list[CorporateAction]] = defaultdict(list)
    for action in actions:
        if action.action_type != CorporateActionType.SPLIT.value:
            by_id[(action.action_id, action.action_type)].append(action)
    disputed: set[tuple[str, str]] = set()
    for id_key, candidates in by_id.items():
        report = reconcile_provider_observations(candidates, tolerance=tolerance)
        if not report.available:
            disputed.add(id_key)
            quarantine(candidates, report)

    groups: dict[tuple[str, ...], list[CorporateAction]] = defaultdict(list)
    for action in actions:
        if (action.action_id, action.action_type) not in disputed:
            groups[_action_group_key(action)].append(action)
    for key, candidates in groups.items():
        if key[0] == CorporateActionType.SPLIT.value:
            report = reconcile_provider_observations(candidates, tolerance=tolerance)
            if not report.available or report.selected_source_id is None:
                quarantine(candidates, report)
                continue
            reconciliations.append(report)
            selected.append(next(item for item in candidates if item.source_id == report.selected_source_id))
            continue
        # Per key and provider the sorted claims are the events of that provider; all providers must agree.
        claims: dict[str, dict[str, CorporateAction]] = defaultdict(dict)
        for action in candidates:
            claims[action.source].setdefault(action.action_id, action)
        ordered = [sorted(items.values(), key=_claim_terms) for _, items in sorted(claims.items())]
        first = ordered[0]
        discrepancies = tuple(
            f"{first[0].source_id}!={other[0].source_id}:action_terms"
            for other in ordered[1:]
            if len(other) != len(first)
            or any(
                not all(math.isclose(a, b, rel_tol=tolerance, abs_tol=tolerance) for a, b in zip(_claim_terms(left), _claim_terms(right), strict=True))
                for left, right in zip(first, other, strict=True)
            )
        )
        if discrepancies:
            quarantine(candidates, ProviderReconciliation("quarantined", tuple(candidates), discrepancies, None, tolerance))
            continue
        reconciliations.append(ProviderReconciliation("reconciled", tuple(candidates), (), first[0].source_id, tolerance))
        selected.extend(first)
    return _ResolvedActions(tuple(selected), tuple(reconciliations), tuple(warnings), tuple(conflicts))


def _price_currency_of(raw_prices: pd.DataFrame, explicit: str | None) -> tuple[str | None, bool]:
    """Return (currency, mixed); mixed rows never get a single guessed currency."""

    values = (
        {
            (text if text in _MINOR_UNIT_CURRENCIES else text.upper())
            for item in raw_prices["currency"].dropna()
            if (text := str(item).strip())
        }
        if "currency" in raw_prices.columns
        else set()
    )
    declared = _currency(explicit)
    if declared is not None:
        # Rows quoted in a currency other than the declared one are mixed evidence, not a guessable currency.
        return declared, bool(values - {declared})
    if not values:
        return None, False
    if len(values) > 1:
        return None, True
    return (next(iter(values)) if values else None), False


def _duplicate_rows_disagree(
    frame: pd.DataFrame, identity: pd.DataFrame, duplicated: pd.Series, tolerance: float
) -> pd.Series:
    """Flag duplicate rows whose other evidence columns (nav, dividend, index, ...) differ from the first row of their key."""
    clash = pd.Series(False, index=frame.index)
    keys = [identity[column] for column in identity.columns]
    for column in frame.columns:
        if column in {"date", "close", "raw_close", "known_at"}:
            continue
        values = frame[column]
        first = values.groupby(keys, dropna=False, sort=False).transform(
            lambda group: group.iloc[0]
        )
        numeric = pd.to_numeric(values, errors="coerce")
        first_numeric = pd.to_numeric(first, errors="coerce")
        if numeric.notna().sum() == values.notna().sum() and first_numeric.notna().sum() == first.notna().sum():
            left, right = numeric.to_numpy(dtype=float), first_numeric.to_numpy(dtype=float)
            same = (np.isnan(left) & np.isnan(right)) | np.isclose(left, right, rtol=tolerance, atol=0.0, equal_nan=False)
            differs = pd.Series(~same, index=frame.index)
        else:
            differs = pd.Series(values.astype(str).to_numpy() != first.astype(str).to_numpy(), index=frame.index)
        clash |= duplicated & differs
    return clash


def apply_total_return_adjustments(
    raw_prices: pd.DataFrame | Sequence[float] | None = None,
    actions: Sequence[CorporateAction] = (),
    *,
    prices: Sequence[float] | None = None,
    convention: str = "reinvest_on_ex_date",
    discrepancy_tolerance: float = 1e-8,
    price_currency: str | None = None,
) -> AdjustmentResult:
    """Derive adjusted and total-return series without modifying raw prices.

    Price return (split/quantity adjusted, cash excluded) and total return (cash
    included) are separate columns: the price-only series is the column
    ``price_adjusted_close``, whatever the convention (``split_adjusted`` is accepted
    and gives the same total-return basis). ``adjusted_close`` stays total-return based;
    ``applied_ratio`` is split-only for share-count reconciliation. A conflict
    or unusable action makes only the affected basis NaN; ``raw_close`` remains.
    When candles have no ``known_at``, action visibility uses the UTC start of
    each candle date as a conservative knowledge cutoff.
    """

    if prices is not None:
        raw_prices = prices
    if raw_prices is None:
        raise MarketAdjustmentError("prices are required")
    if convention not in _TOTAL_RETURN_CONVENTIONS:
        raise MarketAdjustmentError(f"unsupported total-return convention: {convention}")
    for action in actions:
        action.validate()
    if not isinstance(raw_prices, pd.DataFrame):
        values = tuple(float(value) for value in raw_prices)
        # An exact total loss (final price 0) is representable; earlier prices must stay positive.
        if (
            len(values) < 2
            or any(not math.isfinite(value) or value <= 0 for value in values[:-1])
            or not math.isfinite(values[-1])
            or values[-1] < 0
        ):
            raise MarketAdjustmentError("prices require at least two positive values (the last may be zero)")
        resolved = _resolve_actions(actions, discrepancy_tolerance)
        if resolved.conflicts:
            return _mark_canonical_adjustment(
                AdjustmentResult(
                    "quarantined",
                    pd.DataFrame({"raw_close": values, "adjusted_close": math.nan}),
                    convention,
                    resolved.reconciliations,
                    resolved.warnings,
                    raw_prices=values,
                )
            )
        chosen = resolved.selected
        ratio = math.prod(item.quantity_factor for item in chosen if item.action_type == "split")
        adjusted = (*tuple(value / ratio for value in values[:-1]), values[-1])
        price_return = values[-1] * ratio / values[0] - 1.0
        income_return = sum(item.net_cash_amount for item in chosen if item.cash_flow_classification == "investment_income") / values[0]
        security_cash = sum(item.net_cash_amount for item in chosen)
        total_return = (values[-1] * ratio + security_cash) / values[0] - 1.0
        if ratio != 1.0 and security_cash:
            # Undated prices cannot say whether cash is per pre- or post-split share (AUD-012.c): withhold both.
            income_return = total_return = None
        return _mark_canonical_adjustment(AdjustmentResult(
            "available",
            # Undated prices cannot reinvest cash on its ex-date, so the total-return adjusted_close is withheld
            # when cash was paid; the split-only sequence stays in price_adjusted_close and adjusted_prices.
            pd.DataFrame({"raw_close": values, "price_adjusted_close": adjusted,
                          "adjusted_close": math.nan if security_cash else adjusted}),
            convention,
            resolved.reconciliations,
            (),
            price_return,
            income_return,
            total_return,
            adjusted,
            tuple(item.action_id for item in chosen),
            ratio,
            values,
        ))
    required = {"date", "close"}
    missing = required - set(raw_prices.columns)
    if missing:
        raise MarketAdjustmentError(f"raw prices require columns: {', '.join(sorted(missing))}")
    frame = raw_prices.copy(deep=True)
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce", utc=True)
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    if frame["date"].isna().any() or not np.isfinite(frame["close"]).all() or frame["close"].lt(0).any():
        raise MarketAdjustmentError("raw prices contain invalid dates or non-finite/negative close values")
    if "known_at" in frame.columns:
        # Same-day vintages order by knowledge time so the last row of a day is its latest vintage.
        frame["_vintage_order"] = pd.to_datetime(frame["known_at"], errors="coerce", utc=True)
        frame = frame.sort_values(["date", "_vintage_order"], kind="stable", na_position="first").drop(columns="_vintage_order")
    else:
        frame = frame.sort_values("date", kind="stable")
    frame = frame.reset_index(drop=True)
    frame["raw_close"] = frame["close"].astype(float)

    warnings: list[str] = []
    # Duplicate daily candles collapse before adjustment so an action is never applied twice.
    # Rows of one day that carry different ``known_at`` stamps are revisions, kept for as-known selection.
    day = frame["date"].dt.normalize()
    identity = pd.DataFrame({"day": day})
    if "known_at" in frame.columns:
        identity["known_at"] = pd.to_datetime(frame["known_at"], errors="coerce", utc=True)
    duplicated = identity.duplicated(keep="first")
    if duplicated.any():
        # Same (day, known_at) key with a different close is conflicting evidence; NaT stamps group together.
        first_close = frame.groupby(
            [identity[column] for column in identity.columns], dropna=False, sort=False
        )["raw_close"].transform("first")
        clash = duplicated & ~np.isclose(
            frame["raw_close"].to_numpy(dtype=float),
            first_close.to_numpy(dtype=float),
            rtol=discrepancy_tolerance,
            atol=0.0,
        )
        clash = clash | _duplicate_rows_disagree(frame, identity, duplicated, discrepancy_tolerance)
        if clash.any():
            warnings.extend(f"conflicting_duplicate_candle:{item}" for item in sorted({day.iloc[i].date().isoformat() for i in frame.index[clash]}))
            return _mark_canonical_adjustment(
                AdjustmentResult("quarantined", _unavailable_adjustment_frame(frame), convention, (), tuple(warnings))
            )
        drop = duplicated
        if drop.any():
            warnings.append(f"collapsed_duplicate_candles:{int(drop.sum())}")
            frame = frame.loc[~drop.to_numpy()].reset_index(drop=True)
    # An exact total loss (last close 0) is representable; a zero before the end is not.
    if frame["raw_close"].iloc[0] <= 0 or (len(frame) > 1 and frame["raw_close"].iloc[:-1].le(0).any()):
        raise MarketAdjustmentError("raw prices contain invalid dates or non-finite/non-positive close values")

    # Resolve before filtering so conflicting provider vintages cannot disappear
    # merely because one candidate falls outside this price range.
    first_day = pd.Timestamp(frame["date"].iloc[0]).normalize()
    last_day = pd.Timestamp(frame["date"].iloc[-1]).normalize()
    resolved = _resolve_actions(actions, discrepancy_tolerance)
    warnings.extend(resolved.warnings)
    in_range: list[CorporateAction] = []
    for action in resolved.selected:
        applied = _applied_date(action, convention)
        if applied <= first_day:
            warnings.append(f"ignored_out_of_range_action:{action.action_id}:not_after_first_candle")
        elif applied > last_day:
            warnings.append(f"ignored_out_of_range_action:{action.action_id}:after_last_candle")
        else:
            in_range.append(action)

    price_blocked = any(item.ratio is not None for group in resolved.conflicts for item in group)
    total_blocked = bool(resolved.conflicts)
    status = "quarantined" if resolved.conflicts else "available"

    events: dict[pd.Timestamp, list[CorporateAction]] = defaultdict(list)
    for action in in_range:
        events[_applied_date(action, convention)].append(action)
    candle_dates = {pd.Timestamp(value).normalize() for value in frame["date"]}
    for event_date, event_actions in events.items():
        if event_date in candle_dates:
            continue
        for action in event_actions:
            warnings.append(f"unmatched_action_date:{action.action_id}")
            status = "quarantined"
            total_blocked = True
            price_blocked = price_blocked or action.ratio is not None

    local_currency, mixed_currency = _price_currency_of(frame, price_currency)
    currency_problem = mixed_currency
    if mixed_currency:
        warnings.append("mixed_price_currency")
    for action in (item for group in events.values() for item in group if item.cash_amount > 0):
        if local_currency is None:
            # Cash distributions on a price series of unknown currency cannot be reconciled: fail closed.
            warnings.append(f"action_currency_unverified:{action.action_id}")
            currency_problem = True
        elif action.currency != local_currency:
            warnings.append(f"action_currency_mismatch:{action.action_id}:{action.currency}!={local_currency}")
            currency_problem = True
    if currency_problem:
        total_blocked = True
        status = status if status == "quarantined" else "unavailable"

    snapshots = list(_price_vintage_snapshots(frame))
    if any(snapshot is None for snapshot in snapshots):
        return _mark_canonical_adjustment(AdjustmentResult(
            "unavailable", _unavailable_adjustment_frame(frame), convention,
            resolved.reconciliations, (*warnings, "price_vintage_unavailable_at_knowledge_time"),
        ))
    # Every snapshot contains all preceding trading days as known at this row's cutoff.
    vintage_paths = [snapshot for snapshot in snapshots if snapshot is not None]
    local_returns: list[float] = [math.nan]
    price_returns: list[float] = [math.nan]
    quantities: list[float] = [1.0]
    cashflows: list[float] = [0.0]
    income: list[float] = [0.0]
    principal: list[float] = [0.0]
    action_ids: list[str] = [""]
    applied_final: set[str] = set()
    # Alternative vintages use the previous trading day's close available at their own knowledge time.
    row_days = [pd.Timestamp(value).normalize() for value in frame["date"]]
    for index in range(1, len(frame)):
        current = float(frame.loc[index, "raw_close"])
        row_day = row_days[index]
        if row_day == first_day:
            # A revision of the first day has no prior close to be measured against.
            price_returns.append(math.nan)
            local_returns.append(math.nan)
            quantities.append(1.0)
            cashflows.append(0.0)
            income.append(0.0)
            principal.append(0.0)
            action_ids.append("")
            continue
        reference_close = float(frame.loc[vintage_paths[index][-2], "raw_close"])
        row_known_at = (
            pd.to_datetime(frame.loc[index, "known_at"], errors="coerce", utc=True)
            if "known_at" in frame.columns
            else row_day
        )
        day_actions = [
            action
            for action in events.get(row_day, [])
            if pd.Timestamp(action.known_at) <= row_known_at
        ]
        quantity_factor = math.prod(item.quantity_factor for item in day_actions)
        net_cash = sum(item.net_cash_amount for item in day_actions)
        income_cash = sum(item.net_cash_amount for item in day_actions if item.cash_flow_classification == "investment_income")
        principal_cash = sum(item.net_cash_amount for item in day_actions if item.cash_flow_classification == "security_principal")
        # Price return is quantity-adjusted only: cash distributions never enter it.
        price_returns.append(current * quantity_factor / reference_close - 1.0)
        # The stated cash is per share held at the open of the ex-date, after a split of that date (AUD-012.c).
        local_returns.append((current * quantity_factor + net_cash * quantity_factor) / reference_close - 1.0)
        quantities.append(quantity_factor)
        cashflows.append(net_cash)
        income.append(income_cash)
        principal.append(principal_cash)
        action_ids.append(",".join(sorted(item.action_id for item in day_actions)))
        if index + 1 == len(row_days) or row_days[index + 1] != row_day:
            applied_final.update(item.action_id for item in day_actions)
    # An in-range action never visible on its applied day's final vintage row is not applied: fail closed.
    invisible = [item for item in in_range if item.action_id not in applied_final]
    for action in invisible:
        warnings.append(f"action_not_visible_at_applied_day:{action.action_id}")
        total_blocked = True
        price_blocked = price_blocked or action.ratio is not None
    if invisible and status == "available":
        status = "unavailable"
    # Each day counts once in cumulative figures: its last (latest-vintage) row.
    day_is_final = [index + 1 == len(row_days) or row_days[index + 1] != day for index, day in enumerate(row_days)]
    # Anchor each row on its own as-known snapshot (never on later publications): the snapshot's first
    # close scaled by that row's index, so a historical adjusted close is stable as new rows arrive.
    first_raw = float(frame.loc[vintage_paths[-1][0], "raw_close"])
    snapshot_first_raw = pd.Series([float(frame.loc[path[0], "raw_close"]) for path in vintage_paths], index=frame.index)

    def _anchored(index: pd.Series) -> pd.Series:
        return index * snapshot_first_raw / 100.0

    frame["price_return"] = price_returns
    frame["local_total_return"] = local_returns
    frame["quantity_factor"] = quantities
    frame["security_cash_flow"] = cashflows
    frame["investment_income"] = income
    frame["security_principal"] = principal
    frame["external_flow"] = 0.0
    frame["action_ids"] = action_ids
    frame["price_return_index"] = _chain_index_by_day(frame, vintage_paths, include_cash=False)
    frame["price_adjusted_close"] = _anchored(frame["price_return_index"])
    frame["total_return_index"] = _chain_index_by_day(frame, vintage_paths, include_cash=True)
    # adjusted_close is the total-return-adjusted close (cash reinvested); price_adjusted_close excludes cash.
    frame["adjusted_close"] = _anchored(frame["total_return_index"])
    frame["adjusted_close_basis"] = "total_return"
    frame["total_return_convention"] = convention
    frame["execution_allowed"] = False

    price_result: float | None = float(frame["price_return_index"].iloc[-1]) / 100.0 - 1.0
    total_result: float | None = float(frame["total_return_index"].iloc[-1]) / 100.0 - 1.0
    cumulative_quantity = 1.0
    scaled_income = 0.0
    for value, quantity, final in zip(income, quantities, day_is_final, strict=True):
        if final:
            cumulative_quantity *= quantity
            scaled_income += value * cumulative_quantity
    income_result: float | None = scaled_income / first_raw
    if price_blocked:
        for column in ("price_return", "price_return_index", "price_adjusted_close", "quantity_factor"):
            frame[column] = math.nan
        price_result = None
    if total_blocked:
        for column in ("local_total_return", "total_return_index", "adjusted_close", "security_cash_flow", "investment_income", "security_principal"):
            frame[column] = math.nan
        total_result = None
        income_result = None
    return _mark_canonical_adjustment(
        AdjustmentResult(
            status,
            frame,
            convention,
            resolved.reconciliations,
            tuple(warnings),
            price_result,
            income_result,
            total_result,
            action_ids=tuple(sorted(applied_final)),
            # Share-count reconciliation is split-only; return indices above
            # retain their total-return basis.
            applied_ratio=math.prod(item.quantity_factor for item in in_range if item.action_type == "split"),
        )
    )


def _price_vintage_snapshots(frame: pd.DataFrame) -> Iterator[Sequence[int] | None]:
    """Select one vintage per prior trading day at each row's knowledge cutoff.

    Undated series retain their legacy daily ordering. An explicit but missing
    knowledge time, or a prior day with no known close, cannot establish a path.
    """
    days = pd.to_datetime(frame["date"], utc=True).dt.normalize() if "date" in frame else pd.Series(range(len(frame)))
    known = pd.to_datetime(frame["known_at"], errors="coerce", utc=True) if "known_at" in frame else None
    # The ordinary, unrevised series needs no per-row snapshot allocation.
    if days.is_unique and (known is None or (known.notna().all() and known.is_monotonic_increasing)):
        yield from (range(position + 1) for position in range(len(frame)))
        return
    by_day: dict[object, list[int]] = {}
    for position, day in enumerate(days):
        by_day.setdefault(day, []).append(position)
    known_values = known.tolist() if known is not None else None
    dated_rows = {
        day: sorted((known_values[item], item) for item in positions if pd.notna(known_values[item]))
        for day, positions in by_day.items()
    } if known_values is not None else {}
    preceding_days: list[object] = []
    for day, positions in by_day.items():
        for position in positions:
            cutoff = known_values[position] if known_values is not None else None
            path: list[int] = []
            valid = known is None or pd.notna(cutoff)
            for prior_day in preceding_days:
                if known_values is None:
                    path.append(by_day[prior_day][-1])
                    continue
                eligible_count = bisect_right(dated_rows[prior_day], (cutoff, len(frame))) if valid else 0
                if not eligible_count:
                    valid = False
                    break
                path.append(dated_rows[prior_day][eligible_count - 1][1])
            yield [*path, position] if valid else None
        preceding_days.append(day)


def _chain_index_by_day(frame: pd.DataFrame, vintage_paths: Sequence[Sequence[int]], *, include_cash: bool) -> pd.Series:
    """Rebuild each daily index from a single consistent as-known price snapshot."""
    closes = frame["raw_close"].to_numpy(dtype=float)
    quantities = frame["quantity_factor"].to_numpy(dtype=float)
    cash = frame["security_cash_flow"].to_numpy(dtype=float) if include_cash else np.zeros(len(frame))
    if all(isinstance(path, range) for path in vintage_paths):
        factors = (closes[1:] * quantities[1:] + cash[1:] * quantities[1:]) / closes[:-1]
        return pd.Series(np.r_[100.0, 100.0 * np.cumprod(factors)], index=frame.index, dtype=float)
    values = [
        100.0 * math.prod((closes[current] * quantities[current] + cash[current] * quantities[current]) / closes[prior]
                          for prior, current in zip(path, path[1:]))
        for path in vintage_paths
    ]
    return pd.Series(values, index=frame.index, dtype=float)


def _unavailable_adjustment_frame(frame: pd.DataFrame) -> pd.DataFrame:
    unavailable = frame.copy()
    for column in ("price_return", "price_return_index", "price_adjusted_close", "local_total_return", "total_return_index", "adjusted_close"):
        unavailable[column] = math.nan
    unavailable["execution_allowed"] = False
    return unavailable


@dataclass(frozen=True)
class AdjustmentReconciliation:
    status: str
    max_residual: float | None
    rows_checked: int
    discrepancies: tuple[str, ...]
    reconciled: bool = False
    action_ids: tuple[str, ...] = ()
    execution_allowed: bool = False


    @property
    def available(self) -> bool:
        return self.status == "available"


def reconcile_adjustments(
    result: AdjustmentResult | pd.DataFrame | Sequence[float] | None = None,
    adjusted_prices: Sequence[float] | None = None,
    actions: Sequence[CorporateAction] = (),
    *,
    raw_prices: Sequence[float] | None = None,
    tolerance: float = 1e-10,
) -> AdjustmentReconciliation:
    if raw_prices is not None:
        result = raw_prices
    if result is None:
        return AdjustmentReconciliation("unavailable", None, 0, ("missing_adjustment_data",))
    if not isinstance(result, (AdjustmentResult, pd.DataFrame)):
        raw = tuple(float(value) for value in result)
        adjusted = tuple(float(value) for value in (adjusted_prices or ()))
        if len(raw) != len(adjusted) or not raw:
            return AdjustmentReconciliation("unavailable", None, 0, ("mismatched_price_series",))
        resolved = _resolve_actions(actions, tolerance=1e-8)
        if resolved.conflicts:
            return AdjustmentReconciliation("quarantined", None, len(raw), resolved.warnings, False, tuple(item.action_id for item in actions))
        ratio = math.prod(item.quantity_factor for item in resolved.selected if item.action_type == "split")
        expected = (*tuple(value / ratio for value in raw[:-1]), raw[-1])
        sequence_residuals = [abs(left - right) for left, right in zip(expected, adjusted, strict=True)]
        maximum = max(sequence_residuals, default=0.0)
        discrepancies = () if maximum <= tolerance else (f"adjustment_residual={maximum:.12g}",)
        return AdjustmentReconciliation("available" if not discrepancies else "quarantined", maximum, len(raw), discrepancies, not discrepancies, tuple(item.action_id for item in actions))
    frame = result.frame if isinstance(result, AdjustmentResult) else result
    required = {"raw_close", "local_total_return", "quantity_factor", "security_cash_flow"}
    if not required.issubset(frame.columns):
        return AdjustmentReconciliation("unavailable", None, 0, ("missing_adjustment_columns",))
    residuals: list[float] = []
    for index, path in enumerate(_price_vintage_snapshots(frame)):
        if path is None:
            return AdjustmentReconciliation("unavailable", None, len(residuals), ("price_vintage_unavailable_at_knowledge_time",))
        if len(path) < 2:
            continue  # a revision of the first day has no prior close
        reference_close = float(frame.iloc[path[-2]]["raw_close"])
        observed = float(frame.iloc[index]["local_total_return"])
        if not math.isfinite(observed):
            return AdjustmentReconciliation("unavailable", None, len(residuals), ("missing_adjustment_return",))
        quantity = float(frame.iloc[index]["quantity_factor"])
        expected_return = (float(frame.iloc[index]["raw_close"]) * quantity + float(frame.iloc[index]["security_cash_flow"]) * quantity) / reference_close - 1.0
        residuals.append(abs(observed - expected_return))
    maximum = max(residuals, default=0.0)
    discrepancies = () if maximum <= tolerance else (f"adjustment_identity_residual={maximum:.12g}",)
    return AdjustmentReconciliation("available" if not discrepancies else "quarantined", maximum, len(residuals), discrepancies, not discrepancies)


@dataclass(frozen=True)
class FXRateResult:
    status: str
    rate: float | None
    base_currency: str
    quote_currency: str
    valuation_at: str
    source_ids: tuple[str, ...]
    source_checksums: tuple[str, ...]
    path: tuple[str, ...]
    rate_label: str | None
    discrepancies: tuple[str, ...] = ()
    execution_allowed: bool = False

    @property
    def available(self) -> bool:
        return self.status == "available" and self.rate is not None

    @property
    def executable(self) -> bool:
        return self.available and self.rate_label == "executable"


def _authority_rank(authority: str) -> int:
    return {"official": 0, "regulated": 1, "broker": 2, "provider": 3, "manual": 4}.get(str(authority), 9)


def _dated_candidates(observations: Sequence[FXObservation], valuation_at: str | datetime, decision_time: str | datetime | None, max_age_days: int) -> list[FXObservation]:
    target = pd.Timestamp(_utc(valuation_at, "valuation_at"))
    decision = pd.Timestamp(_utc(decision_time or valuation_at, "decision_time"))
    eligible = [item for item in observations if item.status == "active" and pd.Timestamp(item.valuation_at) <= target and pd.Timestamp(item.available_at or item.known_at) <= decision]
    if not eligible:
        return []
    latest_instant = max(pd.Timestamp(item.valuation_at) for item in eligible)
    if target - latest_instant > timedelta(days=max_age_days):
        return []
    # All quotes of the latest valuation date stay: the authority ranks before the instant (see _select_fx_edge).
    latest_day = latest_instant.normalize()
    return [item for item in eligible if pd.Timestamp(item.valuation_at).normalize() == latest_day]


def _select_fx_edge(candidates: Sequence[FXObservation], *, tolerance: float) -> tuple[float | None, tuple[FXObservation, ...], tuple[str, ...], str | None]:
    if not candidates:
        return None, (), ("missing_or_stale_fx",), None
    best_rank = min(_authority_rank(item.authority) for item in candidates)
    best = [item for item in candidates if _authority_rank(item.authority) == best_rank]
    latest_instant = max(pd.Timestamp(item.valuation_at) for item in best)
    ranked = tuple(sorted((item for item in best if pd.Timestamp(item.valuation_at) == latest_instant), key=lambda item: (item.source_id, item.observation_id)))
    try:
        rates = [_fx_rate_float(item.rate) for item in ranked]
    except MarketAdjustmentError:
        return None, ranked, ("invalid_fx_rate",), None
    # Relative tolerance only: an absolute floor would accept multi-percent gaps on tiny rates.
    # Comparing the extremes (not the first item) keeps the verdict independent of input order.
    if not math.isclose(min(rates), max(rates), rel_tol=tolerance, abs_tol=0.0):
        return None, ranked, ("conflicted_fx_sources",), None
    reference = rates[0]
    labels = {item.rate_label for item in ranked}
    label = "executable" if labels == {"executable"} else "reference" if "reference" in labels else "indicative"
    return reference, ranked, (), label


def _current_fx_lineage(observations: Sequence[FXObservation], known_at: str | datetime) -> list[FXObservation]:
    """Keep the latest revision known at the cutoff per lineage so revisions never act as rival sources."""

    cutoff = pd.Timestamp(_utc(known_at, "decision_time"))
    latest: dict[tuple[str, str], FXObservation] = {}
    for item in observations:
        if pd.Timestamp(item.known_at) > cutoff:
            continue
        key = (item.observation_id, item.source_id)
        held = latest.get(key)
        if held is None or (item.revision, item.known_at) > (held.revision, held.known_at):
            latest[key] = item
    return list(latest.values())


def derive_fx_cross(
    observations: Sequence[FXObservation] | FXObservationStore,
    base_currency: str,
    quote_currency: str,
    valuation_at: str | datetime | None = None,
    *,
    as_of: str | datetime | None = None,
    decision_time: str | datetime | None = None,
    tolerance: float = 1e-6,
    max_age_days: int = 3,
) -> FXRateResult:
    """Resolve a dated direct/inverse/cross rate and reject inconsistent paths."""

    target_value = as_of or valuation_at
    if target_value is None:
        raise MarketAdjustmentError("as_of is required")
    if isinstance(observations, FXObservationStore):
        observations = observations.snapshot(known_at=decision_time or target_value)
    else:
        observations = _current_fx_lineage(observations, decision_time or target_value)
    base = _currency(base_currency, required=True) or ""
    quote = _currency(quote_currency, required=True) or ""
    target = _utc(target_value, "valuation_at")
    if base == quote:
        return FXRateResult("available", 1.0, base, quote, target, (), (), (base,), "reference")
    edges: dict[str, list[tuple[str, float, tuple[FXObservation, ...], str, int, bool]]] = defaultdict(list)
    pairs = sorted({(item.base_currency, item.quote_currency) for item in observations})
    discrepancies: list[str] = []
    for left, right in pairs:
        dated = _dated_candidates([item for item in observations if item.base_currency == left and item.quote_currency == right], target_value, decision_time, max_age_days)
        rate, selected, errors, label = _select_fx_edge(dated, tolerance=tolerance)
        discrepancies.extend(f"{left}/{right}:{error}" for error in errors)
        if rate is None or label is None:
            continue
        rank = min(_authority_rank(item.authority) for item in selected)
        edges[left].append((right, rate, selected, label, rank, False))
        edges[right].append((left, 1.0 / rate, selected, label, rank, True))
    for neighbours in edges.values():
        neighbours.sort(
            key=lambda item: (
                item[0],
                item[4],
                item[5],
                tuple(source.source_id for source in item[2]),
            )
        )
    requested_pair_conflicts = {
        f"{base}/{quote}:conflicted_fx_sources",
        f"{quote}/{base}:conflicted_fx_sources",
    }
    if requested_pair_conflicts.intersection(discrepancies):
        return FXRateResult("quarantined", None, base, quote, target, (), (), (), None, tuple(sorted(set(discrepancies))))
    if discrepancies and not edges:
        return FXRateResult("quarantined" if any("conflicted" in item for item in discrepancies) else "unavailable", None, base, quote, target, (), (), (), None, tuple(sorted(discrepancies)))

    paths: list[
        tuple[float, tuple[str, ...], tuple[FXObservation, ...], str, int, int, date]
    ] = []
    queue: deque[
        tuple[str, float, tuple[str, ...], tuple[FXObservation, ...], str, int, int]
    ] = deque([(base, 1.0, (base,), (), "executable", 0, 0)])
    while queue:
        currency, rate, path, used, label, authority_rank, inverse_count = queue.popleft()
        if len(path) > 4:
            continue
        for neighbour, edge_rate, sources, edge_label, edge_rank, inverted in edges.get(currency, []):
            if neighbour in path:
                continue
            next_path = (*path, neighbour)
            next_used = (*used, *sources)
            valuation_dates = {
                pd.Timestamp(item.valuation_at).date() for item in next_used
            }
            if len(valuation_dates) != 1:
                continue
            valuation_date = next(iter(valuation_dates))
            next_label = "executable" if label == edge_label == "executable" else "reference" if "reference" in {label, edge_label} else "indicative"
            try:
                next_rate = _fx_rate_float(rate * edge_rate)
            except MarketAdjustmentError:
                return FXRateResult("unavailable", None, base, quote, target, (), (), (), None, ("fx_cross_rate_out_of_supported_range",))
            next_authority_rank = authority_rank + edge_rank
            next_inverse_count = inverse_count + int(inverted)
            if neighbour == quote:
                paths.append((
                    next_rate,
                    next_path,
                    next_used,
                    next_label,
                    next_authority_rank,
                    next_inverse_count,
                    valuation_date,
                ))
            else:
                queue.append((
                    neighbour,
                    next_rate,
                    next_path,
                    next_used,
                    next_label,
                    next_authority_rank,
                    next_inverse_count,
                ))
    if not paths:
        status = "quarantined" if any("conflicted" in item for item in discrepancies) else "unavailable"
        return FXRateResult(status, None, base, quote, target, (), (), (), None, tuple(sorted(set(discrepancies or ["missing_or_stale_fx"]))))
    # Compare only paths built from the latest common valuation date. A stale
    # leg cannot quarantine a fresh direct quote.
    latest_valuation_date = max(item[6] for item in paths)
    comparable = [item for item in paths if item[6] == latest_valuation_date]
    chosen = sorted(
        comparable,
        key=lambda item: (
            len(item[1]),
            item[4],
            item[5],
            item[1],
            tuple(source.source_id for source in item[2]),
        ),
    )[0]
    if any(not math.isclose(item[0], chosen[0], rel_tol=tolerance, abs_tol=0.0) for item in comparable if item is not chosen):
        return FXRateResult("quarantined", None, base, quote, target, (), (), (), None, ("triangular_inconsistency",))
    used = chosen[2]
    return FXRateResult(
        "available",
        chosen[0],
        base,
        quote,
        target,
        tuple(item.source_id for item in used),
        tuple(item.source_checksum for item in used),
        tuple(f"{chosen[1][index]}/{chosen[1][index + 1]}" for index in range(len(chosen[1]) - 1)),
        chosen[3],
        tuple(sorted(set(discrepancies))),
    )


@dataclass(frozen=True)
class SelectedCurrencyReturn:
    status: str
    local_return: float | None
    fx_return: float | None
    output_return: float | None
    identity_residual: float | None
    transaction_at: str | None = None
    valuation_at: str | None = None
    transaction_rate: float | None = None
    valuation_rate: float | None = None
    reason_code: str | None = None
    rate_is_reference: bool = False
    executable: bool = False
    execution_allowed: bool = False
    source_ids: tuple[str, ...] = ()
    source_checksums: tuple[str, ...] = ()
    rate_label: str | None = None

    @property
    def available(self) -> bool:
        return self.status == "available"


def selected_currency_return(
    local_return: float | None,
    fx_return: float | None = None,
    *,
    start_rate: float | None = None,
    end_rate: float | None = None,
    transaction_at: str | datetime | None = None,
    valuation_at: str | datetime | None = None,
    base_currency: str | None = None,
    output_currency: str | None = None,
    fx_store: FXObservationStore | None = None,
    max_age_days: int = 3,
) -> SelectedCurrencyReturn:
    """Apply the canonical multiplicative local/FX realised-return identity."""

    if local_return is None:
        return SelectedCurrencyReturn("unavailable", None, None, None, None)
    local = float(local_return)
    if not math.isfinite(local) or local < -1:
        # Exactly -1 is an exact total loss and stays representable.
        raise MarketAdjustmentError("local_return must be finite and at least -1")
    if (
        fx_return is None
        and start_rate is None
        and end_rate is None
        and _currency(base_currency) is not None
        and _currency(base_currency) == _currency(output_currency)
    ):
        # Identity conversion needs no FX evidence, so it is available even with no (or an empty) store.
        return SelectedCurrencyReturn(
            "available",
            local,
            0.0,
            local,
            0.0,
            _optional_utc(transaction_at, "transaction_at"),
            _optional_utc(valuation_at, "valuation_at"),
            1.0,
            1.0,
            None,
            True,
            False,
            False,
            (),
            (),
            "reference",
        )
    if fx_store is None:
        return SelectedCurrencyReturn("unavailable", local, None, None, None, reason_code="FX_SOURCE_UNLINKED")
    if fx_return is not None or start_rate is not None or end_rate is not None:
        return SelectedCurrencyReturn("unavailable", local, None, None, None, reason_code="FX_SOURCE_UNLINKED")
    reference_rate = False
    executable_rate = False
    source_ids: tuple[str, ...] = ()
    source_checksums: tuple[str, ...] = ()
    start: float | None = None
    end: float | None = None
    transaction_timestamp: str | None = None
    valuation_timestamp: str | None = None
    if fx_store is not None:
        if base_currency is None or output_currency is None or valuation_at is None:
            return SelectedCurrencyReturn("unavailable", local, None, None, None, reason_code="FX_MISSING")
        observations = fx_store.snapshot(known_at=valuation_at)
        if not observations:
            return SelectedCurrencyReturn("unavailable", local, None, None, None, reason_code="FX_MISSING")
        valuation_timestamp = _utc(valuation_at, "valuation_at")
        eligible = [item for item in observations if pd.Timestamp(item.valid_at) <= pd.Timestamp(valuation_timestamp) and pd.Timestamp(item.known_at) <= pd.Timestamp(valuation_timestamp)]
        if not eligible:
            return SelectedCurrencyReturn("unavailable", local, None, None, None, reason_code="FX_MISSING")
        if transaction_at is not None:
            transaction_timestamp = _utc(transaction_at, "transaction_at")
        else:
            # Preserve the earliest derivable or conflicted start; later quotes cannot erase a conflict.
            # Intermediate-edge dates also count; each candidate retains its own decision cutoff.
            relevant = {_currency(base_currency, required=True), _currency(output_currency, required=True)}
            scoped = [item for item in eligible if relevant & {item.base_currency, item.quote_currency}]
            if not scoped:
                return SelectedCurrencyReturn("unavailable", local, None, None, None, reason_code="FX_MISSING")
            transaction_timestamp = min(item.valid_at for item in scoped)
            for candidate in sorted({item.valid_at for item in eligible}):
                if candidate < transaction_timestamp:
                    continue
                candidate_result = derive_fx_cross(fx_store, base_currency, output_currency, as_of=candidate, decision_time=candidate, max_age_days=max_age_days)
                conflicted = candidate_result.status == "quarantined" or any("conflict" in item for item in candidate_result.discrepancies)
                if candidate_result.available or conflicted:
                    transaction_timestamp = candidate
                    break
        if pd.Timestamp(transaction_timestamp) > pd.Timestamp(valuation_timestamp):
            raise MarketAdjustmentError("valuation_at cannot precede transaction_at")
        start_result = derive_fx_cross(fx_store, base_currency, output_currency, as_of=transaction_timestamp, decision_time=transaction_timestamp, max_age_days=max_age_days)
        end_result = derive_fx_cross(fx_store, base_currency, output_currency, as_of=valuation_timestamp, decision_time=valuation_timestamp, max_age_days=max_age_days)
        failed = end_result if not end_result.available else start_result
        if not start_result.available or not end_result.available:
            conflicted = failed.status == "quarantined" or any("conflict" in item for item in failed.discrepancies)
            reason = "FX_CONFLICTED" if conflicted else "FX_STALE" if observations else "FX_MISSING"
            return SelectedCurrencyReturn("unavailable", local, None, None, None, transaction_timestamp, valuation_timestamp, reason_code=reason)
        start = float(start_result.rate or 0.0)
        end = float(end_result.rate or 0.0)
        fx_return = end / start - 1.0
        reference_rate = start_result.rate_label == "reference" or end_result.rate_label == "reference"
        executable_rate = start_result.executable and end_result.executable
        source_ids = tuple(dict.fromkeys((*start_result.source_ids, *end_result.source_ids)))
        source_checksums = tuple(dict.fromkeys((*start_result.source_checksums, *end_result.source_checksums)))
    fx = float(fx_return)
    if not math.isfinite(fx) or fx <= -1:
        raise MarketAdjustmentError("fx_return must be finite and greater than -1")
    output = (1.0 + local) * (1.0 + fx) - 1.0
    residual = output - (local + fx + local * fx)
    return SelectedCurrencyReturn(
        "available",
        local,
        fx,
        output,
        residual,
        transaction_timestamp,
        valuation_timestamp,
        start,
        end,
        None,
        reference_rate,
        executable_rate,
        False,
        source_ids,
        source_checksums,
        "reference" if reference_rate else "executable" if executable_rate else "indicative",
    )


def _action_from_value(value: Mapping[str, object]) -> CorporateAction:
    allowed = CorporateAction.__dataclass_fields__
    payload = {key: item for key, item in value.items() if key in allowed and key != "execution_allowed"}
    return CorporateAction(**cast(Any, payload))


def _coverage_from_value(value: Mapping[str, object]) -> CorporateActionCoverage:
    allowed = CorporateActionCoverage.__dataclass_fields__
    payload = {key: item for key, item in value.items() if key in allowed and key != "execution_allowed"}
    return CorporateActionCoverage(**cast(Any, payload))


def _fx_from_value(value: Mapping[str, object]) -> FXObservation:
    allowed = FXObservation.__dataclass_fields__
    payload = {key: item for key, item in value.items() if key in allowed and key != "execution_allowed"}
    payload["rate"] = Decimal(str(payload["rate"]))
    return FXObservation(**cast(Any, payload))


def evidence_checksum(values: Iterable[CorporateAction | CorporateActionCoverage | FXObservation]) -> str:
    payload = [item.as_dict() for item in values]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


__all__ = [
    "AdjustmentReconciliation",
    "AdjustmentResult",
    "CorporateAction",
    "CorporateActionCoverage",
    "CorporateActionCoverageStore",
    "CorporateActionStore",
    "CorporateActionType",
    "FXObservation",
    "FXObservationStore",
    "FXRateResult",
    "MarketAdjustmentError",
    "ProviderReconciliation",
    "SelectedCurrencyReturn",
    "apply_total_return_adjustments",
    "derive_fx_cross",
    "evidence_checksum",
    "reconcile_adjustments",
    "reconcile_provider_observations",
    "selected_currency_return",
]
