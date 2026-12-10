from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd

from etf_cockpit.analysis.decision import rank_validation as rv
from etf_cockpit.analysis.decision.rank_validation import (
    RankReplayReport,
    RankValidationReport,
    _spearman,
    evaluate_rank_validation,
    load_rank_validation_policy,
    promotion_decision,
    rank_validation_metrics,
    replay_rank_panel,
    route_consumer_rank,
    select_challenger,
)
import etf_cockpit.application.decision_views as decision_views
from etf_cockpit.application.ui_facade import (
    load_opportunity_assessment,
    load_score_metric_history_projection,
)
from etf_cockpit.application.decision_views import route_decision_rank_rows
from etf_cockpit.portfolio.costs import COST_MODEL_ID


def _policy():
    return replace(
        load_rank_validation_policy(),
        holding_period_sessions=2,
        minimum_universe_support=2,
        top_n=1,
        bottom_n=1,
        minimum_decision_dates=2,
        subperiod_count=2,
        minimum_stable_subperiods=2,
        minimum_group_support=1,
    )


def test_rank_validation_keeps_returns_when_rank_ic_is_undefined() -> None:
    rows = pd.DataFrame({
        "decision_time": ["2025-01-02"] * 2 + ["2025-02-03"] * 2,
        "ranker": "QV",
        "instrument_id": ["A", "B"] * 2,
        "score": [2.0, 1.0] * 2,
        "net_return": [0.2, 0.1, -0.4, -0.4],
        "benchmark_net_return": [0.05, 0.05, None, None],
    })
    metrics = rank_validation_metrics(rows, "QV", policy=_policy())
    assert metrics["decision_count"] == 2
    assert metrics["rank_ic_count"] == 1
    assert metrics["status"] == "insufficient_evidence"
    assert math.isclose(metrics["net_return_mean"], -0.10)
    assert math.isclose(metrics["excess_vs_benchmark"], 0.15)


def test_rank_validation_pairs_only_dates_with_complete_comparator_coverage() -> None:
    rows = pd.DataFrame({
        "decision_time": ["2025-01-02"] * 2 + ["2025-02-03"] * 2,
        "ranker": "QV",
        "instrument_id": ["A", "B"] * 2,
        "score": [2.0, 1.0] * 2,
        "net_return": [0.20, 0.10, -0.40, -0.41],
        "benchmark_net_return": [0.05, 0.05, 0.06, None],
        "cash_net_return": [0.01, None, 0.02, 0.02],
        "round_trip_cost_bps": 20.0,
    })
    metrics = rank_validation_metrics(rows, "QV", policy=replace(_policy(), top_n=2))
    assert math.isclose(metrics["excess_vs_benchmark"], 0.10)
    assert math.isclose(metrics["excess_vs_cash"], -0.425)
    assert metrics["benchmark_decision_count"] == metrics["cash_decision_count"] == 1
    assert metrics["investable_long_only"]["same_universe_dates_costs"] is None


def _window_cash_rows(prices, times, holding, net_return=0.0001):
    """A cash table bound to the window of each decision time: entry after the execution delay, exit ``holding`` later."""

    from etf_cockpit.analysis.decision.rank_validation import _window_sessions

    sessions = sorted(set(pd.to_datetime(prices["date"]).dt.date))
    delay = load_rank_validation_policy().execution_delay_sessions
    rows = []
    for text in times:
        entry, target = _window_sessions(sessions, pd.Timestamp(text), delay, holding)
        rows.append({
            "decision_date": text[:10], "net_return": net_return, "forward_window_start": entry.isoformat(),
            "forward_window_end": target.isoformat(), "currency": "EUR", "comparator_id": "cash",
            "return_basis": "simple_total_return",
        })
    return pd.DataFrame(rows)


def _comparator_rows(decision_day, net_return, comparator_id):
    """One comparator row bound to the window of the fixture: entry 2024-01-01, exit two sessions later."""

    return pd.DataFrame([{
        "decision_date": decision_day.isoformat(), "net_return": net_return,
        "forward_window_start": "2024-01-01", "forward_window_end": "2024-01-03",
        "currency": "EUR", "comparator_id": comparator_id, "return_basis": "simple_total_return",
    }])


