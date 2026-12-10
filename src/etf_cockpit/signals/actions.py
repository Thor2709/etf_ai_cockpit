from __future__ import annotations

import math
from numbers import Real
from typing import Mapping

from etf_cockpit.core.config import AppConfig
from etf_cockpit.governance.migrations import LegacyAction
from etf_cockpit.core.research_states import (
    InternalSignalIntent,
    ResearchState,
    internal_intent_for_legacy_action,
    research_state_for_legacy_action,
)


_MANUAL_REVIEW_CODES = {
    "portfolio_validation_block",
    "target_total_invalid",
    "empty_prices",
    "missing_columns",
    "missing_adjusted_close",
    "missing_currency",
    "stale_data",
    "invalid_ohlc",
    "model_disagreement",
}


def _number(value: object, low: float = -math.inf, high: float = math.inf) -> float | None:
    """A finite real in [low, high], else None. Booleans (also NumPy) and strings are not numbers."""
    if isinstance(value, bool) or not isinstance(value, Real):  # np.bool_ is not a Real
        return None
    try:
        number = float(value)
    except OverflowError:  # an int or Fraction beyond the float range
        return None
    return number if math.isfinite(number) and low <= number <= high else None


def _scalars(confidence: object, current_weight: object, drift: object, hard_band: object, trend_200: object) -> tuple[float, ...] | None:
    # Long-only, no leverage: the weight is in [0, 1] and so is the implied target weight (weight - drift).
    values = (_number(confidence, 0.0, 1.0), _number(current_weight, 0.0, 1.0), _number(drift, -1.0, 1.0), _number(hard_band, 0.0), _number(trend_200))
    if any(value is None for value in values) or not -1e-9 <= values[1] - values[2] <= 1.0 + 1e-9:
        return None
    return values


def preliminary_action(
    config: AppConfig,
    *,
    total_score: float | None = None,
    score_distribution: Mapping[str, float | None] | None = None,
    confidence: float,
    current_weight: float,
    drift: float,
    hard_band: float,
    trend_200: float,
) -> LegacyAction:
    scalars = _scalars(confidence, current_weight, drift, hard_band, trend_200)
    if scalars is None:
        return "hold"  # malformed portfolio or confidence evidence has no signal intent
    confidence, current_weight, drift, hard_band, trend_200 = scalars
    if score_distribution is not None:
        return _distribution_action(
            config,
            score_distribution=score_distribution,
            confidence=confidence,
            current_weight=current_weight,
            drift=drift,
            hard_band=hard_band,
            trend_200=trend_200,
        )
    total_score = _number(total_score, -1.0, 1.0)
    if total_score is None:
        return "hold"
    limits = config.risks.signal_limits
    # Exit before the drift trim: a position that meets the exit rule is sold, also when it is overweight (H-11).
    if total_score <= limits.sell_threshold and confidence >= 0.65 and current_weight > 0 and trend_200 <= 0:
        return "sell"
    if drift > hard_band and total_score <= 0.35 and confidence >= limits.min_confidence_for_trim:
        return "trim"
    if drift < -hard_band and total_score >= 0.20 and confidence >= limits.min_confidence_for_buy:
        return "buy" if current_weight <= 0 else "add"
    if total_score <= limits.trim_threshold and confidence >= limits.min_confidence_for_trim and current_weight > 0:
        return "trim"
    if total_score >= limits.add_threshold and confidence >= limits.min_confidence_for_buy:
        return "buy" if current_weight <= 0 else "add"
    if limits.no_trade_lower < total_score < limits.no_trade_upper:
        return "no_trade" if abs(drift) <= hard_band else "hold"
    return "hold"


