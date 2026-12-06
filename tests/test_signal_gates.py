from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from etf_cockpit.core.config import load_config
from etf_cockpit.core.types import DataQualityReport
from etf_cockpit.portfolio.risk import projected_weight_allowed
from etf_cockpit.signals.actions import preliminary_action
from etf_cockpit.signals.gates import evaluate_risk_gates
from etf_cockpit.signals.signal_pipeline import _cost_stress_metrics, _technical_expected_edge


def test_action_threshold_mapping_add_and_trim() -> None:
    config = load_config()
    add_action = preliminary_action(config, total_score=0.62, confidence=0.70, current_weight=0.10, drift=-0.02, hard_band=0.05, trend_200=1)
    trim_action = preliminary_action(config, total_score=-0.42, confidence=0.70, current_weight=0.10, drift=0.01, hard_band=0.05, trend_200=1)
    assert add_action == "add"
    assert trim_action == "trim"


def test_distribution_action_does_not_use_legacy_composite() -> None:
    config = load_config()
    assert preliminary_action(
        config,
        total_score=0.95,
        score_distribution={
            "attractiveness": 0.35,
            "expected_return": 0.35,
            "risk_implementation": 0.35,
            "evidence_confidence": 0.8,
            "coverage": 1.0,
        },
        confidence=0.80,
        current_weight=0.10,
        drift=0.0,
        hard_band=0.05,
        trend_200=1.0,
    ) == "trim"


def test_risk_gate_blocks_low_edge_after_costs() -> None:
    config = load_config()
    row = pd.Series(
        {
            "etf_id": "WORLD_CORE",
            "trend_200": 1.0,
            "drawdown_60d_max": -0.03,
            "expected_edge_60d": 0.0001,
            "cost_bps": 13.0,
            "current_weight": 0.10,
        }
    )
    blocked, _ = evaluate_risk_gates(
        config,
        row,
        DataQualityReport(as_of_date=pd.Timestamp("2026-06-26").date(), issues=[]),
        candidate_action="add",
        projected_weight=0.12,
        cash_weight=0.10,
    )
    assert "edge_below_cost_threshold" in blocked


def test_cost_stress_metrics_include_low_base_high_scenarios() -> None:
    config = load_config()

    metrics = _cost_stress_metrics(
        config,
        etf_id="WORLD_CORE",
        expected_edge_bps=50.0,
        base_cost_bps=7.0,
        trade_value_eur=500.0,
    )

    assert metrics["cost_low_bps"] < metrics["cost_base_bps"] < metrics["cost_high_bps"]
    assert metrics["edge_to_cost_low"] > metrics["edge_to_cost_base"] > metrics["edge_to_cost_high"]
    assert metrics["cost_stress_warning"] in {
        "edge_survives_high_cost_stress",
        "edge_fails_high_cost_stress",
        "edge_fails_base_cost",
        "insufficient_edge_or_cost",
    }
    assert "configured spread+slippage+FX" in metrics["cost_stress_assumptions"]


def test_missing_forecast_distribution_keeps_deterministic_baseline_edge_input() -> None:
    scored = pd.DataFrame(
        {
            "momentum_60d": [0.10, None],
            "momentum_120d": [0.20, 0.10],
            "relative_strength_60d": [0.30, 0.20],
        }
    )

    fallback = _technical_expected_edge(scored)

    assert fallback.iloc[0] == 0.175
    assert pd.isna(fallback.iloc[1])


@pytest.mark.parametrize("bad_weight", [-0.1, float("nan"), float("-inf"), float("inf"), True, False, 1.5])
def test_f08_projected_weight_allowed_fails_closed_on_invalid_weights(bad_weight: object) -> None:
    config = load_config()
    etf_id = config.universe.etfs[0].id
    ok, reason = projected_weight_allowed(config, etf_id, bad_weight)  # type: ignore[arg-type]
    assert ok is False
    assert reason is not None


def test_f09_signal_gates_reject_nan_disagreement_bool_edge_and_positive_drawdown() -> None:
    config = load_config()
    report = DataQualityReport(as_of_date=date(2026, 6, 26), issues=[])
    base = {
        "etf_id": "WORLD_CORE",
        "trend_200": 1.0,
        "drawdown_60d_max": -0.05,
        "expected_edge_60d": 0.05,
        "cost_bps": 10.0,
        "current_weight": 0.05,
    }

    # NaN / -inf / negative / bool model disagreement must fail closed.
    for bad_dis in (float("nan"), float("-inf"), -0.1, True):
        blocked, _ = evaluate_risk_gates(
            config, pd.Series(base), report, candidate_action="buy", projected_weight=0.10, cash_weight=0.20,
            model_disagreement=bad_dis,  # type: ignore[arg-type]
        )
        assert any("model_disagreement" in code for code in blocked), f"escaped for {bad_dis!r}: {blocked}"

    # Boolean expected_edge must not coerce True -> 1.0.
    blocked_bool, _ = evaluate_risk_gates(
        config, pd.Series({**base, "expected_edge_60d": True}), report,
        candidate_action="buy", projected_weight=0.10, cash_weight=0.20,
    )
    assert "edge_inputs_unavailable" in blocked_bool

    # Positive drawdown violates signed drawdown domain [-1, 0].
    blocked_dd, _ = evaluate_risk_gates(
        config, pd.Series({**base, "drawdown_60d_max": 0.10}), report,
        candidate_action="buy", projected_weight=0.10, cash_weight=0.20,
    )
    assert any("drawdown" in code for code in blocked_dd)
