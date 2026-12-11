"""The month-partitioned price store: one manifest per generation is the commit point."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pyarrow.parquet as pq
import pytest

from etf_cockpit.data import duckdb_store, import_pipeline
from etf_cockpit.data.providers import ProviderResult

_IDS = [f"I{number:02d}" for number in range(12)]
_DAYS = pd.bdate_range("2025-10-01", "2026-03-03")
_NEW_DAY = pd.Timestamp("2026-03-04")
_T0 = datetime(2026, 3, 3, 22, 0, tzinfo=timezone.utc)
_T1 = datetime(2026, 3, 4, 22, 0, tzinfo=timezone.utc)


def _bars(ids, days, *, scale: float = 1.0) -> pd.DataFrame:
    rows = []
    for number, etf_id in enumerate(ids):
        for step, day in enumerate(days):
            close = 50.0 + number + 0.1 * step
            rows.append({
                "date": pd.Timestamp(day), "etf_id": etf_id, "open": close, "high": close + 1, "low": close - 1,
                "close": close, "adjusted_close": close * 0.9 * scale, "volume": 100.0 + step, "currency": "EUR",
                "provider_symbol": etf_id, "source": "yfinance", "is_adjusted": True, "dividends": 0.0,
                "stock_splits": 0.0, "capital_gains": 0.0, "provider": "yfinance", "actions_evidenced": True,
            })
    return pd.DataFrame(rows)


def _paths(root: Path) -> dict[str, Path]:
    return {
        "clean_path": root / "clean" / "prices.parquet",
        "compatibility_path": root / "validated" / "prices_daily.parquet",
        "raw_dir": root / "raw" / "prices",
        "snapshots_dir": root / "snapshots" / "prices",
    }


def _clock(at: datetime):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at

    return Clock


def _commit(monkeypatch, root: Path, frame: pd.DataFrame, at: datetime, **mode):
    monkeypatch.setattr(import_pipeline, "datetime", _clock(at))
    return import_pipeline.commit_price_import(ProviderResult("yfinance", "prices", "ok", "test", frame), **_paths(root),
                                               **mode)


def _load(root: Path, **filters) -> pd.DataFrame:
    return duckdb_store.load_prices(_paths(root)["compatibility_path"], **filters)


def _manifest(root: Path) -> dict:
    return json.loads((root / "validated" / "prices_daily" / "manifest.json").read_text(encoding="utf-8"))


def _sorted(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.sort_values(["etf_id", "date"], kind="stable").reset_index(drop=True)


def _todays_store(stored: pd.DataFrame | None, incoming: pd.DataFrame, at: datetime, path: Path) -> pd.DataFrame:
    """Today's commit: stamps over the whole frames, one parquet file, read back by today's reader."""

    frame = import_pipeline.stamp_price_availability(stored, incoming, retrieved_at=at)
    path.write_bytes(import_pipeline._parquet_bytes(frame))
    return duckdb_store.load_prices(path)


def _todays_stored(incoming: pd.DataFrame, at: datetime, path: Path) -> pd.DataFrame:
    """The stored frame today's commit reads back (the whole stored file)."""

    path.write_bytes(import_pipeline._parquet_bytes(import_pipeline.stamp_price_availability(None, incoming, retrieved_at=at)))
    return pd.read_parquet(path)


