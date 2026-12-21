from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from math import isfinite, isnan
from collections.abc import Iterable, Mapping

import pandas as pd

from etf_cockpit.core.config import AppConfig
from etf_cockpit.core.logging import append_jsonl
from etf_cockpit.core.paths import ROOT
from etf_cockpit.core.scheduler import current_run_id
from etf_cockpit.core.types import DataQualityReport, SignalResult
from etf_cockpit.core.values import finite_float_or_none as _finite_float
from etf_cockpit.data.classification import classification_score_state, classification_store_scope
from etf_cockpit.governance.gate_policy import resolve_authority
from etf_cockpit.portfolio.allocation import allocation_frame
from etf_cockpit.portfolio.costs import estimate_execution_cost, estimated_cost_bps
from etf_cockpit.portfolio.holdings import portfolio_value
from etf_cockpit.portfolio.rebalancing import proposed_new_weight, suggested_trade_value
from etf_cockpit.signals.actions import advisory_action, apply_gate_result, preliminary_action
from etf_cockpit.signals.canonical_scoring import _is_sparebank_ec_asset_type, canonical_score_from_signal_row, policy_snapshot
from etf_cockpit.signals.explanations import explain_signal
from etf_cockpit.signals.gates import NON_MATERIAL_SIGNAL_WARNINGS, PORTFOLIO_ONLY_ISSUE_CODES, evaluate_risk_gates
from etf_cockpit.signals.scoring import component_scores, row_components
from etf_cockpit.core.research_states import GateResult, research_state_for_legacy_action
from etf_cockpit.models.uncertainty import (
    decompose_forecast_uncertainty,
    generate_scenarios,
    uncertainty_gate_reasons,
    unavailable_decomposition,
)
from etf_cockpit.models.calibration import calibrate_forecast_distribution
from etf_cockpit.models.ensemble import BASELINE_SOURCE_HEURISTIC

BASELINE_MODEL_VERSION = "momentum_shrunk_v1"
EDGE_SOURCE_FORECAST = "forecast_q50_return"
EDGE_SOURCE_HEURISTIC = "heuristic_extrapolated_momentum"
# Dataset kinds and freshness that count as verified price evidence for the evidence gate.
_EVIDENCE_SOURCE_TYPES = frozenset({"prices"})
_EVIDENCE_FRESH_STATUSES = frozenset({"ok"})
# Per-instrument data-quality codes meaning no verified, current price exists for that instrument.
_EVIDENCE_BREAKING_CODES = frozenset(
    {"stale_data", "stale_data_warning", "no_prices_at_as_of", "empty_prices", "missing_adjusted_close", "invalid_price_values"}
)


def price_freshness_by_instrument(report: DataQualityReport | None, instrument_ids: Iterable[str]) -> dict[str, str]:
    """"stale" for a stale_data issue, "warning" for stale_data_warning, else "ok"; "unknown" without an issue list."""
    issues = getattr(report, "issues", None)
    report_available = isinstance(issues, (list, tuple))
    flagged: dict[str, str] = {}
    for issue in issues if report_available else ():
        if issue.etf_id == "ALL":
            continue
        if issue.code == "stale_data":
            flagged[issue.etf_id] = "stale"
        elif issue.code == "stale_data_warning" and flagged.get(issue.etf_id) != "stale":
            flagged[issue.etf_id] = "warning"
    default = "ok" if report_available else "unknown"
    return {str(instrument_id): flagged.get(str(instrument_id), default) for instrument_id in instrument_ids}


