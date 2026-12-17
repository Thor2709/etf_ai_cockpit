"""The paper-bot price readers read the month store (no single file), and read only what they ask for."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.application import feature_observations
from etf_cockpit.application.derived_cache import FEATURE_WARMUP_DAYS
from etf_cockpit.application.feature_service import _FEATURE_PRICE_COLUMNS
from etf_cockpit.data import duckdb_store, import_pipeline
from etf_cockpit.data.providers import ProviderResult
from etf_cockpit.portfolio import paper_bot_challengers as challengers
from etf_cockpit.portfolio import paper_bots as bots
from etf_cockpit.portfolio import paper_bots_execution as execution
from tests.test_paper_bot_challengers import FX, PRICES, _at, _bars as _challenger_bars, _iso, _write
from tests.test_price_store_partitions import _bars, _clock

_T0 = datetime(2026, 3, 3, 22, 0, tzinfo=timezone.utc)
_T1 = datetime(2026, 3, 4, 22, 0, tzinfo=timezone.utc)
_DAYS = pd.bdate_range("2026-01-02", "2026-03-03")  # two stored months
_IDS = ["VWCE", "AAA", "BBB"]


def _month_store(monkeypatch, root: Path) -> Path:
    """The committed month store of ``root`` (``commit_price_import``); the single file never exists."""

    monkeypatch.setattr(import_pipeline, "datetime", _clock(_T0))
    path = root / execution.PRICE_FILE_RELATIVE
    import_pipeline.commit_price_import(
        ProviderResult("yfinance", "prices", "ok", "test", _bars(_IDS, _DAYS)),
        clean_path=root / "data" / "clean" / "prices.parquet", compatibility_path=path,
        raw_dir=root / "raw", snapshots_dir=root / "snapshots",
    )
    assert not path.exists() and duckdb_store.price_manifest_path(path).is_file()
    return path


def _spy(monkeypatch, module, key: str) -> list:
    """Record ``key`` of every ``load_prices`` call made through ``module``."""

    seen: list = []
    real = duckdb_store.load_prices
    monkeypatch.setattr(module, "load_prices", lambda *args, **kwargs: seen.append(kwargs.get(key)) or real(*args, **kwargs), raising=False)
    return seen


def test_price_book_reads_the_month_store_and_only_the_instruments_asked_for(monkeypatch, tmp_path: Path) -> None:
    path = _month_store(monkeypatch, tmp_path)
    seen = _spy(monkeypatch, execution, "etf_ids")

    book = execution.PriceBook.from_root(tmp_path, benchmark_id="VWCE")

    assert book.usable, book.error
    assert book.sessions == [day.date() for day in _DAYS]
    assert seen == [["VWCE"]]
    day = _DAYS[40].date()
    assert book.bar("AAA", day, known_by=_T1) is not None
    assert book.last_bar("aaa", day) is not None and book.action_bars("AAA")
    assert book.bar("ZZZ", day) is None  # not in the store: no bar, no error
    assert seen == [["VWCE"], ["AAA"], ["ZZZ"]]  # one read per instrument asked for, none for BBB
    assert set(book._bars) == {"VWCE", "AAA", "ZZZ"}
    whole = execution.PriceBook(duckdb_store.load_prices(path), known_at=None, benchmark_id="VWCE")
    for instrument in ("VWCE", "AAA"):  # the same bars as the book that holds the whole store
        assert book.action_bars(instrument) == whole.action_bars(instrument)
        assert book.last_bar(instrument, day, known_by=_T1) == whole.last_bar(instrument, day, known_by=_T1)
    assert book.benchmark_check(_T1)[0].equals(whole.benchmark_check(_T1)[0])


def test_replay_price_book_is_lazy_with_the_reconstructed_rule_and_first_dates_need_the_whole_store(monkeypatch, tmp_path: Path) -> None:
    _month_store(monkeypatch, tmp_path)

    lazy = execution.PriceBook.from_root(tmp_path, reconstructed=True)
    whole = execution.PriceBook.from_root(tmp_path, reconstructed=True, eager=True)

    assert lazy.pit_basis == whole.pit_basis == "reconstructed"
    day, known_by = _DAYS[30].date(), _T0 - timedelta(days=1)
    assert lazy.bar("BBB", day, known_by=known_by) == whole.bar("BBB", day, known_by=known_by)
    assert lazy.bar("BBB", day, known_by=known_by) is not None  # known at its session close, not at the stored T0
    with pytest.raises(ValueError, match="eager"):
        lazy.first_price_dates()
    assert whole.first_price_dates() == {instrument: _DAYS[0].date() for instrument in _IDS}


def test_a_duplicate_session_of_an_instrument_that_is_asked_for_fails_closed(tmp_path: Path) -> None:
    rows = _bars(["VWCE", "AAA"], _DAYS[:5])
    rows = import_pipeline.stamp_price_availability(None, rows, retrieved_at=_T0)
    path = tmp_path / execution.PRICE_FILE_RELATIVE
    path.parent.mkdir(parents=True)
    pd.concat([rows, rows[rows["etf_id"] == "AAA"].head(1)]).to_parquet(path, index=False)  # single-file fixture

    book = execution.PriceBook.from_root(tmp_path)

    assert book.usable  # the benchmark is clean
    for read in (lambda: book.bar("AAA", _DAYS[0].date()), lambda: book.last_bar("AAA", _DAYS[4].date())):
        with pytest.raises(ValueError, match="AAA: Price history has duplicate instrument sessions"):
            read()
    assert book.error == "Price history has duplicate instrument sessions." and not book.usable  # as the whole book did
    assert not execution.PriceBook.from_root(tmp_path, eager=True).usable


def test_the_paper_readers_create_no_sample_store_on_an_empty_default_root(monkeypatch, tmp_path: Path) -> None:
    from etf_cockpit.portfolio import paper_bots_readiness as readiness

    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", tmp_path / execution.PRICE_FILE_RELATIVE)
    monkeypatch.setattr(duckdb_store, "initialise_store", lambda *_a, **_k: pytest.fail("a sample store was created"))

    book = execution.PriceBook.from_root(tmp_path)
    inputs = readiness.load_benchmark_inputs(tmp_path)

    assert book.error == "Price history unavailable: FileNotFoundError." and not book.usable
    assert inputs.prices.empty and inputs.unavailable["prices"].startswith("FileNotFoundError")


def test_known_prices_reads_the_month_store_up_to_the_cutoff(monkeypatch, tmp_path: Path) -> None:
    _month_store(monkeypatch, tmp_path)
    cutoff = _T0 + timedelta(hours=1)
    ends = _spy(monkeypatch, challengers, "end")

    frame = challengers.known_prices(tmp_path, cutoff)

    assert ends == [cutoff.date()]
    assert len(frame) == len(_IDS) * len(_DAYS) and {"open", "known_at", "etf_id"} <= set(frame.columns)
    assert frame["date"].map(type).eq(type(cutoff.date())).all()
    assert challengers.known_prices(tmp_path, _T0 - timedelta(hours=1)).empty  # every bar was stamped at T0


def _bars_and_fx(days: pd.DatetimeIndex) -> tuple[pd.DataFrame, pd.DataFrame]:
    prices = pd.concat([
        _challenger_bars("AAA", days, np.linspace(10.0, 14.0, len(days)), currency="USD"),
        _challenger_bars("VWCE", days, np.linspace(100.0, 120.0, len(days))),
    ])
    fx = pd.DataFrame({
        "as_of_date": days.date, "base_currency": "USD", "quote_currency": "EUR", "rate": 0.9,
        "source": "fixture", "ingested_at": [_iso(_at(day, "17:00:00")) for day in days],
    })
    return prices, fx


def _single_file_and_month_store_roots(tmp_path: Path, days: pd.DatetimeIndex) -> tuple[Path, Path]:
    prices, fx = _bars_and_fx(days)
    single, month = tmp_path / "single", tmp_path / "month"
    for root in (single, month):
        _write(root, PRICES, prices)
        _write(root, FX, fx)
    stored = month / PRICES
    assert duckdb_store.migrate_price_store(stored, stored)
    stored.unlink()
    return single, month


def test_feature_vintage_from_the_month_store_equals_the_single_file_one_and_reads_only_feature_columns(
    monkeypatch, tmp_path: Path,
) -> None:
    days = pd.bdate_range("2026-07-01", periods=80)
    session, known_at = days[-1].date(), _at(days[-1], "21:40:00")
    single, month = _single_file_and_month_store_roots(tmp_path, days)
    read_all = challengers.known_prices
    with monkeypatch.context() as patch:  # the reference: every column of the single file
        patch.setattr(feature_observations, "_known_prices", lambda root, at, columns=None, start=None: read_all(root, at))
        expected = feature_observations.record_feature_observations(single, session, known_at)
    columns = _spy(monkeypatch, challengers, "columns")

    actual = feature_observations.record_feature_observations(month, session, known_at)

    assert expected is not None and actual is not None
    pd.testing.assert_frame_equal(pd.read_parquet(actual), pd.read_parquet(expected))
    assert set(columns[-1]) == {"known_at", "etf_id", "date", "adjusted_close", "close", "volume", "currency"}  # not is_adjusted
    assert set(columns[-1]) <= {"known_at", *_FEATURE_PRICE_COLUMNS}


def test_challenger_prices_from_the_month_store_equal_the_single_file_ones_and_read_only_their_columns(
    monkeypatch, tmp_path: Path,
) -> None:
    days = pd.bdate_range("2026-07-01", periods=80)
    cutoff = _at(days[-1], "21:40:00") + timedelta(days=1)
    single, month = _single_file_and_month_store_roots(tmp_path, days)
    read_all = challengers.known_prices
    with monkeypatch.context() as patch:  # the reference: every column of the single file
        patch.setattr(challengers, "known_prices", lambda root, at, columns=None: read_all(root, at))
        expected = challengers._eur_adjusted_prices(single, cutoff)
    columns = _spy(monkeypatch, challengers, "columns")

    actual = challengers._eur_adjusted_prices(month, cutoff)

    assert not actual.empty and "volume" not in actual.columns and "volume" in expected.columns
    order = ["etf_id", "date"]  # known_at stays as the fixture stored it (ISO text): compare it parsed to UTC on both sides

    def utc(frame):
        return frame.assign(known_at=pd.to_datetime(frame["known_at"], utc=True)).sort_values(order).reset_index(drop=True)

    pd.testing.assert_frame_equal(utc(actual), utc(expected[actual.columns]))
    assert set(columns[-1]) == {"etf_id", "date", "known_at", "adjusted_close", "close", "currency", "is_adjusted"}
def test_feature_vintage_reads_the_rows_of_the_calculation_window_only_and_equals_the_whole_history_one(
    monkeypatch, tmp_path: Path,
) -> None:
    days = pd.bdate_range("2023-07-03", "2026-09-30")  # three years
    session, known_at = days[-1].date(), _at(days[-1], "21:40:00")
    prices, fx = _bars_and_fx(days)
    early = (prices["etf_id"] == "AAA") & (prices["date"] < days[300].date())
    prices.loc[early, ["adjusted_close", "close"]] *= 3.0  # the all-time high of AAA lies before the window
    single, month = tmp_path / "single", tmp_path / "month"
    for root in (single, month):
        _write(root, PRICES, prices)
        _write(root, FX, fx)
    assert duckdb_store.migrate_price_store(month / PRICES, month / PRICES)
    (month / PRICES).unlink()
    start = session.replace(year=session.year - 1)  # a resolved score-run window, as on the real store (2026-12-11)
    declaration = SimpleNamespace(start_date=start.isoformat(), end_date=session.isoformat(), decision_time=f"{session.isoformat()}T23:59:59+00:00")
    context = SimpleNamespace(resolution=SimpleNamespace(declaration=declaration), projection={}, identity={})
    monkeypatch.setattr(feature_observations, "_reference_context_from_inputs", lambda *_args, **_kwargs: context)
    read_all = challengers.known_prices
    with monkeypatch.context() as patch:  # the reference: every row and column
        patch.setattr(feature_observations, "_known_prices", lambda root, at, columns=None, start=None: read_all(root, at))
        expected = feature_observations.record_feature_observations(single, session, known_at)
    starts = _spy(monkeypatch, challengers, "start")

    actual = feature_observations.record_feature_observations(month, session, known_at)

    assert expected is not None and actual is not None
    pd.testing.assert_frame_equal(pd.read_parquet(actual), pd.read_parquet(expected))
    assert starts == [start - timedelta(days=FEATURE_WARMUP_DAYS)]  # declared window plus warm-up, not the whole history


def _per_row_admission(frame: pd.DataFrame, cut: datetime) -> pd.Series:
    """The admission of ``known_prices`` before 2026-12-11 (verbatim): one ``_parse_timestamp`` per row."""

    known = frame["known_at"].map(bots._parse_timestamp)
    return known.map(lambda value: value is not None and value <= cut) & frame["date"].map(lambda value: pd.notna(value) and value <= cut.date())


_CUT = datetime(2026, 3, 4, 22, 0, tzinfo=timezone.utc)
_STAMPS = [
    "2026-03-04T22:00:00Z", "2026-03-04T23:00:00+01:00", "2026-03-04T23:00:01+01:00", "2026-03-04T22:00:00.000001Z",
    "2026-03-01 12:00:00+05:30", "2026-03-04T21:00:00", "garbage", "", "nan", " ", None, float("nan"), pd.NaT, 1, True,
    datetime(2026, 3, 1, tzinfo=timezone.utc), datetime(2026, 3, 1), datetime(2026, 3, 4, 23, 0, tzinfo=timezone(timedelta(hours=1))),
    pd.Timestamp("2026-03-05", tz="UTC"), pd.Timestamp("2026-03-01 12:00", tz="Europe/Oslo"), pd.Timestamp("2026-03-01 12:00"),
    "2026-03-04T22:00:00Z", "2026-03-04T23:00:00+01:00",
]
_INSTANTS = ["2026-03-04T22:00:00Z", "2026-03-04T22:00:00.000001Z", "2026-03-01T00:00:00Z", None, "2026-03-04T21:59:59Z"]


@pytest.mark.parametrize("kind", ["mixed objects", "UTC stamps", "naive stamps", "mixed offsets"])
def test_known_price_admission_equals_the_per_row_parse(kind: str) -> None:
    stamps = {
        "mixed objects": pd.Series(_STAMPS, dtype=object),
        "UTC stamps": pd.Series(pd.to_datetime(_INSTANTS, utc=True, format="ISO8601")),
        "naive stamps": pd.Series(pd.to_datetime(_INSTANTS, utc=True, format="ISO8601").tz_convert(None)),
        "mixed offsets": pd.Series([pd.Timestamp("2026-03-04 23:00", tz="Europe/Oslo"), pd.Timestamp("2026-03-04 22:00", tz="UTC"),
                                    pd.Timestamp("2026-03-05 03:31", tz="Asia/Kolkata"), pd.NaT, None], dtype=object),
    }[kind]
    days = [date(2026, 3, 4), date(2026, 3, 5), None, date(2026, 3, 1), float("nan")]  # load_prices gives dates or nulls
    stamps = stamps.set_axis(range(7, 7 + len(stamps)))  # an index that is not 0..n-1
    frame = pd.DataFrame({"known_at": stamps, "date": [days[index % len(days)] for index in range(len(stamps))]}, index=stamps.index)
    frame = pd.concat([frame, frame.assign(date=date(2026, 3, 2))])  # every stamp with a date before the cut-off too

    expected = _per_row_admission(frame, _CUT)

    pd.testing.assert_series_equal(challengers._admitted(frame, _CUT), expected, check_names=False)
    assert not expected.all() and (expected.any() or kind == "naive stamps")  # a naive stamp is never admitted


def test_known_prices_parses_each_distinct_stamp_once(monkeypatch, tmp_path: Path) -> None:
    _month_store(monkeypatch, tmp_path)  # every bar stamped at T0
    seen: list = []
    real = bots._parse_timestamp
    monkeypatch.setattr(bots, "_parse_timestamp", lambda value: seen.append(value) or real(value))

    frame = challengers.known_prices(tmp_path, _T0 + timedelta(hours=1))

    assert len(frame) == len(_IDS) * len(_DAYS) and len(seen) == 1  # one stamp, one parse; not one per row
