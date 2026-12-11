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
