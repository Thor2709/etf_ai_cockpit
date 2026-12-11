"""Weekly stock-fundamentals job: no crash on an older store, fewer Yahoo requests, parallel Yahoo fetch applied in
target order, one store concat, one price index in the metrics step, one SEC ticker-file download per run."""

from __future__ import annotations

from collections import Counter
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pandas as pd

from etf_cockpit.analysis import stock_universe as su
from etf_cockpit.data import stock_fundamentals as store
from etf_cockpit.data import stock_sources as src

UTC = timezone.utc
CONFIG = store.load_stock_config()
NOW = datetime(2026, 3, 2, tzinfo=UTC)
KNOWN = "2026-03-01T00:00:00+00:00"


def _row(year: int, revenue: float) -> dict:
    return {"period_end": f"{year}-12-31", "period_type": "FY", "fiscal_year": year, "currency": "EUR", "source": "yfinance",
            "source_ref": "t", "known_at": KNOWN, "revenue": revenue, "ebit": revenue / 10}


def _ok(rows: list[dict]) -> src.FetchResult:
    return src.FetchResult("yfinance", rows=rows, snapshot={"known_at": KNOWN, "quote_currency": "EUR", "financial_currency": "EUR"})


def _refresh(root, names, fetch, **kwargs) -> store.RefreshReport:
    (root / "data" / "clean").mkdir(parents=True, exist_ok=True)
    return store.refresh_stock_fundamentals(
        [store.StockTarget(name, name, name) for name in names], root=root, now=NOW, config=CONFIG,
        environ=kwargs.pop("environ", {}), yfinance_fetch=fetch, fx_fetch=lambda _base, _quote: [], **kwargs,
    )


def test_metrics_step_reads_an_older_store_without_the_line_item_columns(tmp_path) -> None:
    clean = tmp_path / "data" / "clean"
    clean.mkdir(parents=True)
    pd.DataFrame([{"instrument_id": "AAA", **_row(2025, 100.0)}]).to_parquet(clean / "stock_fundamentals.parquet")
    assert "sga_currency" not in pd.read_parquet(clean / "stock_fundamentals.parquet")  # read back as null
    assert store.produce_constituent_metrics(["AAA"], root=tmp_path, config=CONFIG) is None
    assert len(pd.read_parquet(clean / "constituent_metrics.parquet")) == 1


def test_yahoo_fetch_uses_three_requests_for_profile_statements_and_analyst_trend(monkeypatch) -> None:
    calls: list[str] = []
    summary = {"quoteSummary": {"result": [{
        "financialData": {"financialCurrency": "EUR", "maxAge": 1},
        "quoteType": {"quoteType": "EQUITY", "longName": "Alpha\xa0SE"},
        "assetProfile": {"sector": "Industrials", "industry": "Machinery", "country": "Germany"},
        "summaryDetail": {"currency": "EUR", "marketCap": 1000},
        "defaultKeyStatistics": {"sharesOutstanding": 10},
        "earningsTrend": {"trend": [{"period": "0y", "epsTrend": {"current": {"raw": 2.0}, "90daysAgo": {"raw": 1.5}},
                                     "epsRevisions": {"upLast30days": {"raw": 3}, "downLast30days": {"raw": 1}}}]},
    }]}}
    quote = {"quoteResponse": {"result": [{"symbol": "ALP.DE", "marketCap": 1100}]}}

    def series(name: str, value: float) -> dict:
        return {"meta": {"type": [name]}, "timestamp": [1735603200], name: [{"asOfDate": "2024-12-31", "reportedValue": {"raw": value}}]}

    timeseries = {"timeseries": {"result": [series("annualTotalRevenue", 500.0), series("quarterlyTotalAssets", 900.0)]}}

    def fake_json(url: str, params: dict) -> dict:
        calls.append(url)
        return summary if "quoteSummary" in url else quote if "/v7/" in url else timeseries

    monkeypatch.setattr(src, "_yahoo_json", fake_json)
    result = src.fetch_yfinance("ALP.DE", CONFIG, now=NOW)
    assert len(calls) == 3
    assert result.status == "ok"
    assert {(row["period_type"], row.get("revenue"), row.get("total_assets")) for row in result.rows} == {("FY", 500.0, None), ("Q", None, 900.0)}
    snap = result.snapshot
    assert (snap["long_name"], snap["market_cap_provider"], snap["shares_outstanding"], snap["country"]) == ("Alpha SE", 1100.0, 10.0, "Germany")
    assert (snap["eps_current"], snap["eps_90d_ago"], snap["revisions_up_30d"], snap["revisions_down_30d"]) == (2.0, 1.5, 3.0, 1.0)
    calls.clear()  # with the run's batched quote answer: the quote request is not sent, the result is the same
    batched = src.fetch_yfinance("ALP.DE", CONFIG, now=NOW, quotes={"ALP.DE": quote["quoteResponse"]["result"][0]})
    assert len(calls) == 2 and (batched.snapshot, batched.rows) == (result.snapshot, result.rows)


