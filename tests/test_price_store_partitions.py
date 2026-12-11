"""The month-partitioned price store: one manifest per generation is the commit point."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from etf_cockpit.core.file_guard import persistent_file_guard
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


def test_a_delta_of_one_new_day_rewrites_only_its_month_and_reads_only_the_month_before(monkeypatch, tmp_path):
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


def test_a_part_write_that_fails_while_other_parts_are_written_leaves_the_old_store(monkeypatch, tmp_path):
    base = _bars(_IDS, _DAYS)
    _commit(monkeypatch, tmp_path, base, _T0)
    before, manifest = _load(tmp_path), _manifest(tmp_path)
    write, calls = duckdb_store.atomic_write_bytes, []

    def crash_third(path, payload, validator):
        calls.append(path)
        if len(calls) == 3:
            raise OSError("disk full")
        return write(path, payload, validator)

    monkeypatch.setattr(duckdb_store, "atomic_write_bytes", crash_third)
    with pytest.raises(OSError, match="disk full"):
        _commit(monkeypatch, tmp_path, _bars(_IDS, _DAYS, scale=0.98), _T1, replace_ids=_IDS)

    assert _manifest(tmp_path) == manifest
    pd.testing.assert_frame_equal(_load(tmp_path), before)
    monkeypatch.undo()
    _commit(monkeypatch, tmp_path, _bars(_IDS, _DAYS, scale=0.98), _T1, replace_ids=_IDS)
    directory = tmp_path / "validated" / "prices_daily"
    kept = {entry["file"] for name in ("manifest.json", "manifest.previous.json")
            for entry in json.loads((directory / name).read_text(encoding="utf-8"))["months"].values()}
    assert {path.name for path in directory.glob("*.parquet")} == kept
    assert not list(directory.glob("*.tmp"))


def test_a_failed_part_write_returns_after_the_parts_in_flight_end_and_holds_the_lock_until_then(monkeypatch, tmp_path):
    base = _bars(_IDS, _DAYS)
    _commit(monkeypatch, tmp_path, base, _T0)
    manifest = _manifest(tmp_path)
    first, second = sorted(manifest["months"])[:2]
    guard = duckdb_store.price_manifest_path(_paths(tmp_path)["compatibility_path"]).parent / duckdb_store.PRICE_WRITER_GUARD
    write, seen = duckdb_store.atomic_write_bytes, {}

    def failing_or_slow(path, payload, validator):
        if path.name.startswith(first):
            raise OSError("disk full")
        if path.name.startswith(second):  # still writing when the failure reaches the commit
            time.sleep(1.0)
            seen["manifest kept"] = _manifest(tmp_path) == manifest
            try:
                with persistent_file_guard(guard, timeout_seconds=0.1):
                    seen["lock"] = "free"
            except TimeoutError:
                seen["lock"] = "held"
            written = write(path, payload, validator)
            seen["ended"] = time.monotonic()
            return written
        return write(path, payload, validator)

    monkeypatch.setattr(duckdb_store, "atomic_write_bytes", failing_or_slow)
    with pytest.raises(OSError, match="disk full"):
        _commit(monkeypatch, tmp_path, _bars(_IDS, _DAYS, scale=0.98), _T1, replace_ids=_IDS)
    returned = time.monotonic()

    assert seen.get("manifest kept") is True and seen.get("lock") == "held"
    assert seen.get("ended", float("inf")) <= returned
    assert _manifest(tmp_path) == manifest


def test_session_returns_keep_the_series_of_the_grouped_computation():
    frame = pd.DataFrame({"etf_id": ["B", "A", "A", "B", "A"], "adjusted_close": [2.0, 1.0, 1.5, 2.2, None],
                          "date": pd.to_datetime(["2026-01-06", "2026-01-07", "2026-01-05", "2026-01-05", "2026-01-08"])},
                         index=[10, 11, 12, 13, 14])
    keys = import_pipeline._keys(frame)
    before = pd.DataFrame({"id": ["A"], "date": [pd.Timestamp("2025-12-31")], "adjusted_close": [0.5]})

    gross, previous = import_pipeline._session_gross(frame, keys, before)

    ordered = pd.concat([  # the computation before commit 873c5e48, with groupby
        pd.DataFrame({"id": ["A"], "session": before["date"].to_numpy(), "adjusted": [0.5]}, index=pd.RangeIndex(-1, 0)),
        pd.DataFrame({"id": keys.get_level_values(0).to_numpy(), "session": keys.get_level_values(1).to_numpy(),
                      "adjusted": frame["adjusted_close"].to_numpy()}, index=frame.index)])
    groups = ordered.sort_values(["id", "session"], kind="stable").groupby("id", sort=False)
    expected_gross = (ordered["adjusted"] / groups["adjusted"].shift(1).sort_index()).loc[frame.index]
    expected_previous = (groups.cumcount() > 0).sort_index().loc[frame.index]
    pd.testing.assert_series_equal(gross, expected_gross)
    pd.testing.assert_series_equal(previous, expected_previous)


def test_a_part_has_the_bytes_of_the_pandas_parquet_writer(tmp_path):
    frame = _bars([f"I{number:03d}" for number in range(100)], _DAYS)  # more than one row group of 10,000 rows
    frame["known_at"] = pd.Timestamp("2026-03-03 22:00", tz="UTC")
    frame.loc[frame.index[::7], "known_at"] = pd.NaT
    frame["note"] = None  # a column of nulls only
    frame.loc[frame.index[::5], "currency"] = None
    frame = frame.sample(frac=1.0, random_state=1)
    frame.attrs["source"] = "test"
    assert len(frame) > duckdb_store.PRICE_ROW_GROUP_ROWS
    expected = BytesIO()
    frame.sort_values(["etf_id", "date"], kind="stable").reset_index(drop=True).to_parquet(
        expected, index=False, row_group_size=duckdb_store.PRICE_ROW_GROUP_ROWS)

    entry = duckdb_store.write_price_part(tmp_path, "2026-01", 1, frame)

    assert (tmp_path / entry["file"]).read_bytes() == expected.getvalue()
    assert entry["sha256"] == hashlib.sha256(expected.getvalue()).hexdigest()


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


def test_the_index_equals_the_facts_of_the_whole_frame(monkeypatch, tmp_path):
    frame = _bars(_IDS[:4], _DAYS)
    frame.loc[frame["etf_id"].eq("I01") & frame["date"].lt("2025-12-01"), "currency"] = "USD"
    frame.loc[frame["etf_id"].eq("I02") & frame["date"].eq("2026-01-05"), "currency"] = None
    _commit(monkeypatch, tmp_path, frame, _T0)
    as_of = date(2026, 1, 15)

    index = duckdb_store.price_store_index(_paths(tmp_path)["compatibility_path"], as_of=as_of)

    full = _load(tmp_path)
    sessions = pd.to_datetime(full["date"])
    expected = full.assign(session=sessions, known=sessions.where(sessions <= pd.Timestamp(as_of))).groupby(
        ["etf_id", "currency"], dropna=False).agg(first=("session", "min"), last=("session", "max"),
                                                  rows=("session", "size"), last_as_of=("known", "max")).reset_index()
    pd.testing.assert_frame_equal(index, expected, check_dtype=False)


@pytest.mark.parametrize("as_of", [None, date(2023, 6, 15)])
def test_the_index_holds_the_facts_of_at_most_65_batches_at_once(monkeypatch, tmp_path, as_of):
    frame = _bars(_IDS[:3], pd.date_range("2020-01-01", periods=70, freq="BMS"))  # 70 month parts, one batch each
    frame.loc[frame["etf_id"].eq("I01") & frame["date"].lt("2021-06-01"), "currency"] = "USD"
    frame.loc[frame["etf_id"].eq("I02") & frame["date"].eq("2022-03-01"), "currency"] = None
    _commit(monkeypatch, tmp_path, frame, _T0)
    full = _load(tmp_path)
    sessions = pd.to_datetime(full["date"])
    facts = {"first": ("session", "min"), "last": ("session", "max"), "rows": ("session", "size"),
             **({"last_as_of": ("known", "max")} if as_of else {})}
    expected = full.assign(session=sessions, known=sessions.where(sessions <= pd.Timestamp(as_of or date.max))).groupby(
        ["etf_id", "currency"], dropna=False).agg(**facts).reset_index()
    concat, sizes = pd.concat, []

    def counted(objs, *args, **kwargs):
        objs = list(objs)
        sizes.append(len(objs))
        return concat(objs, *args, **kwargs)

    monkeypatch.setattr(duckdb_store.pd, "concat", counted)
    index = duckdb_store.price_store_index(_paths(tmp_path)["compatibility_path"], as_of=as_of)

    assert len(json.loads((tmp_path / "validated" / "prices_daily" / "manifest.json").read_bytes())["months"]) == 70
    assert sizes and max(sizes) <= 65  # 64 batches plus the facts combined so far
    pd.testing.assert_frame_equal(index, expected, check_dtype=False)


def test_reads_return_rows_in_instrument_and_date_order(monkeypatch, tmp_path):
    _commit(monkeypatch, tmp_path, _bars(_IDS[:3], _DAYS), _T0)

    for filters in ({}, {"etf_ids": ["I00", "I02"], "start": date(2025, 11, 15)}, {"columns": ["date", "etf_id"]}):
        frame = _load(tmp_path, **filters)
        ordered = frame.sort_values(["etf_id", "date"], kind="stable")
        assert frame.index.equals(ordered.index), filters
    assert len(_manifest(tmp_path)["months"]) > 1


def test_a_reader_with_an_outdated_manifest_reads_the_current_one(monkeypatch, tmp_path):
    base = _bars(_IDS[:2], _DAYS)
    _commit(monkeypatch, tmp_path, base, _T0)
    store = _paths(tmp_path)["compatibility_path"]
    outdated = duckdb_store.price_manifest_path(store).read_bytes()
    for factor in (1.01, 1.02):  # two commits: the parts of the outdated manifest are removed
        _commit(monkeypatch, tmp_path, base.assign(close=base["close"] * factor), _T1)
    directory = duckdb_store.price_manifest_path(store).parent
    assert not all((directory / entry["file"]).is_file() for entry in json.loads(outdated)["months"].values())
    current, index = _load(tmp_path), duckdb_store.price_store_index(store)
    real = duckdb_store.read_price_manifest

    for read, expected in ((lambda: _load(tmp_path), current), (lambda: duckdb_store.price_store_index(store), index)):
        calls: list[Path] = []
        monkeypatch.setattr(duckdb_store, "read_price_manifest",
                            lambda path: calls.append(path) or (outdated if len(calls) == 1 else real(path)))
        pd.testing.assert_frame_equal(read(), expected)
        assert len(calls) == 2


@pytest.mark.parametrize("change", ["revised", "back-filled"])
def test_an_earlier_change_restamps_the_next_session_in_a_month_the_delta_does_not_touch(monkeypatch, tmp_path, change):
    base = _bars(["A"], pd.DatetimeIndex(["2026-01-29", "2026-01-30", "2026-02-02", "2026-02-03"])).assign(adjusted_close=1.0)
    if change == "revised":
        delta = base[base["date"].eq("2026-01-30")].assign(adjusted_close=1.1)
        merged = pd.concat([base[~base["date"].eq("2026-01-30")], delta], ignore_index=True)
    else:
        delta = _bars(["A"], pd.DatetimeIndex(["2026-01-31"])).assign(adjusted_close=1.1)
        merged = pd.concat([base, delta], ignore_index=True)
    expected = _todays_store(_todays_stored(base, _T0, tmp_path / "stored.parquet"), merged, _T1,
                             tmp_path / "today.parquet")
    _commit(monkeypatch, tmp_path, base, _T0)

    _commit(monkeypatch, tmp_path, delta, _T1, replace_ids=())

    actual = _sorted(_load(tmp_path))
    pd.testing.assert_frame_equal(actual, _sorted(expected))
    assert actual.loc[actual["date"].eq(date(2026, 2, 2)), "known_at"].tolist() == [pd.Timestamp(_T1)]


def test_a_row_without_a_date_is_refused_before_anything_is_written(monkeypatch, tmp_path):
    frame = _bars(_IDS[:2], _DAYS[:5])
    frame.loc[3, "date"] = pd.NaT
    directory = tmp_path / "validated" / "prices_daily"

    with pytest.raises(ValueError, match="1 price rows have no valid date"):
        _commit(monkeypatch, tmp_path, frame, _T0)
    assert not directory.exists()

    legacy = tmp_path / "validated" / "prices_daily.parquet"
    legacy.parent.mkdir(parents=True)
    frame.to_parquet(legacy, index=False)
    with pytest.raises(ValueError, match="1 price rows have no valid date"):
        duckdb_store.migrate_price_store(legacy, legacy)
    assert not list(directory.glob("*.parquet")) and not (directory / "manifest.json").exists()
    assert not (directory / ".migration").exists()


def test_a_second_writer_waits_until_the_first_is_done(monkeypatch, tmp_path):
    base = _bars(_IDS[:2], _DAYS)
    _commit(monkeypatch, tmp_path, base, _T0)
    before = _manifest(tmp_path)
    done = threading.Event()

    def second() -> None:
        _commit(monkeypatch, tmp_path, base.assign(close=base["close"] * 1.02), _T1)
        done.set()

    with duckdb_store.price_store_writer(_paths(tmp_path)["compatibility_path"]):
        writer = threading.Thread(target=second)
        writer.start()
        assert not done.wait(1.0)
        assert _manifest(tmp_path) == before
    writer.join(30)
    assert done.is_set()
    assert _manifest(tmp_path)["generation"] == before["generation"] + 1


def test_parts_with_different_columns_read_as_one_frame(monkeypatch, tmp_path):
    _commit(monkeypatch, tmp_path, _bars(_IDS[:2], _DAYS).drop(columns="capital_gains"), _T0)
    _commit(monkeypatch, tmp_path, _bars(_IDS[:2], [_NEW_DAY]), _T1, replace_ids=())  # brings capital_gains

    full = _load(tmp_path)
    columns = ["etf_id", "date", "capital_gains"]

    assert full.loc[full["date"].eq(_NEW_DAY.date()), "capital_gains"].tolist() == [0.0, 0.0]
    assert full.loc[full["date"].lt(_NEW_DAY.date()), "capital_gains"].isna().all()
    pd.testing.assert_frame_equal(_load(tmp_path, columns=columns), full[columns])
    old = _load(tmp_path, columns=columns, end=date(2025, 12, 31))
    assert list(old.columns) == columns and old["capital_gains"].isna().all() and len(old)


def test_an_empty_store_keeps_its_columns(monkeypatch, tmp_path):
    empty = _bars(_IDS[:1], _DAYS).iloc[0:0]
    expected = import_pipeline.stamp_price_availability(None, empty, retrieved_at=_T0)

    _commit(monkeypatch, tmp_path, empty, _T0)

    assert list(_load(tmp_path).columns) == list(expected.columns)


def test_the_raw_copy_holds_the_incoming_rows(monkeypatch, tmp_path):
    _commit(monkeypatch, tmp_path, _bars(_IDS[:2], _DAYS), _T0)
    delta = _bars(_IDS[:2], [_NEW_DAY])

    commit = _commit(monkeypatch, tmp_path, delta, _T1, replace_ids=())

    pd.testing.assert_frame_equal(pd.read_parquet(commit.raw_path), delta)


def test_the_month_store_wins_over_a_legacy_file_beside_it(monkeypatch, tmp_path):
    legacy = tmp_path / "validated" / "prices_daily.parquet"
    legacy.parent.mkdir(parents=True)
    import_pipeline.stamp_price_availability(None, _bars(_IDS[:2], _DAYS), retrieved_at=_T0).to_parquet(legacy, index=False)
    assert duckdb_store.migrate_price_store(legacy, legacy)
    migrated = duckdb_store.load_prices(legacy)
    _bars(_IDS[:2], _DAYS).assign(close=1.0).to_parquet(legacy, index=False)  # an older writer leaves the file

    pd.testing.assert_frame_equal(duckdb_store.load_prices(legacy), migrated)


def test_a_migration_stopped_before_its_manifest_is_rebuilt_on_the_next_run(monkeypatch, tmp_path):
    legacy = tmp_path / "validated" / "prices_daily.parquet"
    legacy.parent.mkdir(parents=True)
    import_pipeline.stamp_price_availability(None, _bars(_IDS, _DAYS), retrieved_at=_T0).to_parquet(legacy, index=False)
    before = duckdb_store.load_prices(legacy)
    real = duckdb_store.atomic_write_bytes

    def crash(path, *args, **kwargs):
        if Path(path).name == "manifest.json":
            raise RuntimeError("stopped before the manifest")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(duckdb_store, "atomic_write_bytes", crash)
    with pytest.raises(RuntimeError, match="stopped"):
        duckdb_store.migrate_price_store(legacy, legacy)
    monkeypatch.setattr(duckdb_store, "atomic_write_bytes", real)

    assert duckdb_store.migrate_price_store(legacy, legacy)
    directory = tmp_path / "validated" / "prices_daily"
    pd.testing.assert_frame_equal(_sorted(duckdb_store.load_prices(legacy)), _sorted(before))
    assert not (directory / ".migration").exists()
    assert {path.name for path in directory.glob("*.parquet")} == {
        entry["file"] for entry in _manifest(tmp_path)["months"].values()}


def test_an_empty_id_list_reads_no_part_and_keeps_the_columns(monkeypatch, tmp_path):
    _commit(monkeypatch, tmp_path, _bars(_IDS[:2], _DAYS), _T0)
    full = _load(tmp_path)
    monkeypatch.setattr(duckdb_store.pq, "read_table", lambda *_a, **_k: pytest.fail("a part was read"))

    empty = _load(tmp_path, etf_ids=[])

    assert empty.empty and list(empty.columns) == list(full.columns)
    assert list(_load(tmp_path, etf_ids=[], columns=["etf_id", "close"]).columns) == ["etf_id", "close"]


def test_stored_columns_are_the_union_over_the_parts_without_reading_rows(monkeypatch, tmp_path):
    _commit(monkeypatch, tmp_path, _bars(_IDS[:2], _DAYS).drop(columns="capital_gains"), _T0)
    _commit(monkeypatch, tmp_path, _bars(_IDS[:2], [_NEW_DAY]), _T1, replace_ids=())
    store = _paths(tmp_path)["compatibility_path"]
    full = _load(tmp_path)
    monkeypatch.setattr(duckdb_store.pq, "read_table", lambda *_a, **_k: pytest.fail("rows were read"))

    assert sorted(duckdb_store.stored_price_columns(store)) == sorted(full.columns)
    missing = tmp_path / "none" / "prices.parquet"
    with pytest.raises(FileNotFoundError):
        duckdb_store.stored_price_columns(missing)
    assert not missing.parent.exists()


def test_a_store_exists_as_a_month_store_or_a_legacy_file_and_the_check_creates_nothing(monkeypatch, tmp_path):
    store = _paths(tmp_path)["compatibility_path"]
    assert not duckdb_store.price_store_exists(store)
    assert not store.parent.exists()
    store.parent.mkdir(parents=True)
    _bars(_IDS[:1], _DAYS[:3]).to_parquet(store, index=False)
    assert duckdb_store.price_store_exists(store)
    store.unlink()
    _commit(monkeypatch, tmp_path, _bars(_IDS[:1], _DAYS[:3]), _T0)
    assert duckdb_store.price_store_exists(store)


def test_a_forced_sample_replaces_an_existing_month_store(monkeypatch, tmp_path):
    _commit(monkeypatch, tmp_path, _bars(_IDS[:2], _DAYS), _T0)
    store = _paths(tmp_path)["compatibility_path"]
    sample = tmp_path / "sample_prices.csv"
    recent = pd.bdate_range(end=pd.Timestamp.today().normalize() - pd.offsets.BDay(1), periods=300)
    _bars(["SAMPLE"], recent).assign(source="sample").to_csv(sample, index=False)
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", store)
    monkeypatch.setattr(duckdb_store, "ensure_sample_files", lambda *_args, **_kwargs: (sample, None))
    for name, path in _paths(tmp_path).items():
        monkeypatch.setitem(import_pipeline.commit_price_import.__kwdefaults__, name, path)

    duckdb_store.initialise_store(SimpleNamespace(data=SimpleNamespace(allow_synthetic_sample_data=True)),
                                  force_sample=True)

    assert sorted(duckdb_store.load_prices(store)["etf_id"].unique()) == ["SAMPLE"]
    assert not store.is_file()  # through the month store, never a legacy file beside it


@pytest.mark.parametrize("utc_dates", [False, True], ids=["naive-dates", "utc-dates"])
def test_migration_keeps_every_stamp_and_heals_only_what_the_whole_store_commit_healed(tmp_path, utc_dates):
    stamped = _bars(_IDS[:3], _DAYS)
    at = pd.Timestamp("2026-03-03 22:00", tz="UTC")
    stamped["ingested_at"] = at
    stamped["known_at"] = at
    stamped["available_at"] = (stamped["date"].dt.tz_localize("UTC") + pd.Timedelta(hours=23)).where(
        stamped["etf_id"].ne("I00"), at)  # (a) fully stamped, available at two different rules
    stamped.loc[stamped["etf_id"].eq("I01"), "known_at"] = pd.NaT  # (b) ingested_at without known_at
    unstamped = _bars(_IDS[3:5], _DAYS)  # (c) no stamp columns
    stamps = ["ingested_at", "known_at", "available_at"]
    for name, frame in {"stamped": stamped, "unstamped": unstamped}.items():
        if utc_dates:
            frame["date"] = frame["date"].dt.tz_localize("UTC")
        legacy = tmp_path / name / "prices_daily.parquet"
        legacy.parent.mkdir(parents=True)
        frame.to_parquet(legacy, index=False)
        # The pre-change rule: the next whole-store commit kept each unchanged row's stamps (stamp(stored, merged)).
        naive = frame.assign(date=pd.to_datetime(frame["date"]).dt.tz_localize(None))
        old = import_pipeline.stamp_price_availability(naive, naive, retrieved_at=_T1)

        assert duckdb_store.migrate_price_store(legacy, legacy)
        legacy.unlink()

        migrated = duckdb_store.load_prices(legacy)
        order = ["etf_id", "date"]
        old = old.assign(date=old["date"].dt.date).sort_values(order, kind="stable").reset_index(drop=True)
        migrated = migrated.sort_values(order, kind="stable").reset_index(drop=True)
        for column in stamps:
            expected = pd.to_datetime(old[column], utc=True)
            actual = pd.to_datetime(migrated[column], utc=True) if column in migrated else pd.Series(pd.NaT, index=migrated.index)
            pd.testing.assert_series_equal(actual, expected, check_names=False, check_dtype=False)


def test_a_month_rewritten_without_stamps_reads_together_with_a_stamped_month(monkeypatch, tmp_path):
    october = _bars(["X"], pd.bdate_range("2026-10-01", "2026-10-30"))  # no stamp columns: migrated unstamped
    paths = _paths(tmp_path)
    paths["clean_path"].parent.mkdir(parents=True)
    october.to_parquet(paths["clean_path"], index=False)
    _commit(monkeypatch, tmp_path, _bars(["X"], pd.bdate_range("2026-11-02", "2026-11-30")), _T0, replace_ids=())
    rows = _load(tmp_path)
    scaled = rows.assign(adjusted_close=rows["adjusted_close"] * 0.99).drop(columns=["ingested_at", "known_at", "available_at"])

    _commit(monkeypatch, tmp_path, scaled, _T1, replace_ids=["X"])

    after = _load(tmp_path)
    assert len(after) == len(rows) and str(after["known_at"].dtype) == "datetime64[ns, UTC]"
    assert after.loc[after["date"].lt(date(2026, 11, 1)), "known_at"].isna().all()


def test_a_legacy_file_with_text_stamps_migrates_and_commits_with_the_stamps_of_the_whole_store_commit(monkeypatch, tmp_path):
    october = _bars(["X", "Y"], pd.bdate_range("2026-10-01", "2026-10-30"))
    october["known_at"] = (october["date"] + pd.Timedelta(hours=23)).dt.strftime("%Y-%m-%dT%H:%M:%SZ")  # an older writer's text
    october.loc[0, "known_at"] = "not a time"
    paths = _paths(tmp_path)
    paths["clean_path"].parent.mkdir(parents=True)
    october.to_parquet(paths["clean_path"], index=False)
    expected = import_pipeline.stamp_price_availability(october, october, retrieved_at=_T0)["known_at"]  # the old rule

    _commit(monkeypatch, tmp_path, _bars(["X"], pd.bdate_range("2026-11-02", "2026-11-30")), _T0, replace_ids=())

    rows = _load(tmp_path, end=date(2026, 10, 31)).sort_values(["etf_id", "date"], kind="stable").reset_index(drop=True)
    assert str(rows["known_at"].dtype) == "datetime64[ns, UTC]"
    pd.testing.assert_series_equal(rows["known_at"], pd.to_datetime(expected, utc=True).reset_index(drop=True), check_names=False)


def test_a_date_bounded_read_has_the_dtypes_of_the_full_read(monkeypatch, tmp_path):
    january = _bars(_IDS[:2], pd.bdate_range("2026-01-02", "2026-01-30"))
    _commit(monkeypatch, tmp_path, january.assign(volume=january["volume"].astype("int64")), _T0)
    _commit(monkeypatch, tmp_path, _bars(_IDS[:2], pd.bdate_range("2026-02-02", "2026-02-27")), _T1, replace_ids=())

    full = _load(tmp_path)
    bounded = _load(tmp_path, end=date(2026, 1, 31))

    assert full["volume"].dtype == "float64"
    pd.testing.assert_frame_equal(bounded, full[full["date"].le(date(2026, 1, 31))].reset_index(drop=True))


def test_a_commit_that_changes_no_part_keeps_the_generation_and_the_rollback(monkeypatch, tmp_path):
    base = _bars(_IDS[:2], _DAYS)
    _commit(monkeypatch, tmp_path, base, _T0)
    first = _load(tmp_path)
    changed = base.assign(close=base["close"] * 1.02)
    _commit(monkeypatch, tmp_path, changed, _T1)
    directory = tmp_path / "validated" / "prices_daily"
    manifest, previous = _manifest(tmp_path), (directory / "manifest.previous.json").read_bytes()
    later = datetime(2026, 3, 5, 22, 0, tzinfo=timezone.utc)

    for frame, mode in ((changed.iloc[0:0], {"replace_ids": ()}), (changed, {}),
                        (changed[changed["date"].ge("2026-03-01")], {"replace_ids": ()})):
        commit = _commit(monkeypatch, tmp_path, frame, later, **mode)
        assert _manifest(tmp_path) == manifest and (directory / "manifest.previous.json").read_bytes() == previous
        assert commit.checksum == manifest["digest"] and commit.rows == manifest["rows"]
        assert json.loads(commit.metadata_path.read_text(encoding="utf-8"))["checksum"] == manifest["digest"]

    import_pipeline.rollback_latest_price_import(**{k: v for k, v in _paths(tmp_path).items() if k != "raw_dir"})
    pd.testing.assert_frame_equal(_load(tmp_path), first)


def test_a_default_read_without_a_matching_row_is_empty_with_the_store_columns(monkeypatch, tmp_path):
    _commit(monkeypatch, tmp_path, _bars(_IDS[:2], _DAYS), _T0)
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", _paths(tmp_path)["compatibility_path"])
    config = SimpleNamespace(data=SimpleNamespace(allow_synthetic_sample_data=False))
    full = duckdb_store.load_prices(config=config)
    columns = ["etf_id", "date", "known_at"]

    for filters in ({"etf_ids": ["NEW"]}, {"etf_ids": []}, {"start": date(2027, 1, 1)}):
        narrow = duckdb_store.load_prices(config=config, columns=columns, **filters)
        whole = duckdb_store.load_prices(config=config, **filters)
        assert narrow.empty and list(narrow.columns) == columns and "status" not in narrow.attrs, filters
        assert whole.empty and whole.dtypes.equals(full.dtypes), filters


def test_a_single_instrument_read_skips_the_row_groups_of_other_instruments(monkeypatch, tmp_path):
    import pyarrow.dataset as ds

    ids = [f"S{number:04d}" for number in range(1500)]
    _commit(monkeypatch, tmp_path, _bars(ids, pd.bdate_range("2026-01-02", "2026-01-30")), _T0)
    part = tmp_path / "validated" / "prices_daily" / _manifest(tmp_path)["months"]["2026-01"]["file"]
    groups = pq.ParquetFile(part).metadata.num_row_groups
    assert groups > 1
    full = _load(tmp_path)
    real, read = ds.FileSystemDataset, []

    def scanned(fragments, *args, **kwargs):  # the row groups the read scans
        read.extend(group.id for piece in fragments for group in piece.row_groups)
        return real(fragments, *args, **kwargs)

    monkeypatch.setattr(ds, "FileSystemDataset", scanned)
    one = _load(tmp_path, etf_ids=[ids[700]])
    monkeypatch.setattr(ds, "FileSystemDataset", real)

    pd.testing.assert_frame_equal(one, full[full["etf_id"].eq(ids[700])].reset_index(drop=True))
    assert 0 < len(read) < groups


def test_a_spill_left_after_the_manifest_is_removed_by_the_next_migration_call_or_commit(monkeypatch, tmp_path):
    legacy = tmp_path / "validated" / "prices_daily.parquet"
    legacy.parent.mkdir(parents=True)
    _bars(_IDS[:2], _DAYS).to_parquet(legacy, index=False)
    assert duckdb_store.migrate_price_store(legacy, legacy)
    spill = tmp_path / "validated" / "prices_daily" / ".migration"

    spill.mkdir()
    (spill / "2026-01.parquet").write_bytes(b"a crash after the manifest write")
    assert duckdb_store.migrate_price_store(legacy, legacy) is False
    assert not spill.exists()
    spill.mkdir()
    (spill / "2026-01.parquet").write_bytes(b"a crash after the manifest write")
    _commit(monkeypatch, tmp_path, _bars(_IDS[:2], [_NEW_DAY]), _T1, replace_ids=())
    assert not spill.exists()


def test_a_delta_stores_the_stamps_of_todays_commit_for_every_kind_of_change(monkeypatch, tmp_path):
    """Revised, back-filled, shortened, new, keyed in a month without rows, and unstamped stored rows (U)."""

    plain = pd.concat([_bars(_IDS[:2] + _IDS[3:4] + _IDS[5:], _DAYS), _bars([_IDS[2]], _DAYS[_DAYS >= "2026-01-15"]),
                       _bars([_IDS[4]], _DAYS[_DAYS >= "2026-02-02"])], ignore_index=True)
    plain = plain[~(plain["etf_id"].eq("I03") & plain["date"].eq("2026-01-15"))]
    unstamped = _bars(["U"], _DAYS).assign(actions_evidenced=False)
    none = pd.Series(pd.NaT, index=unstamped.index, dtype="datetime64[ns, UTC]")
    stored = pd.concat([import_pipeline.stamp_price_availability(None, plain, retrieved_at=_T0),
                        unstamped.assign(ingested_at=none, known_at=none, available_at=none)], ignore_index=True)
    paths = _paths(tmp_path)
    paths["clean_path"].parent.mkdir(parents=True)
    stored.to_parquet(paths["clean_path"], index=False)  # migrated by the commit
    rows = pd.concat([plain, unstamped], ignore_index=True)
    revised = rows[(rows["etf_id"].eq("I00") & rows["date"].eq("2026-03-02"))
                   | (rows["etf_id"].eq("I01") & rows["date"].eq("2026-01-01"))].assign(
        adjusted_close=lambda frame: frame["adjusted_close"] * 1.01)
    upserted = pd.concat([revised, _bars(["I03"], [pd.Timestamp("2026-01-15")]),
                          _bars(["I04"], pd.bdate_range("2025-12-01", "2025-12-05"))], ignore_index=True)
    replaced = pd.concat([_bars(["I02"], _DAYS[_DAYS >= "2026-01-20"], scale=0.98),
                          _bars(["NEW"], pd.bdate_range("2026-02-02", "2026-03-03"))], ignore_index=True)
    upserted_keys = pd.MultiIndex.from_frame(upserted[["etf_id", "date"]])
    whole = pd.concat([rows[~rows["etf_id"].eq("I02")
                            & ~pd.MultiIndex.from_frame(rows[["etf_id", "date"]]).isin(upserted_keys)],
                       upserted, replaced], ignore_index=True)
    expected = _todays_store(stored, whole, _T1, tmp_path / "today.parquet")

    _commit(monkeypatch, tmp_path, pd.concat([upserted, replaced], ignore_index=True), _T1, replace_ids=["I02", "NEW"])

    actual = _sorted(_load(tmp_path))
    pd.testing.assert_frame_equal(actual, _sorted(expected))
    assert actual.loc[actual["etf_id"].eq("U"), "known_at"].isna().all()
    restamped = actual[actual["known_at"] == pd.Timestamp(_T1)]
    assert {("I03", date(2026, 1, 16)), ("I04", date(2025, 12, 1))} <= set(zip(restamped["etf_id"], restamped["date"]))


def test_a_delta_stamps_only_the_rows_of_its_instruments(monkeypatch, tmp_path):
    ids = [f"M{number:02d}" for number in range(50)]
    days = pd.bdate_range("2026-01-02", "2026-02-27")
    base = _bars(ids, days)
    _commit(monkeypatch, tmp_path, base, _T0)
    delta = base[base["etf_id"].isin(ids[:2]) & base["date"].ge("2026-02-01")]
    delta = delta.assign(adjusted_close=delta["adjusted_close"] * 1.01)
    real, seen = import_pipeline._session_gross, []

    def spy(frame, keys, before=None):
        seen.append((set(keys.get_level_values(0)), len(frame), 0 if before is None else len(before)))
        return real(frame, keys, before)

    monkeypatch.setattr(import_pipeline, "_session_gross", spy)

    _commit(monkeypatch, tmp_path, delta, _T1, replace_ids=())

    assert seen == [(set(ids[:2]), len(delta), 2)] * 2  # the new and the stored rows, each with one bar before


def _reference_load(path: Path, columns=None, etf_ids=None, start=None, end=None, gate=None) -> pd.DataFrame:
    """``load_prices`` of a month store as it was before the lean conversion (ef9426fc): the whole sorted Arrow table
    to pandas, a ``date`` object per row. ``gate``: the config of the synthetic gate of the default path."""

    import pyarrow.compute as pc
    import pyarrow.dataset as ds

    manifest = duckdb_store.read_price_manifest(path)
    read = None if columns is None else list(dict.fromkeys([*columns, *(["source"] if gate is not None else [])]))
    payload, schema = json.loads(manifest), duckdb_store.price_manifest_schema(manifest)
    directory = duckdb_store.price_manifest_path(path).parent
    files = [directory / entry["file"] for month, entry in sorted(payload["months"].items())
             if (start is None or month >= f"{start:%Y-%m}") and (end is None or month <= f"{end:%Y-%m}")]
    conditions = [*([ds.field("etf_id").isin(sorted(etf_ids))] if etf_ids is not None else []),
                  *([ds.field("date") >= pd.Timestamp(start)] if start is not None else []),
                  *([ds.field("date") <= pd.Timestamp(end)] if end is not None else [])]
    wanted = None if read is None else [name for name in dict.fromkeys([*read, "etf_id", "date"]) if name in schema.names]
    condition = None
    for item in conditions:
        condition = item if condition is None else condition & item
    table = ds.dataset(files, schema=schema, format="parquet").to_table(columns=wanted, filter=condition)
    table = table.take(pc.sort_indices(table, sort_keys=[("etf_id", "ascending"), ("date", "ascending")]))
    frame = table.to_pandas()
    for name in read or ():
        if name not in frame.columns:
            frame[name] = None
    if gate is not None and not frame.empty:
        frame = duckdb_store._without_synthetic(frame, gate)
    frame["date"] = pd.to_datetime(frame["date"]).dt.date
    if "calendar_identity" in frame.columns:
        frame["calendar_identity"] = frame["calendar_identity"].map(duckdb_store._normalise_calendar_identity)
    return frame if columns is None else frame[list(columns)]


def _mixed_store(root: Path) -> Path:
    """Three month parts written out of instrument order, with nulls in stamps, bools, strings and numbers, a part
    without ``provider`` and one whose ``volume`` is an integer column."""

    path = root / "validated" / "prices_daily.parquet"
    directory = duckdb_store.price_manifest_path(path).parent
    directory.mkdir(parents=True)
    known = pd.Timestamp("2026-01-10 21:00", tz="UTC")
    parts = {
        "2025-11": pd.DataFrame({
            "date": pd.to_datetime(["2025-11-27", "2025-11-28", "2025-11-27", "2025-11-28"]), "etf_id": ["B", "B", "A", "A"],
            "close": [1.0, 2.0, 3.0, None], "volume": [10, 11, 12, 13], "currency": ["EUR", None, "USD", "USD"],
            "source": ["yfinance", "synthetic_sample", "yfinance", "yfinance"], "is_adjusted": [True, None, False, True],
            "known_at": [known, pd.NaT, known, known], "provider": ["yfinance", None, "yfinance", "yfinance"],
            "calendar_identity": ['{"b":1,"a":2}', None, "not json", '{"calendar":"XETR"}']}),
        "2025-12": pd.DataFrame({
            "date": pd.to_datetime(["2025-12-01", "2025-12-01", "2025-12-02"]), "etf_id": ["C", "A", "A"],
            "close": [4.0, 5.0, 6.0], "volume": [None, 14.0, 15.0], "currency": ["GBp", "USD", "USD"],
            "source": ["yfinance"] * 3, "is_adjusted": [None, True, True], "known_at": [known, pd.NaT, known],
            "calendar_identity": [None, '{"calendar":"XNYS"}', '{"calendar":"XNYS"}']}),
        "2026-01": pd.DataFrame({
            "date": pd.to_datetime(["2026-01-05", "2026-01-05", "2026-01-05", "2026-01-06"]), "etf_id": ["C", "B", "A", "A"],
            "close": [7.0, 8.0, 9.0, 10.0], "volume": [16.0, 17.0, None, 18.0], "currency": ["GBp", "EUR", "USD", "USD"],
            "source": ["yfinance", "sample_generator", "yfinance", "yfinance"], "is_adjusted": [True, True, None, True],
            "known_at": [known, known, known, pd.NaT], "provider": [None, "yfinance", "yfinance", "yfinance"],
            "calendar_identity": [None, None, '{"calendar":"XNYS"}', None]}),
    }
    entries = {month: duckdb_store.write_price_part(directory, month, 1, frame) for month, frame in parts.items()}
    schema = duckdb_store.price_store_schema(*(pq.read_schema(directory / entry["file"]) for entry in entries.values()))
    (directory / duckdb_store.PRICE_MANIFEST).write_bytes(duckdb_store.price_manifest_payload(1, entries, schema=schema))
    return path


@pytest.mark.parametrize("filters", [
    {}, {"columns": ["close", "date", "pit_basis", "etf_id"]}, {"columns": ["etf_id", "date", "source", "currency"]},
    {"etf_ids": ["A", "C"]}, {"start": date(2025, 11, 28), "end": date(2025, 12, 31)}, {"start": date(2026, 1, 1)},
    {"etf_ids": ["C", "B"], "start": date(2026, 1, 1)}, {"etf_ids": ["A"], "end": date(2025, 12, 1), "columns": ["date", "close"]},
    {"etf_ids": ["Z"]}, {"etf_ids": ["A", "B", "C"], "start": date(2025, 11, 28), "end": date(2026, 1, 5)},
])
def test_the_lean_read_returns_the_frame_of_the_earlier_read_with_one_date_object_per_session(tmp_path, filters):
    path = _mixed_store(tmp_path)

    frame = duckdb_store.load_prices(path, **filters)

    pd.testing.assert_frame_equal(frame, _reference_load(path, **filters), check_exact=True)
    if "date" in frame.columns:
        assert len({id(value) for value in frame["date"]}) == frame["date"].nunique()  # one object per distinct date


@pytest.mark.parametrize("columns", [None, ["etf_id", "date", "close"]])
@pytest.mark.parametrize("allow_synthetic", [False, True])
def test_the_lean_read_keeps_the_synthetic_gate_of_the_default_path(monkeypatch, tmp_path, columns, allow_synthetic):
    path = _mixed_store(tmp_path)
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", path)
    config = SimpleNamespace(data=SimpleNamespace(allow_synthetic_sample_data=allow_synthetic))

    frame = duckdb_store.load_prices(config=config, columns=columns)

    pd.testing.assert_frame_equal(frame, _reference_load(path, columns, gate=config), check_exact=True)
    assert len(frame) == (11 if allow_synthetic else 9)


class _RecordedScan:
    """A dataset whose ``to_table`` calls are recorded as (source, filter); everything else is the dataset itself."""

    def __init__(self, inner, source: str, seen: list) -> None:
        self._inner, self._source, self._seen = inner, source, seen

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    def to_table(self, *args, **kwargs):
        self._seen.append((self._source, kwargs.get("filter")))
        return self._inner.to_table(*args, **kwargs)


@pytest.mark.parametrize("filters", [{"etf_ids": ["A", "C"]}, {"start": date(2025, 12, 1)}, {"etf_ids": ["B"], "end": date(2025, 12, 31)}])
def test_a_filtered_read_scans_the_parts_without_a_row_filter(monkeypatch, tmp_path, filters):
    """A row filter in the parquet scan left the scanned buffers where the sorted table could not reuse them: an
    all-column read of the 4,260 enabled ids took 7.4 GB, the unfiltered read 4.4 GB (21.7 M rows, 2026-12-11). The
    scan reads the row groups that the statistics keep; the rows are selected on the key columns."""

    path = _mixed_store(tmp_path)
    expected = _reference_load(path, **filters)
    seen: list = []
    real_dataset, real_files = duckdb_store.ds.dataset, duckdb_store.ds.FileSystemDataset

    def dataset(source, *args, **kwargs):
        return _RecordedScan(real_dataset(source, *args, **kwargs), "table" if isinstance(source, pa.Table) else "parts", seen)

    monkeypatch.setattr(duckdb_store.ds, "dataset", dataset)
    monkeypatch.setattr(duckdb_store.ds, "FileSystemDataset", lambda *args, **kwargs: _RecordedScan(real_files(*args, **kwargs), "parts", seen))

    frame = duckdb_store.load_prices(path, **filters)

    pd.testing.assert_frame_equal(frame, expected, check_exact=True)
    assert [row_filter is None for source, row_filter in seen if source == "parts"] == [True]  # one scan, no row filter
