from __future__ import annotations

from collections import Counter
from dataclasses import asdict, replace
from datetime import date, datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_cockpit.application import universe_fetch as fetch
from etf_cockpit.core import atomic_io
from etf_cockpit.core.config import DataProvidersConfig, ProviderSection
from etf_cockpit.data import duckdb_store, import_pipeline
from etf_cockpit.data.fx_data import validate_fx_rates
from etf_cockpit.data.providers import ProviderResult
from etf_cockpit.data.universe_store import UniverseRecord, load_universe, universe_payload_revision
from tests.application.test_incremental_price_refresh import _fx_frame


class FakeProvider:
    """Picklable offline provider, including real process evidence and action rows."""

    def __init__(self, root, limiter):
        self.root = root
        self.limiter = limiter

    def fetch(self, item, start, end):
        self.limiter.acquire("fake.provider.test")
        calls = self.root / "calls"
        calls.mkdir(exist_ok=True)
        (calls / item.key).write_text(item.identifier)
        behavior_path = self.root / "behavior.json"
        behavior = json.loads(behavior_path.read_text()) if behavior_path.exists() else {}
        mode = behavior.get(item.identifier)
        if mode == "missing":
            raise ValueError("not listed by fake provider")
        dates = pd.bdate_range(start, end)
        known = pd.Timestamp("2024-02-01T12:00:00Z")
        if item.kind == "fx":
            frame = pd.DataFrame({"as_of_date": dates, "pair": item.identifier, "rate": 0.92,
                                  "source": "fake", "provider_symbol": item.symbol,
                                  "fetched_at": known, "ingested_at": known,
                                  "available_at": known, "availability_basis": "live_ingestion"})
        else:
            frame = pd.DataFrame({"date": dates, "etf_id": item.identifier, "open": 10.0, "high": 12.0,
                                  "low": 9.0, "close": 11.0, "adjusted_close": 10.5, "volume": 100,
                                  "currency": item.currency, "is_adjusted": mode != "unadjusted",
                                  "source": "fake", "provider_symbol": item.symbol, "dividends": 0.0,
                                  "stock_splits": 0.0, "fetched_at": known, "ingested_at": known, "available_at": known})
            if len(frame) > 1:
                frame.loc[1, "dividends"] = 0.5
                frame.loc[1, "stock_splits"] = 2.0
        if mode == "gap":
            frame = frame.drop(frame.index[1])
        return frame


class NoFetch:
    def __init__(self, root, limiter):
        raise AssertionError("covered instruments must not construct a provider")


def test_staging_validates_both_native_taiwan_fx_legs_at_their_own_known_times():
    start = date(2024, 1, 3)
    item = fetch.FetchItem("fx", "TWD/EUR", "TWDEUR=X", "EUR")
    rates = pd.DataFrame([
        {"as_of_date": start, "pair": "USD/TWD", "rate": 32.0, "source": "cbc",
         "ingested_at": "2024-01-04T11:00:00Z", "available_at": "2024-01-04T11:00:00Z",
         "availability_basis": "live_ingestion", "fetched_at": "2024-01-04T11:00:00Z"},
        {"as_of_date": start, "pair": "EUR/USD", "rate": 1.1, "source": "ecb",
         "ingested_at": "2024-01-03T17:00:00Z", "available_at": "2024-01-03T15:00:00Z",
         "availability_basis": "ecb_publication", "fetched_at": "2024-01-03T17:00:00Z"},
    ])
    validated = fetch._validate_frame(rates, item, start, start)
    assert set(validated["pair"]) == {"EUR/USD", "USD/TWD"}
    assert fetch._covered(fetch._stored_item(fetch._coverage_groups({"fx": validated}), item), item, start, start)
    with pytest.raises(ValueError, match="wrong FX pair"):
        fetch._validate_frame(rates.iloc[:1], item, start, start)

    # A promoted store can use a different route on the next session.
    next_day = date(2024, 1, 4)
    direct = _fx_frame(item.identifier, [(next_day, 0.03, datetime(2024, 1, 5, tzinfo=timezone.utc))])
    canonical = pd.concat([validated, direct], ignore_index=True)
    groups = fetch._coverage_groups({"fx": canonical})
    assert fetch._covered(fetch._stored_item(groups, item), item, start, next_day)


class _Response:
    def __init__(self, status, payload=None, text=None, url=""):
        self.status_code, self.url, self.headers = status, url, {}
        self.text = text if text is not None else json.dumps(payload)
        self.content = self.text.encode()

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        pass


class FakeYahoo:
    """Offline Yahoo under the real yfinance code (patched over curl_cffi's Session.request); counts every request.

    ``live``: Yahoo symbol -> (currency, time zone, quote type); any other symbol is unknown to Yahoo (half without a
    quote record, half with a shell record without a price) and its chart calls answer 404. ``refuse(kind, count)``
    True answers HTTP 429. A quote call that asks for a symbol in ``fail_quotes`` answers HTTP 401 (no crumb). The
    chart has no bar on a day in ``holidays``."""

    def __init__(self, live, refuse=lambda kind, count: False):
        self.live, self.refuse, self.sent, self.fail_quotes, self.holidays = live, refuse, [], set(), set()

    @staticmethod
    def kind(url, params):
        if "/v7/finance/quote" in url:
            return "quote"
        if "/v8/finance/chart/" in url:
            return "history" if "period1" in params else f"chart range={params.get('range')}"
        if "getcrumb" in url:
            return "crumb"
        return "quoteSummary" if "quoteSummary" in url else url.split("/")[2]

    def __call__(self, _session, method, url, *args, **kwargs):
        params = dict(kwargs.get("params") or {})
        kind = self.kind(url, params)
        symbol = url.split("/v8/finance/chart/")[-1] if "/v8/finance/chart/" in url else url.rsplit("/", 1)[-1]
        self.sent.append((kind, symbol if kind != "quote" else params.get("symbols", "")))
        if self.refuse(kind, sum(sent[0] == kind for sent in self.sent)):
            return _Response(429, text="Too Many Requests", url=url)
        if kind == "quote":
            asked = str(params["symbols"]).split(",")
            if self.fail_quotes & set(asked):
                return _Response(401, {"finance": {"result": None, "error": {"code": "Unauthorized"}}}, url=url)
            records = [{"symbol": s, "regularMarketPrice": 10.0, "currency": self.live[s][0], "exchangeTimezoneName": self.live[s][1],
                        "quoteType": self.live[s][2]} if s in self.live else {"symbol": s, "quoteType": "NONE"}
                       for i, s in enumerate(asked) if s in self.live or i % 2]
            return _Response(200, {"quoteResponse": {"result": records, "error": None}}, url=url)
        if kind == "crumb":
            return _Response(200, text="fake-crumb", url=url)
        if not kind.startswith(("history", "chart")):
            return _Response(404 if kind == "quoteSummary" else 200, text="{}" if kind == "quoteSummary" else "", url=url)
        if symbol not in self.live:
            return _Response(404, {"chart": {"result": None, "error": {"code": "Not Found", "description": "delisted"}}}, url=url)
        return _Response(200, self.chart(symbol, params), url=url)

    def chart(self, symbol, params):
        currency, tz, quote_type = self.live[symbol]
        if "period1" in params:
            first, after = (pd.Timestamp(int(params[key]), unit="s", tz="UTC").tz_convert(tz).tz_localize(None).normalize()
                            for key in ("period1", "period2"))
            days = pd.bdate_range(first, after - pd.Timedelta(days=1))
            days = days[~days.isin(list(self.holidays))]
        else:
            days = pd.bdate_range(end="2026-12-10", periods=1)
        stamps = [int((day.tz_localize(tz) + pd.Timedelta(hours=9)).timestamp()) for day in days]
        base = 10.0 + sum(map(ord, symbol)) % 50 * (100 if currency == "GBp" else 1)
        bars = {"open": [base] * len(days), "high": [base + 1] * len(days), "low": [base - 1] * len(days),
                "close": [base + 0.5] * len(days), "volume": [1000 + i for i in range(len(days))]}
        events = {"dividends": {str(stamps[1]): {"amount": base / 100, "date": stamps[1]}}} if len(stamps) > 2 else {}
        if len(stamps) > 3 and quote_type == "EQUITY":
            events["splits"] = {str(stamps[2]): {"date": stamps[2], "numerator": 2, "denominator": 1, "splitRatio": "2:1"}}
        meta = {"currency": currency, "symbol": symbol, "exchangeName": "FAKE", "fullExchangeName": "FAKE", "instrumentType": quote_type,
                "firstTradeDate": 946684800, "regularMarketTime": stamps[-1], "hasPrePostMarketData": False, "gmtoffset": 0,
                "timezone": "UTC", "exchangeTimezoneName": tz, "regularMarketPrice": base + 0.5, "priceHint": 2,
                "dataGranularity": "1d", "range": "", "validRanges": ["1d", "5d"]}
        return {"chart": {"result": [{"meta": meta, "timestamp": stamps, "events": events,
                                      "indicators": {"quote": [bars], "adjclose": [{"adjclose": [c * 0.98 for c in bars["close"]]}]}}],
                          "error": None}}


