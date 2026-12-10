"""WP22 remediation tests: T-K07a (signal path) and T-K07b (quality momentum inputs). Ids K07-n of the spec."""

from __future__ import annotations

from datetime import date, datetime, timezone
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


# ---- T-K07b: quality momentum (AUD-017.e pins, AUD-017.f) ----

QM_DATE = date(2025, 10, 7)


def _qm_fundamentals(**changes: object) -> pd.DataFrame:
    from tests.test_quality_momentum import _fundamental

    rows = [
        _fundamental("A", "2025-06-30", values=(4, 8, 2, 7, 8), sector="technology"),
        _fundamental("B", "2025-06-30", values=(5, 6, 5, 5, 6), sector="technology"),
        _fundamental("C", "2025-06-30", values=(6, 7, 3, 6, 7), sector="healthcare"),
        _fundamental("D", "2025-06-30", values=(7, 5, 6, 4, 5), sector="healthcare"),
    ]
    for row in rows:
        row.update(changes)
    return pd.DataFrame(rows)


def _qm_frame(fundamentals: pd.DataFrame, **kwargs: object) -> pd.DataFrame:
    from etf_cockpit.signals.quality_momentum import build_quality_momentum_frame
    from tests.test_quality_momentum import _prices

    return build_quality_momentum_frame(_prices(), fundamentals, as_of_date=QM_DATE, **kwargs).set_index("instrument_id")


@pytest.mark.parametrize(
    ("flag", "expected"),
    [("false", False), ("0", False), ("no", False), (None, False), (True, True), ("true", True), ("TRUE", True), ("1", True)],
)
def test_k07_6_execution_allowed_is_read_as_a_strict_flag(flag: object, expected: bool) -> None:
    fundamentals = _qm_fundamentals()
    fundamentals["execution_allowed"] = pd.Series([flag, False, False, False], dtype=object)
    result = _qm_frame(fundamentals)
    rejected = result.loc["A", "reason"] == "rejected_execution_authority_metadata"
    assert rejected is expected
    if not expected:
        assert result.loc["A", "status"] == "available"


UTC = timezone.utc


@pytest.mark.parametrize(
    ("available_at", "decision_time", "used"),
    [
        ("2025-10-07T21:30:00Z", datetime(2025, 10, 7, 16, 0, tzinfo=UTC), False),
        ("2025-10-07T08:00:00Z", datetime(2025, 10, 7, 16, 0, tzinfo=UTC), True),
        ("2025-10-07T08:00:00Z", None, False),
        ("2025-10-07", None, True),
    ],
)
def test_k07_7_a_same_day_filing_counts_only_when_known_at_the_decision_time(
    available_at: str, decision_time: datetime | None, used: bool
) -> None:
    kwargs = {} if decision_time is None else {"decision_time": decision_time}
    result = _qm_frame(_qm_fundamentals(available_at=available_at), **kwargs)
    if used:
        assert result["status"].eq("available").all()
    else:
        assert result["status"].eq("unavailable").all()
        assert result["reason"].eq("unavailable_missing_official_availability_timestamp").all()
        assert result["composite_score"].isna().all()


def _scored_confidence(monkeypatch, momentum: float, trend_slope: float, trend_100: float, trend_200: float) -> pd.Series:
    """One row through the real `component_scores`, with the cross-section z-score replaced by the identity."""
    from etf_cockpit.signals import scoring

    monkeypatch.setattr(scoring, "_cross_section_z", lambda values, groups=None: values.astype(float))
    config = load_config()
    etf_id = config.universe.etfs[0].id
    features = pd.DataFrame([{
        "etf_id": etf_id, "momentum_20d": momentum, "momentum_60d": momentum, "momentum_120d": momentum,
        "momentum_180d": momentum, "trend_slope": trend_slope, "trend_100": trend_100, "trend_200": trend_200,
        "vol_60d_ann": 0.2, "ewma_vol_ann": 0.2, "relative_strength_60d": 0.0,
    }])
    allocation = pd.DataFrame([{
        "etf_id": etf_id, "current_weight": 0.0, "target_weight": 0.1, "hard_band": 0.05, "soft_band": 0.02, "max_weight": 0.2,
    }])
    return scoring.component_scores(features, allocation, config).iloc[0]


def _confidence_without_agreement(row: pd.Series) -> float:
    """Confidence minus its agreement term: 0.25 + 0.20 x 0.70 + 0.15 x |score| + 0.15 x cost quality."""
    cost_quality = 1 - min(max(float(row["cost_penalty"]), 0.0), 0.20) / 0.20
    return 0.25 + 0.20 * 0.70 + 0.15 * abs(float(row["total_score"])) + 0.15 * cost_quality