def test_yahoo_fetch_runs_in_parallel_and_is_applied_in_target_order(tmp_path) -> None:
    names = [f"S{index}" for index in range(8)]
    lock, running, peak = threading.Lock(), [0], [0]

    def fetch(symbol: str, _cfg: dict, now: datetime) -> src.FetchResult:
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05 * (8 - names.index(symbol)))  # the first target finishes last
        with lock:
            running[0] -= 1
        return _ok([_row(2025, 100.0 + names.index(symbol))])

    report = _refresh(tmp_path, names, fetch)
    assert 1 < peak[0] <= 4
    assert list(report.per_instrument) == names
    assert list(store.read_periods(tmp_path)["instrument_id"]) == names


def test_refresh_copies_the_stored_rows_once(tmp_path, monkeypatch) -> None:
    _refresh(tmp_path, ["OLD"], lambda *_a, **_k: _ok([_row(year, 1.0) for year in range(1980, 2030)]))
    stored = len(store.read_periods(tmp_path))
    copies: list[int] = []
    concat = store._concat
    monkeypatch.setattr(store, "_concat", lambda frames, columns: copies.append(max(map(len, frames))) or concat(frames, columns))
    _refresh(tmp_path, ["A", "B", "C"], lambda *_a, **_k: _ok([_row(2025, 5.0)]))
    assert sum(size >= stored for size in copies) == 1


def test_metrics_step_indexes_prices_once(tmp_path, monkeypatch) -> None:
    prices = tmp_path / "data" / "validated" / "prices"
    prices.mkdir(parents=True)
    pd.DataFrame({"etf_id": ["A", "B"], "date": ["2026-02-27", "2026-02-27"], "close": [10.0, 20.0],
                  "available_at": ["2026-02-28T00:00:00+00:00"] * 2}).to_parquet(prices / "prices_daily.parquet")
    seen: list[set[str]] = []
    price_frame = su._price_frame
    monkeypatch.setattr(su, "_price_frame", lambda frame, instrument: seen.append(set(frame["etf_id"])) or price_frame(frame, instrument))
    _refresh(tmp_path, ["A", "B"], lambda *_a, **_k: _ok([_row(2025, 100.0)]))
    assert seen == [{"A"}, {"B"}]


def test_the_sec_ticker_file_is_downloaded_once_per_run(tmp_path, monkeypatch) -> None:
    downloads: list[str] = []

    def http(url: str, _agent: str) -> dict:
        downloads.append(url)
        return {"0": {"ticker": "A", "cik_str": 1}, "1": {"ticker": "B", "cik_str": 2}}

    monkeypatch.setattr(src, "http_get_json", http)
    _refresh(tmp_path, ["A", "B", "C"], lambda *_a, **_k: _ok([_row(2025, 1.0)]),
             environ={"ETF_COCKPIT_SEC_EDGAR_USER_AGENT": "test agent"}, edgar_fetch=lambda *_a, **_k: src.FetchResult("sec_edgar", status="no_statements"),
             esef_fetch=lambda *_a, **_k: src.FetchResult("esef", status="unavailable"))
    assert downloads == [src.SEC_TICKERS_URL]