def _root(path):
    config = path / "configs"
    config.mkdir(parents=True)
    records = [UniverseRecord("A", "A", isin_status="needs_verification", ticker="A", currency="USD"),
               UniverseRecord("B", "B", isin_status="needs_verification", ticker="B"),
               UniverseRecord("DISABLED", "Disabled", isin_status="needs_verification", ticker="DISABLED", enabled=False)]
    payload = {"schema_version": 2, "records": [asdict(row) for row in records], "allow_cross_tier_duplicates": False}
    payload["revision"] = universe_payload_revision(payload)
    (config / "universe_store.json").write_text(json.dumps(payload))
    # Test fixture only; production never edits configuration.
    (config / "paper_bots_v1.yaml").write_text("benchmark:\n  instrument_id: BENCH\n  yahoo_symbol: BENCH.DE\n  currency: EUR\n")
    return path


def _options(root, **kwargs):
    return fetch.FetchOptions(root, date(2024, 1, 2), date(2024, 1, 5), root / "staging",
                              warmup_days=0, fill_days=0, workers=1, rate_per_host=1000.0, **kwargs)


def test_promote_staging_rejects_a_conflict_in_the_final_fx_merge(tmp_path):
    root = _root(tmp_path / "root")
    options = _options(root)
    item = fetch.FetchItem("fx", "GBP/EUR", "GBPEUR=X", "EUR")
    _, revision = fetch._items(root)
    day = options.start
    stored = fetch._stamp(pd.DataFrame([
        {"as_of_date": day, "pair": "EUR/USD", "rate": 1.1, "source": "ecb"},
        {"as_of_date": day, "pair": "USD/GBP", "rate": 0.8, "source": "manual"},
    ]), item)
    incoming = fetch._stamp(pd.DataFrame([
        {"as_of_date": day, "pair": item.identifier, "rate": 1.5, "source": "yfinance"},
    ]), item)
    path = root / "data/clean/fx.parquet"
    path.parent.mkdir(parents=True)
    stored.to_parquet(path, index=False)
    options.staging.mkdir()
    incoming.to_parquet(options.staging / f"{item.key}.parquet", index=False)
    before = _store_bytes(root)

    with pytest.raises(ValueError, match="triangular/cycle quotes are inconsistent"):
        fetch.promote_staging(options, [{"kind": "fx", "identifier": item.identifier, "status": "staged"}], [item], revision)

    assert _store_bytes(root) == before


def _prices(root):
    frame = duckdb_store.load_prices(root / "data/validated/prices/prices_daily.parquet")
    return frame.assign(date=pd.to_datetime(frame["date"]))


def _store_bytes(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in (root / "data").rglob("*")
            if path.is_file() and path.suffix in {".parquet", ".json"}}


def _commit(root, frame, replace_ids=None):
    """A commit of another writer to the price store of ``root``."""

    import_pipeline.commit_price_import(
        ProviderResult("fixture", "prices", "ok", "fixture", frame),
        clean_path=root / "data/clean/prices.parquet", compatibility_path=root / "data/validated/prices/prices_daily.parquet",
        raw_dir=root / "data/raw/prices", snapshots_dir=root / "data/snapshots/prices", replace_ids=replace_ids,
    )


def test_promotion_upserts_into_the_month_store_and_reads_no_other_month(tmp_path, monkeypatch):
    import pyarrow.parquet as pq

    root = _root(tmp_path / "root")
    store = root / "data/validated/prices/prices_daily.parquet"
    known = pd.Timestamp("2023-06-01T12:00:00Z")
    _commit(root, pd.DataFrame({
        "date": pd.to_datetime(["2023-06-01", "2023-06-02", "2023-12-29"]), "etf_id": ["OTHER", "OTHER", "A"],
        "open": 10.0, "high": 12.0, "low": 9.0, "close": 11.0, "adjusted_close": 10.5, "volume": 100,
        "currency": ["EUR", "EUR", "USD"], "is_adjusted": True, "source": "fake", "dividends": 0.0, "stock_splits": 0.0,
        "fetched_at": known, "available_at": known,
    }))
    other = duckdb_store.load_prices(store, etf_ids=["OTHER"])
    months = json.loads(duckdb_store.read_price_manifest(store))["months"]
    untouched = (duckdb_store.price_manifest_path(store).parent / months["2023-06"]["file"]).resolve()
    reads = []
    real_read_table = pq.read_table

    def spy(source, *args, **kwargs):
        if kwargs.get("columns") is None and kwargs.get("filters") is None:  # every row and column
            reads.append(Path(str(getattr(source, "name", source))).resolve())  # pandas passes an open file
        return real_read_table(source, *args, **kwargs)

    monkeypatch.setattr(pq, "read_table", spy)

    report = fetch.fetch_full_universe(_options(root, promote=True), provider_factory=FakeProvider)

    monkeypatch.undo()
    assert report["promotion"] == "committed"
    after = duckdb_store.load_prices(store)
    assert set(after["etf_id"]) == {"A", "B", "BENCH", "OTHER"}
    assert len(after.loc[after["etf_id"].eq("B")]) == 4  # the promoted window, 2024-01-02..05
    assert date(2023, 12, 29) in set(after.loc[after["etf_id"].eq("A"), "date"])  # an upsert: A's earlier bar stays
    pd.testing.assert_frame_equal(after.loc[after["etf_id"].eq("OTHER"), other.columns].reset_index(drop=True), other)
    assert after.loc[after["etf_id"].eq("B"), "actions_evidenced"].all()  # the staged action evidence is kept (C1)
    assert untouched not in reads  # no whole-store read: a month the promotion does not touch is never read whole
    assert not {store.resolve(), (root / "data/clean/prices.parquet").resolve()} & set(reads)


def test_parallel_two_processes_equals_serial_canonical_rows(tmp_path):
    serial, parallel = _root(tmp_path / "serial"), _root(tmp_path / "parallel")
    one = fetch.fetch_full_universe(_options(serial, promote=True), provider_factory=FakeProvider)
    two = fetch.fetch_full_universe(replace(_options(parallel, promote=True), workers=2), provider_factory=FakeProvider)
    assert one["missing"] == two["missing"] == 0
    assert one["promotion"] == two["promotion"] == "committed"
    assert len({row["pid"] for row in two["rows"]}) == 2
    # Each promotion stamps its own retrieval time (C1); every other canonical value is equal.
    retrieval = ["ingested_at", "known_at"]
    pd.testing.assert_frame_equal(_prices(serial).drop(columns=retrieval), _prices(parallel).drop(columns=retrieval))
    pd.testing.assert_frame_equal(pd.read_parquet(serial / "data/clean/fx.parquet"), pd.read_parquet(parallel / "data/clean/fx.parquet"))
    assert set(_prices(parallel)["etf_id"]) == {"A", "B", "BENCH"}
    assert _prices(parallel)["dividends"].sum() > 0
    assert _prices(parallel)["stock_splits"].sum() > 0
    assert {"source", "fetched_at", "ingested_at", "available_at"} <= set(_prices(parallel))


