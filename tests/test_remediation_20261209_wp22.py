"""WP22 remediation tests: T-K07a (signal path) and T-K07b (quality momentum inputs). Ids K07-n of the spec."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_cockpit.application import signal_service
from etf_cockpit.core.config import load_config
from etf_cockpit.core.types import DataQualityIssue, DataQualityReport
from etf_cockpit.models.ensemble import BASELINE_SOURCE_FORECAST
from etf_cockpit.signals import signal_pipeline as pipeline
from etf_cockpit.signals.actions import preliminary_action
from etf_cockpit.signals.canonical_scoring import canonical_score_from_signal_row

SIGNAL_DATE = date(2026, 3, 2)


def _report(issues: list[DataQualityIssue] | None = None) -> DataQualityReport:
    return DataQualityReport(as_of_date=SIGNAL_DATE, issues=issues or [])


def _row(etf_id: str, **changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "etf_id": etf_id, "total_score": 0.5, "confidence": 0.8,
        "current_weight": 0.0, "target_weight": 0.2, "hard_band": 0.05,
        "momentum_20d": 0.1, "momentum_60d": 0.1, "momentum_120d": 0.1,
        "relative_strength_60d": 0.1, "trend_200": 1.0,
        "drawdown_60d_max": -0.05, "ewma_vol_ann": 0.1,
        "score_momentum": 0.8, "score_trend": 0.8, "score_risk": 0.8,
        "score_relative_strength": 0.8, "score_etf_exposure": 0.5,
        "score_baseline_ml": 0.5, "score_baseline_source": BASELINE_SOURCE_FORECAST,
        "cost_penalty": 0.0,
    }
    row.update(changes)
    return row


def _generate(monkeypatch, rows: list[dict[str, object]], report: DataQualityReport, *, canonical=None, frame=None):
    ids = [str(row["etf_id"]) for row in rows]
    seen: list[pd.DataFrame] = []

    def scored(latest, *_args, **_kwargs):
        seen.append(latest.copy())
        frame = pd.DataFrame(rows)
        if "price_freshness" in latest.columns:  # the real component_scores keeps the columns of the feature frame
            frame["price_freshness"] = frame["etf_id"].map(latest.set_index("etf_id")["price_freshness"])
        return frame

    monkeypatch.setattr(pipeline, "component_scores", scored)
    monkeypatch.setattr(pipeline, "allocation_frame", lambda *a: pd.DataFrame(
        [{"etf_id": etf_id, "drift": -0.2, "role": "core", "name": etf_id} for etf_id in ids]
    ))
    if canonical is not None:
        monkeypatch.setattr(pipeline, "canonical_score_from_signal_row", canonical)
    monkeypatch.setattr(pipeline, "portfolio_value", lambda *a: 100_000.0)
    monkeypatch.setattr(pipeline, "estimated_cost_bps", lambda *a: 20.0)
    monkeypatch.setattr(pipeline, "estimate_execution_cost", lambda *a, **k: SimpleNamespace(
        total_cost_bps=20.0, model_id="test", data_quality="test", capacity_eur=100_000.0,
    ))
    monkeypatch.setattr(pipeline, "row_components", lambda *a: None)
    monkeypatch.setattr(pipeline, "explain_signal", lambda *a: ("Review", "Detail"))
    monkeypatch.setattr(pipeline, "classification_score_state", lambda *a: {
        "status": "current", "version_id": "test", "invalidation_token": "test",
    })
    latest = frame if frame is not None else pd.DataFrame({"etf_id": ids})
    signals = pipeline.generate_signals(
        load_config(), latest,
        pd.DataFrame([{"etf_id": etf_id, "current_weight": 0.0} for etf_id in ids]), report,
        as_of_date=SIGNAL_DATE, run_id="wp22", publish=False,
    )
    return signals, seen


def _component(signal, key: str) -> dict[str, object]:
    return next(component for component in signal.canonical_score.components if component["key"] == key)


def test_k07_1_report_without_stale_issues_gives_ok_freshness_on_every_path(monkeypatch) -> None:
    signals, _ = _generate(monkeypatch, [_row("VWCE")], _report())
    signal = signals[0]
    for key in ("momentum", "trend", "risk"):
        component = _component(signal, key)
        assert component["freshness_status"] == "ok", key
        assert component["score_eligible"] is True, key
    assert signal.canonical_score.coverage > 0
    assert signal.canonical_score.legacy_composite_raw is not None


def test_k07_2_freshness_comes_from_the_report_per_instrument(monkeypatch) -> None:
    report = _report([DataQualityIssue("AAA", "block", "stale_data", "old prices", SIGNAL_DATE)])
    signals, _ = _generate(monkeypatch, [_row("AAA"), _row("BBB")], report)
    by_id = {signal.etf_id: signal for signal in signals}
    assert _component(by_id["AAA"], "momentum")["freshness_status"] == "stale"
    assert _component(by_id["AAA"], "momentum")["score_eligible"] is False
    assert _component(by_id["BBB"], "momentum")["freshness_status"] == "ok"
    assert _component(by_id["BBB"], "momentum")["score_eligible"] is True
    # A report without an issue list says nothing about freshness: unknown for both.
    no_list = SimpleNamespace(as_of_date=SIGNAL_DATE, dataset_metadata=[])
    assert pipeline.price_freshness_by_instrument(no_list, ["AAA", "BBB"]) == {"AAA": "unknown", "BBB": "unknown"}
    assert pipeline.price_freshness_by_instrument(None, ["AAA"]) == {"AAA": "unknown"}
    assert pipeline.price_freshness_by_instrument(
        _report([DataQualityIssue("AAA", "warning", "stale_data_warning", "aging", SIGNAL_DATE),
                 DataQualityIssue("CCC", "warning", "stale_data_warning", "aging", SIGNAL_DATE),
                 DataQualityIssue("CCC", "block", "stale_data", "old", SIGNAL_DATE),
                 DataQualityIssue("ALL", "block", "stale_data", "all", SIGNAL_DATE)]),
        ["AAA", "BBB", "CCC"],
    ) == {"AAA": "warning", "BBB": "ok", "CCC": "stale"}


def test_k07_3_existing_freshness_column_is_kept_and_the_service_uses_the_shared_mapping(monkeypatch) -> None:
    frame = pd.DataFrame({"etf_id": ["AAA", "BBB"], "price_freshness": ["warning", "ok"]})
    _, seen = _generate(monkeypatch, [_row("AAA"), _row("BBB")], _report(), frame=frame)
    assert list(seen[0]["price_freshness"]) == ["warning", "ok"]
    assert signal_service.price_freshness_by_instrument is pipeline.price_freshness_by_instrument


def _probe_row() -> dict[str, object]:
    return _row("VWCE", score_toto=0.5, score_timesfm=0.5, price_freshness="ok")


def test_k07_4_evidence_of_a_signal_row_stays_below_the_action_threshold() -> None:
    """Pin of X-19 (decision H-22): the evidence of a signal row is at most 0.48 times the coverage."""
    config = load_config()
    score = canonical_score_from_signal_row(_probe_row(), config, SIGNAL_DATE, toto_available=True, timesfm_available=True)
    distribution = score.decision_distribution
    assert distribution["evidence_confidence"] == pytest.approx(0.35, abs=0.005)
    assert distribution["evidence_confidence"] <= 0.48
    action = preliminary_action(
        config, score_distribution=distribution, confidence=0.8, current_weight=0.0, drift=-0.2, hard_band=0.05, trend_200=1.0,
    )
    assert action == "hold"
    scalar = preliminary_action(
        config, total_score=0.8, confidence=0.8, current_weight=0.0, drift=-0.2, hard_band=0.05, trend_200=1.0,
    )
    assert scalar == "buy"


def test_k07_5_signals_are_ordered_by_the_final_score(monkeypatch) -> None:
    canonical_by_id = {"AAA": 0.3, "BBB": 0.6}

    def canonical(row, *_args, **_kwargs):
        return SimpleNamespace(
            asset_type="ETF", components=(), legacy_composite_raw=canonical_by_id[str(row["etf_id"])],
            decision_distribution=None, attractiveness_10=8.0, expected_return_10=8.0,
            risk_implementation_10=8.0, evidence_confidence_10=8.0, coverage=1.0,
            formula_version="test_v1", formula_checksum="a" * 64, source_vintage_hash="test",
        )

    rows = [_row("AAA", total_score=0.9), _row("BBB", total_score=0.5)]
    signals, _ = _generate(monkeypatch, rows, _report(), canonical=canonical)
    assert [signal.etf_id for signal in signals] == ["BBB", "AAA"]
