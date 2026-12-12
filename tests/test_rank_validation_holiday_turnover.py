"""Rank validation: a window that starts or ends on a session without a close of the instrument (an exchange holiday)
uses the nearest own close inside the window; the top-N net return charges costs on the traded weight only."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pandas as pd
import pytest

from etf_cockpit.analysis.decision import rank_validation as rv
from etf_cockpit.analysis.decision.rank_validation import load_rank_validation_policy, rank_validation_metrics


def _prices(days: list[date], closes: list[float]) -> pd.DataFrame:
    return pd.DataFrame({
        "instrument_id": "A", "date": days, "adjusted_close": closes,
        "known_at": [pd.Timestamp(day).tz_localize("UTC") + pd.Timedelta(hours=22) for day in days],
    })


def test_window_on_a_holiday_uses_the_nearest_own_close() -> None:
    # 2024-01-15 (Martin Luther King Day) and 2024-02-19 (Presidents' Day): no US close
    days = [date(2024, 1, 12), date(2024, 1, 16), date(2024, 2, 16), date(2024, 2, 20)]
    rows = _prices(days, [100.0, 101.0, 110.0, 111.0])
    cutoff = pd.Timestamp("2024-01-12T23:59:59Z")
    expected = [(110.0 / 101.0 - 1.0, "available_session_shifted")]
    assert rv._forward_returns(rows, [cutoff], [date(2024, 2, 19)], entries=[date(2024, 1, 15)]) == expected
    # the revision-aware path gives the same outcome
    assert rv._forward_returns(rows, [cutoff], [date(2024, 2, 19)], entries=[date(2024, 1, 15)],
                               outcome_known_by=pd.Timestamp("2024-03-01T00:00:00Z")) == expected
    # an exact window is unchanged
    assert rv._forward_returns(rows, [cutoff], [date(2024, 2, 16)], entries=[date(2024, 1, 16)]) == [
        (110.0 / 101.0 - 1.0, "available")]


def test_a_gap_longer_than_a_holiday_still_fails_closed() -> None:
    days = [date(2024, 1, 2), date(2024, 1, 10), date(2024, 2, 1)]
    rows = _prices(days, [100.0, 101.0, 110.0])
    cutoff = pd.Timestamp("2024-01-01T23:59:59Z")
    assert rv._forward_returns(rows, [cutoff], [date(2024, 2, 1)], entries=[date(2024, 1, 3)]) == [
        (None, "entry_session_price_unavailable")]
    assert rv._forward_returns(rows, [cutoff], [date(2024, 1, 20)], entries=[date(2024, 1, 2)]) == [
        (None, "target_price_unavailable")]


def _rows(top: dict[str, list[str]]) -> pd.DataFrame:
    """Three decisions, four members, gross 1 % each and a 40 bps round trip; ``top`` names the top-2 per date."""
    records = []
    for day, names in top.items():
        for name in ("A", "B", "C", "D"):
            records.append({
                "decision_time": f"{day}T23:59:59Z", "decision_date": day, "instrument_id": name, "ranker": "QV",
                "score": 2.0 if name in names else 1.0, "gross_return": 0.01, "round_trip_cost_bps": 40.0,
                "net_return": 0.01 - 0.004, "benchmark_net_return": 0.0, "cash_net_return": 0.0,
                "forward_status": "available",
            })
    return pd.DataFrame(records)


def test_top_n_net_return_charges_costs_on_traded_weight_only() -> None:
    policy = replace(load_rank_validation_policy(), minimum_universe_support=2, top_n=2, bottom_n=2)
    assert policy.cost_basis == "turnover"
    rows = _rows({"2024-01-31": ["A", "B"], "2024-02-29": ["A", "B"], "2024-03-28": ["A", "C"]})
    tops = [item["top_net_return"] for item in rank_validation_metrics(rows, "QV", policy=policy)["per_decision"]]
    # first decision: the full round trip; unchanged top-2: no cost; one name of two replaced: buy and sell of half
    assert tops == pytest.approx([0.01 - 0.004, 0.01, 0.01 - 2 * 0.5 * 0.002], abs=1e-15)
    per_decision = replace(policy, cost_basis="per_decision")
    tops = [item["top_net_return"] for item in rank_validation_metrics(rows, "QV", policy=per_decision)["per_decision"]]
    assert tops == [0.01 - 0.004] * 3