def test_missing_and_unadjusted_instruments_reported_without_filling(tmp_path, monkeypatch):
    root = _root(tmp_path / "root")
    (root / "behavior.json").write_text(json.dumps({"A": "missing", "B": "unadjusted", "BENCH": "gap"}))
    report = fetch.fetch_full_universe(_options(root, promote=True), provider_factory=FakeProvider)
    missing = {row["identifier"]: row["reason"] for row in report["rows"] if row["status"] == "missing"}
    assert missing == {"A": "not listed by fake provider", "B": "unadjusted-only or unverifiable adjustment basis"}
    prices = _prices(root)
    assert set(prices["etf_id"]) == {"BENCH"}
    assert len(prices) == 3
    assert pd.Timestamp("2024-01-03") not in prices["date"].tolist()
    assert (prices[["open", "close", "adjusted_close"]] > 0).all().all()
    assert json.loads((root / "staging/report.json").read_text())["missing"] == 2

    # Exercise the real adapter chain with offline responses, including distinct
    # corporate-action column names and the configured fallback declaration order.
    from etf_cockpit.data.stooq_provider import StooqProvider
    from etf_cockpit.data.tiingo_provider import TiingoProvider
    from etf_cockpit.data.yfinance_provider import YFinanceProvider

    settings = DataProvidersConfig(providers={
        "prices": ProviderSection(active_provider="yfinance"),
        "stooq": ProviderSection(active_provider="stooq"),
        "tiingo": ProviderSection(active_provider="tiingo"),
        "twelvedata": ProviderSection(active_provider="none"),
    })
    monkeypatch.setattr(fetch, "load_config", lambda _: SimpleNamespace(data_providers=settings))
    monkeypatch.setattr(fetch, "_yahoo_session", lambda _: SimpleNamespace(close=lambda: None))
    item = fetch.FetchItem("prices", "C", "C.DE", "EUR")
    limiter = fetch.SharedHostLimiter(root / "offline-limiter", 1000)
    good = FakeProvider(root, limiter).fetch(item, options_start := date(2024, 1, 2), options_end := date(2024, 1, 5))
    raw = good.assign(is_adjusted=False)
    alternate = good.rename(columns={"dividends": "dividend", "stock_splits": "split_factor"})
    alternate["split_factor"] = alternate["split_factor"].replace(0, 1)
    seen = []

    def reply(name, frame):
        seen.append(name)
        return frame.copy()

    monkeypatch.setattr(YFinanceProvider, "_download_one", lambda *_args, **_kwargs: reply("yfinance", raw))
    monkeypatch.setattr(StooqProvider, "fetch_daily_prices", lambda *_args: reply("stooq", raw))
    monkeypatch.setattr(TiingoProvider, "fetch_daily_prices", lambda *_args: reply("tiingo", alternate))
    chain = fetch.ProviderChain(root, limiter)
    result = chain.fetch(item, options_start, options_end)
    chain.close()
    assert seen == ["yfinance", "stooq", "tiingo"]
    assert result["is_adjusted"].all() and result["split_factor"].min() == 1

    (root / "configs/paper_bots_v1.yaml").write_text("benchmark:\n  instrument_id: UNKNOWN\n  yahoo_symbol: UNKNOWN\n")
    unknown = fetch.fetch_full_universe(_options(root), provider_factory=FakeProvider)
    assert next(row for row in unknown["rows"] if row["identifier"] == "UNKNOWN")["reason"] == "canonical quote currency is missing"


def test_429_retry_after_honoured_with_shared_host_cooldown_and_fake_clock(tmp_path):
    class Clock:
        value = 0.0
        sleeps = []

        def now(self):
            return self.value

        def sleep(self, seconds):
            self.sleeps.append(seconds)
            self.value += seconds

    class Response:
        def __init__(self, status, retry="0"):
            self.status_code = status
            self.headers = {"Retry-After": retry}

        def close(self):
            pass

    clock = Clock()
    limiter = fetch.SharedHostLimiter(tmp_path, 1.0, clock=clock.now, sleep=clock.sleep, wall_clock=clock.now)
    responses = iter([Response(429, "7"), Response(429, "Thu, 01 Jan 1970 00:00:12 GMT"), Response(200)])
    times = []

    def send():
        times.append(clock.now())
        return next(responses)

    assert limiter.request(send, "https://example.test/prices").status_code == 200
    assert times == [0, 7, 12]
    other = fetch.SharedHostLimiter(tmp_path, 1.0, clock=clock.now, sleep=clock.sleep)
    other.acquire("example.test")
    assert clock.now() == 13
    other.acquire("different.test")
    assert clock.now() == 13


def test_promote_is_only_writer_and_failure_mid_promotion_is_atomic(tmp_path, monkeypatch):
    from scripts import fetch_full_universe as cli

    root = _root(tmp_path / "root")
    options = _options(root)
    monkeypatch.setattr(cli, "fetch_full_universe", lambda options: fetch.fetch_full_universe(options, provider_factory=FakeProvider))
    assert cli.main(["--root", str(root), "--start", "2024-01-02", "--end", "2024-01-05", "--warmup-days", "0", "--fill-days", "0",
                     "--workers", "1", "--rate-per-host", "1000", "--staging", str(options.staging)]) == 0
    report = json.loads((options.staging / "report.json").read_text())
    assert report["promotion"] == "not_requested"
    assert not (root / "data").exists()
    fetch.fetch_full_universe(replace(options, promote=True, resume=True), provider_factory=NoFetch)
    _commit(root, _prices(root).iloc[0:0], replace_ids={"B"})  # the next promotion changes a part: it reaches its commit point
    before = _store_bytes(root)
    real_replace = atomic_io.os.replace
    replaced = []
    manifest = duckdb_store.price_manifest_path(root / "data/validated/prices/prices_daily.parquet")

    def fail_mid_publish(source, destination):
        destination = Path(destination)
        if destination == manifest:  # the commit point of the price promotion
            replaced.append(destination)
            raise OSError("injected mid-promotion failure")
        return real_replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(atomic_io.os, "replace", fail_mid_publish)
        with pytest.raises(OSError, match="injected mid-promotion"):
            fetch.fetch_full_universe(replace(options, promote=True, resume=True), provider_factory=NoFetch)
    assert replaced
    after = _store_bytes(root)
    # Every stored file keeps its bytes (prices, previous manifest, FX); only the raw copy and unreferenced parts
    # that the price commit writes before its commit point are new.
    assert {name: after.get(name) for name in before} == before
    assert json.loads((root / "staging/report.json").read_text())["promotion"] == "failed"


def test_promotion_writes_the_fx_group_with_its_precondition_before_the_price_commit(tmp_path, monkeypatch):
    root = _root(tmp_path / "root")
    order = []
    real_group, real_commit = fetch.atomic_write_group, fetch.commit_price_import
    monkeypatch.setattr(fetch, "atomic_write_group", lambda requests, **kwargs: order.append(
        ("fx", "precondition" in kwargs)) or real_group(requests, **kwargs))
    monkeypatch.setattr(fetch, "commit_price_import", lambda *args, **kwargs: order.append(
        ("prices", None)) or real_commit(*args, **kwargs))

    report = fetch.fetch_full_universe(_options(root, promote=True), provider_factory=FakeProvider)

    assert report["promotion"] == "committed"
    assert order == [("fx", True), ("prices", None)]


