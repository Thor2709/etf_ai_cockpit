"""Deterministic, local ETF liquidity and premium/discount evidence.

The module deliberately consumes supplied price and quote frames only.  It
does not fetch market data and its capacity output is a research policy
signal, never an execution permission.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from collections.abc import Callable, Mapping
from datetime import date, datetime

import numpy as np
import pandas as pd

from etf_cockpit.core.config import AppConfig
from etf_cockpit.core.values import finite_float_or_none as _finite
from etf_cockpit.data.fx_data import build_fx_rate_snapshot, fx_cross_rate
from etf_cockpit.portfolio.costs import estimate_execution_cost


ETF_ECONOMICS_MODEL_ID = "etf-economics-v1"
_QUOTE_ID_COLUMNS = ("instrument_id", "etf_id", "display_id")
_OFF_HOURS_SESSIONS = frozenset({"pre_market", "premarket", "after_hours", "post_market", "postmarket", "overnight", "off_hours", "closed"})


def _positive(value: object) -> float | None:
    number = _finite(value)
    return number if number is not None and number > 0 else None


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _latest_timestamp(value: object) -> pd.Timestamp | None:
    if value is None or not pd.api.types.is_scalar(value):
        return None
    parsed = pd.to_datetime(value, errors="coerce", utc=True, format="mixed")
    return parsed if isinstance(parsed, pd.Timestamp) and not pd.isna(parsed) else None


_MINOR_UNIT_CURRENCIES = frozenset({"GBp", "GBX", "ILA", "ZAc"})


def _currency_key(value: str) -> str:
    text = value.strip()
    return text if text in _MINOR_UNIT_CURRENCIES else text.upper()


def _is_date_only(value: object) -> bool:
    if isinstance(value, date) and not isinstance(value, datetime):
        return True
    if isinstance(value, str):
        text = value.strip()
        return len(text) == 10 and "T" not in text and " " not in text and ":" not in text
    return False


def _as_of_timestamp(value: object, fallback: object) -> pd.Timestamp | None:
    chosen = value
    parsed = _latest_timestamp(value)
    if parsed is None:
        chosen = fallback
        parsed = _latest_timestamp(fallback)
    if parsed is None:
        return None
    # Only a date-only as-of value represents the end of that observed day for
    # quote freshness; explicit midnight timestamps (e.g. 00:00:00Z) stay exact.
    if _is_date_only(chosen):
        return parsed + pd.Timedelta(hours=23, minutes=59, seconds=59)
    return parsed


def _native_currency(config: AppConfig, frame: pd.DataFrame, instrument_id: str) -> str | None:
    """Return the instrument's native quote currency, or None if unknown or conflicting."""

    currencies: set[str] = set()
    configured = config.universe.find(instrument_id)
    if configured is not None and _text(configured.currency):
        currencies.add(_currency_key(str(configured.currency)))
    if "currency" in frame.columns:
        observed = frame["currency"].dropna().map(_text).dropna()
        for value in observed:
            currencies.add(_currency_key(str(value)))
    return next(iter(currencies)) if len(currencies) == 1 else None


def _empty_report(instrument_id: str, message: str) -> "EtfLiquidityReport":
    return EtfLiquidityReport(
        instrument_id=instrument_id,
        status="unavailable",
        message=message,
        missing_evidence=("price_history", "bid_ask", "nav"),
        warnings=(message,),
    )


