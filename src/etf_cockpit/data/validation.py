from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date, datetime, time, timezone
from functools import lru_cache
import json

import numpy as np
import pandas as pd

from etf_cockpit.core.config import AppConfig, _load_universe_config
from etf_cockpit.core.exceptions import ConfigError
from etf_cockpit.core.paths import CONFIG_DIR
from etf_cockpit.core.types import DataQualityIssue, DataQualityReport
from etf_cockpit.data.etf_economics import resolve_listing_calendar
from etf_cockpit.data.market_calendar import MarketCalendarService, MarketClockError
from etf_cockpit.data.provenance import calendar_staleness_status, metadata_from_frame, price_staleness_status

_MINOR_UNIT_CURRENCIES = frozenset({"GBp", "GBX", "ILA", "ZAc"})


def _normalise_currency_unit(value: object) -> str:
    """Return canonical currency unit while keeping minor-unit codes (GBp/GBX/ILA/ZAc) distinct from major ISO."""

    if value is None:
        return ""
    if not isinstance(value, str) and pd.isna(value):  # type: ignore[call-overload]
        return ""
    text = str(value).strip()
    if not text:
        return ""
    return text if text in _MINOR_UNIT_CURRENCIES else text.upper()


# Scope these warnings to 252 scoring sessions plus 60 warm-up sessions at effective_as_of.
PRICE_WARNING_LOOKBACK_SESSIONS = 252 + 60

REQUIRED_PRICE_COLUMNS = {
    "date",
    "etf_id",
    "open",
    "high",
    "low",
    "close",
    "adjusted_close",
    "volume",
    "currency",
}

REQUIRED_HOLDINGS_COLUMNS = {
    "as_of_date",
    "etf_id",
    "units",
    "market_price",
    "market_value_eur",
    "current_weight",
    "source",
}


def invalid_ohlc_mask(frame: pd.DataFrame) -> pd.Series:
    """Rows with impossible OHLC values; the one rule for both the import quarantine and the validation block."""
    return (
        (frame["open"] <= 0)
        | (frame["close"] <= 0)
        | (frame["high"] <= 0)
        | (frame["low"] <= 0)
        | (frame["high"] < frame["low"])
        | (frame["high"] < frame["open"])
        | (frame["high"] < frame["close"])
        | (frame["low"] > frame["open"])
        | (frame["low"] > frame["close"])
    )


@lru_cache(maxsize=1 << 16)
def _business_days_between(start: date, end: date) -> int:
    if start >= end:
        return 0
    return len(pd.bdate_range(pd.Timestamp(start) + pd.offsets.BDay(1), pd.Timestamp(end)))


def _missing_price_days(
    group: pd.DataFrame,
    as_of_date: date,
    calendar: MarketCalendarService | None,
    calendar_resolver: Callable[[str], str | None] | None,
    weekdays: pd.DatetimeIndex,
    span: tuple[date, date],
) -> tuple[int, str]:
    """Use explicit identity evidence, or the configured listing exchange if absent.

    ``weekdays`` covers ``span``, the first and last date of the whole validation; each instrument takes its slice.
    """
    dates = pd.DatetimeIndex(pd.to_datetime(group["date"]))
    days = weekdays[weekdays.searchsorted(dates.min()):weekdays.searchsorted(dates.max(), side="right")]
    missing = days.difference(dates)
    fallback = (len(missing), "Exchange calendar unknown or uncertified; weekday fallback.")
    if calendar is None:
        return fallback
    cutoff = datetime.combine(as_of_date, time.max, tzinfo=timezone.utc)
    if "calendar_identity" not in group:
        try:
            calendar_id = calendar_resolver(str(group["etf_id"].iloc[0])) if calendar_resolver else None
            if calendar_id is None:
                return fallback
            # One calendar per exchange: its window holds every instrument's own window (start >= first year - 3),
            # so it is built whenever theirs is, with the same sessions. Else the instrument's own window, as before.
            exchange = calendar._raw_calendar(calendar_id, span[1], earliest=date(span[0].year - 3, 1, 1))
            if exchange is None:
                exchange = calendar._raw_calendar(calendar_id, dates.max().date(), earliest=dates.min().date())
            if exchange is None:
                return fallback
            count = sum(
                exchange.is_session(str(day.date()))
                and not any(
                    correction.kind == "exceptional_closure"
                    for correction in calendar._active_corrections(calendar_id, day.date(), cutoff)
                )
                for day in missing
            )
        except (MarketClockError, TypeError, ValueError):
            return fallback
        return count, f"Exchange calendar {calendar_id}."
    identities: list[Mapping[str, object]] = []
    try:
        for value in group["calendar_identity"].dropna():
            identity = json.loads(value) if isinstance(value, str) else value
            if not isinstance(identity, Mapping):
                return fallback
            if identity not in identities:
                identities.append(identity)
        if len(identities) != 1:
            return fallback
        listing = MarketCalendarService.listing_from_identity_projection(identities[0])
    except (TypeError, ValueError):
        return fallback
    if listing.instrument_id != str(group["etf_id"].iloc[0]) or listing.valid_from > dates.min().date():
        return fallback
    try:
        count = sum(
            calendar.is_business_day(listing, day.date(), knowledge_cutoff=cutoff)
            for day in missing
        )
    except MarketClockError:
        return fallback
    return count, f"Exchange calendar {listing.calendar_id}."