@policy_snapshot()  # one read of each score policy per signal run (SP-4)
def generate_signals(
    config: AppConfig,
    latest_features: pd.DataFrame,
    holdings: pd.DataFrame,
    data_report: DataQualityReport,
    *,
    as_of_date: date | None = None,
    run_id: str | None = None,
    decision_timestamp: datetime | pd.Timestamp | None = None,
    publish: bool = True,
    preserve_snapshot_narrative_warning: bool = False,
    toto_available: bool = False,
    timesfm_available: bool = False,
    forecast_scores: dict[str, dict[str, float]] | None = None,
    forecast_distributions: dict[str, dict[str, object]] | None = None,
    structure_confidence_caps: dict[str, float] | None = None,
    historical_forecasts: pd.DataFrame | None = None,
    calibration_prices: pd.DataFrame | None = None,
    decision_time: object = None,
) -> list[SignalResult]:
    run_id = run_id or current_run_id("signals")
    signal_date = as_of_date or data_report.as_of_date
    # Equity certificates (Sparebank ECs) are scored only by the native Sparebank scorecard. Generic scoring
    # raises for them, and their rows must not enter the cross-sectional components of the other instruments.
    generic_features = _without_native_sparebank_rows(config, latest_features)
    if len(generic_features) != len(latest_features):
        latest_features = generic_features
        if latest_features.empty:
            return []
    if "price_freshness" not in latest_features.columns and "etf_id" in latest_features.columns:
        # The report is the one source of price freshness on every path (live and backtest); no constant is written.
        latest_features = latest_features.assign(
            price_freshness=latest_features["etf_id"].astype(str).map(
                price_freshness_by_instrument(data_report, latest_features["etf_id"].astype(str).unique())
            )
        )
    allocation = allocation_frame(config, holdings)
    scored = component_scores(
        latest_features,
        allocation,
        config,
        toto_available=toto_available,
        timesfm_available=timesfm_available,
        forecast_scores=forecast_scores,
    )
    scored = _without_native_sparebank_rows(config, scored)  # same rule at the scored boundary
    scored = scored.merge(allocation[["etf_id", "drift", "role", "name"]], on="etf_id", how="left")
    scored["cost_bps"] = scored["etf_id"].map(lambda etf_id: estimated_cost_bps(config, str(etf_id)))
    # A missing optional forecast distribution must not suppress the
    # deterministic baseline signal path.  The fallback is an action-policy
    # input only; the published return-distribution fields remain N/A.
    fallback_edge = _technical_expected_edge(scored)
    # The fallback re-uses momentum and relative strength, so it is labelled a heuristic (extrapolated momentum) and
    # is never presented as, or weighted like, a forecast expected edge.
    if forecast_distributions is None:
        scored["expected_edge_60d"] = fallback_edge
        scored["expected_edge_source"] = EDGE_SOURCE_HEURISTIC
    else:
        scored["expected_edge_60d"] = scored["etf_id"].map(
            lambda etf_id: _primary_horizon_distribution_value(forecast_distributions.get(str(etf_id)), "q50_return")
        )
        scored["expected_edge_60d"] = pd.to_numeric(scored["expected_edge_60d"], errors="coerce")
        scored["expected_edge_source"] = scored["expected_edge_60d"].notna().map(
            {True: EDGE_SOURCE_FORECAST, False: EDGE_SOURCE_HEURISTIC}
        )
        scored["expected_edge_60d"] = scored["expected_edge_60d"].fillna(fallback_edge)

    total_value = portfolio_value(holdings)
    holding_weights = pd.to_numeric(holdings["current_weight"], errors="coerce")
    cash_weight = (
        max(0.0, 1.0 - float(holding_weights.sum()))
        if holding_weights.map(lambda value: _finite_float(value) is not None).all()
        else None
    )
    # Cash is one shared pool: every candidate that finalises a weight increase reserves it for the proposals
    # evaluated after it (highest score first), so several buys cannot each assume the full cash.
    cash_available = cash_weight
    signals: list[SignalResult] = []
    # The canonical score of every row comes first: the cash reservation order follows the final score, not the row score.
    prepared = []
    for _, row in scored.iterrows():
        structure_cap = _structure_cap_for_row(structure_confidence_caps, str(row["etf_id"]))
        identity = config.universe.find(str(row["etf_id"]))
        if identity is not None and identity.instrument_type in {"stock", "equity_certificate"}:
            structure_cap = None  # These are the explicit non-fund types in structure_cap_scope.
        structure_provenance = (
            getattr(structure_confidence_caps, "provenance", {}).get(str(row["etf_id"]))
            if isinstance(getattr(structure_confidence_caps, "provenance", {}), Mapping)
            else None
        )
        canonical_score = canonical_score_from_signal_row(
            row,
            config,
            signal_date,
            toto_available=toto_available,
            timesfm_available=timesfm_available,
            structure_confidence_cap=structure_cap,
            structure_provenance=structure_provenance,
        )
        canonical_total_score = canonical_score.legacy_composite_raw
        total_score = _finite_float(canonical_total_score if canonical_total_score is not None else row.get("total_score"))
        prepared.append((row, structure_cap, structure_provenance, canonical_score, total_score))
    # Descending final score, a missing score last, stable.
    prepared.sort(key=lambda item: (item[4] is None, -item[4] if item[4] is not None else 0.0))
    with classification_store_scope(ROOT):  # one classification store open for all rows, not one per row
        classification_states = [classification_score_state(ROOT, str(item[0]["etf_id"])) for item in prepared]
    for (row, structure_cap, structure_provenance, canonical_score, total_score), classification_state in zip(
        prepared, classification_states
    ):
        current_weight = _finite_float(row.get("current_weight"))
        target_weight = _finite_float(row.get("target_weight"))
        hard_band = _finite_float(row.get("hard_band"))
        drift = _finite_float(row.get("drift"))
        trend_200 = _finite_float(row.get("trend_200"))
        raw_distribution = (
            forecast_distributions.get(str(row["etf_id"]))
            if forecast_distributions is not None
            else None
        )
        distribution = dict(raw_distribution) if isinstance(raw_distribution, Mapping) else None
        if forecast_distributions is not None:
            distribution = calibrate_forecast_distribution(
                historical_forecasts if historical_forecasts is not None else pd.DataFrame(),
                calibration_prices if calibration_prices is not None else pd.DataFrame(),
                distribution,
                instrument_id=str(row["etf_id"]),
                decision_time=decision_time,
                settings=config.models.calibration,
            )
        calibration = (
            distribution.get("conformal_calibration")
            if isinstance(distribution, Mapping)
            else None
        )
        base_confidence = _finite_float(row.get("confidence"))
        if forecast_distributions is not None:
            uncertainty = decompose_forecast_uncertainty(
                distribution,
                config.models.forecast_uncertainty,
                base_confidence=base_confidence,
            )
            scenario_record = generate_scenarios(distribution, config.models.forecast_uncertainty)
            if distribution is not None:
                distribution["uncertainty_decomposition"] = uncertainty
        else:
            uncertainty = unavailable_decomposition(
                "No return distribution was requested; the deterministic baseline path is active."
            )
            scenario_record = {"status": "unavailable", "reason": "No return distribution was requested."}
        adjusted_confidence = uncertainty.get("adjusted_confidence")
        action_confidence = (
            float(adjusted_confidence)
            if isinstance(adjusted_confidence, (int, float)) and isfinite(float(adjusted_confidence))
            else base_confidence
        )
        poor_calibration = isinstance(calibration, Mapping) and calibration.get("poor_calibration") is True
        if poor_calibration and action_confidence is not None:
            # Poor interval calibration must reduce decision authority, not only warn.
            action_confidence *= config.models.forecast_uncertainty.confidence_haircut
        # An omitted cap is unavailable evidence, not a measured zero cap.
        # Apply a supplied cap once, to both action policy and published confidence.
        if structure_cap is not None and action_confidence is not None:
            action_confidence *= structure_cap
        # Weight, target, band and drift exist only for target positions. Their absence is portfolio context (the
        # portfolio_fit gate); it keeps the action at hold but is not missing research input.
        research_inputs_available = all(value is not None for value in (total_score, trend_200, action_confidence))
        portfolio_inputs_available = all(value is not None for value in (current_weight, target_weight, hard_band, drift))
        action_inputs_available = research_inputs_available and portfolio_inputs_available
        candidate = preliminary_action(
            config,
            total_score=total_score,
            score_distribution=canonical_score.decision_distribution,
            confidence=action_confidence,
            current_weight=current_weight,
            drift=drift,
            hard_band=hard_band,
            trend_200=trend_200,
        ) if action_inputs_available else "hold"
        forecast_vol = _finite_float(row.get("ewma_vol_ann"))
        projected_weight = proposed_new_weight(
            current_weight,
            target_weight,
            candidate,
            config.risks.portfolio_limits.max_trade_fraction_of_portfolio,
            forecast_vol=forecast_vol if forecast_vol is not None and forecast_vol > 0 else None,
        ) if action_inputs_available else None
        blocked_by, warnings = evaluate_risk_gates(
            config,
            row,
            data_report,
            candidate_action=candidate,
            projected_weight=projected_weight,
            cash_weight=cash_available,
            model_disagreement=0.0,
        )
        if not research_inputs_available:
            blocked_by = sorted(set([*blocked_by, "signal_inputs_unavailable"]))
        if forecast_distributions is not None:
            uncertainty_reasons = uncertainty_gate_reasons(
                uncertainty,
                config.models.forecast_uncertainty,
                effective_confidence=action_confidence,
            )
            blocked_by = sorted(set([*blocked_by, *uncertainty_reasons]))
        calibration_reason = None
        if poor_calibration:
            calibration_reason = str(calibration.get("reason") or "Forecast calibration is outside its tolerance.")
            warnings = sorted(set([*warnings, "forecast_calibration_poor"]))
        elif isinstance(calibration, Mapping) and calibration.get("status") == "inconclusive":
            warnings = sorted(set([*warnings, "forecast_calibration_inconclusive"]))
        preliminary_trade_value = suggested_trade_value(total_value, current_weight, projected_weight) if current_weight is not None else None
        if candidate in {"buy", "add", "trim", "sell"} and preliminary_trade_value is not None:
            if abs(preliminary_trade_value) < config.risks.portfolio_limits.min_trade_value_eur:
                blocked_by = sorted(set([*blocked_by, "minimum_trade_size"]))
        final_internal_action = apply_gate_result(candidate, blocked_by)
        if final_internal_action != candidate:
            projected_weight = None
        if projected_weight is not None and final_internal_action in {"buy", "add"}:
            cash_available = max(0.0, cash_available - max(0.0, projected_weight - current_weight))
        trade_value = suggested_trade_value(total_value, current_weight, projected_weight) if current_weight is not None else None
        final_action = advisory_action(final_internal_action)
        if final_action == "no_trade" and not blocked_by:
            if drift is not None and hard_band is not None and abs(drift) <= hard_band:
                blocked_by = ["inside_deadband"]
            else:
                blocked_by = ["no_trade_conservative"]
        # The snapshot's legacy NaN-narrative warning contributes to evidence
        # quality. Preserve its raw NaN provenance before component cleaning;
        # safer wording must not silently increase decision authority. Missing
        # (None) and infinity were not NaN narratives and gain no new warning.
        # Owner decision 2026-11-20: only core score keys count. An absent optional model (Toto, TimesFM) is NaN by
        # design (disabled-safe), and drift is NaN for every non-target instrument (portfolio context), so neither is
        # an evidence-quality defect.
        narrative_keys = (
            "total_score", "confidence", "score_momentum", "score_trend", "score_risk", "score_baseline_ml",
            *(("score_toto",) if toto_available else ()),
            *(("score_timesfm",) if timesfm_available else ()),
        )
        if preserve_snapshot_narrative_warning and any(_is_nan_narrative_value(row.get(key)) for key in narrative_keys):
            warnings = list(dict.fromkeys([*warnings, "nonfinite_score_narrative_suppressed"]))
        explanation_row = row.copy()
        explanation_row["total_score"] = total_score
        # The explanation states the same rounded confidence that is published below.
        explanation_row["confidence"] = round(action_confidence, 4) if action_confidence is not None else None
        reason_short, reason_long = explain_signal(explanation_row, final_action, blocked_by)
        if calibration_reason is not None:
            reason_short = f"{reason_short}; forecast calibration reduced authority"
            reason_long = (
                f"{reason_long} {calibration_reason} The forecast return band was widened by the conformal adjustment, "
                "and the signal authority is reduced pending review."
            )
        status = "blocked" if blocked_by else ("warning" if warnings else "ok")
        try:
            expected_edge = float(row.get("expected_edge_60d"))
        except (TypeError, ValueError):
            expected_edge = None
        if expected_edge is not None and not isfinite(expected_edge):
            expected_edge = None
        cost_estimate = estimate_execution_cost(config, str(row["etf_id"]), abs(float(trade_value or 0.0)))
        if trade_value is not None and abs(float(trade_value)) > 0:
            estimated_cost = cost_estimate.total_cost_bps
        else:
            try:
                estimated_cost = float(row.get("cost_bps"))
            except (TypeError, ValueError):
                estimated_cost = None
            if estimated_cost is not None and not isfinite(estimated_cost):
                estimated_cost = None
        expected_edge_bps = expected_edge * 10_000 if expected_edge is not None else None
        edge_to_cost_ratio = _edge_to_cost(expected_edge_bps, estimated_cost) if expected_edge_bps is not None and estimated_cost is not None else None
        drift_percent = drift
        drift_eur = drift_percent * total_value if drift_percent is not None else None
        cost_stress = _cost_stress_metrics(
            config,
            etf_id=str(row["etf_id"]),
            expected_edge_bps=expected_edge_bps,
            base_cost_bps=estimated_cost,
            trade_value_eur=trade_value,
        )
        distribution_status = _distribution_value(distribution, "status")
        distribution_reason = _distribution_value(distribution, "reason")
        signal = SignalResult(
            run_id=run_id,
            signal_date=signal_date,
            etf_id=str(row["etf_id"]),
            action=final_action,
            confidence=round(action_confidence, 4) if action_confidence is not None else float("nan"),
            total_score=round(total_score, 4) if total_score is not None else float("nan"),
            components=row_components(row),
            blocked_by=blocked_by,
            warnings=warnings,
            reason_short=reason_short,
            reason_long=reason_long,
            horizon_primary="1-3 months",
            supporting_metrics={
                "raw_signal_score": _finite_float(row.get("total_score")),
                "canonical_attractiveness_10": canonical_score.attractiveness_10,
                "canonical_expected_return_10": canonical_score.expected_return_10,
                "canonical_risk_implementation_10": canonical_score.risk_implementation_10,
                "canonical_evidence_confidence_10": canonical_score.evidence_confidence_10,
                "structure_confidence_cap": structure_cap,
                "structure_projection_version": (structure_provenance or {}).get("structure_projection_version", "unavailable"),
                "structure_provenance_hash": (structure_provenance or {}).get("structure_provenance_hash", "unavailable"),
                "structure_evidence_status": (structure_provenance or {}).get("status", "not_supplied"),
                "structure_evidence_reason_code": (structure_provenance or {}).get("reason_code"),
                "structure_evidence_reason": (structure_provenance or {}).get("reason"),
                "canonical_coverage": canonical_score.coverage,
                "score_unavailable_reason_codes": str(row.get("score_unavailable_reason_codes") or ""),
                "formula_version": canonical_score.formula_version,
                "formula_checksum": canonical_score.formula_checksum,
                "source_vintage_hash": canonical_score.source_vintage_hash,
                "classification_status": str(classification_state["status"]),
                "classification_version_id": str(classification_state["version_id"]),
                "classification_invalidation_hash": str(classification_state["invalidation_token"]),
                "short_term_alert_score": _finite_float(row.get("momentum_20d")),
                "medium_term_signal_score": _medium_term_score(row),
                "rebalance_signal": _finite_float(row.get("score_rebalance")),
                "risk_signal": _finite_float(row.get("score_risk")),
                "toto_score": _finite_float(row.get("score_toto")),
                "timesfm_score": _finite_float(row.get("score_timesfm")),
                "baseline_score": _finite_float(row.get("score_baseline_ml")),
                "momentum_60d": _finite_float(row.get("momentum_60d")),
                "momentum_120d": _finite_float(row.get("momentum_120d")),
                "trend_200": trend_200,
                "vol_60d_ann": _finite_float(row.get("vol_60d_ann")),
                "drawdown_current": _finite_float(row.get("drawdown_current")),
                "current_weight": current_weight,
                "target_weight": target_weight,
                "drift_eur": drift_eur,
                "drift_percent": drift_percent,
                "expected_edge_bps": expected_edge_bps,
                "expected_edge_source": str(row.get("expected_edge_source") or EDGE_SOURCE_HEURISTIC),
                "baseline_score_source": str(row.get("score_baseline_source") or BASELINE_SOURCE_HEURISTIC),  # fail closed: an unlabelled baseline is the price heuristic
                "gross_expected_return": _distribution_value(distribution, "q50_return"),
                "q10_expected_return": _distribution_value(distribution, "q10_return"),
                "q50_expected_return": _distribution_value(distribution, "q50_return"),
                "q90_expected_return": _distribution_value(distribution, "q90_return"),
                "expected_return_horizon_days": _distribution_value(distribution, "horizon_days"),
                "expected_return_distribution_status": distribution_status or ("legacy_compatibility" if forecast_distributions is None else "unavailable"),
                "expected_return_distribution_reason": distribution_reason or ("Legacy diagnostic path without a loaded return distribution." if forecast_distributions is None else "No valid forecast return distribution is available."),
                "return_uncertainty_decomposition": uncertainty,
                "forecast_calibration": calibration,
                "scenario_status": scenario_record.get("status"),
                "scenario_seed": scenario_record.get("scenario_seed"),
                "scenario_inputs": scenario_record.get("scenario_inputs"),
                "estimated_cost_bps": estimated_cost,
                "cost_model_id": cost_estimate.model_id,
                "cost_data_quality": cost_estimate.data_quality,
                "capacity_eur": cost_estimate.capacity_eur,
                "edge_to_cost_ratio": edge_to_cost_ratio,
                **cost_stress,
                "min_edge_to_cost_ratio": config.risks.portfolio_limits.min_edge_to_cost_ratio,
                "trade_value_eur": trade_value,
                "min_trade_value_eur": config.risks.portfolio_limits.min_trade_value_eur,
                "blocked_by": "|".join(blocked_by),
                "final_action": final_action,
                "reason_full": reason_long,
                "cost_bps": estimated_cost,
            },
            suggested_trade_value_eur=round(trade_value, 2) if trade_value is not None else None,
            suggested_new_weight=round(projected_weight, 4) if projected_weight is not None else None,
            status=status,
            model_versions_used={
                "baseline": BASELINE_MODEL_VERSION,
                "timesfm": "unavailable" if not timesfm_available else "timesfm_2_5_optional",
                "toto": "unavailable" if not toto_available else "toto_2_0_optional",
            },
            timestamp=_signal_timestamp(decision_timestamp),
            canonical_score=canonical_score,
        )
        signals.append(_attach_authority(signal, data_report, portfolio_inputs_available=portfolio_inputs_available))

    if publish:
        append_jsonl(
            "signal_log.jsonl",
            "signals_generated",
            {"signals": [_signal_to_json(signal) for signal in signals]},
            run_id=run_id,
        )
    return signals