def _pit_inputs(policy=None):
    cutoff = datetime(2023, 12, 31, 23, 59, 59, tzinfo=timezone.utc)  # entry: the close of the next session, 2024-01-01
    decision_time = cutoff.isoformat().replace("+00:00", "Z")
    decision_day = cutoff.date()
    prior = cutoff - timedelta(days=1)
    evidence_rows = []
    membership_rows = []
    price_rows = []
    cost_rows = []
    for instrument, quality, value, momentum, v3 in (
        ("DELISTED", 0.5, 0.4, 0.3, 0.2),
        ("SURVIVOR", 0.2, 0.6, 0.7, 0.4),
    ):
        membership_rows.append(
            {
                "instrument_id": instrument,
                "valid_from": date(2023, 1, 1),
                "valid_to": None,
                "known_at": prior,
                "snapshot_date": decision_day,
                "snapshot_complete": True,
            }
        )
        evidence_rows.append(
            {
                "instrument_id": instrument,
                "effective_at": prior,
                "known_at": prior,
                "quality_score": quality,
                "value_score": value,
                "momentum_score": momentum,
                "v3_score": v3,
                "sector": "technology",
                "size_bucket": "large",
                "size_value": 1_000_000.0,
            }
        )
        cost_rows.append(
            {
                "instrument_id": instrument,
                "known_at": prior,
                "round_trip_cost_bps": 10.0,
                "cost_model_id": COST_MODEL_ID,
            }
        )
        price_rows.append(
            {
                "instrument_id": instrument,
                "date": decision_day,
                "known_at": cutoff - timedelta(seconds=30),
                "adjusted_close": 100.0,
                "delisted": False,
            }
        )
    evidence_rows.append(
        {
            "instrument_id": "DELISTED",
            "effective_at": cutoff + timedelta(days=1),
            "known_at": cutoff + timedelta(days=1),
            "quality_score": 100.0,
            "value_score": 100.0,
            "momentum_score": 100.0,
            "v3_score": 100.0,
            "sector": "technology",
            "size_bucket": "large",
        }
    )
    membership_rows.append(
        {
            "instrument_id": "ADDED_LATER",
            "valid_from": date(2024, 1, 2),
            "valid_to": None,
            "known_at": cutoff + timedelta(days=1),
            "snapshot_date": date(2024, 1, 2),
            "snapshot_complete": True,
        }
    )
    price_rows.extend(
        {
            "instrument_id": instrument,
            "date": date(2024, 1, 1),
            "known_at": datetime(2024, 1, 1, 23, 59, tzinfo=timezone.utc),
            "adjusted_close": 100.0,
            "delisted": False,
        }
        for instrument in ("DELISTED", "SURVIVOR")
    )
    price_rows.extend(
        [
            {
                "instrument_id": "DELISTED",
                "date": date(2024, 1, 2),
                "known_at": datetime(2024, 1, 2, 23, 59, tzinfo=timezone.utc),
                "adjusted_close": 40.0,
                "delisted": True,
                "delisting_return": -1.0,  # T-K16 (AUD-026.a): only a reported total loss is a verified payoff
            },
            {
                "instrument_id": "SURVIVOR",
                "date": date(2024, 1, 2),
                "known_at": datetime(2024, 1, 2, 23, 59, tzinfo=timezone.utc),
                "adjusted_close": 101.0,
                "delisted": False,
            },
            {
                "instrument_id": "SURVIVOR",
                "date": date(2024, 1, 3),
                "known_at": datetime(2024, 1, 3, 23, 59, tzinfo=timezone.utc),
                "adjusted_close": 102.0,
                "delisted": False,
            },
        ]
    )
    return {
        "evidence": pd.DataFrame(evidence_rows),
        "memberships": pd.DataFrame(membership_rows),
        "prices": pd.DataFrame(price_rows),
        "costs": pd.DataFrame(cost_rows),
        "benchmark_returns": _comparator_rows(decision_day, 0.001, "bench"),
        "cash_returns": _comparator_rows(decision_day, 0.0001, "cash"),
        "decision_times": [decision_time],
        "policy": policy or _policy(),
    }


def _replay(inputs):
    return replay_rank_panel(
        inputs["evidence"],
        inputs["memberships"],
        inputs["prices"],
        inputs["costs"],
        inputs["benchmark_returns"],
        inputs["cash_returns"],
        inputs["decision_times"],
        policy=inputs["policy"],
    )


def _promotion_record():
    # T-E14 (IT-048): a record is valid only at schema_version 2 with the record_id of its other fields.
    body = {
        "schema_version": 2,
        "validation_id": "rankval_test",
        "selected_rank": "balanced_challenger",
        "status": "promoted",
        "reason": "synthetic promotion fixture",
        "rationale": "synthetic validation record for consumer routing",
        "pit_availability": {"complete": True, "coverage_fraction": 1.0},
        "incremental_ic": 0.02,
        "rank_authority": True,
        "execution_allowed": False,
    }
    return _sealed(body)


def _sealed(body):
    digest = hashlib.sha256(rv._canonical_json(body)).hexdigest()
    return {**body, "record_id": "rankpromo_" + digest[:20]}


