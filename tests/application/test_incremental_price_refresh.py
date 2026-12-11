from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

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
