"""The scoring, snapshot and service readers read the month store and only the rows they use."""

from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from etf_cockpit.application import backtest_service, feature_service, forecast_run, rank_validation_service, score_backfill, snapshot_builder
from etf_cockpit.core.config import load_config
from etf_cockpit.data import duckdb_store, import_pipeline, stock_fundamentals as stocks
from etf_cockpit.data import score_history_backfill as backfill_store
from etf_cockpit.data.providers import ProviderResult
from tests._pit_listing import verified_listing_history  # noqa: F401 (autouse)
from tests.test_constituent_metrics_producer import ISINS, _prices as _stock_prices, _run_import
from tests.test_score_backfill import AS_OF, CALENDAR, _prices, _series

_ROOT = Path(__file__).resolve().parents[1]


class _Stop(Exception):
    pass


def _commit(root: Path, frame: pd.DataFrame) -> Path:
    """The month store of ``frame`` under ``root``; the single file never exists. Returns its path key."""

    frame = frame.assign(date=pd.to_datetime(frame["date"]), provider="yfinance", actions_evidenced=True)
    compat = root / "validated" / "prices_daily.parquet"
    import_pipeline.commit_price_import(
        ProviderResult("yfinance", "prices", "ok", "test", frame), clean_path=root / "clean" / "prices.parquet",
        compatibility_path=compat, raw_dir=root / "raw" / "prices", snapshots_dir=root / "snapshots" / "prices",
    )
    assert not compat.exists() and duckdb_store.price_manifest_path(compat).is_file()
    return compat


def _spy(monkeypatch, module, seen: list[dict], *, stop: bool = False) -> None:
    real = duckdb_store.load_prices

    def spy(*args, **kwargs):
        seen.append(kwargs)
        if stop:
            raise _Stop
        return real(*args, **kwargs)

    monkeypatch.setattr(module, "load_prices", spy, raising=False)


def test_backfill_reads_the_month_store_for_the_enabled_ids_only_and_scores_as_the_whole_read(monkeypatch, tmp_path) -> None:
    config = load_config()
    compat = _commit(tmp_path / "store", pd.concat([_prices(config), _series("NOT_IN_THE_UNIVERSE", CALENDAR, 5)], ignore_index=True))
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", compat)
    seen: list[dict] = []
    _spy(monkeypatch, score_backfill, seen)
    narrow = score_backfill.backfill_score_history(
        tmp_path / "narrow", AS_OF, AS_OF, config=config, fx_rates=pd.DataFrame(), workers=1
    )
    whole = score_backfill.backfill_score_history(
        tmp_path / "whole", AS_OF, AS_OF, config=config, prices=duckdb_store.load_prices(compat), fx_rates=pd.DataFrame()
    )

    assert narrow.status == "available" and whole.status == "available"
    ids = set(seen[0]["etf_ids"])
    assert "NOT_IN_THE_UNIVERSE" not in ids and "VWCE" in ids and ids <= {item.id for item in config.universe.etfs}
    left = backfill_store.load_backfill_score_history(tmp_path / "narrow")
    right = backfill_store.load_backfill_score_history(tmp_path / "whole")
    assert len(left) > 0
    pd.testing.assert_frame_equal(left, right)  # same run ids, input hashes and scores