def test_pit_replay_excludes_post_decision_data_and_keeps_delisted_members() -> None:
    inputs = _pit_inputs()
    replay = _replay(inputs)

    assert replay.status == "complete"
    assert set(replay.rows["instrument_id"]) == {"DELISTED", "SURVIVOR"}
    delisted = replay.rows.loc[
        replay.rows["ranker"].eq("QV") & replay.rows["instrument_id"].eq("DELISTED")
    ].iloc[0]
    assert delisted["score"] == 0.45
    # T-K16 (AUD-026.a): the strict payoff rule holds for every caller; the terminal price (40) is no payoff
    assert delisted["forward_status"] == "available_delisting_return"
    assert delisted["net_return"] == -1.0  # a total loss net of costs
    assert "ADDED_LATER" not in set(replay.rows["instrument_id"])

    inputs["memberships"].loc[:, "snapshot_complete"] = False
    incomplete = _replay(inputs)
    assert incomplete.status == "insufficient_evidence"
    assert incomplete.rows.empty
    assert "dated_membership_snapshot_missing_or_incomplete" in str(
        incomplete.pit_availability["reasons"]
    )


def test_conflicting_latest_rank_evidence_is_insufficient_in_any_input_order() -> None:
    inputs = _pit_inputs()
    duplicate = inputs["evidence"].iloc[[0]].copy()
    duplicate.loc[:, "v3_score"] = 0.99
    evidence = pd.concat([inputs["evidence"], duplicate], ignore_index=True)

    for ordered in (evidence, evidence.iloc[::-1].reset_index(drop=True)):
        replay = _replay(inputs | {"evidence": ordered})
        assert replay.status == "insufficient_evidence"
        assert replay.insufficient_decision_times
        assert "ambiguous_latest_rows" in str(replay.pit_availability["reasons"])


def test_total_loss_delisting_is_minus_one_net_of_costs() -> None:
    inputs = _pit_inputs()
    terminal = inputs["prices"]["instrument_id"].eq("DELISTED") & inputs["prices"]["date"].eq(date(2024, 1, 2))
    inputs["prices"].loc[terminal, "adjusted_close"] = float("nan")
    inputs["prices"].loc[terminal, "delisting_return"] = -1.0

    replay = _replay(inputs)
    total_loss = replay.rows.loc[
        replay.rows["ranker"].eq("QV") & replay.rows["instrument_id"].eq("DELISTED")
    ].iloc[0]
    assert total_loss["forward_status"] == "available_delisting_return"
    assert total_loss["gross_return"] == -1.0
    assert total_loss["net_return"] == -1.0


def test_a_terminal_price_without_a_reported_return_is_no_verified_payoff() -> None:
    # T-K16 (AUD-026.a): a delisted close of 0.0 without a reported return was the second case of the test above
    inputs = _pit_inputs()
    terminal = inputs["prices"]["instrument_id"].eq("DELISTED") & inputs["prices"]["date"].eq(date(2024, 1, 2))
    inputs["prices"].loc[terminal, "adjusted_close"] = 0.0
    inputs["prices"].loc[terminal, "delisting_return"] = float("nan")

    replay = _replay(inputs)
    delisted = replay.rows.loc[replay.rows["ranker"].eq("QV") & replay.rows["instrument_id"].eq("DELISTED")].iloc[0]
    assert replay.status == "insufficient_evidence"
    assert delisted["forward_status"] == "delisting_terminal_payoff_unverified" and pd.isna(delisted["net_return"])


def test_rank_ic_and_top_minus_bottom_spread_use_net_forward_returns() -> None:
    # T-E08 (IT-015): a t value needs at least 9 values after the stride; 12 decisions with a 1-session holding period
    # (was 4 decisions at 2 sessions).
    rows = []
    for day_number in range(12):
        decision_time = datetime(2024, 1, day_number + 1, tzinfo=timezone.utc).isoformat()
        for instrument_number in range(20):
            score = float(instrument_number)
            rows.append(
                {
                    "decision_time": decision_time,
                    "instrument_id": f"ETF_{instrument_number:02d}",
                    "ranker": "balanced_challenger",
                    "score": score,
                    "net_return": score * (0.001 + day_number / 10_000.0),
                    "benchmark_net_return": 0.004,
                    "cash_net_return": 0.0001,
                    "sector": f"sector_{instrument_number % 4}",
                    "size_bucket": f"size_{instrument_number % 4}",
                }
            )

    metrics = rank_validation_metrics(
        pd.DataFrame(rows), "balanced_challenger", policy=replace(_policy(), holding_period_sessions=1)
    )
    assert metrics["rank_ic_mean"] == 1.0
    assert metrics["top_minus_bottom_mean"] > 0.0
    assert metrics["top_minus_bottom_t"] is not None
    assert metrics["decile_monotonicity_fraction"] == 1.0
    assert metrics["quintile_monotonicity_fraction"] == 1.0
    assert metrics["sector_neutral"]["status"] == "available"
    assert metrics["size_neutral"]["status"] == "available"


