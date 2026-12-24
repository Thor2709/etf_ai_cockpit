"""Full-universe acquisition; workers stage evidence, one parent promotes it.

Dates are inclusive. Warmup/fill are calendar-day request padding, never data
imputation; the padded end is capped at today. Resume requires every weekday
in the padded window (conservative for holidays/unknown exchange calendars).
The active provider precedes other explicitly enabled adapters in configuration
declaration order. No disabled source is enabled as an implicit fallback.
Adjusted price backfills are known at retrieval, not at their historical close.
Benchmark currency must come from its universe record or explicit configuration.
New price acquisitions quarantine invalid OHLC sessions without imputation, up
to max(5, floor(1% of requested-window rows)); larger counts reject the history.
Adjusted close, actions, identity and provenance remain instrument-level gates.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import multiprocessing
import os
from pathlib import Path
import time
from typing import Callable
from urllib.parse import urlsplit
import uuid

import numpy as np
import pandas as pd
import requests
import yaml

from etf_cockpit.core.atomic_io import AtomicWriteRequest, atomic_write_bytes, atomic_write_group
from etf_cockpit.core.config import load_config
from etf_cockpit.core.file_guard import persistent_file_guard
from etf_cockpit.core.http_fetch import requests_get_checked, same_host_https
from etf_cockpit.core.session_log import redact_text
from etf_cockpit.data.duckdb_store import load_prices, price_store_exists
from etf_cockpit.data.fx_data import prefer_ecb_rates, validate_fx_rates
from etf_cockpit.data.import_pipeline import (
    _json_validator,
    _parquet_bytes,
    _parquet_validator,
    _metadata_to_json,
    commit_price_import,
)
from etf_cockpit.data.provenance import metadata_from_frame, sha256_dataframe
from etf_cockpit.data.providers import ProviderResult
from etf_cockpit.data.universe_store import load_universe
from etf_cockpit.data.validation import validate_prices
from etf_cockpit.data.yfinance_provider import YahooRateLimited, _refused

_CENTRAL_BANK_FX_LEGS = {"IDR/EUR": {"EUR/IDR": "ecb"}, "TWD/EUR": {"USD/TWD": "cbc", "EUR/USD": "ecb"}}
_CENTRAL_BANK_FX_MAX_BYTES = 50_000_000  # same cap as the scheduled central-bank transport


@dataclass(frozen=True)
class FetchOptions:
    root: Path
    start: date
    end: date
    staging: Path
    warmup_days: int = 400
    fill_days: int = 10
    workers: int = 4
    rate_per_host: float = 1.0  # hosts other than Yahoo
    yahoo_rate: float = 8.0  # all Yahoo hosts and processes together (measured 2026-12-11: about 9.2 calls/s per IP)
    promote: bool = False
    resume: bool = False
    only_missing: bool = False

    def window(self) -> tuple[date, date]:
        if self.start > self.end or self.end > date.today():
            raise ValueError("start <= end <= today is required")
        if self.warmup_days < 0 or self.fill_days < 0 or self.workers < 1:
            raise ValueError("padding must be non-negative and workers positive")
        if any(not math.isfinite(rate) or rate <= 0 for rate in (self.rate_per_host, self.yahoo_rate)):
            raise ValueError("rate-per-host and yahoo-rate must be finite and positive")
        return self.start - timedelta(days=self.warmup_days), min(date.today(), self.end + timedelta(days=self.fill_days))


@dataclass(frozen=True)
class FetchItem:
    kind: str
    identifier: str
    symbol: str
    currency: str

    @property
    def key(self) -> str:
        return hashlib.sha256(json.dumps(self.__dict__, sort_keys=True).encode()).hexdigest()


_YAHOO = "yahoo.com"
_YAHOO_PAUSE_SECONDS, _YAHOO_MAX_BLOCKS = 70.0, 4  # as the daily refresh's YahooPacer


def _bucket(host: str) -> str:
    """Yahoo's budget belongs to the IP, not the host: every Yahoo host shares one bucket."""
    host = host.casefold()
    return _YAHOO if host == _YAHOO or host.endswith("." + _YAHOO) else host


