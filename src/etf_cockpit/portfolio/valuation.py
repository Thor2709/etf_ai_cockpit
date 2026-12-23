"""Dated portfolio valuation and performance calculations.

All monetary amounts must already use the portfolio's reporting currency.
Daily positions, prices, cash and event records are exact-date observations;
the module never fills a missing mark or carries a stale price forward.
"""

from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import math
from typing import Mapping

import exchange_calendars as xcals
import numpy as np
import pandas as pd

VALUATION_MODEL_VERSION = "portfolio-valuation.v1"
# Documented default: the sessions a period must cover come from this exchange
# calendar (NYSE), not from generic weekdays. Pass ``calendar`` to override.
DEFAULT_PERFORMANCE_CALENDAR = "XNYS"
PAPER_BENCHMARK_CALENDAR = "XETR"  # VWCE.DE
SNAPSHOT_COLUMNS = (
    "date",
    "cash_value",
    "securities_value",
    "total_value",
    "external_flow",
    "invested_capital",
    "dividends",
    "coupons",
    "fees",
    "taxes",
    "investment_pnl",
    "period_return",
    "valuation_status",
    "flow_status",
    "availability_evidence",
    "missing_reasons",
    "execution_allowed",
)

# Content-addressed identity of one dated valuation (prices, cash and flows it used). It is appended after the
# canonical columns, so saved histories written without it stay loadable; consumers bind by id when present.
SNAPSHOT_ID_COLUMN = "snapshot_id"
SNAPSHOT_ID_PREFIX = "valsnap_"

_FLOW_CLASS = {
    "contribution": "external_inflow",
    "deposit": "external_inflow",
    "transfer_in": "external_inflow",
    "external_inflow": "external_inflow",
    "withdrawal": "external_outflow",
    "transfer_out": "external_outflow",
    "external_outflow": "external_outflow",
    "dividend": "dividend",
    "distribution": "dividend",
    "coupon": "coupon",
    "interest": "coupon",
    "fee": "fee",
    "commission": "fee",
    "tax": "tax",
    "purchase": "internal_trade",
    "buy": "internal_trade",
    "sale": "internal_trade",
    "sell": "internal_trade",
    "internal_transfer": "internal_trade",
    "trade": "internal_trade",
}


class PortfolioValuationError(ValueError):
    """Raised when required local valuation inputs cannot be interpreted."""