def test_sector_and_size_neutral_spreads_match_group_weights() -> None:
    rows = []
    for instrument, score, sector, size_bucket, net_return in (
        ("A1", 30.0, "A", "A", 0.10),
        ("A2", 15.0, "A", "A", 0.10),
        ("A3", 15.0, "A", "A", 0.10),
        ("B1", 25.0, "B", "B", -0.10),
        ("B2", 25.0, "B", "B", -0.10),
        ("B3", 10.0, "B", "B", -0.10),
    ):
        rows.append(
            {
                "decision_time": "2024-01-01T23:59:59Z",
                "instrument_id": instrument,
                "ranker": "balanced_challenger",
                "score": score,
                "net_return": net_return,
                "benchmark_net_return": 0.0,
                "cash_net_return": 0.0,
                "sector": sector,
                "size_bucket": size_bucket,
            }
        )

    metrics = rank_validation_metrics(pd.DataFrame(rows), "balanced_challenger", policy=_policy())

    assert abs(metrics["sector_neutral"]["top_minus_bottom_mean"]) < 1e-12
    assert abs(metrics["size_neutral"]["top_minus_bottom_mean"]) < 1e-12


def test_spearman_equals_pandas_on_ties_nan_constant_and_short_series() -> None:
    rng = np.random.default_rng(7)
    cases = [
        ([3.0, 1.0, 2.0, 2.0, 5.0, 1.0], [0.1, 0.4, -0.2, 0.3, 0.3, 0.0]),  # ties on both sides
        ([1.0, None, 3.0, 4.0, 2.0, 6.0], [2.0, 1.0, None, 8.0, 3.0, 1.0]),  # NaN: pairwise-complete rows only
        ([2.0, 2.0, 2.0, 2.0], [1.0, 3.0, 2.0, 4.0]),  # constant side
        ([1.0, 2.0, 3.0], [None, 5.0, None]),  # one complete row
        ([], []),
        *((rng.integers(0, 9, 300).astype(float), rng.normal(size=300)) for _ in range(3)),
    ]
    for left, right in cases:
        left, right = pd.Series(left, dtype=float), pd.Series(right, dtype=float)
        expected = left.corr(right, method="spearman")
        result = _spearman(left, right)
        assert (math.isnan(result) and math.isnan(expected)) or abs(result - expected) <= 1e-12, (left, right)


def test_rank_ic_does_not_load_scipy_stats_in_a_fresh_interpreter() -> None:
    # pandas' Series.corr(method="spearman") imports scipy.stats: seconds per rank-validation process.
    code = (
        "import sys\n"
        "import pandas as pd\n"
        "import etf_cockpit.application.rank_validation_service\n"
        "from etf_cockpit.analysis.decision.rank_validation import rank_validation_metrics\n"
        "rows = pd.DataFrame([{'decision_time': f'2024-01-0{day}T23:59:59Z', 'instrument_id': f'E{item:02d}',\n"
        "    'ranker': 'R', 'score': float(item), 'net_return': (item % 7 - day) / 100.0, 'sector': f's{item % 4}',\n"
        "    'size_bucket': f'z{item % 4}'} for day in (1, 2) for item in range(20)])\n"
        "metrics = rank_validation_metrics(rows, 'R')\n"
        "assert metrics['decision_count'] == 2 and metrics['sector_neutral']['status'] == 'available', metrics\n"
        "print('scipy.stats' in sys.modules)\n"
    )
    repo_root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        env=os.environ | {"PYTHONPATH": str(repo_root / "src")},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"


def test_promotion_rejects_challenger_below_t_haircut() -> None:
    # T-E06 (IT-045): QV replaces v3 only with a positive paired bound, so the holdout has 12 periods with
    # a ranker-specific wiggle around each mean (a constant difference has no variance and no bound).
    dates = [f"2024-01-{day:02d}T23:59:59Z" for day in range(1, 13)]

    def metrics(mean, ic_t, spread_t, phase=0.0):
        return {
            "status": "available",
            "net_return_mean": mean,
            "rank_ic_mean": 0.1,
            "rank_ic_t": ic_t,
            "top_minus_bottom_t": spread_t,
            "per_decision": [
                {
                    "decision_time": item,
                    "top_net_return": mean + 0.002 * math.sin(index + phase),
                    "top_minus_bottom": 0.01,
                }
                for index, item in enumerate(dates)
            ],
        }

    report = RankValidationReport(
        validation_id="rankval_t_haircut",
        status="available",
        development={
            "QV": metrics(0.01, 4.0, 4.0),
            "QVM": metrics(0.015, 4.0, 4.0),
            "balanced_challenger": metrics(0.02, 4.0, 4.0),
        },
        holdout={
            "QV": metrics(0.02, 2.0, 2.0, 1.0),
            "QVM": metrics(0.025, 2.0, 2.0, 2.0),
            "v3": metrics(0.01, 2.0, 2.0, 3.0),
            "balanced_challenger": metrics(0.04, 2.99, 2.5, 4.0),
        },
        holdout_decision_times=tuple(dates),
        walk_forward_splits=pd.DataFrame(),
        pit_availability={"complete": True, "coverage_fraction": 1.0},
        replay_config_hashes={"decision_cutover_v1": "frozen"},
    )

    record = promotion_decision(
        report,
        "balanced_challenger",
        rationale="holdout gate fixture",
        policy=_policy(),
    )
    assert record["selected_rank"] == "QV"
    assert record["status"] == "baseline_champion"
    assert "t haircut" in record["reason"]


