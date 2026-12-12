from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.application import data_service
from etf_cockpit.application.data_service import DataService
from etf_cockpit.core.values import years_before
from etf_cockpit.core.workflow import WorkflowTransitionError
from etf_cockpit.data.duckdb_store import load_prices, price_store_digest, read_price_manifest
from etf_cockpit.data.provenance import metadata_from_frame
from etf_cockpit.data.providers import ProviderResult


_TODAY = date(2026, 11, 8)
_UTC = timezone.utc


class _FrozenDate(date):
    @classmethod
    def today(cls):
        return cls(2026, 11, 8)


class _FakeProvider:
    def __init__(
        self,
        ids: tuple[str, ...],
        results: list[ProviderResult | Exception],
        *,
        fx_results: list[ProviderResult] | None = None,
    ):
        self.ids = ids
        self.results = list(results)
        self.fx_results = list(fx_results or [])
        self.calls: list[tuple[tuple[str, ...], date, date]] = []
        self.fx_calls: list[tuple[tuple[str, ...], date, date]] = []

    def _symbol_map(self, symbols):
        selected = tuple(symbols) if symbols else self.ids
        return {instrument_id: instrument_id for instrument_id in selected}

    def fetch_prices(self, symbols, start_date, end_date):
        self.calls.append((tuple(symbols), start_date, end_date))
        assert self.results, "unexpected provider call"
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def fetch_fx(self, pairs, start_date, end_date):
        self.fx_calls.append((tuple(pairs), start_date, end_date))
        assert self.fx_results, "unexpected FX provider call"
        return self.fx_results.pop(0)


def _price_frame(instrument_id: str, rows: list[tuple[date, float, float, datetime]]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "date": day,
                "etf_id": instrument_id,
                "open": close,
                "high": close + 1,
                "low": close - 1,
                "close": close,
                "adjusted_close": adjusted,
                "volume": 100.0,
                "currency": "EUR",
                "provider_symbol": instrument_id,
                "source": "yfinance",
                "is_adjusted": True,
                "dividends": 0.0,
                "stock_splits": 0.0,
                "capital_gains": 0.0,
                "fetched_at": available_at + timedelta(minutes=1),
                "ingested_at": available_at + timedelta(minutes=2),
                "available_at": available_at,
                "provider": "yfinance",
                "actions_evidenced": True,
            }
            for day, close, adjusted, available_at in rows
        ]
    )


def _bar(day: date, close: float = 100.0, adjusted: float | None = None, *, hour: int = 21):
    available_at = datetime(day.year, day.month, day.day, hour, tzinfo=_UTC)
    return day, close, close if adjusted is None else adjusted, available_at


def _result(frame: pd.DataFrame | None, *, status: str = "ok", message: str = "Downloaded test prices.") -> ProviderResult:
    metadata = (
        metadata_from_frame(
            frame,
            source_name="yfinance",
            source_type="prices",
            as_of_date=_TODAY,
            provider_or_manual_source="Yahoo Finance via yfinance",
        )
        if frame is not None
        else None
    )
    return ProviderResult("yfinance", "prices", status, message, frame, metadata)


def _prepare(monkeypatch, tmp_path: Path, provider: _FakeProvider, stored: pd.DataFrame | None = None):
    clean_dir = tmp_path / "data" / "clean"
    clean_path = clean_dir / "prices.parquet"
    clean_dir.mkdir(parents=True)
    if stored is not None:
        stored.to_parquet(clean_path, index=False)

    monkeypatch.setattr(data_service, "date", _FrozenDate)
    monkeypatch.setattr(data_service, "CLEAN_DIR", clean_dir)
    monkeypatch.setattr(data_service, "PRICE_PARQUET", _store(clean_path))
    monkeypatch.setattr(data_service, "ROOT", tmp_path)
    monkeypatch.setattr(data_service.YFinanceProvider, "from_config", classmethod(lambda cls, _config: provider))
    monkeypatch.setattr(data_service, "validate_prices", lambda *_args, **_kwargs: SimpleNamespace(issues=[]))
    monkeypatch.setattr(data_service, "_refresh_stock_fundamentals", lambda *_args: "Stock fundamentals refreshed.")
    from etf_cockpit.data import holdings_registry

    monkeypatch.setattr(holdings_registry, "collect_daily", lambda *_args, **_kwargs: ())
    commit = data_service.commit_price_import

    def commit_to_tmp(result, **mode):
        return commit(
            result,
            clean_path=clean_path,
            compatibility_path=_store(clean_path),
            raw_dir=tmp_path / "data" / "raw" / "prices",
            snapshots_dir=tmp_path / "data" / "snapshots" / "prices",
            **mode,
        )

    monkeypatch.setattr(data_service, "commit_price_import", commit_to_tmp)
    return clean_path


def _run(provider: _FakeProvider, monkeypatch, tmp_path: Path, stored: pd.DataFrame | None = None, **kwargs):
    clean_path = _prepare(monkeypatch, tmp_path, provider, stored)
    message = DataService(config=None).refresh_yfinance_data(
        years=5,
        include_reference_data=False,
        incremental=True,
        **kwargs,
    )
    return clean_path, message


def _store(clean_path: Path) -> Path:
    """The price store the refresh reads and commits to; ``clean_path`` holds the legacy fixture it migrates once."""

    return clean_path.parents[1] / "compat" / "prices.parquet"


def _stored(clean_path: Path) -> pd.DataFrame:
    return load_prices(_store(clean_path))


def _fx_frame(pair: str, rows: list[tuple[date, float, datetime]]) -> pd.DataFrame:
    base, quote = pair.split("/")
    return pd.DataFrame(
        [
            {
                "as_of_date": day,
                "base_currency": base,
                "quote_currency": quote,
                "pair": pair,
                "rate": rate,
                "source": "yfinance",
                "provider_symbol": pair.replace("/", ""),
                "ingested_at": ingested_at,
                "available_at": ingested_at,
                "availability_basis": "live_ingestion",
                "staleness_status": "unknown",
                "fetched_at": ingested_at + timedelta(minutes=1),
                "provider": "yfinance",
            }
            for day, rate, ingested_at in rows
        ]
    )


def _fx_result(frame: pd.DataFrame | None, *, status: str = "ok", message: str = "Downloaded test FX.") -> ProviderResult:
    return ProviderResult("yfinance", "fx", status, message, frame)


def _fx_config(currencies: tuple[str, ...]):
    return SimpleNamespace(
        targets=SimpleNamespace(base_currency="EUR"),
        universe=SimpleNamespace(etfs=[SimpleNamespace(currency=currency) for currency in currencies]),
    )


def _capture_fx_commits(monkeypatch, tmp_path: Path, clean_path: Path):
    commits: list[ProviderResult] = []
    commit = data_service.commit_fx_import

    def commit_to_tmp(result):
        commits.append(result)
        return commit(
            result,
            clean_path=clean_path,
            raw_dir=tmp_path / "data" / "raw" / "fx",
            snapshots_dir=tmp_path / "data" / "snapshots" / "fx",
        )

    monkeypatch.setattr(data_service, "commit_fx_import", commit_to_tmp)
    return commits


def _read_fx(path: Path) -> pd.DataFrame:
    frame = pd.read_parquet(path)
    frame["as_of_date"] = pd.to_datetime(frame["as_of_date"]).dt.date
    return frame