def _hard_case_store(tmp_path: Path, config, *, null_in: str | None = None) -> tuple[Path, str]:
    """A month store with the hard cases, its rows as written (migrated, no commit stamping); returns it and the enabled
    id that the listing history leaves out. Instruments: VWCE, two ETFs (one with a revised bar and a conflicting
    duplicate key), two stocks (one switches currency), the unlisted id (late ``known_at``), an id outside the universe;
    every other enabled id has no rows. `null_in` (`volume` or `is_adjusted`) stores that column as Arrow int64 or
    bool with its only null on a row of the unlisted id."""

    unlisted = [item for item in _eur_stocks(config) if item not in set(_prices(config)["etf_id"])][0]
    frame = pd.concat([_prices(config), _series(unlisted, CALENDAR, 7), _series("NOT_IN_THE_UNIVERSE", CALENDAR, 8)],
                      ignore_index=True)
    days = pd.to_datetime(frame["date"])
    frame["known_at"] = (days + pd.Timedelta(days=1, hours=6)).dt.tz_localize("UTC")
    frame["available_at"] = (days + pd.Timedelta(hours=22)).dt.tz_localize("UTC")
    frame["provider"], frame["actions_evidenced"] = "yfinance", True
    etf, _other_etf, stock = sorted(set(frame["etf_id"]) - {"VWCE", unlisted, "NOT_IN_THE_UNIVERSE"})[:3]
    revised = frame.index[frame["etf_id"].eq(etf)][-30]
    frame.loc[revised, ["close", "adjusted_close"]] *= 1.01
    frame.loc[revised, "known_at"] += pd.Timedelta(days=40)  # a later revision of one bar
    duplicate = frame.loc[[frame.index[frame["etf_id"].eq(etf)][-50]]].assign(close=1.0, adjusted_close=1.0)
    frame.loc[frame.index[frame["etf_id"].eq(stock)][-20:], "currency"] = "USD"  # mixed currencies
    frame.loc[frame["etf_id"].eq(unlisted), "known_at"] = pd.Timestamp("2042-01-01", tz="UTC")  # after the forward run: late, never scored
    frame = pd.concat([frame, duplicate], ignore_index=True)  # a conflicting duplicate key: validation blocks it
    if null_in is not None:
        frame[null_in] = frame[null_in].astype("Int64" if null_in == "volume" else "boolean")
        frame.loc[frame.index[frame["etf_id"].eq(unlisted)][5], null_in] = pd.NA
    legacy = tmp_path / "legacy.parquet"
    duckdb_store.write_prices(frame, legacy)
    path = tmp_path / "validated" / "prices_daily.parquet"
    assert duckdb_store.migrate_price_store(legacy, path)
    return path, unlisted


@pytest.mark.parametrize("column", ["volume", "is_adjusted"])
def test_the_backfill_frame_has_the_dtypes_of_the_whole_read_when_only_a_dropped_id_holds_a_null(
    monkeypatch, tmp_path, column
) -> None:
    # Arrow gives an int64 column float64 and a bool column object only when the rows read hold a null: the second
    # read, without the dropped id, must still give the whole read's dtype (int64 100 and float64 100.0 hash apart).
    from etf_cockpit.data.replay_membership import ListingHistory
    from tests._pit_listing import listed_since

    config = load_config()
    path, unlisted = _hard_case_store(tmp_path / "store", config, null_in=column)
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", path)
    history = listed_since([item.id for item in config.universe.etfs if item.id != unlisted])
    monkeypatch.setattr(ListingHistory, "from_root", classmethod(lambda cls, _root, **_: history))
    hist = score_backfill._historical_config(config, history)
    frames: dict[str, pd.DataFrame] = {}
    real = score_backfill.with_as_traded_factors
    label = "whole"

    def spy(frame):
        frames.setdefault(label, frame)
        return real(frame)

    monkeypatch.setattr(score_backfill, "with_as_traded_factors", spy)
    run = {"every": 20, "fx_rates": pd.DataFrame(), "config": config}
    whole = score_backfill.backfill_score_history(  # the old read: every column of every enabled id
        tmp_path / "whole", date(2022, 3, 1), AS_OF, prices=duckdb_store.load_prices(config=hist, etf_ids=hist.universe.enabled_ids), **run)
    label = "narrow"
    narrow = score_backfill.backfill_score_history(tmp_path / "narrow", date(2022, 3, 1), AS_OF, **run)

    assert whole.status == narrow.status == "available"
    assert str(frames["whole"][column].dtype) == ("float64" if column == "volume" else "object")
    assert unlisted not in set(frames["narrow"]["etf_id"])
    pd.testing.assert_frame_equal(frames["narrow"], frames["whole"].loc[frames["narrow"].index])
    for load in (backfill_store.load_backfill_score_history, backfill_store.load_backfill_eligibility):
        pd.testing.assert_frame_equal(load(tmp_path / "narrow", backfill_store.STORE_PROVENANCES),
                                      load(tmp_path / "whole", backfill_store.STORE_PROVENANCES))
    assert backfill_store.load_backfill_manifest(tmp_path / "narrow") == backfill_store.load_backfill_manifest(tmp_path / "whole")

def _eur_stocks(config) -> list[str]:
    return [item.id for item in config.universe.etfs if item.id in config.universe.enabled_ids and item.currency == "EUR"
            and item.instrument_type == "stock"]