def test_each_fx_request_acquires_the_shared_yahoo_limiter(monkeypatch) -> None:
    events: list[str] = []

    class Limiter:
        def acquire(self) -> None:
            events.append("acquire")

    class Ticker:
        def __init__(self, symbol: str):
            self.symbol = symbol

        def history(self, period: str) -> pd.DataFrame:
            events.append(self.symbol)
            return pd.DataFrame({"Close": [1.1]}, index=pd.to_datetime(["2026-03-02"]))

    monkeypatch.setattr(src, "provider_rate_limiter", lambda name, **kw: Limiter() if (name, kw) == ("yfinance", {"max_calls_per_window": 600, "window_seconds": 60.0}) else None)
    fetch = lambda base, quote: src.fetch_fx_rates(base, quote, ticker_factory=Ticker)  # noqa: E731
    rows = store._needed_fx({"quote_currency": "USD", "financial_currency": "GBP"}, fetch, NOW, CONFIG)
    assert events == ["acquire", "USDGBP=X", "acquire", "USDEUR=X"]
    assert {(row["pair"], row["rate"]) for row in rows} == {("USDGBP", 1.1), ("USDEUR", 1.1)}  # values unchanged


def test_fx_closes_are_fetched_once_per_pair_and_a_failed_pair_is_fetched_again(tmp_path) -> None:
    currencies = {"A": ("USD", "USD"), "B": ("USD", "GBP"), "C": ("USD", "GBP"), "D": ("GBp", "GBP"), "E": ("GBP", "USD"), "F": ("GBP", "EUR")}
    snapshots = {name: {"known_at": KNOWN, "quote_currency": quote, "financial_currency": financial} for name, (quote, financial) in currencies.items()}
    rates = {"USDEUR": 0.92, "USDGBP": 0.79, "GBPEUR": 1.17, "GBPUSD": 1.27}

    def fake():
        calls: Counter = Counter()

        def fetch(base: str, quote: str) -> list[tuple[str, float]]:
            pair = base + quote
            calls[pair] += 1
            if calls[pair] == 1 and pair == "USDGBP":  # transient errors: the next stock fetches the pair again
                raise RuntimeError("transient")
            if calls[pair] == 1 and pair == "GBPEUR":
                return []
            return [("2026-02-26", rates[pair]), ("2026-02-27", rates[pair] + 0.01)]

        return fetch, calls

    fetch, calls = fake()
    (tmp_path / "data" / "clean").mkdir(parents=True)
    store.refresh_stock_fundamentals(
        [store.StockTarget(name, name, name) for name in currencies], root=tmp_path, now=NOW, config=CONFIG, environ={},
        yfinance_fetch=lambda symbol, _cfg, now: src.FetchResult("yfinance", rows=[_row(2025, 1.0)], snapshot=snapshots[symbol]), fx_fetch=fetch,
    )
    assert calls == {"USDEUR": 1, "USDGBP": 2, "GBPEUR": 2, "GBPUSD": 1}
    uncached, _ = fake()
    rows = [row for name in currencies for row in store._needed_fx(snapshots[name], uncached, NOW, CONFIG)]
    expected = store._concat([pd.DataFrame(rows, columns=store.FX_COLUMNS)], store.FX_COLUMNS).drop_duplicates(["pair", "date"], keep="first")
    assert store.read_fx(tmp_path, include_canonical=False).to_dict("records") == expected.to_dict("records")