def _distribution_action(
    config: AppConfig,
    *,
    score_distribution: Mapping[str, float | None],
    confidence: float,
    current_weight: float,
    drift: float,
    hard_band: float,
    trend_200: float,
) -> LegacyAction:
    """Map separated score distributions to a compatibility intent.

    Order and review policy consume attractiveness, expected return,
    risk/implementation and evidence coverage together. No legacy composite is
    used for this path.
    """

    # Every score is normalised to [0, 1] (CanonicalScore.decision_distribution); out of domain is malformed.
    attractiveness = _number(score_distribution.get("attractiveness"), 0.0, 1.0)
    risk = _number(score_distribution.get("risk_implementation"), 0.0, 1.0)
    evidence = _number(score_distribution.get("evidence_confidence"), 0.0, 1.0)
    coverage = _number(score_distribution.get("coverage"), 0.0, 1.0)
    # Forecast-domain rank weight is zero until an explicit promotion. A
    # missing disabled forecast must not veto deterministic evidence (D12).
    weight = _number(score_distribution.get("forecast_weight", 0.0), 0.0)
    if None in (attractiveness, risk, evidence, coverage, weight):
        return "hold"
    expected_return = None if weight == 0 else _number(score_distribution.get("expected_return"), 0.0, 1.0)
    if weight > 0 and expected_return is None:
        return "hold"
    if float(coverage) < 0.5 or float(evidence) < 0.5:
        return "hold"

    limits = config.risks.signal_limits
    return_weak = expected_return is not None and float(expected_return) < 0.45
    return_strong = expected_return is None or float(expected_return) >= 0.55
    return_sell = expected_return is None or float(expected_return) <= 0.40
    # Exit before the drift trim (H-11).
    if (
        float(attractiveness) <= 0.35
        and return_sell
        and float(risk) <= 0.40
        and confidence >= 0.65
        and current_weight > 0
        and trend_200 <= 0
    ):
        return "sell"
    if drift > hard_band and (float(attractiveness) < 0.45 or return_weak or float(risk) < 0.40):
        if confidence >= limits.min_confidence_for_trim:
            return "trim"
    if drift < -hard_band and float(attractiveness) >= 0.55 and return_strong and float(risk) >= 0.45:
        if confidence >= limits.min_confidence_for_buy:
            return "buy" if current_weight <= 0 else "add"
    if current_weight > 0 and (float(attractiveness) < 0.45 or return_weak or float(risk) < 0.40):
        if confidence >= limits.min_confidence_for_trim:
            return "trim"
    if float(attractiveness) >= 0.60 and return_strong and float(risk) >= 0.50:
        if confidence >= limits.min_confidence_for_buy:
            return "buy" if current_weight <= 0 else "add"
    attractiveness_raw = 2.0 * float(attractiveness) - 1.0
    if limits.no_trade_lower < attractiveness_raw < limits.no_trade_upper and abs(drift) <= hard_band:
        return "no_trade"
    return "hold"


def apply_gate_result(candidate: LegacyAction, blocked_by: list[str]) -> LegacyAction:
    if any(code in _MANUAL_REVIEW_CODES for code in blocked_by):
        return "manual_review"
    if "model_disagreement" in blocked_by:
        return "manual_review"
    if blocked_by and candidate in {"buy", "add", "trim", "sell"}:
        return "no_trade"
    return candidate


def advisory_action(action: LegacyAction) -> LegacyAction:
    if action in {"buy", "add"}:
        return "add_candidate"
    if action in {"trim", "sell"}:
        return "trim_candidate"
    return action


def preliminary_intent(
    config: AppConfig,
    *,
    total_score: float,
    confidence: float,
    current_weight: float,
    drift: float,
    hard_band: float,
    trend_200: float,
) -> InternalSignalIntent:
    """Return analytical intent; legacy text stays at the compatibility seam."""

    return internal_intent_for_legacy_action(
        preliminary_action(
            config,
            total_score=total_score,
            confidence=confidence,
            current_weight=current_weight,
            drift=drift,
            hard_band=hard_band,
            trend_200=trend_200,
        )
    )


def apply_gate_intent(candidate: InternalSignalIntent, blocked_by: list[str]) -> InternalSignalIntent:
    """Apply compatibility gate outcomes without returning public action text."""

    if any(code in _MANUAL_REVIEW_CODES for code in blocked_by):
        return InternalSignalIntent.NONE
    if blocked_by and candidate in {InternalSignalIntent.INCREASE, InternalSignalIntent.DECREASE, InternalSignalIntent.EXIT}:
        return InternalSignalIntent.NONE
    return candidate


def internal_signal_intent(action: object) -> InternalSignalIntent:
    """Compatibility adapter from v1 action text to analytical intent."""

    return internal_intent_for_legacy_action(action)


def public_research_state(action: object) -> ResearchState:
    """Compatibility adapter that fails closed on unknown action text."""

    return research_state_for_legacy_action(action)


__all__ = [
    "advisory_action",
    "apply_gate_intent",
    "apply_gate_result",
    "internal_signal_intent",
    "preliminary_intent",
    "preliminary_action",
    "public_research_state",
]
