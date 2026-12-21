"""Remediation 2026-12-09, lane WP12: signal input domain, scoring policy pins."""

from __future__ import annotations

import numpy as np
import pytest


def _legacy(total_score, **scalars):
    from etf_cockpit.core.config import load_config
    from etf_cockpit.signals.actions import preliminary_action

    options = {"confidence": 1.0, "current_weight": 0.0, "drift": 0.0, "hard_band": 0.05, "trend_200": 0.0, **scalars}
    return preliminary_action(load_config(), total_score=total_score, **options)


# ----- C09-1 (T-C09, REAUDIT-010, FC-03): the legacy total score is in [-1, 1] ----------------------

@pytest.mark.parametrize("value", [100, -1.5, 1.0000001, True, "0.5", float("nan")])
def test_c09_1_out_of_domain_total_score_holds(value: object) -> None:
    assert _legacy(value) == "hold"
    # A context in which an unbounded low score would sell.
    assert _legacy(value, current_weight=0.5, trend_200=-1.0) == "hold"


def test_c09_1_boundaries_are_valid() -> None:
    assert _legacy(1.0) == "buy"
    assert _legacy(-1.0, current_weight=0.5, trend_200=-1.0) == "sell"


# ----- A15-5 (T-A15b, CONSOL-054): the number parser rejects input that overflows a float -----------

def test_a15_5_number_parser_rejects_overflowing_input() -> None:
    from fractions import Fraction

    from etf_cockpit.signals.actions import _number

    assert _number(10**400) is None
    assert _number(Fraction(10**400)) is None
    assert _number(10**300) == 1e300  # still representable
    assert _legacy(0.9, confidence=10**400) == "hold"


# ----- T-C02b: three scoring policies are stated and pinned (no value changes) -----------------------

def test_c02_5_statement_coverage_counts_periods_not_metric_completeness() -> None:
    """IT-018 pin: five FY periods with revenue meet the annual target; ROIC still counts one complete year."""
    from datetime import datetime, timezone

    from etf_cockpit.analysis import stock_metrics as sm
    from etf_cockpit.analysis.stock_evidence import MarketInputs, _Builder
    from etf_cockpit.data.stock_fundamentals import load_stock_config
    from etf_cockpit.data.statement_normalisation import normalise_statement_facts, statement_coverage
    from tests.test_statement_normalisation import _fact

    frame = normalise_statement_facts([
        _fact("revenue", 100.0 + year, start=f"{year}-01-01", end=f"{year}-12-31", filed=f"{year + 1}-02-10")
        for year in range(2020, 2025)
    ])
    coverage = statement_coverage(frame)
    assert coverage["annual_periods"] == 5
    assert coverage["annual_target_met"] is True

    utc = timezone.utc
    invested_capital = {"ebit": 20.0, "income_tax": 4.5, "pretax_income": 18.0, "equity_parent": 100.0,
                        "ib_debt": 10.0, "cash_sti": 5.0}
    periods = [
        sm.Period(datetime(year, 12, 31).date(), "FY", datetime(year + 1, 2, 10, tzinfo=utc), "EUR", "sec_edgar",
                  {"revenue": 100.0 + year, **(invested_capital if year == 2024 else {})})
        for year in range(2020, 2025)
    ]
    builder = _Builder("T", periods, datetime(2026, 10, 12, tzinfo=utc), MarketInputs(), None, load_stock_config(), None, None)
    assert builder._observations("roic") == 1


def test_c02_6_support_gate_is_a_minimum_cross_section_size() -> None:
    """IT-023 pin: with the shipped minimums (5), four utility-complete rows of five give no selection."""
    from etf_cockpit.portfolio.top_n_selection import build_selection_run, load_selection_policy
    from tests.test_top_n_selection import DECISION_TIME, _candidate

    policy = load_selection_policy()
    assert policy.minimum_raw_support == 5 and policy.minimum_effective_support == 5
    candidates = [_candidate(f"bond-{index}", "bond", common=(0.5 + index / 100, 0.2, 0.5, 0.5, 0.2, 0.8)) for index in range(4)]
    incomplete = _candidate("bond-4", "bond")
    candidates.append(type(incomplete)(**{**incomplete.__dict__, "liquidity": None}))
    run = build_selection_run(
        candidates, decision_time=DECISION_TIME, policy=policy,
        portfolio_snapshot={"portfolio_id": "portfolio-test", "snapshot_id": "snapshot-1", "as_of": DECISION_TIME},
    )
    assert run.selected_ids == ()
    rows = {row["instrument_id"]: row for row in run.candidate_table}
    assert all(rows[f"bond-{index}"]["why_not"] == ("cross_asset_sample_support_below_minimum",) for index in range(4))
    assert rows["bond-4"]["why_not"][0].startswith("common_utility_input_unavailable")