def validate_prices(
    prices: pd.DataFrame,
    *,
    as_of_date: date | None = None,
    max_stale_business_days: int | None = None,
    warning_stale_business_days: int = 3,
    block_stale_business_days: int = 10,
    min_history_days: int = 252,
    config: AppConfig | None = None,
    calendar_resolver: Callable[[str], str | None] | None = None,
    with_metadata: bool = True,
) -> DataQualityReport:
    """``with_metadata=False`` returns the issues only, without the dataset metadata and its full-frame hash."""
    issues: list[DataQualityIssue] = []
    if prices.empty:
        return DataQualityReport(
            as_of_date=as_of_date or date.today(),
            issues=[DataQualityIssue("ALL", "block", "empty_prices", "No price rows are available.")],
        )

    missing = REQUIRED_PRICE_COLUMNS - set(prices.columns)
    if missing:
        return DataQualityReport(
            as_of_date=as_of_date or date.today(),
            issues=[DataQualityIssue("ALL", "block", "missing_columns", f"Missing price columns: {sorted(missing)}")],
        )

    frame = prices.copy(deep=False)  # columns are replaced below, never written in place
    etf_ids = frame["etf_id"]
    missing_id = etf_ids.isna() | (etf_ids.astype(str).str.strip() == "")
    if missing_id.any():
        # groupby would silently drop these rows: report them instead of losing them.
        issues.append(
            DataQualityIssue("ALL", "block", "missing_etf_id", f"{int(missing_id.sum())} price rows have a missing or empty instrument ID.")
        )
        frame = frame.loc[~missing_id].copy()
        if frame.empty:
            return DataQualityReport(as_of_date=as_of_date or date.today(), issues=issues)
    price_numeric_columns = ["open", "high", "low", "close", "adjusted_close", "volume"]
    any_nonfinite = np.zeros(len(frame), dtype=bool)
    for column in price_numeric_columns:
        values = pd.to_numeric(frame[column], errors="coerce")
        if values.dtype != frame[column].dtype:  # the assignment copies the column: only when to_numeric changed it
            frame[column] = values
        any_nonfinite |= ~np.isfinite(frame[column].to_numpy(dtype=float, na_value=np.nan))
    if any_nonfinite.any():
        affected = frame.loc[any_nonfinite, "etf_id"].astype(str).unique()
        for etf_id in affected:
            issues.append(DataQualityIssue(etf_id, "block", "invalid_price_values", "Required price values must be finite numbers."))
    parsed_dates = pd.to_datetime(frame["date"], errors="coerce")
    missing_date = parsed_dates.isna()
    if missing_date.any():
        # A NaT cannot be compared with a date: report the rows as a blocking issue and validate the rest.
        issues.append(
            DataQualityIssue("ALL", "block", "invalid_dates", f"{int(missing_date.sum())} price rows have a missing or unparsable date.")
        )
        frame = frame.loc[~missing_date].copy()
        parsed_dates = parsed_dates.loc[~missing_date]
        if frame.empty:
            return DataQualityReport(as_of_date=as_of_date or date.today(), issues=issues)
    # One date object per distinct session, shared by its rows: the same values as `parsed_dates.dt.date`.
    codes, sessions = pd.factorize(parsed_dates)
    frame["date"] = pd.Series(pd.Series(sessions).dt.date.to_numpy(object)[codes], index=parsed_dates.index)
    del parsed_dates, codes
    effective_as_of = as_of_date or max(frame["date"])
    future_rows = frame["date"] > effective_as_of
    future_counts = frame.loc[future_rows].groupby("etf_id", sort=False).size()
    for etf_id, count in future_counts.items():
        issues.append(
            DataQualityIssue(
                str(etf_id),
                "warning",
                "future_dated_rows",
                f"{int(count)} price rows are dated after the as-of date {effective_as_of} and are ignored for the decision.",
            )
        )
    known_ids = list(dict.fromkeys(frame["etf_id"]))
    known = frame.loc[~future_rows] if future_rows.any() else frame  # no needless full copy
    if known.empty:
        issues.append(DataQualityIssue("ALL", "block", "no_prices_at_as_of", f"No price rows are dated on or before {effective_as_of}."))
        return DataQualityReport(as_of_date=effective_as_of, issues=issues)
    value_columns = [*price_numeric_columns, "currency"]
    duplicate_mask = known.duplicated(["etf_id", "date"], keep=False)
    if duplicate_mask.any():
        for etf_id, group in known.loc[duplicate_mask].groupby("etf_id", sort=False):
            check_group = group.assign(currency=group["currency"].map(_normalise_currency_unit))
            conflicting = check_group.groupby("date")[value_columns].nunique(dropna=False).gt(1).any(axis=1)
            if conflicting.any():
                issues.append(
                    DataQualityIssue(
                        str(etf_id),
                        "block",
                        "conflicting_duplicate_rows",
                        f"{int(conflicting.sum())} dates carry duplicate rows with different prices.",
                    )
                )
            else:
                issues.append(
                    DataQualityIssue(
                        str(etf_id),
                        "warning",
                        "duplicate_rows",
                        f"{int(group.duplicated(['date']).sum())} equal duplicate rows were collapsed to one per date.",
                    )
                )
        known = known.drop_duplicates(["etf_id", "date"], keep="first")
    if max_stale_business_days is not None:
        block_stale_business_days = max_stale_business_days
        warning_stale_business_days = min(warning_stale_business_days, max_stale_business_days)
    latest_overall = max(known["date"])
    overall_stale_days = _business_days_between(latest_overall, effective_as_of)

    try:
        calendar = MarketCalendarService.from_correction_ledger(CONFIG_DIR / "market_calendar_corrections.yaml")
    except MarketClockError:
        calendar = None
    if "calendar_identity" not in known and calendar_resolver is None:
        try:
            universe = config.universe if config is not None else _load_universe_config(CONFIG_DIR)
            calendars = {item.id: resolve_listing_calendar(item.exchange, item.ticker, item.currency) for item in universe.etfs}
        except (ConfigError, OSError, TypeError, ValueError):
            calendars = {}
        calendar_resolver = calendars.get

    # Each instrument's rows by position, in stable date order: (etf_id, date) is unique here. No sorted full copy.
    known_dates = known["date"].to_numpy()
    span = (known_dates.min(), known_dates.max())
    weekdays = pd.bdate_range(*span)  # one range for all instruments, sliced per instrument
    positions = known.groupby("etf_id", sort=False).indices
    # Row-wise checks run once on all rows; each instrument reads its own positions.
    bad_ohlc_rows = invalid_ohlc_mask(known).to_numpy(dtype=bool, na_value=False)
    adjusted_missing_rows = (known["adjusted_close"].isna() | (known["adjusted_close"] <= 0)).to_numpy(dtype=bool, na_value=False)
    currency_cells = known["currency"]
    try:  # one normalised str per distinct unit; NA (-1) is ""
        currency_codes, currency_values = pd.factorize(currency_cells) if isinstance(currency_cells, pd.Series) else (None, [None])
    except Exception:  # an unhashable cell: the per-row expression below gives the old result or the old error
        currency_codes, currency_values = None, [None]
    if all(isinstance(value, str) for value in currency_values):
        currency_unit_rows = np.array([*map(_normalise_currency_unit, currency_values), ""], dtype=object)[currency_codes]
    else:  # also: factorize merges equal non-str values (1, 1.0, True) whose texts differ
        currency_unit_rows = known["currency"].map(_normalise_currency_unit).to_numpy(object)
    del currency_cells, currency_codes
    negative_volume_rows = (known["volume"] < 0).to_numpy(dtype=bool, na_value=False)
    zero_volume_rows = (known["volume"].fillna(0) == 0).to_numpy(dtype=bool, na_value=False)
    selected = [column for column in ("date", "etf_id", "adjusted_close", "calendar_identity") if column in known]
    group_columns = (
        pd.DataFrame({column: known[column] for column in selected}, copy=False)  # views: known[[...]] would copy them
        if known.columns.is_unique
        else known[selected]
    )
    for etf_id in known_ids:
        rows = positions.get(etf_id)
        order = rows[np.argsort(known_dates[rows], kind="stable")] if rows is not None else np.array([], dtype=np.intp)
        group = group_columns.iloc[order]
        if group.empty:
            issues.append(
                DataQualityIssue(
                    etf_id,
                    "block",
                    "insufficient_history",
                    f"Only 0 rows available on or before {effective_as_of}; {min_history_days} required for main signal.",
                )
            )
            continue
        latest = max(group["date"])
        stale_days = _business_days_between(latest, effective_as_of)
        if stale_days > block_stale_business_days:
            issues.append(
                DataQualityIssue(
                    etf_id,
                    "block",
                    "stale_data",
                    f"Latest price is {stale_days} business days old.",
                    latest,
                )
            )
        elif stale_days > warning_stale_business_days:
            issues.append(
                DataQualityIssue(
                    etf_id,
                    "warning",
                    "stale_data_warning",
                    f"Latest price is {stale_days} business days old.",
                    latest,
                )
            )
        if len(group) < min_history_days:
            issues.append(
                DataQualityIssue(
                    etf_id,
                    "block",
                    "insufficient_history",
                    f"Only {len(group)} rows available; {min_history_days} required for main signal.",
                    latest,
                )
            )
        bad_ohlc = int(bad_ohlc_rows[order].sum())
        if bad_ohlc:
            issues.append(DataQualityIssue(etf_id, "block", "invalid_ohlc", f"{bad_ohlc} invalid OHLC rows."))

        if adjusted_missing_rows[order].any():
            issues.append(
                DataQualityIssue(etf_id, "block", "missing_adjusted_close", "Adjusted close is missing or non-positive.")
            )

        currency_units = set(currency_unit_rows[order])
        if "" in currency_units:
            issues.append(DataQualityIssue(etf_id, "block", "missing_currency", "Currency metadata is missing."))
        distinct_currencies = sorted({unit for unit in currency_units if unit})
        if len(distinct_currencies) > 1:
            issues.append(
                DataQualityIssue(
                    etf_id,
                    "block",
                    "mixed_currency",
                    f"Instrument carries mixed quote currencies/units: {', '.join(distinct_currencies)}.",
                )
            )

        missing_days, calendar_message = _missing_price_days(
            group, effective_as_of, calendar, calendar_resolver, weekdays, span
        )
        if missing_days > 5:
            issues.append(
                DataQualityIssue(etf_id, "warning", "missing_trading_days", f"{missing_days} expected days missing. {calendar_message}")
            )

        # Only the tail is read: two 60-row rolling medians plus one diff need 2 * 59 + 1 rows before it.
        returns = np.log(group["adjusted_close"].tail(PRICE_WARNING_LOOKBACK_SESSIONS + 120).astype(float)).diff()
        rolling_median = returns.rolling(60, min_periods=30).median()
        mad = (returns - rolling_median).abs().rolling(60, min_periods=30).median()
        robust_sigma = 1.4826 * mad.replace(0, np.nan)
        outliers = (returns - rolling_median).abs() > 8 * robust_sigma
        if outliers.tail(PRICE_WARNING_LOOKBACK_SESSIONS).fillna(False).any():
            issues.append(DataQualityIssue(etf_id, "warning", "return_outlier", "One-day return exceeds 8 robust sigma."))

        negative_volume = int(negative_volume_rows[order].sum())
        if negative_volume:
            issues.append(DataQualityIssue(etf_id, "block", "negative_volume", f"{negative_volume} rows have negative volume."))

        if zero_volume_rows[order[-PRICE_WARNING_LOOKBACK_SESSIONS:]].any():
            issues.append(DataQualityIssue(etf_id, "warning", "zero_volume", "Volume is zero or missing for at least one row."))

    if not with_metadata:
        return DataQualityReport(as_of_date=effective_as_of, issues=issues)
    del known, positions, currency_unit_rows, group_columns  # free them before the full-frame hash
    source_name = "mixed"
    if "source" in frame.columns and frame["source"].notna().any():
        sources = sorted({str(value) for value in frame["source"].dropna().unique()})
        source_name = sources[0] if len(sources) == 1 else "mixed"
    currency = "mixed"
    if "currency" in frame.columns and frame["currency"].notna().any():
        currencies = sorted({str(value) for value in frame["currency"].dropna().unique()})
        currency = currencies[0] if len(currencies) == 1 else "mixed"
    metadata = metadata_from_frame(
        frame,
        source_name=source_name,
        source_type="prices",
        as_of_date=latest_overall,
        currency=currency,
        provider_or_manual_source=source_name,
        staleness_status=price_staleness_status(overall_stale_days),
        age_days=overall_stale_days,
        notes="Daily prices: OK <= 3 trading days, warning 4-10, block > 10.",
    )
    return DataQualityReport(as_of_date=effective_as_of, issues=issues, dataset_metadata=[metadata])