@pytest.mark.parametrize("forward", [False, True])
def test_backfill_reads_every_column_only_for_the_ids_a_session_can_keep_and_scores_as_the_whole_read(
    monkeypatch, tmp_path, forward
) -> None:
    from datetime import datetime, timezone

    from etf_cockpit.data.replay_membership import ListingHistory
    from tests._pit_listing import listed_since

    config = load_config()
    path, unlisted = _hard_case_store(tmp_path / "store", config)
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", path)
    history = listed_since([item.id for item in config.universe.etfs if item.id != unlisted])
    monkeypatch.setattr(ListingHistory, "from_root", classmethod(lambda cls, _root, **_: history))
    start, end = (AS_OF, AS_OF) if forward else (date(2022, 3, 1), AS_OF)
    run = {"every": 1 if forward else 20, "fx_rates": pd.DataFrame(), "config": config,
           "completed_at": datetime(2041, 1, 1, tzinfo=timezone.utc) if forward else None}
    hist = score_backfill._historical_config(config, history)
    # The old read: every column of every enabled id, as the run read the store before.
    whole = score_backfill.backfill_score_history(
        tmp_path / "whole", start, end, prices=duckdb_store.load_prices(config=hist, etf_ids=hist.universe.enabled_ids), **run)
    seen: list[dict] = []
    _spy(monkeypatch, score_backfill, seen)
    narrow = score_backfill.backfill_score_history(tmp_path / "narrow", start, end, **run)

    assert whole.status == narrow.status == "available"
    wide = [item for item in seen if item.get("columns") is None]
    assert len(wide) == 1 and unlisted not in wide[0]["etf_ids"] and "VWCE" in wide[0]["etf_ids"]
    for load in (backfill_store.load_backfill_score_history, backfill_store.load_backfill_eligibility):
        pd.testing.assert_frame_equal(load(tmp_path / "narrow", backfill_store.STORE_PROVENANCES),
                                      load(tmp_path / "whole", backfill_store.STORE_PROVENANCES))
    assert backfill_store.load_backfill_manifest(tmp_path / "narrow") == backfill_store.load_backfill_manifest(tmp_path / "whole")
    log = backfill_store.load_backfill_eligibility(tmp_path / "narrow", backfill_store.STORE_PROVENANCES)
    assert log.loc[log["instrument_id"].eq(unlisted), "reasons"].str.startswith("excluded").all()


def test_the_backfill_store_loaders_hand_back_the_arrow_buffers_of_their_read(monkeypatch, tmp_path) -> None:
    # The 2.0 M row eligibility log held 1.2 GB of freed Arrow buffers in the default pool after its read (measured
    # 2026-12-11; frame 0.16 GB): the score run kept them to its end.
    import pyarrow as pa

    log = pd.DataFrame({"as_of_date": ["2022-06-30"] * 3, "instrument_id": ["A", "B", "C"], "eligible": [True, False, True],
                        "provenance": backfill_store.BACKFILL_PROVENANCE})
    backfill_store.write_backfill_store(tmp_path, log.rename(columns={"eligible": "rank"}), log, {})
    released: list[str] = []

    class Pool:
        def release_unused(self) -> None:
            released.append("released")

    monkeypatch.setattr(pa, "default_memory_pool", Pool)
    history = backfill_store.load_backfill_score_history(tmp_path)
    eligibility = backfill_store.load_backfill_eligibility(tmp_path)

    assert released == ["released", "released"]
    pd.testing.assert_frame_equal(eligibility, log)
    assert list(history["instrument_id"]) == ["A", "B", "C"]


def test_the_snapshot_asks_for_the_enabled_ids_only(monkeypatch) -> None:
    config = load_config()
    asked: list[object] = []

    class Service:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def update_prices(self, **_kwargs) -> None:
            pass

        def load_prices(self, etf_ids=None, start=None, end=None) -> pd.DataFrame:
            asked.append(etf_ids)
            return pd.DataFrame()

    def stop(*_args, **_kwargs):
        raise _Stop

    monkeypatch.setattr(snapshot_builder, "load_config", lambda: config)
    monkeypatch.setattr(snapshot_builder, "configure_logging", lambda: None)
    monkeypatch.setattr(snapshot_builder, "ensure_project_dirs", lambda: None)
    monkeypatch.setattr(snapshot_builder, "_current_universe_revision", lambda: "rev")
    monkeypatch.setattr(snapshot_builder, "DataService", Service)
    monkeypatch.setattr(snapshot_builder, "load_candidate_price_snapshot", pd.DataFrame)
    monkeypatch.setattr(snapshot_builder, "load_holdings", stop)
    with pytest.raises(_Stop):
        snapshot_builder._build_snapshot()

    assert asked == [sorted(config.universe.enabled_ids)]