def _score_component(key: str, raw: float, *, status: str = "ok"):
    from etf_cockpit.signals.canonical_scoring import CanonicalComponent

    return CanonicalComponent(
        key=key, raw_metric=raw, score_role="attractiveness", peer_group="synthetic", source_id=f"source:{key}",
        source_authority="vendor_unofficial", freshness_status="ok", uncertainty="low", status=status, explanation=key,
    )


def test_c02_9_group_score_is_renormalised_over_eligible_components() -> None:
    """IT-039 pin: an ineligible component leaves the denominator; coverage and the warning carry the loss."""
    from etf_cockpit.signals.canonical_scoring import ScorePolicy, build_canonical_score

    keys = ("a", "b", "c", "d", "e")
    policy = ScorePolicy(
        formula_version="synthetic", formula_checksum="0" * 64, horizon="h", asset_type="ETF",
        groups={"attractiveness": {key: 0.2 for key in keys}, "expected_return": {}, "risk_implementation": {}},
    )
    raws = (0.8, 0.6, 0.6, 0.4, -0.6)
    components = [_score_component(key, raw, status="ok" if key != "e" else "missing") for key, raw in zip(keys, raws)]
    score = build_canonical_score(instrument_id="X", asset_type="ETF", decision_time="2026-10-01", components=components, policy=policy)
    assert score.attractiveness_10 == 8.0
    assert score.coverage == pytest.approx(0.8)
    assert "attractiveness_coverage:0.800" in score.warnings


def test_c05_5_confidence_index_is_a_coverage_scaled_mean_of_evidence_products() -> None:
    """IT-040 pin: 10 * mean(authority * freshness * uncertainty) * coverage; equal count of components."""
    from dataclasses import replace

    from etf_cockpit.signals.canonical_scoring import _confidence_score

    strong = replace(_score_component("strong", 0.5), source_authority="official_regulator")  # 1.0 * 1.0 * 1.0
    weak = replace(_score_component("weak", 0.5), source_authority="vendor_verified",
                   freshness_status="aging", uncertainty="high")  # 0.8 * 0.5 * 0.5 = 0.2
    assert _confidence_score([strong, weak], 1.0) == 6.0
    assert _confidence_score([strong, weak], 0.5) == 3.0


# ----- F07-5 (T-F07b, CONSOL-055): the implied target weight is inside [0, 1] -------------------------

@pytest.mark.parametrize("scalars", [
    {"current_weight": -0.2, "drift": -0.3},   # negative weight
    {"current_weight": 1.4, "drift": 0.0},     # leverage
    {"current_weight": 0.9, "drift": -0.3},    # implied target 1.2
])
def test_f07_5_out_of_domain_portfolio_state_holds(scalars: dict) -> None:
    assert _legacy(0.9, **scalars) == "hold"


def test_f07_5_valid_state_keeps_the_present_action() -> None:
    assert _legacy(0.9, current_weight=0.3, drift=-0.1) == "add"


# ----- F08 (T-F08, CONSOL-056): the exit rule is tested before the drift trim ------------------------

def _distribution(**scalars):
    from etf_cockpit.core.config import load_config
    from etf_cockpit.signals.actions import preliminary_action

    distribution = {"attractiveness": 0.2, "risk_implementation": 0.2, "expected_return": 0.2, "forecast_weight": 1.0,
                    "evidence_confidence": 0.9, "coverage": 0.9}
    options = {"confidence": 0.9, "current_weight": 0.3, "drift": 0.10, "hard_band": 0.05, "trend_200": -1.0, **scalars}
    return preliminary_action(load_config(), score_distribution=distribution, **options)


def test_f08_1_distribution_path_exit_before_trim() -> None:
    assert _distribution() == "sell"


# Drift 0.5 needs weight >= 0.5: a smaller weight implies a negative target and holds (T-F07b).
@pytest.mark.parametrize(("drift", "weight"), [(0.0, 0.3), (0.04, 0.3), (0.06, 0.3), (0.5, 0.6)])
def test_f08_2_distribution_path_sells_at_any_drift(drift: float, weight: float) -> None:
    assert _distribution(drift=drift, current_weight=weight) == "sell"


def test_f08_3_legacy_path_exit_before_trim() -> None:
    assert _legacy(-0.9, confidence=0.9, current_weight=0.3, drift=0.10, trend_200=-1.0) == "sell"


def test_f08_4_unchanged_cases_still_trim() -> None:
    assert _distribution(trend_200=1.0) == "trim"
    assert _distribution(confidence=0.6) == "trim"
    assert _legacy(-0.9, confidence=0.9, current_weight=0.3, drift=0.10, trend_200=1.0) == "trim"