def valuation_snapshot_id(evidence: Mapping[str, object]) -> str:
    """Return the deterministic id of one valuation's evidence (prices, FX, as-of, totals).

    The id is a digest of the canonical JSON of ``evidence``; equal evidence always yields the same id and any
    changed price, rate or as-of yields a different one. Non-finite floats are recorded as ``null``.
    """

    def clean(value: object) -> object:
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if isinstance(value, Mapping):
            return {str(key): clean(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [clean(item) for item in value]
        return value

    text = json.dumps(
        {"model": VALUATION_MODEL_VERSION, "evidence": clean(evidence)},
        sort_keys=True, separators=(",", ":"), default=str,
    )
    return SNAPSHOT_ID_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def classify_portfolio_flow(event_type: object) -> str:
    """Return the accounting class for a supported portfolio event."""
    if not isinstance(event_type, str):
        return "unknown"
    return _FLOW_CLASS.get(event_type.strip().lower().replace("-", "_").replace(" ", "_"), "unknown")


def build_daily_portfolio_snapshots(
    holdings: pd.DataFrame | None,
    prices: pd.DataFrame | None,
    cash_balances: pd.DataFrame | None,
    events: pd.DataFrame | None,
    *,
    decision_time: date | datetime | pd.Timestamp | str | None,
    calendar: str = DEFAULT_PERFORMANCE_CALENDAR,
) -> pd.DataFrame:
    """Value exact-date position and cash snapshots and classify ledger events.

    Holdings require ``date``, ``instrument_id`` and ``quantity``; prices
    require ``date``, ``instrument_id`` and ``price``; cash requires ``date``
    and ``cash_value``; events require ``date``, ``event_type`` and ``amount``.
    Event amounts are non-negative magnitudes; their type supplies the sign.
    An empty, correctly shaped holdings or event frame is explicit evidence of
    no positions or events. ``None`` means unavailable evidence.
    """
    cutoff = _decision_cutoff(decision_time)
    position_rows = _dated_frame(holdings, "holdings", {"instrument_id", "quantity"}, cutoff, calendar)
    price_rows = _dated_frame(prices, "prices", {"instrument_id", "price"}, cutoff, calendar)
    cash_rows = _dated_frame(cash_balances, "cash_balances", {"cash_value"}, cutoff, calendar)
    event_rows = _dated_frame(events, "events", {"event_type", "amount"}, cutoff, calendar)

    dates = sorted(set(position_rows["_date"]) | set(price_rows["_date"]) | set(cash_rows["_date"]) | set(event_rows["_date"]))
    if not dates:
        raise PortfolioValuationError("No dated valuation observations are available by the decision time.")

    availability_evidence = (
        "timestamped"
        if all("available_at" in frame.columns for frame in (holdings, prices, cash_balances, events))
        else "observation_date_assumed"
    )
    records: list[dict[str, object]] = []
    empty_holdings = bool(holdings.empty)
    for observed_date in dates:
        raw_holdings = position_rows.loc[position_rows["_date"] == observed_date]
        raw_prices = price_rows.loc[price_rows["_date"] == observed_date]
        raw_cash = cash_rows.loc[cash_rows["_date"] == observed_date]
        raw_events = event_rows.loc[event_rows["_date"] == observed_date]
        day_holdings = raw_holdings.loc[~raw_holdings["_excluded_after_cutoff"]]
        day_prices = raw_prices.loc[~raw_prices["_excluded_after_cutoff"]]
        day_cash = raw_cash.loc[~raw_cash["_excluded_after_cutoff"]]
        day_events = raw_events.loc[~raw_events["_excluded_after_cutoff"]]
        reasons: list[str] = []
        if raw_holdings["_excluded_after_cutoff"].any():
            reasons.append("holdings_not_available_by_decision_time")
        if raw_prices["_excluded_after_cutoff"].any():
            reasons.append("prices_not_available_by_decision_time")
        if raw_cash["_excluded_after_cutoff"].any():
            reasons.append("cash_not_available_by_decision_time")

        cash_value = _sum_amounts(day_cash, "cash_value")
        if raw_cash["_excluded_after_cutoff"].any():
            cash_value = None
        if cash_value is None:
            reasons.append("cash_balance_missing_or_invalid")

        securities_value: float | None = 0.0 if empty_holdings else None
        if not empty_holdings and day_holdings.empty:
            reasons.append("holdings_snapshot_missing")
        elif not day_holdings.empty:
            holding_reasons_before = len(reasons)
            quantities = pd.to_numeric(day_holdings["quantity"], errors="coerce")
            if quantities.isna().any() or not np.isfinite(quantities.to_numpy(dtype=float)).all():
                reasons.append("holding_quantity_invalid")
            elif day_holdings["instrument_id"].isna().any() or not day_holdings["instrument_id"].map(lambda value: isinstance(value, str) and bool(value.strip())).all():
                reasons.append("holding_identity_invalid")
            else:
                held_ids = set(day_holdings["instrument_id"])
                relevant_prices = day_prices.loc[day_prices["instrument_id"].isin(held_ids)]
                excluded_held_prices = raw_prices.loc[
                    raw_prices["_excluded_after_cutoff"] & raw_prices["instrument_id"].isin(held_ids)
                ]
                if not excluded_held_prices.empty:
                    reasons.extend(f"price_not_available_by_decision_time:{item}" for item in sorted(set(excluded_held_prices["instrument_id"])))
                elif relevant_prices.duplicated("instrument_id").any():
                    reasons.append("duplicate_price_observation")
                else:
                    price_by_id = relevant_prices.set_index("instrument_id")["price"]
                    values: list[float] = []
                    for instrument_id, quantity in zip(day_holdings["instrument_id"], quantities, strict=True):
                        if float(quantity) == 0.0:
                            continue
                        raw_price = price_by_id.get(instrument_id)
                        price = pd.to_numeric(pd.Series([raw_price]), errors="coerce").iloc[0]
                        if pd.isna(price) or not math.isfinite(float(price)) or float(price) <= 0:
                            reasons.append(f"price_missing_or_invalid:{instrument_id}")
                            break
                        position_value = float(quantity) * float(price)
                        if not math.isfinite(position_value):
                            reasons.append(f"position_value_invalid:{instrument_id}")
                            break
                        values.append(position_value)
                    if len(reasons) == holding_reasons_before:
                        position_total = float(sum(values))
                        if math.isfinite(position_total):
                            securities_value = position_total
                        else:
                            reasons.append("securities_value_invalid")
            if raw_holdings["_excluded_after_cutoff"].any():
                securities_value = None

        event_totals, flow_status, event_reasons = _event_totals(day_events)
        reasons.extend(event_reasons)
        if raw_events["_excluded_after_cutoff"].any():
            flow_status = "unavailable"
            reasons.append("events_not_available_by_decision_time")
        valuation_status = "available" if cash_value is not None and securities_value is not None else "unavailable"
        if flow_status != "available":
            external_flow = math.nan
        else:
            external_flow = event_totals["external_inflow"] - event_totals["external_outflow"]
        total_value = math.nan
        if valuation_status == "available":
            candidate_total = float(cash_value + securities_value)
            if math.isfinite(candidate_total):
                total_value = candidate_total
            else:
                valuation_status = "unavailable"
                reasons.append("total_portfolio_value_invalid")
        records.append(
            {
                "date": observed_date,
                "cash_value": cash_value if cash_value is not None else math.nan,
                "securities_value": securities_value if securities_value is not None else math.nan,
                "total_value": total_value,
                "external_flow": external_flow,
                "invested_capital": math.nan,
                "dividends": event_totals["dividend"] if flow_status == "available" else math.nan,
                "coupons": event_totals["coupon"] if flow_status == "available" else math.nan,
                "fees": event_totals["fee"] if flow_status == "available" else math.nan,
                "taxes": event_totals["tax"] if flow_status == "available" else math.nan,
                "investment_pnl": math.nan,
                "period_return": math.nan,
                "valuation_status": valuation_status,
                "flow_status": flow_status,
                "availability_evidence": availability_evidence,
                "missing_reasons": ";".join(dict.fromkeys(reasons)),
                "execution_allowed": False,
                SNAPSHOT_ID_COLUMN: valuation_snapshot_id(
                    {
                        "date": pd.Timestamp(observed_date).strftime("%Y-%m-%d"),
                        "prices": sorted(
                            (str(instrument), None if pd.isna(price) else float(price))
                            for instrument, price in zip(day_prices["instrument_id"], pd.to_numeric(day_prices["price"], errors="coerce"))
                        ),
                        "cash_value": cash_value,
                        "securities_value": securities_value,
                        "external_flow": external_flow,
                        "valuation_status": valuation_status,
                        "flow_status": flow_status,
                        "availability_evidence": availability_evidence,
                    }
                ),
            }
        )

    snapshots = pd.DataFrame.from_records(records, columns=(*SNAPSHOT_COLUMNS, SNAPSHOT_ID_COLUMN))
    for index in range(len(snapshots)):
        current = snapshots.iloc[index]
        current_complete = current["valuation_status"] == "available" and current["flow_status"] == "available"
        if not current_complete:
            continue
        if index == 0:
            # Opening capital is the pre-flow value; the day's own external flow
            # is part of invested capital, so the first day carries its total value.
            initial_capital = float((current["total_value"] - current["external_flow"]) + current["external_flow"])
            if math.isfinite(initial_capital):
                snapshots.at[index, "invested_capital"] = initial_capital
            continue
        previous = snapshots.iloc[index - 1]
        previous_complete = previous["valuation_status"] == "available" and previous["flow_status"] == "available"
        if not previous_complete:
            continue
        prior_capital = previous["invested_capital"]
        if float(previous["total_value"]) == 0.0:
            # A zero prior NAV leaves the return undefined but must not poison
            # invested capital: P&L is well defined and the capital series restarts.
            zero_nav_pnl = float(current["total_value"] - current["external_flow"])
            if math.isfinite(zero_nav_pnl):
                snapshots.at[index, "investment_pnl"] = zero_nav_pnl
            restart = float(prior_capital + current["external_flow"]) if pd.notna(prior_capital) else float(current["external_flow"])
            if math.isfinite(restart) and (pd.notna(prior_capital) or restart >= 0.0):
                snapshots.at[index, "invested_capital"] = restart
            continue
        daily_pnl = float(current["total_value"] - previous["total_value"] - current["external_flow"])
        daily_return = float((current["total_value"] - current["external_flow"]) / previous["total_value"] - 1.0)
        if math.isfinite(daily_pnl):
            snapshots.at[index, "investment_pnl"] = daily_pnl
        if math.isfinite(daily_return) and daily_return >= -1.0 and float(previous["total_value"]) > 0.0:  # V(t-1) <= 0: undefined
            snapshots.at[index, "period_return"] = daily_return
        if pd.notna(prior_capital):
            next_capital = float(prior_capital + current["external_flow"])
            if math.isfinite(next_capital):
                snapshots.at[index, "invested_capital"] = next_capital
    return snapshots


def link_time_weighted_return(
    snapshots: pd.DataFrame | None,
    *,
    start: date | datetime | pd.Timestamp | str | None = None,
    end: date | datetime | pd.Timestamp | str | None = None,
    calendar: str = DEFAULT_PERFORMANCE_CALENDAR,
) -> dict[str, object]:
    """Geometrically link daily end-of-day-flow-adjusted returns.

    Exchange sessions (``calendar``) in the selected period must all have
    valuations; gaps make TWR unavailable rather than treating a multi-day
    return as one daily return.
    """
    selected, reason = _select_period(snapshots, start, end)
    if selected is None:
        return _unavailable_result(reason or "Daily valuation snapshots are unavailable.")
    if len(selected) < 2:
        return _unavailable_result("At least two valid daily snapshots are required.")
    observed_dates = pd.DatetimeIndex(selected["date"])
    required_dates = expected_session_dates(observed_dates[0], observed_dates[-1], calendar)
    missing_dates = required_dates.difference(observed_dates)
    if not missing_dates.empty:
        missing_dates_text = ", ".join(missing_dates.strftime("%Y-%m-%d"))
        return _unavailable_result(f"Missing daily valuation snapshots for dates: {missing_dates_text}.")
    if not _complete(selected):
        return _unavailable_result("Missing, stale, or unclassified daily evidence prevents precise TWR.")
    returns = pd.to_numeric(selected["period_return"], errors="coerce").iloc[1:]
    if returns.isna().any() or not np.isfinite(returns.to_numpy(dtype=float)).all() or (returns < -1.0).any():
        return _unavailable_result("A daily flow-adjusted return is unavailable or invalid.")
    value = float(np.prod(1.0 + returns.to_numpy(dtype=float)) - 1.0)
    if not math.isfinite(value):
        return _unavailable_result("The linked TWR overflowed and is unavailable.")
    return {"status": "available", "value": value, "method": "geometrically_linked_daily_twr", "periods": int(len(returns)), "reason": None}


def calculate_money_weighted_return(
    snapshots: pd.DataFrame | None,
    *,
    start: date | datetime | pd.Timestamp | str | None = None,
    end: date | datetime | pd.Timestamp | str | None = None,
    calendar: str = DEFAULT_PERFORMANCE_CALENDAR,
) -> dict[str, object]:
    """Calculate a de-annualised XIRR period return, with Modified Dietz fallback."""
    selected, reason = _select_period(snapshots, start, end)
    if selected is None:
        return _unavailable_result(reason or "Daily valuation snapshots are unavailable.")
    if len(selected) < 2 or not _complete(selected):
        return _unavailable_result("At least two complete daily snapshots are required for MWR.")
    start_date = pd.Timestamp(selected.iloc[0]["date"])
    end_date = pd.Timestamp(selected.iloc[-1]["date"])
    expected_dates = expected_session_dates(start_date, end_date, calendar)
    missing_dates = expected_dates.difference(pd.DatetimeIndex(selected["date"]))
    if not missing_dates.empty:
        missing_dates_text = ", ".join(missing_dates.strftime("%Y-%m-%d"))
        return _unavailable_result(f"Missing daily valuation snapshots for dates: {missing_dates_text}.")
    elapsed_days = int((end_date - start_date).days)
    if elapsed_days <= 0:
        return _unavailable_result("A positive measurement period is required for MWR.")
    start_value = float(selected.iloc[0]["total_value"])
    end_value = float(selected.iloc[-1]["total_value"])
    if start_value <= 0 or not math.isfinite(start_value) or not math.isfinite(end_value):
        return _unavailable_result("Positive starting value and finite ending value are required for MWR.")

    cashflows: dict[pd.Timestamp, float] = {start_date: -start_value, end_date: end_value}
    external = pd.to_numeric(selected["external_flow"], errors="coerce")
    for row_index in range(1, len(selected)):
        when = pd.Timestamp(selected.iloc[row_index]["date"])
        cashflows[when] = cashflows.get(when, 0.0) - float(external.iloc[row_index])
    ordered = sorted(cashflows.items())
    signs = [1 if amount > 0 else -1 for _, amount in ordered if amount != 0]
    changes = sum(left != right for left, right in zip(signs, signs[1:]))
    annualized = _xirr(ordered, elapsed_days) if changes >= 1 else None
    if annualized is not None:
        try:
            period_value = float(math.expm1(math.log1p(annualized) * elapsed_days / 365.0))
        except OverflowError:
            annualized = None
        else:
            if math.isfinite(period_value):
                return {
                    "status": "available",
                    "value": period_value,
                    "method": "xirr_deannualized_period_return",
                    "annualized_xirr": annualized,
                    "label": "de-annualised period money-weighted return",
                    "period_days": elapsed_days,
                    "reason": None,
                }

    dietz, dietz_reason = _modified_dietz(selected, start_value, end_value, elapsed_days)
    if dietz is None:
        return _unavailable_result(dietz_reason or "XIRR was unsolveable and Modified Dietz was unavailable.")
    return {
        "status": "available",
        "value": dietz,
        "method": "modified_dietz_fallback",
        "annualized_xirr": None,
        "label": "Modified Dietz period return (not annualised)",
        "period_days": elapsed_days,
        "reason": "XIRR was unsolveable or had multiple roots.",
    }


def summarise_portfolio_valuation_history(
    snapshots: pd.DataFrame, calendar: str = DEFAULT_PERFORMANCE_CALENDAR
) -> dict[str, object]:
    """Expose persisted daily snapshots with reproducible inception results."""
    twr = link_time_weighted_return(snapshots, calendar=calendar)
    mwr = calculate_money_weighted_return(snapshots, calendar=calendar)
    if snapshots.empty:
        status = "unavailable"
    elif twr["status"] != "available":
        status = "unavailable"
    elif mwr["status"] != "available" or (snapshots["availability_evidence"] != "timestamped").any():
        status = "partial"
    else:
        status = "available"
    return {
        "status": status,
        "model_version": VALUATION_MODEL_VERSION,
        "execution_allowed": False,
        "snapshots": snapshots.copy(),
        "time_weighted_return": twr.get("value"),
        "time_weighted_status": twr["status"],
        "money_weighted_return": mwr.get("value"),
        "money_weighted_status": mwr["status"],
        "money_weighted_method": mwr.get("method"),
        "money_weighted_label": mwr.get("label"),
        "reason": (
            twr.get("reason")
            if twr["status"] != "available"
            else mwr.get("reason")
            if mwr["status"] != "available"
            else "Availability timestamps are absent; observation dates are assumed."
            if (snapshots["availability_evidence"] != "timestamped").any()
            else None
        ),
    }


def expected_session_dates(
    start: date | datetime | pd.Timestamp,
    end: date | datetime | pd.Timestamp,
    calendar: str = DEFAULT_PERFORMANCE_CALENDAR,
) -> pd.DatetimeIndex:
    """Return the exchange sessions in ``[start, end]`` as tz-naive midnight dates.

    Outside the calendar's supported range the generic weekday set is used, which
    can only require more dates (fail closed), never fewer.
    """
    first = _naive_day(start)
    last = _naive_day(end)
    if first > last:
        return pd.DatetimeIndex([])
    try:
        exchange = xcals.get_calendar(calendar)
        if first < exchange.first_session.tz_localize(None) or last > exchange.last_session.tz_localize(None):
            return pd.bdate_range(first, last)
        sessions = pd.DatetimeIndex(exchange.sessions_in_range(first, last))
        return sessions.tz_localize(None) if sessions.tz is not None else sessions
    except (ValueError, KeyError):
        return pd.bdate_range(first, last)


def _naive_day(value: date | datetime | pd.Timestamp) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    return (stamp.tz_localize(None) if stamp.tzinfo is not None else stamp).normalize()


def civil_dates(values: pd.Series, calendar: str = DEFAULT_PERFORMANCE_CALENDAR) -> pd.Series:
    """Map timestamp observations to the declared exchange's civil date.

    Explicit date-only labels and naive local times retain their civil date;
    timezone-aware instants are converted to the exchange timezone first.
    Invalid observations become ``NaT``. An unknown calendar fails closed.
    """
    try:
        timezone = xcals.get_calendar(calendar).tz
    except (ValueError, KeyError) as exc:
        raise PortfolioValuationError("Exchange timezone is unavailable; valuation unavailable.") from exc

    def one(value: object) -> pd.Timestamp:
        try:
            stamp = pd.Timestamp(value)
            if pd.isna(stamp):
                return pd.NaT
            if stamp.tzinfo is not None:
                stamp = stamp.tz_convert(timezone).tz_localize(None)
            return stamp.normalize()
        except (TypeError, ValueError, OverflowError):
            return pd.NaT

    return pd.to_datetime(values.map(one), errors="coerce")


def _decision_cutoff(decision_time: date | datetime | pd.Timestamp | str | None) -> pd.Timestamp:
    if decision_time is None:
        raise PortfolioValuationError("Decision time is unavailable; point-in-time valuation cannot be established.")
    try:
        cutoff = pd.Timestamp(decision_time)
    except (TypeError, ValueError, OverflowError) as exc:
        raise PortfolioValuationError("Decision time is invalid; valuation unavailable.") from exc
    if pd.isna(cutoff):
        raise PortfolioValuationError("Decision time is invalid; valuation unavailable.")
    is_date_only = isinstance(decision_time, date) and not isinstance(decision_time, datetime)
    if isinstance(decision_time, str) and len(decision_time.strip()) == 10:
        is_date_only = True
    if cutoff.tzinfo is None:
        cutoff = cutoff.tz_localize("UTC")
    else:
        cutoff = cutoff.tz_convert("UTC")
    if is_date_only:
        cutoff = cutoff.normalize() + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1)
    return cutoff


def _dated_frame(
    frame: pd.DataFrame | None,
    name: str,
    required: set[str],
    cutoff: pd.Timestamp,
    calendar: str = DEFAULT_PERFORMANCE_CALENDAR,
) -> pd.DataFrame:
    if frame is None:
        raise PortfolioValuationError(f"{name} evidence is unavailable; valuation unavailable.")
    if not isinstance(frame, pd.DataFrame) or frame.columns.duplicated().any():
        raise PortfolioValuationError(f"{name} evidence is malformed; valuation unavailable.")
    required_columns = {"date", *required}
    if not required_columns.issubset(frame.columns):
        raise PortfolioValuationError(f"{name} is missing required fields; valuation unavailable.")
    result = frame.copy()
    parsed = civil_dates(result["date"], calendar)
    if parsed.isna().any():
        raise PortfolioValuationError(f"{name} contains an invalid observation date; valuation unavailable.")
    result["_date"] = parsed
    result["_excluded_after_cutoff"] = False
    # Explicit date labels retain the established UTC date-label cutoff;
    # timestamp observations use the same exchange civil day as their join key.
    aware_observations = result["date"].map(lambda value: pd.Timestamp(value).tzinfo is not None).astype(bool)
    latest_date = pd.Series(cutoff.tz_convert(None).normalize(), index=result.index)
    latest_date.loc[aware_observations] = civil_dates(pd.Series([cutoff]), calendar).iloc[0]
    if "available_at" in result.columns:
        available = pd.to_datetime(result["available_at"], errors="coerce", utc=True)
        if available.isna().any():
            raise PortfolioValuationError(f"{name} contains invalid availability evidence; valuation unavailable.")
        result["_excluded_after_cutoff"] = (available > cutoff).to_numpy()
    else:
        result["_excluded_after_cutoff"] = result["_date"].eq(latest_date).to_numpy()
    # An availability claim cannot make a future observation knowable.
    observation_after_cutoff = result["date"].map(
        lambda value: pd.Timestamp(value).tzinfo is not None and pd.Timestamp(value) > cutoff
    ).astype(bool)
    result["_excluded_after_cutoff"] |= observation_after_cutoff
    return result.loc[result["_date"] <= latest_date].copy()


def _sum_amounts(frame: pd.DataFrame, column: str) -> float | None:
    if frame.empty:
        return None
    values = pd.to_numeric(frame[column], errors="coerce")
    if values.isna().any() or not np.isfinite(values.to_numpy(dtype=float)).all():
        return None
    total = float(values.sum())
    return total if math.isfinite(total) else None


def _event_totals(frame: pd.DataFrame) -> tuple[dict[str, float], str, list[str]]:
    totals = {"external_inflow": 0.0, "external_outflow": 0.0, "dividend": 0.0, "coupon": 0.0, "fee": 0.0, "tax": 0.0}
    if frame.empty:
        return totals, "available", []
    reasons: list[str] = []
    for event_type, amount in zip(frame["event_type"], frame["amount"], strict=True):
        category = classify_portfolio_flow(event_type)
        parsed_amount = pd.to_numeric(pd.Series([amount]), errors="coerce").iloc[0]
        if category == "unknown":
            reasons.append(f"event_type_unclassified:{event_type}")
            continue
        if pd.isna(parsed_amount) or not math.isfinite(float(parsed_amount)) or float(parsed_amount) < 0:
            reasons.append("event_amount_invalid")
            continue
        if category == "external_inflow":
            totals[category] += float(parsed_amount)
        elif category == "external_outflow":
            totals[category] += float(parsed_amount)
        elif category in totals:
            totals[category] += float(parsed_amount)
    if any(not math.isfinite(value) for value in totals.values()):
        reasons.append("event_amount_total_invalid")
    if reasons:
        return totals, "unavailable", reasons
    return totals, "available", []


def _select_period(
    snapshots: pd.DataFrame | None,
    start: date | datetime | pd.Timestamp | str | None,
    end: date | datetime | pd.Timestamp | str | None,
) -> tuple[pd.DataFrame | None, str | None]:
    if snapshots is None or not isinstance(snapshots, pd.DataFrame) or snapshots.empty:
        return None, "Daily valuation snapshots are unavailable."
    if snapshots.columns.duplicated().any() or not set(SNAPSHOT_COLUMNS).issubset(snapshots.columns):
        return None, "Daily valuation snapshot schema is invalid."
    selected = snapshots.copy()
    dates = civil_dates(selected["date"])
    if dates.isna().any():
        return None, "Daily valuation dates are invalid."
    selected["date"] = dates
    if selected["date"].duplicated().any():
        return None, "Duplicate daily valuation dates prevent precise performance."
    selected = selected.sort_values("date").reset_index(drop=True)
    if start is not None:
        start_date = _period_date(start)
        if start_date is None or start_date not in set(selected["date"]):
            return None, "The requested period start has no saved daily snapshot."
        selected = selected.loc[selected["date"] >= start_date]
    if end is not None:
        end_date = _period_date(end)
        if end_date is None or end_date not in set(selected["date"]):
            return None, "The requested period end has no saved daily snapshot."
        selected = selected.loc[selected["date"] <= end_date]
    if selected.empty or (start is not None and end is not None and selected.iloc[0]["date"] >= selected.iloc[-1]["date"]):
        return None, "The requested performance period is empty or has no elapsed time."
    return selected.reset_index(drop=True), None


def _period_date(value: date | datetime | pd.Timestamp | str) -> pd.Timestamp | None:
    parsed = civil_dates(pd.Series([value], dtype=object)).iloc[0]
    if pd.isna(parsed):
        return None
    return pd.Timestamp(parsed)


def _complete(snapshots: pd.DataFrame) -> bool:
    return bool(
        snapshots["valuation_status"].eq("available").all()
        and snapshots["flow_status"].eq("available").all()
        and pd.to_numeric(snapshots["total_value"], errors="coerce").notna().all()
        and pd.to_numeric(snapshots["external_flow"], errors="coerce").notna().all()
    )


def _xirr(cashflows: list[tuple[pd.Timestamp, float]], elapsed_days: int = 0) -> float | None:
    """Canonical ACT/365F XIRR solver with overflow safety and multi-root ambiguity rejection.

    More than one sign change is searched on a fixed grid over (-1, 1e6]. ``None`` means no root or more than one
    root on the grid. The grid does not prove that the root is unique between two grid points or outside the grid.
    """
    ordered = sorted(
        [(when, float(amount)) for when, amount in cashflows if math.isfinite(float(amount)) and float(amount) != 0.0],
        key=lambda item: item[0],
    )
    if len(ordered) < 2 or not any(a < 0 for _, a in ordered) or not any(a > 0 for _, a in ordered):
        return None
    origin = ordered[0][0]
    dated = [(amount, (when - origin).days / 365.0) for when, amount in ordered]
    if all(years == 0.0 for _, years in dated):
        return None

    def npv(rate: float) -> float:
        if rate <= -1.0:
            return math.nan
        log_base = math.log1p(rate)
        total = 0.0
        for amount, years in dated:
            exponent = -years * log_base
            if exponent > 700.0:
                return math.copysign(math.inf, amount)
            if exponent < -700.0:
                continue
            total += amount * math.exp(exponent)
        return total if math.isfinite(total) else math.copysign(math.inf, total)

    tolerance = 1e-13 * max(sum(abs(amount) for amount, _ in dated), 1e-300)
    sign_changes = sum(
        1 for (_, a), (_, b) in zip(ordered, ordered[1:]) if (a < 0) != (b < 0)
    )

    def _bisect(low: float, f_low: float, high: float, f_high: float) -> float | None:
        if not (math.isfinite(f_low) and math.isfinite(f_high)):
            # Allow one infinite endpoint with opposite sign when searching near -1.
            if math.isnan(f_low) or math.isnan(f_high):
                return None
        if abs(f_low) <= tolerance:
            return low
        if abs(f_high) <= tolerance:
            return high
        if math.copysign(1.0, f_low) == math.copysign(1.0, f_high):
            return None
        for _ in range(200):
            middle = (low + high) / 2.0
            f_middle = npv(middle)
            if math.isnan(f_middle):
                return None
            if abs(f_middle) <= tolerance or high - low <= 1e-12:
                return middle
            if math.copysign(1.0, f_middle) == math.copysign(1.0, f_low):
                low, f_low = middle, f_middle
            else:
                high, f_high = middle, f_middle
        return (low + high) / 2.0

    # When cash flows change sign more than once, Descartes' rule allows multiple roots:
    # probe a deterministic grid across (-1, 1e6] and reject ambiguous multi-root sequences.
    if sign_changes > 1:
        grid = (
            [-0.999999, -0.999, -0.99, -0.95]
            + [round(-0.90 + 0.05 * i, 4) for i in range(18)]
            + [round(0.0 + 0.02 * i, 4) for i in range(101)]
            + [2.5, 3.0, 4.0, 5.0, 7.5, 10.0, 20.0, 50.0, 100.0, 500.0, 2000.0, 10_000.0, 100_000.0, 1_000_000.0]
        )
        vals = [(r, npv(r)) for r in grid]
        roots: list[float] = []
        for (r0, v0), (r1, v1) in zip(vals, vals[1:]):
            if math.isnan(v0) or math.isnan(v1):
                continue
            if abs(v0) <= tolerance:
                roots.append(r0)
            elif abs(v1) > tolerance and math.copysign(1.0, v0) != math.copysign(1.0, v1):
                found = _bisect(r0, v0, r1, v1)
                if found is not None:
                    roots.append(found)
        if vals and not math.isnan(vals[-1][1]) and abs(vals[-1][1]) <= tolerance:
            roots.append(vals[-1][0])
        unique_roots: list[float] = []
        for root in sorted(roots):
            if not unique_roots or abs(root - unique_roots[-1]) > 1e-6:
                unique_roots.append(root)
        return unique_roots[0] if len(unique_roots) == 1 else None

    lower = -0.999999
    f_lower = npv(lower)
    upper = 1.0
    f_upper = npv(upper)
    while not math.isnan(f_lower) and not math.isnan(f_upper) and math.copysign(1.0, f_lower) == math.copysign(1.0, f_upper) and upper < 1_000_000.0:
        upper = min(upper * 2.0 + 1.0, 1_000_000.0)
        f_upper = npv(upper)
    if math.isnan(f_lower) or math.isnan(f_upper) or math.copysign(1.0, f_lower) == math.copysign(1.0, f_upper):
        return None
    return _bisect(lower, f_lower, upper, f_upper)


def _modified_dietz(
    snapshots: pd.DataFrame,
    start_value: float,
    end_value: float,
    elapsed_days: int,
) -> tuple[float | None, str | None]:
    external = pd.to_numeric(snapshots["external_flow"], errors="coerce")
    weighted_flows = 0.0
    total_flows = 0.0
    for index in range(1, len(snapshots)):
        flow = float(external.iloc[index])
        days_remaining = int((snapshots.iloc[-1]["date"] - snapshots.iloc[index]["date"]).days)
        total_flows += flow
        weighted_flows += flow * days_remaining / elapsed_days
    denominator = start_value + weighted_flows
    if not math.isfinite(denominator) or denominator <= 0:
        return None, "Modified Dietz capital denominator is non-positive or unavailable."
    value = (end_value - start_value - total_flows) / denominator
    if not math.isfinite(value) or value < -1.0:
        return None, "Modified Dietz return is invalid."
    return float(value), None


def _unavailable_result(reason: str) -> dict[str, object]:
    return {"status": "unavailable", "value": None, "method": None, "reason": reason}