@dataclass(frozen=True)
class EtfLiquidityReport:
    """Read-only ETF economics evidence with explicit unavailable states."""

    instrument_id: str
    status: str
    message: str = ""
    model_id: str = ETF_ECONOMICS_MODEL_ID
    as_of: str = "unavailable"
    rows: int = 0
    rolling_turnover_eur_20d: float | None = None
    rolling_turnover_eur_60d: float | None = None
    median_daily_volume_20d: float | None = None
    zero_volume_days_60d: int | None = None
    zero_volume_rate_60d: float | None = None
    spread_proxy_bps: float | None = None
    spread_p95_bps: float | None = None
    quoted_spread_bps: float | None = None
    spread_source: str = "unavailable"
    gap_risk_p95_bps: float | None = None
    daily_volatility: float | None = None
    latest_price: float | None = None
    latest_volume: float | None = None
    exchange_capacity_eur: float | None = None
    order_value_eur: float = 0.0
    horizon_days: int = 1
    order_to_daily_turnover: float | None = None
    capacity_headroom_eur: float | None = None
    capacity_status: str = "unavailable"
    estimated_cost_bps: float | None = None
    stressed_cost_bps: float | None = None
    cost_data_quality: str = "unavailable"
    bid_eur: float | None = None
    ask_eur: float | None = None
    quote_mid_eur: float | None = None
    nav_eur: float | None = None
    premium_discount_bps: float | None = None
    nav_freshness: str = "unavailable"
    fx_status: str = "unavailable"
    fx_rate_to_eur: float | None = None
    fx_rate_as_of: str | None = None
    fx_source_snapshot: str | None = None
    fx_reason: str | None = None
    underlying_liquidity_eur: float | None = None
    primary_market_capacity_eur: float | None = None
    primary_market_minimum_eur: float | None = None
    primary_market_status: str = "unavailable_not_exchange_volume"
    quote_status: str = "unavailable"
    quote_freshness: str = "unavailable"
    quote_age_hours: float | None = None
    stale_quote: bool | None = None
    off_hours_quote: bool | None = None
    missing_evidence: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    source_id: str = "unavailable"
    source_authority: str = "derived_local_ohlcv"
    execution_allowed: bool = False

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _scope_prices(price_history: pd.DataFrame, instrument_id: str, as_of: object = None) -> pd.DataFrame:
    frame = price_history.copy()
    identity_columns = [column for column in _QUOTE_ID_COLUMNS if column in frame.columns]
    if identity_columns:
        # Every populated identity column must name this instrument (as for quotes); a row whose
        # identity columns disagree is rejected instead of trusting the first column present.
        frame = frame[_quote_identity_matches(frame, identity_columns, str(instrument_id))]
    if "date" not in frame.columns:
        return pd.DataFrame()
    frame["_date"] = pd.to_datetime(frame["date"], errors="coerce", utc=True, format="mixed")
    frame = frame[frame["_date"].notna()]
    cutoff = None
    if as_of is not None:
        cutoff = _as_of_timestamp(as_of, None)
        if cutoff is None:
            return pd.DataFrame()
        frame = frame[frame["_date"].le(cutoff)]
    if "known_at" in frame.columns:
        frame["_known_at"] = pd.to_datetime(frame["known_at"], errors="coerce", utc=True, format="mixed")
        if cutoff is not None:
            # A revision learned after the cutoff, or one whose known_at cannot be parsed, was not knowable.
            frame = frame[frame["_known_at"].notna() & frame["_known_at"].le(cutoff)]
        # Several revisions of one close: keep the most recently known (never an input-order accident).
        frame = frame.sort_values(["_date", "_known_at"], kind="stable", na_position="first")
    else:
        frame = frame.sort_values("_date", kind="stable")
    return frame.drop_duplicates("_date", keep="last")


def _identity_values(frame: pd.DataFrame, identity_columns: list[str]) -> pd.DataFrame:
    return pd.DataFrame(
        {column: frame[column].map(lambda value: _text(value) if pd.api.types.is_scalar(value) and not pd.isna(value) else None) for column in identity_columns},
        index=frame.index,
    )


