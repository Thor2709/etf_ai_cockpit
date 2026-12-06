from __future__ import annotations

import pandas as pd

from etf_cockpit.core.config import AppConfig
from etf_cockpit.core.types import DataQualityReport
from etf_cockpit.core.values import finite_non_bool_float_or_none as _finite_float
from etf_cockpit.portfolio.risk import projected_weight_allowed

# Data-quality warnings that describe the owner's portfolio (targets, holdings), not an instrument's research evidence.
# Holdings blocks (holdings_weight_above_100, stale_holdings) are not listed: they still block.
PORTFOLIO_ONLY_ISSUE_CODES = frozenset({
    "target_total_invalid", "target_policy_violation", "current_concentration_violation",
    "stale_holdings_warning", "holding_weight_value_mismatch",
})

# Informational price notices (validation.py) that stay visible but do not fail the signal gate: an 8-robust-sigma day
# anywhere in the 312-session lookback and a zero-volume session are data context, not a missing or contradicted signal.
NON_MATERIAL_SIGNAL_WARNINGS = frozenset({"return_outlier", "zero_volume"})


def evaluate_risk_gates(
    config: AppConfig,
    row: pd.Series,
    data_report: DataQualityReport,
    *,
    candidate_action: str,
    projected_weight: float | None,
    cash_weight: float | None,
    model_disagreement: float = 0.0,
) -> tuple[list[str], list[str]]:
    etf_id = str(row["etf_id"])
    blocked: list[str] = []
    warnings: list[str] = []

    if any(
        issue.severity == "block" and issue.etf_id == "ALL"
        for issue in data_report.issues
    ):
        blocked.append("portfolio_validation_block")

    for issue in data_report.issues:
        if issue.code in PORTFOLIO_ONLY_ISSUE_CODES and issue.severity != "block":
            continue  # portfolio context: routed to the portfolio_fit gate; a block is never dropped
        if issue.etf_id in {etf_id, "ALL"}:
            if issue.severity == "block":
                blocked.append(issue.code)
            elif issue.severity == "warning":
                warnings.append(issue.code)

    if candidate_action in {"buy", "add"}:
        trend_200 = _finite_float(row.get("trend_200"))
        if trend_200 is None:
            blocked.append("trend_evidence_unavailable")
        elif trend_200 <= 0:
            blocked.append("below_sma_200")

    if candidate_action in {"buy", "add"}:
        drawdown = _finite_float(row.get("drawdown_60d_max"))
        if drawdown is None:
            blocked.append("expected_drawdown_unavailable")
        elif drawdown > 0.0 or drawdown < -1.0:
            blocked.append("expected_drawdown_invalid")
        elif drawdown < -config.risks.portfolio_limits.max_expected_drawdown_60d:
            blocked.append("expected_drawdown_gate")

    if candidate_action in {"buy", "add", "trim", "sell"}:
        expected_edge = _finite_float(row.get("expected_edge_60d"))
        cost_bps = _finite_float(row.get("cost_bps"))
        if expected_edge is None or cost_bps is None or cost_bps < 0:
            blocked.append("edge_inputs_unavailable")
        elif (expected_edge if candidate_action in {"buy", "add"} else abs(expected_edge)) < config.risks.portfolio_limits.min_edge_to_cost_ratio * cost_bps / 10_000:
            blocked.append("edge_below_cost_threshold")

    if candidate_action in {"buy", "add"}:
        current_weight = _finite_float(row.get("current_weight"))
        projected_weight_val = _finite_float(projected_weight)
        cash_weight_val = _finite_float(cash_weight)
        if current_weight is None or projected_weight_val is None or cash_weight_val is None:
            blocked.append("portfolio_inputs_unavailable")
        elif not (0.0 <= current_weight <= 1.0) or not (0.0 <= cash_weight_val <= 1.0):
            blocked.append("portfolio_inputs_invalid")
        else:
            ok, reason = projected_weight_allowed(config, etf_id, projected_weight_val)
            if not ok and reason:
                blocked.append(reason)
            projected_cash = cash_weight_val - max(0.0, projected_weight_val - current_weight)
            if projected_cash < config.risks.portfolio_limits.cash_min_weight:
                blocked.append("cash_minimum_breached")

    disagreement = _finite_float(model_disagreement)
    if disagreement is None or disagreement < 0.0:
        blocked.append("model_disagreement_invalid")
    elif disagreement > 0.80:
        blocked.append("model_disagreement")

    return sorted(set(blocked)), sorted(set(warnings))