def test_the_weekly_run_downloads_companyfacts_once_per_cik_and_stores_the_same_output(tmp_path, monkeypatch) -> None:
    from etf_cockpit.application import sec_evidence_refresh as ser
    from etf_cockpit.application.stock_service import refresh_universe_stock_fundamentals
    from etf_cockpit.data.bitemporal import BitemporalStore
    from etf_cockpit.data.earnings_surprise import DATASET_ID
    from etf_cockpit.data.sec_edgar_provider import SecEdgarProvider
    from tests.test_sec_evidence_parallel import CIKS, _documents, _setup
    from tests.test_sec_evidence_refresh import AGENT, NOW as SEC_NOW, FakeSec

    documents = _documents()
    tickers = {str(i): {"ticker": iid, "cik_str": cik} for i, (iid, cik) in enumerate(CIKS.items())}
    direct: list[str] = []
    monkeypatch.setattr(src, "http_get_json", lambda url, _agent: direct.append(url) or (tickers if url == src.SEC_TICKERS_URL else json.loads(documents[url])))
    monkeypatch.setenv("ETF_COCKPIT_SEC_EDGAR_USER_AGENT", AGENT)
    monkeypatch.setattr(ser, "find_spec", lambda _name: None)

    def weekly(root, shared: bool):  # shared=False is the head 9d22ef62 path: each step downloads on its own
        config, fake = _setup(root), FakeSec(documents)
        direct.clear()
        provider = SecEdgarProvider(AGENT, cache_dir=root / "sec_cache", transport=fake, rate_limit_seconds=0, reuse_companyfacts=shared)
        # the stock loop runs before the snapshots _setup seeds, so the SEC step reads their country, as after a yfinance fetch
        refresh_universe_stock_fundamentals(config, root=root, now=SEC_NOW - timedelta(days=30), chain=("sec_edgar",),
                                            sec_provider=provider if shared else None)
        ser.refresh_sec_evidence(config, root=root, provider=provider, now=SEC_NOW)
        with BitemporalStore(root) as ledger:
            rows = [(r.entity_id, r.stable_id, r.revision, r.value, r.valid_from, r.available_at, r.status)
                    for iid in CIKS for r in ledger.observations(DATASET_ID, entity_id=iid)]
        facts = Counter(url for url in [*direct, *fake.calls] if "companyfacts" in url)
        return store.read_periods(root), store.read_snapshots(root), rows, facts

    head, shared = weekly(tmp_path / "head", False), weekly(tmp_path / "shared", True)
    assert sum(head[3].values()) == 2 * len(CIKS)  # each step downloads every target's companyfacts
    assert shared[3] == Counter(set(head[3]))  # one request per CIK across both steps
    assert len(shared[0]) and shared[2]
    pd.testing.assert_frame_equal(head[0], shared[0])
    pd.testing.assert_frame_equal(head[1], shared[1])
    assert head[2] == shared[2]


def test_sec_companyfacts_are_fetched_ahead_in_workers_once_per_cik_and_applied_in_target_order(tmp_path, monkeypatch) -> None:
    names = ["A", "B", "C", "D", "E", "F", "G"]
    ciks = {"A": "1", "B": "2", "C": "3", "D": "3", "E": "5", "G": "7"}  # C and D: two share classes of one CIK; F has none

    def run(root):  # a fresh fake per run, like the provider's per-run companyfacts cache
        lock, running, peak, threads = threading.Lock(), [0], [0], set()
        cache: dict[str, src.FetchResult] = {}
        requests: Counter = Counter()

        def edgar(cik: str, _cfg: dict, *, user_agent: str) -> src.FetchResult:
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
                threads.add(threading.get_ident())
            if cik not in cache:  # check, request, keep
                time.sleep(0.05)
                requests[cik] += 1
                status = "error" if cik == "5" else "ok"
                cache[cik] = src.FetchResult("sec_edgar", rows=[{**_row(2024, float(cik)), "source": "sec_edgar"}], status=status,
                                             reason="companyfacts request failed" if status == "error" else "", snapshot={"source": "sec_edgar", "cik": cik})
            time.sleep(0.02 * (8 - int(cik)))  # the first target finishes last
            with lock:
                running[0] -= 1
            return cache[cik]

        def yahoo(symbol: str, _cfg: dict, now: datetime) -> src.FetchResult:
            return src.FetchResult("yfinance", rows=[_row(2025, 100.0 + names.index(symbol))],
                                   snapshot={"known_at": KNOWN, "quote_currency": "USD", "financial_currency": "USD"})

        (root / "data" / "clean").mkdir(parents=True)
        report = store.refresh_stock_fundamentals(
            [store.StockTarget(name, name, name) for name in names], root=root, now=NOW, config=CONFIG,
            environ={"ETF_COCKPIT_SEC_EDGAR_USER_AGENT": "test agent"}, yfinance_fetch=yahoo, edgar_fetch=edgar,
            cik_resolver=lambda symbol, _agent: ciks.get(symbol), fx_fetch=lambda _base, _quote: [("2026-02-27", 0.92)],
            esef_fetch=lambda *_a, **_k: src.FetchResult("esef", status="unavailable"))
        stores = {path.name: pd.read_parquet(path) for path in sorted((root / "data" / "clean").glob("*.parquet"))}
        return report, stores, peak[0], threads, requests

    report, stores, peak, threads, requests = run(tmp_path / "pool")
    assert peak > 1 and threading.get_ident() not in threads
    monkeypatch.setattr(store, "_SEC_WORKERS", 1)
    serial_report, serial_stores, serial_peak, _, _ = run(tmp_path / "serial")
    assert serial_peak == 1
    assert requests == {cik: 1 for cik in ciks.values()}
    assert list(report.per_instrument) == names and report.per_instrument == serial_report.per_instrument
    assert report.per_instrument["E"] == "sec_edgar: companyfacts request failed"
    assert report.per_instrument["F"] == "SEC EDGAR skipped: no CIK resolved"
    assert (report.rows_added, report.failures) == (serial_report.rows_added, serial_report.failures)
    assert {"stock_fundamentals.parquet", "stock_snapshots.parquet", "stock_fx.parquet", "constituent_metrics.parquet"} <= set(stores) and list(stores) == list(serial_stores)
    for name, frame in stores.items():  # every store the refresh writes, complete and in row order
        pd.testing.assert_frame_equal(frame, serial_stores[name])
    periods = store.read_periods(tmp_path / "pool")
    assert list(zip(periods["instrument_id"], periods["source"], periods["revenue"])) == [
        row for name in names for row in ([(name, "sec_edgar", float(ciks[name]))] if name in ciks else []) + [(name, "yfinance", 100.0 + names.index(name))]]


