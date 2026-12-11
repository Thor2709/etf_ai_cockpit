from __future__ import annotations

import sys
import threading
from datetime import date
from types import SimpleNamespace

import pandas as pd

from etf_cockpit.core.config import ProviderSection
from etf_cockpit.data.yfinance_provider import YFinanceProvider, looks_like_yahoo_symbol, validate_yahoo_symbols, yfinance_symbol_map_from_config
from etf_cockpit.core.config import load_config


def test_yfinance_provider_normalises_adjusted_price_schema(monkeypatch) -> None:
    calls: list[str] = []

    def fake_download(symbol: str, **kwargs):
        calls.append(symbol)
        return pd.DataFrame(
            {
                "Open": [10.0, 10.5],
                "High": [10.8, 10.9],
                "Low": [9.8, 10.2],
                "Close": [10.4, 10.7],
                "Adj Close": [10.3, 10.6],
                "Volume": [1000, 1200],
                "Dividends": [0.0, 0.1],
                "Stock Splits": [0.0, 0.0],
            },
            index=pd.to_datetime(["2026-06-25", "2026-06-26"]),
        )

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=fake_download))
    section = ProviderSection(symbols_map={"SPYK": "SPYK.F"})

    result = YFinanceProvider(section).fetch_prices([], date(2026, 6, 1), date(2026, 6, 30))

    assert result.ok
    assert calls == ["SPYK.F"]
    assert result.data is not None
    assert set(["date", "etf_id", "open", "high", "low", "close", "adjusted_close", "volume", "currency"]).issubset(result.data.columns)
    assert result.data["etf_id"].unique().tolist() == ["SPYK"]
    assert result.data["provider_symbol"].unique().tolist() == ["SPYK.F"]
    assert result.data["currency"].isna().all()
    assert result.data["adjusted_close"].iloc[-1] == 10.6
    assert result.data["dividends"].iloc[-1] == 0.1


def test_yfinance_symbol_map_uses_configured_provider_symbols() -> None:
    config = load_config()
    mapping = yfinance_symbol_map_from_config(config)

    assert mapping["VWCE"] == "VWCE.DE"
    assert mapping["EXX1"] == "EXX1.DE"


def test_yfinance_symbol_shape_accepts_sparebanken_oslo_symbols_and_rejects_paths() -> None:
    for symbol in ("AURG.OL", "JAEREN.OL", "NONG.OL", "BRK-B", "MSFT"):
        assert looks_like_yahoo_symbol(symbol)

    for symbol in ("BAD SYMBOL.OL", "../secret", "", "AURG/OL"):
        assert not looks_like_yahoo_symbol(symbol)


def test_yfinance_symbol_validation_is_deterministic_and_non_network() -> None:
    result = validate_yahoo_symbols({"AURG": "AURG.OL", "BAD": "../bad"})
    assert result["AURG"].status == "shape_valid"
    assert result["BAD"].status == "invalid_symbol"


def test_yfinance_targeted_fetch_only_requests_selected_instruments(monkeypatch) -> None:
    calls: list[str] = []

    def fake_download(symbol: str, **kwargs):
        calls.append(symbol)
        return pd.DataFrame(
            {"Open": [10.0], "High": [10.5], "Low": [9.5], "Close": [10.2], "Adj Close": [10.2],
             "Dividends": [0.0], "Stock Splits": [0.0]},
            index=pd.to_datetime(["2026-06-26"]),
        )

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=fake_download))
    provider = YFinanceProvider(ProviderSection(symbols_map={"A": "A.OL", "B": "B.OL"}))

    result = provider.fetch_prices(["A"], date(2026, 6, 1), date(2026, 6, 30))

    assert result.ok
    assert calls == ["A.OL"]
    assert result.data is not None
    assert result.data["etf_id"].unique().tolist() == ["A"]