@pytest.mark.parametrize("fallback_first", [False, True])
def test_promotion_taiwan_switch_keeps_the_first_available_route(tmp_path, fallback_first):
    root = _root(tmp_path)
    options = _options(root)
    options.staging.mkdir()
    path = root / "data/clean/fx.parquet"
    path.parent.mkdir(parents=True)
    item = fetch.FetchItem("fx", "TWD/EUR", "TWDEUR=X", "EUR")
    day = date(2024, 1, 3)
    cbc_at = datetime(2024, 1, 4, 12, tzinfo=timezone.utc)
    direct_at = datetime(2024, 1, 4, 18 if fallback_first else 9, tzinfo=timezone.utc)
    direct = _fx_frame(item.identifier, [(day, 0.03, direct_at)])
    ecb = _fx_frame("EUR/USD", [(day, 1.1, cbc_at)]).assign(source="ecb")
    cbc = _fx_frame("USD/TWD", [(day, 32.0, cbc_at)]).assign(source="cbc")
    fallback = pd.concat([ecb, cbc], ignore_index=True)
    stored, incoming = (fallback, direct) if fallback_first else (direct, fallback)
    stored.drop(columns=["base_currency", "quote_currency"]).to_parquet(path)
    incoming.to_parquet(options.staging / f"{item.key}.parquet")
    rows = [{"kind": item.kind, "identifier": item.identifier, "status": "staged"}]

    fetch.promote_staging(options, rows, [item], load_universe(root).revision)

    clean = pd.read_parquet(path)
    assert validate_fx_rates(clean).ok
    assert (clean["base_currency"] + "/" + clean["quote_currency"]).equals(clean["pair"])
    assert set(clean["source"]) == ({"ecb", "cbc"} if fallback_first else {"ecb", "yfinance"})
    first = clean.loc[clean["source"].eq("cbc" if fallback_first else "yfinance")].iloc[0]
    assert first["available_at"] == (cbc_at if fallback_first else direct_at)
    (raw,) = (root / "data/raw/fx").glob("*.parquet")
    assert set(pd.read_parquet(raw)["source"]) == set(incoming["source"])


@pytest.mark.parametrize("pair", ["IDR/EUR", "TWD/EUR"])
def test_central_bank_fallback_stops_reading_oversized_responses(tmp_path, monkeypatch, pair):
    from etf_cockpit.data import ecb_fx

    monkeypatch.setattr(ecb_fx, "legal_terms_block", lambda _: None)
    monkeypatch.setattr(fetch.ProviderChain, "_candidates", lambda *_: [])
    read = []

    class OversizedResponse(_Response):
        def iter_content(self, chunk_size):
            for _ in range(2):
                read.append(chunk_size)
                yield b"x" * chunk_size
            pytest.fail("the reader continued beyond the response limit")

        def close(self):
            read.append("closed")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.close()

    def response(*_, **kwargs):
        assert kwargs.get("stream") is True
        return OversizedResponse(200, text="not a provider document")

    monkeypatch.setattr(fetch.requests, "get", response)
    monkeypatch.setattr(fetch.requests.Session, "get", response)
    monkeypatch.setattr(fetch, "_CENTRAL_BANK_FX_MAX_BYTES", 128 * 1024 - 1, raising=False)
    options = _options(tmp_path)
    provider = fetch.ProviderChain(tmp_path, fetch._limiter(options))
    item = fetch.FetchItem("fx", pair, pair.replace("/", "") + "=X", "EUR")

    with pytest.raises(fetch.ProviderFetchError, match="response too large"):
        provider.fetch(item, options.start, options.end)
    assert read == [64 * 1024, 64 * 1024, "closed"]


def test_resume_skips_covered_staging_and_canonical_but_refetches_gaps(tmp_path):
    root = _root(tmp_path / "root")
    options = _options(root)
    fetch.fetch_full_universe(options, provider_factory=FakeProvider)
    staged = fetch.fetch_full_universe(replace(options, resume=True), provider_factory=NoFetch)
    assert {row["status"] for row in staged["rows"]} == {"resumed_staging"}
    fetch.fetch_full_universe(replace(options, promote=True, resume=True), provider_factory=NoFetch)
    canonical = fetch.fetch_full_universe(replace(options, staging=root / "fresh-staging", resume=True), provider_factory=NoFetch)
    assert {row["status"] for row in canonical["rows"]} == {"resumed_canonical"}
    prices = _prices(root)
    _commit(root, prices.loc[prices["etf_id"].eq("A") & prices["date"].ne(pd.Timestamp("2024-01-03"))], replace_ids={"A"})
    gap = fetch.fetch_full_universe(replace(options, staging=root / "gap-staging", resume=True), provider_factory=FakeProvider)
    assert [(row["identifier"], row["status"]) for row in gap["rows"] if row["status"] == "staged"] == [("A", "staged")]

    class ConcurrentWriter(FakeProvider):
        def fetch(self, item, start, end):
            frame = super().fetch(item, start, end)
            # A different canonical writer removes a previously covered item
            # while the one missing instrument is being fetched.
            _commit(self.root, _prices(self.root).iloc[0:0], replace_ids={"B"})
            return frame

    with pytest.raises(ValueError, match="canonical resume coverage changed during fetch: B"):
        fetch.fetch_full_universe(replace(options, staging=root / "race-staging", resume=True, promote=True), provider_factory=ConcurrentWriter)
    assert "B" not in set(_prices(root)["etf_id"])
    assert not _prices(root).loc[_prices(root)["etf_id"].eq("A"), "date"].eq(pd.Timestamp("2024-01-03")).any()


def _offline_action_chain(root, monkeypatch, missing_column=None, periods=4):
    from etf_cockpit.data import yfinance_provider as yahoo

    settings = DataProvidersConfig(providers={
        "prices": ProviderSection(active_provider="yfinance"),
        "stooq": ProviderSection(active_provider="stooq"),
        "tiingo": ProviderSection(active_provider="tiingo", api_key="offline-fixture"),
        "twelvedata": ProviderSection(active_provider="twelvedata", api_key="offline-fixture"),
    })
    monkeypatch.setattr(fetch, "load_config", lambda _: SimpleNamespace(data_providers=settings))
    monkeypatch.setattr(fetch, "_yahoo_session", lambda _: SimpleNamespace(close=lambda: None))
    raw = pd.DataFrame({"Open": 10.0, "High": 12.0, "Low": 9.0, "Close": 11.0,
                        "Adj Close": 10.5, "Volume": 100, "Dividends": 0.0, "Stock Splits": 0.0},
                       index=pd.bdate_range("2024-01-02", periods=periods))
    seen = []

    def download(*_args, **_kwargs):
        seen.append("yfinance")
        return raw.drop(columns=[missing_column]) if missing_column else raw.copy()

    monkeypatch.setattr(yahoo, "_import_yfinance", lambda: SimpleNamespace(download=download))

    def http_reply(_limiter, url, **_kwargs):
        if "stooq.com" in url:
            seen.append("stooq")
            return SimpleNamespace(text=raw.rename_axis("Date").reset_index().to_csv(index=False),
                                   raise_for_status=lambda: None)
        name = "tiingo" if "tiingo.com" in url else "twelvedata"
        seen.append(name)
        frame = raw.drop(columns=[missing_column]) if missing_column else raw.copy()
        frame = frame.rename_axis("date").reset_index().rename(columns={
            "Open": "open", "High": "high", "Low": "low", "Close": "close", "Adj Close": "adjClose",
            "Volume": "volume", "Dividends": "divCash", "Stock Splits": "splitFactor",
        })
        if "splitFactor" in frame:
            frame["splitFactor"] = 1.0
        values = frame.to_dict("records")
        payload = values if name == "tiingo" else {"values": values, "meta": {"currency": "EUR"}}
        return SimpleNamespace(json=lambda: payload)

    monkeypatch.setattr(fetch, "_http_get", http_reply)
    return raw, seen


def _assert_missing_action_column(tmp_path, monkeypatch, column):
    from etf_cockpit.data.yfinance_provider import YFinanceProvider

    root = _root(tmp_path / "root")
    _, seen = _offline_action_chain(root, monkeypatch, column)
    options = _options(root)
    options.staging.mkdir()
    item = fetch.FetchItem("prices", "B", "B", "EUR")
    result_path = options.staging / "worker.json"
    fetch._worker([item], options, options.start, options.end, result_path, fetch.ProviderChain)
    row, = json.loads(result_path.read_text())
    assert row["status"] == "missing"
    assert row["reason"] == "corporate_action_columns_missing"
    assert seen == ["yfinance", "stooq", "tiingo", "twelvedata"]
    assert not (options.staging / f"{item.key}.parquet").exists()
    assert not (root / "data").exists()
    # The other canonical writer uses public Yahoo price acquisition too.
    result = YFinanceProvider().fetch_prices(["B"], options.start, options.end)
    assert not result.ok and result.data is None
    with pytest.raises(ValueError, match="^corporate_action_columns_missing$"):
        YFinanceProvider().fetch_daily_prices("B", options.start, options.end)
    assert YFinanceProvider().validate_symbol("B")  # Listing-only callers keep their existing behavior.