def test_holdout_is_untouched_by_challenger_selection() -> None:
    development = {
        "QV": {"status": "available", "net_return_mean": 0.01},
        "QVM": {"status": "available", "net_return_mean": 0.015},
        "balanced_challenger": {"status": "available", "net_return_mean": 0.02},
    }
    holdout = {
        "QV": {"status": "available", "net_return_mean": 0.01},
        "QVM": {"status": "available", "net_return_mean": 0.015},
        "balanced_challenger": {"status": "available", "net_return_mean": -0.5},
        "other_challenger": {"status": "available", "net_return_mean": 100.0},
    }
    report = RankValidationReport(
        validation_id="rankval_holdout_isolation",
        status="available",
        development=development,
        holdout=holdout,
        holdout_decision_times=("2024-02-01T23:59:59Z",),
        walk_forward_splits=pd.DataFrame(),
        pit_availability={"complete": True, "coverage_fraction": 1.0},
        replay_config_hashes={},
    )
    before = json.dumps(report.holdout, sort_keys=True)

    selected = select_challenger(report)

    assert selected == "balanced_challenger"
    assert json.dumps(report.holdout, sort_keys=True) == before


def test_promotion_requires_the_development_selected_challenger() -> None:
    # T-E06 (IT-045): 12 holdout periods with a ranker-specific wiggle, so that QV beats v3 on a paired bound.
    dates = [f"2024-02-{day:02d}T23:59:59Z" for day in range(1, 13)]

    def metrics(mean, phase=0.0):
        return {
            "status": "available",
            "net_return_mean": mean,
            "rank_ic_mean": 0.2,
            "rank_ic_t": 10.0,
            "top_minus_bottom_t": 10.0,
            "per_decision": [
                {"decision_time": item, "top_net_return": mean + 0.001 * math.sin(index + phase), "top_minus_bottom": 0.1}
                for index, item in enumerate(dates)
            ],
        }

    report = RankValidationReport(
        validation_id="rankval_development_selection_gate",
        status="available",
        development={
            "QV": metrics(0.01),
            "QVM": metrics(0.02),
            "balanced_challenger": metrics(0.03),
            "other_challenger": metrics(0.015),
        },
        holdout={
            "QV": metrics(0.01, 1.0),
            "QVM": metrics(0.02, 2.0),
            "v3": metrics(0.005, 3.0),
            "other_challenger": metrics(0.2, 4.0),
        },
        holdout_decision_times=tuple(dates),
        walk_forward_splits=pd.DataFrame(),
        pit_availability={"complete": True, "coverage_fraction": 1.0},
        replay_config_hashes={},
    )

    record = promotion_decision(
        report,
        "other_challenger",
        rationale="holdout metrics must not bypass development selection",
        policy=_policy(),
    )

    assert select_challenger(report) == "balanced_challenger"
    assert record["selected_rank"] != "other_challenger"
    assert record["status"] != "promoted"
    assert "development-only" in record["reason"]


def test_development_excludes_overlapping_outcomes_and_rejects_nonterminal_holdout() -> None:
    dates = [date(2024, 1, day) for day in range(1, 11)]
    rankers = ("QV", "QVM", "v3", "balanced_challenger")
    scores = (30.0, 15.0, 15.0, 25.0, 25.0, 10.0)
    rows = []
    for day in dates:
        decision_time = datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=timezone.utc)
        for ranker in rankers:
            for index, score in enumerate(scores):
                sector = "A" if index < 3 else "B"
                rows.append(
                    {
                        "decision_time": decision_time.isoformat().replace("+00:00", "Z"),
                        "decision_date": day.isoformat(),
                        "instrument_id": f"{sector}{index % 3}",
                        "ranker": ranker,
                        "score": score,
                        "net_return": 0.1 if sector == "A" else -0.1,
                        "benchmark_net_return": 0.001,
                        "cash_net_return": 0.0001,
                        "sector": sector,
                        "size_bucket": sector,
                        "forward_window_end": (
                            date(2024, 1, 10).isoformat()
                            if day == date(2024, 1, 9)
                            else (day + timedelta(days=1)).isoformat()
                        ),
                    }
                )
    replay = RankReplayReport(
        rows=pd.DataFrame(rows),
        status="complete",
        insufficient_decision_times=(),
        config_hashes={},
        config_versions={},
        pit_availability={"complete": True, "coverage_fraction": 1.0},
    )

    report = evaluate_rank_validation(
        replay,
        holdout_decision_times=["2024-01-10T23:59:59Z"],
        policy=_policy(),
    )
    development_times = {
        item["decision_time"] for item in report.development["balanced_challenger"]["per_decision"]
    }
    assert "2024-01-09T23:59:59Z" not in development_times
    assert "2024-01-08T23:59:59Z" in development_times

    nonterminal = evaluate_rank_validation(
        replay,
        holdout_decision_times=["2024-01-08T23:59:59Z"],
        policy=_policy(),
    )
    assert nonterminal.status == "insufficient_evidence"
    assert "terminal" in nonterminal.reason