def _scenario() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, list[str]]:
    """Base store, the complete new store and the same change as a delta with its replaced instruments.

    New bars (2026-03-04 for all), a revised adjusted close on the first session of March (I00) and of January (I01,
    only the session-to-session return across the month boundary sees it), a full-history replacement of I02 (shorter
    and uniformly rebased) and a new instrument NEW.
    """

    base = pd.concat([_bars(_IDS[:2] + _IDS[3:], _DAYS), _bars([_IDS[2]], _DAYS[_DAYS >= "2026-01-15"])],
                     ignore_index=True)
    whole = pd.concat([_bars(_IDS[:2] + _IDS[3:], _DAYS.append(pd.DatetimeIndex([_NEW_DAY])))], ignore_index=True)
    whole.loc[(whole["etf_id"] == "I00") & (whole["date"] == "2026-03-02"), "adjusted_close"] *= 1.01
    whole.loc[(whole["etf_id"] == "I01") & (whole["date"] == "2026-01-01"), "adjusted_close"] *= 1.01
    replaced = _bars(["I02"], _DAYS[_DAYS >= "2026-01-20"].append(pd.DatetimeIndex([_NEW_DAY])), scale=0.98)
    new = _bars(["NEW"], pd.bdate_range("2026-02-02", _NEW_DAY))
    whole = pd.concat([whole, replaced, new], ignore_index=True)
    window = whole["date"].ge("2026-02-25") | (whole["etf_id"].eq("I01") & whole["date"].eq("2026-01-01"))
    delta = pd.concat([whole[window & ~whole["etf_id"].isin(["I02", "NEW"])], replaced, new], ignore_index=True)
    return base, whole, delta, ["I02", "NEW"]


@pytest.mark.parametrize("mode", ["whole", "delta"])
def test_both_commit_modes_store_the_rows_and_stamps_of_todays_commit(monkeypatch, tmp_path, mode):
    base, whole, delta, replaced = _scenario()
    expected = _todays_store(_todays_stored(base, _T0, tmp_path / "stored.parquet"), whole, _T1,
                             tmp_path / "today.parquet")
    _commit(monkeypatch, tmp_path, base, _T0)

    if mode == "whole":
        _commit(monkeypatch, tmp_path, whole, _T1)
    else:
        _commit(monkeypatch, tmp_path, delta, _T1, replace_ids=replaced)

    actual = _sorted(_load(tmp_path))
    pd.testing.assert_frame_equal(actual, _sorted(expected))
    revised = actual[actual["known_at"] == pd.Timestamp(_T1)]
    assert {("I00", date(2026, 3, 2)), ("I01", date(2026, 1, 1))} <= set(zip(revised["etf_id"], revised["date"]))


def test_a_delta_of_one_new_day_rewrites_only_its_month_and_reads_no_other_month(monkeypatch, tmp_path):
    base = _bars(_IDS, _DAYS)
    delta = _bars(_IDS[:5], [_NEW_DAY])
    expected = _todays_store(_todays_stored(base, _T0, tmp_path / "stored.parquet"), pd.concat([base, delta]), _T1,
                             tmp_path / "today.parquet")
    _commit(monkeypatch, tmp_path, base, _T0)
    before = _manifest(tmp_path)["months"]
    directory = tmp_path / "validated" / "prices_daily"
    # Every month except March (rewritten) and February (the last bar before March) is unreadable during the commit.
    hidden = {month: (directory / entry["file"]).read_bytes() for month, entry in before.items()
              if month not in ("2026-02", "2026-03")}
    for month in hidden:
        (directory / before[month]["file"]).write_bytes(b"not parquet")

    _commit(monkeypatch, tmp_path, delta, _T1, replace_ids=())

    for month, payload in hidden.items():
        (directory / before[month]["file"]).write_bytes(payload)
    after = _manifest(tmp_path)["months"]
    assert {month: entry for month, entry in after.items() if month != "2026-03"} == {
        month: entry for month, entry in before.items() if month != "2026-03"}
    assert after["2026-03"]["file"] != before["2026-03"]["file"]
    assert after["2026-03"]["sha256"] != before["2026-03"]["sha256"]
    pd.testing.assert_frame_equal(_sorted(_load(tmp_path)), _sorted(expected))


def test_filtered_read_equals_the_full_read_filtered(monkeypatch, tmp_path):
    _commit(monkeypatch, tmp_path, _bars(_IDS, _DAYS), _T0)
    full = _load(tmp_path)
    start, end, ids = date(2025, 11, 15), date(2026, 1, 10), ["I00", "I03"]
    expected = full[full["etf_id"].isin(ids) & full["date"].between(start, end)].reset_index(drop=True)

    pd.testing.assert_frame_equal(_load(tmp_path, etf_ids=ids, start=start, end=end), expected)
    columns = ["etf_id", "date", "adjusted_close"]
    pd.testing.assert_frame_equal(_load(tmp_path, etf_ids=ids, start=start, end=end, columns=columns), expected[columns])


