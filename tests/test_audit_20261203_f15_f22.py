"""Independent regression suite for audit findings F15-F22 (2026-12-03)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from itertools import permutations
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.analysis.look_through import _latest_metric_row, calculate_look_through
from etf_cockpit.analysis.peer_cohorts import construct_cohort
from etf_cockpit.core.performance import (
    build_performance_report,
    load_performance_budgets,
    write_performance_report,
)
from etf_cockpit.core.secure_update import SIGNING_KEY_ENV, canonical_json, sign_update_manifest
from etf_cockpit.governance.release_certification import release_certification_report
from scripts import check_performance_budgets, generate_programme
from tests.test_etf_look_through import APPLE_ISIN, _fundamental, _holding
from tests.test_fix_score_20261023 import DAY, local as _f17_local_fixture  # noqa: F401
from tests.test_peer_cohorts import AS_OF, DECISION, _context, _observation


# --- F15: Performance budget evidence gate -----------------------------------


def test_f15_zero_sample_performance_report_cannot_pass(tmp_path: Path) -> None:
    policy_path = Path(__file__).resolve().parents[1] / "configs" / "performance_budgets.yaml"
    report = build_performance_report(tmp_path, timing_path=tmp_path / "missing.jsonl", budgets_path=policy_path)
    assert report["timing_record_count"] == 0
    assert report["status"] == "unmeasured"
    assert report["evidence_status"] == "insufficient_evidence"
    assert len(report["unmeasured_metrics"]) == 12


def test_f15_corrupted_timing_record_fails_closed(tmp_path: Path) -> None:
    policy_path = Path(__file__).resolve().parents[1] / "configs" / "performance_budgets.yaml"
    timing_path = tmp_path / "timings.jsonl"
    timing_path.write_text(
        json.dumps({"metric_id": "route_render", "duration_ms": -5.0, "peak_memory_mb": 10.0}) + "\n",
        encoding="utf-8",
    )
    report = build_performance_report(tmp_path, timing_path=timing_path, budgets_path=policy_path)
    assert report["status"] == "failed"
    assert report["evidence_status"] == "fail"
    assert report["invalid_timing_records"] == 1


def test_f15_complete_within_budget_measurements_pass_and_cli_enforces_strict(tmp_path: Path) -> None:
    policy_path = Path(__file__).resolve().parents[1] / "configs" / "performance_budgets.yaml"
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "performance_budgets.yaml").write_text(
        policy_path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "logs").mkdir()
    # Strict CLI must fail on 0 timing records.
    assert check_performance_budgets.main(["--root", str(tmp_path), "--report-dir", str(tmp_path / "out1"), "--require-complete"]) == 1

    # Populate valid samples for every timed budget.
    budgets = load_performance_budgets(policy_path)
    lines = []
    for b in budgets:
        if b.metric_id in {"local_storage", "app_peak_memory"}:
            continue
        lines.append(json.dumps({"metric_id": b.metric_id, "duration_ms": b.limit * 0.25, "peak_memory_mb": 128.0}))
    (tmp_path / "logs" / "timings.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    report = build_performance_report(tmp_path)
    assert report["status"] == "passed"
    assert report["evidence_status"] == "pass"
    assert report["unmeasured_metrics"] == []
    assert check_performance_budgets.main(["--root", str(tmp_path), "--report-dir", str(tmp_path / "out2"), "--require-complete"]) == 0
    write_performance_report(report, tmp_path / "p.json", tmp_path / "p.md")
    assert "Evidence status" in (tmp_path / "p.md").read_text(encoding="utf-8")


# --- F18: Look-through latest non-finite invalidation vs ROIC carry-forward --


def test_f18_latest_nonfinite_retraction_invalidates_regardless_of_order() -> None:
    old = _fundamental("apple", pe_ratio=18.0, as_of_date="2025-09-30", available_at="2025-10-15T00:00:00Z")
    new_none = _fundamental("apple", pe_ratio=None, as_of_date="2025-12-31", available_at="2026-02-01T00:00:00Z")
    new_inf = _fundamental("apple", pe_ratio=float("inf"), roic=0.15, as_of_date="2025-12-31", available_at="2026-02-01T00:00:00Z")

    for ordered in ([old, new_none], [new_none, old]):
        assert _latest_metric_row(ordered, "pe_ratio") == (None, False)
    for ordered in ([old, new_inf], [new_inf, old]):
        assert _latest_metric_row(ordered, "pe_ratio") == (None, False)

    # Positive control: ROIC-only newer record carries forward earlier P/E.
    roic_only = {
        "identity": "apple",
        "roic": 0.15,
        "currency": "USD",
        "as_of_date": "2025-12-31",
        "available_at": "2026-02-01T00:00:00Z",
        "source_id": "fundamental:apple:roic",
    }
    summary = calculate_look_through(
        pd.DataFrame([_holding("Apple", APPLE_ISIN, 1.0, "apple")]),
        instrument_id="TESTETF",
        decision_time="2026-07-15T16:00:00Z",
        constituent_fundamentals=pd.DataFrame([old, roic_only]),
    )
    assert summary.calculated_metrics["pe_ratio"]["status"] == "available"
    assert summary.calculated_metrics["pe_ratio"]["value"] == pytest.approx(18.0)
    assert summary.calculated_metrics["roic"]["value"] == pytest.approx(0.15)


# --- F19: Same-entity exclusion & order-invariant FUND_PEERS tie-break -------


def test_f19_same_entity_excluded_and_fund_peer_ties_permutation_invariant() -> None:
    same_entity = _observation("CLASS-A", 3.0, context=replace(_context("CLASS-A"), entity_id="TARGET"))
    cohort = construct_cohort(
        _context("TARGET"),
        [same_entity],
        metric="quality",
        effective_at=AS_OF,
        decision_time=DECISION,
        minimum_support=1,
    )
    assert cohort.members == ()
    assert cohort.exclusions["CLASS-A"] == "target_entity"

    fund_target = replace(_context("TARGET"), instrument_type="ordinary_fund")
    rows = [
        _observation("CLASS-B", 4.0, context=replace(_context("CLASS-B"), instrument_type="ordinary_fund"), strategy="same-company"),
        _observation("CLASS-A", 3.0, context=replace(_context("CLASS-A"), instrument_type="ordinary_fund"), strategy="same-company"),
    ]
    results = [
        construct_cohort(
            fund_target,
            order,
            metric="quality",
            effective_at=AS_OF,
            decision_time=DECISION,
            minimum_support=1,
            comparison_scope="FUND_PEERS",
            comparison_dimension_order=("mandate",),
            comparison_dimension_groups={i: {"mandate": "index"} for i in ("TARGET", "CLASS-A", "CLASS-B")},
        )
        for order in permutations(rows)
    ]
    assert all(r.members == ("CLASS-A",) for r in results)
    assert len({r.cohort_hash for r in results}) == 1


# --- F17: Size-aware cost gate vs explicit reference order size --------------


def test_f17_reference_order_value_enables_promotability_without_weakening_size_aware_gate(
    _f17_local_fixture,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from etf_cockpit.data.validation import validate_prices
    from etf_cockpit.features.feature_pipeline import compute_features, latest_features
    from etf_cockpit.models.calibration import adjusted_log_return_target
    from etf_cockpit.models.forecast_scores import PRIMARY_MODEL_HORIZON_DAYS, forecast_return_distributions
    from etf_cockpit.signals import signal_pipeline as pipeline
    from etf_cockpit.signals import simple_scores

    config = _f17_local_fixture
    days = pd.bdate_range(end=DAY, periods=320)
    rows = []
    for etf_id, seed, drift in (("VWCE", 7, 0.0008), ("LYP6", 11, 0.0004)):
        closes = 100.0 * np.exp(np.cumsum(drift + np.random.default_rng(seed).normal(0.0, 0.006, len(days))))
        rows += [
            {"etf_id": etf_id, "date": day, "open": close, "close": close, "adjusted_close": close,
             "high": close * 1.004, "low": close * 0.996, "volume": 500_000.0, "currency": "EUR", "is_adjusted": True}
            for day, close in zip(days, closes)
        ]
    prices = pd.DataFrame(rows)
    report = validate_prices(prices, config=config)
    latest = latest_features(compute_features(prices, benchmark_etf_id="VWCE"), report.as_of_date)
    forecasts = pd.DataFrame([{
        "model_name": "baseline", "model_id": "baseline-v1", "model_version": "v1", "etf_id": etf_id,
        "target_id": adjusted_log_return_target(PRIMARY_MODEL_HORIZON_DAYS).target_id,
        "horizon_days": PRIMARY_MODEL_HORIZON_DAYS, "expected_return": 0.03, "q05_return": -0.04, "q10_return": -0.02,
        "q25_return": 0.005, "q50_return": 0.03, "q75_return": 0.055, "q90_return": 0.08, "q95_return": 0.10,
        "coverage_ratio": 0.8, "status": "ok", "model_allowed_in_score": True, "forecast_date": pd.Timestamp(DAY, tz="UTC"),
    } for etf_id in ("VWCE", "LYP6")])
    distributions = forecast_return_distributions(forecasts, decision_time=pd.Timestamp(DAY, tz="UTC"))
    signals = pipeline.generate_signals(
        config, latest, pd.DataFrame(columns=["etf_id", "current_weight", "market_value_eur"]), report,
        as_of_date=report.as_of_date, publish=False, forecast_distributions=distributions,
        preserve_snapshot_narrative_warning=True,
    )
    monkeypatch.setattr(simple_scores, "build_correlation_clusters", lambda *a, **k: SimpleNamespace(rows=[]))

    # Without reference_order_value_eur, size-aware cost gate stays fail-closed.
    no_ref = {
        row.display_id: row
        for row in simple_scores.rank_and_finalize_scores(
            simple_scores.build_universe_simple_scores(config, signals, forecasts, prices, fx_rates=pd.DataFrame()),
            prices, {}, news_inventory={},
        )
    }
    assert no_ref["VWCE"].net_expected_edge_bps is None
    assert no_ref["VWCE"].research_promotion_allowed is False
    assert no_ref["VWCE"].execution_allowed is False

    # With explicit as-of reference order value (PIT paper basis), cost gate evaluates and passes cleanly.
    with_ref = {
        row.display_id: row
        for row in simple_scores.rank_and_finalize_scores(
            simple_scores.build_universe_simple_scores(
                config, signals, forecasts, prices, fx_rates=pd.DataFrame(),
                as_of_sources=simple_scores.AsOfScoreSources(decision_time=DAY, reference_order_value_eur=10_000.0),
            ),
            prices, {}, news_inventory={},
        )
    }
    assert with_ref["VWCE"].net_expected_edge_bps is not None and with_ref["VWCE"].net_expected_edge_bps > 0
    assert with_ref["VWCE"].research_promotion_allowed is True
    assert with_ref["VWCE"].execution_allowed is False


# --- F20: Convergence evidence negative tests --------------------------------


def test_f20_convergence_validator_rejects_nonzero_and_tampered_evidence(tmp_path: Path) -> None:
    recon = tmp_path / "recon"
    recon.mkdir()
    inv_sha = "a" * 64
    (recon / "github-remote-summary.json").write_text(json.dumps({"inventory_sha256": inv_sha}), encoding="utf-8")

    def write_ev(payload: dict[str, object], *, tamper_sidecar: bool = False) -> frozenset[str]:
        ev_path = recon / "github-sync-evidence.json"
        raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        ev_path.write_bytes(raw)
        digest = ("b" * 64) if tamper_sidecar else hashlib.sha256(raw).hexdigest()
        (recon / "github-sync-evidence.json.sha256").write_text(f"{digest}  github-sync-evidence.json\n", encoding="utf-8")
        return frozenset({
            "recon/github-remote-summary.json",
            "recon/github-sync-evidence.json",
            "recon/github-sync-evidence.json.sha256",
        })

    base = {
        "schema_version": "etf-ai-cockpit.safe-sync-evidence/1.0",
        "repository": "Thor2709/etf_ai_cockpit",
        "apply_authority": False,
        "fresh_exact_plan_required_for_apply": True,
        "summary": {"create": 0, "update": 0, "close": 0, "reopen": 0, "blocked": 0},
        "actions": [],
        "authority_reconciliation": {"accepted": True},
        "plan_semantic_sha256": "c" * 64,
        "remote_inventory_sha256": inv_sha,
    }
    # Clean zero-action readback passes.
    generate_programme._validate_and_emit_convergence_evidence(tmp_path, write_ev(base))

    # Non-zero action (create: 1, matching live ISSUE-0214 state) must fail closed.
    with pytest.raises(ValueError, match="zero-action readback"):
        generate_programme._validate_and_emit_convergence_evidence(
            tmp_path,
            write_ev({**base, "summary": {**base["summary"], "create": 1}, "actions": [{"kind": "create"}]}),
        )

    # Tampered sidecar must fail closed.
    with pytest.raises(ValueError, match="sidecar checksum mismatch"):
        generate_programme._validate_and_emit_convergence_evidence(tmp_path, write_ev(base, tamper_sidecar=True))

    # Inventory mismatch must fail closed.
    with pytest.raises(ValueError, match="immutable remote snapshot"):
        generate_programme._validate_and_emit_convergence_evidence(
            tmp_path, write_ev({**base, "remote_inventory_sha256": "d" * 64})
        )


# --- F21 & F22: Release manifest tampering & wrong signing key fail closed ---


def test_f21_f22_release_certification_rejects_wrong_key_and_tampered_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "issues").mkdir()
    (tmp_path / "issues" / "issue_registry.json").write_text(
        json.dumps({"records": [{"canonical_id": "ISSUE-0149", "programme_status": "integrated", "priority": "P1"}]}),
        encoding="utf-8",
    )
    rel = tmp_path / "artifacts" / "release" / "issue-0152"
    rel.mkdir(parents=True)
    manifest = {
        "git": {"head": "0" * 40},
        "failures": [],
        "checks": [{"name": "full_tests", "required": True, "status": "passed"}],
    }
    raw = canonical_json(manifest)
    (rel / "release-manifest.json").write_bytes(raw)
    sig = {**sign_update_manifest(manifest, b"synthetic-test-signing-key-012345", key_id="test-key"), "status": "signed"}
    (rel / "release-manifest.sig.json").write_text(json.dumps(sig), encoding="utf-8")

    monkeypatch.setattr("etf_cockpit.governance.release_certification._git_value", lambda *_a: "0" * 40)

    # Without signing key -> blocked.
    monkeypatch.delenv(SIGNING_KEY_ENV, raising=False)
    assert release_certification_report(tmp_path)["status"] == "blocked"

    # Wrong signing key -> blocked.
    monkeypatch.setenv(SIGNING_KEY_ENV, "wrong-synthetic-signing-key-999999")
    assert release_certification_report(tmp_path)["status"] == "blocked"

    # Right synthetic key + exact commit -> signed manifest check passes.
    monkeypatch.setenv(SIGNING_KEY_ENV, "synthetic-test-signing-key-012345")
    ok = release_certification_report(tmp_path)
    sig_check = next(c for c in ok["checks"] if c["check_id"] == "signed_release_manifest")
    assert sig_check["status"] == "passed"

    # Tampered manifest bytes -> blocked even with right key.
    (rel / "release-manifest.json").write_bytes(raw + b" ")
    tampered = release_certification_report(tmp_path)
    assert tampered["status"] == "blocked"


def test_f30_release_certification_blocks_when_legal_terms_require_professional_review() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    report = release_certification_report(repo_root)
    legal_check = next(c for c in report["checks"] if c["check_id"] == "legal_terms_review")
    assert legal_check["status"] == "blocked"
    assert "professional_review_required=true" in legal_check["evidence"]
    assert any("professional legal review" in blocker for blocker in report["blockers"])