def test_cutover_routes_facade_consumers_and_preserves_v3_replay(tmp_path, monkeypatch) -> None:
    promotion = _promotion_record()
    scores = {"balanced_challenger": 0.9, "v3": 0.3}
    screen = route_decision_rank_rows(
        pd.DataFrame(
            [
                {
                    "instrument_id": "ACME",
                    "score": 0.3,
                    "rank_score__balanced_challenger": 0.9,
                    "rank_score__v3": 0.3,
                }
            ]
        ),
        "screener",
        promotion_record=promotion,
        cutover_enabled=True,
    )
    assert screen.iloc[0]["score"] == 0.9
    assert screen.iloc[0]["v3_replay_score"] == 0.3

    history_columns = (
        "run_id", "instrument_id", "component_group", "component_name", "source_id",
        "raw_metric_value", "normalised_score_10", "score_available", "na_reason",
        "source_dataset", "as_of_date", "freshness_status", "authority_label",
        "formula_version", "formula_checksum", "source_vintage_hash", "execution_allowed",
    )
    history = pd.DataFrame(
        [{column: "evidence" for column in history_columns}]
    )
    history["instrument_id"] = "ACME"
    history["raw_metric_value"] = 1.0
    history["normalised_score_10"] = 8.0
    monkeypatch.setattr(decision_views, "LOG_DIR", tmp_path)
    missing_rank_evidence = load_score_metric_history_projection(
        "ACME",
        frame=history,
        promotion_record=promotion,
        cutover_enabled=True,
    )
    assert missing_rank_evidence["status"] == "unavailable"
    assert missing_rank_evidence["reason_code"] == "rank_evidence_unavailable"
    assert missing_rank_evidence["rank_evidence_reason"] == "opportunity_result_unavailable"
    projection = load_score_metric_history_projection(
        "ACME",
        frame=history,
        rank_scores=scores,
        promotion_record=promotion,
        cutover_enabled=True,
    )
    assert projection["active_ranker"] == "balanced_challenger"
    assert projection["active_rank_score"] == 0.9
    assert projection["v3_replay_score"] == 0.3

    artifact = {
        "schema_version": 1,
        "artifact_version": "decision-opportunity-shadow-v1",
        "run_id": "run-test",
        "decision_time": "2024-01-01T23:59:59Z",
        "config_hashes": {"decision_domains_v1": "frozen"},
        "execution_allowed": False,
        "results": [
            {
                "instrument": "ACME",
                "execution_allowed": False,
                "benchmark_rankers": [
                    {"ranker": "balanced_challenger", "score": 0.9},
                    {"ranker": "v3", "score": 0.3},
                ],
            }
        ],
    }
    (tmp_path / "decision_opportunity_run-test.json").write_text(
        json.dumps(artifact), encoding="utf-8"
    )
    detail = load_opportunity_assessment(
        "ACME",
        artifact_directory=tmp_path,
        promotion_record=promotion,
        cutover_enabled=True,
    )
    assert detail["active_ranker"] == "balanced_challenger"
    assert detail["active_rank_score"] == 0.9
    assert detail["v3_replay_score"] == 0.3
    stored_projection = load_score_metric_history_projection(
        "ACME",
        frame=history,
        promotion_record=promotion,
        cutover_enabled=True,
    )
    assert stored_projection["active_ranker"] == "balanced_challenger"
    assert stored_projection["active_rank_score"] == 0.9

    inputs = _pit_inputs()
    first = _replay(inputs)
    second = _replay(inputs)
    first_v3 = first.rows.loc[first.rows["ranker"].eq("v3"), "score"].tolist()
    second_v3 = second.rows.loc[second.rows["ranker"].eq("v3"), "score"].tolist()
    assert first_v3 == [0.2, 0.4]
    assert second_v3 == [0.2, 0.4]
    for consumer in ("screener", "score_history", "instrument_detail"):
        route = route_consumer_rank(
            consumer,
            scores,
            promotion_record=promotion,
            cutover_enabled=True,
        )
        assert route["ranker"] == "balanced_challenger"
        assert route["v3_replay_score"] == 0.3