def _is_nan_narrative_value(value: object) -> bool:
    try:
        return isnan(float(value))
    except (TypeError, ValueError):
        return False


def _signal_timestamp(decision_timestamp: datetime | pd.Timestamp | None) -> datetime:
    if decision_timestamp is None:
        return datetime.now(timezone.utc)
    timestamp = pd.Timestamp(decision_timestamp)
    if pd.isna(timestamp):
        raise ValueError("decision_timestamp must be a valid timestamp")
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        timestamp = timestamp.tz_localize(timezone.utc)
    else:
        timestamp = timestamp.tz_convert(timezone.utc)
    return timestamp.to_pydatetime()


def _signal_to_json(signal: SignalResult) -> dict[str, object]:
    # Operational signal traces use the v2 authority seam.  The legacy
    # ``action``/``final_action`` values remain available on the in-memory
    # object for compatibility callers but are not published here.
    data = signal.to_v2_dict()
    data.update(
        {
            "run_id": signal.run_id,
            "signal_date": signal.signal_date.isoformat(),
            "etf_id": signal.etf_id,
            "confidence": _finite_float(signal.confidence),
            "total_score": signal.total_score if isfinite(signal.total_score) else None,
            "blocked_by": signal.blocked_by,
            "warnings": signal.warnings,
            "reason_short": signal.reason_short,
            "reason_long": signal.reason_long,
            "timestamp": signal.timestamp.isoformat() if signal.timestamp else None,
        }
    )
    return data