def test_features_read_the_feature_columns_of_the_month_store_only(monkeypatch, tmp_path) -> None:
    config = load_config()
    compat = _commit(tmp_path / "store", _prices(config))
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", compat)
    seen: list[dict] = []
    _spy(monkeypatch, feature_service, seen)
    windows: list[pd.DataFrame] = []

    def capture(_context, _as_of, frame):
        windows.append(frame)
        raise _Stop

    monkeypatch.setattr(feature_service, "_calculation_window", capture)
    for prices in (None, duckdb_store.load_prices(compat)):
        with pytest.raises(_Stop):
            feature_service.FeatureService(config).compute_features(AS_OF, prices, publish=False)

    assert tuple(seen[0]["columns"]) == feature_service._FEATURE_PRICE_COLUMNS
    pd.testing.assert_frame_equal(windows[0], windows[1])


def test_a_store_without_volume_gives_the_features_a_nan_volume_and_the_build_date_today(monkeypatch, tmp_path) -> None:
    from etf_cockpit.application import daily_paper

    config = load_config()
    frame = _prices(config).drop(columns="volume")
    month = _commit(tmp_path / "store", frame)
    legacy = tmp_path / "legacy" / "prices_daily.parquet"
    duckdb_store.write_prices(frame, legacy)
    windows: list[pd.DataFrame] = []

    def capture(_context, _as_of, window):
        windows.append(window)
        raise _Stop

    monkeypatch.setattr(feature_service, "_calculation_window", capture)
    monkeypatch.setattr(daily_paper, "load_candidate_price_snapshot", pd.DataFrame)
    for path in (month, legacy):
        monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", path)
        with pytest.raises(_Stop):
            feature_service.FeatureService(config).compute_features(AS_OF, None, publish=False)
        assert windows[-1]["volume"].dtype == "float64" and windows[-1]["volume"].isna().all(), path
        assert daily_paper._build_as_of(config) == date.today(), path  # volume is a required price column


def test_a_cached_backtest_reads_no_month_after_its_as_of_date(monkeypatch, tmp_path) -> None:
    config = load_config()
    compat = _commit(tmp_path / "store", _prices(config))
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", compat)
    seen: list[dict] = []
    _spy(monkeypatch, backtest_service, seen)
    whole = duckdb_store.load_prices(compat)

    for as_of in (AS_OF, "2022-03-15", None):
        expected = backtest_service._prices_as_of(whole, as_of)
        actual = backtest_service._load_prices_as_of(config, as_of)
        pd.testing.assert_frame_equal(actual.reset_index(drop=True), expected.reset_index(drop=True))

    assert [item["end"] for item in seen] == [AS_OF, date(2022, 3, 15), None]


def test_the_forecast_recipe_reads_the_enabled_ids_only(monkeypatch) -> None:
    config = load_config()
    seen: list[dict] = []
    _spy(monkeypatch, forecast_run, seen, stop=True)
    with pytest.raises(_Stop):
        forecast_run.run_forecast_recipe(config)

    assert list(seen[0]["etf_ids"]) == list(config.universe.enabled_ids)


def test_rank_validation_reads_the_month_store_of_its_price_path(tmp_path) -> None:
    config = load_config()
    frame = _prices(config)
    compat = _commit(tmp_path / "store", frame)
    legacy = tmp_path / "legacy_prices.parquet"
    duckdb_store.write_prices(duckdb_store.load_prices(compat), legacy)

    stored = rank_validation_service.build_rank_validation_report(root=tmp_path, prices_path=compat)
    single = rank_validation_service.build_rank_validation_report(root=tmp_path, prices_path=legacy)

    assert stored["inputs"]["prices_rows"] == len(frame) == single["inputs"]["prices_rows"]
    left = rank_validation_service._read_prices(compat).sort_values(["etf_id", "date"]).reset_index(drop=True)
    right = rank_validation_service._read_prices(legacy).sort_values(["etf_id", "date"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(left, right)


def test_the_rank_validation_runner_refuses_the_month_store_manifest_as_its_output(tmp_path, capsys) -> None:
    spec = importlib.util.spec_from_file_location("run_rank_validation", _ROOT / "scripts" / "run_rank_validation.py")
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    manifest = tmp_path / "data" / "validated" / "prices" / "prices_daily" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"kind": "rank_validation_report"}), encoding="utf-8")  # a name that would pass the file check

    assert runner.main(["--root", str(tmp_path), "--out", str(manifest)]) == 2
    assert "input table" in capsys.readouterr().err


