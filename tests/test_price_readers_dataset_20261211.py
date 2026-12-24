"""The readiness and decision-session readers read the month store (dataset) and only what they use."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pyarrow.parquet as pq
import pytest

from etf_cockpit.application import daily_paper
from etf_cockpit.core.config import load_config
from etf_cockpit.data import duckdb_store, import_pipeline, replay_membership
from etf_cockpit.data.providers import ProviderResult
from etf_cockpit.data.validation import REQUIRED_PRICE_COLUMNS
from etf_cockpit.portfolio import paper_bots_readiness as readiness
from tests._pit_listing import listed_since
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
    assert list(calls[0]["columns"]) == ["date", "etf_id"]  # the date is the only value read; the rest by name


def test_from_root_without_a_configured_etf_reads_no_prices(monkeypatch, tmp_path: Path) -> None:
    root = _root(tmp_path, "".join(_UNIVERSE.splitlines(keepends=True)[::3]))  # "etfs:" and the stock only
    calls = _spy(monkeypatch, replay_membership)

    assert replay_membership.ListingHistory.from_root(root).observed_trading == {}
    assert calls == []  # an empty id filter is not a valid read of the store


def test_build_as_of_without_enabled_ids_is_today_and_reads_nothing(monkeypatch) -> None:
    monkeypatch.setattr(daily_paper, "load_prices", lambda *_a, **_k: pytest.fail("no read"))
    config = SimpleNamespace(universe=SimpleNamespace(enabled_ids=[]))

    assert daily_paper._build_as_of(config) == date.today()


_S = date(2026, 3, 6)
_SESSION_ETFS = ("VWCE", "ETF2")
_SESSION_STOCKS = ("STK1", "OLDONLY", "ONEOLD", "OLDCCY", "NOCCY", "LATE", "INVIS", "SYNTH")
_GATES = '[{"gate_id": "valuation", "passed": true, "severity": "warning", "reason": "ok"}]'


def _session_root(tmp_path: Path, *, end: date = _S, visible: bool = True) -> Path:
    """Instruments that separate a window read from the whole history at S: stale with only old rows (OLDONLY), one old
    visible row (ONEOLD), the latest currency on old rows only (OLDCCY), old visible rows without any currency and a
    later row not yet visible at S (NOCCY), rows not yet visible at S (LATE), never visible rows (INVIS), synthetic rows
    only (SYNTH), and a row after S (VWCE). ``end``: the last stored day; ``visible=False``: no row is visible at S."""

    universe = "etfs:\n" + "".join(
        f"  - {{id: {key}, name: {key}, ticker: {key}, role: core, instrument_type: {'etf' if key in _SESSION_ETFS else 'stock'}}}\n"
        for key in (*_SESSION_ETFS, *_SESSION_STOCKS))
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "universe.yaml").write_text(universe, encoding="utf-8")
    rows = []
    for key in (*_SESSION_ETFS, *_SESSION_STOCKS):
        for day in pd.bdate_range("2025-09-01", date(2026, 3, 9) if key == "VWCE" and end == _S else end):
            if ((key == "OLDONLY" and day > pd.Timestamp("2025-11-28")) or (key == "ONEOLD" and day != pd.Timestamp("2025-09-15"))
                    or (key == "NOCCY" and day > pd.Timestamp("2026-02-02"))):
                continue
            seen = pd.Timestamp(day, tz="UTC") + pd.Timedelta(hours=22)
            if (key == "LATE" and day >= pd.Timestamp("2026-02-20")) or (key == "NOCCY" and day == pd.Timestamp("2026-02-02")):
                seen = pd.Timestamp("2026-03-09 22:00", tz="UTC")
            currency = {"OLDCCY": "USD" if day <= pd.Timestamp("2025-12-31") else None, "NOCCY": None}.get(key, "EUR")
            seen = seen if visible and key != "INVIS" else pd.NaT
            rows.append({"date": day, "etf_id": key, "close": 10.0, "adjusted_close": 9.0, "volume": 100.0,
                         "currency": currency, "source": "synthetic_sample" if key == "SYNTH" else "yfinance",
                         "known_at": seen, "available_at": seen})
    frame = pd.DataFrame(rows)
    path = tmp_path / readiness.PRICES_RELATIVE_PATH
    directory = duckdb_store.price_manifest_path(path).parent
    directory.mkdir(parents=True)
    months = duckdb_store.price_months(frame["date"])
    entries = {month: duckdb_store.write_price_part(directory, month, 1, frame[months == month]) for month in sorted(set(months))}
    schema = duckdb_store.price_store_schema(*(pq.read_schema(directory / entry["file"]) for entry in entries.values()))
    (directory / duckdb_store.PRICE_MANIFEST).write_bytes(duckdb_store.price_manifest_payload(1, entries, schema=schema))
    coverage = tmp_path / readiness.INDEX_COVERAGE_RELATIVE_PATH
    coverage.parent.mkdir(parents=True)
    pd.DataFrame([{"scope": "listing:sp500:all", "source_ticker": key, "instrument_id": key, "valid_from": "2020-01-01",
                   "valid_to": None, "member_known_at": "2020-01-01T00:00:00+00:00",
                   "identity_known_at": "2020-01-01T00:00:00+00:00", "binding_status": "bound", "reason": "fixture"}
                  for key in ("ONEOLD", "OLDONLY", "NOCCY", "LATE", "INVIS", "NOROWS")]).to_parquet(coverage)
    return tmp_path


def _session_and_whole_reports(monkeypatch, root: Path):
    """(report from load_session_inputs, report from load_inputs, the session inputs, the whole inputs, session reads)."""

    ids = (*_SESSION_ETFS, *_SESSION_STOCKS)
    kind = {key: "ETF" if key in _SESSION_ETFS else "Stock" for key in ids}
    history = pd.DataFrame([{"as_of_date": _S.isoformat(), "instrument_id": key, "asset_type": kind[key],
                             "final_combined_score_10": 6.0, "freshness_status": "ok", "pit_terms_unavailable": "",
                             "missing_components": "", "gate_results": _GATES, "provenance": "historical_backfill"} for key in ids])
    eligibility = pd.DataFrame([{"as_of_date": _S.isoformat(), "instrument_id": key, "asset_type": kind[key], "eligible": True,
                                 "membership_status": replay_membership.OBSERVED_TRADING_STATUS if key in _SESSION_ETFS else "listed"}
                                for key in ids])
    monkeypatch.setattr(readiness, "load_backfill_score_history", lambda *_args: history.copy())
    monkeypatch.setattr(readiness, "load_backfill_eligibility", lambda *_args: eligibility.copy())
    monkeypatch.setattr(
        readiness.ListingHistory,
        "_listing_records",
        lambda _root, *, reconstructed=False: listed_since(_SESSION_STOCKS),
    )
    monkeypatch.setattr(readiness, "_SESSION_CHUNK_ROWS", 300)  # several month ranges
    thresholds = readiness.load_thresholds()
    whole = readiness.load_inputs(root)
    expected = readiness.evaluate_readiness(whole, _S, _S, thresholds, every=1)
    calls = _spy(monkeypatch, readiness)

    inputs = readiness.load_session_inputs(root, _S)
    report = readiness.evaluate_readiness(inputs, _S, _S, thresholds, every=1)
    return report, expected, inputs, whole, calls


def test_the_session_inputs_give_the_report_of_the_whole_history_from_bounded_reads(monkeypatch, tmp_path: Path) -> None:
    report, expected, inputs, whole, calls = _session_and_whole_reports(monkeypatch, _session_root(tmp_path))

    assert report == expected and report.format_text() == expected.format_text()
    checks = expected.dates[0].checks
    assert {"OLDONLY", "ONEOLD", "NOCCY", "LATE", "INVIS", "SYNTH"} == set(checks["prices"].gaps["no_recent_price"])
    assert [ids for label, ids in checks["fx"].gaps.items() if label.startswith("USD_to_EUR")] == [("OLDCCY",)]
    assert "NOCCY" in checks["fx"].gaps["currency_unknown"]
    assert checks["index_coverage"].counts == {"members": 6, "covered": 4, "unbound": 0, "no_price": 2, "identity_unavailable": 0}
    assert checks["pit_membership"].passed and "2 ETF observed-trading" in checks["pit_membership"].detail
    assert len(calls) > 2 and all(call.get("start") is not None for call in calls)  # month ranges, never the whole store at once
    assert len(inputs.prices) < len(whole.prices) / 4
    ids = (*_SESSION_ETFS, *_SESSION_STOCKS)  # the observed-trading rows of the window, in the membership fingerprint too
    assert inputs.membership.snapshot(_S, ids) == whole.membership.snapshot(_S, ids)


def test_the_session_inputs_of_a_store_without_a_recent_or_visible_row_give_the_same_report(monkeypatch, tmp_path: Path) -> None:
    root = _session_root(tmp_path, end=date(2026, 1, 30), visible=False)

    report, expected, inputs, whole, _calls = _session_and_whole_reports(monkeypatch, root)

    assert report == expected and report.format_text() == expected.format_text()
    assert expected.interval["benchmark_sessions"].counts == {"sessions": 1, "benchmark_sessions": 0}
    assert expected.interval["benchmark_sessions"].passed is False
    assert 0 < len(inputs.prices) < len(whole.prices) / 4


@pytest.mark.parametrize("store", [{}, {"end": date(2026, 1, 30), "visible": False}])
def test_the_paper_bot_readiness_of_one_session_reads_the_session_inputs_and_gives_the_same_failure(
    monkeypatch, tmp_path: Path, store: dict
) -> None:
    root = _session_root(tmp_path, **store)
    _session_and_whole_reports(monkeypatch, root)  # the score stores and listings of the equality tests
    whole, session = readiness.load_inputs, readiness.load_session_inputs
    monkeypatch.setattr(readiness, "load_session_inputs", lambda given, _day: whole(given))
    expected = readiness.paper_bot_readiness_failure(root, _S, _S)  # the failure from the whole history
    monkeypatch.setattr(readiness, "load_session_inputs", session)
    monkeypatch.setattr(readiness, "load_inputs", lambda *_args, **_kwargs: pytest.fail("whole history read"))

    failure = readiness.paper_bot_readiness_failure(root, _S, _S)

    assert expected is not None and "failing checks/families: " in expected and "gate unavailable" not in expected
    assert failure == expected


def test_the_nightly_readiness_reads_the_session_inputs(monkeypatch, tmp_path: Path) -> None:
    seen: list = []
    inputs = readiness.ReadinessInputs()
    monkeypatch.setattr(daily_paper.data_readiness, "load_session_inputs", lambda root, day: seen.append((root, day)) or inputs)
    monkeypatch.setattr(daily_paper.data_readiness, "load_inputs", lambda *_args, **_kwargs: pytest.fail("whole history read"))
    monkeypatch.setattr(daily_paper.data_readiness, "evaluate_readiness",
                        lambda given, start, end, _thresholds, every: seen.append((given, start, end, every)) or "report")
    monkeypatch.setattr(daily_paper, "_readiness_snapshot_id", lambda given, day: ("h" * 64, "run-1"))

    assert daily_paper._validate_readiness(tmp_path, _S) == ("report", "h" * 64, "run-1")
    assert seen == [(tmp_path, _S), (inputs, _S, _S, 1)]