def price_history_by_instrument(price_history: pd.DataFrame) -> Callable[[object], pd.DataFrame]:
    """Index ``price_history`` by quote identity once; the lookup returns an instrument's candidate rows in input order.

    A row is in scope for an instrument only when every populated identity column names it (``_scope_prices``), so a
    row belongs to at most one instrument. ``calculate_etf_liquidity`` on the returned rows gives the same report as on
    the full frame, without one full-frame identity scan per instrument. With no identity column every row is in scope.
    """

    identity_columns = [column for column in _QUOTE_ID_COLUMNS if column in price_history.columns]
    if not identity_columns:
        return lambda _instrument: price_history
    values = _identity_values(price_history, identity_columns).to_numpy(dtype=object)
    present = ~pd.isna(values)
    first = values[np.arange(len(values)), present.argmax(axis=1)]
    single = present.any(axis=1) & np.all(~present | (values == first[:, None]), axis=1)
    labels = np.where(single, first, None)
    positions = pd.Series(labels, dtype=object).groupby(labels, sort=False).indices
    empty = price_history.iloc[0:0]

    def rows(instrument: object) -> pd.DataFrame:
        found = positions.get(str(instrument or "").strip() or "unknown")
        return empty if found is None else price_history.iloc[found]

    return rows


def _quote_identity_matches(frame: pd.DataFrame, identity_columns: list[str], instrument_id: str) -> pd.Series:
    populated = _identity_values(frame, identity_columns)
    matches = populated.apply(lambda column: column.eq(instrument_id), axis=0)
    has_value = populated.notna()
    conflicting = (has_value & ~matches).any(axis=1)
    return matches.any(axis=1) & ~conflicting


def _scope_quote(quote_evidence: pd.DataFrame | Mapping[str, object] | None, instrument_id: str, cutoff: pd.Timestamp | None = None) -> pd.DataFrame:
    if isinstance(quote_evidence, Mapping):
        frame = pd.DataFrame([dict(quote_evidence)])
    elif isinstance(quote_evidence, pd.DataFrame):
        frame = quote_evidence.copy()
    else:
        return pd.DataFrame()
    identity_columns = [column for column in _QUOTE_ID_COLUMNS if column in frame.columns]
    if not identity_columns:
        return pd.DataFrame()
    # Every populated identity column must name this instrument. A row whose identity columns
    # disagree (for example instrument_id and etf_id naming different instruments) is rejected.
    frame = frame[_quote_identity_matches(frame, identity_columns, str(instrument_id))]
    timestamp_column = next((column for column in ("quote_timestamp", "timestamp", "as_of", "date") if column in frame.columns), None)
    if timestamp_column is None:
        return pd.DataFrame()
    frame["_timestamp"] = pd.to_datetime(frame[timestamp_column], errors="coerce", utc=True, format="mixed")
    frame = frame[frame["_timestamp"].notna()]
    if cutoff is not None:
        frame = frame[frame["_timestamp"].le(cutoff)]
        # A quote stamped before the cutoff but learned after it was not knowable at the decision time. A row whose
        # known_at is present but unparseable cannot prove it was known, so it is dropped as well.
        if "known_at" in frame.columns:
            known = pd.to_datetime(frame["known_at"], errors="coerce", utc=True, format="mixed")
            frame = frame[known.notna() & known.le(cutoff)]
    return frame.sort_values("_timestamp", kind="stable").reset_index(drop=True)


def _quote_value(row: Mapping[str, object], *names: str) -> float | None:
    for name in names:
        value = _positive(row.get(name))
        if value is not None:
            return value
    return None


