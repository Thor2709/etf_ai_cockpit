from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np
import pandas as pd

from etf_cockpit.data.fx_data import EurRateSeries, eur_rate_book, major_currency
from etf_cockpit.features.drawdown import drawdown, rolling_max_drawdown
from etf_cockpit.features.liquidity import liquidity_score
from etf_cockpit.features.momentum import momentum, weighted_momentum
from etf_cockpit.features.returns import daily_log_returns, horizon_log_returns
from etf_cockpit.features.trend import simple_moving_average
from etf_cockpit.features.volatility import ewma_volatility, realised_volatility


# Broad-market anchor for relative strength when no canonical benchmark evidence is bound:
# the accumulating FTSE All-World tracker, whose adjusted close is a total-return series.
RELATIVE_STRENGTH_FALLBACK_ANCHOR = "VWCE"


# Bumped whenever a feature formula changes so derived feature caches written by an older
# algorithm are never reused (the cache key binds this version).
FEATURE_ALGORITHM_VERSION = "features-4"

# Price features that feed the score are computed on an EUR total-return basis (adjusted close x the
# session's FX rate to EUR); ``last_price`` stays in the listing currency for display only.
CURRENCY_BASIS_EUR = "EUR"
FX_UNAVAILABLE_REASON = "fx_unavailable"
FX_NOT_REQUIRED = "not_required"

# Scale of a normal distribution from the mean absolute deviation (sqrt(pi / 2)); used only when
# more than half of the values are equal and the median absolute deviation collapses to zero.
_MEAN_ABS_DEVIATION_SCALE = 1.2533


def robust_zscore(values: pd.Series) -> pd.Series:
    """Robust z-score clipped to +-3; unavailable (all NaN) when no finite scale exists.

    A zero MAD (over half of the values equal) falls back to the scaled mean absolute
    deviation so real outliers keep their sign; a constant series has no scale and is
    unavailable rather than neutral.
    """

    # Non-finite inputs (inf) carry no usable position: they stay unavailable (NaN) and never distort the scale.
    values = pd.to_numeric(values, errors="coerce").where(lambda series: np.isfinite(series))
    median = values.median(skipna=True)
    deviation = (values - median).abs()
    denom = 1.4826 * deviation.median(skipna=True)
    if not np.isfinite(denom) or denom == 0:
        denom = _MEAN_ABS_DEVIATION_SCALE * deviation.mean(skipna=True)
    if not np.isfinite(denom) or denom == 0:
        return pd.Series(float("nan"), index=values.index)
    return ((values - median) / denom).clip(-3, 3)


def robust_zscore_by_group(values: pd.Series, groups: pd.Series) -> pd.Series:
    """``robust_zscore`` computed separately inside each group (for example asset class).

    A row's z-score depends only on the members of its own group, so adding an instrument of
    another group never changes it. Every row must carry a group label.
    """

    result = pd.Series(float("nan"), index=values.index, dtype=float)
    labels = groups.reindex(values.index)
    for _, members in values.groupby(labels, sort=False):
        result.loc[members.index] = robust_zscore(members)
    return result


@dataclass(frozen=True)
class EurBasisPrices:
    """Prices translated to EUR plus the reasons an instrument has no EUR basis."""

    frame: pd.DataFrame
    unavailable: dict[str, str]
    first_gap: dict[str, date]
    binding: dict[str, object]


def _session_days(values: pd.Series) -> pd.Series:
    return pd.to_datetime(values, errors="coerce").dt.date


