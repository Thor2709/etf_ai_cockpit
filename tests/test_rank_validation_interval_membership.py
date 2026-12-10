"""Reconstructed PIT (OD-1 b): a decision day without a complete dated snapshot reads the licensed intervals."""

from dataclasses import replace
import math

import pandas as pd

import etf_cockpit.application.rank_validation_service as service
from etf_cockpit.analysis.decision.rank_validation import window_decision_times
from etf_cockpit.data.sp500_capture import COVERAGE_COLUMNS, COVERAGE_RELATIVE_PATH
from etf_cockpit.data.universe_membership import import_licensed_history, membership_frame
from etf_cockpit.portfolio.costs import COST_MODEL_ID
from tests.test_decision_rank_validation import _policy, _window_cash_rows

SCOPE = "listing:sp500:all"
_STORED = "2026-11-15T00:00:00+00:00"  # licensed history acquired long after the replayed sessions
_INTERVALS = {  # id -> (valid_from, valid_to)
    **{f"I{i}": ("2022-01-01", None) for i in range(4)},
    "I4": ("2024-06-03", None),  # joins after the early decision days
    "I5": ("2022-01-01", "2024-07-01"),  # leaves on 2024-07-01
}


def _store(root) -> None:
    import_licensed_history([
        {"scope": SCOPE, "instrument_id": key, "valid_from": start, "valid_to": end, "known_at": _STORED,
         "snapshot_date": start, "snapshot_complete": False}
        for key, (start, end) in _INTERVALS.items()
    ], source="synthetic-test-fixture", licence_ref="synthetic-test-fixture", root=root)
    census = pd.DataFrame([
        {"scope": SCOPE, "source_ticker": key, "instrument_id": key if status == "bound" else None,
         "valid_from": "2022-01-01", "valid_to": None, "member_known_at": "2022-01-01T00:00:00+00:00",
         "identity_known_at": None, "binding_status": status, "reason": reason}
        for key, status, reason in (("I0", "bound", None), ("U1", "unbound", "no_cover_identity_for_window"),
                                    ("U2", "unbound", "missing_or_ambiguous_instrument_binding"))
    ], columns=COVERAGE_COLUMNS)
    census.to_parquet(root / COVERAGE_RELATIVE_PATH)


def _inputs(tmp_path):
    days = [day.date().isoformat() for day in pd.bdate_range("2023-01-02", periods=520)]
    prices = pd.DataFrame([
        {"instrument_id": f"I{i}", "date": day, "known_at": f"{day}T23:59:59Z", "currency": "EUR", "adjusted_close": close}
        for i in range(6)
        for t, day in enumerate(days)
        for close in [100.0 * math.exp(0.0004 * (i + 1) * t + 0.03 * math.sin(t / (4.0 + i)))]
    ])
    times, _ = window_decision_times(prices, 1, step_sessions=20, holding_period_sessions=20,
                                     execution_delay_sessions=1)
    prices.to_parquet(tmp_path / "prices.parquet")
    pd.DataFrame([
        {"instrument_id": f"I{i}", "known_at": "2023-01-01T00:00:00Z", "round_trip_cost_bps": 10.0, "cost_model_id": COST_MODEL_ID}
        for i in range(6)
    ]).to_csv(tmp_path / "costs.csv", index=False)
    _window_cash_rows(prices, times, 20).to_csv(tmp_path / "cash.csv", index=False)
    files = dict(prices_path=tmp_path / "prices.parquet", costs_path=tmp_path / "costs.csv", cash_path=tmp_path / "cash.csv")
    return times, files