def _attach_authority(
    signal: SignalResult, data_report: DataQualityReport, *, portfolio_inputs_available: bool
) -> SignalResult:
    """Resolve and attach the typed gate decision before release serialisation.

    Signal generation does not have a portfolio-review snapshot, so that
    dimension remains explicitly not applicable. Missing evidence is recorded
    as a failed gate rather than being treated as a pass.
    """

    etf_issues = [issue for issue in data_report.issues if issue.etf_id in {signal.etf_id, "ALL"}]
    blocked_codes = set(signal.blocked_by)
    warning_codes = set(signal.warnings) - NON_MATERIAL_SIGNAL_WARNINGS
    has_dataset_evidence = _has_verified_price_evidence(signal, data_report, etf_issues)
    has_valid_model = _model_validity(signal)
    cost_failure_codes = blocked_codes & {"edge_below_cost_threshold", "edge_inputs_unavailable"}
    portfolio_failure_codes = {
        code for code in blocked_codes
        if code in {
            "portfolio_validation_block", "cash_minimum_breached", "portfolio_inputs_unavailable",
            "portfolio_inputs_invalid", "projected_weight_invalid", "projected_weight_out_of_bounds",
            "concentration_cap_invalid", "minimum_trade_size",
        }
        or code.startswith("projected_weight_above_cap:")
    } | {issue.code for issue in etf_issues if issue.code in PORTFOLIO_ONLY_ISSUE_CODES}
    if not portfolio_inputs_available:
        portfolio_failure_codes.add("portfolio_inputs_unavailable")
    # Every active block must have an authority gate. Cost-only failures are
    # warnings under policy; deadband/conservative holds are not risk failures.
    # Unknown block codes conservatively fail risk instead of silently passing.
    risk_failure_codes = blocked_codes - cost_failure_codes - {"inside_deadband", "no_trade_conservative"}
    valuation_passed, valuation_reason = _valuation_gate(signal)
    cost_messages = {
        "edge_below_cost_threshold": "Edge is below configured cost threshold",
        "edge_inputs_unavailable": "Edge/cost inputs are unavailable",
    }
    cost_message = (
        "Edge clears configured cost threshold"
        if not cost_failure_codes
        else "; ".join(f"{cost_messages[code]} ({code})" for code in sorted(cost_failure_codes))
    )
    gates = [
        GateResult(
            gate_id="identity",
            passed=bool(signal.etf_id.strip()),
            message="ETF identity is present" if signal.etf_id.strip() else "ETF identity is missing",
        ),
        GateResult(
            gate_id="data_quality",
            passed=not any(issue.severity == "block" for issue in etf_issues),
            message="No blocking data-quality issue" if not any(issue.severity == "block" for issue in etf_issues) else "Blocking data-quality issue",
        ),
        GateResult(
            gate_id="evidence",
            passed=has_dataset_evidence,
            message=(
                "Fresh dated price evidence is available"
                if has_dataset_evidence
                else "Fresh dated price evidence with checksum and provider is unavailable"
            ),
        ),
        GateResult(
            gate_id="model_validity",
            passed=has_valid_model,
            message=(
                "Validated baseline model version and canonical score fingerprint are present"
                if has_valid_model
                else "Validated baseline model version or canonical score fingerprint is missing"
            ),
        ),
        GateResult(
            gate_id="risk",
            passed=not risk_failure_codes,
            message="No blocking risk gate" if not risk_failure_codes else "Risk gate blocked: " + ", ".join(sorted(risk_failure_codes)),
        ),
        GateResult(
            gate_id="valuation",
            passed=valuation_passed,
            message=valuation_reason,
        ),
        GateResult(
            gate_id="signal",
            passed=not warning_codes,
            message="No material signal warnings" if not warning_codes else "Material signal warnings: " + ", ".join(sorted(warning_codes)),
        ),
        GateResult(
            gate_id="portfolio_fit",
            passed=not portfolio_failure_codes,
            message="Portfolio constraints are available" if not portfolio_failure_codes else "Portfolio constraints blocked: " + ", ".join(sorted(portfolio_failure_codes)),
        ),
        GateResult(
            gate_id="cost",
            passed=not cost_failure_codes,
            message=cost_message,
        ),
    ]
    decision = resolve_authority(research_state_for_legacy_action(signal.action), gates, None)
    return replace(signal, authority_decision=decision)