def _resolve_quote_currencies(
    frame: pd.DataFrame, configured_currency: Mapping[str, str] | None
) -> tuple[dict[str, str], dict[str, str]]:
    """Per instrument: major quote currency, or the reason it cannot be established."""

    configured_currency = configured_currency or {}
    resolved: dict[str, str] = {}
    problems: dict[str, str] = {}
    for etf_id, group in frame.groupby("etf_id", sort=False):
        key = str(etf_id)
        configured = major_currency(configured_currency.get(key))
        row_currencies: set[str] = set()
        if "currency" in group.columns:
            row_currencies = {code for code in map(major_currency, group["currency"].unique()) if code is not None}
        if len(row_currencies) > 1 or (configured is not None and row_currencies and row_currencies != {configured}):
            problems[key] = (
                f"{FX_UNAVAILABLE_REASON}: price rows carry quote currency "
                f"{', '.join(sorted(row_currencies))} that conflicts with the configured {configured or 'unknown'}"
            )
            continue
        currency = configured or (next(iter(row_currencies)) if row_currencies else None)
        if currency is None:
            problems[key] = f"{FX_UNAVAILABLE_REASON}: the quote currency is unknown, so no EUR basis can be built"
            continue
        resolved[key] = currency
    return resolved, problems


def fx_basis_binding(
    prices: pd.DataFrame,
    fx_rates: pd.DataFrame | None,
    *,
    configured_currency: Mapping[str, str] | None,
    known_by: date | datetime | str | None,
) -> dict[str, object]:
    """Identity of the FX series behind the EUR basis (feeds the feature run hash and cache binding).

    ``fx_snapshot_checksum`` is ``not_required`` when every instrument is quoted in EUR; otherwise it
    hashes the known FX rows over the price window, so an FX revision changes it.
    """

    binding: dict[str, object] = {"currency_basis": CURRENCY_BASIS_EUR, "fx_snapshot_checksum": FX_NOT_REQUIRED}
    if prices.empty or not {"etf_id", "date"}.issubset(prices.columns):
        return binding
    resolved, problems = _resolve_quote_currencies(prices, configured_currency)
    if not problems and all(currency == "EUR" for currency in resolved.values()):
        return binding
    days = _session_days(prices["date"]).dropna()
    if days.empty:
        return binding
    binding["fx_snapshot_checksum"] = eur_rate_book(fx_rates, known_by=known_by).identity(min(days), max(days))
    return binding