def test_migration_streams_the_single_file_into_equal_rows(monkeypatch, tmp_path):
    legacy = tmp_path / "validated" / "prices_daily.parquet"
    legacy.parent.mkdir(parents=True)
    stamped = import_pipeline.stamp_price_availability(None, _bars(_IDS, _DAYS), retrieved_at=_T0)
    stamped.to_parquet(legacy, index=False, row_group_size=200)
    assert pq.ParquetFile(legacy).num_row_groups > 1
    before = duckdb_store.load_prices(legacy)
    read_parquet = pd.read_parquet

    def guarded(path, *args, **kwargs):
        assert Path(path) != legacy, "the whole single file was read"
        return read_parquet(path, *args, **kwargs)

    monkeypatch.setattr(duckdb_store.pd, "read_parquet", guarded)

    assert duckdb_store.migrate_price_store(legacy, legacy) is True
    manifest = _manifest(tmp_path)
    assert duckdb_store.migrate_price_store(legacy, legacy) is False
    assert _manifest(tmp_path) == manifest
    after = duckdb_store.load_prices(legacy)
    pd.testing.assert_frame_equal(_sorted(after), _sorted(before))
    assert after.dtypes.to_dict() == before.dtypes.to_dict()


def test_rollback_restores_the_previous_generation(monkeypatch, tmp_path):
    base = _bars(_IDS, _DAYS)
    _commit(monkeypatch, tmp_path, base, _T0)
    first = _load(tmp_path)
    _commit(monkeypatch, tmp_path, base.assign(close=base["close"] * 1.02), _T1)

    rollback = import_pipeline.rollback_latest_price_import(**{k: v for k, v in _paths(tmp_path).items() if k != "raw_dir"})

    pd.testing.assert_frame_equal(_load(tmp_path), first)
    assert rollback.rows == len(first)


def test_a_crash_before_the_manifest_write_leaves_the_old_store(monkeypatch, tmp_path):
    base = _bars(_IDS, _DAYS)
    _commit(monkeypatch, tmp_path, base, _T0)
    before, manifest = _load(tmp_path), _manifest(tmp_path)

    def crash(*_args, **_kwargs):
        raise RuntimeError("crash before the manifest write")

    monkeypatch.setattr(import_pipeline, "atomic_write_group", crash)
    with pytest.raises(RuntimeError, match="crash"):
        _commit(monkeypatch, tmp_path, base.assign(close=base["close"] * 1.02), _T1)

    assert _manifest(tmp_path) == manifest
    pd.testing.assert_frame_equal(_load(tmp_path), before)
    monkeypatch.undo()
    _commit(monkeypatch, tmp_path, base.assign(close=base["close"] * 1.03), _T1)
    directory = tmp_path / "validated" / "prices_daily"
    kept = {entry["file"] for name in ("manifest.json", "manifest.previous.json")
            for entry in json.loads((directory / name).read_text(encoding="utf-8"))["months"].values()}
    assert {path.name for path in directory.glob("*.parquet")} == kept


def test_an_existing_month_store_counts_as_the_store_for_sample_initialisation(monkeypatch, tmp_path):
    legacy = tmp_path / "validated" / "prices_daily.parquet"
    legacy.parent.mkdir(parents=True)
    _bars(_IDS[:2], _DAYS[:5]).to_parquet(legacy, index=False)
    assert duckdb_store.migrate_price_store(legacy, legacy)
    legacy.unlink()
    sample = tmp_path / "sample_prices.csv"
    sample.write_text("date,etf_id\n", encoding="utf-8")
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", legacy)
    monkeypatch.setattr(duckdb_store, "ensure_sample_files", lambda *_args, **_kwargs: (sample, None))
    monkeypatch.setattr(duckdb_store, "write_prices", lambda *_args, **_kwargs: pytest.fail("sample data over the store"))
    monkeypatch.setattr(duckdb_store, "read_price_csv", lambda *_args, **_kwargs: pytest.fail("sample data read"))

    duckdb_store.initialise_store(SimpleNamespace(data=SimpleNamespace(allow_synthetic_sample_data=False)))
