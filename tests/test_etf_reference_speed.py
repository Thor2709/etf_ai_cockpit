from __future__ import annotations

import random
import sys
import threading
import time
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_cockpit.core.config import ProviderSection
from etf_cockpit.data.reference_data import validate_reference_dataset
from etf_cockpit.data.yfinance_provider import YFinanceProvider

SYMBOLS = {f"E{index}": f"E{index}.DE" for index in range(8)}


def _summary(symbol: str) -> dict[str, object]:
    return {
        "quoteType": {"quoteType": "ETF", "longName": f"Fund {symbol}", "shortName": "short"},
        "summaryDetail": {"currency": "EUR", "totalAssets": 1_000, "yield": 0.01},
        "defaultKeyStatistics": {"fundFamily": None, "category": "Global"},
        "price": {"currency": "EUR", "quoteType": "ETF", "longName": f"Fund {symbol}"},
        "fundProfile": {"family": "Issuer", "feesExpensesInvestment": {"annualReportExpenseRatio": 0.002}},
    }


class _Ticker:
    log: list[tuple[str, str]] = []
    lock = threading.Lock()

    def __init__(self, symbol: str, payload: dict[str, object] | None = None) -> None:
        self.symbol = symbol
        self.payload = _summary(symbol) if payload is None else payload
        self._data = SimpleNamespace(get_raw_json=self._get_raw_json)

    def _get_raw_json(self, url: str, params: dict[str, str]) -> dict[str, object]:
        time.sleep(random.uniform(0, 0.02))  # completion order differs from request order
        with self.lock:
            self.log.append(("quoteSummary", params["modules"]))
        if not self.payload:
            raise ValueError("404 Not Found")
        return {"quoteSummary": {"result": [self.payload]}}

    @property
    def fast_info(self) -> SimpleNamespace:
        with self.lock:
            self.log.append(("fast_info", self.symbol))
        return SimpleNamespace(currency="USD", quote_type="EQUITY")

    @property
    def funds_data(self) -> SimpleNamespace:
        with self.lock:
            self.log.append(("funds_data", self.symbol))
        holdings = pd.DataFrame({"Name": ["Apple"], "Holding Percent": [0.05]}, index=pd.Index(["AAPL"], name="Symbol"))
        return SimpleNamespace(top_holdings=holdings)


def _install(monkeypatch, factory=_Ticker) -> list[tuple[str, str]]:
    _Ticker.log = []
    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(Ticker=factory))
    return _Ticker.log


def test_metadata_is_one_quote_summary_request_per_symbol_in_config_order(monkeypatch) -> None:
    log = _install(monkeypatch)

    result = YFinanceProvider(ProviderSection(symbols_map=SYMBOLS)).fetch_etf_metadata([])

    assert result.ok and result.data is not None
    assert log == [("quoteSummary", "quoteType,summaryDetail,defaultKeyStatistics,price,fundProfile")] * len(SYMBOLS)
    assert result.data["etf_id"].tolist() == list(SYMBOLS)
    row = result.data.iloc[0].to_dict()
    assert {key: row[key] for key in ("name", "currency", "quote_type", "provider", "ter", "ter_source", "total_assets", "yield", "category")} == {
        "name": "Fund E0.DE", "currency": "EUR", "quote_type": "ETF", "provider": "Issuer", "ter": 0.002,
        "ter_source": "provider_own_column", "total_assets": 1_000, "yield": 0.01, "category": "Global",
    }


def test_fast_info_is_read_only_when_quote_summary_has_no_answer(monkeypatch) -> None:
    log = _install(monkeypatch, lambda symbol: _Ticker(symbol, payload={}))

    result = YFinanceProvider(ProviderSection(symbols_map={"E0": "E0.DE"}), instrument_metadata={"E0": {"name": "Configured"}}).fetch_etf_metadata([])

    assert result.ok and result.data is not None
    assert log == [("quoteSummary", "quoteType,summaryDetail,defaultKeyStatistics,price,fundProfile"), ("fast_info", "E0.DE")]
    row = result.data.iloc[0]
    assert (row["name"], row["currency"], row["quote_type"], row["provider"], row["ter_source"]) == ("Configured", "USD", "EQUITY", "Yahoo Finance", "unavailable")