def _without_native_sparebank_rows(config: AppConfig, features: pd.DataFrame) -> pd.DataFrame:
    """Drop configured or self-declared Sparebank EC rows; they take the native Sparebank path, never generic scoring."""

    if features.empty or "etf_id" not in features.columns:
        return features
    by_id = config.universe.by_id()
    declared = [name for name in ("asset_type", "instrument_type", "instrument_subtype", "capital_class") if name in features.columns]

    def native(row: pd.Series) -> bool:
        identity = by_id.get(str(row["etf_id"]))
        return _is_sparebank_ec_asset_type(getattr(identity, "instrument_type", None)) or any(
            _is_sparebank_ec_asset_type(row[name]) for name in declared
        )

    mask = features.apply(native, axis=1)
    return features.loc[~mask].copy() if bool(mask.any()) else features


def _valuation_gate(signal: SignalResult) -> tuple[bool, str]:
    score = signal.canonical_score
    if str(getattr(score, "asset_type", "")).upper() == "ETF":
        return True, "Valuation is not applicable to ETFs"
    for component in getattr(score, "components", ()):
        if (
            component.get("key") == "stock_value"
            and component.get("score_eligible") is True
            and str(component.get("status", "")).casefold() == "ok"
            and str(component.get("freshness_status", "")).casefold() in {"ok", "fresh"}
            and _finite_float(component.get("raw_metric")) is not None
        ):
            return True, "Fresh stock_value evidence is available"
    return False, "Fresh stock_value evidence is unavailable"