def test_reconstructed_pit_evaluates_cutoffs_from_licensed_intervals_and_strict_stays_insufficient(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(service, "load_rank_validation_policy", lambda: replace(_policy(), holding_period_sessions=20))
    store = tmp_path / "store"
    (store / COVERAGE_RELATIVE_PATH).parent.mkdir(parents=True)
    _store(store)
    times, files = _inputs(tmp_path)

    def price_factors(**kwargs):
        report = service.build_rank_validation_report(years=(1,), scope=SCOPE, benchmark_id="I0", shadow_cache=False, **files, **kwargs)
        return report, report["windows"][0]["sections"]["price_factors"]

    report, section = price_factors(root=store, reconstructed_pit=True)
    assert section["covered_decisions"] == len(times) > 0, section["insufficient_windows"]
    assert report["membership_intervals"] == {
        "pit_basis": "reconstructed", "scope": SCOPE, "decision_days": len(times),
        "unbound_index_members": {"intervals": 2, "by_reason": {
            "missing_or_ambiguous_instrument_binding": 1, "no_cover_identity_for_window": 1}},
    }
    strict, section = price_factors(root=store)
    assert section["covered_decisions"] == 0 and "membership_intervals" not in strict
    assert {section["insufficient_windows"][text] for text in times} == {"dated_membership_snapshot_missing_or_incomplete"}
    prices_root = tmp_path / "prices_root"  # membership from the proof root, prices from another root
    prices_root.mkdir()
    split, section = price_factors(root=prices_root, membership_root=store, reconstructed_pit=True)
    assert section["covered_decisions"] == len(times) and split["membership_intervals"]["decision_days"] == len(times)


def test_interval_membership_keeps_pit_and_a_complete_snapshot_wins(tmp_path) -> None:
    _store(tmp_path)
    stored = membership_frame(SCOPE, "2026-11-29T00:00:00Z", root=tmp_path, reconstructed=True)
    complete = pd.DataFrame([  # a complete dated snapshot for 2024-06-28 with two members only
        {"instrument_id": key, "valid_from": "2022-01-01", "valid_to": None, "known_at": "2024-06-28T00:00:00Z",
         "snapshot_date": "2024-06-28", "snapshot_complete": True, "pit_basis": "reconstructed"}
        for key in ("I0", "I1")
    ])
    cutoffs = ["2024-05-31T23:59:59Z", "2024-06-27T23:59:59Z", "2024-06-28T23:59:59Z", "2024-07-01T23:59:59Z"]
    frame, used = service._interval_membership(pd.concat([stored, complete], ignore_index=True), tmp_path, SCOPE, cutoffs)

    assert used == ["2024-05-31", "2024-06-27", "2024-07-01"]

    def members(day):
        return dict(frame.loc[frame["snapshot_date"].eq(day), ["instrument_id", "valid_to"]].itertuples(index=False))

    assert set(members("2024-05-31")) == {"I0", "I1", "I2", "I3", "I5"}  # I4's interval starts later: out
    assert members("2024-06-27") == {**{f"I{i}": None for i in range(5)}, "I5": None}  # closure not yet known: no look-ahead
    assert set(members("2024-07-01")) == {"I0", "I1", "I2", "I3", "I4"}  # the closed interval leaves on valid_to
    assert set(members("2024-06-28")) == {"I0", "I1"}  # the complete snapshot wins for its day
    assert frame.loc[frame["snapshot_date"].eq("2024-06-28"), "snapshot_complete"].all()
    assert not frame.loc[frame["snapshot_date"].isin(used), "snapshot_complete"].any()  # labelled, never called complete
    assert (frame.loc[frame["snapshot_date"].isin(used), "membership_basis"] == service.LICENSED_INTERVALS).all()


def test_strict_mode_rejects_rows_labelled_licensed_intervals(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(service, "load_rank_validation_policy", lambda: replace(_policy(), holding_period_sessions=20))
    store = tmp_path / "store"
    (store / COVERAGE_RELATIVE_PATH).parent.mkdir(parents=True)
    _store(store)
    times, files = _inputs(tmp_path)
    stored = membership_frame(SCOPE, "2026-11-29T00:00:00Z", root=store, reconstructed=True)
    labelled, used = service._interval_membership(stored, store, SCOPE, times)
    assert len(used) == len(times)
    labelled.to_parquet(tmp_path / "labelled.parquet")  # a file can carry any label

    report = service.build_rank_validation_report(
        root=store, years=(1,), scope=SCOPE, benchmark_id="I0", shadow_cache=False,
        membership_path=tmp_path / "labelled.parquet", **files,
    )
    section = report["windows"][0]["sections"]["price_factors"]
    assert section["covered_decisions"] == 0
    assert {section["insufficient_windows"][text] for text in times} == {"dated_membership_snapshot_missing_or_incomplete"}


def test_self_interval_revisions_never_enter_as_licensed_intervals(tmp_path) -> None:
    from datetime import datetime, timezone

    from etf_cockpit.data.universe_membership import record_listing_capture

    _store(tmp_path)
    record_listing_capture([{"instrument_id": "S1"}], "fixture", SCOPE, datetime(2024, 6, 3, 23, 0, tzinfo=timezone.utc),
                           root=tmp_path, snapshot_date="2024-06-03")  # a forward capture: complete for 2024-06-03 only
    stored = membership_frame(SCOPE, "2026-11-29T00:00:00Z", root=tmp_path, reconstructed=True)
    frame, used = service._interval_membership(stored, tmp_path, SCOPE, ["2024-06-10T23:59:59Z"])

    assert used == ["2024-06-10"]
    assert "S1" not in set(frame.loc[frame["snapshot_date"].eq("2024-06-10"), "instrument_id"])
    assert set(frame.loc[frame["snapshot_date"].eq("2024-06-03"), "instrument_id"]) == {"S1"}  # the capture stays complete