def test_constituent_metrics_read_the_month_store_for_the_target_stocks_only(monkeypatch, tmp_path) -> None:
    single = _run_import(tmp_path / "single", _stock_prices())
    stored = pd.concat([_stock_prices(), _stock_prices().assign(etf_id="NOT_A_TARGET")], ignore_index=True)
    path = tmp_path / "month" / "data" / "validated" / "prices" / "prices_daily.parquet"
    directory = duckdb_store.price_manifest_path(path).parent  # the parts as they are: no commit stamping
    directory.mkdir(parents=True)
    parts = {month: duckdb_store.write_price_part(directory, month, 1, rows)
             for month, rows in stored.groupby(duckdb_store.price_months(stored["date"]))}
    schema = duckdb_store.price_store_schema(*(duckdb_store.pq.read_schema(directory / entry["file"]) for entry in parts.values()))
    duckdb_store.atomic_write_bytes(
        duckdb_store.price_manifest_path(path), duckdb_store.price_manifest_payload(1, parts, schema=schema),
        lambda candidate: json.loads(candidate.read_bytes()),
    )
    seen: list[dict] = []
    _spy(monkeypatch, stocks, seen)

    month = _run_import(tmp_path / "month")

    assert not path.exists()
    pd.testing.assert_frame_equal(month.reset_index(drop=True), single.reset_index(drop=True))
    assert seen and all(item["etf_ids"] == sorted(ISINS) for item in seen)


def _old_cutoff_mask(prices: pd.DataFrame, cutoffs_by_id: dict, default_cutoff, decision_time) -> pd.Series:
    """The per-row cutoff of build_universe_simple_scores before 2026-12-11 (the reference)."""

    dates = pd.to_datetime(prices["date"], errors="coerce", utc=True)
    cutoffs = prices["etf_id"].astype(str).map(lambda key: cutoffs_by_id.get(key, default_cutoff))
    known = dates.notna() & pd.Series(
        [day is not None and (cutoff is None or day <= cutoff) for day, cutoff in zip(dates.dt.date, cutoffs)],
        index=prices.index,
    )
    if decision_time is not None:
        known &= dates <= pd.to_datetime(decision_time, utc=True)
    return known


