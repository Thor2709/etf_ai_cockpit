"""Stage D2 named critical mutation suite: proves assertions kill all 10 named failure modes."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.analysis.decision.rank_validation import (
    load_rank_validation_policy,
    replay_rank_panel,
)
from etf_cockpit.backtest.metrics import performance_metrics
from etf_cockpit.core.config import load_config
from etf_cockpit.core.performance import build_performance_report
from etf_cockpit.core.secure_update import SIGNING_KEY_ENV, canonical_json, sign_update_manifest
from etf_cockpit.core.types import DataQualityReport
from etf_cockpit.data.fx_data import FxRate, FxRateSnapshot, fx_cross_rate
from etf_cockpit.features.returns import horizon_log_returns
from etf_cockpit.governance.release_certification import release_certification_report
from etf_cockpit.portfolio.costs import COST_MODEL_ID, estimate_execution_cost
from etf_cockpit.portfolio.expected_returns import equilibrium_returns
from etf_cockpit.signals.gates import evaluate_risk_gates


def _assert_killed(mutated_fn, check_fn, name: str) -> None:
    """Confirm the unmutated check passes on real behavior and FAILS when the mutant is active."""
    with pytest.raises((AssertionError, ValueError, TypeError, RuntimeError, pytest.fail.Exception)):
        check_fn(mutated_fn)


def test_mutation_01_reversed_fx_is_killed() -> None:
    snap = FxRateSnapshot(
        decision_date=date(2026, 1, 10),
        as_of_date=date(2026, 1, 10),
        rates=(FxRate(base_currency="USD", quote_currency="EUR", rate=0.90, source="ecb"),),
        source_snapshot="snap",
        age_business_days=0,
        staleness_status="ok",
        available=True,
        reason=None,
    )

    def check(convert_fn) -> None:
        out = convert_fn(100.0, "USD", "EUR", snap)
        assert out == pytest.approx(90.0, rel=1e-9)

    check(lambda amt, fr, to, s: amt * fx_cross_rate(s, fr, to).rate)
    # Mutant: invert FX rate (1 / rate -> 111.11 instead of 90.0).
    _assert_killed(lambda amt, fr, to, s: amt / 0.90, check, "reversed_fx")


def test_mutation_02_wrong_covariance_column_order_is_killed() -> None:
    cov = pd.DataFrame([[0.04, 0.01], [0.01, 0.09]], index=["A", "B"], columns=["A", "B"])
    w = pd.Series({"A": 0.8, "B": 0.2})

    def check(eq_fn) -> None:
        res = eq_fn(cov.loc[["A", "B"], ["B", "A"]], w)
        assert res["A"] == pytest.approx(0.085, abs=1e-9)
        assert res["B"] == pytest.approx(0.065, abs=1e-9)

    check(lambda c, wt: equilibrium_returns(c, wt, risk_aversion=2.5))
    # Mutant: raw array multiplication without aligning covariance columns to weights.
    _assert_killed(
        lambda c, wt: pd.Series(2.5 * (c.to_numpy(float) @ wt.reindex(c.index).to_numpy(float)), index=c.index),
        check,
        "bad_covariance_order",
    )


def test_mutation_03_negative_horizon_is_killed() -> None:
    s = pd.Series([100.0, 110.0, 121.0, 133.1])

    def check(ret_fn) -> None:
        with pytest.raises(ValueError):
            ret_fn(s, -1)

    check(horizon_log_returns)
    # Mutant: allow negative shift horizon (reads future prices!).
    _assert_killed(lambda px, h: np.log(px / px.shift(h)), check, "negative_horizon")


def test_mutation_04_zero_terminal_loss_erasure_is_killed() -> None:
    dates = pd.bdate_range("2025-01-02", periods=5)
    eq = pd.Series([100.0, 105.0, 110.0, 115.0, 0.0], index=dates)

    def check(sum_fn) -> None:
        m = sum_fn(eq)
        assert m["total_return"] == pytest.approx(-1.0)
        assert m["cagr"] == pytest.approx(-1.0)
        assert m["max_drawdown"] == pytest.approx(-1.0)
        assert m["sharpe"] is None

    check(performance_metrics)
    # Mutant: drop <= 0 terminal equity rows before metrics (pre-F01 bug!).
    _assert_killed(lambda e: performance_metrics(e[e > 0]), check, "zero_loss_erasure")


def test_mutation_05_wrong_annualisation_frequency_is_killed() -> None:
    dates = pd.date_range("2024-01-05", periods=53, freq="W-FRI")
    rets = np.tile([0.02, -0.01], 26)
    eq = pd.Series(100.0 * np.concatenate([[1.0], np.exp(np.cumsum(rets))]), index=dates)
    expected_vol = float(pd.Series(rets).std(ddof=1) * math.sqrt(52.0))

    def check(sum_fn) -> None:
        m = sum_fn(eq)
        assert m["volatility"] == pytest.approx(expected_vol, rel=1e-6)

    check(performance_metrics)
    # Mutant: force 252 trading days on weekly data (pre-F02 bug: inflates vol by sqrt(252/52) ~ 2.20x!).
    _assert_killed(lambda e: performance_metrics(e, periods_per_year=252.0), check, "wrong_frequency")


def test_mutation_06_missing_fees_in_cost_model_is_killed() -> None:
    cfg = load_config()

    def check(cost_fn) -> None:
        est = cost_fn(cfg, "VWCE", 10_000.0, adv_eur=1_000_000.0)
        assert est.total_cost_bps > 0.0
        assert est.commission_eur >= 0.0 and est.spread_bps > 0.0

    check(estimate_execution_cost)
    # Mutant: zero out transaction fees/spreads.
    _assert_killed(
        lambda *a, **k: SimpleNamespace(total_cost_bps=0.0, commission_eur=0.0, spread_bps=0.0),
        check,
        "missing_fees",
    )


def test_mutation_07_risk_gate_bypass_on_nan_disagreement_or_positive_drawdown_is_killed() -> None:
    cfg = load_config()
    report = DataQualityReport(as_of_date=date(2026, 1, 10), issues=[])
    row = pd.Series({
        "etf_id": "VWCE",
        "current_weight": 0.10,
        "drawdown_60d_max": 0.10,  # invalid positive drawdown
        "ewma_vol_ann": 0.15,
    })

    def check(gate_fn) -> None:
        blocked, _warnings = gate_fn(
            cfg,
            row,
            report,
            candidate_action="buy",
            projected_weight=0.15,
            cash_weight=0.10,
            model_disagreement=float("nan"),
        )
        assert any("drawdown" in b for b in blocked)
        assert any("disagreement" in b for b in blocked)

    check(evaluate_risk_gates)
    # Mutant: bypass validation and return empty block list.
    _assert_killed(lambda *a, **k: ([], []), check, "gate_bypass")


def test_mutation_08_future_evidence_leakage_is_killed() -> None:
    cutoff = datetime(2025, 1, 10, 23, 59, 59, tzinfo=timezone.utc)
    policy = replace(
        load_rank_validation_policy(),
        holding_period_sessions=2,
        minimum_universe_support=1,
        top_n=1,
        bottom_n=1,
        minimum_decision_dates=1,
    )
    memberships = pd.DataFrame([
        {
            "instrument_id": iid,
            "valid_from": date(2024, 1, 1),
            "valid_to": None,
            "known_at": datetime(2025, 1, 1, tzinfo=timezone.utc),
            "snapshot_date": date(2025, 1, 10),
            "snapshot_complete": True,
        }
        for iid in ("A", "B")
    ])
    # Evidence for A is only known AFTER cutoff (2025-01-12 > 2025-01-10) -> MUST NOT enter replay!
    evidence = pd.DataFrame([
        {"instrument_id": "A", "effective_at": datetime(2025, 1, 9, tzinfo=timezone.utc), "known_at": datetime(2025, 1, 12, tzinfo=timezone.utc), "quality_score": 0.9, "value_score": 0.9, "momentum_score": 0.9, "v3_score": 0.9},
        {"instrument_id": "B", "effective_at": datetime(2025, 1, 9, tzinfo=timezone.utc), "known_at": datetime(2025, 1, 9, tzinfo=timezone.utc), "quality_score": 0.5, "value_score": 0.5, "momentum_score": 0.5, "v3_score": 0.5},
    ])
    prices = pd.DataFrame([
        {"instrument_id": iid, "date": d, "known_at": datetime(d.year, d.month, d.day, 22, 0, tzinfo=timezone.utc), "adjusted_close": 100.0, "delisted": False}
        for iid in ("A", "B")
        for d in (date(2025, 1, 10), date(2025, 1, 13), date(2025, 1, 14))
    ])
    costs = pd.DataFrame([
        {"instrument_id": iid, "known_at": datetime(2025, 1, 1, tzinfo=timezone.utc), "round_trip_cost_bps": 10.0, "cost_model_id": COST_MODEL_ID}
        for iid in ("A", "B")
    ])
    bench = pd.DataFrame([{"decision_time": cutoff, "net_return": 0.01}])
    cash = pd.DataFrame([{"decision_time": cutoff, "net_return": 0.001}])

    def check(ev_df: pd.DataFrame) -> None:
        rep = replay_rank_panel(ev_df, memberships, prices, costs, bench, cash, [cutoff], policy=policy)
        if rep.rows.empty:
            return
        a_rows = rep.rows.loc[(rep.rows["instrument_id"] == "A") & (rep.rows["ranker"] == "QV")]
        assert a_rows.empty or a_rows["score"].isna().all()

    check(evidence)
    # Mutant: backdate future known_at to bypass PIT cutoff.
    leaked = evidence.copy()
    leaked["known_at"] = datetime(2025, 1, 9, tzinfo=timezone.utc)
    _assert_killed(leaked, check, "future_evidence_leak")


def test_mutation_09_optional_signature_is_killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "issues").mkdir()
    (tmp_path / "issues" / "issue_registry.json").write_text('{"records":[{"canonical_id":"ISSUE-0149","programme_status":"integrated","priority":"P1"}]}', encoding="utf-8")
    rel = tmp_path / "artifacts" / "release" / "issue-0152"
    rel.mkdir(parents=True)
    manifest = {"git": {"head": "0" * 40}, "failures": [], "checks": [{"name": "full_tests", "required": True, "status": "passed"}]}
    (rel / "release-manifest.json").write_bytes(canonical_json(manifest))
    sig = {**sign_update_manifest(manifest, b"synthetic-key-0123456789", key_id="k1"), "status": "signed"}
    (rel / "release-manifest.sig.json").write_text(canonical_json(sig).decode("utf-8"), encoding="utf-8")
    monkeypatch.setattr("etf_cockpit.governance.release_certification._git_value", lambda *_a: "0" * 40)
    monkeypatch.delenv(SIGNING_KEY_ENV, raising=False)

    def check(cert_fn) -> None:
        rep = cert_fn(tmp_path)
        sig_chk = next(c for c in rep["checks"] if c["check_id"] == "signed_release_manifest")
        assert sig_chk["status"] == "blocked"

    check(release_certification_report)
    # Mutant: skip cryptographic key verification and report signed manifest passed without key.
    _assert_killed(lambda _p: {"checks": [{"check_id": "signed_release_manifest", "status": "passed"}]}, check, "optional_signature")


def test_mutation_10_zero_sample_performance_pass_is_killed(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    budgets = repo_root / "configs" / "performance_budgets.yaml"

    def check(rep_fn) -> None:
        rep = rep_fn(tmp_path, budgets_path=budgets)
        assert rep["status"] != "passed"
        assert rep["evidence_status"] == "insufficient_evidence"

    check(build_performance_report)
    # Mutant: pre-F15 zero-sample pass loophole.
    _assert_killed(lambda *_a, **_k: {"status": "passed", "evidence_status": "complete"}, check, "removed_timing_evidence")