def test_yfinance_partial_price_refresh_is_not_successful(monkeypatch) -> None:
    def fake_download(symbol: str, **kwargs):
        if symbol == "B.OL":
            return pd.DataFrame()
        return pd.DataFrame(
            {"Open": [10.0], "High": [10.5], "Low": [9.5], "Close": [10.2], "Adj Close": [10.2],
             "Dividends": [0.0], "Stock Splits": [0.0]},
            index=pd.to_datetime(["2026-06-26"]),
        )

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=fake_download))
    provider = YFinanceProvider(ProviderSection(symbols_map={"A": "A.OL", "B": "B.OL"}), retry_cooldown_seconds=0)

    result = provider.fetch_prices([], date(2026, 6, 1), date(2026, 6, 30))

    assert result.status == "error"
    assert not result.ok
    assert result.data is not None
    assert "Partial refresh rejected" in result.message


def test_yfinance_empty_download_is_retried_and_dead_symbol_cost_is_bounded(monkeypatch) -> None:
    calls: list[str] = []

    def fake_download(symbol: str, **kwargs):
        calls.append(symbol)
        if symbol == "DEAD.DE" or calls.count(symbol) == 1:
            return pd.DataFrame()  # transient empty answer on the first call; DEAD.DE is always empty
        return pd.DataFrame(
            {"Open": [10.0], "High": [10.5], "Low": [9.5], "Close": [10.2], "Adj Close": [10.2],
             "Dividends": [0.0], "Stock Splits": [0.0]},
            index=pd.to_datetime(["2026-06-26"]),
        )

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=fake_download))
    provider = YFinanceProvider(ProviderSection(symbols_map={"FLAKY": "FLAKY.DE", "DEAD": "DEAD.DE"}), retry_cooldown_seconds=0)

    result = provider.fetch_prices([], date(2026, 6, 1), date(2026, 6, 30))

    assert result.data is not None
    assert result.data["etf_id"].unique().tolist() == ["FLAKY"]
    assert "DEAD/DEAD.DE: no rows returned" in result.message
    assert calls.count("FLAKY.DE") == 2
    assert calls.count("DEAD.DE") == 3  # 1 main call + at most 2 retry passes


def test_yfinance_provider_extracts_metadata_from_funds_data(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=lambda *args, **kwargs: pd.DataFrame(), Ticker=_fake_ticker))
    section = ProviderSection(symbols_map={"VWCE": "VWCE.DE"})
    provider = YFinanceProvider(
        section,
        instrument_metadata={
            "VWCE": {
                "isin": "IE00BK5BQT80",
                "ticker": "VWCE",
                "name": "Configured name",
                "currency": "EUR",
                "configured_ter": 0.002,
            }
        },
    )

    result = provider.fetch_etf_metadata([])

    assert result.ok
    assert result.data is not None
    row = result.data.iloc[0]
    assert row["etf_id"] == "VWCE"
    assert row["provider_symbol"] == "VWCE.DE"
    assert row["isin"] == "IE00BK5BQT80"
    assert row["currency"] == "EUR"
    assert row["ter"] == 0.002
    assert row["provider"] == "BlackRock"


def test_yfinance_provider_extracts_top_holdings(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=lambda *args, **kwargs: pd.DataFrame(), Ticker=_fake_ticker))
    section = ProviderSection(symbols_map={"VWCE": "VWCE.DE"})

    result = YFinanceProvider(section).fetch_etf_holdings([])

    assert result.ok
    assert result.data is not None
    assert result.data["etf_id"].unique().tolist() == ["VWCE"]
    assert result.data["holding_id"].tolist() == ["NVDA", "AAPL"]
    assert result.data["weight"].round(4).tolist() == [0.0542, 0.0509]


