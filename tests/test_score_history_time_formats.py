"""Score-run times are ISO 8601 in either UTC form ("Z" or "+00:00"); a mix of both must never read as missing."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from etf_cockpit.analysis.sparebank import load_sparebank_scorecard_policy
from etf_cockpit.application import scoreboard_publication
from etf_cockpit.data import score_history


def test_publication_binding_reads_a_history_that_mixes_both_utc_forms(tmp_path: Path) -> None:
    derived = tmp_path / "data" / "derived"
    derived.mkdir(parents=True)
    board_path = derived / "scoreboard.parquet"
    board = pd.DataFrame({"instrument_id": ["AAA"], "current_price": [42.0]})
    board.to_parquet(board_path, index=False)
    history_path = derived / "score_history.parquet"
    pd.DataFrame([
        {"run_id": "run-old", "run_completed_at": "2026-07-09T11:35:36+00:00", "snapshot_hash": "c" * 64},  # the store's first row
        {"run_id": "run-daily", "run_completed_at": "2026-12-18T21:30:56.520130+00:00", "snapshot_hash": "a" * 64},
        {"run_id": "sparebank:SBNOR:2026-12-17T23:52:48.895338Z", "run_completed_at": "2026-12-17T23:52:48.895338Z", "snapshot_hash": "b" * 64},
    ]).to_parquet(history_path, index=False)
    binding = scoreboard_publication._record_scoreboard_publication_binding(board_path, history_path, board, run_id="run-daily")
    assert binding["run_id"] == "run-daily"


def test_a_run_time_is_stored_in_the_one_utc_form_of_the_store(tmp_path: Path) -> None:
    score_history.append_score_run(
        pd.DataFrame([{"instrument_id": "X", "final_combined_score_10": 5.0}]), "sparebank:X:2026-12-17T23:52:48.895338Z",
        "2026-12-17T23:52:48.895338Z", root=tmp_path,
    )
    stored = pd.read_parquet(tmp_path / "data" / "derived" / "score_history.parquet")
    assert stored[["run_started_at", "run_completed_at"]].iloc[0].tolist() == ["2026-12-17T23:52:48.895338+00:00"] * 2


def test_native_sparebank_rows_in_both_utc_forms_are_all_read(tmp_path: Path) -> None:
    policy = load_sparebank_scorecard_policy()
    path = tmp_path / "data" / "derived" / "score_history.parquet"
    path.parent.mkdir(parents=True)
    rows = [("W", "2026-07-09T11:35:36+00:00", 3.0), ("X", "2026-12-10T23:59:59+00:00", 4.0), ("Y", "2026-12-17T23:52:48.895338Z", 6.0)]
    pd.DataFrame([{"instrument_id": key, "run_id": f"sparebank:{key}:{when}", "run_started_at": when, "run_completed_at": when, "known_at": when,
                   "formula_version": policy.formula_version, "formula_checksum": policy.formula_checksum, "final_combined_score_10": value}
                  for key, when, value in rows]).to_parquet(path)
    assert sorted(score_history.latest_sparebank_scores(root=tmp_path, decision_time="2026-12-19T00:00:00Z")) == ["W", "X", "Y"]