class SharedHostLimiter:
    """Native file locks share admission/cooldowns across all fetch processes.

    Other hosts: ``rate`` per host; four attempts maximum; Retry-After seconds or HTTP dates are a lower bound
    on exponential backoff. Sleep occurs outside the guard; admission rechecks
    shared cooldowns so another process cannot bypass a newly received 429.
    Yahoo hosts: one bucket at ``yahoo_rate``. A refusal (HTTP 429 or a "Too Many Requests" crumb body) pauses every
    process 70 s, lowers the shared rate by 1 call/s (floor 1) and the call is sent again; calls sent before that block
    count as the same block. After 4 blocks no Yahoo call is sent (``YahooRateLimited``).
    """

    def __init__(self, directory: Path, rate: float, *, yahoo_rate: float = 8.0, clock=time.time, sleep=time.sleep,
                 wall_clock=time.time):
        self.directory, self.rate, self.yahoo_rate = directory, rate, yahoo_rate
        self.clock, self.sleep, self.wall_clock = clock, sleep, wall_clock

    def _paths(self, host: str) -> tuple[Path, Path]:
        key = hashlib.sha256(_bucket(host).encode()).hexdigest()
        return self.directory / f"{key}.guard", self.directory / f"{key}.json"

    def _load(self, state: Path) -> dict:
        try:
            data = json.loads(state.read_text()) if state.exists() else {}
        except ValueError:
            # A process died inside the write; that write may have recorded a block: wait one full pause to be safe.
            return {"next": self.clock() + _YAHOO_PAUSE_SECONDS}
        return data if isinstance(data, dict) else {"next": data}  # a bare number: the format before the Yahoo bucket

    def acquire(self, host: str) -> float:
        """Wait for the next free slot of ``host``; return the send time."""
        guard, state = self._paths(host)
        while True:
            with persistent_file_guard(guard):
                now, data = self.clock(), self._load(state)
                if data.get("blocks", 0) >= _YAHOO_MAX_BLOCKS:
                    raise YahooRateLimited(f"Yahoo blocked this IP {_YAHOO_MAX_BLOCKS} times")
                delay = max(0.0, data.get("next", now) - now)
                if delay == 0:
                    rate = data.get("rate", self.yahoo_rate if _bucket(host) == _YAHOO else self.rate)
                    state.write_text(json.dumps({**data, "next": now + 1.0 / rate}))
                    return now
            self.sleep(delay)

    def defer(self, host: str, seconds: float) -> None:
        guard, state = self._paths(host)
        with persistent_file_guard(guard):
            data = self._load(state)
            state.write_text(json.dumps({**data, "next": max(data.get("next", 0.0), self.clock() + seconds)}))

    def blocked(self, host: str, sent_at: float) -> None:
        """Record a Yahoo refusal of a call sent at ``sent_at``."""
        guard, state = self._paths(host)
        with persistent_file_guard(guard):
            data = self._load(state)
            if sent_at <= data.get("block_start", float("-inf")):
                return  # sent before this block was seen: the same block
            now = self.clock()
            state.write_text(json.dumps({**data, "block_start": now, "blocks": data.get("blocks", 0) + 1,
                                         "next": max(data.get("next", 0.0), now + _YAHOO_PAUSE_SECONDS),
                                         "rate": max(1.0, data.get("rate", self.yahoo_rate) - 1.0)}))

    def exhausted(self) -> bool:
        guard, state = self._paths(_YAHOO)
        with persistent_file_guard(guard):
            return self._load(state).get("blocks", 0) >= _YAHOO_MAX_BLOCKS

    def new_run(self) -> None:
        """A run starts at the full Yahoo rate with no blocks; a pause that still runs is kept."""
        guard, state = self._paths(_YAHOO)
        with persistent_file_guard(guard):
            data = self._load(state)
            state.write_text(json.dumps({"next": data["next"]} if "next" in data else {}))

    def request(self, call: Callable, url: str):
        host = urlsplit(url).hostname
        if not host:
            raise ValueError("provider URL needs a host")
        while _bucket(host) == _YAHOO:
            sent_at = self.acquire(host)
            response = call()
            if not _refused(response, url):
                return response
            self.blocked(host, sent_at)
            response.close()
        for attempt in range(4):
            self.acquire(host)
            response = call()
            if response.status_code != 429:
                return response
            value = response.headers.get("Retry-After", "0")
            try:
                retry_after = float(value)
            except (TypeError, ValueError):
                try:
                    retry_after = parsedate_to_datetime(value).timestamp() - self.wall_clock()
                except (TypeError, ValueError, OverflowError):
                    retry_after = 0.0
            delay = max(2.0 ** attempt, retry_after if math.isfinite(retry_after) else 0.0)
            self.defer(host, delay)
            response.close()
        raise RuntimeError("HTTP 429: retry budget exhausted; host cooldown retained")


def _http_get(limiter: SharedHostLimiter, url: str, *, get=None, **kwargs):
    get = get or requests.get

    def get_one(target, **arguments):
        return limiter.request(lambda: get(target, **arguments), target)

    kwargs.pop("allow_redirects", None)
    return requests_get_checked(get_one, url, allowed=same_host_https(url), **kwargs)


class _StreamingSession(requests.Session):
    def get_redirect_target(self, response):
        # Requests normally consumes a redirect body to prepare Response.next, even with allow_redirects=False.
        # The checked GET owns redirect handling for this session.
        return None


def _yahoo_session(limiter: SharedHostLimiter):
    # Use yfinance's optional HTTP backend when installed, with its supported
    # requests fallback; this lane does not add a mandatory dependency.
    try:
        from curl_cffi.requests import Session
        session_options = {"impersonate": "chrome"}
    except ImportError:
        from requests import Session
        session_options = {}

    class LimitedSession(Session):
        def request(self, method, url, *args, **kwargs):
            send = super().request
            return limiter.request(lambda: send(method, url, *args, **kwargs), url)

    return LimitedSession(**session_options)


