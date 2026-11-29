"""CLS2: the per-instrument classification state callers open one store per loop, with outputs equal to per-call."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_cockpit.core.config import load_config
from etf_cockpit.data import classification as c
from etf_cockpit.data import score_history
from etf_cockpit.data.contracts import SourceAuthority
from etf_cockpit.signals import signal_pipeline, simple_scores
from tests.test_bug_fc3_gates_calibration import SIGNAL_DATE, _distribution, _metadata, _report
from tests.test_fix_score_20261023 import _score

IDS = ("A", "B", "C", "D")


@pytest.fixture
def opens(monkeypatch, tmp_path):
    evidence = [
        c.ClassificationEvidence(
            evidence_id=f"e:{i}:{field}", instrument_id=i, field=field, value=f"{field}-{i}",
            authority=SourceAuthority("official"), confidence=0.95, source=f"e:{i}", source_id=f"e:{i}:{field}",
            source_checksum="", valid_from="2020-01-01T00:00:00Z", valid_to=None, available_at="2020-01-02T00:00:00Z",
        )
        for i in IDS[:3]  # D has no evidence
        for field in ("instrument_type", "asset_class", "sector")
    ]
    with c.ClassificationStore(tmp_path) as store:
        store.append_evidence(evidence)
    count = [0]
    original = c.ClassificationStore.__init__

    def counted(self, root):
        count[0] += 1
        original(self, root)

    monkeypatch.setattr(c.ClassificationStore, "__init__", counted)
    return count


def _per_call_and_shared(monkeypatch, module, opens, run):
    with monkeypatch.context() as patch:
        patch.setattr(module, "classification_store_scope", lambda root: nullcontext(), raising=False)
        per_call = run()
    per_call_opens, opens[0] = opens[0], 0
    shared = run()
    return per_call, per_call_opens, shared, opens[0]


def test_score_history_frame_opens_one_store(monkeypatch, tmp_path, opens):
    token = c.classification_score_state(tmp_path, "A")["invalidation_token"]
    opens[0] = 0
    frame = pd.DataFrame({
        "instrument_id": ["A", "B", "A", "C", "D", "B"],
        "classification_invalidation_hash": [token, "stale", token, "unavailable", "unavailable", "stale"],
        "total_score_10": [7.0, 6.0, 5.0, 4.0, 3.0, 2.0],
    })
    per_call, per_call_opens, shared, shared_opens = _per_call_and_shared(
        monkeypatch, score_history, opens, lambda: score_history.project_classification_score_frame(frame, root=tmp_path)
    )
    assert per_call_opens == 4 and shared_opens == 1
    pd.testing.assert_frame_equal(shared, per_call)


def test_rank_and_finalize_opens_one_store(monkeypatch, tmp_path, opens):
    monkeypatch.setattr(simple_scores, "ROOT", tmp_path)
    monkeypatch.setattr(simple_scores, "_identity_conflict_reasons", lambda ids: {})
    monkeypatch.setattr(simple_scores, "build_correlation_clusters", lambda *a, **kw: SimpleNamespace(rows=[]))
    scores = [_score(display_id=i, instrument_key=f"configured:{i}", final_score_10=8.0 - n) for n, i in enumerate(IDS)]
    per_call, per_call_opens, shared, shared_opens = _per_call_and_shared(
        monkeypatch, simple_scores, opens,
        lambda: simple_scores.rank_and_finalize_scores(scores, pd.DataFrame(), {}, news_inventory={}),
    )
    assert per_call_opens == 4 and shared_opens == 1
    assert shared == per_call
    assert [row.display_id for row in shared] == list(IDS)


def test_generate_signals_opens_one_store(monkeypatch, tmp_path, opens):
    rows = pd.DataFrame([
        {
            "etf_id": i, "total_score": 8.0 - n, "confidence": 0.8, "current_weight": 0.0, "target_weight": 0.2,
            "hard_band": 0.05, "momentum_20d": 1.0, "momentum_60d": 1.0, "momentum_120d": 1.0, "trend_200": 1.0,
            "ewma_vol_ann": 0.1,
        }
        for n, i in enumerate(IDS)
    ])
    canonical = SimpleNamespace(
        legacy_composite_raw=8.0, decision_distribution={}, attractiveness_10=8.0, expected_return_10=8.0,
        risk_implementation_10=8.0, evidence_confidence_10=8.0, coverage=1.0, formula_version="test_v1",
        formula_checksum="a" * 64, source_vintage_hash="test-vintage",
    )
    allocation = pd.DataFrame([{"etf_id": i, "drift": 0.1, "role": "core", "name": i} for i in IDS])
    for name, value in {
        "ROOT": tmp_path,
        "component_scores": lambda *a, **k: rows.copy(),
        "allocation_frame": lambda *a, **k: allocation.copy(),
        "canonical_score_from_signal_row": lambda *a, **k: canonical,
        "_technical_expected_edge": lambda _f: 0.1,
        "portfolio_value": lambda _h: 1000.0,
        "preliminary_action": lambda *a, **k: "buy",
        "proposed_new_weight": lambda *a, **k: 0.2,
        "evaluate_risk_gates": lambda *a, **k: ([], []),
        "suggested_trade_value": lambda *a, **k: 100.0,
        "estimate_execution_cost": lambda *a, **k: SimpleNamespace(
            total_cost_bps=1.0, model_id="t", data_quality="t", capacity_eur=1000.0
        ),
        "_cost_stress_metrics": lambda *a, **k: {},
        "row_components": lambda _r: {},
        "explain_signal": lambda *a, **k: ("Review", "Detail"),
        "_structure_cap_for_row": lambda *a, **k: 1.0,
    }.items():
        monkeypatch.setattr(signal_pipeline, name, value)

    def run():
        return signal_pipeline.generate_signals(
            load_config(),
            rows.copy(),
            pd.DataFrame([{"etf_id": i, "current_weight": 0.0} for i in IDS]),
            _report(_metadata()),
            as_of_date=SIGNAL_DATE,
            run_id="cls2",
            publish=False,
            forecast_distributions={i: _distribution() for i in IDS},
            decision_time=pd.Timestamp("2026-03-02"),
            structure_confidence_caps={i: 1.0 for i in IDS},
        )

    per_call, per_call_opens, shared, shared_opens = _per_call_and_shared(monkeypatch, signal_pipeline, opens, run)
    assert per_call_opens == 4 and shared_opens == 1
    fields = ("classification_status", "classification_version_id", "classification_invalidation_hash")
    assert [(s.etf_id, *(s.supporting_metrics[f] for f in fields)) for s in shared] == [
        (s.etf_id, *(s.supporting_metrics[f] for f in fields)) for s in per_call
    ]
    assert len({s.supporting_metrics["classification_version_id"] for s in shared}) == 4
    assert [s.etf_id for s in shared] == list(IDS)
