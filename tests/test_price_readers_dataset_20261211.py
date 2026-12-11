"""The readiness and decision-session readers read the month store (dataset) and only what they use."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_cockpit.application import daily_paper
from etf_cockpit.core.config import load_config
from etf_cockpit.data import duckdb_store, import_pipeline, replay_membership
from etf_cockpit.data.providers import ProviderResult
from etf_cockpit.data.validation import REQUIRED_PRICE_COLUMNS
from etf_cockpit.portfolio import paper_bots_readiness as readiness
from tests.test_price_store_partitions import _bars

_DAYS = pd.bdate_range("2026-02-02", "2026-03-06")
_ETFS = ["VWCE", "ETF2"]
_UNIVERSE = (
    "etfs:\n"
    "  - {id: VWCE, name: VWCE, ticker: VWCE, role: core, instrument_type: etf}\n"
    "  - {id: ETF2, name: ETF2, ticker: ETF2, role: core, instrument_type: etf}\n"
    "  - {id: STK1, name: STK1, ticker: STK1, role: core, instrument_type: stock}\n"
)


def _root(tmp_path: Path, universe: str = _UNIVERSE) -> Path:
    """A data root whose prices exist only as the month store of the validated path: no single parquet file."""

    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "universe.yaml").write_text(universe, encoding="utf-8")
    frame = _bars([*_ETFS, "STK1", "OUTSIDE"], _DAYS)
    frame["calendar_identity"] = '{"calendar":"XETR"}'
    import_pipeline.commit_price_import(
        ProviderResult("yfinance", "prices", "ok", "test", frame),
        clean_path=tmp_path / "data/clean/prices.parquet",
        compatibility_path=tmp_path / "data/validated/prices/prices_daily.parquet",
        raw_dir=tmp_path / "raw", snapshots_dir=tmp_path / "snapshots",
    )
    assert not (tmp_path / "data/validated/prices/prices_daily.parquet").exists()
    assert not (tmp_path / "data/clean/prices.parquet").exists()
    return tmp_path


def _spy(monkeypatch, module) -> list[dict]:
    calls: list[dict] = []
    real = getattr(module, "load_prices", duckdb_store.load_prices)

    def load(*args, **kwargs):
        calls.append({"path": args[0] if args else None, **kwargs})
        return real(*args, **kwargs)

    monkeypatch.setattr(module, "load_prices", load, raising=False)
    return calls


def test_load_inputs_reads_the_month_store_once_with_only_the_columns_it_uses(monkeypatch, tmp_path: Path) -> None:
    root = _root(tmp_path)
    readiness_calls = _spy(monkeypatch, readiness)
    membership_calls = _spy(monkeypatch, replay_membership)

    inputs = readiness.load_inputs(root)

    assert not inputs.prices.empty, inputs.unavailable
    assert set(inputs.prices["etf_id"]) == {*_ETFS, "STK1", "OUTSIDE"}  # every instrument: schedule and fx need them
    assert "calendar_identity" not in inputs.prices.columns and "provider_symbol" not in inputs.prices.columns
    assert len(readiness_calls) == 1 and set(readiness_calls[0]["columns"]) <= set(readiness._PRICE_COLUMNS)
    assert membership_calls == []  # the observed trading is built from the frame already loaded, not from a second read
    assert set(inputs.membership.observed_trading) == set(_ETFS)  # configured ETFs only


def test_decision_session_reads_only_the_benchmark_rows(tmp_path: Path) -> None:
    root = _root(tmp_path)

    inputs = readiness.load_benchmark_inputs(root)

    assert list(inputs.prices.columns) == ["etf_id", "date"]
    assert set(inputs.prices["etf_id"]) == {readiness.CALENDAR_INSTRUMENT_ID}
    now = datetime(2026, 3, 10, 12, tzinfo=timezone.utc)
    assert daily_paper._latest_completed_session(inputs, date(2026, 3, 6), now) == date(2026, 3, 6)
    assert daily_paper._latest_completed_session(inputs, date(2026, 3, 4), now) == date(2026, 3, 4)


def test_decision_session_without_a_store_fails_as_before(tmp_path: Path) -> None:
    inputs = readiness.load_benchmark_inputs(tmp_path)

    assert inputs.prices.empty and "prices" in inputs.unavailable
    with pytest.raises(ValueError, match="No usable benchmark prices"):
        daily_paper._latest_completed_session(inputs, date(2026, 3, 6), datetime(2026, 3, 10, tzinfo=timezone.utc))


def test_from_root_reads_the_month_store_rows_of_configured_etfs_and_the_observation_columns(monkeypatch, tmp_path: Path) -> None:
    root = _root(tmp_path)
    calls = _spy(monkeypatch, replay_membership)

    listing = replay_membership.ListingHistory.from_root(root)

    assert len(calls) == 1 and set(calls[0]["etf_ids"]) == set(_ETFS)
    assert set(calls[0]["columns"]) <= set(replay_membership.OBSERVED_TRADING_COLUMNS)
    config = load_config(root / "configs")
    whole = duckdb_store.load_prices(root / "data/validated/prices/prices_daily.parquet")
    assert listing.observed_trading == replay_membership.ListingHistory().with_observed_trading(whole, config).observed_trading
    assert set(listing.observed_trading) == set(_ETFS)


def test_build_as_of_reads_the_enabled_ids_and_the_required_columns_only(monkeypatch) -> None:
    calls: list[dict] = []
    rows = [("A", "2026-03-02"), ("B", "2026-03-01"), ("C", "2026-03-05")]  # C is not enabled: its later date must not count
    stored = pd.DataFrame({name: [1.0] * 3 for name in sorted(REQUIRED_PRICE_COLUMNS)})
    stored["etf_id"], stored["date"] = [key for key, _ in rows], [date.fromisoformat(day) for _, day in rows]

    def load(*_args, **kwargs):
        calls.append(kwargs)
        frame = stored if kwargs.get("etf_ids") is None else stored[stored["etf_id"].isin(kwargs["etf_ids"])]
        return frame if kwargs.get("columns") is None else frame[list(kwargs["columns"])]

    monkeypatch.setattr(daily_paper, "load_prices", load)
    monkeypatch.setattr(duckdb_store, "price_store_exists", lambda _path: True)
    monkeypatch.setattr(duckdb_store, "stored_price_columns", lambda _path: list(stored.columns))
    monkeypatch.setattr(daily_paper, "load_candidate_price_snapshot", lambda: pd.DataFrame())
    config = SimpleNamespace(universe=SimpleNamespace(enabled_ids=["A", "B"]))

    assert daily_paper._build_as_of(config) == date(2026, 3, 2)
    assert len(calls) == 1 and set(calls[0]["etf_ids"]) == {"A", "B"}
    assert list(calls[0]["columns"]) == sorted(REQUIRED_PRICE_COLUMNS)


def test_from_root_without_a_configured_etf_reads_no_prices(monkeypatch, tmp_path: Path) -> None:
    root = _root(tmp_path, "".join(_UNIVERSE.splitlines(keepends=True)[::3]))  # "etfs:" and the stock only
    calls = _spy(monkeypatch, replay_membership)

    assert replay_membership.ListingHistory.from_root(root).observed_trading == {}
    assert calls == []  # an empty id filter is not a valid read of the store


def test_build_as_of_without_enabled_ids_is_today_and_reads_nothing(monkeypatch) -> None:
    monkeypatch.setattr(daily_paper, "load_prices", lambda *_a, **_k: pytest.fail("no read"))
    config = SimpleNamespace(universe=SimpleNamespace(enabled_ids=[]))

    assert daily_paper._build_as_of(config) == date.today()