class ProviderChain:
    """Reuse existing adapters and normalization; no alternate price calculation."""

    def __init__(self, root: Path, limiter: SharedHostLimiter):
        self.config = load_config(root / "configs")
        self.limiter = limiter
        self.yahoo_session = None
        self.quotes: dict[str, dict] = {}  # identifier -> symbol, currency and time zone of its Yahoo quote

    def close(self):
        if self.yahoo_session is not None:
            self.yahoo_session.close()

    def _candidates(self, kind: str) -> list[tuple[str, object]]:
        section = self.config.data_providers.section("prices" if kind == "prices" else "fx")
        candidates, seen = [], set()
        for name, settings in [(section.active_provider, section), *(
            (entry.active_provider, entry) for key, entry in self.config.data_providers.providers.items()
            if key == entry.active_provider and entry.active_provider not in {"none", ""}
        )]:
            name = name.strip().lower()
            if name not in seen and name not in {"none", ""}:
                seen.add(name)
                candidates.append((name, settings))
        return candidates

    def quote_sweep(self, items: list[FetchItem]) -> tuple[dict[str, dict], set[str]]:
        """Yahoo quotes of the price items, 500 symbols per call, when Yahoo is the only price provider: (symbol,
        currency and time zone per identifier, identifiers unknown to Yahoo). As the daily refresh: a symbol without a
        quote record or price is unknown; a failed batch decides nothing. ``QuoteSweepFailed`` when no batch answered."""
        from etf_cockpit.data.yfinance_provider import _QUOTE_BATCH, _fetch_quotes

        candidates = self._candidates("prices")
        if [name for name, _ in candidates] != ["yfinance"]:
            return {}, set()
        symbols = {item.identifier: candidates[0][1].symbols_map.get(item.identifier, item.symbol)
                   for item in items if item.kind == "prices" and item.symbol}
        if self.yahoo_session is None:
            self.yahoo_session = _yahoo_session(self.limiter)
        ordered, quotes, unknown, errors = list(dict.fromkeys(symbols.values())), {}, set(), []
        for offset in range(0, len(ordered), _QUOTE_BATCH):  # per batch: only three fields of each record are kept
            batch, missing = _fetch_quotes(self.yahoo_session, ordered[offset:offset + _QUOTE_BATCH], errors)
            quotes.update((symbol, {key: quote.get(key) for key in ("symbol", "currency", "exchangeTimezoneName")})
                          for symbol, quote in batch.items())
            unknown |= missing
        if ordered and not quotes and not unknown:
            raise QuoteSweepFailed("; ".join(dict.fromkeys(errors)) or "no batch answered")
        return ({key: quotes[symbol] for key, symbol in symbols.items() if symbol in quotes},
                {key for key, symbol in symbols.items() if symbol in unknown})

    def fetch(self, item: FetchItem, start: date, end: date) -> pd.DataFrame:
        from etf_cockpit.data.stooq_provider import StooqProvider
        from etf_cockpit.data.tiingo_provider import TiingoProvider
        from etf_cockpit.data.twelvedata_provider import TwelveDataProvider
        from etf_cockpit.data.yfinance_provider import YFinanceProvider, _seed_tz_cache

        reasons, attempts = [], []
        for name, settings in self._candidates(item.kind):
            try:
                symbol = settings.symbols_map.get(item.identifier, item.symbol)
                if name == "yfinance":
                    if self.yahoo_session is None:
                        self.yahoo_session = _yahoo_session(self.limiter)
                    adapter = YFinanceProvider(settings, session=self.yahoo_session, instrument_metadata={item.identifier: {"currency": item.currency}})
                    if item.kind == "fx":
                        result = adapter.fetch_fx([item.identifier], start, end + timedelta(days=1))
                        if not result.ok:
                            raise ValueError(result.message)
                        frame = result.data
                    else:
                        # The swept quote gives time zone and currency: no lookup call before the history call.
                        quote = self.quotes.get(item.identifier) or {}
                        _seed_tz_cache({symbol: quote})
                        frame = adapter._download_one(symbol=symbol, etf_id=item.identifier, start_date=start,
                                                      end_date=end + timedelta(days=1), require_actions=True,
                                                      quote_currency=quote.get("currency"))
                elif item.kind == "prices" and name == "stooq":
                    frame = StooqProvider(settings, http_get=lambda url, **kw: _http_get(self.limiter, url, **kw)).fetch_daily_prices(symbol, start, end)
                elif item.kind == "prices" and name in {"tiingo", "twelvedata"}:
                    adapter_type = TiingoProvider if name == "tiingo" else TwelveDataProvider

                    class ActionsRequiredProvider(adapter_type):
                        def _normalise(self, raw, symbol, currency):
                            _require_action_columns(raw)
                            return super()._normalise(raw, symbol, currency)

                    adapter = ActionsRequiredProvider(settings, default_currency=item.currency, transport=lambda url, headers: _http_get(self.limiter, url, headers=headers, timeout=30))
                    frame = adapter.fetch_daily_prices(symbol, start, end)
                else:
                    raise ValueError("adapter does not support full adjusted history/actions for this dataset")
                if item.kind == "prices" and "etf_id" in frame:
                    if not frame["etf_id"].isin([item.identifier, symbol]).all():
                        raise ValueError("provider returned the wrong instrument")
                    frame["etf_id"] = item.identifier
                frame = _validate_frame(frame, item, start, end, quarantine_ohlc=True)
                attempts.append({"provider": name, "status": "accepted"})
                frame.attrs["provider_attempts"] = attempts
                return frame
            except Exception as exc:
                reason = redact_text(str(exc))
                reasons.append(f"{name}: {reason}")
                attempts.append({"provider": name, "status": "missing", "reason": reason})
        if any(reason.endswith(": corporate_action_columns_missing") for reason in reasons):
            raise ProviderFetchError("corporate_action_columns_missing", attempts)
        if item.kind == "fx" and item.identifier in _CENTRAL_BANK_FX_LEGS:
            from etf_cockpit.data.ecb_fx import fetch_ecb_fx, fetch_twd_eur_legs

            def central_bank_bytes(url: str) -> bytes:
                with _StreamingSession() as session, _http_get(
                    self.limiter, url, get=session.get, headers={"User-Agent": "ETF AI Evidence Cockpit/1.0"},
                    timeout=30, stream=True,
                ) as response:
                    response.raise_for_status()
                    payload = bytearray()
                    for chunk in response.iter_content(chunk_size=64 * 1024):
                        if len(payload) + len(chunk) > _CENTRAL_BANK_FX_MAX_BYTES:
                            raise ValueError("response too large")
                        payload.extend(chunk)
                    return bytes(payload)

            name = "ecb" if item.identifier == "IDR/EUR" else "cbc/ecb"
            try:
                if item.identifier == "IDR/EUR":
                    frame = fetch_ecb_fx(["IDR"], start=start, transport=central_bank_bytes)
                else:
                    frame = fetch_twd_eur_legs(start=start, end=end + timedelta(days=1), transport=central_bank_bytes)
                frame = _validate_frame(frame, item, start, end)
                frame.attrs["provider_attempts"] = [*attempts, {"provider": name, "status": "accepted"}]
                return frame
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                reason = redact_text(str(exc))
                reasons.append(f"{name}: {reason}")
                attempts.append({"provider": name, "status": "missing", "reason": reason})
        raise ProviderFetchError("; ".join(reasons) or "no enabled provider", attempts)


class QuoteSweepFailed(RuntimeError):
    """The Yahoo quote sweep answered for no batch (no crumb, HTTP 401/403, network)."""


class ProviderFetchError(ValueError):
    def __init__(self, message, attempts):
        super().__init__(message)
        self.provider_attempts = attempts


