from __future__ import annotations

import re
import threading
import time
from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from etf_cockpit.core.config import AppConfig, ETFConfig, ProviderSection
from etf_cockpit.core.paths import RAW_DIR as RAW_DIR
from etf_cockpit.core.session_log import redact_text
from etf_cockpit.core.values import dict_or_empty as _safe_dict, years_before
from etf_cockpit.data.fx_data import MINOR_UNIT_MAJOR_CURRENCY, stamp_fx_availability
from etf_cockpit.data.providers import DataProvider, PriceProvider, ProviderResult
from etf_cockpit.data.provenance import metadata_from_frame
from etf_cockpit.data.retrieval_batch import BatchRetriever, provider_rate_limiter
from etf_cockpit.data.universe_store import support_decision


YAHOO_SUFFIX_BY_EXCHANGE = {
    "XETRA": ".DE",
    "XET": ".DE",
    "DEUTSCHE BOERSE": ".DE",
    "FRANKFURT": ".F",
    "EURONEXT AMSTERDAM": ".AS",
    "AMSTERDAM": ".AS",
    "EURONEXT PARIS": ".PA",
    "PARIS": ".PA",
    "BORSA ITALIANA": ".MI",
    "MILAN": ".MI",
    "LONDON": ".L",
    "LSE": ".L",
}

YAHOO_SYMBOL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._=-]{0,31}$")

_QUOTE_SUMMARY_URL = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/"
# One quoteSummary request replaces Ticker.info, fast_info and funds_data for a metadata row.
_METADATA_MODULES = "quoteType,summaryDetail,defaultKeyStatistics,price,fundProfile"


def classify_provider_error(error: object) -> str:
    """Error status of one Yahoo request: ``throttled`` | ``timeout`` | ``not_found`` | ``error``.

    Used so a 404, a throttle and a timeout are told apart in the per-table / per-symbol record
    instead of being swallowed into one generic failure.
    """

    text = f"{type(error).__name__} {error}".casefold() if isinstance(error, BaseException) else str(error).casefold()
    if "429" in text or "too many requests" in text or "rate limit" in text or "ratelimit" in text or "throttl" in text:
        return "throttled"
    if isinstance(error, TimeoutError) or "timeout" in text or "timed out" in text:
        return "timeout"
    if "404" in text or "not found" in text or "no data found" in text:
        return "not_found"
    return "error"


@dataclass(frozen=True)
class YahooSymbolValidation:
    instrument_id: str
    symbol: str
    status: str
    reason: str