def test_holdings_skip_configured_stocks_and_keep_order(monkeypatch) -> None:
    log = _install(monkeypatch)
    metadata = {etf_id: {"instrument_type": "stock" if etf_id == "E1" else "etf"} for etf_id in SYMBOLS}

    result = YFinanceProvider(ProviderSection(symbols_map=SYMBOLS), instrument_metadata=metadata).fetch_etf_holdings([])

    assert result.ok and result.data is not None
    assert sorted(symbol for kind, symbol in log if kind == "funds_data") == sorted(v for k, v in SYMBOLS.items() if k != "E1")
    assert result.data["etf_id"].tolist() == [etf_id for etf_id in SYMBOLS if etf_id != "E1"]


def test_failed_symbol_keeps_error_text_and_rejects_the_partial_set(monkeypatch) -> None:
    def factory(symbol: str) -> _Ticker:
        if symbol == "E3.DE":
            raise ValueError("404 Not Found")
        return _Ticker(symbol)

    _install(monkeypatch, factory)
    provider = YFinanceProvider(ProviderSection(symbols_map=SYMBOLS))

    metadata = provider.fetch_etf_metadata([])
    holdings = provider.fetch_etf_holdings([])

    for result, dataset in ((metadata, "metadata"), (holdings, "holdings")):
        assert result.status == "error"
        assert result.message.startswith(f"Partial {dataset} refresh rejected")
        assert result.message.endswith("E3/E3.DE: [not_found] ValueError: 404 Not Found")
        assert result.data is not None and result.data["etf_id"].tolist() == [etf_id for etf_id in SYMBOLS if etf_id != "E3"]


# --- W2: ETF metadata from the batched v7 quote; quoteSummary only for a fund family and category not stored ----------


def _quote_record(symbol: str, kind: str = "ETF", **fields: object) -> dict[str, object]:
    record = {"symbol": symbol, "quoteType": kind, "longName": f"Fund {symbol}", "currency": "EUR", "regularMarketPrice": 1.0}
    if kind == "ETF":
        record.update(netExpenseRatio=0.51, dividendYield=3.85, netAssets=2_425_146_880.0)
    return {**record, **fields}


def _install_quotes(monkeypatch, records: dict[str, dict], *, failing_batch: int | None = None, factory=_Ticker) -> list[tuple[str, str]]:
    log = _install(monkeypatch)

    class BatchData:
        def __init__(self, session=None) -> None:
            pass

        def get_raw_json(self, url, params, timeout=30):
            log.append(("quote", str(len(params["symbols"].split(",")))))
            if sum(kind == "quote" for kind, _ in log) == failing_batch:
                raise OSError("offline")
            return {"quoteResponse": {"result": [records[s] for s in params["symbols"].split(",") if s in records], "error": None}}

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(Ticker=factory, data=SimpleNamespace(YfData=BatchData)))
    return log


def test_metadata_is_one_quote_request_per_500_symbols_and_quote_summary_only_for_funds_without_a_stored_profile(monkeypatch) -> None:
    symbols = {**{f"S{index}": f"S{index}.DE" for index in range(600)}, **SYMBOLS}
    records = {symbol: _quote_record(symbol, "EQUITY" if etf_id.startswith("S") else "ETF") for etf_id, symbol in symbols.items()}
    log = _install_quotes(monkeypatch, records)
    stored = {etf_id: {"provider": "Stored Issuer", "category": "Stored"} for etf_id in list(SYMBOLS)[:5]}

    result = YFinanceProvider(ProviderSection(symbols_map=symbols)).fetch_etf_metadata([], profiles=stored)

    assert result.ok and result.data["etf_id"].tolist() == list(symbols)
    assert [kind for kind, _ in log].count("quote") == 2 and log.count(("quoteSummary", "quoteType,summaryDetail,defaultKeyStatistics,price,fundProfile")) == 3
    rows = result.data.set_index("etf_id")
    assert (rows.loc["E0", "provider"], rows.loc["E0", "category"]) == ("Stored Issuer", "Stored")
    assert (rows.loc["E7", "provider"], rows.loc["E7", "category"]) == ("Issuer", "Global")  # read: no stored profile
    assert (rows.loc["S0", "provider"], rows.loc["S0", "category"], rows.loc["S0", "quote_type"]) == ("Yahoo Finance", "", "EQUITY")