def test_default_off_keeps_all_consumers_on_v3() -> None:
    promotion = _promotion_record()
    for consumer in ("screener", "score_history", "instrument_detail"):
        route = route_consumer_rank(
            consumer,
            {"balanced_challenger": 0.9, "v3": 0.3},
            promotion_record=promotion,
        )
        assert route["ranker"] == "v3"
        assert route["rank_score"] == 0.3
        assert route["cutover_active"] is False

    fallback = {key: value for key, value in promotion.items() if key != "record_id"}
    fallback.update(
        status="stay_on_v3",
        selected_rank="v3",
        rank_authority=False,
        reason="QV failed against v3 on holdout",
    )
    fallback = _sealed(fallback)  # T-E14 (IT-048): the record_id follows the changed fields
    recorded = route_consumer_rank(
        "instrument_detail",
        {"v3": 0.3, "QV": 0.2},
        promotion_record=fallback,
        cutover_enabled=True,
    )
    assert recorded["ranker"] == "v3"
    assert "QV failed against v3" in recorded["reason"]


def _shadow_fy(i: int, year: int, bonus: float = 0.0) -> dict[str, float]:
    t = year - 2021
    revenue = 1500.0 + 100.0 * i + t * 30.0 * (i - 2)
    return {
        "revenue": revenue,
        "gross_profit": revenue * (0.25 + 0.03 * i) + t * 4.0 * (3 - i) + bonus,
        "net_income_parent": 100.0 + 15.0 * i + t * 5.0 * (i - 2),
        "cfo": 120.0 + 10.0 * i + t * 7.0 * (2 - i),
        "dividends_paid": 20.0 + 3.0 * i,
        "gross_buybacks": 10.0 * (i % 3),
        "share_issuance": 4.0 * (i % 2),
        "total_assets": 2000.0 + 120.0 * i + t * (60.0 + 40.0 * (i % 3)),
        "ib_debt": 500.0 + 30.0 * i - t * 10.0 * (i - 2),
        "current_assets": 800.0 + 20.0 * i + t * 15.0 * (i - 1),
        "current_liabilities": 500.0 + 10.0 * i,
        "shares_outstanding": 100.0 * (1.0 + 0.01 * t * (i - 2)),
    }


def _shadow_periods() -> pd.DataFrame:
    rows = []
    for i in range(6):
        versions = ((2021, "2022-02-15", 0.0), (2022, "2023-02-15", 0.0), (2023, "2024-02-15", 0.0), (2023, "2024-09-02", 300.0))
        for year, known, bonus in versions:  # the last version restates FY2023 after the early cut-offs
            rows.append({
                "instrument_id": f"I{i}", "period_end": f"{year}-12-31", "period_type": "FY", "fiscal_year": year,
                "currency": "EUR", "source": "sec_edgar", "source_ref": f"acc-{i}-{year}",
                "known_at": f"{known}T12:00:00Z", **_shadow_fy(i, year, bonus),
            })
            rows.append({  # the filing's reported share count, the only source market capitalisation accepts
                "instrument_id": f"I{i}", "period_end": known, "period_type": "SHARES", "fiscal_year": year,
                "currency": "EUR", "source": "sec_dei", "source_ref": f"dei-{i}-{known}",
                "known_at": f"{known}T12:00:00Z", "available_at": f"{known}T12:00:00Z",
                "shares_outstanding": _shadow_fy(i, year)["shares_outstanding"],
            })
    from etf_cockpit.data.stock_fundamentals import PERIOD_COLUMNS

    return pd.DataFrame(rows).reindex(columns=PERIOD_COLUMNS)  # the store always carries every column


