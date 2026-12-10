from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
from collections.abc import Collection, Mapping

from etf_cockpit.core.config import AppConfig


COST_MODEL_ID = "execution-cost-v1"

# Cost evidence classes (P4-06): configured assumptions, paper fills and imported
# broker fills are kept apart; only imported broker fills may calibrate spread
# and slippage.
EVIDENCE_CONFIGURED = "configured_assumption"
EVIDENCE_PAPER_FILL = "paper_fill"
EVIDENCE_BROKER_FILL = "imported_broker_fill"
EVIDENCE_UNCLASSIFIED = "unclassified_local_calibration"
_UNKNOWN_SPREAD_RANGE_FACTOR = 2.0


def _finite(value: object, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _non_negative(value: object, default: float = 0.0) -> float:
    return max(0.0, _finite(value, default))


def _valid_quote(value: object) -> float | None:
    """Return a finite non-negative observed input, else None (never a coerced zero)."""

    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0.0 else None


def _finite_order_value(value: object) -> float:
    """A supplied order value must be finite: NaN/inf never normalises to a zero-cost order.

    ``None`` keeps meaning "no order size" (the size-neutral view); anything else that is
    not a finite number is rejected instead of being priced as a free trade.
    """

    if value is None:
        return 0.0
    if isinstance(value, bool):
        raise ValueError("order_value_eur must be a finite number")
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError("order_value_eur must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError("order_value_eur must be a finite number")
    return number


def conservative_cost_tier(config: AppConfig) -> tuple[float, float]:
    """Most conservative documented (spread_bps, slippage_bps): the largest of the default and every per-ETF tier."""

    model = config.costs.cost_model
    spreads = [_non_negative(getattr(model, "default_spread_bps", 0.0))]
    slippages = [_non_negative(getattr(model, "default_slippage_bps", 0.0))]
    for entry in getattr(config.costs, "per_etf", {}).values():
        spreads.append(_non_negative(entry.get("spread_bps")))
        slippages.append(_non_negative(entry.get("slippage_bps")))
    return max(spreads), max(slippages)


def fixed_cost_eur(commission_eur: float, order_value_eur: float) -> float:
    """Return the fixed commission component for a non-executable estimate."""

    if abs(_finite(order_value_eur)) <= 0:
        return 0.0
    return _non_negative(commission_eur)


def spread_cost_bps(spread_bps: float, *, order_type: str = "market") -> float:
    """Return the conservative spread crossing assumption in basis points."""

    value = _non_negative(spread_bps)
    if order_type == "limit":
        return value * 0.5
    return value


def square_root_impact_bps(order_value_eur: float, adv_eur: float, coefficient_bps: float) -> float:
    """Estimate market impact with a monotonic square-root participation curve."""

    order = _non_negative(order_value_eur)
    adv = _non_negative(adv_eur)
    if order <= 0 or adv <= 0:
        return 0.0
    return _non_negative(coefficient_bps) * math.sqrt(order / adv)


def volatility_volume_impact_bps(order_value_eur: float, adv_eur: float, daily_volatility: float) -> float:
    """Estimate volatility/volume impact from daily volatility and participation."""

    order = _non_negative(order_value_eur)
    adv = _non_negative(adv_eur)
    volatility = _non_negative(daily_volatility)
    if order <= 0 or adv <= 0 or volatility <= 0:
        return 0.0
    return volatility * math.sqrt(order / adv) * 10_000.0 * 0.5


@dataclass(frozen=True)
class CostEstimate:
    """Immutable research estimate; realised fills are recorded separately."""

    estimate_id: str
    model_id: str
    instrument_id: str
    order_value_eur: float
    commission_eur: float
    spread_bps: float
    slippage_bps: float
    volatility_volume_impact_bps: float
    square_root_impact_bps: float
    market_impact_bps: float
    fx_bps: float
    gap_bps: float
    uncertainty_multiplier: float
    total_cost_bps: float
    total_cost_eur: float
    capacity_eur: float | None
    capacity_status: str
    data_quality: str
    estimate_kind: str = "research_estimate"
    execution_allowed: bool = False
    assumptions: tuple[str, ...] = ()
    side: str = "buy"
    evidence_class: str = "configured_assumption"
    spread_range_bps: tuple[float, float] = (0.0, 0.0)
    precise_alpha_claims_blocked: bool = True

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class PortfolioCostEstimate:
    """Aggregate immutable estimate used by rebalance and backtest consumers.

    ``capacity_eur`` is the sum of the single-order capacities. ``composition_capacity_eur`` is the
    largest total rebalance in the same proportions that no order exceeds (None when an order has no
    capacity or there is no order).
    """

    model_id: str
    total_order_value_eur: float
    total_cost_eur: float
    weighted_cost_bps: float
    capacity_eur: float | None
    estimates: tuple[CostEstimate, ...]
    execution_allowed: bool = False
    composition_capacity_eur: float | None = None
    capacity_unknown_instruments: tuple[str, ...] = ()
    capacity_exceeded_instruments: tuple[str, ...] = ()


_BROKER_FILL_AUTHORITIES = frozenset({"imported_broker_fills", "imported_broker_fill", "broker_fill"})


def _broker_provenance(calibration: Mapping[str, object] | None, name: str) -> bool:
    """A component is broker evidence only with a positive fill count and a broker source authority.

    Per-component ``<name>_sample_count`` / ``<name>_source_authority`` entries win over the shared ones,
    mirroring ``calibrate_completed_fills`` (``evidence_classes`` sample count + broker authority).
    """

    if not calibration:
        return False
    count = calibration.get(f"{name}_sample_count", calibration.get("sample_count"))
    authority = str(calibration.get(f"{name}_source_authority", calibration.get("source_authority")) or "").strip().lower()
    if isinstance(count, bool) or not isinstance(count, (int, float)) or not math.isfinite(count) or count <= 0:
        return False
    return authority in _BROKER_FILL_AUTHORITIES


def _calibration_value(calibration: Mapping[str, object] | None, name: str, fallback: float) -> tuple[float, bool]:
    """Return (value, calibrated); only a finite, non-negative entry calibrates."""

    if not calibration or name not in calibration:
        return fallback, False
    value = _valid_quote(calibration.get(name))
    if value is None:
        return fallback, False
    return value, True


def estimate_execution_cost(
    config: AppConfig,
    instrument_id: str,
    order_value_eur: float,
    *,
    adv_eur: float | None = None,
    daily_volatility: float | None = None,
    quoted_spread_bps: float | None = None,
    realised_slippage_bps: float | None = None,
    fx_bps: float | None = None,
    gap_bps: float | None = None,
    order_type: str = "market",
    session: str = "continuous",
    listing: str | None = None,
    stress_multiplier: float = 1.0,
    calibration: Mapping[str, object] | None = None,
    conservative_tier: bool = False,
) -> CostEstimate:
    """Build a deterministic, conservative local execution-cost estimate.

    Inputs may come from a local quote/fill import, but this function never
    fetches data, writes a fill or grants broker authority. Missing
    microstructure inputs widen the estimate and are explicitly labelled.
    """

    instrument = str(instrument_id or "").strip() or "unknown"
    # Buy and sell cost the same: the signed order is reduced to its magnitude.
    signed_order = _finite_order_value(order_value_eur)
    side = "sell" if signed_order < 0 else "buy"
    order_value = abs(signed_order)
    per_instrument = getattr(config.costs, "per_etf", {}).get(instrument, {})
    model = config.costs.cost_model
    model_id = str(getattr(model, "model_version", COST_MODEL_ID) or COST_MODEL_ID)
    # A negative, NaN or boolean multiplier is not a scenario: it is ignored (1.0) and labelled.
    stress_input = _valid_quote(stress_multiplier)
    stress = 1.0 if stress_input is None else stress_input
    if order_type not in {"market", "limit"}:
        order_type = "market"
    session_name = str(session or "continuous").strip().lower() or "continuous"
    session_multiplier = 1.25 if session_name in {"open", "close", "auction", "overnight"} else 1.0
    configured = config.universe.find(instrument)
    configured_listing = str(configured.exchange or "").strip() if configured is not None else ""
    listing_name = str(listing or configured_listing or "unknown").strip() or "unknown"

    spread_configured_for_instrument = _valid_quote(per_instrument.get("spread_bps")) is not None
    configured_spread = _non_negative(per_instrument.get("spread_bps"), _non_negative(getattr(model, "default_spread_bps", 0.0)))
    configured_slippage = _non_negative(per_instrument.get("slippage_bps"), _non_negative(getattr(model, "default_slippage_bps", 0.0)))
    # A missing, NaN or negative quote/realised input never overrides the
    # configured assumption (and is never coerced to a zero cost).
    quoted_spread = _valid_quote(quoted_spread_bps)
    realised_slippage = _valid_quote(realised_slippage_bps)
    calibration_class = str((calibration or {}).get("evidence_class") or "").strip().lower() if calibration else ""
    # Only verified imported broker fills may calibrate spread or slippage.
    # Paper fills, configured assumptions and unclassified calibrations are kept
    # apart: the conservative configured/quoted assumption stays in force.
    # The class label alone is a caller-supplied string: each component also needs fill-count and
    # broker source-authority provenance, otherwise the configured/quoted assumption stays in force.
    broker_labelled = calibration_class == EVIDENCE_BROKER_FILL
    spread, spread_calibrated = _calibration_value(
        calibration if broker_labelled and _broker_provenance(calibration, "spread") else None,
        "spread_bps",
        quoted_spread if quoted_spread is not None else configured_spread,
    )
    slippage, slippage_calibrated = _calibration_value(
        calibration if broker_labelled and _broker_provenance(calibration, "slippage") else None,
        "slippage_bps",
        realised_slippage if realised_slippage is not None else configured_slippage,
    )
    if conservative_tier:
        # No quote exists for this listing (for example an equity certificate without a manual quote):
        # price it at the most conservative documented tier and flag the estimate.
        tier_spread, tier_slippage = conservative_cost_tier(config)
        if not spread_calibrated:
            spread = max(spread, tier_spread)
        if not slippage_calibrated:
            slippage = max(slippage, tier_slippage)
    adv, adv_calibrated = _calibration_value(calibration, "adv_eur", _valid_quote(adv_eur) if _valid_quote(adv_eur) is not None else _non_negative(per_instrument.get("adv_eur", 0.0)))
    volatility, volatility_calibrated = _calibration_value(calibration, "daily_volatility", _valid_quote(daily_volatility) if _valid_quote(daily_volatility) is not None else _non_negative(per_instrument.get("daily_volatility", 0.0)))
    configured_fx = getattr(model, "fx_conversion_bps", 0.0)
    configured_gap = getattr(model, "gap_stress_bps", 0.0)
    fx_override, gap_override = _valid_quote(fx_bps), _valid_quote(gap_bps)
    fx = _non_negative(configured_fx) if fx_override is None else fx_override
    gap = _non_negative(configured_gap) if gap_override is None else gap_override
    commission = _non_negative(getattr(model, "default_commission_eur", 0.0))
    commission *= max(1.0, _finite(getattr(model, "commission_stress_multiplier", 1.0), 1.0))
    coefficient = _non_negative(per_instrument.get("impact_coefficient_bps", getattr(model, "impact_coefficient_bps", 25.0)))
    participation_limit = min(1.0, max(0.0, _finite(getattr(model, "max_participation_rate", 0.1), 0.1)))

    has_adv = adv > 0
    has_volatility = volatility > 0
    missing_microstructure = order_value > 0 and (not has_adv or not has_volatility)
    uncertainty = 1.0
    if missing_microstructure:
        uncertainty = max(1.0, _finite(getattr(model, "uncertainty_multiplier", 1.25), 1.25))
    participation = order_value / adv if has_adv else 0.10
    volatility_impact = volatility_volume_impact_bps(order_value, adv, volatility)
    square_root_impact = square_root_impact_bps(order_value, adv, coefficient)
    if missing_microstructure:
        # A missing ADV/volatility pair still receives a conservative impact
        # floor so a larger order cannot look cheaper merely because data is
        # absent.
        square_root_impact = max(square_root_impact, coefficient * (1.0 + math.sqrt(participation))) if order_value > 0 else 0.0
    market_impact = max(volatility_impact, square_root_impact)
    fixed_eur = fixed_cost_eur(commission, order_value)
    fixed_bps = fixed_eur / order_value * 10_000.0 if order_value > 0 else 0.0
    variable_bps = (
        spread_cost_bps(spread, order_type=order_type)
        + _non_negative(slippage)
        + fx
        + gap
        + market_impact
    ) * stress * uncertainty * session_multiplier
    total_bps = max(0.0, fixed_bps + variable_bps)
    total_eur = fixed_eur + order_value * variable_bps / 10_000.0
    capacity = adv * participation_limit if has_adv else None
    if capacity is None:
        capacity_status = "unavailable_missing_adv"
    elif order_value > capacity:
        capacity_status = "exceeds_configured_participation"
    else:
        capacity_status = "within_configured_participation"
    if conservative_tier:
        quality = "cost_estimated"
    elif missing_microstructure:
        quality = "degraded_missing_microstructure"
    elif spread_calibrated or slippage_calibrated or adv_calibrated or volatility_calibrated:
        quality = "calibrated_local_inputs"
    else:
        quality = "configured_assumptions"
    spread_known = spread_configured_for_instrument or quoted_spread is not None or spread_calibrated
    if spread_calibrated or slippage_calibrated:
        # Only imported broker fills reach here; a missing component stays a conservative assumption.
        evidence_class = EVIDENCE_BROKER_FILL
    elif calibration_class == EVIDENCE_PAPER_FILL:
        evidence_class = EVIDENCE_PAPER_FILL
    elif calibration_class and calibration_class != EVIDENCE_CONFIGURED:
        evidence_class = EVIDENCE_UNCLASSIFIED
    else:
        evidence_class = EVIDENCE_CONFIGURED
    effective_spread = spread_cost_bps(spread, order_type=order_type)
    # Unknown spread: report a conservative range; the point estimate is the low end.
    spread_range = (effective_spread, effective_spread if spread_known else effective_spread * _UNKNOWN_SPREAD_RANGE_FACTOR)
    assumptions = [
        f"order_type={order_type}",
        f"session={session_name}",
        f"listing={listing_name}",
        "research_estimate_only",
    ]
    if missing_microstructure:
        assumptions.append("missing_microstructure_widens_estimate")
    if calibration:
        assumptions.append("completed_local_calibration_inputs_only")
    if calibration and calibration_class != EVIDENCE_BROKER_FILL:
        assumptions.append("non_broker_calibration_not_applied_to_spread_or_slippage")
    elif calibration and not (spread_calibrated and slippage_calibrated):
        assumptions.append("partial_broker_calibration_remaining_component_assumed")
    if broker_labelled and calibration and not (_broker_provenance(calibration, "spread") and _broker_provenance(calibration, "slippage")):
        assumptions.append("broker_calibration_requires_sample_count_and_broker_source_authority")
    if not spread_known:
        assumptions.append("spread_unknown_conservative_range")
    if side == "sell":
        assumptions.append("side=sell")
    if conservative_tier:
        assumptions.append("cost_estimated_conservative_tier_no_quote")
    for label, supplied, valid in (
        ("quoted_spread", quoted_spread_bps, quoted_spread),
        ("realised_slippage", realised_slippage_bps, realised_slippage),
        ("fx", fx_bps, fx_override),
        ("gap", gap_bps, gap_override),
    ):
        if supplied is not None and valid is None:
            assumptions.append(f"invalid_{label}_ignored")
    if stress_input is None:
        assumptions.append("invalid_stress_multiplier_ignored")
    if stress < 1.0:
        assumptions.append("cost_relief_scenario_not_net_alpha_evidence")
    payload = {
        "model_id": model_id,
        "instrument_id": instrument,
        "order_value_eur": round(order_value, 8),
        "spread_bps": round(spread, 8),
        "slippage_bps": round(slippage, 8),
        "market_impact_bps": round(market_impact, 8),
        "fx_bps": round(fx, 8),
        "gap_bps": round(gap, 8),
        "order_type": order_type,
        "commission_eur": round(fixed_eur, 8),
        # Capacity inputs change capacity_eur/capacity_status, so they are part of the estimate identity.
        "adv_eur": round(adv, 8),
        "participation_limit": round(participation_limit, 8),
        "conservative_tier": bool(conservative_tier),
        "session": session_name,
        "listing": listing_name,
        "session_multiplier": round(session_multiplier, 8),
        "uncertainty_multiplier": round(uncertainty, 8),
        "stress_multiplier": round(stress, 8),
        "side": side,
        "evidence_class": evidence_class,
        "data_quality": quality,
        "spread_known": bool(spread_known),
    }
    estimate_id = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
    return CostEstimate(
        estimate_id=estimate_id,
        model_id=model_id,
        instrument_id=instrument,
        order_value_eur=round(order_value, 8),
        commission_eur=round(fixed_eur, 8),
        spread_bps=round(spread_cost_bps(spread, order_type=order_type), 8),
        slippage_bps=round(_non_negative(slippage), 8),
        volatility_volume_impact_bps=round(volatility_impact, 8),
        square_root_impact_bps=round(square_root_impact, 8),
        market_impact_bps=round(market_impact, 8),
        fx_bps=round(fx, 8),
        gap_bps=round(gap, 8),
        uncertainty_multiplier=round(uncertainty, 8),
        total_cost_bps=round(total_bps, 8),
        total_cost_eur=round(total_eur, 8),
        capacity_eur=None if capacity is None else round(capacity, 8),
        capacity_status=capacity_status,
        data_quality=quality,
        assumptions=tuple(assumptions),
        side=side,
        evidence_class=evidence_class,
        spread_range_bps=(round(spread_range[0], 8), round(spread_range[1], 8)),
        precise_alpha_claims_blocked=stress < 1.0 or not (spread_calibrated and slippage_calibrated and spread_known),
    )


def estimate_rebalance_cost(
    config: AppConfig,
    portfolio_value_eur: float,
    weight_changes: Mapping[str, float],
    *,
    stress_multiplier: float = 1.0,
    adv_eur_by_instrument: Mapping[str, float] | None = None,
    conservative_instruments: Collection[str] | None = None,
) -> PortfolioCostEstimate:
    """Estimate a portfolio rebalance using the same instrument model.

    ``conservative_instruments`` are listings without a usable quote: they are priced at the most
    conservative documented tier and flagged ``cost_estimated``.
    """

    portfolio_value = _non_negative(_finite_order_value(portfolio_value_eur))
    conservative = {str(item) for item in (conservative_instruments or ())}
    changes = {str(key): _finite_order_value(value) for key, value in weight_changes.items()}
    estimates = tuple(
        estimate_execution_cost(
            config,
            instrument_id,
            portfolio_value * weight_change,
            stress_multiplier=stress_multiplier,
            adv_eur=(adv_eur_by_instrument or {}).get(instrument_id),
            conservative_tier=instrument_id in conservative,
        )
        for instrument_id, weight_change in sorted(changes.items())
        if abs(weight_change) > 0
    )
    total_order_value = sum(item.order_value_eur for item in estimates)
    total_cost = sum(item.total_cost_eur for item in estimates)
    capacity_values = [item.capacity_eur for item in estimates if item.capacity_eur is not None]
    orders = [item for item in estimates if item.order_value_eur > 0]
    unknown = tuple(item.instrument_id for item in orders if item.capacity_eur is None)
    exceeded = tuple(item.instrument_id for item in orders if item.capacity_status == "exceeds_configured_participation")
    composition = (
        None
        if unknown or not orders
        else round(min(item.capacity_eur * total_order_value / item.order_value_eur for item in orders), 8)  # type: ignore[operator]
    )
    return PortfolioCostEstimate(
        model_id=estimates[0].model_id if estimates else str(getattr(config.costs.cost_model, "model_version", COST_MODEL_ID) or COST_MODEL_ID),
        total_order_value_eur=round(total_order_value, 8),
        total_cost_eur=round(total_cost, 8),
        weighted_cost_bps=round(total_cost / total_order_value * 10_000.0, 8) if total_order_value else 0.0,
        capacity_eur=round(sum(capacity_values), 8) if capacity_values else None,
        estimates=estimates,
        composition_capacity_eur=composition,
        capacity_unknown_instruments=unknown,
        capacity_exceeded_instruments=exceeded,
    )


def compare_realised_fill(estimate: CostEstimate, *, reference_price: float, fill_price: float, filled_value_eur: float | None = None, side: str = "buy") -> dict[str, object]:
    """Return TCA-style evidence without changing the prior estimate; positive impact is a cost."""

    if side not in {"buy", "sell"}:
        raise ValueError("side must be buy or sell")
    reference = _valid_quote(reference_price)
    fill = _valid_quote(fill_price)
    realised_bps = (
        None
        if reference is None or reference <= 0.0 or fill is None or fill <= 0.0
        else (fill - reference) / reference * 10_000.0 * (1.0 if side == "buy" else -1.0)
    )
    return {
        "estimate_id": estimate.estimate_id,
        "model_id": estimate.model_id,
        "estimated_cost_bps": estimate.total_cost_bps,
        "estimated_cost_eur": estimate.total_cost_eur,
        "realised_price_impact_bps": None if realised_bps is None else round(realised_bps, 8),
        "absolute_slippage_bps": None if realised_bps is None else round(abs(realised_bps), 8),
        "filled_value_eur": None if filled_value_eur is None else round(_non_negative(filled_value_eur), 8),
        "estimate_kind": estimate.estimate_kind,
        "execution_allowed": False,
    }


def estimated_cost_bps(config: AppConfig, etf_id: str, order_value_eur: float | None = None) -> float:
    """Return the cost used by score/net-return views and cost gates.

    Without an order size this is the size-neutral view and must not be used to
    gate a trade; pass ``order_value_eur`` for a size-aware figure (the fixed
    commission and the participation impact both depend on the order size).
    """

    return estimate_execution_cost(config, etf_id, 0.0 if order_value_eur is None else order_value_eur).total_cost_bps


def estimated_trade_cost_eur(config: AppConfig, etf_id: str, trade_value_eur: float) -> float:
    return estimate_execution_cost(config, etf_id, trade_value_eur).total_cost_eur


def cost_capacity_status(config: AppConfig, instrument_id: str, order_value_eur: float = 10_000.0) -> dict[str, object]:
    """Presentation-safe summary for the read-only Cost/Capacity panel."""

    estimate = estimate_execution_cost(config, instrument_id, order_value_eur)
    return {
        "instrument_id": estimate.instrument_id,
        "order_preview_eur": estimate.order_value_eur,
        "estimated_cost_bps": estimate.total_cost_bps,
        "estimated_cost_eur": estimate.total_cost_eur,
        "capacity_eur": estimate.capacity_eur,
        "capacity_status": estimate.capacity_status,
        "data_quality": estimate.data_quality,
        "model_id": estimate.model_id,
        "execution_allowed": False,
        "assumptions": estimate.assumptions,
    }


def average_daily_value_eur(
    volume_shares: object,
    close_price: object,
    *,
    currency: str = "EUR",
    fx_to_eur: float | None = None,
    window: int = 20,
) -> float | None:
    """Average traded value per session in EUR over the last ``window`` sessions.

    Callers pass history up to the decision date only (point-in-time).  A
    zero-volume session counts as zero traded value, so thin listings are not
    flattered; a missing volume/price is excluded and fewer than half the
    window observed gives None.  A non-EUR listing needs a positive finite
    ``fx_to_eur``; otherwise the ADV is unavailable (never an unconverted
    local-currency figure presented as EUR).
    """

    import numpy as np
    import pandas as pd

    if not isinstance(currency, str) or not currency.strip():
        return None
    if isinstance(window, bool) or not isinstance(window, (int, np.integer)) or int(window) < 1:
        return None
    rate = 1.0
    if currency.strip().upper() != "EUR":
        fx = _valid_quote(fx_to_eur)
        if fx is None or fx <= 0.0:
            return None
        rate = fx
    try:
        vol_series = pd.Series(volume_shares)
        px_series = pd.Series(close_price)
        if pd.api.types.is_bool_dtype(vol_series.dtype) or pd.api.types.is_bool_dtype(px_series.dtype):
            return None
        if vol_series.dtype == object:
            vol_series = vol_series.map(lambda v: float("nan") if isinstance(v, bool) else v)
        if px_series.dtype == object:
            px_series = px_series.map(lambda v: float("nan") if isinstance(v, bool) else v)
        volume = pd.to_numeric(vol_series, errors="coerce").astype(float)
        close = pd.to_numeric(px_series, errors="coerce").astype(float)
    except (TypeError, ValueError):
        return None
    size = int(window)
    vol_tail = volume.tail(size)
    px_tail = close.tail(size)
    valid_inputs = np.isfinite(vol_tail) & np.isfinite(px_tail) & (vol_tail >= 0.0) & (px_tail > 0.0)
    with np.errstate(over="ignore", invalid="ignore"):
        value = vol_tail * px_tail * rate
    if bool((valid_inputs & ~np.isfinite(value)).any()):
        return None
    observed = value.where(valid_inputs).dropna()
    if len(observed) * 2 < size or not len(observed):
        return None
    try:
        total = math.fsum(observed.to_numpy(dtype=float).tolist())
    except OverflowError:
        return None
    result = total / len(observed)
    return result if math.isfinite(result) else None


@dataclass(frozen=True)
class FillFeasibility:
    """Whether an order can be filled on one session under the participation cap."""

    status: str
    order_value_eur: float
    fillable_eur: float
    unfilled_eur: float
    days_to_fill: int | None
    reason: str
    execution_allowed: bool = False


def fill_feasibility(
    order_value_eur: float,
    *,
    day_volume_shares: float | None,
    price_eur: float | None,
    adv_eur: float | None,
    participation_rate: float,
    manual_quote_required: bool = False,
    manual_quote_eur: float | None = None,
) -> FillFeasibility:
    """Cap one session's fill at ``participation_rate`` of that day's traded value.

    A zero/missing-volume session gives no fill, a listing that needs a manual
    quote (thin Norwegian equity certificates) gives no fill without one, and an
    order above the cap is a partial fill whose remainder needs further sessions
    (``days_to_fill``, from the ADV).  No midpoint fill is ever invented.
    """

    order = abs(_finite_order_value(order_value_eur))
    valid_rate = _valid_quote(participation_rate)
    rate = min(1.0, valid_rate) if valid_rate is not None else 0.0

    def result(status: str, fillable: float, days: int | None, reason: str) -> FillFeasibility:
        fillable = max(0.0, min(order, fillable))
        return FillFeasibility(status, round(order, 8), round(fillable, 8), round(order - fillable, 8), days, reason)

    if order <= 0.0:
        return result("no_order", 0.0, 0, "no order value")
    manual_quote = _valid_quote(manual_quote_eur)
    if manual_quote_required and manual_quote in (None, 0.0):
        return result("manual_quote_required", 0.0, None, "thin listing needs a manual quote; no midpoint fill is assumed")
    volume = _valid_quote(day_volume_shares)
    price = _valid_quote(price_eur)
    if price is None and manual_quote_required:
        price = manual_quote
    if volume is None or volume <= 0.0 or price is None or price <= 0.0:
        return result("no_fill_zero_volume", 0.0, None, "no traded volume on the execution session")
    if rate <= 0.0:
        return result("no_fill_zero_participation", 0.0, None, "participation cap is zero")
    day_capacity = volume * price * rate
    if not math.isfinite(day_capacity) or day_capacity <= 0.0:
        return result("no_fill_invalid_capacity", 0.0, None, "session capacity is not finite")
    if order <= day_capacity:
        return result("full_fill", order, 1, "within the participation cap")
    remainder = order - day_capacity
    adv = _valid_quote(adv_eur)
    future_per_day = adv * rate if adv is not None and adv > 0.0 else day_capacity
    if not math.isfinite(future_per_day) or future_per_day <= 0.0:
        days: int | None = None
    else:
        ratio = remainder / future_per_day
        days = (1 + int(math.ceil(ratio))) if math.isfinite(ratio) else None
    return result("partial_fill", day_capacity, days, "order exceeds the participation cap; remainder unfilled")


__all__ = [
    "COST_MODEL_ID",
    "EVIDENCE_BROKER_FILL",
    "EVIDENCE_CONFIGURED",
    "EVIDENCE_PAPER_FILL",
    "EVIDENCE_UNCLASSIFIED",
    "FillFeasibility",
    "average_daily_value_eur",
    "conservative_cost_tier",
    "fill_feasibility",
    "CostEstimate",
    "PortfolioCostEstimate",
    "compare_realised_fill",
    "cost_capacity_status",
    "estimate_execution_cost",
    "estimate_rebalance_cost",
    "estimated_cost_bps",
    "estimated_trade_cost_eur",
    "fixed_cost_eur",
    "spread_cost_bps",
    "square_root_impact_bps",
    "volatility_volume_impact_bps",
]