def _quote_context(quote_evidence: pd.DataFrame | Mapping[str, object] | None, instrument_id: str, as_of: object, latest_price_date: object, native_currency: str | None = None) -> dict[str, object]:
    reference = _as_of_timestamp(as_of, latest_price_date)
    frame = _scope_quote(quote_evidence, instrument_id, reference)
    if frame.empty:
        if isinstance(quote_evidence, Mapping):
            has_quote_records = bool(quote_evidence)
            has_identity = any(column in quote_evidence for column in _QUOTE_ID_COLUMNS)
        elif isinstance(quote_evidence, pd.DataFrame):
            has_quote_records = not quote_evidence.empty
            has_identity = any(column in quote_evidence.columns for column in _QUOTE_ID_COLUMNS)
        else:
            has_quote_records = has_identity = False
        identity_matches = False
        raw_frame = pd.DataFrame([dict(quote_evidence)]) if isinstance(quote_evidence, Mapping) else quote_evidence
        if isinstance(raw_frame, pd.DataFrame) and not raw_frame.empty:
            id_columns = [column for column in _QUOTE_ID_COLUMNS if column in raw_frame.columns]
            identity_matches = bool(id_columns) and bool(_quote_identity_matches(raw_frame, id_columns, str(instrument_id)).any())
        missing = {"bid_ask", "nav", "quote_timestamp"}
        if has_quote_records and (not has_identity or not identity_matches):
            missing.add("quote_identity")
        return {
            "quote_status": "unavailable",
            "quote_freshness": "unavailable",
            "nav_freshness": "unavailable",
            "missing_evidence": missing,
        }
    row = frame.iloc[-1].to_dict()
    row_currency = _text(row.get("currency") or row.get("quote_currency"))
    allow_untyped = (row_currency or native_currency or "").upper() == "EUR"
    bid = _quote_value(row, "bid_eur")
    ask = _quote_value(row, "ask_eur")
    if allow_untyped:
        bid = bid if bid is not None else _quote_value(row, "bid")
        ask = ask if ask is not None else _quote_value(row, "ask")
    mid = (bid + ask) / 2.0 if bid is not None and ask is not None and ask >= bid else None
    nav = _quote_value(row, "nav_eur", "indicative_nav_eur")
    nav_currency = (_text(row.get("nav_currency")) or row_currency or native_currency or "").upper()
    if nav_currency == "EUR" and nav is None:
        nav = _quote_value(row, "nav", "indicative_nav")
    timestamp = _latest_timestamp(row.get("_timestamp")) or _latest_timestamp(row.get("quote_timestamp")) or _latest_timestamp(row.get("timestamp")) or _latest_timestamp(row.get("as_of"))
    age_hours = None
    stale = None
    if timestamp is not None and reference is not None:
        age_hours = (reference - timestamp).total_seconds() / 3600.0
        stale = age_hours > 24.0
    nav_timestamp_column = next((column for column in ("nav_timestamp", "nav_as_of") if column in row), None)
    nav_timestamp = _latest_timestamp(row.get(nav_timestamp_column)) if nav_timestamp_column else timestamp
    nav_identity = _text(row.get("nav_instrument_id")) or _text(row.get("nav_etf_id"))
    nav_identity_valid = nav_identity is None or nav_identity == instrument_id
    nav_timestamp_valid = (
        nav_timestamp is not None
        and timestamp is not None
        and reference is not None
        and nav_timestamp <= timestamp
        and nav_timestamp <= reference
        and (timestamp - nav_timestamp).total_seconds() <= 24.0 * 60.0 * 60.0
    )
    if not nav_identity_valid or not nav_timestamp_valid:
        nav = None
    session = (_text(row.get("session")) or _text(row.get("quote_session")) or "").casefold().replace("-", "_").replace(" ", "_")
    off_hours = session in _OFF_HOURS_SESSIONS if session else None
    freshness = "unavailable"
    if timestamp is None:
        freshness = "missing_timestamp"
    elif stale:
        freshness = "stale"
    elif off_hours:
        freshness = "off_hours"
    else:
        freshness = "fresh"
    missing: set[str] = set()
    if bid is None or ask is None or ask < (bid or 0):
        missing.add("bid_ask")
    if nav is None:
        missing.add("nav")
    if not nav_identity_valid:
        missing.add("nav_identity")
    if not nav_timestamp_valid:
        missing.add("nav_timestamp")
    if timestamp is None:
        missing.add("quote_timestamp")
    untyped_fields = (("bid", "bid_eur"), ("ask", "ask_eur"), ("nav", "nav_eur"), ("indicative_nav", "indicative_nav_eur"))
    if not allow_untyped and any(_positive(row.get(plain)) is not None and _positive(row.get(eur)) is None for plain, eur in untyped_fields):
        missing.add("quote_currency_not_eur")
    if stale:
        # B012-N001: a quote older than the freshness limit must not set spread, premium or cost.
        missing.update({"quote_stale", "bid_ask", "nav"})
        bid = ask = mid = nav = None
        nav_freshness_stale = True
    else:
        nav_freshness_stale = False
    quote_complete = mid is not None and nav is not None and timestamp is not None and not missing.intersection(
        {"bid_ask", "nav", "nav_identity", "nav_timestamp", "quote_timestamp", "quote_currency_not_eur"}
    )
    if nav is None:
        nav_freshness = "stale" if nav_freshness_stale else "unavailable"
    elif nav_timestamp_column is None:
        nav_freshness = "inherited_quote_timestamp"
    else:
        nav_freshness = "fresh" if nav_timestamp_valid else "unavailable"
    return {
        "quote_status": "available" if quote_complete else "unavailable",
        "quote_freshness": freshness,
        "nav_freshness": nav_freshness,
        "quote_age_hours": None if age_hours is None else round(age_hours, 4),
        "stale_quote": stale,
        "off_hours_quote": off_hours,
        "bid_eur": bid,
        "ask_eur": ask,
        "quote_mid_eur": mid,
        "nav_eur": nav,
        "quoted_spread_bps": None if mid is None else round((ask - bid) / mid * 10_000.0, 8),
        "premium_discount_bps": None if mid is None or nav is None else round((mid / nav - 1.0) * 10_000.0, 8),
        "underlying_liquidity_eur": _quote_value(row, "underlying_adv_eur", "underlying_liquidity_eur", "underlying_turnover_eur"),
        "primary_market_capacity_eur": _quote_value(row, "primary_market_capacity_eur", "creation_redemption_capacity_eur"),
        "primary_market_minimum_eur": _quote_value(row, "primary_market_minimum_eur", "creation_redemption_minimum_eur"),
        "primary_market_status": "available" if _quote_value(row, "primary_market_capacity_eur", "creation_redemption_capacity_eur") is not None else "unavailable_not_exchange_volume",
        "source_id": _text(row.get("source_id")) or _text(row.get("source")) or "local_quote_import",
        "source_authority": _text(row.get("source_authority")) or "imported_quote_evidence",
        "missing_evidence": missing,
    }