def test_missing_dividends_column_reports_missing_without_staging(tmp_path, monkeypatch):
    _assert_missing_action_column(tmp_path, monkeypatch, "Dividends")


def test_missing_stock_splits_column_reports_missing_without_staging(tmp_path, monkeypatch):
    _assert_missing_action_column(tmp_path, monkeypatch, "Stock Splits")


@pytest.mark.parametrize("marker", [None, False, "true", True], ids=["absent", "false", "string", "missing-provider"])
def test_promote_refuses_staging_without_action_evidence(tmp_path, monkeypatch, capsys, marker):
    from scripts import fetch_full_universe as cli

    root = _root(tmp_path / "root")
    options = _options(root)
    report = fetch.fetch_full_universe(options, provider_factory=FakeProvider)
    staged_row = next(row for row in report["rows"] if row["kind"] == "prices")
    stage = Path(staged_row["path"])
    frame = pd.read_parquet(stage)
    if marker is None:
        frame = frame.drop(columns="actions_evidenced")
    else:
        frame["actions_evidenced"] = marker
    if marker is True:
        frame = frame.drop(columns="provider")
    frame.to_parquet(stage, index=False)
    monkeypatch.setattr(cli, "fetch_full_universe", lambda options: fetch.fetch_full_universe(options, provider_factory=NoFetch))
    with pytest.raises(SystemExit) as error:
        cli.main(["--root", str(root), "--start", "2024-01-02", "--end", "2024-01-05", "--warmup-days", "0",
                  "--fill-days", "0", "--workers", "1", "--rate-per-host", "1000", "--staging", str(options.staging),
                  "--resume", "--promote"])
    assert error.value.code == 2
    expected = "staged corporate-action provider" if marker is True else "staged corporate actions are not evidenced"
    assert expected in capsys.readouterr().err
    assert json.loads((options.staging / "report.json").read_text())["promotion"] == "failed"
    assert _store_bytes(root) == {}


def test_present_zero_action_columns_are_kept_with_provider_evidence(tmp_path, monkeypatch):
    from etf_cockpit.data.yfinance_provider import YFinanceProvider

    root = _root(tmp_path / "root")
    raw, seen = _offline_action_chain(root, monkeypatch)
    options = _options(root)
    options.staging.mkdir()
    item = fetch.FetchItem("prices", "B", "B", "EUR")
    result_path = options.staging / "worker.json"
    fetch._worker([item], options, options.start, options.end, result_path, fetch.ProviderChain)
    row, = json.loads(result_path.read_text())
    assert row["status"] == "staged"
    assert seen == ["yfinance"]
    frame = pd.read_parquet(row["path"])
    assert len(frame) == len(raw)
    assert frame[["dividends", "stock_splits"]].eq(0.0).all().all()
    assert frame["is_adjusted"].all() and frame["actions_evidenced"].eq(True).all()
    assert frame["provider"].eq("yfinance").all()
    items, revision = fetch._items(root)
    fetch.promote_staging(options, [row], items, revision)
    assert _prices(root)[["dividends", "stock_splits"]].eq(0.0).all().all()
    # Present but unknown action values must remain unknown, never zero-filled.
    raw.iloc[0, raw.columns.get_loc("Dividends")] = float("nan")
    strict = YFinanceProvider()._download_one(symbol="B", etf_id="B", start_date=options.start,
                                             end_date=options.end, require_actions=True)
    assert pd.isna(strict["dividends"].iloc[0])


def _quarantine_fixture(tmp_path, monkeypatch, periods=100):
    root = _root(tmp_path / "root")
    raw, seen = _offline_action_chain(root, monkeypatch, periods=periods)
    raw.index = pd.bdate_range(end="2024-05-20", periods=periods)
    item = fetch.FetchItem("prices", "B", "B", "EUR")
    _, revision = fetch._items(root)
    monkeypatch.setattr(fetch, "_items", lambda _: ([item], revision))
    options = replace(_options(root), start=raw.index[0].date(), end=raw.index[-1].date())
    return root, raw, seen, item, options


def test_six_missing_high_among_100_exceeds_quarantine_cap(tmp_path, monkeypatch):
    _, raw, seen, item, options = _quarantine_fixture(tmp_path, monkeypatch)
    raw.iloc[:6, raw.columns.get_loc("High")] = float("nan")
    report = fetch.fetch_full_universe(options)
    row, = report["rows"]
    assert row["status"] == "missing"
    assert "6 invalid OHLC rows exceed quarantine cap 5 of 100 rows" in row["reason"]
    assert row["provider_attempts"][0]["reason"] == "6 invalid OHLC rows exceed quarantine cap 5 of 100 rows"
    assert seen == ["yfinance", "stooq", "tiingo", "twelvedata"]
    assert not (options.staging / f"{item.key}.parquet").exists()


def test_one_missing_high_among_100_is_quarantined_and_audited(tmp_path, monkeypatch):
    from etf_cockpit.data.yfinance_provider import YFinanceProvider

    _, raw, seen, _, options = _quarantine_fixture(tmp_path, monkeypatch)
    raw.iloc[10, raw.columns.get_loc("High")] = float("nan")
    report = fetch.fetch_full_universe(options)
    row, = report["rows"]
    expected = [{"date": raw.index[10].date().isoformat(), "reason": "OHLC missing, non-finite or non-positive"}]
    assert row["status"] == "staged" and row["rows"] == 99
    assert row["dropped_rows"] == expected
    staged = pd.read_parquet(row["path"])
    assert staged.attrs["dropped_rows"] == expected
    assert pd.Timestamp(raw.index[10]) not in set(staged["date"])
    assert json.loads((options.staging / "report.json").read_text())["rows"][0]["dropped_rows"] == expected
    assert seen == ["yfinance"]
    # Listing/FX callers retain the existing drop-missing behavior.
    legacy = YFinanceProvider()._download_one(symbol="B", etf_id="B", start_date=options.start, end_date=options.end)
    assert len(legacy) == 99 and legacy["high"].notna().all()


@pytest.mark.parametrize(("column", "reason"), [("Volume", "Required volume values"),
                                               ("Dividends", "missing/invalid corporate actions"),
                                               ("Stock Splits", "missing/invalid corporate actions")])
def test_missing_high_cannot_hide_invalid_volume_or_actions(tmp_path, monkeypatch, column, reason):
    _, raw, _, item, options = _quarantine_fixture(tmp_path, monkeypatch)
    settings = DataProvidersConfig(providers={"prices": ProviderSection(active_provider="yfinance")})
    monkeypatch.setattr(fetch, "load_config", lambda _: SimpleNamespace(data_providers=settings))
    monkeypatch.setattr(fetch.ProviderChain, "quote_sweep", lambda self, items: ({}, set()))  # the offline fake has no quote
    raw.iloc[10, raw.columns.get_loc("High")] = float("nan")
    raw.iloc[10, raw.columns.get_loc(column)] = -1.0
    report = fetch.fetch_full_universe(options)
    row, = report["rows"]
    assert row["status"] == "missing"
    assert reason in row["provider_attempts"][0]["reason"]
    assert not (options.staging / f"{item.key}.parquet").exists()