def eur_basis_prices(
    prices: pd.DataFrame,
    fx_rates: pd.DataFrame | None,
    *,
    configured_currency: Mapping[str, str] | None,
    known_by: date | datetime | str | None,
    start: date | None = None,
) -> EurBasisPrices:
    """Translate ``adjusted_close`` to EUR with the same-session FX rate (canonical FX path).

    ``start``: the declared window start after warm-up rows; FX gaps before it are not counted (``first_gap``, reasons).

    A session without a usable, point-in-time, non-stale and unambiguous rate keeps a missing EUR
    price, so every feature touching it is unavailable; the listing-currency price is never used
    in its place and no rate is ever defaulted to 1. The original series is kept in
    ``adjusted_close_local`` for display.
    """

    binding = fx_basis_binding(prices, fx_rates, configured_currency=configured_currency, known_by=known_by)
    if prices.empty or not {"etf_id", "date", "adjusted_close"}.issubset(prices.columns):
        return EurBasisPrices(prices.copy(), {}, {}, binding)
    frame = prices.copy()
    frame["adjusted_close_local"] = frame["adjusted_close"]
    frame["adjusted_close"] = pd.to_numeric(frame["adjusted_close"], errors="coerce").astype(float)
    # The traded close feeds liquidity_score (money turnover): it is converted with the same rate as
    # adjusted_close so turnover is in EUR; the listing-currency close is kept in ``close_local``.
    has_close = "close" in frame.columns
    if has_close:
        frame["close_local"] = frame["close"]
        frame["close"] = pd.to_numeric(frame["close"], errors="coerce").astype(float)
    days = _session_days(frame["date"])
    resolved, problems = _resolve_quote_currencies(frame, configured_currency)
    unavailable: dict[str, str] = {}
    first_gap: dict[str, date] = {}
    # One rate series per currency over the days of all its instruments (a day's rate does not depend on the
    # other days asked), then every row at once; the per-instrument bookkeeping below reads row positions only.
    groups = frame.groupby("etf_id", sort=False).indices
    day_values = days.to_numpy(dtype=object)
    valid = days.notna().to_numpy()
    rate = np.full(len(frame), np.nan)
    foreign = np.zeros(len(frame), dtype=bool)
    blocked = np.zeros(len(frame), dtype=bool)
    by_currency: dict[str, list[np.ndarray]] = {}
    for etf_id, rows in groups.items():
        key = str(etf_id)
        if key in problems:
            blocked[rows] = True
        elif resolved[key] != "EUR":
            by_currency.setdefault(resolved[key], []).append(rows)
    series_by_currency: dict[str, EurRateSeries] = {}
    if by_currency:
        book = eur_rate_book(fx_rates, known_by=known_by)
        for currency, parts in by_currency.items():
            rows = np.concatenate(parts)
            series = book.series(currency, sorted(set(day_values[rows[valid[rows]]])))
            series_by_currency[currency] = series
            rate[rows] = days.iloc[rows].map(series.rates.to_dict()).to_numpy(dtype=float)
            foreign[rows] = True
    adjusted = frame["adjusted_close"].to_numpy(dtype=float)
    frame["adjusted_close"] = np.where(blocked, np.nan, np.where(foreign, adjusted * rate, adjusted))
    if has_close:
        close = frame["close"].to_numpy(dtype=float)
        frame["close"] = np.where(blocked, np.nan, np.where(foreign, close * rate, close))
    missing = foreign & np.isnan(rate) & frame["adjusted_close_local"].notna().to_numpy()
    for etf_id, rows in groups.items():
        key = str(etf_id)
        if key in problems:
            unavailable[key] = problems[key]
            member = [day for day in day_values[rows[valid[rows]]] if start is None or day >= start]
            if member:
                first_gap[key] = min(member)
            continue
        gaps = rows[missing[rows] & valid[rows]]
        gap_days = sorted(day for day in set(day_values[gaps]) if start is None or day >= start)
        if not gap_days:
            continue
        first_gap[key] = gap_days[0]
        latest = max(day_values[rows[valid[rows]]])
        if latest in gap_days:
            currency = resolved[key]
            unavailable[key] = (
                f"{FX_UNAVAILABLE_REASON}: {currency}/EUR rate unavailable for the latest session "
                f"{latest.isoformat()} ({series_by_currency[currency].reasons.get(latest)}); {len(gap_days)} session(s) lack FX in the window"
            )
    return EurBasisPrices(frame, unavailable, first_gap, binding)


def attach_eur_basis(features: pd.DataFrame, eur: EurBasisPrices) -> pd.DataFrame:
    """Label ``features`` with their currency basis and blank state that remembers a missing FX session."""

    features.attrs["currency_basis"] = CURRENCY_BASIS_EUR
    features.attrs["fx_unavailable"] = dict(eur.unavailable)
    features.attrs["fx_binding"] = dict(eur.binding)
    # The running peak behind ``drawdown_current`` spans the whole history: once an FX session is
    # missing the peak (and so the drawdown) is unknown from then on.
    if {"etf_id", "date", "drawdown_current"}.issubset(features.columns):
        for etf_id, first in eur.first_gap.items():
            mask = features["etf_id"].astype(str).eq(etf_id) & features["date"].ge(first)
            features.loc[mask, "drawdown_current"] = float("nan")
    return features