def test_yfinance_provider_fetches_fx_pairs(monkeypatch) -> None:
    def fake_download(symbol: str, **kwargs):
        assert symbol == "USDEUR=X"
        return pd.DataFrame(
            {
                "Open": [0.9],
                "High": [0.91],
                "Low": [0.89],
                "Close": [0.905],
                "Adj Close": [0.905],
                "Volume": [0],
            },
            index=pd.to_datetime(["2026-06-26"]),
        )

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=fake_download))

    result = YFinanceProvider().fetch_fx(["USD/EUR"], date(2026, 6, 1), date(2026, 6, 30))

    assert result.ok
    assert result.data is not None
    assert result.data[["base_currency", "quote_currency", "pair", "rate"]].iloc[0].to_dict() == {
        "base_currency": "USD",
        "quote_currency": "EUR",
        "pair": "USD/EUR",
        "rate": 0.905,
    }


class _FakeFundsData:
    top_holdings = pd.DataFrame(
        {"Name": ["NVIDIA Corp", "Apple Inc"], "Holding Percent": [0.054153398, 0.050900698]},
        index=pd.Index(["NVDA", "AAPL"], name="Symbol"),
    )


class _FakeTicker:
    _data = SimpleNamespace(get_raw_json=lambda url, params: {"quoteSummary": {"result": [{
        "price": {"currency": "EUR", "quoteType": "ETF", "longName": "Vanguard FTSE All-World UCITS ETF USD Accumulating"},
        "defaultKeyStatistics": {"fundFamily": "BlackRock", "totalAssets": 123456},
        "fundProfile": {"family": "BlackRock", "legalType": "Exchange Traded Fund",
                        "feesExpensesInvestment": {"annualReportExpenseRatio": 0.002, "annualHoldingsTurnover": 0.11}},
    }]}})
    funds_data = _FakeFundsData()


def _fake_ticker(symbol: str) -> _FakeTicker:
    assert symbol == "VWCE.DE"
    return _FakeTicker()

def test_yfinance_scales_pence_and_labels_the_result_as_pounds(monkeypatch) -> None:
    quotes = pd.DataFrame(
        {"Open": [4900.0], "High": [5100.0], "Low": [4800.0], "Close": [5000.0],
         "Adj Close": [5000.0], "Dividends": [25.0], "Stock Splits": [0.0]},
        index=pd.to_datetime(["2026-06-25"]),
    )
    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(
        download=lambda *args, **kwargs: quotes,
        Ticker=lambda *args, **kwargs: SimpleNamespace(fast_info={"currency": "GBp"}),
    ))
    provider = YFinanceProvider(
        ProviderSection(symbols_map={"UK": "UK.L"}),
        instrument_metadata={"UK": {"currency": "GBp"}},
    )
    result = provider.fetch_prices(["UK"], date(2026, 6, 1), date(2026, 6, 30))

    assert result.ok
    assert result.data is not None
    assert result.data.iloc[0][["close", "dividends", "currency"]].tolist() == [50.0, 0.25, "GBP"]


def _bar(close: float = 10.2) -> pd.DataFrame:
    return pd.DataFrame(
        {"Open": [close], "High": [close], "Low": [close], "Close": [close], "Adj Close": [close],
         "Dividends": [0.0], "Stock Splits": [0.0]},
        index=pd.to_datetime(["2026-06-26"]),
    )


class _TzCache:
    def __init__(self, entries: dict[str, str]) -> None:
        self.entries = dict(entries)

    def lookup(self, symbol: str) -> str | None:
        return self.entries.get(symbol)

    def store(self, symbol: str, tz: str) -> None:
        self.entries[symbol] = tz


def _yahoo_with_quotes(download, quotes: list[dict] | None, *, tz_cache: _TzCache | None = None, **extra) -> SimpleNamespace:
    """A yfinance stub whose v7 quote call answers ``quotes``; ``None`` makes every quote batch fail."""
    asked: list[str] = []

    class YfData:
        def __init__(self, session=None) -> None:
            pass

        def get_raw_json(self, url, params=None, timeout=30):
            asked.append(params["symbols"])
            if quotes is None:
                raise RuntimeError("HTTP 500")
            return {"quoteResponse": {"result": quotes, "error": None}}

    return SimpleNamespace(download=download, data=SimpleNamespace(YfData=YfData),
                           cache=SimpleNamespace(get_tz_cache=lambda: tz_cache or _TzCache({})), asked=asked, **extra)