def test_one_invalid_ohlc_among_100_is_quarantined_and_audited(tmp_path, monkeypatch):
    _, raw, seen, item, options = _quarantine_fixture(tmp_path, monkeypatch)
    raw.iloc[10, raw.columns.get_loc("High")] = 10.0  # Below close, without changing any prices.
    report = fetch.fetch_full_universe(options)
    row, = report["rows"]
    expected = [{"date": raw.index[10].date().isoformat(), "reason": "high below open/close"}]
    assert row["status"] == "staged" and row["rows"] == 99
    assert row["dropped_rows"] == expected and row["absent_weekdays"] == 1
    assert row["provider_attempts"] == [{"provider": "yfinance", "status": "accepted"}]
    assert seen == ["yfinance"]
    staged = pd.read_parquet(row["path"])
    assert staged.attrs["dropped_rows"] == expected
    assert json.loads((options.staging / "report.json").read_text())["rows"][0]["dropped_rows"] == expected
    assert staged["actions_evidenced"].eq(True).all()
    assert pd.Timestamp(raw.index[10]) not in set(staged["date"])
    assert staged["close"].eq(11.0).all() and staged["adjusted_close"].eq(10.5).all()
    assert not fetch._covered(staged, item, options.start, options.end)
    reused = fetch.fetch_full_universe(replace(options, only_missing=True), provider_factory=NoFetch)
    assert reused["rows"][0]["dropped_rows"] == expected
    assert reused["rows"] == report["rows"]
    assert reused["selected"] == 0 and "nothing to fetch" in reused["message"]


@pytest.mark.parametrize(("periods", "bad_rows", "status"), [(100, 5, "staged"), (100, 6, "missing"),
                                                            (1000, 10, "staged"), (1000, 11, "missing")])
def test_invalid_ohlc_cap_rejects_history_and_reports_fallbacks(tmp_path, monkeypatch, periods, bad_rows, status):
    _, raw, seen, item, options = _quarantine_fixture(tmp_path, monkeypatch, periods)
    raw.iloc[:bad_rows, raw.columns.get_loc("High")] = 10.0
    report = fetch.fetch_full_universe(options)
    row, = report["rows"]
    assert row["status"] == status
    if status == "missing":
        assert "exceed quarantine cap" in row["reason"]
        assert seen == ["yfinance", "stooq", "tiingo", "twelvedata"]
        assert [attempt["provider"] for attempt in row["provider_attempts"]] == seen
        assert not (options.staging / f"{item.key}.parquet").exists()
    else:
        assert row["rows"] == periods - bad_rows and len(row["dropped_rows"]) == bad_rows
        assert seen == ["yfinance"]


@pytest.mark.parametrize("adjusted", [float("nan"), 0.0, -1.0, float("inf")], ids=["missing", "zero", "negative", "infinite"])
def test_invalid_adjusted_close_remains_instrument_rejection(tmp_path, monkeypatch, adjusted):
    _, raw, seen, item, options = _quarantine_fixture(tmp_path, monkeypatch)
    raw.iloc[10, raw.columns.get_loc("Adj Close")] = adjusted
    raw.iloc[10, raw.columns.get_loc("High")] = 10.0  # Cannot hide bad adjusted close by quarantining this date.
    report = fetch.fetch_full_universe(options)
    row, = report["rows"]
    assert row["status"] == "missing"
    assert "Adjusted close is missing or non-positive" in row["reason"]
    assert seen == ["yfinance", "stooq", "tiingo", "twelvedata"]
    assert not (options.staging / f"{item.key}.parquet").exists()


def test_only_missing_cli_refetches_only_missing_and_reuses_staged_bytes(tmp_path, monkeypatch, capsys):
    from scripts import fetch_full_universe as cli

    root = _root(tmp_path / "root")
    options = _options(root)
    (root / "behavior.json").write_text(json.dumps({"A": "missing", "B": "gap"}))
    first = fetch.fetch_full_universe(options, provider_factory=FakeProvider)
    preserved = {row["path"]: Path(row["path"]).read_bytes() for row in first["rows"] if row["status"] == "staged"}
    (root / "behavior.json").write_text("{}")
    calls = []

    class MissingOnly(FakeProvider):
        def fetch(self, item, start, end):
            calls.append(item.identifier)
            return super().fetch(item, start, end)

    monkeypatch.setattr(cli, "fetch_full_universe", lambda options: fetch.fetch_full_universe(options, provider_factory=MissingOnly))
    args = ["--root", str(root), "--start", "2024-01-02", "--end", "2024-01-05", "--warmup-days", "0",
            "--fill-days", "0", "--workers", "1", "--staging", str(options.staging), "--only-missing"]
    assert cli.main(args) == 0
    second = json.loads(capsys.readouterr().out)
    assert calls == ["A"] and second["missing"] == 0
    assert {row["identifier"] for row in second["rows"] if row["status"] == "resumed_staging"} == {"B", "BENCH", "USD/EUR"}
    assert all(Path(path).read_bytes() == payload for path, payload in preserved.items())
    calls.clear()
    assert cli.main(args) == 0
    assert calls == []


def test_only_missing_refuses_changed_window_or_missing_stage(tmp_path):
    root = _root(tmp_path / "root")
    options = _options(root)
    first = fetch.fetch_full_universe(options, provider_factory=FakeProvider)
    with pytest.raises(ValueError, match="same window and universe revision"):
        fetch.fetch_full_universe(replace(options, end=date(2024, 1, 4), only_missing=True), provider_factory=NoFetch)
    # Evidence must still be valid when the report selects work to fetch.
    first["rows"][-1].update(status="missing", reason="retry fixture")
    (options.staging / "report.json").write_text(json.dumps(first))
    Path(first["rows"][0]["path"]).unlink()
    with pytest.raises(ValueError):
        fetch.fetch_full_universe(replace(options, only_missing=True), provider_factory=NoFetch)