# --- W5: one batched v7 quote per 500 stocks; W3: the statement request only when a new period can exist -------------


def _summary(symbol: str) -> dict:
    return {"quoteSummary": {"result": [{
        "financialData": {"financialCurrency": "EUR"}, "quoteType": {"quoteType": "EQUITY", "longName": f"{symbol} SE"},
        "assetProfile": {"sector": "Industrials", "industry": "Machinery", "country": "Germany"},
        "summaryDetail": {"currency": "EUR", "marketCap": 1000}, "defaultKeyStatistics": {"sharesOutstanding": 10},
    }]}}


def _fake_yahoo(monkeypatch, records: dict[str, dict], *, failing_batch: int | None = None) -> Counter:
    """Recorded Yahoo answers: ``records`` is the v7 record per symbol (a symbol without one has no record)."""

    import copy
    from types import SimpleNamespace

    from etf_cockpit.data import yfinance_provider as yp

    calls: Counter = Counter()
    series = {"timeseries": {"result": [{"meta": {"type": ["annualTotalRevenue"]}, "timestamp": [1735603200],
                                          "annualTotalRevenue": [{"asOfDate": "2024-12-31", "reportedValue": {"raw": 500.0}}]}]}}

    class BatchData:
        def __init__(self, session=None) -> None:
            pass

        def get_raw_json(self, url, params, timeout=30):
            calls["batch quote"] += 1
            if calls["batch quote"] == failing_batch:
                raise OSError("offline")
            symbols = params["symbols"].split(",")
            return {"quoteResponse": {"result": [copy.deepcopy(records[s]) for s in symbols if s in records], "error": None}}

    def per_stock(url: str, params: dict) -> dict:
        if "quoteSummary" in url:
            calls["quoteSummary"] += 1
            return _summary(params["symbol"])
        if "/v7/" in url:
            calls["per-stock quote"] += 1
            symbol = params["symbols"]
            return {"quoteResponse": {"result": [copy.deepcopy(records[symbol])] if symbol in records else [], "error": None}}
        calls["statements"] += 1
        return copy.deepcopy(series)

    monkeypatch.setattr(yp, "_import_yfinance", lambda: SimpleNamespace(data=SimpleNamespace(YfData=BatchData)))
    monkeypatch.setattr(yp, "_new_session", lambda: None)
    monkeypatch.setattr(src, "_yahoo_json", per_stock)
    return calls


