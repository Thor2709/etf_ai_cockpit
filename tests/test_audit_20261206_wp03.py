"""Audit 2026-12-06 WP03: scoring, ranking and gate guards (one test per record)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd

UTC = timezone.utc


def test_calc058_weighted_bootstrap_interval_reflects_the_effective_sample_size() -> None:
    from etf_cockpit.analysis.peer_cohorts import bootstrap_percentile_interval

    values = [float(i) for i in range(50)]
    weights = [1.0] + [1e-4] * 49  # Kish n_eff ~1.01
    low, high = bootstrap_percentile_interval(values, weights, 10.5, parent_percentile=0.5, shrinkage_strength=0.0, seed=3, samples=400)
    assert high - low > 0.5


def test_calc056_quality_momentum_never_allows_execution_and_ranks_symmetrically() -> None:
    from etf_cockpit.signals.quality_momentum import build_quality_momentum_frame
    from tests.test_quality_momentum import _fundamental, _prices

    best = _fundamental("A", "2025-06-30", values=(9, 9, 1, 9, 9), sector="technology")
    best["execution_allowed"] = True
    fundamentals = pd.DataFrame([best, _fundamental("B", "2025-06-30", values=(1, 1, 9, 1, 1), sector="technology"),
                                 _fundamental("C", "2025-06-30", values=(9, 9, 1, 9, 9), sector="technology"),
                                 _fundamental("D", "2025-06-30", values=(1, 1, 9, 1, 1), sector="technology")])
    frame = build_quality_momentum_frame(_prices(), fundamentals, as_of_date=date(2025, 10, 7)).set_index("instrument_id")
    assert not frame["execution_allowed"].astype(bool).any()
    assert frame.loc["C", "quality_score"] == 1.0
    assert frame.loc["D", "quality_score"] == 0.5


def test_new54_cost_income_uses_the_expense_magnitude() -> None:
    from tests.test_gap_705 import CONTEXT, CUTOFF, _by_metric, _row

    from etf_cockpit.analysis.bank_metric_facts import _financial_metric_facts

    rows = [_row("operating_expenses", -400.0), _row("net_interest_income", 800.0), _row("net_fee_income", 150.0), _row("other_operating_income", 50.0)]
    assert _by_metric(_financial_metric_facts(rows, CONTEXT, CUTOFF))["cost_income_ratio"].value == 0.4


def test_new47_evidence_older_than_its_limit_is_stale_to_the_second() -> None:
    from etf_cockpit.analysis.decision.gates import GateDefinition, _evidence_state

    decision = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    gate = GateDefinition("g", ("e",), max_age_days=1)
    assert _evidence_state(gate, (decision - timedelta(hours=47, minutes=59)).isoformat(), decision) == "stale"
    assert _evidence_state(gate, (decision - timedelta(hours=24)).isoformat(), decision) == "fresh"


def test_new48_owner_claim_gate_rejects_a_boolean_share() -> None:
    from etf_cockpit.analysis.decision.gates import owner_claim_gate

    assert owner_claim_gate({"reported_eierbrok": True, "claim_status": "resolved"}).status != "PASS"


def test_new50_opportunity_factor_honours_canonical_ineligibility() -> None:
    from etf_cockpit.analysis.decision.opportunity import _canonical_factor

    signal = {"components": {"momentum": 0.95}, "canonical_score": {"components": [{"key": "momentum", "eligible": False, "raw_metric": 0.95}]}}
    assert _canonical_factor(signal, "momentum") is None
    eligible = {"components": {"momentum": 0.95}, "canonical_score": {"components": [{"key": "momentum", "eligible": True, "raw_metric": 0.1}]}}
    assert _canonical_factor(eligible, "momentum") == 0.95


def test_new59_small_peer_set_gives_no_free_top_n_stability() -> None:
    from etf_cockpit.analysis.fixed_income_screener import _bootstrap_peer_rank

    peers = [Decimal(1), Decimal(2), Decimal(3)]
    stability, _, _ = _bootstrap_peer_rank(Decimal(1), peers, seed=0, instrument_id="X", samples=200, top_n=5)
    assert stability < Decimal("0.5")
    assert _bootstrap_peer_rank(Decimal(3), peers, seed=0, instrument_id="X", samples=200, top_n=5)[0] == 1


def test_calc057_size_band_rejects_bool() -> None:
    from etf_cockpit.analysis.stock_peers import size_band

    assert size_band(True, (0.5, 10.0)) is None


def test_sup12_ambiguous_earnings_releases_fall_back_to_the_periodic_filing() -> None:
    from etf_cockpit.data.earnings_surprise import _receipt

    acceptances = {
        "a1": {"accepted": "2025-07-10T20:00:00+00:00", "filed": "2025-07-10"},
        "a2": {"accepted": "2025-07-30T20:00:00+00:00", "filed": "2025-07-30"},
        "q": {"accepted": "2025-08-05T14:00:00+00:00", "filed": "2025-08-05"},
    }
    quarter = {"end": "2025-06-30", "filed": "2025-08-05", "accn": "q", "known": datetime(2025, 8, 5, 14, tzinfo=UTC)}
    tables = [{"accessionNumber": ["a1", "a2"], "form": ["8-K", "8-K"], "items": ["2.02", "2.02,9.01"]}]
    both_name_the_quarter = {"a1": ("2025-06-30",), "a2": ("2025-06-30",)}  # REAUDIT-004: period evidence per release
    both = _receipt(quarter, tables, acceptances, both_name_the_quarter)  # T-B01: the earliest proving release wins, the count is reported
    assert (both[2], both[3], both[4]) == ("8-K item 2.02", "a1", 2)
    single = [{"accessionNumber": ["a2"], "form": ["8-K"], "items": ["2.02"]}]
    assert _receipt(quarter, single, acceptances, both_name_the_quarter)[3] == "a2"


def test_sup13_us_reaction_uses_the_nyse_session() -> None:
    from etf_cockpit.data.earnings_surprise import _reaction

    days = [d.date().isoformat() for d in pd.bdate_range("2025-06-25", "2025-07-15")]
    columns = ["instrument_id", "date", "known_at", "adjusted_close", "is_adjusted", "currency"]

    def frame(name: str) -> pd.DataFrame:
        return pd.DataFrame([[name, d, d + "T15:30:00Z", 100.0 + i, True, "EUR"] for i, d in enumerate(days)], columns=columns)

    result = _reaction("ZZA", datetime(2025, 7, 7, 17, 0, tzinfo=UTC), True, frame("ZZA"), frame("VWCE"), benchmark_calendar="XNYS")
    assert result["status"] == "available", result
    assert result["inputs"]["t"] == "2025-07-07"


def test_sup15_relative_strength_without_benchmark_is_unavailable() -> None:
    from etf_cockpit.features.feature_pipeline import compute_features

    dates = pd.bdate_range("2025-01-01", periods=150)
    prices = pd.DataFrame({"date": dates, "etf_id": "A", "adjusted_close": [100.0 * 1.001**i for i in range(150)],
                           "close": 1.0, "volume": 1000.0})
    out = compute_features(prices)
    assert out["relative_strength_60d"].isna().all()
    assert out["relative_strength_120d"].isna().all()


def test_new79_nan_utility_is_not_eligible() -> None:
    from etf_cockpit.portfolio.selection_slices import _utility_eligible

    assert _utility_eligible({"utility_score": float("nan"), "asset_family": "etf"}) is False


def _component(raw: object) -> object:
    from etf_cockpit.signals.canonical_scoring import CanonicalComponent

    return CanonicalComponent("quality", raw, "quality", "peer", "src", "official", "fresh", "low", "ok", "x")  # type: ignore[arg-type]


def test_new44a_boolean_raw_metric_is_not_eligible() -> None:
    assert _component(True).eligible is False


def test_new44b_nan_penalty_is_not_swallowed() -> None:
    from dataclasses import replace

    from etf_cockpit.signals.canonical_scoring import _legacy_composite

    parts = [_component(0.8), replace(_component(0.8), key="value")]  # type: ignore[type-var]
    weights = {"quality": 1.0, "value": 1.0}
    assert _legacy_composite(parts, weights, None) == 0.8
    assert _legacy_composite(parts, weights, {"risk": float("nan")}) is None


def test_w2s02_boolean_slot_score_is_rejected() -> None:
    from etf_cockpit.analysis.decision.shadow_run import _opportunity_slot_score

    assessment = {"opportunity_slots": [{"opportunity": "value", "status": "AVAILABLE", "score": True}]}
    assert _opportunity_slot_score(assessment, "value") is None


def test_w2s01_projection_direction_never_overrides_the_registry_shape() -> None:
    from tests.test_decision_stock import DECISION_TIME, FINANCIAL_ADAPTER_CONTRACT, FINANCIAL_ADAPTER_ID, _context, compose_stock_decision

    row = SimpleNamespace(metric="roe", status="available", value=0.12, unit="ratio", direction="lower_is_better", period="FY2026",
                          business_model="bank", source_id="bank-filing-2026", as_of="2026-12-31T00:00:00Z",
                          known_at="2027-02-15T00:00:00Z", confidence=0.9)
    projection = SimpleNamespace(status="available", contract=FINANCIAL_ADAPTER_CONTRACT, instrument_id="BANK",
                                 adapter_id=FINANCIAL_ADAPTER_ID, execution_allowed=False, metrics=(row,))
    context = _context("BANK", sector="financials", issuer_type="bank", business_model="bank")
    result = compose_stock_decision("BANK", context, DECISION_TIME, {"expectations": {}, "valuation": {}}, financial_projection=projection)
    metric_id = "financial:profitability_economic_returns:roe"
    assert result["underwriting_input_evidence"][metric_id]["reason_code"] == "REGISTRY_CONTRACT_MISMATCH"


def test_new68_tied_returns_share_one_quintile() -> None:
    from etf_cockpit.models.cross_sectional_ranker import _quintile_target

    rows = pd.DataFrame({"decision_time": ["2026-01-02T00:00:00Z"] * 5, "fwd_total_21": [0.01] * 5})
    assert _quintile_target(rows, 21).nunique() == 1