def test_k07_8_pins_of_the_agreement_term_and_the_confidence_floor(monkeypatch) -> None:
    """Pins of AUD-017.e (decision H-23: no change): the baseline of momentum and trend sits between them."""
    row = _scored_confidence(monkeypatch, momentum=2.4, trend_slope=2.0, trend_100=1.0, trend_200=0.0)
    assert (row["score_momentum"], row["score_trend"]) == (pytest.approx(0.8), pytest.approx(0.2))
    assert row["score_baseline_ml"] == pytest.approx(0.55 * 0.8 + 0.45 * 0.2)
    agreement = (row["confidence"] - _confidence_without_agreement(row)) / 0.25  # agreement of the row
    assert 1 - agreement == pytest.approx(0.300499584026, abs=1e-9)  # std of (0.8, 0.2, 0.53)
    assert pd.DataFrame([[0.8, 0.2]]).std(axis=1).iloc[0] == pytest.approx(0.424264068712, abs=1e-12)  # the two values
    # Agreement 0 (momentum 1, trend -1): the confidence is the floor 0.25 + 0.20 x 0.70 = 0.39 plus the score and cost terms.
    row = _scored_confidence(monkeypatch, momentum=3.0, trend_slope=-3.0, trend_100=0.0, trend_200=0.0)
    assert (row["score_momentum"], row["score_trend"]) == (pytest.approx(1.0), pytest.approx(-1.0))
    assert row["confidence"] == pytest.approx(_confidence_without_agreement(row), abs=1e-12)
    assert 0.25 + 0.20 * 0.70 == pytest.approx(0.39, abs=1e-12)


# ---- T-K08: friction-adjusted return and the replay cost (AUD-018.a, .b, .d) ----


def test_k08_1_friction_gate_counts_the_stressed_spread_once() -> None:
    from etf_cockpit.signals.friction_edge import evaluate_friction_gate

    # Spread 20 bps, stress 2: the total is 40 and holds the stressed spread (O-K08-1).
    def required(spread_range: tuple[float, float]) -> float | None:
        estimate = {"order_value_eur": 1_000.0, "total_cost_bps": 40.0, "spread_bps": 20.0, "spread_range_bps": spread_range}
        return evaluate_friction_gate(100.0, order_value_eur=1_000.0, cost_estimate=estimate, uncertainty_bps=0.0).required_bps

    assert required((20.0, 20.0)) == 40.0  # known spread: the range high is the spread
    assert required((20.0, 40.0)) == 60.0  # unknown spread: the stressed point 40 plus the range 20 (not a double count)


def test_k08_2_net_quantile_is_not_below_minus_one() -> None:
    import math

    from etf_cockpit.signals.friction_edge import estimate_friction_adjusted_return

    # AUD-018.b: simple return -0.995 less 100 bps is -1.005 without the floor (O-K08-3).
    result = estimate_friction_adjusted_return(
        {"q10_return": math.log(0.005), "q50_return": 0.0, "q90_return": 0.01, "horizon_days": 20},
        order_value_eur=1_000.0,
        cost_estimate={"order_value_eur": 1_000.0, "total_cost_bps": 100.0, "total_cost_eur": 10.0},
    )
    assert result.status == "available"
    assert result.q10_return == pytest.approx(-0.995)
    assert result.net_q10_return == -1.0
    assert result.net_expected_return == pytest.approx(-0.01)  # a quantile above the floor is unchanged
    assert result.net_q90_return == pytest.approx(0.01005 - 0.01, abs=1e-9)


def test_k08_3_replay_charges_one_round_trip_per_record() -> None:
    from etf_cockpit.analysis.decision.rank_validation import replay_rank_panel
    from tests.test_decision_rank_validation import _pit_inputs

    # AUD-018.d (H-24, pin): the replay holds one position over one period and charges one round trip.
    inputs = _pit_inputs()
    inputs["costs"] = inputs["costs"].assign(round_trip_cost_bps=25.0)
    replay = replay_rank_panel(
        inputs["evidence"], inputs["memberships"], inputs["prices"], inputs["costs"],
        inputs["benchmark_returns"], inputs["cash_returns"], inputs["decision_times"], policy=inputs["policy"],
    )
    row = replay.rows.loc[replay.rows["ranker"].eq("QV") & replay.rows["instrument_id"].eq("SURVIVOR")].iloc[0]
    assert row["gross_return"] == pytest.approx(0.02)  # 100 at the entry, 102 at the exit
    assert row["round_trip_cost_bps"] == 25.0
    assert row["net_return"] == pytest.approx(0.0175)