def test_shadow_quality_value_challengers_use_known_versions_and_leave_v3_untouched(tmp_path, monkeypatch) -> None:
    import math

    import etf_cockpit.application.rank_validation_service as service
    from etf_cockpit.analysis.decision.rank_validation import attach_fundamental_evidence, window_decision_times

    monkeypatch.setattr(service, "load_rank_validation_policy", lambda: replace(_policy(), holding_period_sessions=20))
    # T-A03 (VAL-04): split evidence starts at the first stored bar, so one bar before the FY2022 year-end keeps the
    # dilution of FY2022 -> FY2023 evidenced (the 520 later sessions are unchanged).
    days = [day.date().isoformat() for day in pd.bdate_range("2022-12-30", periods=521)]
    prices = pd.DataFrame([
        {
            "instrument_id": f"I{i}", "date": day, "known_at": f"{day}T23:59:59Z", "currency": "EUR",
            "adjusted_close": close, "close": close, "stock_splits": 0.0, "actions_evidenced": True,
        }
        for i in range(6)
        for t, day in enumerate(days)
        for close in [100.0 * math.exp(0.0004 * (i + 1) * t + 0.03 * math.sin(t / (4.0 + i)))]
    ])
    times, _ = window_decision_times(prices, 1, step_sessions=20, holding_period_sessions=20, execution_delay_sessions=1)
    prices.to_parquet(tmp_path / "prices.parquet")
    pd.DataFrame([
        {"instrument_id": f"I{i}", "valid_from": "2022-01-01", "valid_to": None, "known_at": f"{day}T00:00:00Z",
         "snapshot_date": day, "snapshot_complete": True}
        for i in range(6) for day in days
    ]).to_csv(tmp_path / "membership.csv", index=False)
    pd.DataFrame([
        {"instrument_id": f"I{i}", "known_at": "2023-01-01T00:00:00Z", "round_trip_cost_bps": 10.0, "cost_model_id": COST_MODEL_ID}
        for i in range(6)
    ]).to_csv(tmp_path / "costs.csv", index=False)
    _window_cash_rows(prices, times, 20).to_csv(tmp_path / "cash.csv", index=False)
    pd.DataFrame([
        {"instrument_id": f"I{i}", "effective_at": "2023-01-01", "known_at": "2023-01-01T00:00:00Z",
         "quality_score": 0.1 * i, "value_score": 0.5 - 0.05 * i, "v3_score": 0.3 + 0.07 * ((i * 5) % 6)}
        for i in range(6)
    ]).to_csv(tmp_path / "fundamentals.csv", index=False)
    with_store, without_store = tmp_path / "with_store", tmp_path / "without_store"
    (with_store / "data" / "clean").mkdir(parents=True)
    (without_store / "data" / "clean").mkdir(parents=True)
    _shadow_periods().to_parquet(with_store / "data" / "clean" / "stock_fundamentals.parquet")

    def sections(root):
        report = service.build_rank_validation_report(
            root=root, years=(1,), benchmark_id="I0", prices_path=tmp_path / "prices.parquet",
            membership_path=tmp_path / "membership.csv", costs_path=tmp_path / "costs.csv",
            cash_path=tmp_path / "cash.csv", fundamentals_path=tmp_path / "fundamentals.csv",
        )
        return report["windows"][0]["sections"]

    shadowed, plain = sections(with_store), sections(without_store)
    names = {
        "gross_profitability", "sloan_accruals_neg", "net_share_issuance_neg", "piotroski_f",
        "asset_growth_neg", "shareholder_yield", "quality_v2",
    }
    shadow = shadowed["shadow_quality_value"]
    for part in ("development", "holdout"):  # out-of-sample dates only: walk-forward test folds and the terminal holdout
        assert set(shadow[part]) == names
    for name in names:
        assert math.isfinite(shadow["development"][name]["rank_ic_mean"]), name
        assert math.isfinite(shadow["development"][name]["top_minus_bottom_mean"]), name
        # T-E05b (IT-046): a challenger that was not selected on development has a sealed holdout (was: metrics)
        assert shadow["holdout"][name]["status"] == "sealed" and shadow["holdout"][name]["reason"] == "holdout_not_released", name
        assert "rank_ic_mean" not in shadow["holdout"][name], name
    assert set(shadow["holdout_decision_times"]) <= set(times)
    assert shadow["valuation_basis"]["shareholder_yield"].startswith("filing_version_price")  # FINAL-08: the vintage is stated
    assert plain["shadow_quality_value"]["status"] == "unavailable"  # empty period store: stated, never filled
    assert names.isdisjoint(shadowed["fundamental_factors"]["development"])  # shadow rankers never enter promotion selection
    for label in ("price_factors", "fundamental_factors"):  # v3 and the other rankers are identical with and without the run
        assert json.dumps(shadowed[label], sort_keys=True, default=str) == json.dumps(plain[label], sort_keys=True, default=str)

    rows = service._shadow_rows(with_store, prices)
    cutoffs = pd.DataFrame([
        {"instrument_id": "I0", "effective_at": text, "known_at": text}
        for text in ("2024-08-15T23:59:59Z", "2024-10-01T23:59:59Z")
    ])
    attached = attach_fundamental_evidence(cutoffs, rows, score_columns=sorted(names - {"quality_v2"}))
    fy, before = _shadow_fy(0, 2023), _shadow_fy(0, 2022)
    expected = {  # hand values for I0; "_neg" columns carry the negated metric
        "gross_profitability": [fy["gross_profit"] / fy["total_assets"], (fy["gross_profit"] + 300.0) / fy["total_assets"]],
        "sloan_accruals_neg": [-(fy["net_income_parent"] - fy["cfo"]) / ((fy["total_assets"] + before["total_assets"]) / 2.0)] * 2,
        "net_share_issuance_neg": [-(fy["shares_outstanding"] / before["shares_outstanding"] - 1.0)] * 2,
        "asset_growth_neg": [-(fy["total_assets"] / before["total_assets"] - 1.0)] * 2,
    }
    for column, values in expected.items():  # the 2024-09-02 restatement is attached only to the later cut-off
        assert all(math.isclose(got, want, rel_tol=1e-9) for got, want in zip(attached[column], values)), (column, list(attached[column]), values)