def _fx_context(fx_evidence: pd.DataFrame | None, native_currency: str | None, decision_time: object) -> dict[str, object]:
    currency = (native_currency or "").strip().upper()
    if currency == "EUR":
        return {
            "fx_status": "not_required",
            "fx_rate_to_eur": 1.0,
            "fx_rate_as_of": None,
            "fx_source_snapshot": None,
            "fx_reason": None,
        }
    if len(currency) != 3 or not currency.isalpha():
        return {
            "fx_status": "unavailable",
            "fx_rate_to_eur": None,
            "fx_rate_as_of": None,
            "fx_source_snapshot": None,
            "fx_reason": "A valid native currency is unavailable for dated FX conversion.",
        }
    if fx_evidence is None or fx_evidence.empty:
        return {
            "fx_status": "unavailable",
            "fx_rate_to_eur": None,
            "fx_rate_as_of": None,
            "fx_source_snapshot": None,
            "fx_reason": f"Dated {currency}/EUR FX evidence is missing.",
        }
    snapshot = build_fx_rate_snapshot(fx_evidence, decision_time=decision_time, known_at=decision_time)
    if not snapshot.available:
        return {
            "fx_status": "unavailable",
            "fx_rate_to_eur": None,
            "fx_rate_as_of": None,
            "fx_source_snapshot": snapshot.source_snapshot,
            "fx_reason": snapshot.reason or "A current point-in-time FX snapshot is unavailable.",
        }
    cross = fx_cross_rate(snapshot, currency, "EUR")
    if cross is None:
        return {
            "fx_status": "unavailable",
            "fx_rate_to_eur": None,
            "fx_rate_as_of": None,
            "fx_source_snapshot": snapshot.source_snapshot,
            "fx_reason": f"No unambiguous dated {currency}/EUR FX rate is available.",
        }
    return {
        "fx_status": "available",
        "fx_rate_to_eur": cross.rate,
        "fx_rate_as_of": None if cross.as_of_date is None else cross.as_of_date.isoformat(),
        "fx_source_snapshot": cross.source_snapshot,
        "fx_reason": None,
    }