class YFinanceProvider(DataProvider, PriceProvider):
    name = "yfinance"

    def __init__(
        self,
        section: ProviderSection | None = None,
        *,
        default_currency: str = "EUR",
        instrument_metadata: dict[str, dict[str, object]] | None = None,
        retrieval_root: Path | None = None,
        session: Any = None,
        retry_cooldown_seconds: float = 60.0,
    ):
        self.section = section or ProviderSection()
        self.retry_cooldown_seconds = retry_cooldown_seconds
        self.default_currency = default_currency
        self.instrument_metadata = instrument_metadata or {}
        self.retrieval_root = Path(retrieval_root) if retrieval_root is not None else None
        self.session = session
        # Instrument ids that always get their history call, whatever the quote says (live symbols the quote
        # does not know, renamed symbols). Set by the caller; empty by default.
        self.always_fetch: set[str] = set()
        # Instrument ids that get no history call (thin instruments not due today); never a failure. Set by the caller.
        self.skip_history: set[str] = set()

    @classmethod
    def from_config(cls, config: AppConfig) -> "YFinanceProvider":
        section = config.data_providers.section("prices")
        section = section.model_copy(update={"symbols_map": yfinance_symbol_map_from_config(config)})
        metadata = {
            etf.id: {
                "isin": etf.isin or "",
                "ticker": etf.ticker,
                "name": etf.name,
                "currency": etf.currency,
                "exchange": etf.exchange or "",
                "asset_class": etf.asset_class,
                "region": etf.region or "",
                "sector": etf.sector or "",
                "theme": etf.theme or "",
                "role": etf.role,
                "configured_ter": etf.ter,
                "leveraged": etf.leveraged,
                "inverse": etf.inverse,
                "instrument_type": etf.instrument_type,
            }
            for etf in config.universe.etfs
        }
        return cls(section, default_currency=config.targets.base_currency, instrument_metadata=metadata)

    def fetch_daily_prices(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        return self._download_one(symbol=symbol, etf_id=symbol, start_date=start, end_date=end, require_actions=True)

    def validate_symbol(self, symbol: str) -> bool:
        try:
            end = date.today()
            start = years_before(end, 1)
            # A listing probe does not publish prices or claim action evidence.
            return not self._download_one(symbol=symbol, etf_id=symbol, start_date=start, end_date=end).empty
        except YahooRateLimited:
            raise  # unknown, not "not listed"
        except Exception:
            return False

    def fetch_prices(self, symbols: list[str], start_date: date, end_date: date) -> ProviderResult:
        symbol_map = self._symbol_map(symbols)
        if not symbol_map:
            return ProviderResult(self.name, "prices", "unavailable", "No Yahoo Finance symbols were configured.")

        from io import BytesIO

        def encode_frame(frame: pd.DataFrame) -> bytes:
            return frame.to_json(orient="table", date_format="iso").encode("utf-8")

        def decode_frame(payload: bytes) -> pd.DataFrame:
            frame = pd.read_json(BytesIO(payload), orient="table")
            if "date" in frame.columns:
                frame["date"] = pd.to_datetime(frame["date"]).dt.date
            return frame

        if self.session is None:
            self.session = _new_session()
        # Yahoo's quote prices only symbols it knows: the others get no history call, unless the caller names them.
        quotes, unknown = _fetch_quotes(self.session, list(dict.fromkeys(symbol_map.values())))
        unknown -= {symbol_map[etf_id] for etf_id in self.always_fetch if etf_id in symbol_map}
        _seed_tz_cache(quotes)

        def download(yahoo_symbol: str) -> pd.DataFrame:
            return self._download_one(
                symbol=yahoo_symbol,
                etf_id=yahoo_symbol,
                start_date=start_date,
                end_date=end_date,
                require_actions=True,
                quote_currency=(quotes.get(yahoo_symbol) or {}).get("currency"),
            )

        retrieval_root = self.retrieval_root
        pacer = getattr(self.session, "yahoo_pacer", None)
        faults = pacer.faults if pacer is not None else 0
        retriever = BatchRetriever[pd.DataFrame](
            provider=self.name,
            cache_dir=(retrieval_root / "cache") if retrieval_root is not None else None,
            checkpoint_path=(retrieval_root / "checkpoint.json") if retrieval_root is not None else None,
            max_retries=0,
            adjusted=False,
            adapter_version="yfinance-download-v3-per-row-actions-evidenced",
            # The session's pacer bounds every Yahoo HTTP call (_PACER); 4 workers reach its 8 calls/s.
            workers=4,
            encode=encode_frame,
            decode=decode_frame,
            is_available=lambda frame: frame is not None and not frame.empty,
            # yf.download turns throttling and transport errors into an empty frame. On a paced session an empty
            # answer is retried only after a 429 block or a transport error in this run; without one it is final.
            unavailable_retry_passes=2,
            retry_cooldown_seconds=self.retry_cooldown_seconds,
            retry_unavailable=(lambda: pacer.faults > faults) if pacer is not None else None,
        )
        wanted = dict.fromkeys(symbol for etf_id, symbol in symbol_map.items() if etf_id not in self.skip_history)
        retrieval = retriever.retrieve(
            [symbol for symbol in wanted if symbol not in unknown],
            start=start_date,
            end=end_date,
            downloader=download,
        )
        values: dict[str, pd.DataFrame] = {}
        errors: list[str] = []
        for etf_id, yahoo_symbol in symbol_map.items():
            if etf_id in self.skip_history:
                continue
            if yahoo_symbol in unknown:
                errors.append(f"{etf_id}/{yahoo_symbol}: unknown to Yahoo quote")
                continue
            item = retrieval.symbols[yahoo_symbol]
            if item.status == "unavailable":
                errors.append(f"{etf_id}/{yahoo_symbol}: no rows returned")
            elif item.status == "failed":
                errors.append(redact_text(f"{etf_id}/{yahoo_symbol}: {item.error or 'retrieval failed'}"))
            elif item.status == "done" and item.value is not None:
                values[etf_id] = item.value
            else:
                errors.append(f"{etf_id}/{yahoo_symbol}: retrieval did not complete")
        del retrieval
        if not values:
            return ProviderResult(self.name, "prices", "error", "Yahoo Finance returned no usable price rows. " + "; ".join(errors))
        # Memory: frames are shallow copies concatenated in etf_id order, so the (stable) sort below is usually a
        # no-op and is skipped. Each row keeps the label it had in a concat in symbol_map order.
        offsets: dict[str, int] = {}
        total = 0
        for etf_id, value in values.items():
            offsets[etf_id] = total
            total += len(value)
        frames: list[pd.DataFrame] = []
        for etf_id in sorted(values):
            frame = values[etf_id].copy(deep=False)
            frame["etf_id"] = etf_id
            frame.index = pd.RangeIndex(offsets[etf_id], offsets[etf_id] + len(frame))
            frames.append(frame)
        del values
        dates_sorted = all(frame["date"].is_monotonic_increasing for frame in frames)
        data = pd.concat(frames)
        del frames
        if not dates_sorted:
            data = data.sort_values(["etf_id", "date"])
        latest = pd.to_datetime(data["date"]).max().date()
        metadata = metadata_from_frame(
            data,
            source_name=self.name,
            source_type="prices",
            as_of_date=latest,
            currency=_single_or_mixed(data.get("currency")),
            provider_or_manual_source="Yahoo Finance via yfinance",
            staleness_status="unknown",
            notes=("; ".join(errors) if errors else "Downloaded with yfinance; Yahoo data availability can vary by listing."),
        )
        message = f"Downloaded {len(data)} Yahoo Finance price rows for {data['etf_id'].nunique()} instruments."
        if errors:
            message = "Partial refresh rejected; no incomplete Yahoo Finance price set was committed. " + "; ".join(errors)
            return ProviderResult(self.name, "prices", "error", message, data, metadata)
        return ProviderResult(self.name, "prices", "ok", message, data, metadata)

    def fetch_fx(self, pairs: list[str], start_date: date, end_date: date) -> ProviderResult:
        if not pairs:
            return ProviderResult(self.name, "fx", "unavailable", "No FX pairs were requested.")
        frames: list[pd.DataFrame] = []
        errors: list[str] = []
        for pair in pairs:
            try:
                base, quote, yahoo_symbol = _normalise_fx_pair(pair)
                frame = self._download_one(symbol=yahoo_symbol, etf_id=pair.upper().replace("/", ""), start_date=start_date, end_date=end_date)
                if frame.empty:
                    errors.append(f"{pair}: no rows returned")
                    continue
                frames.append(
                    pd.DataFrame(
                        {
                            "as_of_date": pd.to_datetime(frame["date"]).dt.date,
                            "base_currency": base,
                            "quote_currency": quote,
                            "pair": f"{base}/{quote}",
                            "rate": pd.to_numeric(frame["adjusted_close"], errors="coerce"),
                            "source": self.name,
                            "provider_symbol": yahoo_symbol,
                        }
                    ).dropna(subset=["rate"])
                )
            except Exception as exc:
                errors.append(f"{pair}: [{classify_provider_error(exc)}] {type(exc).__name__}: {exc}")
        if not frames:
            return ProviderResult(self.name, "fx", "error", "Yahoo Finance returned no usable FX rows. " + "; ".join(errors))
        data = pd.concat(frames, ignore_index=True).sort_values(["pair", "as_of_date"])
        # Yahoo daily FX closes are unrevised: a backfill is available at its own close, with the real fetch time kept.
        data = stamp_fx_availability(data, ingested_at=datetime.now(timezone.utc))
        latest = pd.to_datetime(data["as_of_date"]).max().date()
        metadata = metadata_from_frame(
            data,
            source_name=self.name,
            source_type="fx",
            as_of_date=latest,
            currency="mixed",
            provider_or_manual_source="Yahoo Finance FX via yfinance",
            staleness_status="unknown",
            notes=("; ".join(errors) if errors else "Downloaded FX close series with yfinance."),
        )
        message = f"Downloaded {len(data)} Yahoo Finance FX rows for {data['pair'].nunique()} pairs."
        if errors:
            message = "Partial FX refresh rejected; no incomplete Yahoo Finance FX set was committed. " + "; ".join(errors)
            return ProviderResult(self.name, "fx", "error", message, data, metadata)
        return ProviderResult(self.name, "fx", "ok", message, data, metadata)

    def fetch_etf_metadata(self, isins: list[str], *, profiles: dict[str, dict[str, object]] | None = None,
                           ask: Collection[str] = ()) -> ProviderResult:
        """One row per symbol from the batched v7 quote (lever W2); a symbol without a quote record (failed batch or no
        record) reads quoteSummary as before. Fund family and category are not in the quote: they come from ``profiles``
        (the stored values, per etf_id) or else from one quoteSummary request, also for the etf_ids in ``ask``. A failed
        or empty quoteSummary is no answer: the stored values stay, else family and category stay missing."""
        symbol_map = self._symbol_map(isins)
        if not symbol_map:
            return ProviderResult(self.name, "etf_metadata", "unavailable", "No Yahoo Finance symbols were configured.")
        if self.session is None:
            self.session = _new_session()
        quotes = _quote_records(self.session, list(dict.fromkeys(symbol_map.values())))
        profiles = profiles or {}
        results: dict[str, tuple[Any, Exception | None]] = {}
        requests: dict[str, str] = {}  # the symbols that still send a quoteSummary request, under the shared limiter
        for etf_id, yahoo_symbol in symbol_map.items():
            quote = quotes.get(yahoo_symbol)
            if quote is None or (str(quote.get("quoteType")).upper() in _FUND_TYPES and (etf_id not in profiles or etf_id in ask)):
                requests[etf_id] = yahoo_symbol
                continue
            try:
                results[etf_id] = (self._quote_metadata_row(etf_id, yahoo_symbol, quote, profiles.get(etf_id, {})), None)
            except Exception as exc:
                results[etf_id] = (None, exc)

        def read(etf_id: str, yahoo_symbol: str) -> dict[str, object]:
            quote = quotes.get(yahoo_symbol)
            if quote is None:
                return self._metadata_row(etf_id, yahoo_symbol)
            return self._quote_metadata_row(etf_id, yahoo_symbol, quote, None, profiles.get(etf_id))

        results.update((etf_id, result) for (etf_id, _symbol), result in self._per_symbol(requests, read))
        rows: list[dict[str, object]] = []
        errors: list[str] = []
        for etf_id, yahoo_symbol in symbol_map.items():
            row, exc = results[etf_id]
            if exc is None:
                rows.append(row)
            else:
                errors.append(redact_text(f"{etf_id}/{yahoo_symbol}: [{classify_provider_error(exc)}] {type(exc).__name__}: {exc}"))
        if not rows:
            return ProviderResult(self.name, "etf_metadata", "error", "Yahoo Finance returned no usable metadata. " + "; ".join(errors))
        data = pd.DataFrame(rows)
        metadata = metadata_from_frame(
            data,
            source_name=self.name,
            source_type="etf_metadata",
            as_of_date=date.today(),
            currency=_single_or_mixed(data.get("currency")),
            provider_or_manual_source="Yahoo Finance Ticker/funds_data via yfinance",
            staleness_status="unknown",
            notes=(
                "Yahoo does not expose issuer factsheet source dates consistently; as_of_date is retrieval date. "
                + ("Partial errors: " + "; ".join(errors) if errors else "")
            ).strip(),
        )
        message = f"Downloaded Yahoo Finance metadata for {len(data)} instruments."
        if errors:
            message = "Partial metadata refresh rejected; no incomplete Yahoo Finance metadata set was committed. " + "; ".join(errors)
            return ProviderResult(self.name, "etf_metadata", "error", message, data, metadata)
        return ProviderResult(self.name, "etf_metadata", "ok", message, data, metadata)

    def fetch_etf_holdings(self, isins: list[str]) -> ProviderResult:
        symbol_map = self._symbol_map(isins)
        if not symbol_map:
            return ProviderResult(self.name, "etf_holdings", "unavailable", "No Yahoo Finance symbols were configured.")
        rows: list[dict[str, object]] = []
        errors: list[str] = []
        # Yahoo has no fund holdings for a stock (its quoteSummary has no topHoldings module).
        funds = {
            etf_id: yahoo_symbol
            for etf_id, yahoo_symbol in symbol_map.items()
            if self.instrument_metadata.get(etf_id, {}).get("instrument_type") != "stock"
        }
        for (etf_id, yahoo_symbol), (holdings, exc) in self._per_symbol(funds, self._top_holding_rows):
            if exc is None:
                rows.extend(holdings)
            else:
                errors.append(f"{etf_id}/{yahoo_symbol}: [{classify_provider_error(exc)}] {type(exc).__name__}: {exc}")
        if not rows:
            return ProviderResult(
                self.name,
                "etf_holdings",
                "unavailable",
                "Yahoo Finance exposed no top-holdings rows for the configured instruments. " + "; ".join(errors),
            )
        data = pd.DataFrame(rows)
        metadata = metadata_from_frame(
            data,
            source_name=self.name,
            source_type="etf_holdings",
            as_of_date=date.today(),
            currency=_single_or_mixed(data.get("currency")),
            provider_or_manual_source="Yahoo Finance funds_data.top_holdings via yfinance",
            staleness_status="unknown",
            notes=(
                "Yahoo top holdings are partial when Yahoo exposes only the largest positions; as_of_date is retrieval date. "
                + ("Partial errors: " + "; ".join(errors) if errors else "")
            ).strip(),
        )
        message = f"Downloaded {len(data)} Yahoo Finance top-holdings rows for {data['etf_id'].nunique()} instruments."
        if errors:
            message = "Partial holdings refresh rejected; no incomplete Yahoo Finance holdings set was committed. " + "; ".join(errors)
            return ProviderResult(self.name, "etf_holdings", "error", message, data, metadata)
        return ProviderResult(self.name, "etf_holdings", "ok", message, data, metadata)

    def _symbol_map(self, symbols: list[str]) -> dict[str, str]:
        configured = {str(k): str(v) for k, v in self.section.symbols_map.items() if str(v).strip()}
        if configured:
            requested = {str(symbol).strip() for symbol in symbols if str(symbol).strip()}
            if requested:
                return {
                    instrument_id: yahoo_symbol
                    for instrument_id, yahoo_symbol in configured.items()
                    if instrument_id in requested or yahoo_symbol in requested
                }
            return configured
        return {symbol: symbol for symbol in symbols if symbol}

    def _download_one(self, *, symbol: str, etf_id: str, start_date: date, end_date: date,
                      require_actions: bool = False, quote_currency: str | None = None) -> pd.DataFrame:
        yf = _import_yfinance()
        frame = yf.download(
            symbol,
            start=start_date.isoformat(),
            end=end_date.isoformat(),
            auto_adjust=False,
            actions=True,
            progress=False,
            threads=False,
            group_by="column",
            **({"session": self.session} if self.session is not None else {}),
        )
        if frame is None or frame.empty:
            if _PACER.exhausted:
                # yf.download hides the refused request as an empty frame: a failure, never "no rows".
                raise YahooRateLimited(f"Yahoo blocked this IP {_PACER.max_blocks} times")
            return pd.DataFrame()
        frame = _flatten_download_frame(frame)
        if require_actions and not {"Dividends", "Stock Splits"} <= set(frame.columns):
            raise ValueError("corporate_action_columns_missing")
        required = {"Open", "High", "Low", "Close"}
        missing = required - set(frame.columns)
        if missing:
            raise ValueError(f"Yahoo result missing columns: {sorted(missing)}")
        out = pd.DataFrame(
            {
                "date": pd.to_datetime(frame.index).date,
                "etf_id": etf_id,
                "open": pd.to_numeric(frame["Open"], errors="coerce"),
                "high": pd.to_numeric(frame["High"], errors="coerce"),
                "low": pd.to_numeric(frame["Low"], errors="coerce"),
                "close": pd.to_numeric(frame["Close"], errors="coerce"),
                "adjusted_close": pd.to_numeric(frame.get("Adj Close", frame["Close"]), errors="coerce"),
                "volume": _numeric_frame_column(frame, "Volume", default=float("nan"), fill=False),
                "currency": self._quote_currency(symbol, etf_id),
                "provider_symbol": symbol,
                "source": self.name,
                "is_adjusted": "Adj Close" in frame.columns,
                "dividends": _numeric_frame_column(frame, "Dividends", default=0.0, fill=not require_actions),
                "stock_splits": _numeric_frame_column(frame, "Stock Splits", default=0.0, fill=not require_actions),
                "capital_gains": _numeric_frame_column(frame, "Capital Gains", default=0.0),
            }
        )
        # Per-row action evidence: the download asked for actions and returned this row's dividends and splits.
        out["actions_evidenced"] = require_actions & out["dividends"].notna() & out["stock_splits"].notna()
        # Yahoo serves the latest session unfinished (no close yet): that row is not a completed bar, so it is dropped.
        # Any other missing adjusted close still rejects the instrument.
        unfinished = out["close"].isna() & out["adjusted_close"].isna()
        if not out.empty and unfinished.iloc[-1]:
            out = out.iloc[:-1]
        if require_actions and out["adjusted_close"].isna().any():
            raise ValueError("Adjusted close is missing or non-positive.")
        if not require_actions:
            out = out.dropna(subset=["open", "high", "low", "close", "adjusted_close"])
        major_currency = _major_currency_for_minor_quote(yf, symbol, session=self.session, quote_currency=quote_currency)
        if major_currency is not None:
            for column in ("open", "high", "low", "close", "adjusted_close", "dividends", "capital_gains"):
                out[column] = out[column] / 100.0
            out["currency"] = major_currency
        return out

    def _quote_currency(self, symbol: str, etf_id: str) -> str | None:
        metadata = self.instrument_metadata.get(etf_id, {})
        currency = metadata.get("currency")
        if currency is None:
            configured_symbols = self._symbol_map(list(self.section.symbols_map))
            matches = [key for key, value in configured_symbols.items() if value == symbol]
            currencies = {
                str(self.instrument_metadata[key]["currency"])
                for key in matches
                if key in self.instrument_metadata and self.instrument_metadata[key].get("currency")
            }
            if len(currencies) == 1:
                currency = currencies.pop()
        return str(currency) if currency is not None and str(currency).strip() else None

    def _per_symbol(self, symbol_map: dict[str, str], read: Any) -> list[tuple[tuple[str, str], tuple[Any, Exception | None]]]:
        """``read(etf_id, yahoo_symbol)`` per symbol on 4 workers under the shared Yahoo limiter.

        yfinance sends every Ticker request through its one process-wide session (``YfData``).
        Results keep the ``symbol_map`` order; an error is returned in place of the value."""
        limiter = provider_rate_limiter(self.name, max_calls_per_window=600, window_seconds=60.0)

        def one(item: tuple[str, str]) -> tuple[Any, Exception | None]:
            limiter.acquire()
            try:
                return read(*item), None
            except Exception as exc:
                return None, exc

        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(zip(symbol_map.items(), pool.map(one, symbol_map.items())))

    def _ticker(self, symbol: str) -> Any:
        return _import_yfinance().Ticker(symbol)

    def _metadata_row(self, etf_id: str, yahoo_symbol: str) -> dict[str, object]:
        ticker = self._ticker(yahoo_symbol)
        summary = _quote_summary(ticker, yahoo_symbol)
        # Ticker.info merges these modules in the order Yahoo returns them: later modules win, nulls are dropped.
        info: dict[str, object] = {}
        for module in ("summaryDetail", "defaultKeyStatistics", "quoteType", "price"):
            info.update(
                {key: value.replace("\xa0", " ") if isinstance(value, str) else value
                 for key, value in _safe_dict(summary.get(module)).items() if value is not None}
            )
        fast_info: dict[str, object] = {}
        if not (info.get("currency") and info.get("quoteType")):
            # Only without these quoteSummary fields: fast_info reads them from the chart metadata.
            fast = _safe_getattr(ticker, "fast_info", None)
            fast_info = {"currency": _safe_getattr(fast, "currency", None), "quoteType": _safe_getattr(fast, "quote_type", None)}
        fund_overview = _safe_dict(summary.get("fundProfile"))
        configured = self.instrument_metadata.get(etf_id, {})
        # Only the fund's own fees count; feesExpensesInvestmentCat is the peer-group average.
        ter = _safe_float(_safe_dict(fund_overview.get("feesExpensesInvestment")).get("annualReportExpenseRatio"))
        return {
            "as_of_date": date.today(),
            "etf_id": etf_id,
            "isin": configured.get("isin", ""),
            "ticker": configured.get("ticker") or yahoo_symbol,
            "provider_symbol": yahoo_symbol,
            "name": info.get("longName") or info.get("shortName") or configured.get("name", ""),
            "currency": info.get("currency") or fast_info.get("currency") or configured.get("currency") or self.default_currency,
            "ter": ter if ter is not None else configured.get("configured_ter"),
            "ter_source": "provider_own_column" if ter is not None else "configured" if configured.get("configured_ter") is not None else "unavailable",
            "provider": info.get("fundFamily") or fund_overview.get("family") or "Yahoo Finance",
            "factsheet_url": "",
            "quote_type": info.get("quoteType") or fast_info.get("quoteType") or fund_overview.get("legalType") or "",
            "total_assets": info.get("totalAssets"),
            "yield": info.get("yield"),
            "category": info.get("category") or fund_overview.get("categoryName") or "",
            "source": self.name,
        }

    def _quote_metadata_row(self, etf_id: str, yahoo_symbol: str, quote: dict, profile: dict[str, object] | None,
                            stored: dict[str, object] | None = None) -> dict[str, object]:
        """``_metadata_row`` from a v7 quote record. The quote gives fee and yield in percent (``netExpenseRatio`` 0.51,
        ``dividendYield`` 3.85; quoteSummary 0.0051, 0.0385), fund size as ``netAssets`` (quoteSummary ``totalAssets``).
        ``profile``: stored family and category; None reads them with one quoteSummary request, and without an answer
        keeps ``stored`` (the stored profile, if any), else leaves family and category missing (None). A row with a
        negative or non-finite size is rejected (this instrument only); a field the quote lacks stays missing."""
        info = {key: value.replace("\xa0", " ") if isinstance(value, str) else value for key, value in quote.items() if value is not None}
        fund = str(info.get("quoteType")).upper() in _FUND_TYPES
        unanswered = False
        if profile is None:
            summary = _quote_summary(self._ticker(yahoo_symbol), yahoo_symbol)
            fund_overview = _safe_dict(summary.get("fundProfile"))
            details = {**_safe_dict(summary.get("summaryDetail")), **_safe_dict(summary.get("defaultKeyStatistics"))}
            profile = {"provider": details.get("fundFamily") or fund_overview.get("family"),
                       "category": details.get("category") or fund_overview.get("categoryName")}
            if not summary:
                profile, unanswered = stored or {}, not stored
        total_assets = _safe_float(info.get("netAssets"))
        if info.get("netAssets") is not None and (total_assets is None or not 0 <= total_assets < float("inf")):
            raise ValueError(f"quote netAssets not usable: {info.get('netAssets')!r}")
        ter = _safe_float(info.get("netExpenseRatio"))
        dividend_yield = _safe_float(info.get("dividendYield")) if fund else None
        configured = self.instrument_metadata.get(etf_id, {})
        return {
            "as_of_date": date.today(),
            "etf_id": etf_id,
            "isin": configured.get("isin", ""),
            "ticker": configured.get("ticker") or yahoo_symbol,
            "provider_symbol": yahoo_symbol,
            "name": info.get("longName") or info.get("shortName") or configured.get("name", ""),
            "currency": info.get("currency") or configured.get("currency") or self.default_currency,
            "ter": ter / 100 if ter is not None else configured.get("configured_ter"),
            "ter_source": "provider_own_column" if ter is not None else "configured" if configured.get("configured_ter") is not None else "unavailable",
            "provider": None if unanswered else profile.get("provider") or "Yahoo Finance",
            "factsheet_url": "",
            "quote_type": info.get("quoteType") or "",
            "total_assets": total_assets,
            "yield": dividend_yield / 100 if dividend_yield is not None else None,
            "category": None if unanswered else profile.get("category") or "",
            "source": self.name,
        }

    def _top_holding_rows(self, etf_id: str, yahoo_symbol: str) -> list[dict[str, object]]:
        ticker = self._ticker(yahoo_symbol)
        funds_data = _safe_getattr(ticker, "funds_data", None)
        top_holdings = _safe_dataframe(_safe_getattr(funds_data, "top_holdings", pd.DataFrame()))
        if top_holdings.empty or "Holding Percent" not in top_holdings.columns:
            return []
        rows: list[dict[str, object]] = []
        configured = self.instrument_metadata.get(etf_id, {})
        for holding_id, row in top_holdings.iterrows():
            holding_name = str(row.get("Name", "")).strip()
            weight = _safe_float(row.get("Holding Percent"))
            if not holding_name or weight is None:
                continue
            rows.append(
                {
                    "as_of_date": date.today(),
                    "etf_id": etf_id,
                    "holding_name": holding_name,
                    "holding_id": str(holding_id),
                    "weight": weight,
                    "currency": "",
                    "region": configured.get("region", ""),
                    "sector": "",
                    "source": "yfinance_top_holdings",
                    "provider_symbol": yahoo_symbol,
                }
            )
        return rows


def _quote_summary(ticker: Any, symbol: str) -> dict[str, object]:
    """The metadata quoteSummary modules in one request; {} when Yahoo gives no answer."""
    try:
        params = {"modules": _METADATA_MODULES, "corsDomain": "finance.yahoo.com", "formatted": "false", "symbol": symbol}
        return _safe_dict(ticker._data.get_raw_json(_QUOTE_SUMMARY_URL + symbol, params=params)["quoteSummary"]["result"][0])
    except Exception:
        return {}


class YahooRateLimited(RuntimeError):
    """Yahoo refused this IP too often in one run; the call was not sent."""


class YahooPacer:
    """Spaces every Yahoo HTTP call of the process at ``rate`` calls/s, for all threads.

    Measured 2026-12-11: Yahoo allows about 9.2 calls/s per IP over all endpoints and answers HTTP 429
    for 60-70 s when the budget is spent. A block stops every call for ``pause_seconds`` and lowers the
    rate by 1 call/s (floor 1). After ``max_blocks`` blocks no call is sent any more. Rate and block count
    go back to the start when the last block is more than ``reset_seconds`` ago.
    """

    def __init__(self, rate: float = 8.0, *, pause_seconds: float = 70.0, max_blocks: int = 4,
                 reset_seconds: float = 600.0,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        self.start_rate, self.pause_seconds, self.max_blocks = rate, pause_seconds, max_blocks
        self.reset_seconds, self.clock, self.sleep = reset_seconds, clock, sleep
        self.rate, self.blocks = rate, 0
        self.faults = 0  # _faulty answers, HTTP 429 and transport errors since start; never reset
        self._lock = threading.Lock()
        self._next = self._block_start = self._pause_until = float("-inf")

    def _expire(self) -> None:
        """Call with the lock held."""
        if self.blocks and self.clock() - self._block_start > self.reset_seconds:
            self.rate, self.blocks = self.start_rate, 0

    @property
    def exhausted(self) -> bool:
        with self._lock:
            self._expire()
            return self.blocks >= self.max_blocks

    def acquire(self) -> float:
        """Wait for the next free slot; return the send time."""
        while True:
            with self._lock:
                self._expire()
                if self.blocks >= self.max_blocks:
                    raise YahooRateLimited(f"Yahoo blocked this IP {self.blocks} times")
                now = self.clock()
                wait = max(self._next, self._pause_until) - now
                if wait <= 0:
                    self._next = now + 1.0 / self.rate
                    return now
            self.sleep(wait)

    def blocked(self, sent_at: float) -> None:
        """Record an HTTP 429 for a call sent at ``sent_at``."""
        with self._lock:
            self.faults += 1
            if sent_at <= self._block_start:
                return  # sent before this block was seen: the same block
            self._block_start = self.clock()
            self._pause_until = self._block_start + self.pause_seconds
            self.blocks += 1
            self.rate = max(1.0, self.rate - 1.0)

    def fault(self) -> None:
        """Record a transport error or a ``_faulty`` answer."""
        with self._lock:
            self.faults += 1


_PACER = YahooPacer()


def _paced(session: Any, pacer: YahooPacer) -> Any:
    """Send every request of ``session`` through ``pacer``; a 429 pauses all calls and the request is sent again."""
    send = session.request

    def request(*args: Any, **kwargs: Any) -> Any:
        while True:
            sent_at = pacer.acquire()
            try:
                response = send(*args, **kwargs)
            except Exception:
                pacer.fault()
                raise
            url = kwargs.get("url", args[1] if len(args) > 1 else "")
            if not _refused(response, url):
                if _faulty(response, url):
                    pacer.fault()
                return response
            pacer.blocked(sent_at)

    session.request = request  # Session.get/post call self.request
    session.yahoo_pacer = pacer  # fetch_prices reads its fault count
    return session


def _faulty(response: Any, url: object) -> bool:
    """An answer yfinance turns into an empty frame that says nothing about the symbol: HTTP >= 400 except 404 (Yahoo's
    answer for a symbol without data), or a chart answer whose body is not JSON (an outage page)."""
    status = getattr(response, "status_code", None) or 0
    if status >= 400:
        return status != 404
    return "/v8/finance/chart/" in str(url) and not getattr(response, "content", b"{")[:64].lstrip().startswith(b"{")


def _refused(response: Any, url: object) -> bool:
    """HTTP 429, or a crumb body saying "Too Many Requests" (yfinance raises YFRateLimitError for it at any status)."""
    if getattr(response, "status_code", None) == 429:
        return True
    return "getcrumb" in str(url) and "Too Many Requests" in str(getattr(response, "text", ""))


def _new_session() -> Any:
    """One paced HTTP session for a whole refresh: ``yf.download`` otherwise opens a new connection per call."""
    try:
        from yfinance._http import new_session
    except Exception:  # yfinance without this helper keeps its own session per call
        return None
    return _paced(new_session(), _PACER)


_QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/quote"
_QUOTE_BATCH = 500
_FUND_TYPES = {"ETF", "MUTUALFUND"}  # quote types with a fund family and category (quoteSummary only)


def _quote_records(session: Any, symbols: list[str], params: dict[str, str] | None = None,
                   errors: list[str] | None = None) -> dict[str, dict | None]:
    """Yahoo v7 quote records in batches of 500, for the symbols of the batches that answered: the record whose symbol
    matches (case-insensitive), else None. A batch that fails, or answers no record of its symbols, decides nothing:
    its symbols are left out; ``errors`` (if given) gets the reason of each such batch."""
    records: dict[str, dict | None] = {}
    for offset in range(0, len(symbols), _QUOTE_BATCH):
        batch = symbols[offset:offset + _QUOTE_BATCH]
        try:
            data = _import_yfinance().data.YfData(session=session)
            answer = data.get_raw_json(_QUOTE_URL, params={"symbols": ",".join(batch), "formatted": "false", **(params or {})},
                                       timeout=30)
            answer = answer["quoteResponse"]
            if answer.get("error") or not isinstance(answer.get("result"), list):
                raise ValueError("bad quote payload")
            found = {str(quote["symbol"]).upper(): quote for quote in answer["result"]}
            if not any(symbol.upper() in found for symbol in batch):
                raise ValueError("no quote record for this batch")
        except Exception as exc:
            if errors is not None:
                errors.append(redact_text(f"{type(exc).__name__}: {exc}"))
            continue
        records.update((symbol, found.get(symbol.upper())) for symbol in batch)
    return records


def _fetch_quotes(session: Any, symbols: list[str], errors: list[str] | None = None) -> tuple[dict[str, dict], set[str]]:
    """Yahoo v7 quotes in batches of 500: (quote per symbol, symbols unknown to Yahoo).

    A symbol without a record or with a record without ``regularMarketPrice`` (a shell for a dead symbol) is
    unknown. Only a successful batch with at least one matching record decides; any other batch keeps all its symbols."""
    quotes: dict[str, dict] = {}
    unknown: set[str] = set()
    for symbol, quote in _quote_records(session, symbols, errors=errors).items():
        if quote is not None and quote.get("regularMarketPrice") is not None:
            quotes[symbol] = quote
        else:
            unknown.add(symbol)
    return quotes, unknown


def _seed_tz_cache(quotes: dict[str, dict]) -> None:
    """Store the quote's time zone where yfinance has none, so the history call needs no time-zone request."""
    try:
        cache = _import_yfinance().cache.get_tz_cache()
        for quote in quotes.values():
            symbol, tz = str(quote.get("symbol") or "").upper(), quote.get("exchangeTimezoneName")
            if symbol and tz and cache.lookup(symbol) is None:
                cache.store(symbol, tz)
    except Exception:
        return  # only a saving: yfinance looks the time zone up itself


def _import_yfinance():
    try:
        import yfinance as yf
    except Exception as exc:
        raise RuntimeError("yfinance is not installed. Run `pip install yfinance` in the project environment.") from exc
    return yf


def yfinance_symbol_map_from_config(config: AppConfig) -> dict[str, str]:
    configured = {
        str(etf_id): str(symbol)
        for etf_id, symbol in config.data_providers.section("prices").symbols_map.items()
        if str(symbol).strip()
    }
    output: dict[str, str] = {}
    for etf in config.universe.etfs:
        decision = support_decision(etf.instrument_type, etf.data_policy, etf.leveraged, etf.inverse)
        if not etf.enabled or not decision.score_eligible:
            continue
        output[etf.id] = configured.get(etf.id) or yfinance_symbol_for_etf(etf)
    return {etf_id: symbol for etf_id, symbol in output.items() if symbol}


def yfinance_symbol_for_etf(etf: ETFConfig) -> str:
    for candidate in (etf.provider_symbol, etf.ticker):
        value = str(candidate or "").strip()
        if value and value != etf.id and looks_like_yahoo_symbol(value):
            return value
    ticker = str(etf.ticker or "").strip()
    if not ticker:
        return ""
    if "." in ticker:
        return ticker
    suffix = YAHOO_SUFFIX_BY_EXCHANGE.get(str(etf.exchange or "").strip().upper(), "")
    return f"{ticker}{suffix}" if suffix else ticker


def _flatten_download_frame(frame: pd.DataFrame) -> pd.DataFrame:
    if isinstance(frame.columns, pd.MultiIndex):
        if len(frame.columns.levels) > 1 and len(frame.columns.get_level_values(1).unique()) == 1:
            frame = frame.droplevel(1, axis=1)
        elif len(frame.columns.levels) > 1 and len(frame.columns.get_level_values(0).unique()) == 1:
            frame = frame.droplevel(0, axis=1)
        else:
            frame = frame.copy()
            frame.columns = [" ".join(str(part) for part in column if part) for column in frame.columns]
    return frame


def looks_like_yahoo_symbol(value: str) -> bool:
    symbol = str(value or "").strip()
    if not symbol or not YAHOO_SYMBOL_PATTERN.fullmatch(symbol):
        return False
    return True


def validate_yahoo_symbols(symbols: dict[str, str]) -> dict[str, YahooSymbolValidation]:
    """Validate configured symbol shapes without making a network request."""
    result: dict[str, YahooSymbolValidation] = {}
    for instrument_id, symbol in symbols.items():
        text = str(symbol or "").strip()
        status = "shape_valid" if looks_like_yahoo_symbol(text) else "invalid_symbol"
        reason = "Yahoo symbol shape is valid; provider availability still requires a bounded fetch." if status == "shape_valid" else "Symbol contains an invalid character or path-like value."
        result[str(instrument_id)] = YahooSymbolValidation(str(instrument_id), text, status, reason)
    return result


def _normalise_fx_pair(pair: str) -> tuple[str, str, str]:
    compact = "".join(ch for ch in pair.upper() if ch.isalpha())
    if len(compact) != 6:
        raise ValueError(f"FX pair must contain two three-letter currencies: {pair}")
    base, quote = compact[:3], compact[3:]
    return base, quote, f"{base}{quote}=X"


def _safe_getattr(obj: object, name: str, default: object) -> object:
    if obj is None:
        return default
    try:
        value = getattr(obj, name)
        return value() if callable(value) and name == "quote_type" else value
    except Exception:
        return default


def _safe_dataframe(value: object) -> pd.DataFrame:
    return value if isinstance(value, pd.DataFrame) else pd.DataFrame()


def _safe_float(value: object) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except Exception:
        return None


def _numeric_frame_column(frame: pd.DataFrame, column: str, *, default: float, fill: bool = True) -> pd.Series:
    """Numeric column; ``fill=False`` keeps missing values as NaN (unknown, never zero)."""
    if column not in frame.columns:
        return pd.Series([default] * len(frame), index=frame.index, dtype="float64")
    values = pd.to_numeric(frame[column], errors="coerce")
    return values.fillna(default) if fill else values


def _single_or_mixed(series: pd.Series | None) -> str | None:
    if series is None:
        return None
    values = sorted({str(value) for value in series.dropna().unique() if str(value)})
    if not values:
        return None
    return values[0] if len(values) == 1 else "mixed"


# Yahoo quotes some venues in minor units (London in pence). Normalize the
# prices and their label together when the provider identifies a minor quote.
_MINOR_UNIT_SUFFIXES = (".L", ".IL", ".TA", ".JO")


def _major_currency_for_minor_quote(yf: Any, symbol: str, *, session: Any = None,
                                    quote_currency: str | None = None) -> str | None:
    if not str(symbol).upper().endswith(_MINOR_UNIT_SUFFIXES):
        return None
    if quote_currency is not None:  # from the batch quote: no extra request
        return MINOR_UNIT_MAJOR_CURRENCY.get(str(quote_currency))
    if not hasattr(yf, "Ticker"):
        return None
    try:
        currency = yf.Ticker(symbol, **({"session": session} if session is not None else {})).fast_info["currency"]
    except Exception as exc:
        # Pence under the major label would be a price 100 times too high: no row for this instrument.
        raise ValueError(f"minor_unit_lookup_failed:{symbol}") from exc
    return MINOR_UNIT_MAJOR_CURRENCY.get(str(currency))