def test_quoted_dead_symbol_gets_no_history_call_and_is_reported(monkeypatch) -> None:
    calls: list[str] = []
    yahoo = _yahoo_with_quotes(lambda symbol, **kwargs: calls.append(symbol) or _bar(), [{"symbol": "LIVE.DE"}])
    monkeypatch.setitem(sys.modules, "yfinance", yahoo)
    provider = YFinanceProvider(ProviderSection(symbols_map={"LIVE": "LIVE.DE", "DEAD": "DEAD.DE"}), retry_cooldown_seconds=0)

    result = provider.fetch_prices([], date(2026, 6, 1), date(2026, 6, 30))

    assert yahoo.asked == ["LIVE.DE,DEAD.DE"]
    assert calls == ["LIVE.DE"]
    assert "DEAD/DEAD.DE: unknown to Yahoo quote" in result.message
    assert "Partial refresh rejected" in result.message
    assert result.data["etf_id"].unique().tolist() == ["LIVE"]


def test_failed_quote_batch_downloads_all_its_symbols(monkeypatch) -> None:
    calls: list[str] = []
    yahoo = _yahoo_with_quotes(lambda symbol, **kwargs: calls.append(symbol) or _bar(), None)
    monkeypatch.setitem(sys.modules, "yfinance", yahoo)
    provider = YFinanceProvider(ProviderSection(symbols_map={"A": "A.DE", "B": "B.DE"}))

    result = provider.fetch_prices([], date(2026, 6, 1), date(2026, 6, 30))

    assert yahoo.asked == ["A.DE,B.DE"]
    assert sorted(calls) == ["A.DE", "B.DE"]
    assert result.ok


def test_quote_seeds_a_missing_time_zone_and_keeps_an_existing_one(monkeypatch) -> None:
    cache = _TzCache({"OLD.DE": "Europe/Berlin"})
    quotes = [{"symbol": "NEW.PA", "exchangeTimezoneName": "Europe/Paris"},
              {"symbol": "OLD.DE", "exchangeTimezoneName": "America/New_York"}]
    monkeypatch.setitem(sys.modules, "yfinance", _yahoo_with_quotes(lambda symbol, **kwargs: _bar(), quotes, tz_cache=cache))
    provider = YFinanceProvider(ProviderSection(symbols_map={"NEW": "NEW.PA", "OLD": "OLD.DE"}))

    assert provider.fetch_prices([], date(2026, 6, 1), date(2026, 6, 30)).ok
    assert cache.entries == {"OLD.DE": "Europe/Berlin", "NEW.PA": "Europe/Paris"}


def test_quote_currency_scales_pence_without_a_fast_info_call(monkeypatch) -> None:
    pence = pd.DataFrame(
        {"Open": [4900.0], "High": [5100.0], "Low": [4800.0], "Close": [5000.0],
         "Adj Close": [5000.0], "Dividends": [25.0], "Stock Splits": [0.0]},
        index=pd.to_datetime(["2026-06-25"]),
    )
    tickers: list[str] = []
    yahoo = _yahoo_with_quotes(lambda symbol, **kwargs: pence, [{"symbol": "UK.L", "currency": "GBp"}],
                               Ticker=lambda symbol, **kwargs: tickers.append(symbol))
    monkeypatch.setitem(sys.modules, "yfinance", yahoo)
    provider = YFinanceProvider(ProviderSection(symbols_map={"UK": "UK.L"}), instrument_metadata={"UK": {"currency": "GBp"}})

    result = provider.fetch_prices(["UK"], date(2026, 6, 1), date(2026, 6, 30))

    assert result.ok, result.message
    assert result.data.iloc[0][["close", "dividends", "currency"]].tolist() == [50.0, 0.25, "GBP"]
    assert tickers == []


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []
        self._lock = threading.Lock()

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        with self._lock:
            self.sleeps.append(seconds)
            self.now += seconds