def calculate_etf_liquidity(
    config: AppConfig,
    price_history: pd.DataFrame,
    instrument_id: str,
    *,
    order_value_eur: float = 0.0,
    horizon_days: int = 1,
    quote_evidence: pd.DataFrame | Mapping[str, object] | None = None,
    fx_evidence: pd.DataFrame | None = None,
    as_of: object = None,
    stress_multiplier: float = 1.0,
    primary_market_capacity_eur: float | None = None,
    primary_market_minimum_eur: float | None = None,
) -> EtfLiquidityReport:
    """Calculate local ETF liquidity, capacity and premium/discount evidence."""

    instrument = str(instrument_id or "").strip() or "unknown"
    frame = _scope_prices(price_history, instrument, as_of)
    if frame.empty:
        return _empty_report(instrument, "No dated local price history is available for ETF economics.")
    if "close" not in frame.columns or "volume" not in frame.columns:
        return _empty_report(instrument, "Price history lacks close or volume, so turnover capacity is unavailable.")
    close = pd.to_numeric(frame["close"], errors="coerce")
    # Missing volume stays NaN (never zero-filled): it is excluded from medians and leaves turnover unavailable.
    volume = pd.to_numeric(frame["volume"], errors="coerce")
    volume = volume.where(np.isfinite(volume) & volume.ge(0))
    valid = np.isfinite(close) & close.gt(0) & frame["_date"].notna()
    frame = frame.loc[valid].copy()
    close = close.loc[valid]
    volume = volume.loc[valid]
    if frame.empty:
        return _empty_report(instrument, "No positive dated close values are available for ETF economics.")
    turnover = close * volume
    # close * volume is in the instrument's native currency. Convert it only
    # through the canonical point-in-time FX snapshot; unknown or unverified
    # currency evidence leaves euro turnover unavailable.
    native_currency = _native_currency(config, frame, instrument)
    latest_date = frame["_date"].iloc[-1]
    # Without an explicit cutoff, the latest observed session is a date-only input.
    latest_session = latest_date.date()
    decision_time = _as_of_timestamp(as_of, latest_session)
    fx = _fx_context(fx_evidence, native_currency, decision_time)
    turnover_is_eur = fx["fx_rate_to_eur"] is not None
    fx_rate_to_eur = fx["fx_rate_to_eur"]
    recent = frame.tail(60).copy()
    recent_close = close.loc[recent.index]
    recent_volume = volume.loc[recent.index]
    recent_turnover = turnover.loc[recent.index]
    turnover_20 = _finite(recent_turnover.tail(20).median() * fx_rate_to_eur) if turnover_is_eur else None
    turnover_60 = _finite(recent_turnover.median() * fx_rate_to_eur) if turnover_is_eur else None
    # Capacity, order ratio and cost ADV need a positive finite 20-day turnover; zero or all-missing
    # volume is unavailable evidence, not a measured zero capacity.
    capacity_turnover = turnover_20 if turnover_20 is not None and turnover_20 > 0 else None
    high = pd.to_numeric(recent.get("high"), errors="coerce") if "high" in recent.columns else pd.Series(dtype=float)
    low = pd.to_numeric(recent.get("low"), errors="coerce") if "low" in recent.columns else pd.Series(dtype=float)
    valid_range = np.isfinite(high) & np.isfinite(low) & low.gt(0) & high.ge(low)
    spread = ((high - low) / recent_close).where(valid_range).dropna()
    spread_bps = _finite(spread.median() * 10_000.0) if not spread.empty else None
    spread_p95 = _finite(spread.quantile(0.95) * 10_000.0) if not spread.empty else None
    opening = pd.to_numeric(recent.get("open"), errors="coerce") if "open" in recent.columns else pd.Series(dtype=float)
    previous_close = recent_close.shift(1)
    gaps = ((opening / previous_close) - 1.0).abs().where(previous_close.gt(0)).dropna()
    gap_risk = _finite(gaps.quantile(0.95) * 10_000.0) if not gaps.empty else None
    adjusted = pd.to_numeric(frame.get("adjusted_close", close), errors="coerce")
    returns = adjusted.pct_change(fill_method=None).dropna()
    volatility = _finite(returns.tail(60).std()) if len(returns) >= 2 else None
    zero_days = int(recent_volume.eq(0).sum())
    observed_volume_days = int(recent_volume.count())
    zero_rate = zero_days / observed_volume_days if observed_volume_days else None
    quote = _quote_context(quote_evidence, instrument, as_of, latest_session, native_currency)
    effective_spread = quote.get("quoted_spread_bps") if quote.get("quoted_spread_bps") is not None else spread_bps
    spread_source = "quoted_bid_ask" if quote.get("quoted_spread_bps") is not None else "high_low_proxy" if spread_bps is not None else "unavailable"
    order = max(0.0, _finite(order_value_eur) or 0.0)
    horizon = max(1, int(horizon_days))
    participation = min(1.0, max(0.0, _finite(getattr(config.costs.cost_model, "max_participation_rate", 0.1)) or 0.1))
    exchange_capacity = capacity_turnover * participation * horizon if capacity_turnover is not None else None
    order_ratio = order / capacity_turnover if capacity_turnover and order > 0 else None
    headroom = exchange_capacity - order if exchange_capacity is not None and order > 0 else None
    if order <= 0:
        capacity_status = "not_requested" if exchange_capacity is not None else "unavailable"
    elif exchange_capacity is None:
        capacity_status = "blocked_missing_liquidity"
    elif order > exchange_capacity:
        capacity_status = "blocked_liquidity_policy"
    else:
        capacity_status = "within_configured_participation"
    cost = estimate_execution_cost(
        config,
        instrument,
        order,
        adv_eur=capacity_turnover,
        daily_volatility=volatility,
        quoted_spread_bps=effective_spread,
        gap_bps=gap_risk,
        stress_multiplier=1.0,
    )
    stressed = estimate_execution_cost(
        config,
        instrument,
        order,
        adv_eur=capacity_turnover,
        daily_volatility=volatility,
        quoted_spread_bps=effective_spread,
        gap_bps=gap_risk,
        stress_multiplier=max(1.0, _finite(stress_multiplier) or 1.0),
    )
    missing = set(quote.get("missing_evidence", set()))
    if capacity_turnover is None:
        missing.add("turnover")
    if not turnover_is_eur:
        missing.add("fx_rate_to_eur")
    if spread_bps is None:
        missing.add("spread_proxy")
    if gap_risk is None:
        missing.add("gap_risk")
    warnings: list[str] = []
    if not turnover_is_eur:
        warnings.append(
            f"{fx['fx_reason']} Euro turnover and exchange capacity are unavailable."
        )
    if zero_rate and zero_rate > 0:
        warnings.append(f"{zero_days} of {observed_volume_days} recent observed volumes are zero.")
    missing_volume_days = int(recent_volume.isna().sum())
    if missing_volume_days:
        warnings.append(f"{missing_volume_days} of {len(recent_volume)} recent rows have missing volume (not zero-filled).")
    if quote.get("stale_quote"):
        warnings.append("Imported quote evidence is stale relative to the selected price as-of date.")
    if quote.get("off_hours_quote"):
        warnings.append("Imported quote evidence is marked off-hours; it is not represented as regular-session depth.")
    if order > 0 and capacity_status.startswith("blocked"):
        warnings.append("The order preview exceeds the configured local liquidity policy and is blocked for research review.")
    status = "available" if len(frame) >= 20 else "partial"
    if len(missing) >= 4:
        status = "partial"
    return EtfLiquidityReport(
        instrument_id=instrument,
        status=status,
        message="ETF liquidity evidence is calculated from local adjusted OHLCV and optional imported quote records.",
        as_of=str(latest_date),
        rows=len(frame),
        rolling_turnover_eur_20d=None if turnover_20 is None else round(turnover_20, 8),
        rolling_turnover_eur_60d=None if turnover_60 is None else round(turnover_60, 8),
        median_daily_volume_20d=_finite(recent_volume.tail(20).median()),
        zero_volume_days_60d=zero_days,
        zero_volume_rate_60d=None if zero_rate is None else round(zero_rate, 8),
        spread_proxy_bps=spread_bps,
        spread_p95_bps=spread_p95,
        quoted_spread_bps=quote.get("quoted_spread_bps"),
        spread_source=spread_source,
        gap_risk_p95_bps=gap_risk,
        daily_volatility=volatility,
        latest_price=_finite(close.iloc[-1]),
        latest_volume=_finite(volume.iloc[-1]),
        exchange_capacity_eur=None if exchange_capacity is None else round(exchange_capacity, 8),
        order_value_eur=round(order, 8),
        horizon_days=horizon,
        order_to_daily_turnover=None if order_ratio is None else round(order_ratio, 8),
        capacity_headroom_eur=None if headroom is None else round(headroom, 8),
        capacity_status=capacity_status,
        estimated_cost_bps=cost.total_cost_bps,
        stressed_cost_bps=stressed.total_cost_bps,
        cost_data_quality=cost.data_quality,
        bid_eur=quote.get("bid_eur"),
        ask_eur=quote.get("ask_eur"),
        quote_mid_eur=quote.get("quote_mid_eur"),
        nav_eur=quote.get("nav_eur"),
        premium_discount_bps=quote.get("premium_discount_bps"),
        nav_freshness=str(quote.get("nav_freshness", "unavailable")),
        fx_status=str(fx["fx_status"]),
        fx_rate_to_eur=fx["fx_rate_to_eur"],
        fx_rate_as_of=fx["fx_rate_as_of"],
        fx_source_snapshot=fx["fx_source_snapshot"],
        fx_reason=fx["fx_reason"],
        underlying_liquidity_eur=quote.get("underlying_liquidity_eur"),
        primary_market_capacity_eur=primary_market_capacity_eur if primary_market_capacity_eur is not None else quote.get("primary_market_capacity_eur"),
        primary_market_minimum_eur=primary_market_minimum_eur if primary_market_minimum_eur is not None else quote.get("primary_market_minimum_eur"),
        primary_market_status="available" if (primary_market_capacity_eur is not None or quote.get("primary_market_capacity_eur") is not None) else str(quote.get("primary_market_status", "unavailable_not_exchange_volume")),
        quote_status=str(quote.get("quote_status", "unavailable")),
        quote_freshness=str(quote.get("quote_freshness", "unavailable")),
        quote_age_hours=quote.get("quote_age_hours"),
        stale_quote=quote.get("stale_quote"),
        off_hours_quote=quote.get("off_hours_quote"),
        missing_evidence=tuple(sorted(missing)),
        warnings=tuple(warnings),
        source_id=str(quote.get("source_id", "derived_local_ohlcv")),
        source_authority=str(quote.get("source_authority", "derived_local_ohlcv")),
    )


__all__ = ["ETF_ECONOMICS_MODEL_ID", "EtfLiquidityReport", "calculate_etf_liquidity", "price_history_by_instrument"]