def validate_holdings(
    config: AppConfig,
    holdings: pd.DataFrame,
    *,
    as_of_date: date | None = None,
    fx_rates: pd.DataFrame | None = None,
) -> DataQualityReport:
    issues: list[DataQualityIssue] = []
    if holdings.empty:
        return DataQualityReport(
            as_of_date=as_of_date or date.today(),
            # Owner decision 2026-10-11: no holdings is a valid watchlist-only state, not a block.
            issues=[DataQualityIssue("ALL", "warning", "empty_holdings", "No portfolio holdings yet; watchlist mode.")],
        )

    missing = REQUIRED_HOLDINGS_COLUMNS - set(holdings.columns)
    if missing:
        return DataQualityReport(
            as_of_date=as_of_date or date.today(),
            issues=[DataQualityIssue("ALL", "block", "missing_holdings_columns", f"Missing holdings columns: {sorted(missing)}")],
        )

    frame = holdings.copy()
    frame["as_of_date"] = pd.to_datetime(frame["as_of_date"]).dt.date
    latest_overall = max(frame["as_of_date"])
    effective_as_of = as_of_date or latest_overall
    age_days = max((effective_as_of - latest_overall).days, 0)
    if latest_overall > effective_as_of:
        issues.append(
            DataQualityIssue(
                "ALL",
                "block",
                "future_holdings_date",
                f"Holdings snapshot date {latest_overall} is after validation date {effective_as_of}.",
                latest_overall,
            )
        )

    numeric_columns = ["units", "market_price", "market_value_eur", "current_weight"]
    for column in numeric_columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
        if not np.isfinite(frame[column].to_numpy(dtype=float, na_value=np.nan)).all():
            issues.append(DataQualityIssue("ALL", "block", f"invalid_{column}", f"Holdings column {column} contains missing, non-numeric or nonfinite values."))

    duplicate_etfs = frame[frame["etf_id"].duplicated()]["etf_id"].astype(str).unique()
    for etf_id in duplicate_etfs:
        issues.append(DataQualityIssue(etf_id, "block", "duplicate_holding", "ETF appears more than once in current holdings."))

    universe = config.universe.by_id()
    unknown_etfs = sorted(set(frame["etf_id"].astype(str)) - set(universe))
    for etf_id in unknown_etfs:
        issues.append(DataQualityIssue(etf_id, "block", "unknown_holding_etf", "Holding is not present in the configured ETF universe."))

    base_currency = config.targets.base_currency.upper()
    from etf_cockpit.data.fx_data import MINOR_UNIT_MAJOR_CURRENCY, major_currency  # fx_data imports this module

    for _, row in frame.iterrows():
        etf_id = str(row["etf_id"])
        if row["units"] < 0 or row["market_price"] <= 0 or row["market_value_eur"] < 0 or row["current_weight"] < 0:
            issues.append(DataQualityIssue(etf_id, "block", "invalid_holding_value", "Units, price, value or weight is invalid."))

        holding_label = _holding_currency(row, universe, base_currency)
        if not holding_label:
            issues.append(DataQualityIssue(etf_id, "block", "missing_holding_currency", "Holding currency is missing."))
            holding_label = base_currency
        # T-K04c (AUD-014.c): a minor-unit label (GBp) prices in hundredths of its major currency.
        holding_currency = major_currency(holding_label) or holding_label.upper()
        price_scale = 0.01 if holding_label in MINOR_UNIT_MAJOR_CURRENCY else 1.0

        fx_rate = 1.0
        fx_date: date | None = None
        if holding_currency != base_currency:
            fx_match = _fx_lookup(fx_rates, effective_as_of, holding_currency, base_currency)
            if fx_match is None:
                issues.append(
                    DataQualityIssue(
                        etf_id,
                        "block",
                        "missing_fx_rate",
                        f"{etf_id} uses {holding_currency}; a dated {holding_currency}/{base_currency} FX rate is required.",
                    )
                )
            else:
                fx_rate, fx_date = fx_match
                stale_days = _business_days_between(fx_date, effective_as_of)
                if stale_days > 10:
                    issues.append(
                        DataQualityIssue(
                            etf_id,
                            "block",
                            "stale_fx_rate",
                            f"{holding_currency}/{base_currency} FX rate is {stale_days} business days old.",
                            fx_date,
                        )
                    )
                elif stale_days > 3:
                    issues.append(
                        DataQualityIssue(
                            etf_id,
                            "warning",
                            "stale_fx_rate_warning",
                            f"{holding_currency}/{base_currency} FX rate is {stale_days} business days old.",
                            fx_date,
                        )
                    )

        expected_value = float(row["units"]) * float(row["market_price"]) * price_scale * fx_rate
        market_value = float(row["market_value_eur"])
        tolerance = max(1.0, abs(market_value) * 0.01)
        if abs(expected_value - market_value) > tolerance:
            severity = "block" if abs(expected_value - market_value) > max(5.0, abs(market_value) * 0.05) else "warning"
            code = "holding_fx_value_mismatch" if holding_currency != base_currency else "holding_value_mismatch"
            rate_text = f" using {holding_currency}/{base_currency} rate {fx_rate:.6f} from {fx_date}" if holding_currency != base_currency and fx_date else ""
            issues.append(
                DataQualityIssue(
                    etf_id,
                    severity,
                    code,
                    f"Units multiplied by market price{rate_text} does not reconcile with market_value_eur.",
                )
            )

        etf = universe.get(etf_id)
        effective_limit = min(config.risks.portfolio_limits.max_single_etf_weight, etf.max_weight if etf else 1.0)
        if float(row["current_weight"]) > effective_limit:
            issues.append(
                DataQualityIssue(
                    etf_id,
                    "warning",
                    "current_concentration_violation",
                    f"{etf_id} current_weight {float(row['current_weight']):.0%} exceeds max_single_etf_weight {effective_limit:.0%}; shown as portfolio context, not an analysis block.",
                )
            )

    total_weight = float(frame["current_weight"].sum())
    if total_weight > 1.005:
        issues.append(
            DataQualityIssue(
                "ALL",
                "block",
                "holdings_weight_above_100",
                f"Current holdings weights sum to {total_weight:.2%}; holdings plus cash cannot exceed 100%.",
            )
        )

    implied_cash_weight = max(0.0, 1.0 - total_weight)
    cash_min = max(config.targets.cash_min_weight, config.risks.portfolio_limits.cash_min_weight)
    if implied_cash_weight + 0.005 < cash_min:
        issues.append(
            DataQualityIssue(
                "CASH",
                "warning",
                "cash_minimum_breached",
                f"Implied cash weight is {implied_cash_weight:.2%}; minimum cash policy is {cash_min:.2%}. This is context for portfolio construction.",
            )
        )

    value_sum = float(frame["market_value_eur"].sum())
    if value_sum > 0 and total_weight > 0:
        normalised_weight = frame["current_weight"] / total_weight
        value_weight = frame["market_value_eur"] / value_sum
        mismatched = (normalised_weight - value_weight).abs() > 0.02
        for _, row in frame[mismatched].iterrows():
            issues.append(
                DataQualityIssue(
                    str(row["etf_id"]),
                    "warning",
                    "holding_weight_value_mismatch",
                    "Current weight does not reconcile with market value share.",
                )
            )

    staleness = calendar_staleness_status("etf_holdings", age_days)
    if staleness == "block":
        issues.append(
            DataQualityIssue(
                "ALL",
                "block",
                "stale_holdings",
                f"Holdings snapshot is {age_days} calendar days old; block threshold is above 180 days.",
                latest_overall,
            )
        )
    elif staleness == "warning":
        issues.append(
            DataQualityIssue(
                "ALL",
                "warning",
                "stale_holdings_warning",
                f"Holdings snapshot is {age_days} calendar days old.",
                latest_overall,
            )
        )

    sources = sorted({str(value) for value in frame["source"].dropna().unique()}) if "source" in frame else []
    source_name = sources[0] if len(sources) == 1 else "mixed"
    metadata = metadata_from_frame(
        frame,
        source_name=source_name,
        source_type="portfolio_holdings",
        as_of_date=latest_overall,
        currency=config.targets.base_currency,
        provider_or_manual_source=source_name,
        staleness_status=staleness,
        age_days=age_days,
        notes="Portfolio holdings: current weights are context for analysis and must still reconcile with market value.",
    )
    return DataQualityReport(as_of_date=effective_as_of, issues=issues, dataset_metadata=[metadata])