@pytest.mark.parametrize("decision_time", [None, "2022-06-30T14:00:00+00:00"])
def test_the_score_price_cutoff_admits_the_rows_of_the_per_row_rule(monkeypatch, decision_time) -> None:
    from types import SimpleNamespace

    from etf_cockpit.signals import simple_scores

    config = load_config()
    ts = pd.Timestamp  # objects, as the store reader gives them (a text column would be parsed in one inferred format)
    stamps = [
        date(2022, 6, 29), date(2022, 6, 30), date(2022, 7, 1), ts("2022-06-30T23:30:00-05:00"), ts("2022-06-30T00:30:00+02:00"),
        ts("2022-06-30T13:59:59+00:00"), ts("2022-06-30T14:00:00+00:00"), ts("2022-06-30T14:00:01+00:00"), ts("2022-06-30T23:59:59"),
        ts("1969-12-31T23:59:59+00:00"), ts("1969-12-31T23:59:59-03:00"), date(2261, 12, 31),
    ]
    ids = ["AAA", "BBB", "NONE", "NOSIGNAL"]  # NONE: a signal without a usable date; NOSIGNAL: the default cutoff
    prices = pd.DataFrame([{"etf_id": key, "date": stamp, "adjusted_close": 1.0 + n, "close": 1.0, "currency": "EUR"}
                           for n, (key, stamp) in enumerate((key, stamp) for key in ids for stamp in stamps)],
                          index=pd.RangeIndex(1000, 1000 + len(ids) * len(stamps)))
    prices.loc[[1003, 1020], "etf_id"] = None  # an id that is missing
    unparsed = pd.DataFrame({"etf_id": "NONE", "date": ["not a date", None], "adjusted_close": 1.0, "close": 1.0, "currency": "EUR"},
                            index=[5000, 5001])  # no cutoff for NONE: an unparsed date is dropped, not compared
    prices = pd.concat([prices, unparsed])
    signals = [SimpleNamespace(etf_id="AAA", signal_date="2022-06-30"), SimpleNamespace(etf_id="BBB", signal_date="2022-06-29"),
               SimpleNamespace(etf_id="NONE", signal_date="garbage"), SimpleNamespace(etf_id="AAA", signal_date="2023-01-01")]
    seen: list[pd.DataFrame] = []

    def capture(frame):
        seen.append(frame)
        raise _Stop

    monkeypatch.setattr(simple_scores, "_latest_price_lookup", capture)
    with pytest.raises(_Stop):
        simple_scores.build_universe_simple_scores(config, signals, pd.DataFrame(), prices, decision_time=decision_time)

    mask = _old_cutoff_mask(prices, {"AAA": date(2022, 6, 30), "BBB": date(2022, 6, 29), "NONE": None}, date(2022, 6, 30),
                            decision_time)
    expected = simple_scores.with_as_traded_factors(prices).loc[mask].copy()
    assert 0 < len(expected) < len(prices)
    pd.testing.assert_frame_equal(seen[0], expected)

    # An unparsed date of an id with a cutoff fails as the per-row comparison of NaT with a date failed.
    broken = pd.concat([prices, unparsed.assign(etf_id="AAA")], ignore_index=True)
    with pytest.raises(TypeError):
        _old_cutoff_mask(broken, {"AAA": date(2022, 6, 30)}, None, None)
    with pytest.raises(TypeError):
        simple_scores.build_universe_simple_scores(config, signals, pd.DataFrame(), broken, decision_time=decision_time)


def test_the_frame_digest_holds_the_whole_column_codes_in_the_smallest_integer(monkeypatch) -> None:
    from etf_cockpit.data import provenance

    frame = pd.DataFrame({"etf_id": ["A", "B", "a,b", 'q"t'] * 3, "date": [date(2022, 1, day) for day in (3, 4, 5)] * 4,
                          "close": [1.5, 2.0, float("nan"), 3.25] * 3, "volume": list(range(12)), "flag": [True, False] * 6})
    held: list = []
    real = provenance._chunk_spec

    def spy(values, whole, start, stop):
        if whole is not None:
            held.append(whole[0].dtype)
        spec = real(values, whole, start, stop)
        assert spec[0] != "c" or spec[1].dtype == "int64"  # the kernel still gets int64 codes
        return spec

    monkeypatch.setattr(provenance, "_chunk_spec", spy)
    digest = provenance.sha256_dataframe(frame)

    assert held and all(dtype == "uint8" for dtype in held)
    stable = frame.copy()
    for column in stable.columns:
        stable[column] = stable[column].astype(str)
    import hashlib
    assert digest == hashlib.sha256(stable.sort_index(axis=1).to_csv(index=False).encode("utf-8")).hexdigest()


def test_price_validation_holds_one_date_object_per_session(monkeypatch) -> None:
    from etf_cockpit.data import validation

    config = load_config()
    prices = _prices(config)
    seen: list[pd.DataFrame] = []
    real = validation.metadata_from_frame

    def spy(frame, **kwargs):
        seen.append(frame)
        return real(frame, **kwargs)

    monkeypatch.setattr(validation, "metadata_from_frame", spy)
    validation.validate_prices(prices, as_of_date=AS_OF, config=config)

    values = seen[0]["date"].to_numpy()
    assert len({id(value) for value in values}) == len(set(values)) == len(CALENDAR)


def test_the_feature_step_copies_its_price_columns_once(monkeypatch) -> None:
    config = load_config()
    prices = _prices(config)
    copies: list[int] = []
    real_copy = pd.DataFrame.copy

    def counted(self, *args, **kwargs):
        copies.append(len(self))
        return real_copy(self, *args, **kwargs)

    def capture(_context, _as_of, frame):
        raise _Stop

    monkeypatch.setattr(feature_service, "_calculation_window", capture)
    monkeypatch.setattr(pd.DataFrame, "copy", counted)
    with pytest.raises(_Stop):
        feature_service.FeatureService(config).compute_features(AS_OF, prices, publish=False)

    assert copies.count(len(prices)) == 0  # the column selection is the one copy