def test_a_failed_quote_batch_reads_quote_summary_for_its_symbols_only(monkeypatch) -> None:
    symbols = {f"S{index}": f"S{index}.DE" for index in range(501)}
    log = _install_quotes(monkeypatch, {symbol: _quote_record(symbol, "EQUITY") for symbol in symbols.values()}, failing_batch=2)

    result = YFinanceProvider(ProviderSection(symbols_map=symbols)).fetch_etf_metadata([])

    assert result.ok and len(result.data) == 501
    assert [kind for kind, _ in log].count("quote") == 2 and [kind for kind, _ in log].count("quoteSummary") == 1


def test_quote_fee_and_yield_in_percent_become_fractions_and_a_missing_fee_stays_missing(monkeypatch) -> None:
    records = {"E0.DE": _quote_record("E0.DE"), "E1.DE": _quote_record("E1.DE", netExpenseRatio=None, dividendYield=None, netAssets=None)}
    _install_quotes(monkeypatch, records)
    profiles = {"E0": {"provider": "Issuer", "category": ""}, "E1": {"provider": "Issuer", "category": ""}}

    rows = YFinanceProvider(ProviderSection(symbols_map={"E0": "E0.DE", "E1": "E1.DE"})).fetch_etf_metadata([], profiles=profiles).data.set_index("etf_id")

    assert rows.loc["E0", "ter"] == pytest.approx(0.0051) and rows.loc["E0", "yield"] == pytest.approx(0.0385)
    assert (rows.loc["E0", "total_assets"], rows.loc["E0", "ter_source"], rows.loc["E0", "name"]) == (2_425_146_880.0, "provider_own_column", "Fund E0.DE")
    assert pd.isna(rows.loc["E1", "ter"]) and pd.isna(rows.loc["E1", "yield"]) and pd.isna(rows.loc["E1", "total_assets"])
    assert rows.loc["E1", "ter_source"] == "unavailable"


def test_a_bad_quote_row_is_rejected_alone_and_the_rest_commits(monkeypatch) -> None:
    records = {symbol: _quote_record(symbol) for symbol in SYMBOLS.values()}
    records["E3.DE"]["netAssets"] = -5.0
    _install_quotes(monkeypatch, records)

    result = YFinanceProvider(ProviderSection(symbols_map=SYMBOLS)).fetch_etf_metadata([], profiles={etf_id: {} for etf_id in SYMBOLS})

    assert result.data["etf_id"].tolist() == [etf_id for etf_id in SYMBOLS if etf_id != "E3"]
    assert "E3/E3.DE" in result.message
    validation = validate_reference_dataset(result.data, "etf_metadata", known_etfs=list(SYMBOLS))
    assert validation.ok and len(validation.frame) == len(SYMBOLS) - 1


def test_a_failed_quote_summary_is_no_answer_family_and_category_stay_missing_and_the_stored_values_stay(monkeypatch) -> None:
    summary_request = ("quoteSummary", "quoteType,summaryDetail,defaultKeyStatistics,price,fundProfile")
    log = _install_quotes(monkeypatch, {"E0.DE": _quote_record("E0.DE")}, factory=lambda symbol: _Ticker(symbol, payload={}))  # quoteSummary fails
    provider = YFinanceProvider(ProviderSection(symbols_map={"E0": "E0.DE"}))

    row = provider.fetch_etf_metadata([]).data.iloc[0]  # nothing stored: the family and category stay missing, the quote fields are kept

    assert log.count(summary_request) == 1 and pd.isna(row["provider"]) and pd.isna(row["category"])
    assert (row["name"], row["total_assets"]) == ("Fund E0.DE", 2_425_146_880.0) and row["ter"] == pytest.approx(0.0051)

    stored = {"E0": {"provider": "Stored Issuer", "category": "Stored"}}
    row = provider.fetch_etf_metadata([], profiles=stored, ask={"E0"}).data.iloc[0]  # the rotation week: asked, no answer, the stored values stay

    assert log.count(summary_request) == 2 and (row["provider"], row["category"]) == ("Stored Issuer", "Stored")
    row = provider.fetch_etf_metadata([], profiles=stored).data.iloc[0]  # outside it: not asked at all

    assert log.count(summary_request) == 2 and (row["provider"], row["category"]) == ("Stored Issuer", "Stored")