def _items(root: Path) -> tuple[list[FetchItem], str]:
    snapshot = load_universe(root)
    if snapshot.integrity_errors:
        raise ValueError("canonical universe integrity failed: " + "; ".join(snapshot.integrity_errors))
    if not snapshot.records:
        raise ValueError("canonical universe store is empty or missing")
    records = {row.instrument_id: row for row in snapshot.records}
    prices = {key: FetchItem("prices", key, row.ticker, row.currency) for key, row in records.items() if row.enabled}
    path = root / "configs" / "paper_bots_v1.yaml"
    benchmark = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("benchmark", {}) if path.exists() else {}
    benchmark_id = str(benchmark.get("instrument_id", "")).strip()
    if benchmark_id:
        record = records.get(benchmark_id)
        symbol = str(benchmark.get("yahoo_symbol") or (record.ticker if record else ""))
        currency = record.currency if record else str(benchmark.get("currency", ""))
        prices[benchmark_id] = FetchItem("prices", benchmark_id, symbol, currency)
    else:
        raise ValueError("configured paper-bot benchmark is missing")
    currencies = sorted({item.currency.upper() for item in prices.values() if item.currency} - {"EUR"})
    items = [*prices.values(), *(FetchItem("fx", f"{ccy}/EUR", f"{ccy}/EUR", ccy) for ccy in currencies)]
    return sorted(items, key=lambda item: (item.kind, item.identifier)), snapshot.revision


def _require_action_columns(frame: pd.DataFrame) -> None:
    # Check the provider's raw schema before normalization can introduce columns.
    for aliases in (("dividend", "dividends", "Dividends", "divCash"),
                    ("split_factor", "stock_splits", "Stock Splits", "splitFactor", "splits")):
        if not any(column in frame for column in aliases):
            raise ValueError("corporate_action_columns_missing")


