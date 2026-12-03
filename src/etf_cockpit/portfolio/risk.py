from __future__ import annotations


from etf_cockpit.core.config import AppConfig
from etf_cockpit.core.types import DataQualityIssue
from etf_cockpit.core.values import finite_non_bool_float_or_none


def target_policy_issues(config: AppConfig) -> list[DataQualityIssue]:
    issues: list[DataQualityIssue] = []
    universe = config.universe.by_id()
    limit = finite_non_bool_float_or_none(config.risks.portfolio_limits.max_single_etf_weight)
    for etf_id, target in config.targets.positions.items():
        etf = universe.get(etf_id)
        etf_limit = finite_non_bool_float_or_none(etf.max_weight) if etf else 1.0
        target_weight = finite_non_bool_float_or_none(target.target_weight)
        if target_weight is None or target_weight < 0.0 or target_weight > 1.0:
            issues.append(
                DataQualityIssue(
                    etf_id=etf_id,
                    severity="warning",
                    code="target_policy_violation",
                    message=f"{etf_id} target_weight is invalid; expected a finite weight in [0%, 100%].",
                )
            )
            continue
        if limit is None or etf_limit is None or limit < 0.0 or etf_limit < 0.0:
            issues.append(
                DataQualityIssue(
                    etf_id=etf_id,
                    severity="warning",
                    code="target_policy_violation",
                    message=f"{etf_id} concentration cap is invalid.",
                )
            )
            continue
        effective_limit = min(limit, etf_limit)
        if target_weight > effective_limit:
            issues.append(
                DataQualityIssue(
                    etf_id=etf_id,
                    severity="warning",
                    code="target_policy_violation",
                    message=(
                        f"{etf_id} target_weight {target_weight:.0%} exceeds "
                        f"max_single_etf_weight {effective_limit:.0%}. Shown as portfolio context; it no longer blocks instrument analysis."
                    ),
                )
            )
    target_total = sum(position.target_weight for position in config.targets.positions.values()) + config.targets.cash_target_weight
    if abs(target_total - 1.0) > 0.005:
        issues.append(
            DataQualityIssue(
                etf_id="ALL",
                # Portfolio context like target_policy_violation: it must not block every instrument's analysis.
                severity="warning",
                code="target_total_invalid",
                message=f"Target weights plus cash equal {target_total:.2%}; expected approximately 100%. Shown as portfolio context.",
            )
        )
    return issues


def projected_weight_allowed(config: AppConfig, etf_id: str, projected_weight: float) -> tuple[bool, str | None]:
    weight = finite_non_bool_float_or_none(projected_weight)
    if weight is None:
        return False, "projected_weight_invalid"
    if weight < 0.0 or weight > 1.0:
        return False, "projected_weight_out_of_bounds"
    etf = config.universe.by_id().get(etf_id)
    cap = finite_non_bool_float_or_none(config.risks.portfolio_limits.max_single_etf_weight)
    etf_cap = finite_non_bool_float_or_none(etf.max_weight) if etf else 1.0
    if cap is None or etf_cap is None or not (0.0 <= cap <= 1.0) or not (0.0 <= etf_cap <= 1.0):
        return False, "concentration_cap_invalid"
    limit = min(cap, etf_cap)
    if weight > limit:
        return False, f"projected_weight_above_cap:{limit:.1%}"
    return True, None