def _has_verified_price_evidence(
    signal: SignalResult,
    data_report: DataQualityReport,
    etf_issues: list,
) -> bool:
    """True only for fresh, dated, checksummed price evidence that does not post-date the signal."""

    if any(issue.code in _EVIDENCE_BREAKING_CODES for issue in etf_issues):
        return False
    for metadata in data_report.dataset_metadata:
        if str(metadata.source_type).strip().lower() not in _EVIDENCE_SOURCE_TYPES:
            continue
        if metadata.staleness_status not in _EVIDENCE_FRESH_STATUSES:
            continue
        if not (str(metadata.checksum or "").strip() and str(metadata.provider_or_manual_source or "").strip()):
            continue
        if metadata.as_of_date is None or metadata.as_of_date > signal.signal_date:
            continue
        return True
    return False


def _model_validity(signal: SignalResult) -> bool:
    """The model in use must be the validated baseline version with a canonical score fingerprint."""

    canonical = signal.canonical_score
    return (
        isfinite(float(signal.total_score))
        and signal.model_versions_used.get("baseline") == BASELINE_MODEL_VERSION
        and canonical is not None
        and bool(str(getattr(canonical, "formula_version", "") or "").strip())
        and bool(str(getattr(canonical, "formula_checksum", "") or "").strip())
    )