def _quarantine_ohlc(frame: pd.DataFrame) -> pd.DataFrame:
    """Drop only invalid OHLC rows; the integer cap rounds 1% down, minimum 5.

    Called only for new acquisitions, never to clean existing staged/canonical
    evidence. DataFrame attrs persist as embedded pandas Parquet file metadata.
    """
    adjusted = pd.to_numeric(frame["adjusted_close"], errors="coerce")
    if adjusted.isna().any() or not np.isfinite(adjusted).all() or (adjusted <= 0).any():
        raise ValueError("Adjusted close is missing or non-positive.")
    volume = pd.to_numeric(frame["volume"], errors="coerce")
    if volume.isna().any() or not np.isfinite(volume).all() or (volume < 0).any():
        raise ValueError("Required volume values must be finite and non-negative.")
    values = frame[["open", "high", "low", "close"]].apply(pd.to_numeric, errors="coerce")
    checks = {
        "OHLC missing, non-finite or non-positive": (values.isna() | ~np.isfinite(values) | values.le(0)).any(axis=1),
        "high below low": values["high"] < values["low"],
        "high below open/close": values["high"] < values[["open", "close"]].max(axis=1),
        "low above open/close": values["low"] > values[["open", "close"]].min(axis=1),
    }
    invalid = pd.DataFrame(checks).any(axis=1)
    count, cap = int(invalid.sum()), max(5, len(frame) // 100)
    if count > cap:
        raise ValueError(f"{count} invalid OHLC rows exceed quarantine cap {cap} of {len(frame)} rows")
    if count == len(frame):
        raise ValueError("no valid OHLC rows remain after quarantine")
    dropped = [{"date": row["date"].date().isoformat(),
                "reason": "; ".join(reason for reason, mask in checks.items() if mask.loc[index])}
               for index, row in frame.loc[invalid].iterrows()]
    clean = frame.loc[~invalid].copy()
    clean.attrs["dropped_rows"] = [*frame.attrs.get("dropped_rows", []), *dropped]
    return clean


def _validate_frame(frame: pd.DataFrame, item: FetchItem, start: date, end: date,
                    *, quarantine_ohlc: bool = False) -> pd.DataFrame:
    if frame is None or frame.empty:
        raise ValueError("no rows returned")
    frame = frame.copy()
    column = "date" if item.kind == "prices" else "as_of_date"
    dates = pd.to_datetime(frame[column], errors="raise").dt.normalize()
    frame[column] = dates
    frame = frame.loc[dates.between(pd.Timestamp(start), pd.Timestamp(end))].copy().reset_index(drop=True)
    if frame.empty:
        raise ValueError("no rows in requested window")
    if "source" not in frame or frame["source"].isna().any() or frame["source"].astype(str).str.strip().eq("").any():
        raise ValueError("provider provenance is missing")
    for column in ("fetched_at", "ingested_at", "available_at"):
        if column in frame and pd.to_datetime(frame[column], utc=True, errors="coerce").isna().any():
            raise ValueError(f"invalid {column}")
    if item.kind == "prices" and frame["date"].duplicated().any():
        raise ValueError("provider returned duplicate dates")
    if item.kind == "prices":
        _require_action_columns(frame)
        if "is_adjusted" not in frame or not frame["is_adjusted"].map(lambda value: isinstance(value, (bool, np.bool_)) and bool(value)).all():
            raise ValueError("unadjusted-only or unverifiable adjustment basis")
        for aliases in (("dividend", "dividends"), ("split_factor", "stock_splits")):
            column = next((key for key in aliases if key in frame and frame[key].notna().all()), aliases[0])
            values = pd.to_numeric(frame[column], errors="coerce") if column in frame else pd.Series([float("nan")])
            if not np.isfinite(values).all() or (values < 0).any() or (column == "split_factor" and (values == 0).any()):
                raise ValueError(f"missing/invalid corporate actions: {column}")
            frame[column] = values
        if "etf_id" in frame and not frame["etf_id"].isin([item.identifier, item.symbol]).all():
            raise ValueError("provider returned the wrong instrument")
        frame["etf_id"] = item.identifier
        if "currency" not in frame or not frame["currency"].eq(item.currency).all():
            raise ValueError("provider currency does not match canonical instrument currency")
        if quarantine_ohlc:
            frame = _quarantine_ohlc(frame)
        report = validate_prices(frame, as_of_date=end, calendar_resolver=lambda _: None)
        blocks = [issue.message for issue in report.issues if issue.severity == "block" and issue.code != "insufficient_history"]
        if blocks:
            raise ValueError("; ".join(blocks))
    else:
        result = validate_fx_rates(frame, today=end)
        if not result.ok:
            raise ValueError("; ".join(result.errors))
        direct = result.frame["pair"].eq(item.identifier)
        if not direct.all():
            expected = _CENTRAL_BANK_FX_LEGS.get(item.identifier, {})
            native = result.frame.loc[~direct]
            seen = set(zip(native["pair"], native["source"]))
            complete_legs = native.groupby("as_of_date")["pair"].nunique().eq(len(expected)).all()
            overlaps_direct = native["as_of_date"].isin(result.frame.loc[direct, "as_of_date"]).any()
            if seen != set(expected.items()) or not complete_legs or overlaps_direct:
                raise ValueError("provider returned the wrong FX pair or incomplete native legs")
        # The validator normalizes rates but intentionally projects its schema.
        # Keep source identifiers and actual fetch timestamps alongside it.
        frame = frame.reset_index(drop=True)
        for column in result.frame:
            frame[column] = result.frame[column].to_numpy()
    columns = ["date"] if item.kind == "prices" else ["as_of_date", "pair"]
    return frame.sort_values(columns).reset_index(drop=True)


def _stamp(frame: pd.DataFrame, item: FetchItem) -> pd.DataFrame:
    frame = frame.copy()
    now = pd.Timestamp.now(tz="UTC")
    if "fetched_at" not in frame:
        frame["fetched_at"] = frame["ingested_at"] if "ingested_at" in frame else now
    if "ingested_at" not in frame:
        frame["ingested_at"] = frame["fetched_at"]
    if "available_at" not in frame:
        frame["available_at"] = frame["fetched_at"]
        if item.kind == "fx":
            frame["availability_basis"] = "live_ingestion"
    return frame


def _covered(frame: pd.DataFrame, item: FetchItem, start: date, end: date) -> bool:
    try:
        frame = _validate_frame(frame, item, start, end)
        if any(column not in frame or pd.to_datetime(frame[column], utc=True, errors="coerce").isna().any() for column in ("fetched_at", "available_at")):
            return False
        dates = pd.DatetimeIndex(pd.to_datetime(frame["date" if item.kind == "prices" else "as_of_date"]))
        expected = pd.bdate_range(start, end)
        return bool(len(expected)) and expected.difference(dates).empty
    except (ValueError, KeyError, TypeError):
        return False


def _read(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path) if path.exists() else pd.DataFrame()


def _coverage_groups(frames):
    groups = {}
    for kind, frame in frames.items():
        column = "etf_id" if kind == "prices" else "pair"
        groups[kind] = frame.groupby(column, sort=False) if column in frame else None
    return groups


def _stored_item(groups, item):
    group = groups[item.kind]
    if group is None:
        return pd.DataFrame()
    direct = group.get_group(item.identifier) if item.identifier in group.indices else pd.DataFrame()
    expected = _CENTRAL_BANK_FX_LEGS.get(item.identifier) if item.kind == "fx" else None
    if not expected or not expected.keys() <= group.indices.keys():
        return direct
    legs = []
    for pair, source in expected.items():
        frame = group.get_group(pair)
        legs.append(frame.loc[frame["source"].eq(source)])
    common_days = set.intersection(*(set(pd.to_datetime(leg["as_of_date"]).dt.date) for leg in legs))
    if not direct.empty:
        common_days.difference_update(pd.to_datetime(direct["as_of_date"]).dt.date)
    cross = [leg.loc[pd.to_datetime(leg["as_of_date"]).dt.date.isin(common_days)] for leg in legs]
    return pd.concat([direct, *cross], ignore_index=True)


def _limiter(options: FetchOptions) -> SharedHostLimiter:
    return SharedHostLimiter(options.staging / "limiter", options.rate_per_host, yahoo_rate=options.yahoo_rate)


_RATE_LIMITED = "rate_limited: Yahoo blocked this IP 4 times; no rows fetched; run again with --only-missing"


def _worker(items, options, start, end, result_path, factory, quotes=None):
    limiter = _limiter(options)
    rows = []
    provider = None
    try:
        provider = factory(options.root, limiter)
        if quotes:
            provider.quotes = quotes
        for item in items:
            row = {"kind": item.kind, "identifier": item.identifier, "pid": os.getpid(), "dropped_rows": []}
            try:
                if limiter.exhausted():
                    raise YahooRateLimited(_RATE_LIMITED)
                if not item.symbol:
                    raise ValueError("canonical provider symbol is missing")
                if not item.currency:
                    raise ValueError("canonical quote currency is missing")
                frame = _stamp(provider.fetch(item, start, end), item)
                row["provider_attempts"] = frame.attrs.get("provider_attempts", [])
                frame = _validate_frame(frame, item, start, end, quarantine_ohlc=True)
                frame["provider"] = frame["source"]
                if item.kind == "prices" and "actions_evidenced" not in frame:
                    # The chain asked for actions and _validate_frame required finite per-row dividends and
                    # splits; a provider's own per-row value is kept (C1).
                    frame["actions_evidenced"] = True
                stage = options.staging / f"{item.key}.parquet"
                atomic_write_bytes(stage, _parquet_bytes(frame), validator=_parquet_validator(len(frame)))
                dates = pd.to_datetime(frame["date" if item.kind == "prices" else "as_of_date"])
                row.update(status="staged", path=str(stage), rows=len(frame), checksum=sha256_dataframe(frame),
                           dropped_rows=frame.attrs.get("dropped_rows", []),
                           first_date=dates.min().date().isoformat(), last_date=dates.max().date().isoformat(),
                           absent_weekdays=len(pd.bdate_range(start, end).difference(pd.DatetimeIndex(dates))))
            except Exception as exc:
                # yfinance turns a refused call into an empty frame: after the 4th block it is a rate limit, never "no rows".
                row.update(status="missing", reason=_RATE_LIMITED if limiter.exhausted() else redact_text(str(exc)))
                row["provider_attempts"] = getattr(exc, "provider_attempts", row.get("provider_attempts", []))
            rows.append(row)
    except Exception as exc:
        received = {(row["kind"], row["identifier"]) for row in rows}
        rows.extend({"kind": item.kind, "identifier": item.identifier, "status": "missing", "reason": f"worker initialization failed: {redact_text(str(exc))}"}
                    for item in items if (item.kind, item.identifier) not in received)
    finally:
        try:
            if provider is not None and callable(getattr(provider, "close", None)):
                provider.close()
        finally:
            result_path.write_text(json.dumps(rows), encoding="utf-8")


def _destination(root: Path, relative: str) -> Path:
    path = root / relative
    current = path
    while current != root:
        if current.is_symlink() or getattr(os.path, "isjunction", lambda _: False)(current):
            raise ValueError("canonical destination must not traverse links")
        current = current.parent
    return path


def _validated_stage(stage: Path, item: FetchItem, start: date, end: date) -> pd.DataFrame:
    frame = _read(stage)
    if item.kind == "prices":
        if ("actions_evidenced" not in frame or frame.empty
                or not frame["actions_evidenced"].map(lambda value: isinstance(value, (bool, np.bool_)) and bool(value)).all()):
            raise ValueError(f"staged corporate actions are not evidenced: {item.identifier}")
        if "provider" not in frame or "source" not in frame or not frame["provider"].eq(frame["source"]).all():
            raise ValueError(f"staged corporate-action provider is missing or inconsistent: {item.identifier}")
    frame = _validate_frame(frame, item, start, end)
    if any(column not in frame for column in ("fetched_at", "ingested_at", "available_at")):
        raise ValueError("staged availability provenance is missing")
    return frame


def _read_prices(path: Path, items: list[FetchItem], start: date, end: date) -> pd.DataFrame:
    """The stored rows of the price ``items`` in ``start``..``end`` (the month store of ``path``); empty without a store."""

    ids = [item.identifier for item in items if item.kind == "prices"]
    return load_prices(path, etf_ids=ids, start=start, end=end) if price_store_exists(path) else pd.DataFrame()


def promote_staging(options: FetchOptions, rows: list[dict], items: list[FetchItem], revision: str) -> None:
    """One serial merge and durable publication.

    Prices are one delta commit through ``commit_price_import``: the staged rows upsert by (instrument, session) and
    every other stored row stays. FX, its raw evidence, previous snapshot and metadata share one transaction before
    it; its optimistic precondition also detects writers outside this CLI's guard.
    """
    start, end = options.window()
    root = options.root
    by_key = {(item.kind, item.identifier): item for item in items}
    with persistent_file_guard(_destination(root, "data/.universe-fetch.guard"), timeout_seconds=30):
        if load_universe(root).revision != revision:
            raise ValueError("canonical universe changed during fetch")
        prices_path = _destination(root, "data/validated/prices/prices_daily.parquet")
        clean_path = _destination(root, "data/clean/prices.parquet")
        fx_path = _destination(root, "data/clean/fx.parquet")
        originals = {fx_path: fx_path.read_bytes() if fx_path.exists() else None}
        frames = {"prices": [], "fx": []}
        resumed = _coverage_groups({"prices": _read_prices(prices_path, items, start, end), "fx": _read(fx_path)}) if any(row["status"] == "resumed_canonical" for row in rows) else {}
        for row in rows:
            if row["status"] == "resumed_canonical":
                item = by_key[(row["kind"], row["identifier"])]
                if not _covered(_stored_item(resumed, item), item, start, end):
                    raise ValueError(f"canonical resume coverage changed during fetch: {item.identifier}")
                continue
            if row["status"] not in {"staged", "resumed_staging"}:
                continue
            item = by_key[(row["kind"], row["identifier"])]
            stage = options.staging / f"{item.key}.parquet"
            frame = _validated_stage(stage, item, start, end)
            frames[item.kind].append(frame)
        extra, prices = [], None
        now = datetime.now(timezone.utc)
        timestamp = now.strftime("%Y%m%dT%H%M%S%fZ")
        for kind, batches in frames.items():
            if not batches:
                continue
            incoming = pd.concat(batches, ignore_index=True)
            if kind == "fx":
                from etf_cockpit.data.ecb_fx import retain_first_cbc_observation

                stored = _read(fx_path)
                incoming = retain_first_cbc_observation(stored, incoming)
            raw_checksum = sha256_dataframe(incoming)
            provenance = {"raw_checksum": raw_checksum, "universe_revision": revision, "execution_allowed": False,
                          "sources": sorted(incoming["source"].astype(str).unique().tolist()),
                          "requested_start": start.isoformat(), "requested_end": end.isoformat()}
            if kind == "prices":
                # The commit stamps per bar as stamp_price_availability (C1) and writes its own raw copy, metadata and
                # previous manifest; this run's provenance travels in the metadata notes.
                prices = ProviderResult("universe_fetch", "prices", "ok", "full-universe fetch promotion", incoming, metadata_from_frame(
                    incoming, source_name="universe_fetch", source_type="prices", as_of_date=incoming["date"].max().date(),
                    currency="mixed", provider_or_manual_source="per-row provider provenance; full-universe fetch",
                    notes=json.dumps({**provenance, "availability": "per-bar ingested_at/known_at/available_at/actions_evidenced "
                                      "from stamp_price_availability (C1)"}, sort_keys=True),
                ))
                continue
            combined = pd.concat([stored, incoming], ignore_index=True) if not stored.empty else incoming
            combined["as_of_date"] = pd.to_datetime(combined["as_of_date"])
            combined = prefer_ecb_rates(combined.drop_duplicates(["pair", "as_of_date"], keep="last"))
            combined = combined.sort_values(["pair", "as_of_date"]).reset_index(drop=True)
            validation = validate_fx_rates(combined)
            if not validation.ok:
                raise ValueError("; ".join(validation.errors))
            combined[["base_currency", "quote_currency"]] = validation.frame[["base_currency", "quote_currency"]]
            payload = _parquet_bytes(combined)
            checksum = sha256_dataframe(combined)
            snapshot_dir = f"data/snapshots/{kind}"
            raw_path = _destination(root, f"data/raw/{kind}/{timestamp}_{raw_checksum[:12]}_{kind}.parquet")
            extra.append(AtomicWriteRequest(raw_path, _parquet_bytes(incoming), _parquet_validator(len(incoming))))
            previous = None
            if originals[fx_path] is not None:
                previous = _destination(root, f"{snapshot_dir}/{timestamp}_previous_{fx_path.name}")
                extra.append(AtomicWriteRequest(previous, originals[fx_path], _parquet_validator(len(stored))))
            metadata = {"dataset_type": kind, "provider_name": "universe_fetch", "rows": len(combined), "checksum": checksum,
                        "raw_path": str(raw_path), "clean_path": str(fx_path), "compatibility_path": None,
                        "previous_snapshot_path": str(previous) if previous else None,
                        "metadata": _metadata_to_json(metadata_from_frame(
                            combined, source_name="universe_fetch", source_type=kind,
                            as_of_date=combined["as_of_date"].max().date(), currency="mixed",
                            provider_or_manual_source="per-row provider provenance; full-universe fetch",
                        )),
                        **provenance, "availability": "per-row fetched_at/ingested_at/available_at retained"}
            meta_path = _destination(root, f"{snapshot_dir}/{timestamp}_{checksum[:12]}_{kind}_metadata.json")
            extra.append(AtomicWriteRequest(meta_path, json.dumps(metadata, indent=2).encode(), _json_validator))
            extra.append(AtomicWriteRequest(fx_path, payload, _parquet_validator(len(combined))))

        def precondition():
            if load_universe(root).revision != revision:
                raise ValueError("canonical universe changed before promotion")
            for path, original in originals.items():
                if (path.read_bytes() if path.exists() else None) != original:
                    raise ValueError("canonical store changed before promotion")

        # FX first, under its precondition: a changed FX file or universe stops the promotion before anything is public.
        # If the price commit then fails, the FX rows stay written and the prices unchanged; the staged files stay, so
        # a rerun with --resume --promote commits the prices (the FX rows upsert again to the same values).
        atomic_write_group(extra, precondition=precondition)  # an empty group checks nothing: then check here
        if prices is not None:
            if not extra:
                precondition()
            # A delta (replace_ids empty): the staged rows upsert by (instrument, session), every other stored row stays.
            commit_price_import(prices, clean_path=clean_path, compatibility_path=prices_path,
                                raw_dir=_destination(root, "data/raw/prices"),
                                snapshots_dir=_destination(root, "data/snapshots/prices"), replace_ids=())


def fetch_full_universe(options: FetchOptions, *, provider_factory=ProviderChain) -> dict:
    start, end = options.window()
    options = FetchOptions(**{**options.__dict__, "root": options.root.resolve(), "staging": options.staging.resolve()})
    for relative in ("configs", "data/clean", "data/validated", "data/raw", "data/snapshots"):
        protected = options.root / relative
        if options.staging == options.root or options.staging.is_relative_to(protected) or protected.is_relative_to(options.staging):
            raise ValueError("staging must be separate from canonical stores/configs")
    options.staging.mkdir(parents=True, exist_ok=True)
    items, revision = _items(options.root)
    report = {"execution_allowed": False, "start": start.isoformat(), "end": end.isoformat(), "universe_revision": revision,
              "quarantine_policy": "invalid OHLC only; max(5, floor(1% of requested-window rows)); no imputation",
              "workers": options.workers, "promotion": "not_requested", "rows": []}
    # A single invocation owns this staging namespace; fetch processes write disjoint files.
    with persistent_file_guard(options.staging / ".fetch.guard", timeout_seconds=30):
        pending = []
        previous = {}
        if options.only_missing:
            previous_report = json.loads((options.staging / "report.json").read_text(encoding="utf-8"))
            if any(key in previous_report and previous_report[key] != report[key]
                   for key in ("start", "end", "universe_revision")):
                raise ValueError("--only-missing requires the same window and universe revision as the staged report")
            previous = {(row["kind"], row["identifier"]): row for row in previous_report["rows"]}
            if len(previous) != len(previous_report["rows"]):
                raise ValueError("--only-missing report contains duplicate items")
            report = {**previous_report, **report}
            report.pop("message", None)
            report.pop("quote_sweep", None)  # the state of this run's sweep, not of the run before
            current_keys = {(item.kind, item.identifier) for item in items}
            report["rows"] = [row for key, row in previous.items() if key not in current_keys]
            report["selected"] = sum(previous.get((item.kind, item.identifier), {}).get("status") == "missing"
                                     for item in items)
            if report["selected"] == 0:
                report.update(rows=list(previous.values()), missing=sum(row["status"] == "missing" for row in previous.values()),
                              message="No matching missing instruments selected; nothing to fetch.")
                atomic_write_bytes(options.staging / "report.json", json.dumps(report, indent=2).encode(), validator=_json_validator)
                return report
        canonical = {"prices": pd.DataFrame(), "fx": pd.DataFrame()}
        if options.resume or any(row["status"] == "resumed_canonical" for row in previous.values()):
            canonical = {"prices": _read_prices(options.root / "data/validated/prices/prices_daily.parquet", items, start, end),
                         "fx": _read(options.root / "data/clean/fx.parquet")}
        canonical = _coverage_groups(canonical)
        for item in items:
            stage = options.staging / f"{item.key}.parquet"
            row = {"kind": item.kind, "identifier": item.identifier, "dropped_rows": []}
            old = previous.get((item.kind, item.identifier))
            if options.only_missing:
                if old is None:
                    continue
                if old["status"] == "missing":
                    pending.append(item)
                    continue
                if old["status"] in {"staged", "resumed_staging"}:
                    # Coverage gaps, including quarantined sessions, are intentional.
                    # Validate evidence, but do not turn --only-missing into --resume.
                    frame = _validated_stage(stage, item, start, end)
                    if old.get("checksum") and old["checksum"] != sha256_dataframe(frame):
                        raise ValueError(f"staged checksum changed: {item.identifier}")
                    row = {**old, "status": "resumed_staging", "path": str(stage),
                           "dropped_rows": frame.attrs.get("dropped_rows", [])}
                elif old["status"] == "unknown_to_yahoo" or (
                        old["status"] == "resumed_canonical" and _covered(_stored_item(canonical, item), item, start, end)):
                    row = dict(old)
                else:
                    raise ValueError(f"--only-missing cannot reuse report status/evidence: {item.identifier}")
            elif options.resume and stage.exists() and _covered(_read(stage), item, start, end):
                frame = _read(stage)
                row.update(status="resumed_staging", path=str(stage), dropped_rows=frame.attrs.get("dropped_rows", []),
                           provider_attempts=frame.attrs.get("provider_attempts", []))
            elif options.resume:
                if _covered(_stored_item(canonical, item), item, start, end):
                    row.update(status="resumed_canonical")
                else:
                    pending.append(item)
                    continue
            else:
                pending.append(item)
                continue
            report["rows"].append(row)
        quotes, unknown = {}, set()
        if pending:
            limiter = _limiter(options)
            limiter.new_run()
            sweeper = provider_factory(options.root, limiter)
            try:
                if callable(getattr(sweeper, "quote_sweep", None)):
                    quotes, unknown = sweeper.quote_sweep(pending)
                    report["quote_sweep"] = "ok"
            except QuoteSweepFailed as exc:
                # Without any quote the run would fall back to per-symbol lookups for the whole universe: stop instead.
                if limiter.exhausted():
                    reason = message = _RATE_LIMITED + " after the block ends"
                else:
                    reason = f"Yahoo quote sweep answered for no batch ({redact_text(str(exc))}); not fetched, resumable"
                    message = (f"Yahoo quote sweep answered for no batch ({redact_text(str(exc))}); nothing was fetched; "
                               "fix the Yahoo cookie/crumb and run again with --only-missing")
                report["rows"].extend({"kind": item.kind, "identifier": item.identifier, "status": "missing",
                                       "reason": reason, "dropped_rows": []} for item in pending)
                report["rows"].sort(key=lambda row: (row["kind"], row["identifier"]))
                report.update(quote_sweep="failed", missing=sum(row["status"] == "missing" for row in report["rows"]),
                              message=message)
                if options.promote:
                    report["promotion"] = "skipped: nothing was fetched (quote sweep failed)"
                atomic_write_bytes(options.staging / "report.json", json.dumps(report, indent=2).encode(), validator=_json_validator)
                return report
            finally:
                if callable(getattr(sweeper, "close", None)):
                    sweeper.close()
        if unknown:
            # As the daily refresh's always_fetch: an instrument with a stored bar in the last 10 days of the window
            # gets its history call (per-symbol lookups) even when the quote does not know it.
            recent = _read_prices(options.root / "data/validated/prices/prices_daily.parquet",
                                  [item for item in pending if item.kind == "prices" and item.identifier in unknown],
                                  end - timedelta(days=10), end)
            unknown -= set(recent["etf_id"].astype(str)) if "etf_id" in recent else set()
        report["rows"].extend({"kind": item.kind, "identifier": item.identifier, "status": "unknown_to_yahoo",
                               "reason": "no Yahoo quote record or price; no history call", "dropped_rows": []}
                              for item in pending if item.identifier in unknown and item.kind == "prices")
        pending = [item for item in pending if not (item.kind == "prices" and item.identifier in unknown)]
        run_dir = options.staging / f"run-{uuid.uuid4().hex}"
        run_dir.mkdir()
        count = min(options.workers, len(pending))
        processes = []
        for index in range(count):
            share = pending[index::count]
            packet = (share, options, start, end, run_dir / f"worker-{index}.json", provider_factory,
                      {item.identifier: quotes[item.identifier] for item in share if item.identifier in quotes})
            if options.workers == 1:
                _worker(*packet)
            else:
                process = multiprocessing.get_context("spawn").Process(target=_worker, args=packet)
                process.start()
                processes.append(process)
        for process in processes:
            process.join()
        for index in range(count):
            result_path = run_dir / f"worker-{index}.json"
            results = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else []
            received = {(row["kind"], row["identifier"]) for row in results}
            results.extend({"kind": item.kind, "identifier": item.identifier, "status": "missing", "reason": "fetch worker did not complete"}
                           for item in pending[index::count] if (item.kind, item.identifier) not in received)
            report["rows"].extend(results)
        report["rows"].sort(key=lambda row: (row["kind"], row["identifier"]))
        report["missing"] = sum(row["status"] == "missing" for row in report["rows"])
        report["unknown_to_yahoo"] = sum(row["status"] == "unknown_to_yahoo" for row in report["rows"])
        report_path = options.staging / "report.json"
        try:
            if options.promote:
                promote_staging(options, report["rows"], items, revision)
                report["promotion"] = "committed"
        except Exception as exc:
            report.update(promotion="failed", promotion_reason=redact_text(str(exc)))
            raise
        finally:
            atomic_write_bytes(report_path, json.dumps(report, indent=2).encode(), validator=_json_validator)
    return report
