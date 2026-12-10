"""BF4: the prepared run frame (one Arrow file per pool run) round-trips exactly and is removed at the run end."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from etf_cockpit.analysis.stock_universe import with_as_traded_factors
from etf_cockpit.application import score_backfill
from etf_cockpit.data import score_history_backfill as store
from etf_cockpit.data.replay_membership import ListingHistory
from tests._pit_listing import verified_listing_history  # noqa: F401 (autouse)
from tests.test_score_backfill import AS_OF, _config, _prices


def _tricky() -> pd.DataFrame:
    """Every column kind the price store holds, with each kind of missing value, on a non-positional index."""

    days = [date(2024, 1, 2), date(2024, 1, 3), None, date(2024, 1, 5)]
    frame = pd.DataFrame(
        {
            "date": pd.Series(pd.to_datetime(days)).dt.date.to_numpy(),  # as backfill_score_history parses it
            "etf_id": ["AAA", "BBB", "AAA", None],
            "close": [1.0, np.nan, -0.0, 3.5],
            "volume": np.array([10, 0, 5, 7], dtype="int64"),
            "currency": ["EUR", None, "USD", "EUR"],
            "is_adjusted": [True, False, True, True],
            "actions_evidenced": pd.Series([True, None, False, True], dtype=object),
            "stock_splits": [0.0, 2.0, 0.0, 0.0],
            "known_at": pd.to_datetime(["2024-01-02T22:00:00Z", None, "2024-01-04T22:00:00Z", "2024-01-05T22:00:00Z"], utc=True),
            "fetched_at": pd.to_datetime(["2024-01-02", "2024-01-03", None, "2024-01-05"], utc=True).as_unit("us"),
            "note": pd.Series(["a", np.nan, "b", "c"], dtype=object),  # NaN, not None: must come back as NaN
        },
        index=pd.Index([7, 3, 11, 0]),
    )
    return frame


def test_prepared_frame_round_trips_exactly(tmp_path) -> None:
    frame = _tricky()
    run = score_backfill._RunPrices.parse(with_as_traded_factors(frame), ListingHistory())
    path = tmp_path / "frame.arrow"
    digest = score_backfill._write_run_frame(path, run)
    back = score_backfill._read_run_frame(path, run.membership, digest)
    pd.testing.assert_frame_equal(back.prices, run.prices, check_exact=True)
    for name in run.prices.columns:
        assert [type(value) for value in back.prices[name]] == [type(value) for value in run.prices[name]], name
    pd.testing.assert_series_equal(back.dates, run.dates, check_exact=True)
    assert np.array_equal(back.days.view("int64"), run.days.view("int64")) and np.array_equal(back.codes, run.codes) and back.ids.equals(run.ids)
    assert back.membership is run.membership


def test_pool_run_maps_one_run_file_and_removes_it(monkeypatch, tmp_path) -> None:
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    written = []
    original = score_backfill._write_run_frame
    monkeypatch.setattr(score_backfill, "_write_run_frame", lambda path, run: (written.append(path), original(path, run))[1])
    config = _config()
    prices = _prices(config)
    window = (date(2022, 6, 29), AS_OF)
    serial = score_backfill.backfill_score_history(tmp_path / "serial", *window, every=1, config=config, prices=prices, fx_rates=pd.DataFrame())
    pooled = score_backfill.backfill_score_history(
        tmp_path / "pool", *window, every=1, config=config, prices=prices, fx_rates=pd.DataFrame(), workers=2,
    )
    assert serial.runs_written == pooled.runs_written == 2
    assert len(written) == 1 and written[0].parent == tmp_path and not written[0].exists()  # one file for the pool, removed
    pd.testing.assert_frame_equal(
        store.load_backfill_score_history(tmp_path / "serial").reset_index(drop=True), store.load_backfill_score_history(tmp_path / "pool").reset_index(drop=True)
    )