class _FakeHttp:
    """Answers HTTP 429 for each URL in ``blocked`` (as often as listed), else 200; records clock time per send."""

    def __init__(self, clock: _FakeClock, blocked: list[str]) -> None:
        self.clock, self.blocked, self.sent = clock, list(blocked), []

    def request(self, method: str, url: str, **kwargs):
        self.sent.append((url, self.clock()))
        if url in self.blocked:
            self.blocked.remove(url)
            return SimpleNamespace(status_code=429)
        return SimpleNamespace(status_code=200)

    def get(self, url: str, **kwargs):
        return self.request("GET", url, **kwargs)


def test_pacer_spaces_calls_at_its_rate_across_threads() -> None:
    from etf_cockpit.data import yfinance_provider as yp

    clock = _FakeClock()
    http = yp._paced(_FakeHttp(clock, []), yp.YahooPacer(8.0, clock=clock, sleep=clock.sleep))
    threads = [threading.Thread(target=lambda: [http.get(f"u{i}") for i in range(5)]) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    times = sorted(sent for _, sent in http.sent)
    assert len(times) == 15
    assert min(b - a for a, b in zip(times, times[1:])) >= 1 / 8 - 1e-9


def test_one_429_pauses_every_thread_lowers_the_rate_and_resends_the_call() -> None:
    from etf_cockpit.data import yfinance_provider as yp

    clock = _FakeClock()
    pacer = yp.YahooPacer(8.0, clock=clock, sleep=clock.sleep)
    fake = _FakeHttp(clock, ["A"])
    http = yp._paced(fake, pacer)
    in_flight = pacer.acquire()  # a call of another thread, sent before the block, that also gets a 429

    assert http.get("A").status_code == 200
    pacer.blocked(in_flight)  # the same block: no second pause, no second rate step
    other_thread: list[float] = []
    worker = threading.Thread(target=lambda: other_thread.append(pacer.acquire()))
    worker.start()
    worker.join()

    assert [url for url, _ in fake.sent] == ["A", "A"]
    assert fake.sent[1][1] >= fake.sent[0][1] + 70.0
    assert other_thread[0] >= fake.sent[0][1] + 70.0
    assert pacer.rate == 7.0 and pacer.blocks == 1


def test_four_blocks_fail_the_remaining_symbols_instead_of_empty(monkeypatch) -> None:
    from etf_cockpit.data import yfinance_provider as yp

    clock = _FakeClock()
    pacer = yp.YahooPacer(8.0, clock=clock, sleep=clock.sleep)
    fake = _FakeHttp(clock, ["history"] * 99)
    monkeypatch.setattr(yp, "_PACER", pacer)

    def download(symbol: str, session, **kwargs):
        try:  # yfinance hides every request error behind an empty frame
            session.get("history")
        except Exception:
            return pd.DataFrame()
        return _bar()

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(download=download))
    provider = YFinanceProvider(ProviderSection(symbols_map={"A": "A.DE", "B": "B.DE", "C": "C.DE"}),
                                session=yp._paced(fake, pacer), retry_cooldown_seconds=0)

    result = provider.fetch_prices([], date(2026, 6, 1), date(2026, 6, 30))

    assert result.status == "error" and result.data is None
    for etf_id in ("A", "B", "C"):
        assert f"{etf_id}/{etf_id}.DE: YahooRateLimited" in result.message
    assert "no rows returned" not in result.message
    # 4 workers share the pacer: calls in flight when a block starts count as that block, not as new ones.
    assert pacer.blocks == 4 and pacer.rate == 4.0
    assert 4 <= len(fake.sent) <= 4 * 4  # at most one call per worker per block, none after the 4th