def _instrument_bounds(ids: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(offsets, position) of rows sorted by instrument: group bounds for the kernels and the row number inside each."""

    offsets = np.r_[np.flatnonzero(np.r_[True, ids[1:] != ids[:-1]]), len(ids)].astype(np.int64)
    return offsets, np.arange(len(ids)) - np.repeat(offsets[:-1], np.diff(offsets))


def compute_features(prices: pd.DataFrame, benchmark_etf_id: str | None = None, *, start: date | None = None) -> pd.DataFrame:
    """Features per (instrument, date). With ``start`` the rows before it are warm-up history (T-A01): they feed the
    rolling features but are not output, and the path-dependent ones (running peak, EWMA) start at ``start``."""

    frame = prices.copy().sort_values(["etf_id", "date"])
    if frame.empty:
        return pd.DataFrame(columns=["date", "etf_id"])
    frame["date"] = pd.to_datetime(frame["date"]).dt.date
    # One row per (instrument, date): an equal duplicate must not shift every rolling horizon by a row.
    # Conflicting duplicates are blocked by price validation before features are computed.
    frame = frame.drop_duplicates(["etf_id", "date"], keep="last")
    benchmark_prices: pd.Series | None = None

    if benchmark_etf_id and benchmark_etf_id in set(frame["etf_id"]):
        benchmark_prices = frame[frame["etf_id"] == benchmark_etf_id].set_index("date")["adjusted_close"].astype(float)

    # All instruments at once: rows sorted by (instrument, date); ``offsets`` bound each instrument for the
    # rolling kernels and every shifted value is masked inside its own instrument (``position >= horizon``).
    frame = frame[frame["etf_id"].notna()].sort_values(["etf_id", "date"]).reset_index(drop=True)
    ids = frame["etf_id"].to_numpy()
    offsets, position = _instrument_bounds(ids)
    price = frame["adjusted_close"].astype(float)
    log_ret = daily_log_returns(price).where(position >= 1)
    returns = {horizon: horizon_log_returns(price, horizon).where(position >= horizon) for horizon in (5, 20, 60, 120, 180)}
    sma = {window: simple_moving_average(price, window, offsets=offsets) for window in (50, 100, 200)}
    columns = (
        {
            "date": frame["date"].to_numpy(),
            "etf_id": ids,
            "return_1d_log": log_ret.to_numpy(),
            "return_5d_log": returns[5].to_numpy(),
            "return_20d_log": returns[20].to_numpy(),
            "return_60d_log": returns[60].to_numpy(),
            "momentum_20d": returns[20].to_numpy(),
            "momentum_60d": returns[60].to_numpy(),
            "momentum_120d": returns[120].to_numpy(),
            "momentum_180d": returns[180].to_numpy(),
            # B-04 challengers only: no live score weight pending #811 evaluation.
            "momentum_252d_skip_20d": momentum(price, 252, skip=20).where(position >= 252).to_numpy(),
            "sma_50": sma[50].to_numpy(),
            "sma_100": sma[100].to_numpy(),
            "sma_200": sma[200].to_numpy(),
            "trend_100": (price > sma[100]).where(sma[100].notna()).astype(float).to_numpy(),
            "trend_200": (price > sma[200]).where(sma[200].notna()).astype(float).to_numpy(),
            "trend_slope": (sma[100] / sma[200] - 1).to_numpy(),
            "vol_20d_ann": realised_volatility(log_ret, 20, offsets=offsets).to_numpy(),
            "vol_60d_ann": realised_volatility(log_ret, 60, offsets=offsets).to_numpy(),
            "vol_120d_ann": realised_volatility(log_ret, 120, offsets=offsets).to_numpy(),
            "ewma_vol_ann": ewma_volatility(log_ret, offsets=offsets).to_numpy(),
            "drawdown_current": drawdown(price, offsets=offsets).to_numpy(),
            "drawdown_60d_max": rolling_max_drawdown(price, 60, offsets=offsets).to_numpy(),
            "drawdown_120d_max": rolling_max_drawdown(price, 120, offsets=offsets).to_numpy(),
            "liquidity_score": liquidity_score(
                frame["volume"], price=frame["close"] if "close" in frame.columns else None, offsets=offsets
            ).to_numpy(),
            # Display only: the listing-currency price (EUR-basis frames keep it in adjusted_close_local).
            "last_price": (
                frame["adjusted_close_local"] if "adjusted_close_local" in frame.columns else frame["adjusted_close"]
            ).astype(float).to_numpy(),
        }
    )
    if benchmark_prices is not None:
        dates = pd.Series(columns["date"])
        columns["relative_strength_60d"] = _relative_strength(returns[60], dates, position, benchmark_prices, 60)
        columns["relative_strength_120d"] = _relative_strength(returns[120], dates, position, benchmark_prices, 120)
        # The benchmark measured against itself carries no information: unavailable, not neutral.
        for name in ("relative_strength_60d", "relative_strength_120d"):
            columns[name][ids == benchmark_etf_id] = float("nan")
    else:  # no comparator: relative strength is unavailable, never the own return relabelled
        columns["relative_strength_60d"] = columns["relative_strength_120d"] = np.full(len(ids), float("nan"))
    keep = None if start is None else (frame["date"] >= start).to_numpy()  # per instrument a suffix of its rows
    if keep is not None and not keep.all():
        # warm-up rows feed the rolling features but are not output; each column is cut in place (no second table)
        for name in list(columns):
            columns[name] = columns[name][keep]
        ids = ids[keep]
    if keep is not None:
        # the path-dependent features (running peak, EWMA) start at the declared window
        window_price = price[keep].reset_index(drop=True)
        window_offsets, window_position = _instrument_bounds(ids)
        columns["ewma_vol_ann"] = ewma_volatility(daily_log_returns(window_price).where(window_position >= 1), offsets=window_offsets).to_numpy()
        columns["drawdown_current"] = drawdown(window_price, offsets=window_offsets).to_numpy()
    strength = {name: columns.pop(name) for name in ("relative_strength_60d", "relative_strength_120d")}
    out = pd.DataFrame(columns)
    del columns
    out["weighted_momentum_vol_scaled"] = weighted_momentum(out, volatility=out["vol_60d_ann"])
    for name, values in strength.items():
        out[name] = values
    return out.sort_values(["date", "etf_id"], ignore_index=True)  # no second copy of the table (T-J11b, X-18)


# Exchanges close on different days; a benchmark close is reused for at most this many
# calendar days after it was observed (never a later close, so no look-ahead).
BENCHMARK_AS_OF_MAX_GAP_DAYS = 5


def _relative_strength(
    own_return: pd.Series, dates: pd.Series, position: np.ndarray, benchmark: pd.Series, horizon: int
) -> np.ndarray:
    """Own horizon log return minus the benchmark return over the same calendar window.

    The window starts on the instrument's own observation ``horizon`` sessions back (``position`` is the
    row number inside the instrument); the benchmark is read as-of that same start and end instant, so
    exchanges with different holiday calendars are never compared over mismatched dates.
    """

    start_dates = dates.shift(horizon).where(position >= horizon)
    valid = start_dates.notna().to_numpy()
    benchmark_end = _benchmark_as_of(benchmark, pd.Index(dates)).to_numpy(dtype=float)
    benchmark_start = np.full(len(dates), np.nan)
    if valid.any():
        benchmark_start[valid] = _benchmark_as_of(benchmark, pd.Index(start_dates[valid])).to_numpy(dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        benchmark_return = np.log(benchmark_end / benchmark_start)
    return own_return.to_numpy() - benchmark_return


def _benchmark_as_of(benchmark: pd.Series, dates: pd.Index) -> pd.Series:
    """Benchmark value at its latest observation on or before each date (as-of join)."""

    source = benchmark.dropna()
    source.index = pd.to_datetime(source.index)
    source = source[~source.index.duplicated(keep="last")].sort_index()
    target = pd.to_datetime(pd.Index(dates))
    if source.empty:
        return pd.Series(float("nan"), index=dates)
    aligned = source.reindex(target, method="ffill", tolerance=pd.Timedelta(days=BENCHMARK_AS_OF_MAX_GAP_DAYS))
    return pd.Series(aligned.values, index=dates)


def latest_features(features: pd.DataFrame, as_of_date: date | None = None) -> pd.DataFrame:
    frame = features.copy()
    if frame.empty:
        return frame
    frame["date"] = pd.to_datetime(frame["date"]).dt.date
    if as_of_date is not None:
        frame = frame[frame["date"] <= as_of_date]
    return frame.sort_values("date").groupby("etf_id", as_index=False).tail(1).reset_index(drop=True)