def _holding_currency(row: pd.Series, universe: dict[str, object], base_currency: str) -> str:
    """Currency label of a holding; a minor-unit label (GBp, ZAc) keeps its case."""

    if "currency" in row.index and pd.notna(row["currency"]) and str(row["currency"]).strip():
        label = str(row["currency"]).strip()
    else:
        etf = universe.get(str(row["etf_id"]))
        label = str(getattr(etf, "currency", None) or base_currency).strip()
    from etf_cockpit.data.fx_data import MINOR_UNIT_MAJOR_CURRENCY

    return label if label in MINOR_UNIT_MAJOR_CURRENCY else label.upper()


def _fx_lookup(fx_rates: pd.DataFrame | None, effective_as_of: date, currency: str, base_currency: str) -> tuple[float, date] | None:
    """Rate and day of currency -> base from the canonical FX snapshot of the newest day that quotes the currency, known by the holdings date.

    Direct, inverse and cross legs of that one day answer. A snapshot that is only too old still answers, so the age tiers of the caller apply.
    """

    from etf_cockpit.data.fx_data import build_fx_rate_snapshot, fx_cross_rate

    if fx_rates is None or fx_rates.empty:
        return None
    snapshot = build_fx_rate_snapshot(fx_rates, decision_time=effective_as_of, known_at=effective_as_of, currency=currency)
    if not snapshot.rates or snapshot.as_of_date is None:
        return None
    cross = fx_cross_rate(replace(snapshot, available=True), currency, base_currency)
    return None if cross is None else (cross.rate, snapshot.as_of_date)