def _yahoo_run(root, names, *, now=NOW, config=None, fetch=src.fetch_yfinance) -> store.RefreshReport:
    (root / "data" / "clean").mkdir(parents=True, exist_ok=True)
    return store.refresh_stock_fundamentals(
        [store.StockTarget(name, name, name) for name in names], root=root, now=now,
        config={**(config or CONFIG), "sources": {**(config or CONFIG)["sources"], "chain": ["yfinance"]}},
        environ={}, yfinance_fetch=fetch, fx_fetch=lambda _base, _quote: [],
    )


def _records(names) -> dict[str, dict]:
    return {name: {"symbol": name, "marketCap": 1100 + index, "sharesOutstanding": 11, "currency": "EUR", "longName": f"{name} AG",
                   "regularMarketPrice": 1.0} for index, name in enumerate(names)}


def test_a_run_of_n_stocks_sends_one_quote_request_per_500_and_none_per_stock(tmp_path, monkeypatch) -> None:
    names = [f"S{index:04d}" for index in range(1001)]
    calls = _fake_yahoo(monkeypatch, _records(names))
    _yahoo_run(tmp_path, names)
    assert calls["batch quote"] == 3 and calls["per-stock quote"] == 0
    assert calls["quoteSummary"] == 1001 and calls["statements"] == 1001  # nothing stored yet: every statement request is due


def test_batched_quotes_store_the_snapshot_rows_of_the_per_stock_quote(tmp_path, monkeypatch) -> None:
    names = [f"S{index:04d}" for index in range(502)]
    records = _records(names)
    del records["S0007"]  # Yahoo has no record for this symbol: as a per-stock answer without one
    records["S0003"]["symbol"] = "s0003"  # matched without regard to case, as the daily sweep matches
    old = _fake_yahoo(monkeypatch, records)
    _yahoo_run(tmp_path / "old", names, fetch=lambda symbol, cfg, now: src.fetch_yfinance(symbol, cfg, now=now))
    new = _fake_yahoo(monkeypatch, records, failing_batch=2)  # the second batch fails: its 2 stocks send their own request
    _yahoo_run(tmp_path / "new", names)
    assert (old["per-stock quote"], new["batch quote"], new["per-stock quote"]) == (502, 2, 2)
    pd.testing.assert_frame_equal(store.read_snapshots(tmp_path / "new"), store.read_snapshots(tmp_path / "old"))
    pd.testing.assert_frame_equal(store.read_fundamentals(tmp_path / "new"), store.read_fundamentals(tmp_path / "old"))


def _quarters(*ends: str) -> pd.DataFrame:
    return pd.DataFrame([{"period_end": end, "period_type": "Q", "source": "yfinance"} for end in ends])


def _weeks(start: str, count: int) -> list:
    return [(pd.Timestamp(start) + pd.Timedelta(weeks=week)).date() for week in range(count)]


def test_statements_are_due_once_per_rotation_until_a_new_quarter_can_exist() -> None:
    stored = _quarters("2026-03-31", "2026-06-30", "2026-09-30")  # due from 2026-09-30 + 3 months + 7 days = 2027-01-07
    for name in ("A", "B", "C", "D"):
        assert sum(store.statements_due(name, stored, day) for day in _weeks("2026-10-05", 13)) == 1  # its rotation week only
        assert store.statements_due(name, stored, pd.Timestamp("2027-01-07").date())
        assert store.statements_due(name, stored, pd.Timestamp("2027-01-14").date())


def test_a_half_year_reporter_waits_six_months_and_a_quarterly_one_three() -> None:
    weeks = _weeks("2026-10-07", 13)  # all after 2026-06-30 + 3 months + 7 days, all before + 6 months + 7 days
    assert sum(store.statements_due("H", _quarters("2025-12-31", "2026-06-30"), day) for day in weeks) == 1
    assert all(store.statements_due("H", _quarters("2026-03-31", "2026-06-30"), day) for day in weeks)
    assert store.statements_due("H", _quarters("2025-12-31", "2026-06-30"), pd.Timestamp("2027-01-07").date())


