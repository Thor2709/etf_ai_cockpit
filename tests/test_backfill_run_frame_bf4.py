"""BF4: the prepared run frame (one Arrow file for pool workers and later runs) round-trips exactly and is keyed by its inputs."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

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
    score_backfill._write_run_frame(path, run, "k")
    back = score_backfill._read_run_frame(path, "k", run.membership)
    pd.testing.assert_frame_equal(back.prices, run.prices, check_exact=True)
    for name in run.prices.columns:
        assert [type(value) for value in back.prices[name]] == [type(value) for value in run.prices[name]], name
    pd.testing.assert_series_equal(back.dates, run.dates, check_exact=True)
    assert np.array_equal(back.days.view("int64"), run.days.view("int64")) and np.array_equal(back.codes, run.codes) and back.ids.equals(run.ids)
    assert back.membership is run.membership
    assert score_backfill._read_run_frame(path, "other key", run.membership) is None  # a file of other inputs is not read


def _fx() -> pd.DataFrame:
    return pd.DataFrame({"pair": ["USD/EUR"], "as_of_date": ["2024-01-02"], "rate": [0.9]})


@pytest.mark.parametrize("change", ["prices", "fx", "code"])
def test_a_change_of_any_input_class_misses(monkeypatch, change) -> None:
    frame, fx = _tricky(), _fx()
    before = score_backfill._frame_key(frame, fx)
    assert score_backfill._frame_key(_tricky(), _fx()) == before
    if change == "prices":
        frame.loc[3, "close"] = 0.5
    elif change == "fx":
        fx.loc[0, "rate"] = 0.91
    else:
        monkeypatch.setattr(score_backfill, "_score_engine_hash", lambda: "c" * 64)
    assert score_backfill._frame_key(frame, fx) != before


def test_kept_frame_is_reused_bypassed_and_never_read_when_corrupt(monkeypatch, tmp_path) -> None:
    config = _config()
    prices = _prices(config)
    parses = []
    original = score_backfill._RunPrices.parse
    monkeypatch.setattr(score_backfill._RunPrices, "parse", classmethod(lambda cls, p, m: (parses.append(1), original(p, m))[1]))

    def run(root, **kwargs):
        result = score_backfill.backfill_score_history(root, AS_OF, AS_OF, config=config, prices=prices, fx_rates=pd.DataFrame(), force=True, **kwargs)
        assert result.status == "available"
        return store.load_backfill_score_history(root), store.load_backfill_eligibility(root)

    root = tmp_path / "kept"
    first = run(root)
    kept = list((root / score_backfill._FRAME_CACHE_RELATIVE).glob("*.arrow"))
    assert len(kept) == 1 and parses == [1]
    second = run(root)  # hit: nothing parsed again
    assert parses == [1]
    kept[0].write_bytes(kept[0].read_bytes()[:-100])  # a partial file
    third = run(root)  # miss: rebuilt and kept again
    assert parses == [1, 1] and score_backfill._read_run_frame(kept[0], kept[0].stem, ListingHistory()) is not None
    bypass_root = tmp_path / "bypass"
    fourth = run(bypass_root, frame_cache=False)
    assert not (bypass_root / score_backfill._FRAME_CACHE_RELATIVE).exists() and parses == [1, 1, 1]
    for other in (second, third, fourth):
        for left, right in zip(first, other):
            pd.testing.assert_frame_equal(left.reset_index(drop=True), right.reset_index(drop=True))


def test_bypassed_pool_run_maps_a_run_file_and_removes_it(tmp_path) -> None:
    config = _config()
    prices = _prices(config)
    window = (date(2022, 6, 29), AS_OF)
    serial = score_backfill.backfill_score_history(tmp_path / "serial", *window, every=1, config=config, prices=prices, fx_rates=pd.DataFrame(), frame_cache=False)
    pooled = score_backfill.backfill_score_history(
        tmp_path / "pool", *window, every=1, config=config, prices=prices, fx_rates=pd.DataFrame(), frame_cache=False, workers=2,
    )
    assert serial.runs_written == pooled.runs_written == 2
    assert not list((tmp_path / "pool" / score_backfill._FRAME_CACHE_RELATIVE).glob("*"))
    pd.testing.assert_frame_equal(
        store.load_backfill_score_history(tmp_path / "serial").reset_index(drop=True), store.load_backfill_score_history(tmp_path / "pool").reset_index(drop=True)
    )