def _cost_stress_metrics(
    config: AppConfig,
    *,
    etf_id: str,
    expected_edge_bps: float | None,
    base_cost_bps: float | None,
    trade_value_eur: float | None,
) -> dict[str, object]:
    if trade_value_eur is not None and abs(trade_value_eur) > 0:
        low_cost = estimate_execution_cost(config, etf_id, abs(trade_value_eur), stress_multiplier=0.75).total_cost_bps
        base_cost = estimate_execution_cost(config, etf_id, abs(trade_value_eur)).total_cost_bps
        high_cost = estimate_execution_cost(config, etf_id, abs(trade_value_eur), stress_multiplier=1.75).total_cost_bps
    elif base_cost_bps is None or not isfinite(base_cost_bps) or base_cost_bps < 0:
        return {
            "cost_low_bps": None,
            "cost_base_bps": None,
            "cost_high_bps": None,
            "edge_to_cost_low": None,
            "edge_to_cost_base": None,
            "edge_to_cost_high": None,
            "cost_stress_warning": "insufficient_edge_or_cost",
            "cost_stress_assumptions": f"Configured transaction cost evidence is unavailable for {etf_id}.",
        }
    else:
        low_cost = max(0.0, base_cost_bps * 0.75)
        base_cost = max(0.0, base_cost_bps)
        high_cost = max(0.0, base_cost_bps * 1.75)
    min_ratio = config.risks.portfolio_limits.min_edge_to_cost_ratio
    low_ratio = _edge_to_cost(expected_edge_bps, low_cost) if expected_edge_bps is not None else None
    base_ratio = _edge_to_cost(expected_edge_bps, base_cost) if expected_edge_bps is not None else None
    high_ratio = _edge_to_cost(expected_edge_bps, high_cost) if expected_edge_bps is not None else None
    if high_ratio is not None and high_ratio >= min_ratio:
        warning = "edge_survives_high_cost_stress"
    elif base_ratio is not None and base_ratio >= min_ratio:
        warning = "edge_fails_high_cost_stress"
    elif base_ratio is not None:
        warning = "edge_fails_base_cost"
    else:
        warning = "insufficient_edge_or_cost"
    return {
        "cost_low_bps": round(low_cost, 4),
        "cost_base_bps": round(base_cost, 4),
        "cost_high_bps": round(high_cost, 4),
        "edge_to_cost_low": None if low_ratio is None else round(low_ratio, 4),
        "edge_to_cost_base": None if base_ratio is None else round(base_ratio, 4),
        "edge_to_cost_high": None if high_ratio is None else round(high_ratio, 4),
        "cost_stress_warning": warning,
        "cost_stress_assumptions": (
            f"Low/base/high scenarios use 0.75x/1.00x/1.75x configured spread+slippage+FX for {etf_id}; "
            "commission is converted to bps only when a trade value exists."
        ),
    }