def test_every_stock_is_due_at_least_once_in_any_13_consecutive_weeks() -> None:
    stored = _quarters("2027-06-30")  # no new period can exist in these weeks: only the rotation makes a stock due
    weeks = _weeks("2026-11-02", 30)  # across a year end
    for name in [f"ID{index}" for index in range(300)]:
        due = [store.statements_due(name, stored, day) for day in weeks]
        assert all(any(due[start:start + 13]) for start in range(len(weeks) - 12)), name


def test_a_stock_without_stored_yahoo_statements_is_always_due() -> None:
    sec_only = pd.DataFrame([{"period_end": "2026-09-30", "period_type": "Q", "source": "sec_edgar"}])
    for frame in (sec_only, sec_only.iloc[0:0]):
        assert all(store.statements_due("X", frame, day) for day in _weeks("2026-10-05", 13))


def test_a_skipped_statement_request_keeps_status_ok_and_changes_no_rows(tmp_path, monkeypatch) -> None:
    names = [f"S{index:04d}" for index in range(30)]
    calls = _fake_yahoo(monkeypatch, _records(names))
    first = datetime(2025, 1, 6, tzinfo=UTC)  # after the stored FY 2024 a new period can exist from 2025-04-07 on
    _yahoo_run(tmp_path, names, now=first)
    stored = store.read_fundamentals(tmp_path)
    calls.clear()
    later = first + timedelta(weeks=1)
    switch_on = {**CONFIG, "sources": {**CONFIG["sources"], "yfinance_statements_only_when_due": True}}
    report = _yahoo_run(tmp_path, names, now=later, config=switch_on)
    rotated = [name for name in names if store.statements_due(name, stored[stored["instrument_id"] == name], later.date())]
    assert calls["statements"] == len(rotated) < len(names) and calls["quoteSummary"] == len(names)
    assert report.rows_added == 0 and set(report.per_instrument.values()) == {"ok"}
    snapshots = store.read_snapshots(tmp_path)
    newest = snapshots[pd.to_datetime(snapshots["known_at"], utc=True) == pd.Timestamp(later)]
    assert len(newest) == len(names) and set(newest["status"]) == {"ok"} and set(newest["reason"].fillna("")) == {""}
    pd.testing.assert_frame_equal(store.read_fundamentals(tmp_path), stored)
    calls.clear()
    _yahoo_run(tmp_path, names, now=later, config={**CONFIG, "sources": {**CONFIG["sources"], "yfinance_statements_only_when_due": False}})
    assert calls["statements"] == len(names)  # the switch for the comparison run: every stock, every week


def test_with_the_rule_off_every_statement_request_is_sent_and_the_rule_is_counted_beside_it(tmp_path, monkeypatch) -> None:
    names = [f"S{index:04d}" for index in range(30)]
    calls = _fake_yahoo(monkeypatch, _records(names))
    first = datetime(2025, 1, 6, tzinfo=UTC)
    _yahoo_run(tmp_path, names, now=first)
    stored = store.read_fundamentals(tmp_path)
    later = first + timedelta(weeks=1)
    would_skip = [name for name in names if not store.statements_due(name, stored[stored["instrument_id"] == name], later.date())]
    delayed = would_skip[0]
    recorded = src._yahoo_json

    def restated(url: str, params: dict) -> dict:
        answer = recorded(url, params)
        if "timeseries" in url and url.endswith("/" + delayed):  # a restated FY 2024 that the rule would have delayed
            answer["timeseries"]["result"][0]["annualTotalRevenue"][0]["reportedValue"]["raw"] = 510.0
        return answer

    monkeypatch.setattr(src, "_yahoo_json", restated)
    calls.clear()
    report = _yahoo_run(tmp_path, names, now=later)  # the shipped config: the rule is off
    assert not CONFIG["sources"]["yfinance_statements_only_when_due"]
    assert calls["statements"] == len(names) and 0 < len(would_skip) < len(names)
    assert report.statements_rule == (f"Yahoo statements rule off (shadow): {len(would_skip)} of {len(names)} stocks not due; "
                                      f"1 of them stored new or changed statement rows: {delayed}")