@pytest.mark.parametrize("row_only", [False, True], ids=["full-report", "row-only-report"])
def test_only_missing_copied_report_selects_by_kind_and_identifier_and_merges(tmp_path, monkeypatch, capsys, row_only):
    from scripts import fetch_full_universe as cli

    root = _root(tmp_path / "root")
    items, revision = fetch._items(root)
    items.append(fetch.FetchItem("prices", "USD/EUR", "PAIR-ETF", "EUR"))
    monkeypatch.setattr(fetch, "_items", lambda _: (items, revision))
    options = _options(root)
    first = fetch.fetch_full_universe(options, provider_factory=FakeProvider)
    copied = tmp_path / "copied-staging"
    copied.mkdir()
    missing = {("prices", "A"), ("fx", "USD/EUR")}
    preserved = {}
    for row in first["rows"]:
        key = (row["kind"], row["identifier"])
        if key in missing:
            row.clear()
            row.update(kind=key[0], identifier=key[1], status="missing", reason="first run missing")
        else:
            stage = copied / Path(row["path"]).name
            preserved[stage] = Path(row["path"]).read_bytes()
            stage.write_bytes(preserved[stage])
            row["path"] = str(stage)
    (copied / "report.json").write_text(json.dumps({"rows": first["rows"]} if row_only else first))
    calls = []

    class MissingOnly(FakeProvider):
        def fetch(self, item, start, end):
            calls.append((item.kind, item.identifier))
            return super().fetch(item, start, end)

    monkeypatch.setattr(cli, "fetch_full_universe", lambda options: fetch.fetch_full_universe(options, provider_factory=MissingOnly))
    assert cli.main(["--root", str(root), "--start", "2024-01-02", "--end", "2024-01-05", "--warmup-days", "0",
                     "--fill-days", "0", "--workers", "1", "--staging", str(copied), "--only-missing"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert set(calls) == missing and len(calls) == 2
    assert report["selected"] == 2 and report["missing"] == 0
    assert len(report["rows"]) == len(first["rows"])
    assert {(row["kind"], row["identifier"]) for row in report["rows"] if row["status"] == "staged"} == missing
    assert {(row["kind"], row["identifier"]) for row in report["rows"] if row["status"] == "resumed_staging"} == {
        (item.kind, item.identifier) for item in items
    } - missing
    assert all(stage.read_bytes() == payload for stage, payload in preserved.items())
    assert json.loads((copied / "report.json").read_text()) == report
    assert report["execution_allowed"] is False


@pytest.mark.parametrize("rows", [[], [{"kind": "fx", "identifier": "A", "status": "missing", "reason": "unmatched kind"}],
                                  [{"kind": "prices", "identifier": "B", "status": "staged", "reason": "copied summary"}]])
def test_only_missing_zero_selection_is_clean_cli_noop(tmp_path, monkeypatch, capsys, rows):
    from scripts import fetch_full_universe as cli

    root = _root(tmp_path / "root")
    options = _options(root)
    options.staging.mkdir()
    (options.staging / "report.json").write_text(json.dumps({"rows": rows}))
    monkeypatch.setattr(cli, "fetch_full_universe", lambda options: fetch.fetch_full_universe(options, provider_factory=NoFetch))
    assert cli.main(["--root", str(root), "--start", "2024-01-02", "--end", "2024-01-05", "--warmup-days", "0",
                     "--fill-days", "0", "--workers", "2", "--staging", str(options.staging), "--only-missing", "--promote"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["rows"] == rows and report["selected"] == 0
    assert "nothing to fetch" in report["message"]
    assert report["promotion"] == "not_requested"
    assert not list(options.staging.glob("run-*"))
    assert _store_bytes(root) == {}


# Catch-up path (lever C1): quote sweep first, one history call per live symbol, one Yahoo bucket over all processes.
_LIVE = {"EEE.DE": ("EUR", "Europe/Berlin", "ETF"), "GGG.DE": ("EUR", "Europe/Berlin", "EQUITY"),
         "HHH.L": ("GBp", "Europe/London", "EQUITY"), "GBPEUR=X": ("EUR", "Europe/London", "CURRENCY")}


class _TzCache(dict):
    def lookup(self, key):
        return self.get(key)

    def store(self, key, value):
        self[key] = value


def _yahoo_root(path, monkeypatch, fake, dead=0):
    """A root with the live symbols of ``_LIVE`` and ``dead`` symbols unknown to Yahoo, served by ``fake``."""
    import yfinance
    from curl_cffi.requests import Session as CurlSession

    config = path / "configs"
    config.mkdir(parents=True)
    symbols = [*(s for s in _LIVE if not s.endswith("=X")), *(f"D{i}.DE" for i in range(dead))]
    records = [UniverseRecord(s.split(".")[0], s, isin_status="needs_verification", ticker=s,
                              currency="GBP" if s.endswith(".L") else "EUR") for s in symbols]
    payload = {"schema_version": 2, "records": [asdict(row) for row in records], "allow_cross_tier_duplicates": False}
    payload["revision"] = universe_payload_revision(payload)
    (config / "universe_store.json").write_text(json.dumps(payload))
    (config / "paper_bots_v1.yaml").write_text("benchmark:\n  instrument_id: EEE\n")
    providers = DataProvidersConfig(providers={"prices": ProviderSection(active_provider="yfinance"),
                                               "fx": ProviderSection(active_provider="yfinance")})
    monkeypatch.setattr(fetch, "load_config", lambda _: SimpleNamespace(data_providers=providers))
    monkeypatch.setattr(CurlSession, "request", lambda session, *args, **kwargs: fake(session, *args, **kwargs))
    monkeypatch.setattr(yfinance.cache, "get_tz_cache", lambda cache=_TzCache(): cache)
    monkeypatch.setattr(yfinance.cache, "get_cookie_cache", lambda: yfinance.cache._CookieCacheDummy())
    monkeypatch.setattr(type(yfinance.data.YfData), "_instances", {})  # a fresh cookie and crumb for this test
    return fetch.FetchOptions(path, date(2026, 11, 2), date(2026, 12, 9), path / "staging", warmup_days=0, fill_days=0,
                              workers=1, rate_per_host=1000.0, yahoo_rate=1000.0)


def _price_calls(fake):
    return [(kind, symbol) for kind, symbol in fake.sent if not symbol.endswith("=X")]


def test_quote_sweep_first_then_one_history_call_per_live_symbol_and_unknown_is_final(tmp_path, monkeypatch):
    fake = FakeYahoo(_LIVE)
    options = _yahoo_root(tmp_path, monkeypatch, fake, dead=498)  # 3 live + 498 dead = 501 symbols

    report = fetch.fetch_full_universe(options)

    calls = _price_calls(fake)
    assert [kind for kind, _ in calls].count("quote") == 2  # ceil(501 / 500)
    assert sorted(symbol for kind, symbol in calls if kind == "history") == ["EEE.DE", "GGG.DE", "HHH.L"]
    assert {kind for kind, _ in calls} <= {"quote", "history", "crumb", "fc.yahoo.com"}  # no time-zone or currency lookup
    # One crumb per process. The fake sets no cookie, so yfinance asks fc.yahoo.com again before each call; Yahoo's
    # cookie is kept in yfinance's cookie cache and is asked for once.
    assert [kind for kind, _ in calls].count("crumb") == 1
    status = {row["identifier"]: row["status"] for row in report["rows"]}
    assert [key for key, value in status.items() if value == "staged"] == ["GBP/EUR", "EEE", "GGG", "HHH"]
    assert {status[f"D{i}"] for i in range(498)} == {"unknown_to_yahoo"} and report["missing"] == 0
    assert report["unknown_to_yahoo"] == 498
    assert len(list(options.staging.glob("*.parquet"))) == 4  # nothing staged for an unknown symbol
    staged = pd.read_parquet(next(row["path"] for row in report["rows"] if row["identifier"] == "HHH"))
    assert staged["currency"].eq("GBP").all() and staged["close"].lt(100).all()  # pence scaled with the quote currency
    fake.sent.clear()
    again = fetch.fetch_full_universe(replace(options, only_missing=True))  # unknown is final: not selected again
    assert fake.sent == [] and again["selected"] == 0


def test_staged_frames_equal_the_path_with_per_symbol_lookups(tmp_path, monkeypatch):
    stamps = ["fetched_at", "ingested_at", "available_at"]
    frames = {}
    for name in ("lookups", "sweep"):
        fake = FakeYahoo(_LIVE)
        options = _yahoo_root(tmp_path / name, monkeypatch, fake)
        if name == "lookups":  # the path before the sweep: time zone and currency per symbol
            monkeypatch.setattr(fetch.ProviderChain, "quote_sweep", lambda self, items: ({}, set()))
        report = fetch.fetch_full_universe(options)
        monkeypatch.undo()
        frames[name] = {row["identifier"]: pd.read_parquet(row["path"]) for row in report["rows"]}
        kinds = {kind for kind, _ in _price_calls(fake)}
        assert ("chart range=1d" in kinds) == (name == "lookups")
    assert frames["lookups"].keys() == frames["sweep"].keys() and len(frames["sweep"]) == 4
    for key, old in frames["lookups"].items():
        new = frames["sweep"][key]
        pd.testing.assert_frame_equal(old.drop(columns=stamps), new.drop(columns=stamps))
        assert list(old.columns) == list(new.columns) and list(old.dtypes) == list(new.dtypes)
        if "/" not in key:  # prices: stamped at retrieval (FX keeps its own availability rule)
            assert all(frame[column].eq(frame["fetched_at"]).all() for frame in (old, new) for column in stamps)


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_yahoo_hosts_share_one_bucket_at_8_calls_per_second_across_limiters(tmp_path):
    clock = _Clock()
    one, two = (fetch.SharedHostLimiter(tmp_path, 1.0, clock=clock, sleep=clock.sleep) for _ in range(2))
    hosts = ["query1.finance.yahoo.com", "query2.finance.yahoo.com", "fc.yahoo.com"]
    sent = []
    for index in range(40):
        (one, two)[index % 2].acquire(hosts[index % 3])
        sent.append(clock())
    assert max(sum(start <= time < start + 1 for time in sent) for start in sent) == 8
    assert sent[-1] - sent[0] == pytest.approx(39 / 8)
    other = clock()
    one.acquire("example.test")
    two.acquire("example.test")
    assert clock() - other == pytest.approx(1.0)  # other hosts keep rate_per_host
    with pytest.raises(ValueError):
        replace(fetch.FetchOptions(tmp_path, date(2024, 1, 2), date(2024, 1, 5), tmp_path / "s"), yahoo_rate=0.0).window()


def test_yahoo_refusal_pauses_every_limiter_lowers_the_rate_and_the_fourth_block_stops(tmp_path):
    from etf_cockpit.data.yfinance_provider import YahooRateLimited

    clock = _Clock()
    one, two = (fetch.SharedHostLimiter(tmp_path, 1.0, clock=clock, sleep=clock.sleep) for _ in range(2))
    answers = [_Response(429, text=""), _Response(200, text="Too Many Requests"), _Response(200, text="crumb")]
    sent = []

    def send():
        sent.append(clock())
        return answers.pop(0)

    assert one.request(send, "https://query1.finance.yahoo.com/v1/test/getcrumb").text == "crumb"
    assert sent[1] - sent[0] >= 70.0 and sent[2] - sent[1] >= 70.0  # a 429 and a crumb body each pause 70 s
    start = clock()
    two.acquire("query2.finance.yahoo.com")
    two.acquire("query2.finance.yahoo.com")
    assert clock() - start == pytest.approx(2 / 6)  # two blocks: 8 - 2 calls/s, shared by the other limiter
    for _ in range(2):
        two.blocked("fc.yahoo.com", two.acquire("fc.yahoo.com"))
    with pytest.raises(YahooRateLimited):
        one.acquire("query1.finance.yahoo.com")
    assert one.exhausted() and two.exhausted()
    one.acquire("example.test")  # other hosts are not stopped


def test_rate_limit_stop_leaves_items_resumable_and_only_missing_fetches_only_them(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "_YAHOO_PAUSE_SECONDS", 0.01)
    fake = FakeYahoo(_LIVE, refuse=lambda kind, count: kind == "history" and count > 1)
    fake.holidays = {pd.Timestamp("2026-11-26")}  # an exchange holiday in the window: no staged file is "covered"
    options = _yahoo_root(tmp_path, monkeypatch, fake)

    report = fetch.fetch_full_universe(options)

    rows = {row["identifier"]: row for row in report["rows"]}
    assert rows["GBP/EUR"]["status"] == "staged"  # FX comes first and gets the one answered history call
    limited = {key for key, row in rows.items() if row["status"] == "missing"}
    assert limited == {"EEE", "GGG", "HHH"} and report["missing"] == 3
    assert all(rows[key]["reason"].startswith("rate_limited") and "--only-missing" in rows[key]["reason"] for key in limited)
    assert len(list(options.staging.glob("*.parquet"))) == 1  # nothing staged for them
    assert sum(kind == "history" for kind, _ in fake.sent) <= 1 + 4  # 4 blocks, then no Yahoo call

    fake.refuse, fake.sent = (lambda kind, count: False), []
    resumed = fetch.fetch_full_universe(replace(options, only_missing=True))

    assert sorted(symbol for kind, symbol in fake.sent if kind == "history") == ["EEE.DE", "GGG.DE", "HHH.L"]
    assert {row["identifier"]: row["status"] for row in resumed["rows"]} == {
        "GBP/EUR": "resumed_staging", "EEE": "staged", "GGG": "staged", "HHH": "staged"}


def test_a_quote_sweep_that_answers_for_no_batch_stops_before_any_fetch_and_only_missing_fetches_all(tmp_path, monkeypatch):
    fake = FakeYahoo(_LIVE)
    fake.fail_quotes, fake.holidays = set(_LIVE), {pd.Timestamp("2026-11-26")}  # an exchange holiday in the window
    options = _yahoo_root(tmp_path, monkeypatch, fake)

    report = fetch.fetch_full_universe(replace(options, promote=True))

    assert report["quote_sweep"] == "failed"
    assert "401" in report["message"] and "nothing was fetched" in report["message"]
    assert "--only-missing" in report["message"] and "--resume" not in report["message"]
    assert report["promotion"].startswith("skipped")
    assert not any(kind == "history" or kind.startswith("chart") for kind, _ in fake.sent)
    assert {row["status"] for row in report["rows"]} == {"missing"} and report["missing"] == 4
    assert not list(options.staging.glob("*.parquet"))
    assert json.loads((options.staging / "report.json").read_text())["quote_sweep"] == "failed"

    fake.fail_quotes, fake.sent = set(), []
    resumed = fetch.fetch_full_universe(replace(options, only_missing=True))

    assert {row["status"] for row in resumed["rows"]} == {"staged"} and resumed["missing"] == 0
    assert resumed["quote_sweep"] == "ok"  # the new run's sweep state, not the failure of the run before
    assert sorted(symbol for kind, symbol in _price_calls(fake) if kind == "history") == ["EEE.DE", "GGG.DE", "HHH.L"]


def test_a_failed_batch_among_answered_ones_keeps_history_calls_with_per_symbol_lookups(tmp_path, monkeypatch):
    fake = FakeYahoo(_LIVE)
    fake.fail_quotes = {"HHH.L"}  # the second batch: D0.DE .. D497.DE, EEE.DE, GGG.DE are the first 500
    options = _yahoo_root(tmp_path, monkeypatch, fake, dead=498)

    report = fetch.fetch_full_universe(options)

    calls = Counter(_price_calls(fake))
    assert report["quote_sweep"] == "ok"
    assert calls[("history", "HHH.L")] == 1 and calls[("chart range=1d", "HHH.L")] == 1  # time zone looked up as before
    assert not any(kind == "chart range=1d" for kind, symbol in calls if symbol in {"EEE.DE", "GGG.DE"})
    assert {row["identifier"] for row in report["rows"] if row["status"] == "staged"} == {"GBP/EUR", "EEE", "GGG", "HHH"}


def test_a_fourth_block_during_the_quote_sweep_reports_rate_limited_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "_YAHOO_PAUSE_SECONDS", 0.01)
    fake = FakeYahoo(_LIVE, refuse=lambda kind, count: kind == "quote")
    options = _yahoo_root(tmp_path, monkeypatch, fake)

    report = fetch.fetch_full_universe(options)

    assert report["quote_sweep"] == "failed"
    assert {row["reason"].split(":")[0] for row in report["rows"]} == {"rate_limited"}
    assert "rate_limited" in report["message"] and "cookie" not in report["message"]
    assert not any(kind == "history" for kind, _ in fake.sent)


def test_a_corrupt_limiter_state_starts_the_next_run_with_a_70_s_pause(tmp_path):
    clock = _Clock()
    limiter = fetch.SharedHostLimiter(tmp_path, 1.0, clock=clock, sleep=clock.sleep)
    limiter._paths("query1.finance.yahoo.com")[1].write_text('{"next": 10')  # a process killed inside the write

    limiter.new_run()
    start = clock()
    limiter.acquire("query1.finance.yahoo.com")

    assert clock() - start == pytest.approx(70.0)  # a block may have been in the lost write: wait it out once
    assert not limiter.exhausted()


def test_an_unknown_symbol_with_a_recent_stored_bar_still_gets_its_history_call(tmp_path, monkeypatch):
    fake = FakeYahoo(_LIVE)
    options = _yahoo_root(tmp_path, monkeypatch, fake, dead=2)
    known = pd.Timestamp("2026-12-01T12:00:00Z")
    _commit(tmp_path, pd.DataFrame({  # D0 traded 4 days before the window end, D1 a month before
        "date": pd.to_datetime(["2026-12-05", "2026-11-09"]), "etf_id": ["D0", "D1"], "open": 10.0, "high": 12.0,
        "low": 9.0, "close": 11.0, "adjusted_close": 10.5, "volume": 100, "currency": "EUR", "is_adjusted": True,
        "source": "fake", "dividends": 0.0, "stock_splits": 0.0, "fetched_at": known, "available_at": known}))

    report = fetch.fetch_full_universe(options)

    status = {row["identifier"]: row["status"] for row in report["rows"]}
    assert status["D1"] == "unknown_to_yahoo"
    assert status["D0"] == "missing"  # sent to the workers; the fake has no history for it
    assert ("chart range=1d", "D0.DE") in fake.sent  # per-symbol lookups, as for a failed batch
    assert not any(symbol == "D1.DE" for kind, symbol in fake.sent if kind != "quote")