def _edge_to_cost(expected_edge_bps: float, cost_bps: float) -> float | None:
    if not isfinite(expected_edge_bps) or not isfinite(cost_bps) or cost_bps <= 0:
        return None
    return expected_edge_bps / cost_bps


def _technical_expected_edge(scored: pd.DataFrame) -> pd.Series:
    """Keep the deterministic action baseline separate from return estimates."""

    inputs = scored[["momentum_60d", "momentum_120d", "relative_strength_60d"]].apply(
        pd.to_numeric, errors="coerce"
    ).replace([float("inf"), float("-inf")], float("nan"))
    return (
        0.50 * inputs["momentum_60d"]
        + 0.25 * inputs["momentum_120d"]
        + 0.25 * inputs["relative_strength_60d"]
    ).clip(-0.30, 0.30)


def _distribution_value(distribution: dict[str, object] | None, key: str) -> object | None:
    if not isinstance(distribution, dict):
        return None
    value = distribution.get(key)
    if isinstance(value, (int, float)):
        return float(value) if isfinite(float(value)) else None
    return value if isinstance(value, str) else None


def _primary_horizon_distribution_value(distribution: dict[str, object] | None, key: str) -> object | None:
    if _distribution_value(distribution, "horizon_days") != 60:
        return None
    return _distribution_value(distribution, key)


def _medium_term_score(row: pd.Series) -> float | None:
    values = [_finite_float(row.get(key)) for key in ("momentum_60d", "momentum_120d")]
    return None if any(value is None for value in values) else sum(values) / 2


def _structure_cap_for_row(caps: dict[str, float] | None, etf_id: str) -> float | None:
    """Keep withheld/invalid caps unavailable; preserve a supplied numeric zero."""

    if not isinstance(caps, dict):
        return None
    value = _finite_float(caps.get(etf_id))
    return min(1.0, max(0.0, value)) if value is not None else None