def test_incremental_merge_keeps_history_and_appends_new_day(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    window_start = date(2026, 10, 19)
    before_window = window_start - timedelta(days=1)
    shared = date(2026, 10, 30)
    stored_only_window = date(2026, 11, 2)
    old = _price_frame("AAA", [_bar(floor), _bar(before_window), _bar(shared), _bar(stored_only_window)])
    window = _price_frame("AAA", [_bar(shared), _bar(_TODAY)])
    provider = _FakeProvider(("AAA",), [_result(window)])

    clean_path, message = _run(provider, monkeypatch, tmp_path, old)

    final = _stored(clean_path)
    assert set(final["date"]) == {floor, before_window, shared, stored_only_window, _TODAY}
    assert final["date"].min() == floor
    assert final["date"].max() == _TODAY
    assert len(final) == len(old) + 1
    assert provider.calls == [((), date(2026, 10, 19), _TODAY)]
    assert "1 incremental instruments, 0 full refetches" in message


def test_adjusted_close_mismatch_full_refetches_only_that_instrument(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    old_only = floor + timedelta(days=10)
    shared = date(2026, 10, 30)
    stored = pd.concat(
        [
            _price_frame("AAA", [_bar(floor), _bar(old_only), _bar(shared)]),
            _price_frame("BBB", [_bar(floor), _bar(old_only), _bar(shared)]),
        ],
        ignore_index=True,
    )
    window = pd.concat(
        [
            _price_frame("AAA", [_bar(shared, 101, adjusted=110), _bar(_TODAY, 102, adjusted=111)]),
            _price_frame("BBB", [_bar(shared), _bar(_TODAY)]),
        ],
        ignore_index=True,
    )
    full = _price_frame("AAA", [_bar(floor, 80), _bar(shared, 105), _bar(_TODAY, 106)])
    provider = _FakeProvider(("AAA", "BBB"), [_result(window), _result(full)])

    clean_path, message = _run(provider, monkeypatch, tmp_path, stored)

    final = _stored(clean_path)
    aaa = final[final["etf_id"].eq("AAA")]
    bbb = final[final["etf_id"].eq("BBB")]
    assert set(aaa["date"]) == {floor, shared, _TODAY}
    assert set(bbb["date"]) == {floor, old_only, shared, _TODAY}
    assert aaa.loc[aaa["date"].eq(shared), "close"].iloc[0] == 105
    assert bbb.loc[bbb["date"].eq(shared), "close"].iloc[0] == 100
    assert provider.calls[1][0] == ("AAA",)
    assert "1 incremental instruments, 1 full refetches" in message


def test_currency_label_change_with_matching_adjusted_close_full_refetches_only_that_instrument(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    shared = date(2026, 10, 30)
    stored = pd.concat(
        [
            _price_frame("AAA", [_bar(floor), _bar(shared)]),
            _price_frame("BBB", [_bar(floor), _bar(shared)]),
        ],
        ignore_index=True,
    )
    window = pd.concat(
        [
            _price_frame("AAA", [_bar(shared), _bar(_TODAY)]).assign(currency="USD"),
            _price_frame("BBB", [_bar(shared), _bar(_TODAY)]),
        ],
        ignore_index=True,
    )
    full = _price_frame("AAA", [_bar(floor), _bar(shared), _bar(_TODAY)]).assign(currency="USD")
    provider = _FakeProvider(("AAA", "BBB"), [_result(window), _result(full)])

    clean_path, message = _run(provider, monkeypatch, tmp_path, stored)

    final = _stored(clean_path)
    assert set(final.loc[final["etf_id"].eq("AAA"), "currency"]) == {"USD"}
    assert set(final.loc[final["etf_id"].eq("BBB"), "currency"]) == {"EUR"}
    assert provider.calls[1][0] == ("AAA",)
    assert "1 currency mismatch" in message


def test_multiple_stored_currency_labels_force_full_refetch(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    shared = date(2026, 10, 30)
    stored = pd.concat(
        [
            _price_frame("AAA", [_bar(floor)]).assign(currency="GBP"),
            _price_frame("AAA", [_bar(shared)]),
        ],
        ignore_index=True,
    )
    window = _price_frame("AAA", [_bar(shared), _bar(_TODAY)])
    full = _price_frame("AAA", [_bar(floor), _bar(shared), _bar(_TODAY)])
    provider = _FakeProvider(("AAA",), [_result(window), _result(full)])

    _clean_path, message = _run(provider, monkeypatch, tmp_path, stored)

    assert provider.calls[1][0] == ("AAA",)
    assert "1 currency mismatch" in message


def test_missing_history_or_no_shared_date_uses_full_refetch(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    old_day = date(2022, 2, 2)
    stored = _price_frame("BBB", [_bar(old_day)])
    window = pd.concat(
        [_price_frame("AAA", [_bar(_TODAY)]), _price_frame("BBB", [_bar(_TODAY, 101)])],
        ignore_index=True,
    )
    full = pd.concat(
        [
            _price_frame("AAA", [_bar(floor), _bar(_TODAY)]),
            _price_frame("BBB", [_bar(floor), _bar(_TODAY, 101)]),
        ],
        ignore_index=True,
    )
    provider = _FakeProvider(("AAA", "BBB"), [_result(window), _result(full)])

    clean_path, message = _run(provider, monkeypatch, tmp_path, stored)

    final = _stored(clean_path)
    assert set(final["etf_id"]) == {"AAA", "BBB"}
    assert set(final["date"]) == {floor, _TODAY}
    assert provider.calls[1][0] == ("AAA", "BBB")
    assert "0 incremental instruments, 2 full refetches" in message


def test_revised_in_window_bar_replaces_old_bar_and_keeps_old_availability(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    before_window = date(2026, 10, 15)
    revised_day = date(2026, 10, 30)
    stored = _price_frame("AAA", [_bar(floor), _bar(before_window), _bar(revised_day, 100, hour=21)])
    revised = _price_frame("AAA", [_bar(revised_day, 102, adjusted=100, hour=23), _bar(_TODAY)])
    provider = _FakeProvider(("AAA",), [_result(revised)])
    started = pd.Timestamp.now(tz="UTC")

    clean_path, _message = _run(provider, monkeypatch, tmp_path, stored)

    final = _stored(clean_path)
    revised_row = final[final["date"].eq(revised_day)].iloc[0]
    prior_row = final[final["date"].eq(before_window)].iloc[0]
    assert revised_row["close"] == 102
    # A revised bar is restamped at retrieval (C1), never at the provider's earlier claim.
    assert pd.Timestamp(revised_row["available_at"]) == pd.Timestamp(revised_row["known_at"])
    assert pd.Timestamp(revised_row["known_at"]) >= started
    assert pd.Timestamp(prior_row["available_at"]) == pd.Timestamp("2026-10-15T21:00:00Z")


def test_failed_full_refetch_keeps_stored_rows_and_discards_window_rows(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    before_window = date(2026, 10, 18)
    shared = date(2026, 10, 30)
    stored = _price_frame("AAA", [_bar(floor), _bar(before_window), _bar(shared)])
    window = _price_frame("AAA", [_bar(shared, 101, adjusted=110), _bar(_TODAY, 102, adjusted=111)])
    provider = _FakeProvider(
        ("AAA",),
        [
            _result(window),
            _result(
                _price_frame("AAA", [_bar(floor, 80), _bar(shared, 80), _bar(_TODAY, 80)]),
                status="error",
                message="AAA/AAA: full refetch failed",
            ),
        ],
    )

    clean_path, message = _run(provider, monkeypatch, tmp_path, stored)

    final = _stored(clean_path)
    expected = _stored_from_frame(stored)
    pd.testing.assert_frame_equal(
        final.sort_values("date").reset_index(drop=True),
        expected.sort_values("date").reset_index(drop=True),
        check_dtype=False,
    )
    assert _TODAY not in set(final["date"])
    assert "Full refetch unavailable for: AAA" in message


def test_failed_full_refetch_without_stored_history_reports_missing_instrument(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    stored = _price_frame("BBB", [_bar(floor), _bar(date(2026, 10, 30))])
    window = _price_frame("AAA", [_bar(_TODAY)])
    failed_full = _price_frame("AAA", [_bar(floor, 80), _bar(_TODAY, 80)])
    provider = _FakeProvider(
        ("AAA", "BBB"),
        [
            _result(window, status="error", message="BBB/BBB: no rows returned"),
            _result(failed_full, status="error", message="AAA/AAA: full refetch failed"),
        ],
    )

    clean_path, message = _run(provider, monkeypatch, tmp_path, stored)

    final = _stored(clean_path)
    assert set(final["etf_id"]) == {"BBB"}
    assert "PARTIAL refresh, not ok: no price data for AAA." in message


def test_full_refetch_exception_keeps_full_instruments_and_commits_incremental(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    shared = date(2026, 10, 30)
    stored = pd.concat(
        [_price_frame(instrument_id, [_bar(floor), _bar(shared)]) for instrument_id in ("AAA", "BBB", "CCC")],
        ignore_index=True,
    )
    window = pd.concat(
        [
            _price_frame("AAA", [_bar(shared, adjusted=110), _bar(_TODAY)]),
            _price_frame("BBB", [_bar(shared), _bar(_TODAY)]).assign(currency="USD"),
            _price_frame("CCC", [_bar(shared, 102, adjusted=100), _bar(_TODAY, 103)]),
        ],
        ignore_index=True,
    )
    provider = _FakeProvider(("AAA", "BBB", "CCC"), [_result(window), RuntimeError("full refetch failed")])

    clean_path, message = _run(provider, monkeypatch, tmp_path, stored)

    final = _stored(clean_path)
    for instrument_id in ("AAA", "BBB"):
        actual = final.loc[final["etf_id"].eq(instrument_id)].reset_index(drop=True)
        expected = _stored_from_frame(stored.loc[stored["etf_id"].eq(instrument_id)]).reset_index(drop=True)
        pd.testing.assert_frame_equal(actual, expected, check_dtype=False)
        assert _TODAY not in set(actual["date"])
    incremental = final.loc[final["etf_id"].eq("CCC")]
    assert set(incremental["date"]) == {floor, shared, _TODAY}
    assert incremental.loc[incremental["date"].eq(shared), "close"].iloc[0] == 102
    assert incremental.loc[incremental["date"].eq(_TODAY), "close"].iloc[0] == 103
    assert provider.calls[1] == (("AAA", "BBB"), floor, _TODAY)
    assert "Full refetch unavailable for: AAA, BBB." in message
    assert "Validated and committed 7 price rows" in message


def test_full_refetch_workflow_transition_error_propagates(monkeypatch, tmp_path):
    shared = date(2026, 10, 30)
    stored = _price_frame("AAA", [_bar(shared)])
    window = _price_frame("AAA", [_bar(shared, adjusted=110), _bar(_TODAY)])
    provider = _FakeProvider(("AAA",), [_result(window), WorkflowTransitionError("cancelled")])
    clean_path = _prepare(monkeypatch, tmp_path, provider, stored)
    stored_bytes = clean_path.read_bytes()

    with pytest.raises(WorkflowTransitionError, match="cancelled"):
        DataService(config=None).refresh_yfinance_data(
            years=5, include_reference_data=False, incremental=True, include_fundamentals=False,
        )

    assert clean_path.read_bytes() == stored_bytes


def _stored_from_frame(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    result["date"] = pd.to_datetime(result["date"]).dt.date
    # An unchanged stored bar keeps its stamps and recovers known_at from ingested_at (C1).
    result["known_at"] = result["ingested_at"]
    return result


def test_empty_store_incremental_mode_uses_full_refresh(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    full = _price_frame("AAA", [_bar(floor), _bar(_TODAY)])
    provider = _FakeProvider(("AAA",), [_result(full)])

    clean_path, message = _run(provider, monkeypatch, tmp_path)

    assert set(_stored(clean_path)["date"]) == {floor, _TODAY}
    assert provider.calls == [((), floor, _TODAY)]
    assert "Incremental refresh:" not in message


def test_skip_fundamentals_never_calls_stock_refresh(monkeypatch, tmp_path):
    calls: list[bool] = []
    window = _price_frame("AAA", [_bar(_TODAY)])
    provider = _FakeProvider(("AAA",), [_result(window)])
    _prepare(monkeypatch, tmp_path, provider)
    monkeypatch.setattr(data_service, "_refresh_stock_fundamentals", lambda *_args: calls.append(True) or "unexpected")

    message = DataService(config=None).refresh_yfinance_data(
        years=5,
        include_reference_data=False,
        incremental=True,
        include_fundamentals=False,
    )

    assert calls == []
    assert "Stock fundamentals skipped (weekly job)." in message


def test_include_fx_refreshes_configured_pairs_merges_rows_and_commits_once(monkeypatch, tmp_path):
    price = _price_frame("AAA", [_bar(_TODAY)])
    stored_latest = datetime(2026, 11, 7, 20, tzinfo=_UTC)
    stored_old = datetime(2026, 11, 1, 20, tzinfo=_UTC)
    stored_cad = datetime(2026, 11, 3, 20, tzinfo=_UTC)
    jpy_fetch = _fx_frame("JPY/EUR", [(_TODAY, 0.0062, datetime(2026, 11, 8, 20, tzinfo=_UTC))])
    usd_fetch = _fx_frame("USD/EUR", [(date(2026, 11, 7), 0.93, datetime(2026, 11, 8, 20, tzinfo=_UTC))])
    provider = _FakeProvider(
        ("AAA",),
        [_result(price)],
        fx_results=[_fx_result(jpy_fetch), _fx_result(usd_fetch)],
    )
    clean_path = _prepare(monkeypatch, tmp_path, provider)
    fx_path = clean_path.parent / "fx.parquet"
    stored_fx = pd.concat(
        [
            _fx_frame("USD/EUR", [(date(2026, 11, 1), 0.91, stored_old)]),
            _fx_frame("USD/EUR", [(date(2026, 11, 7), 0.92, stored_latest)]),
            _fx_frame("CAD/EUR", [(date(2026, 11, 3), 0.67, stored_cad)]),
        ],
        ignore_index=True,
    )
    stored_fx.to_parquet(fx_path, index=False)
    commits = _capture_fx_commits(monkeypatch, tmp_path, fx_path)

    message = DataService(config=_fx_config(("USD", "JPY", "EUR"))).refresh_yfinance_data(
        years=5,
        include_reference_data=False,
        include_fundamentals=False,
        include_fx=True,
    )

    assert set(provider.fx_calls) == {
        (("JPY/EUR",), years_before(_TODAY, 5), _TODAY),
        (("USD/EUR",), date(2026, 10, 24), _TODAY),
    }
    assert len(commits) == 1
    merged_input = commits[0].data
    old_usd = merged_input.loc[
        merged_input["pair"].eq("USD/EUR") & (pd.to_datetime(merged_input["as_of_date"]).dt.date == date(2026, 11, 1))
    ].iloc[0]
    assert pd.Timestamp(old_usd["ingested_at"]) == pd.Timestamp(stored_old)
    assert pd.Timestamp(old_usd["fetched_at"]) == pd.Timestamp(stored_old + timedelta(minutes=1))

    final = _read_fx(fx_path)
    assert set(final["pair"]) == {"USD/EUR", "JPY/EUR", "CAD/EUR"}
    usd_nov_1 = final.loc[final["pair"].eq("USD/EUR") & final["as_of_date"].eq(date(2026, 11, 1))].iloc[0]
    usd_nov_7 = final.loc[final["pair"].eq("USD/EUR") & final["as_of_date"].eq(date(2026, 11, 7))].iloc[0]
    assert usd_nov_1["rate"] == 0.91
    assert pd.Timestamp(usd_nov_1["ingested_at"]) == pd.Timestamp(stored_old)
    assert usd_nov_7["rate"] == 0.93
    assert len(final.loc[final["pair"].eq("USD/EUR") & final["as_of_date"].eq(date(2026, 11, 7))]) == 1
    assert "Validated and committed 1 price rows" in message


def test_failed_fx_pair_keeps_stored_rows_and_price_commit(monkeypatch, tmp_path):
    price = _price_frame("AAA", [_bar(_TODAY)])
    old_ingested = datetime(2026, 11, 7, 20, tzinfo=_UTC)
    provider = _FakeProvider(
        ("AAA",),
        [_result(price)],
        fx_results=[_fx_result(None, status="error", message="JPY/EUR: no rows returned")],
    )
    clean_path = _prepare(monkeypatch, tmp_path, provider)
    fx_path = clean_path.parent / "fx.parquet"
    stored = _fx_frame("JPY/EUR", [(date(2026, 11, 7), 0.006, old_ingested)])
    stored.to_parquet(fx_path, index=False)
    commits = _capture_fx_commits(monkeypatch, tmp_path, fx_path)

    service = DataService(config=_fx_config(("JPY", "EUR")))
    message = service.refresh_yfinance_data(
        years=5,
        include_reference_data=False,
        include_fundamentals=False,
        include_fx=True,
    )

    assert service.last_operation_succeeded
    assert price_store_digest(_store(clean_path)) is not None
    assert _stored(clean_path)["date"].max() == _TODAY
    assert _read_fx(fx_path)["rate"].tolist() == [0.006]
    assert len(commits) == 0
    assert "FX not refreshed: JPY/EUR" in message


def test_include_fx_false_never_calls_fetch_fx(monkeypatch, tmp_path):
    provider = _FakeProvider(("AAA",), [_result(_price_frame("AAA", [_bar(_TODAY)]))])

    _run(provider, monkeypatch, tmp_path)

    assert provider.fx_calls == []


@pytest.mark.parametrize(
    ("failure_message", "usd_refreshed"),
    [
        ("Partial FX refresh rejected; no incomplete FX set was committed. JPY/EUR: [error] RuntimeError: x", True),
        ("FX fetch failed without a pair-specific reason", False),
    ],
)
def test_fx_group_error_preserves_failed_pairs(monkeypatch, tmp_path, failure_message, usd_refreshed):
    stored_day = date(2026, 11, 7)
    old_ingested = datetime(2026, 11, 7, 20, tzinfo=_UTC)
    new_ingested = datetime(2026, 11, 8, 20, tzinfo=_UTC)
    stored_jpy = _fx_frame("JPY/EUR", [(stored_day, 0.006, old_ingested)])
    stored_usd = _fx_frame("USD/EUR", [(stored_day, 0.92, old_ingested)])
    stored = pd.concat([stored_jpy, stored_usd], ignore_index=True)
    fetched = pd.concat(
        [
            _fx_frame("JPY/EUR", [(stored_day, 0.007, new_ingested), (_TODAY, 0.008, new_ingested)]),
            _fx_frame("USD/EUR", [(stored_day, 0.94, new_ingested), (_TODAY, 0.95, new_ingested)]),
        ],
        ignore_index=True,
    )
    provider = _FakeProvider(
        ("AAA",),
        [_result(_price_frame("AAA", [_bar(_TODAY)]))],
        fx_results=[_fx_result(fetched, status="error", message=failure_message)],
    )
    clean_path = _prepare(monkeypatch, tmp_path, provider)
    fx_path = clean_path.parent / "fx.parquet"
    stored.to_parquet(fx_path, index=False)
    stored_bytes = fx_path.read_bytes()
    commits = _capture_fx_commits(monkeypatch, tmp_path, fx_path)

    message = DataService(config=_fx_config(("JPY", "USD", "EUR"))).refresh_yfinance_data(
        years=5, include_reference_data=False, include_fundamentals=False, include_fx=True,
    )

    assert provider.fx_calls == [(("JPY/EUR", "USD/EUR"), date(2026, 10, 24), _TODAY)]
    final = _read_fx(fx_path)
    if usd_refreshed:
        assert len(commits) == 1
        committed_jpy = commits[0].data.loc[commits[0].data["pair"].eq("JPY/EUR")].reset_index(drop=True)
        pd.testing.assert_frame_equal(committed_jpy, stored_jpy, check_dtype=False)
        final_jpy = final.loc[final["pair"].eq("JPY/EUR")].reset_index(drop=True)
        preserved_columns = [column for column in final.columns if column != "staleness_status"]
        pd.testing.assert_frame_equal(final_jpy[preserved_columns], stored_jpy[preserved_columns], check_dtype=False)
        final_usd = final.loc[final["pair"].eq("USD/EUR")]
        assert set(final_usd["as_of_date"]) == {stored_day, _TODAY}
        assert final_usd.loc[final_usd["as_of_date"].eq(stored_day), "rate"].iloc[0] == 0.94
        assert final_usd.loc[final_usd["as_of_date"].eq(_TODAY), "rate"].iloc[0] == 0.95
        assert "FX not refreshed: JPY/EUR." in message
        assert "FX not refreshed: USD/EUR" not in message
    else:
        assert commits == []
        assert fx_path.read_bytes() == stored_bytes
        pd.testing.assert_frame_equal(final, stored, check_dtype=False)
        assert "FX not refreshed: JPY/EUR, USD/EUR." in message


@pytest.mark.parametrize(
    ("status", "failure_message"),
    [("error", "FX fetch failed"), ("error", "JPY/EUR: fetch failed"), ("ok", "JPY/EUR: fetch failed")],
)
def test_fx_failure_with_rows_keeps_pair_and_commits_other_pairs(monkeypatch, tmp_path, status, failure_message):
    old_ingested = datetime(2026, 11, 7, 20, tzinfo=_UTC)
    new_ingested = datetime(2026, 11, 8, 20, tzinfo=_UTC)
    failed_rows = _fx_frame("JPY/EUR", [(date(2026, 11, 7), 0.007, new_ingested), (_TODAY, 0.008, new_ingested)])
    usd_rows = _fx_frame("USD/EUR", [(date(2026, 11, 6), 0.94, new_ingested), (_TODAY, 0.95, new_ingested)])
    provider = _FakeProvider(
        ("AAA",),
        [_result(_price_frame("AAA", [_bar(_TODAY)]))],
        fx_results=[
            _fx_result(failed_rows, status=status, message=failure_message),
            _fx_result(usd_rows),
        ],
    )
    clean_path = _prepare(monkeypatch, tmp_path, provider)
    fx_path = clean_path.parent / "fx.parquet"
    stored_jpy = _fx_frame("JPY/EUR", [(date(2026, 11, 7), 0.006, old_ingested)])
    stored_usd = _fx_frame("USD/EUR", [(date(2026, 11, 6), 0.92, old_ingested)])
    pd.concat([stored_jpy, stored_usd], ignore_index=True).to_parquet(fx_path, index=False)
    commits = _capture_fx_commits(monkeypatch, tmp_path, fx_path)

    message = DataService(config=_fx_config(("JPY", "USD", "EUR"))).refresh_yfinance_data(
        years=5, include_reference_data=False, include_fundamentals=False, include_fx=True,
    )

    assert len(commits) == 1
    committed_jpy = commits[0].data.loc[commits[0].data["pair"].eq("JPY/EUR")].reset_index(drop=True)
    pd.testing.assert_frame_equal(committed_jpy, stored_jpy, check_dtype=False)
    final = _read_fx(fx_path)
    final_jpy = final.loc[final["pair"].eq("JPY/EUR")].reset_index(drop=True)
    preserved_columns = [column for column in final.columns if column != "staleness_status"]
    pd.testing.assert_frame_equal(final_jpy[preserved_columns], stored_jpy[preserved_columns], check_dtype=False)
    final_usd = final.loc[final["pair"].eq("USD/EUR")]
    assert set(final_usd["as_of_date"]) == {date(2026, 11, 6), _TODAY}
    assert final_usd.loc[final_usd["as_of_date"].eq(date(2026, 11, 6)), "rate"].iloc[0] == 0.94
    assert final_usd.loc[final_usd["as_of_date"].eq(_TODAY), "rate"].iloc[0] == 0.95
    assert "FX not refreshed: JPY/EUR." in message
    assert "FX not refreshed: USD/EUR" not in message
    assert _stored(clean_path)["date"].max() == _TODAY


@pytest.mark.parametrize("invalid", [0.0, float("nan"), float("inf")])
@pytest.mark.parametrize("has_history", [True, False])
def test_invalid_adjusted_window_keeps_original_history(monkeypatch, tmp_path, invalid, has_history):
    floor = years_before(_TODAY, 5)
    shared = date(2026, 10, 30)
    stored_a = _price_frame("A", [_bar(floor), _bar(shared)])
    # Rejected history must survive even outside the normal incremental retention span.
    stored_b = _price_frame("B", [_bar(floor - timedelta(days=10), 90), _bar(shared, 90)])
    stored = pd.concat([stored_a, stored_b], ignore_index=True) if has_history else stored_a
    window_a = _price_frame("A", [_bar(shared, 102, adjusted=100), _bar(_TODAY, 103)])
    window_b = _price_frame("B", [_bar(shared, 102, adjusted=invalid), _bar(_TODAY, 103)])
    window = pd.concat([window_a, window_b], ignore_index=True)
    provider = _FakeProvider(("A", "B"), [_result(window)])
    real_validate = data_service.validate_prices
    clean_path = _prepare(monkeypatch, tmp_path, provider, stored)
    monkeypatch.setattr(data_service, "validate_prices", real_validate)
    started = pd.Timestamp.now(tz="UTC")

    message = DataService(config=None).refresh_yfinance_data(
        include_reference_data=False, include_fundamentals=False, incremental=True,
    )

    final = _stored(clean_path)
    expected_a = _stored_from_frame(pd.concat([stored_a.iloc[:1], window_a], ignore_index=True))
    actual_a = final.loc[final.etf_id.eq("A")].reset_index(drop=True)
    # The kept bar keeps its stamps; the revised and the new bar are stamped at retrieval (C1).
    stamps = ["ingested_at", "known_at", "available_at"]
    pd.testing.assert_frame_equal(actual_a.drop(columns=stamps), expected_a.drop(columns=stamps), check_dtype=False)
    assert actual_a.loc[0, stamps].tolist() == expected_a.loc[0, stamps].tolist()
    assert actual_a["known_at"].iloc[1:].ge(started).all()
    if has_history:
        pd.testing.assert_frame_equal(
            final.loc[final.etf_id.eq("B")].reset_index(drop=True), _stored_from_frame(stored_b), check_dtype=False,
        )
    else:
        assert set(final.etf_id) == {"A"}
        assert "PARTIAL refresh, not ok: no price data for B." in message
    quarantine = pd.read_parquet(tmp_path / "data" / "quality" / "price_quarantine_2026-11-08.parquet")
    pd.testing.assert_frame_equal(
        quarantine.drop(columns="quarantine_reason"), window_b.reset_index(drop=True), check_dtype=False,
    )
    assert quarantine.quarantine_reason.tolist() == ["invalid_adjusted_close"] * 2
    assert "Adjusted close invalid from Yahoo, stored history kept: B." in message
    assert "Validated and committed" in message
    assert len(provider.calls) == 1  # an invalid window cannot authorize a full refetch


@pytest.mark.parametrize("has_history", [True, False])
def test_invalid_adjusted_full_refetch_discards_window_and_keeps_history(monkeypatch, tmp_path, has_history):
    floor = years_before(_TODAY, 5)
    shared = date(2026, 10, 30)
    stored_a = _price_frame("A", [_bar(floor), _bar(shared)])
    stored_b = _price_frame("B", [_bar(floor - timedelta(days=10), 90), _bar(shared, 90)])
    stored = pd.concat([stored_a, stored_b], ignore_index=True) if has_history else stored_a
    window_a = _price_frame("A", [_bar(shared), _bar(_TODAY)])
    window_b = _price_frame("B", [_bar(shared, adjusted=110), _bar(_TODAY, 103)])
    full_b = _price_frame("B", [_bar(floor, adjusted=-1), _bar(shared), _bar(_TODAY)])
    provider = _FakeProvider(("A", "B"), [_result(pd.concat([window_a, window_b])), _result(full_b)])
    real_validate = data_service.validate_prices
    clean_path = _prepare(monkeypatch, tmp_path, provider, stored)
    monkeypatch.setattr(data_service, "validate_prices", real_validate)

    message = DataService(config=None).refresh_yfinance_data(
        include_reference_data=False, include_fundamentals=False, incremental=True,
    )

    final = _stored(clean_path)
    assert set(final.loc[final.etf_id.eq("A"), "date"]) == {floor, shared, _TODAY}
    if has_history:
        pd.testing.assert_frame_equal(
            final.loc[final.etf_id.eq("B")].reset_index(drop=True), _stored_from_frame(stored_b), check_dtype=False,
        )
    else:
        assert set(final.etf_id) == {"A"}
        assert "PARTIAL refresh, not ok: no price data for B." in message
    quarantine = pd.read_parquet(tmp_path / "data" / "quality" / "price_quarantine_2026-11-08.parquet")
    expected = pd.concat([window_b, full_b], ignore_index=True)
    pd.testing.assert_frame_equal(quarantine.drop(columns="quarantine_reason"), expected, check_dtype=False)
    assert set(quarantine.quarantine_reason) == {"invalid_adjusted_close"}
    assert "Adjusted close invalid from Yahoo, stored history kept: B." in message
    assert "Validated and committed" in message
    assert provider.calls[1][0] == ("B",)


def _run_real_validation(
    provider: _FakeProvider, monkeypatch, tmp_path: Path, stored: pd.DataFrame, *, incremental: bool = True
):
    real_validate = data_service.validate_prices
    clean_path = _prepare(monkeypatch, tmp_path, provider, stored)
    monkeypatch.setattr(data_service, "validate_prices", real_validate)
    message = DataService(config=None).refresh_yfinance_data(
        include_reference_data=False, include_fundamentals=False, incremental=incremental,
    )
    return clean_path, message


@pytest.mark.parametrize("case", ["returned_with_gap_fill", "not_returned", "full_refresh", "utc_timestamp_store"])
def test_stale_instrument_without_new_bar_commits_others_and_keeps_its_stored_rows(monkeypatch, tmp_path, case):
    floor = years_before(_TODAY, 5)
    shared = date(2026, 10, 30)
    last_dead_bar = date(2026, 10, 19)  # inside the 14-day overlap window, too old at 2026-11-08
    stored_dead = _price_frame("DEAD", [_bar(floor), _bar(last_dead_bar)])
    stored = pd.concat([_price_frame("LIVE", [_bar(floor), _bar(shared)]), stored_dead], ignore_index=True)
    if case == "utc_timestamp_store":
        stored["date"] = pd.to_datetime(stored["date"]).dt.tz_localize("UTC")
    live = _price_frame("LIVE", [_bar(floor), _bar(shared), _bar(_TODAY)] if case == "full_refresh" else [_bar(shared), _bar(_TODAY)])
    dead = {
        "returned_with_gap_fill": _price_frame("DEAD", [_bar(date(2026, 10, 16)), _bar(last_dead_bar)]),
        "full_refresh": _price_frame("DEAD", [_bar(last_dead_bar)]),  # the full fetch omits the older stored row
        "utc_timestamp_store": _price_frame("DEAD", [_bar(last_dead_bar)]),
    }.get(case)
    window = live if dead is None else pd.concat([live, dead], ignore_index=True)
    provider = _FakeProvider(("LIVE", "DEAD"), [_result(window)])

    clean_path, message = _run_real_validation(
        provider, monkeypatch, tmp_path, stored, incremental=case != "full_refresh"
    )

    final = _stored(clean_path)
    assert _TODAY in set(final.loc[final.etf_id.eq("LIVE"), "date"])
    assert sorted(final.loc[final.etf_id.eq("DEAD"), "date"]) == [floor, last_dead_bar]
    assert "Validated and committed" in message
    assert "No new bar, stored history kept (stale): DEAD." in message


@pytest.mark.parametrize("future_stored_bar", [False, True])
def test_stale_new_bar_still_blocks_the_commit(monkeypatch, tmp_path, future_stored_bar):
    floor = years_before(_TODAY, 5)
    shared = date(2026, 10, 30)
    late_rows = [_bar(floor), _bar(date(2026, 10, 16))]
    if future_stored_bar:
        late_rows.append(_bar(_TODAY + timedelta(days=1)))  # after the run date: must not count as known
    stored = pd.concat(
        [_price_frame("LIVE", [_bar(floor), _bar(shared)]), _price_frame("LATE", late_rows)], ignore_index=True,
    )
    window = pd.concat(
        [
            _price_frame("LIVE", [_bar(shared), _bar(_TODAY)]),
            _price_frame("LATE", [_bar(date(2026, 10, 16)), _bar(date(2026, 10, 19))]),  # new, but already stale
        ],
        ignore_index=True,
    )
    provider = _FakeProvider(("LIVE", "LATE"), [_result(window)])

    clean_path, message = _run_real_validation(provider, monkeypatch, tmp_path, stored)

    assert _TODAY not in set(_stored(clean_path).loc[lambda frame: frame.etf_id.eq("LIVE"), "date"])
    assert "not committed because validation blocked them" in message
    assert "LATE" in message


def _blocked_run(monkeypatch, tmp_path):
    """LATE gets a new but already stale bar: the run blocks and stages its batch."""
    floor = years_before(_TODAY, 5)
    shared = date(2026, 10, 30)
    stored_late = _price_frame("LATE", [_bar(floor), _bar(date(2026, 10, 16))])
    stored = pd.concat([_price_frame("LIVE", [_bar(floor), _bar(shared)]), stored_late], ignore_index=True)
    window = pd.concat(
        [
            _price_frame("LIVE", [_bar(shared), _bar(_TODAY)]),
            _price_frame("LATE", [_bar(date(2026, 10, 16)), _bar(date(2026, 10, 19))]),
        ],
        ignore_index=True,
    )
    provider = _FakeProvider(("LIVE", "LATE"), [_result(window)])
    clean_path, message = _run_real_validation(provider, monkeypatch, tmp_path, stored)
    assert message.startswith("Yahoo Finance prices fetched but not committed because validation blocked them: LATE")
    staged = tmp_path / "data" / "staging" / f"prices_{_TODAY.isoformat()}.parquet"
    return clean_path, staged, floor


def _rerun(monkeypatch, provider: _FakeProvider) -> str:
    monkeypatch.setattr(data_service.YFinanceProvider, "from_config", classmethod(lambda cls, _config: provider))
    return DataService(config=None).refresh_yfinance_data(
        include_reference_data=False, include_fundamentals=False, incremental=True,
    )


def test_blocked_refresh_keeps_the_batch_and_the_rerun_commits_it_without_fetching(monkeypatch, tmp_path):
    clean_path, staged, floor = _blocked_run(monkeypatch, tmp_path)
    fetched_at = pd.Timestamp(pd.read_parquet(staged).attrs["staging"]["fetched_at"])

    # The owner disables the dead instrument; the same-session rerun commits the staged batch.
    rerun = _FakeProvider(("LIVE",), [])
    message = _rerun(monkeypatch, rerun)

    assert rerun.calls == []
    final = _stored(clean_path)
    live_today = final.loc[final.etf_id.eq("LIVE") & final.date.eq(_TODAY)]
    assert pd.Timestamp(live_today["known_at"].iloc[0]) >= fetched_at  # never stamped before the fetch
    assert sorted(final.loc[final.etf_id.eq("LATE"), "date"]) == [floor, date(2026, 10, 16)]
    assert "Validated and committed" in message
    assert not staged.exists()


def test_blocked_staged_rerun_still_blocks_and_keeps_the_batch(monkeypatch, tmp_path):
    clean_path, staged, _ = _blocked_run(monkeypatch, tmp_path)
    store_before = read_price_manifest(_store(clean_path))

    rerun = _FakeProvider(("LIVE", "LATE"), [])
    message = _rerun(monkeypatch, rerun)

    assert rerun.calls == []
    assert message.startswith("Yahoo Finance prices fetched but not committed because validation blocked them: LATE")
    assert read_price_manifest(_store(clean_path)) == store_before
    assert staged.is_file()


def test_changed_store_fetches_instead_of_committing_the_staged_batch(monkeypatch, tmp_path):
    clean_path, staged, floor = _blocked_run(monkeypatch, tmp_path)
    changed = _stored(clean_path)
    changed = changed.loc[changed.etf_id.eq("LIVE")]
    data_service.commit_price_import(_result(changed))  # another writer committed after the batch was staged

    rerun = _FakeProvider(("LIVE",), [_result(_price_frame("LIVE", [_bar(date(2026, 10, 30)), _bar(_TODAY, 104)]))])
    message = _rerun(monkeypatch, rerun)

    assert len(rerun.calls) == 1
    assert "Staged Yahoo Finance prices" not in message
    final = _stored(clean_path)
    assert final.loc[final.etf_id.eq("LIVE") & final.date.eq(_TODAY), "close"].tolist() == [104]


def test_a_blocked_batch_is_bound_to_the_store_its_index_was_read_from(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    stored = pd.concat([_price_frame("LIVE", [_bar(floor), _bar(date(2026, 10, 30))]),
                        _price_frame("LATE", [_bar(floor), _bar(date(2026, 10, 16))])], ignore_index=True)
    window = pd.concat([_price_frame("LIVE", [_bar(date(2026, 10, 30)), _bar(_TODAY)]),
                        _price_frame("LATE", [_bar(date(2026, 10, 16)), _bar(date(2026, 10, 19))])], ignore_index=True)
    real_validate = data_service.validate_prices
    clean_path = _prepare(monkeypatch, tmp_path, _FakeProvider(("LIVE", "LATE"), [_result(window)]), stored)
    store = _store(clean_path)
    indexed: list[str | None] = []

    def validate_after_another_commit(*args, **kwargs):
        indexed.append(price_store_digest(store))  # nothing was committed since the index was read
        other = load_prices(store, etf_ids=["LIVE"])
        data_service.commit_price_import(_result(other.assign(close=other["close"] + 1)), replace_ids=())
        return real_validate(*args, **kwargs)

    monkeypatch.setattr(data_service, "validate_prices", validate_after_another_commit)
    message = DataService(config=None).refresh_yfinance_data(
        include_reference_data=False, include_fundamentals=False, incremental=True,
    )

    assert message.startswith("Yahoo Finance prices fetched but not committed because validation blocked them: LATE")
    staged = pd.read_parquet(tmp_path / "data" / "staging" / f"prices_{_TODAY.isoformat()}.parquet")
    assert staged.attrs["staging"]["store_sha256"] == indexed[0] != price_store_digest(store)


def test_incremental_refresh_hashes_no_price_frame(monkeypatch, tmp_path):
    """The nightly shape (quarantine, then a stale instrument kept): no price frame is hashed; the commit records the
    store digest."""
    import json

    from etf_cockpit.data import import_pipeline, price_quarantine, provenance

    floor = years_before(_TODAY, 5)
    shared = date(2026, 10, 30)
    stored = pd.concat(
        [_price_frame("LIVE", [_bar(floor), _bar(shared)]), _price_frame("DEAD", [_bar(floor), _bar(date(2026, 10, 19))])],
        ignore_index=True,
    )
    window = _price_frame("LIVE", [_bar(shared), _bar(date(2026, 11, 5)), _bar(_TODAY)])
    window.loc[1, "high"] = window.loc[1, "low"] - 1.0  # an impossible bar: quarantined
    provider = _FakeProvider(("LIVE", "DEAD"), [_result(window)])
    digests: list[str] = []
    real = provenance.sha256_dataframe

    def counted(frame):
        digests.append(real(frame))
        return digests[-1]

    for module in (data_service, price_quarantine, import_pipeline, provenance):
        if hasattr(module, "sha256_dataframe"):
            monkeypatch.setattr(module, "sha256_dataframe", counted)

    clean_path, message = _run_real_validation(provider, monkeypatch, tmp_path, stored)

    assert "Quarantined 1 invalid OHLC rows" in message
    assert "No new bar, stored history kept (stale): DEAD." in message
    metadata = next((tmp_path / "data" / "snapshots" / "prices").glob("*_prices_metadata.json"))
    assert digests == []
    assert json.loads(metadata.read_text(encoding="utf-8"))["checksum"] == price_store_digest(_store(clean_path))


def _multi_month_refresh(monkeypatch, tmp_path):
    """A stored history of six months for AAA, BBB and CCC, and one incremental refresh at a fixed commit time: AAA
    gets its window with one revised bar (upserted), BBB an adjusted-close mismatch (fully refetched), CCC nothing."""

    from etf_cockpit.data import import_pipeline

    days = [day.date() for day in pd.bdate_range("2026-06-01", "2026-11-06")]
    window_days = [day for day in days if day >= date(2026, 10, 23)]
    t0, t1 = datetime(2026, 11, 7, 6, tzinfo=_UTC), datetime(2026, 11, 8, 22, tzinfo=_UTC)
    stored = import_pipeline.stamp_price_availability(
        None, pd.concat([_price_frame(name, [_bar(day) for day in days]) for name in ("AAA", "BBB", "CCC")],
                        ignore_index=True), retrieved_at=t0)
    window = pd.concat([
        _price_frame("AAA", [_bar(day, 101 if day == date(2026, 11, 2) else 100, adjusted=100) for day in [*window_days, _TODAY]]),
        _price_frame("BBB", [_bar(day, adjusted=98) for day in [*window_days, _TODAY]]),
    ], ignore_index=True)
    full = _price_frame("BBB", [_bar(day, adjusted=98) for day in [*days, _TODAY]])
    provider = _FakeProvider(("AAA", "BBB", "CCC"), [_result(window), _result(full)])
    clean_path = _prepare(monkeypatch, tmp_path, provider, stored)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return t1

    monkeypatch.setattr(import_pipeline, "datetime", Clock)
    return clean_path, provider, stored, window, full, date(2026, 10, 23), t1


def test_incremental_refresh_reads_no_whole_store_and_commits_only_the_fetched_rows(monkeypatch, tmp_path):
    import pyarrow.parquet as pq

    clean_path, provider, _stored_frame, window, full, window_start, _t1 = _multi_month_refresh(monkeypatch, tmp_path)
    loads, frames, parts, commits = [], [], [], []
    real_load, real_read_parquet, real_read_table = data_service.load_prices, pd.read_parquet, pq.read_table
    real_commit = data_service.commit_price_import
    store_dir = _store(clean_path).with_suffix("")

    def load(*args, **kwargs):
        loads.append(kwargs)
        frames.append(real_load(*args, **kwargs))
        return frames[-1]

    def read_parquet(path, *args, **kwargs):
        if isinstance(path, (str, Path)):
            parts.append((Path(path), kwargs.get("filters")))
        return real_read_parquet(path, *args, **kwargs)

    def read_table(path, *args, **kwargs):
        if isinstance(path, (str, Path)):
            parts.append((Path(path), kwargs.get("filters")))
        return real_read_table(path, *args, **kwargs)

    monkeypatch.setattr(data_service, "load_prices", load)
    monkeypatch.setattr(pd, "read_parquet", read_parquet)
    monkeypatch.setattr(pq, "read_table", read_table)
    monkeypatch.setattr(data_service, "commit_price_import",
                        lambda result, **mode: commits.append((result.data, mode)) or real_commit(result, **mode))

    message = DataService(config=None).refresh_yfinance_data(years=5, include_reference_data=False, incremental=True)

    assert "1 incremental instruments, 1 full refetches" in message
    assert loads and all(kwargs.get("etf_ids") and kwargs.get("start") >= window_start for kwargs in loads)
    assert all(len(frame) < 3 * 30 for frame in frames)  # a window, never the six months of three instruments
    assert clean_path not in {path for path, _ in parts}
    # Every other read is one month part: the one-time migration spill, or a month the commit rewrites (BBB).
    assert [path for path, _ in parts if path.parent not in (store_dir, store_dir / ".migration")] == []
    (data, mode), = commits
    expected = pd.concat([window[window["etf_id"].eq("AAA")], full], ignore_index=True)
    assert mode == {"replace_ids": ["BBB"]}
    pd.testing.assert_frame_equal(
        data.sort_values(["etf_id", "date"]).reset_index(drop=True),
        expected.sort_values(["etf_id", "date"]).reset_index(drop=True), check_dtype=False)


def test_incremental_refresh_stores_the_rows_and_stamps_of_the_whole_store_merge(monkeypatch, tmp_path):
    from etf_cockpit.data import import_pipeline

    clean_path, _provider, stored, window, full, window_start, t1 = _multi_month_refresh(monkeypatch, tmp_path)

    DataService(config=None).refresh_yfinance_data(years=5, include_reference_data=False, incremental=True)

    # The pre-change rule: stored rows kept, window rows upserted, full-refetch instruments replaced; one whole stamp.
    aaa = window[window["etf_id"].eq("AAA")]
    replaced = stored["etf_id"].eq("BBB") | (
        stored["etf_id"].eq("AAA") & stored["date"].ge(window_start) & stored["date"].isin(set(aaa["date"])))
    merged = pd.concat([stored[~replaced], aaa, full], ignore_index=True)
    merged["date"] = pd.to_datetime(merged["date"]).dt.date
    path = tmp_path / "expected.parquet"
    path.write_bytes(import_pipeline._parquet_bytes(import_pipeline.stamp_price_availability(stored, merged, retrieved_at=t1)))
    expected = load_prices(path)

    def ordered(frame):
        return frame.sort_values(["etf_id", "date"], kind="stable").reset_index(drop=True)

    actual = _stored(clean_path)
    pd.testing.assert_frame_equal(ordered(actual)[expected.columns], ordered(expected))
    assert actual.loc[actual["etf_id"].eq("AAA") & actual["date"].eq(date(2026, 11, 2)), "known_at"].tolist() == [pd.Timestamp(t1)]


class _AlwaysFetchProvider(_FakeProvider):
    """Records the provider's ``always_fetch`` at each price call."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.always_fetch: set[str] = set()
        self.always_fetch_seen: list[set[str]] = []

    def fetch_prices(self, symbols, start_date, end_date):
        self.always_fetch_seen.append(set(self.always_fetch))
        return super().fetch_prices(symbols, start_date, end_date)


def test_instruments_with_a_bar_in_the_last_10_days_always_get_their_history_call(monkeypatch, tmp_path):
    floor = years_before(_TODAY, 5)
    recent, old = _TODAY - timedelta(days=3), _TODAY - timedelta(days=40)
    stored = pd.concat([_price_frame("A", [_bar(floor), _bar(recent)]), _price_frame("B", [_bar(floor), _bar(old)])],
                       ignore_index=True)
    window = _price_frame("A", [_bar(recent, adjusted=90.0), _bar(_TODAY - timedelta(days=2))])  # adjusted mismatch
    full = _price_frame("A", [_bar(floor), _bar(recent), _bar(_TODAY - timedelta(days=2))])
    provider = _AlwaysFetchProvider(("A", "B"), [_result(window), _result(full)])

    _run(provider, monkeypatch, tmp_path, stored)

    assert provider.calls[1][0] == ("A",)  # the window fetch and the full refetch
    assert provider.always_fetch_seen == [{"A"}, {"A"}]


@pytest.mark.parametrize("unquoted", ["A", "B"])
def test_unquoted_instrument_is_fetched_only_with_a_recent_stored_bar(monkeypatch, tmp_path, unquoted):
    import sys

    from etf_cockpit.core.config import ProviderSection
    from etf_cockpit.data.yfinance_provider import YFinanceProvider

    floor, recent, new = years_before(_TODAY, 5), _TODAY - timedelta(days=3), _TODAY - timedelta(days=2)
    stored = pd.concat([_price_frame("A", [_bar(floor), _bar(recent)]),
                        _price_frame("B", [_bar(floor), _bar(_TODAY - timedelta(days=40))])], ignore_index=True)
    quoted = "B" if unquoted == "A" else "A"
    calls: list[str] = []

    def download(symbol, **_kwargs):
        calls.append(symbol)
        if symbol != "A.DE":
            return pd.DataFrame()
        return pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0, "Adj Close": 100.0,
                             "Volume": 100.0, "Dividends": 0.0, "Stock Splits": 0.0},
                            index=pd.to_datetime([recent, new]))

    class YfData:
        def __init__(self, session=None):
            pass

        def get_raw_json(self, url, params=None, timeout=30):
            return {"quoteResponse": {"result": [{"symbol": f"{quoted}.DE", "regularMarketPrice": 100.0}], "error": None}}

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=download, data=SimpleNamespace(YfData=YfData)))
    provider = YFinanceProvider(ProviderSection(symbols_map={"A": "A.DE", "B": "B.DE"}),
                                instrument_metadata={"A": {"currency": "EUR"}, "B": {"currency": "EUR"}},
                                retry_cooldown_seconds=0)

    clean_path, message = _run(provider, monkeypatch, tmp_path, stored)

    final = _stored(clean_path)
    assert "A.DE" in calls
    assert new in set(final.loc[final["etf_id"].eq("A"), "date"])
    assert set(final.loc[final["etf_id"].eq("B"), "date"]) == {floor, _TODAY - timedelta(days=40)}
    if unquoted == "B":
        assert calls == ["A.DE"]
        assert "B/B.DE: unknown to Yahoo quote" in message


# Thin tier (fetch-speed plan step 4, lever D4): one history call per 4 sessions.


def _tier_config(on: bool):
    from etf_cockpit.core.config import DataSettings

    return SimpleNamespace(data=DataSettings(thin_tier_refresh=on), universe=SimpleNamespace(etfs=[]))


def _tier_frame(instrument_id: str, days: list[date], close: float, volume: float, currency: str = "EUR") -> pd.DataFrame:
    frame = _price_frame(instrument_id, [_bar(day, close + 0.1 * (day.toordinal() % 7)) for day in days])
    return frame.assign(volume=volume, currency=currency)


def _ordered(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.sort_values(["etf_id", "date"], kind="stable").reset_index(drop=True)


def test_thin_tier_calls_only_known_thin_instruments_thin(monkeypatch, tmp_path):
    from etf_cockpit.data.duckdb_store import price_store_index
    from etf_cockpit.portfolio import paper_bots_execution, paper_trading

    end = date(2026, 11, 9)
    days = [day.date() for day in pd.bdate_range("2026-07-01", "2026-11-06")]
    mixed = _tier_frame("MIX", days, 10.0, 100.0)
    mixed.loc[:9, "currency"] = "GBP"  # two stored labels: a full refetch
    stored = pd.concat([
        _tier_frame("THIN", days, 10.0, 100.0),  # EUR 1,000 a day
        _tier_frame("LIQ", days, 100.0, 1e6),  # EUR 100M a day
        _tier_frame("NOVOL", days, 10.0, 0.0),
        _tier_frame("NANVOL", days, 10.0, float("nan")),
        _tier_frame("FEW", days[-19:], 10.0, 100.0),  # 19 sessions
        _tier_frame("NOFX", days, 10.0, 100.0, "USD"),  # no USD rate in the FX store
        _tier_frame("CUR", days, 10.0, 100.0),
        _tier_frame("HELD", days, 10.0, 100.0),
        _tier_frame("ACC", days, 10.0, 100.0),
        mixed,
    ], ignore_index=True)
    path = tmp_path / "prices.parquet"
    stored.to_parquet(path, index=False)
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "universe.yaml").write_text("etfs:\n  - id: CUR\n", encoding="utf-8")
    account = tmp_path / "data" / "operations" / "paper" / "accounts" / "ai-paper"
    account.mkdir(parents=True)
    (account / "ledger.jsonl").write_text("", encoding="utf-8")

    class _Ledger:
        def __init__(self, root, *, account_id):
            assert (root, account_id) == (tmp_path, "ai-paper")

        def snapshot(self):
            return SimpleNamespace(positions=[SimpleNamespace(instrument_id="ACC", quantity=5.0)])

    monkeypatch.setattr(data_service, "ROOT", tmp_path)
    monkeypatch.setattr(data_service, "CLEAN_DIR", tmp_path / "clean")
    monkeypatch.setattr(paper_bots_execution, "pending_fill_instruments", lambda root, cutoff: ["HELD"])
    monkeypatch.setattr(paper_trading, "PaperLedger", _Ledger)

    thin, _not_due = data_service._thin_tier(path, price_store_index(path, as_of=end), _tier_config(True), end)

    assert thin == {"THIN"}  # a new instrument has no stored row, so it is never a candidate


def _thin_due_days(ids: list[str], weekdays: list[date], *, no_run=(), closed=(), failed=None, every_night=False):
    """Run days on which each id gets its history call. ``closed``: sessions without a bar; ``failed``: (day, ids)
    whose call fails. A successful call stores the bars up to the session before the run day. Runs on ``weekdays``
    only, or on every night from the first to the last weekday."""

    if every_night:
        weekdays = [weekdays[0] + timedelta(days=number) for number in range((weekdays[-1] - weekdays[0]).days + 1)]

    sessions = [day for day in pd.bdate_range(weekdays[0] - timedelta(days=14), weekdays[-1]).date if day not in closed]
    newest = {key: sorted(day for day in sessions if day < weekdays[0])[-2] for key in ids}  # the last run's store
    fetched: dict[str, list[date]] = {key: [] for key in ids}
    sizing_days = _sizing_days()
    ages: list[int] = []
    for day in weekdays:
        if day in no_run:
            continue
        for key in ids:
            ages.append(int(np.busday_count(newest[key], day)))
            if data_service._thin_due(key, newest[key], day, sizing_days):
                fetched[key].append(day)
                if not (failed and day == failed[0] and key in failed[1]):
                    newest[key] = max(session for session in sessions if session < day)
    return fetched, ages


def test_thin_instruments_are_due_once_per_four_weekdays_and_never_starve():
    from collections import Counter

    ids = [f"ID{number}" for number in range(500)]
    slots = Counter(data_service._thin_slot(key) for key in ids)
    assert set(slots) == set(range(4)) and min(slots.values()) > 80
    weekdays = list(pd.bdate_range("2026-11-02", periods=30).date)

    fetched, _ages = _thin_due_days(ids, weekdays)
    for start in range(len(weekdays) - 3):  # the sizing-price term adds calls (see the night test)
        window = set(weekdays[start:start + 4])
        assert all(window.intersection(days) for days in fetched.values())

    # A due call that brings no new bar is sent again on the next run, also on a weekend.
    for day in [day for day in weekdays if day.weekday() in (0, 3, 4)][:6]:
        fetched, _ages = _thin_due_days(ids, weekdays, failed=(day, set(ids)), every_night=True)
        retried = [key for key, days in fetched.items() if day in days]
        assert retried and all(day + timedelta(days=1) in fetched[key] for key in retried), day

    # A day without a run, an exchange holiday and a failed call: each instrument still gets a call within 5 sessions.
    fetched, ages = _thin_due_days(ids, weekdays, no_run={weekdays[7]}, closed={weekdays[11]},
                                   failed=(weekdays[20], set(ids[:100])))
    for days in fetched.values():
        calls = [weekdays[0] - timedelta(days=3), *days, weekdays[-1] + timedelta(days=1)]
        assert max(int(np.busday_count(a, b)) for a, b in zip(calls, calls[1:])) <= 5
    assert max(ages) <= 6


def _sizing_days() -> int:
    """The sizing-price limit of the paper bot execution (calendar days from the decision date)."""

    from etf_cockpit.portfolio.paper_bots_execution import load_execution_config

    return int(load_execution_config()[1]["sizing_price_max_age_days"])


def test_thin_tier_trips_no_price_age_rule_on_any_night():
    """Nights 2026-11-02..2027-01-31, weekends and the year-end holidays included, every due call successful.
    Night D (daily_paper): the paper stages first (score session S = the newest stored benchmark session before D;
    decision date = D, the UTC date of the cutoff; sizing price = the newest bar before D), then the refresh with
    end D, which stores the bars before D (yfinance drops bars on or after ``end``)."""

    from etf_cockpit.data.validation import validate_prices
    from etf_cockpit.signals.simple_scores import _data_quality_raw_and_reason

    sizing_days = _sizing_days()
    ids = [f"T{number}" for number in range(40)]
    nights = [date(2026, 11, 2) + timedelta(days=number) for number in range(91)]
    xetra_closed = {date(2026, 12, 24), date(2026, 12, 25), date(2026, 12, 31), date(2027, 1, 1)}
    thin_closed = {date(2026, 12, 8), date(2026, 12, 25), date(2027, 1, 1)}  # the thin venue
    weekdays = list(pd.bdate_range(nights[0] - timedelta(days=500), nights[-1]).date)
    benchmark_sessions = [day for day in weekdays if day not in xetra_closed]
    thin_sessions = [day for day in weekdays if day not in thin_closed]
    seeded = nights[0] - timedelta(days=1)  # the Sunday refresh before the first night
    benchmark = max(day for day in benchmark_sessions if day < seeded)
    newest = {key: max(day for day in thin_sessions if day < seeded) for key in ids}

    def penalty(latest: date, decision: date) -> bool:
        return "preferred freshness window" in _data_quality_raw_and_reason(
            latest_date=latest.isoformat(), rows=300.0, missing_adjusted=0.0, non_adjusted_count=0.0, warnings=[],
            decision_date=decision)[1]

    scored, decisions = None, 0
    for night in nights:
        if benchmark != scored:  # a new session S: score, decide and size (else no_new_session)
            scored, decisions = benchmark, decisions + 1
            bars = pd.DataFrame([{"etf_id": key, "date": day} for key in ids
                                 for day in thin_sessions[-400:] if day <= newest[key]])
            bars = bars.groupby("etf_id").tail(300).assign(open=10.0, high=10.5, low=9.5, close=10.0,
                                                           adjusted_close=10.0, volume=100.0, currency="EUR")
            for block in (10, 5):  # the refresh default, the score backfill
                issues = validate_prices(bars, as_of_date=scored, block_stale_business_days=block, with_metadata=False).issues
                assert not [issue for issue in issues if "stale" in issue.code or issue.severity == "block"], (night, issues)
            assert not [key for key in ids if penalty(newest[key], scored)], night
            late = {key: (night - newest[key]).days for key in ids if (night - newest[key]).days > sizing_days}
            assert not late, (night, scored, late)  # paper_bots_execution: (decision date - price date).days
        # The night's refresh (end = night): the benchmark daily, a thin instrument when due.
        benchmark = max(day for day in benchmark_sessions if day < night)
        for key in ids:
            if data_service._thin_due(key, newest[key], night, sizing_days):
                newest[key] = max(day for day in thin_sessions if day < night)
    assert decisions >= 55


def test_thin_ids_read_in_batches_equal_one_read(monkeypatch, tmp_path):
    days = [day.date() for day in pd.bdate_range("2026-07-01", "2026-11-06")]
    stored = pd.concat([_tier_frame(f"I{number}", days, 10.0, 50.0 * number) for number in range(7)], ignore_index=True)
    path = tmp_path / "prices.parquet"
    stored.to_parquet(path, index=False)
    monkeypatch.setattr(data_service, "CLEAN_DIR", tmp_path / "clean")
    ids = sorted(set(stored["etf_id"]))

    whole = data_service._thin_ids(path, ids, {}, date(2026, 11, 9), 2_000.0)
    monkeypatch.setattr(data_service, "THIN_BATCH_IDS", 3)
    calls: list[int] = []
    load = data_service.load_prices
    monkeypatch.setattr(data_service, "load_prices", lambda *a, **k: calls.append(len(k["etf_ids"])) or load(*a, **k))

    assert data_service._thin_ids(path, ids, {}, date(2026, 11, 9), 2_000.0) == whole == {"I1", "I2", "I3"}  # I0 has no volume
    assert calls == [3, 3, 1]


class _TruthProvider:
    """Yahoo for simulated days: the rows of [start, end) of each requested instrument it does not skip."""

    def __init__(self, truth: pd.DataFrame):
        self.truth = truth
        self.always_fetch: set[str] = set()
        self.skip_history: set[str] = set()
        self.calls: list[tuple] = []

    def _symbol_map(self, symbols):
        return {key: key for key in (symbols or sorted(set(self.truth["etf_id"])))}

    def fetch_prices(self, symbols, start_date, end_date):
        self.calls.append((tuple(symbols), start_date, end_date, frozenset(self.skip_history)))
        ids = set(self._symbol_map(symbols)) - self.skip_history
        rows = self.truth[self.truth["etf_id"].isin(ids) & self.truth["date"].ge(start_date) & self.truth["date"].lt(end_date)]
        return _result(rows.reset_index(drop=True))


def _retrieved(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 21, 30, tzinfo=_UTC)


def _simulate(monkeypatch, root: Path, config, days: list[date]):
    """One incremental refresh per day of ``days`` on LIQ (liquid) and THIN (EUR 1,000 a day); the stored frame and the
    message after each."""

    from etf_cockpit.data import import_pipeline

    history = list(pd.bdate_range("2026-07-01", days[-1]).date)
    truth = pd.concat([_tier_frame("LIQ", history, 100.0, 1e6), _tier_frame("THIN", history, 10.0, 100.0)],
                      ignore_index=True)
    stored = import_pipeline.stamp_price_availability(None, truth[truth["date"] < days[0]], retrieved_at=_retrieved(days[0] - timedelta(days=3)))
    provider = _TruthProvider(truth)
    monkeypatch.setattr(data_service, "commit_price_import", import_pipeline.commit_price_import)  # unwrap an earlier run
    clean_path = _prepare(monkeypatch, root, provider, stored)
    clock: dict[str, date] = {}

    class Today(date):
        @classmethod
        def today(cls):
            return cls(clock["day"].year, clock["day"].month, clock["day"].day)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return _retrieved(clock["day"])

    monkeypatch.setattr(data_service, "date", Today)
    monkeypatch.setattr(import_pipeline, "datetime", Clock)
    states, messages = [load_prices(clean_path)], []
    for day in days:
        clock["day"] = day
        service = DataService(config=config)
        messages.append(service.refresh_yfinance_data(years=5, include_reference_data=False, incremental=True))
        assert service.last_operation_succeeded
        states.append(_stored(clean_path))
    return provider, states, messages


def test_thin_tier_skips_thin_instruments_until_due_and_then_stores_the_daily_rows(monkeypatch, tmp_path):
    days = list(pd.bdate_range("2026-11-09", periods=6).date)
    _daily_provider, daily, _ = _simulate(monkeypatch, tmp_path / "daily", _tier_config(False), days)
    provider, tier, messages = _simulate(monkeypatch, tmp_path / "tier", _tier_config(True), days)

    stamps = ["ingested_at", "known_at"]
    late_checked, skipped = 0, 0
    for number, day in enumerate(days, start=1):
        thin_now, thin_before = (_ordered(state[state["etf_id"].eq("THIN")]) for state in (tier[number], tier[number - 1]))
        due = data_service._thin_due("THIN", max(thin_before["date"]), day, _sizing_days())
        skipped += not due
        assert provider.calls[number - 1] == ((), provider.calls[number - 1][1], day, frozenset() if due else {"THIN"})
        assert "0 not returned" in messages[number - 1]
        assert ("1 not due today" in messages[number - 1]) is not due
        liquid = [_ordered(state[state["etf_id"].eq("LIQ")]).drop(columns=stamps) for state in (tier[number], daily[number])]
        pd.testing.assert_frame_equal(*liquid)
        if not due:
            pd.testing.assert_frame_equal(thin_now, thin_before)  # no history call: the stored rows stay untouched
            continue
        # Due: the same rows and availability as daily fetching; a late bar is known when it is retrieved (C1).
        pd.testing.assert_frame_equal(_ordered(tier[number]).drop(columns=stamps), _ordered(daily[number]).drop(columns=stamps))
        late = thin_now.loc[~thin_now["date"].isin(set(thin_before["date"]))]
        daily_thin = daily[number].loc[daily[number]["etf_id"].eq("THIN")].set_index("date")
        for row in late.itertuples():
            assert row.known_at == pd.Timestamp(_retrieved(day))
            next_day = (pd.Timestamp(row.date) + pd.offsets.BDay(1)).date()
            assert daily_thin.loc[row.date, "known_at"] == pd.Timestamp(_retrieved(next_day))
            late_checked += 1
    assert late_checked >= 1 and skipped >= 3  # 6 weekdays of a 4-session cycle: 1 or 2 due days


def test_thin_tier_off_sends_the_same_calls_and_stores_the_same_rows(monkeypatch, tmp_path):
    days = list(pd.bdate_range("2026-11-09", periods=6).date)
    base_provider, base, _ = _simulate(monkeypatch, tmp_path / "base", None, days)
    off_provider, off, _ = _simulate(monkeypatch, tmp_path / "off", _tier_config(False), days)

    assert off_provider.calls == base_provider.calls
    assert all(call[3] == frozenset() for call in off_provider.calls)
    for expected, actual in zip(base, off):
        pd.testing.assert_frame_equal(_ordered(actual), _ordered(expected))


def test_provider_sends_no_history_call_for_a_thin_instrument_not_due_and_reports_no_failure(monkeypatch):
    import sys

    from etf_cockpit.core.config import ProviderSection
    from etf_cockpit.data.yfinance_provider import YFinanceProvider

    downloads: list[str] = []
    quoted: list[str] = []

    def download(symbol, **_kwargs):
        downloads.append(symbol)
        return pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0, "Adj Close": 100.0,
                             "Volume": 100.0, "Dividends": 0.0, "Stock Splits": 0.0}, index=pd.to_datetime([date(2026, 11, 6)]))

    class YfData:
        def __init__(self, session=None):
            pass

        def get_raw_json(self, url, params=None, timeout=30):
            symbols = params["symbols"].split(",")
            quoted.extend(symbols)
            return {"quoteResponse": {"result": [{"symbol": symbol, "regularMarketPrice": 100.0} for symbol in symbols],
                                      "error": None}}

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=download, data=SimpleNamespace(YfData=YfData)))
    provider = YFinanceProvider(ProviderSection(symbols_map={"A": "A.DE", "T": "T.DE"}),
                                instrument_metadata={"A": {"currency": "EUR"}, "T": {"currency": "EUR"}},
                                retry_cooldown_seconds=0)
    provider.skip_history = {"T"}

    result = provider.fetch_prices([], date(2026, 10, 26), date(2026, 11, 9))

    assert downloads == ["A.DE"]
    assert sorted(quoted) == ["A.DE", "T.DE"]  # the quote sweep still covers it
    assert result.ok and set(result.data["etf_id"]) == {"A"}


def _per_instrument_full_reason(stored: pd.DataFrame, fetched: pd.DataFrame) -> str | None:
    """The per-instrument checks of the incremental merge up to 2026-12-11 (the oracle of the vectorised checks)."""

    dates = data_service._normalised_price_dates
    if "currency" in stored.columns and "currency" in fetched.columns:
        if stored["currency"].dropna().astype(str).str.strip().nunique() > 1:
            return "currency mismatch"
        if "date" in stored.columns and "date" in fetched.columns:
            old, new = stored[["date", "currency"]].copy(), fetched[["date", "currency"]].copy()
            old["date"], new["date"] = dates(old), dates(new)
            shared = new.dropna(subset=["date"]).merge(old.dropna(subset=["date"]), on="date", how="inner",
                                                       suffixes=("_fetched", "_stored"))
            shared = shared.dropna(subset=["currency_fetched", "currency_stored"])
            if shared["currency_fetched"].astype(str).str.strip().ne(shared["currency_stored"].astype(str).str.strip()).any():
                return "currency mismatch"
    if "date" not in stored.columns or "date" not in fetched.columns:
        return "no overlap"
    if not set(dates(stored).dropna()) & set(dates(fetched).dropna()):
        return "no overlap"
    if "adjusted_close" not in stored.columns or "adjusted_close" not in fetched.columns:
        return "adjusted mismatch"
    old, new = stored[["date", "adjusted_close"]].copy(), fetched[["date", "adjusted_close"]].copy()
    old["date"], new["date"] = dates(old), dates(new)
    shared = new.merge(old, on="date", how="inner", suffixes=("_fetched", "_stored"))
    if shared.empty:
        return "adjusted mismatch"
    ratio = pd.to_numeric(shared["adjusted_close_fetched"], errors="coerce") / pd.to_numeric(shared["adjusted_close_stored"], errors="coerce")
    return None if bool(((ratio - 1).abs() <= data_service.ADJ_CLOSE_RTOL).fillna(False).all()) else "adjusted mismatch"


def test_vectorised_full_reasons_equal_the_per_instrument_checks():
    d = [date(2026, 11, 24) + timedelta(days=offset) for offset in range(4)]

    def rows(etf_id, dates, adjusted, currency):
        return pd.DataFrame({"etf_id": etf_id, "date": dates, "adjusted_close": adjusted, "currency": currency})

    window = pd.concat([rows(i, d, [10.0, 11.0, 12.0, 13.0], "EUR") for i in
                        ("SAME", "ADJ", "ADJ_NAN", "ADJ_ZERO", "TOL", "SPACE", "NO_LABEL", "TWO_LABELS", "NEW", "GAP",
                         "DUP", "IDX", "NAN_WINDOW")]
                       + [rows("GBP", d, 10.0, "GBP"), rows("GBX", d, 10.0, "GBp")], ignore_index=True)
    window.loc[window["etf_id"].eq("NAN_WINDOW") & window["date"].eq(d[1]), "adjusted_close"] = np.nan
    stored = pd.concat([
        rows("SAME", d[:3], [10.0, 11.0, 12.0], "EUR"),
        rows("ADJ", d[:3], [10.0, 11.0, 12.12], "EUR"),
        rows("ADJ_NAN", d[:3], [10.0, np.nan, 12.0], "EUR"),
        rows("ADJ_ZERO", d[:3], [10.0, 0.0, 12.0], "EUR"),
        rows("TOL", d[:3], [10.0 * (1 + 1e-7), 11.0, 12.0], "EUR"),
        rows("SPACE", d[:3], [10.0, 11.0, 12.0], " EUR "),
        rows("NO_LABEL", d[:3], [10.0, 11.0, 12.0], None),
        rows("TWO_LABELS", [date(2026, 11, 20), date(2026, 11, 21)], [9.0, 9.5], ["USD", "EUR"]),
        rows("GAP", [date(2026, 11, 3)], [9.0], "EUR"),
        rows("DUP", [d[0], d[0]], [10.0, 10.5], "EUR"),
        rows("IDX", d[:3], [10.0, 11.0, 12.0], "EUR"),
        rows("NAN_WINDOW", d[:3], [10.0, 11.0, 12.0], "EUR"),
        rows("GBP", d[:3], 10.0, "GBp"),
        rows("GBX", d[:3], 10.0, "GBX"),
    ], ignore_index=True)
    mixed = {"IDX"}

    def oracle(stored_frame, window_frame):
        reasons = {}
        for instrument_id in sorted(set(window_frame["etf_id"].astype(str))):
            new = window_frame.loc[window_frame["etf_id"].astype(str) == instrument_id]
            old = stored_frame.loc[stored_frame["etf_id"].astype(str) == instrument_id] if "etf_id" in stored_frame else stored_frame
            reasons[instrument_id] = ("currency mismatch" if instrument_id in mixed and "currency" in new.columns
                                      else _per_instrument_full_reason(old, new))
        return reasons

    variants = [stored, stored.drop(columns="currency"), stored.drop(columns="adjusted_close"), pd.DataFrame()]
    for stored_frame in variants:
        for frame in (window, stored_frame):
            if "date" in frame.columns:
                frame["date"] = data_service._normalised_price_dates(frame)
        assert data_service._incremental_full_reasons(stored_frame, window, mixed) == oracle(stored_frame, window)
    assert oracle(stored, window) == {
        "SAME": None, "ADJ": "adjusted mismatch", "ADJ_NAN": "adjusted mismatch", "ADJ_ZERO": "adjusted mismatch",
        "TOL": None, "SPACE": None, "NO_LABEL": None, "TWO_LABELS": "currency mismatch", "NEW": "no overlap",
        "GAP": "no overlap", "DUP": "adjusted mismatch", "IDX": "currency mismatch", "NAN_WINDOW": "adjusted mismatch",
        "GBP": "currency mismatch", "GBX": "currency mismatch",
    }
