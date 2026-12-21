"""Analyst-free earnings information keyed to the SEC receipt time (ISSUE-0186).

``sec_receipt_time`` is the acceptance time of the first SEC filing that carries the quarter:
an 8-K with Item 2.02, else the 10-Q/10-K. It is not the public announcement time, which is
``unavailable`` unless that 8-K's parsed release prints it explicitly (ISSUE-0200). ``sue_revenue_v2`` uses the earliest-filed (originally reported) revenue
and is visible from the later of the receipt gate and the filing that holds the figure. It is the seasonal random walk
with drift (Foster, Olshen and Shevlin 1984): the year-over-year change minus the mean of the earlier changes, over their
sample standard deviation. It replaces ``sue_revenue``, which counted expected growth as surprise; old rows stay in the
ledger and are not read.
``filing_reaction_3s`` is the return relative to a benchmark priced on the NYSE sessions (``benchmark_calendar="XNYS"``) from the close before the first session
closing after the receipt (``t``) to the close of ``t+1``, visible at the open after ``t+1``.
Anything unprovable is ``unavailable`` with a reason; nothing is zero-filled.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import statistics
from typing import TYPE_CHECKING

import exchange_calendars as xcals
import pandas as pd

from etf_cockpit.analysis.decision.rank_validation import _aware_timestamp, _date_value, _forward_return
from etf_cockpit.data.bitemporal import BitemporalStore
from etf_cockpit.data.sec_pit_facts import acceptance_index, fact_known_at
from etf_cockpit.features.feature_store import FeatureDefinition, LocalFeatureStore

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from etf_cockpit.data.sec_filing_documents import EightKFiling

DATASET_ID = "earnings_information"
FEATURES = ("sue_revenue_v2", "filing_reaction_3s")
_REVENUE_TAGS = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet", "Revenue")
_US = {"US", "USA", "UNITED STATES"}
_ISSUER_CALENDAR = "XNYS"  # only US issuers reach the reaction: their listing sessions
_MIN_DIFFERENCES, _MAX_DIFFERENCES = 6, 8


def _days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1


_UNKNOWN_LAST = datetime.max.replace(tzinfo=timezone.utc)


def _order(row: dict) -> tuple:
    """Filing order: filed date, acceptance time (unknown last), accession, tag rank."""
    return (row["filed"], row["accepted"] or _UNKNOWN_LAST, row["accn"], row["rank"])


def _first_version(rows: list[dict]) -> dict | None:
    """The originally reported version of one period; None when filings of the first day cannot be ordered."""
    day = min(row["filed"] for row in rows)
    same_day = [row for row in rows if row["filed"] == day]
    if len({row["val"] for row in same_day}) > 1 and any(row["accepted"] is None for row in same_day):
        return None
    return min([row for row in same_day if row["accepted"] is not None] or same_day, key=_order)


def _quarters(companyfacts: dict, acceptances: dict) -> tuple[list[dict], list[str]]:
    """Originally reported discrete quarters (Q4 = FY - 9M of one reporting cycle), oldest first, and the ambiguous quarter ends.

    A period is its (start, end). Two discrete quarters with one end: the one that continues the fiscal calendar
    (a stored period ends on the day before its start); otherwise the quarter is omitted as ambiguous. A filing
    without acceptance time proves no precedence on its day.
    """
    versions: dict[tuple[str, str], list[dict]] = {}
    gaap = companyfacts.get("facts", {}).get("us-gaap", {})
    for rank, tag in enumerate(_REVENUE_TAGS):
        for row in gaap.get(tag, {}).get("units", {}).get("USD", []):
            value = row.get("val")
            if (row.get("dimensions") or not row.get("start") or not row.get("end") or not row.get("accn")
                    or not row.get("filed") or isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value)):
                continue
            stamp = (acceptances.get(row["accn"]) or {}).get("accepted")
            versions.setdefault((row["start"], row["end"]), []).append({
                "val": value, "known": datetime.fromisoformat(fact_known_at(row, acceptances)), "accn": row["accn"],
                "filed": row["filed"], "accepted": datetime.fromisoformat(stamp) if stamp else None, "rank": rank})
    earliest, ambiguous = {}, set()
    for key, rows in versions.items():
        first = _first_version(rows)
        if first is None:
            ambiguous.add(key[1])
        else:
            earliest[key] = first
    ends = {end for _start, end in versions}
    by_end: dict[str, list[tuple[str, dict]]] = {}
    for (start, end), row in earliest.items():
        if 70 <= _days(start, end) <= 110:
            by_end.setdefault(end, []).append((start, row))
    quarters: dict[str, dict] = {}
    for end, options in by_end.items():
        if len(options) > 1:
            options = [(s, row) for s, row in options if (date.fromisoformat(s) - timedelta(days=1)).isoformat() in ends]
        if len(options) != 1 or end in ambiguous:
            ambiguous.add(end)
            continue
        row = options[0][1]
        quarters[end] = {"end": end, "val": row["val"], "known": row["known"], "accn": row["accn"], "filed": row["filed"]}
    for (start, end), annual in earliest.items():
        if end in quarters or end in ambiguous or not 330 <= _days(start, end) <= 380:
            continue
        nine_keys = [(s, e) for (s, e) in versions if s == start and e < end and 240 <= _days(s, e) <= 290
                     and 70 <= (date.fromisoformat(end) - date.fromisoformat(e)).days <= 110]
        if len(nine_keys) != 1:
            continue
        comparable = [row for row in versions[nine_keys[0]] if _order(row)[:3] <= _order(annual)[:3]]  # the cycle of the annual report
        if not comparable:
            continue
        nine = max(comparable, key=_order)
        quarters[end] = {"end": end, "val": annual["val"] - nine["val"], "known": max(annual["known"], nine["known"]),
                         "accn": annual["accn"], "filed": max(annual["filed"], nine["filed"])}
    return [quarters[end] for end in sorted(quarters)], sorted(ambiguous)


def _receipt(quarter: dict, tables: list[dict], acceptances: dict, period_ends: Mapping[str, Sequence[str]]) -> tuple[datetime, datetime, str, str | None, int]:
    """(sec_receipt_time, availability gate, source, 8-K accession, proving releases) of the first filing that carries the quarter.

    An Item 2.02 8-K proves the quarter only when the quarter's end is the latest period end its parsed release
    names (``period_ends`` by accession): a release of the next quarter names this one as a comparison period.
    Among proving releases the earliest acceptance wins; their number is reported.
    """
    candidates = {}
    for table in tables:
        for accn, form, items in zip(table.get("accessionNumber", []), table.get("form", []), table.get("items", [])):
            entry = acceptances.get(accn)
            named = period_ends.get(accn, ())
            if (form == "8-K" and "2.02" in str(items).split(",") and entry and entry["accepted"]
                    and quarter["end"] < entry["filed"] <= quarter["filed"] and named and max(named) == quarter["end"]):
                candidates[accn] = (datetime.fromisoformat(entry["accepted"]), accn, entry["filed"])
    if candidates:
        accepted, accn, filed = min(candidates.values())  # earliest acceptance, then accession
        gate = datetime.fromisoformat(fact_known_at({"filed": filed, "accn": accn}, acceptances))
        return accepted, gate, "8-K item 2.02", accn, len(candidates)
    entry = acceptances.get(quarter["accn"])
    accepted = datetime.fromisoformat(entry["accepted"]) if entry and entry["accepted"] else quarter["known"]
    return accepted, quarter["known"], "periodic filing", None, 0


def _sue(quarters: list[dict], index: int, receipt: datetime) -> dict:
    def seasonal(position: int) -> float | None:
        if position < 4:
            return None
        now, before = quarters[position], quarters[position - 4]
        if not 350 <= (date.fromisoformat(now["end"]) - date.fromisoformat(before["end"])).days <= 380:
            return None
        if (position != index and now["known"] >= receipt) or before["known"] >= receipt:
            return None
        return now["val"] - before["val"]

    current = seasonal(index)
    history = [d for d in (seasonal(p) for p in range(max(0, index - _MAX_DIFFERENCES), index)) if d is not None]
    if len(history) < _MIN_DIFFERENCES:
        return {"status": "unavailable", "reason": "fewer_than_6_seasonal_differences"}
    if current is None:
        return {"status": "unavailable", "reason": "seasonal_pair_missing"}
    dispersion = statistics.stdev(history)
    if dispersion <= 0:
        return {"status": "unavailable", "reason": "zero_seasonal_dispersion"}
    drift = statistics.fmean(history)
    return {"status": "available", "value": (current - drift) / dispersion,
            "inputs": {"seasonal_difference": current, "drift": drift, "std": dispersion, "n_differences": len(history)}}


def _reaction(instrument_id: str, receipt: datetime, exact_acceptance: bool, prices: pd.DataFrame, benchmark: pd.DataFrame,
              benchmark_calendar: str = "XETR") -> dict:
    """The stock return minus the benchmark return over the same two NYSE sessions: an excess return, not a causal abnormal return.

    The benchmark must be priced on the issuer's calendar. VWCE closes on Xetra 3.5 to 4.5 hours before the NYSE close,
    so the default ``benchmark_calendar`` ("XETR") is not synchronous and gives no reaction.
    """
    if not exact_acceptance:
        return {"status": "unavailable", "reason": "sec_acceptance_time_unknown"}
    if prices.empty:
        return {"status": "unavailable", "reason": f"{instrument_id}:entry_close_missing"}
    if benchmark_calendar != _ISSUER_CALENDAR:
        return {"status": "unavailable", "reason": "benchmark_session_not_synchronous"}
    if "instrument_id" in benchmark and benchmark["instrument_id"].nunique() > 1:  # the frame is read as one series below
        return {"status": "unavailable", "reason": "benchmark_frame_not_single_instrument"}
    day = receipt.date()
    schedule = xcals.get_calendar(_ISSUER_CALENDAR, start=str(day - timedelta(days=10)), end=str(day + timedelta(days=20))).schedule
    after = (schedule["close"] > pd.Timestamp(receipt)).to_numpy().nonzero()[0]
    if len(after) == 0 or after[0] < 1 or after[0] + 2 >= len(schedule):
        return {"status": "unavailable", "reason": "trading_window_unavailable"}
    first = int(after[0])
    entry_day, target_day = schedule.index[first - 1].date(), schedule.index[first + 1].date()
    entry_close = schedule["close"].iloc[first - 1]
    available_at = schedule["open"].iloc[first + 2]
    benchmark = benchmark.assign(instrument_id="VWCE")
    returns = []
    for frame, name in ((prices, instrument_id), (benchmark, "VWCE")):
        entry = frame.loc[frame["instrument_id"].astype(str).eq(name) & frame["date"].map(_date_value).eq(entry_day)]
        closes = pd.to_numeric(entry["adjusted_close"], errors="coerce")
        # as in _forward_return: a close known after its session close (or with no aware known_at) is not used
        known = [_aware_timestamp(value) for value in entry["known_at"]] if "known_at" in entry else []
        if not any(math.isfinite(close) and close > 0 and stamp is not None and stamp <= entry_close for close, stamp in zip(closes, known)):
            return {"status": "unavailable", "reason": f"{name}:entry_close_missing"}
        value, status = _forward_return(frame, name, entry_close, 2,
                                        target_session=target_day, outcome_known_by=available_at)
        if value is None:
            return {"status": "unavailable", "reason": f"{name}:{status}"}
        returns.append(value)
    return {"status": "available", "value": returns[0] - returns[1], "available_at": available_at.isoformat(),
            "inputs": {"stock_return": returns[0], "benchmark_return": returns[1], "t": schedule.index[first].date().isoformat()}}


def compute_earnings_events(
    instrument_id: str, companyfacts: dict, submissions: dict, prices: pd.DataFrame, benchmark_prices: pd.DataFrame,
    *, country: str | None, historical_pages: list[dict] = (), eight_ks: Sequence[EightKFiling] = (),
    benchmark_calendar: str = "XETR",
) -> dict:
    """One event per quarter with both features; ``prices`` and ``benchmark_prices`` are adjusted EUR.

    ``benchmark_calendar`` is the exchange calendar of the ``benchmark_prices`` sessions; the reaction needs "XNYS".

    ``public_announcement_time`` is taken from the parsed 8-K with the receipt's accession and acceptance time.
    """
    if str(country or "").strip().upper() not in _US:
        return {"status": "unavailable", "reason": "non_us_issuer", "events": []}
    acceptances = acceptance_index(submissions, list(historical_pages))
    tables = [submissions.get("filings", {}).get("recent", {}), *historical_pages]
    quarters, ambiguous = _quarters(companyfacts, acceptances)
    periods = {k.accession: k.period_ends for k in eight_ks if k.is_earnings_release}
    events = []
    for index, quarter in enumerate(quarters):
        receipt, gate, source, accn, candidates = _receipt(quarter, tables, acceptances, periods)
        sue = _sue(quarters, index, receipt)
        exact = source == "8-K item 2.02" or bool((acceptances.get(quarter["accn"]) or {}).get("accepted"))
        announced = next((k.public_announcement_time for k in eight_ks
                          if accn and k.is_earnings_release and k.accession == accn and k.sec_receipt_time == receipt), "unavailable")
        if sue["status"] == "available":
            sue["available_at"] = max(gate, quarter["known"]).isoformat()
        events.append({
            "quarter_end": quarter["end"], "sec_receipt_time": receipt.isoformat(), "receipt_source": source,
            "exact_acceptance": exact, "public_announcement_time": announced,
            "receipt_candidates": candidates, "receipt_ambiguity": "multiple_item_2_02_releases" if candidates > 1 else None,
            "features": {"sue_revenue_v2": sue, "filing_reaction_3s": _reaction(instrument_id, receipt, exact, prices, benchmark_prices, benchmark_calendar)},
        })
    return {"status": "available" if events else "unavailable", "reason": None if events else "no_quarterly_revenue",
            "events": events, "ambiguous_quarters": ambiguous}


def record_earnings_events(
    store: BitemporalStore, instrument_id: str, events: list[dict], *, run_id: str, revised_at: datetime | None = None,
) -> None:
    """Append available features as observed rows; an unchanged stored row is skipped.

    With ``revised_at`` (the knowledge time of the recomputation), a stored row whose value, availability evidence
    or release time changed gets a new revision, and a feature that is no longer available is withdrawn
    (retraction); both are available from ``revised_at`` (never earlier), so an earlier decision never sees them.
    No stored row is changed or deleted.
    """
    latest = {}
    for item in store.observations(DATASET_ID, entity_id=instrument_id):
        if item.stable_id not in latest or item.revision > latest[item.stable_id].revision:
            latest[item.stable_id] = item
    for event in events:
        confidence = "exact" if event["exact_acceptance"] else "inferred"
        for feature, result in event["features"].items():
            stable_id = f"{event['quarter_end']}:{feature}"
            previous = latest.get(stable_id)
            if result["status"] != "available":
                if previous is not None and previous.status == "active" and revised_at is not None:
                    store.record_retraction(previous.observation_id, available_at=revised_at, run_id=run_id,
                                            reason=f"recomputed_unavailable:{result.get('reason')}")
                continue
            value = {"feature": feature, "value": result["value"], "event_key": event["quarter_end"],
                     "event_definition": "sec_receipt", "sec_receipt_time": event["sec_receipt_time"],
                     "public_announcement_time": event.get("public_announcement_time", "unavailable"), "pit_grade": "observed", "inputs": result["inputs"]}
            revision, available_at = 1, result["available_at"]
            if previous is not None:
                unchanged = previous.status == "active" and previous.value == value and previous.availability_confidence == confidence
                if unchanged or revised_at is None:  # a correction needs its knowledge time
                    continue
                revision = previous.revision + 1
                available_at = max(datetime.fromisoformat(previous.available_at), datetime.fromisoformat(result["available_at"]), revised_at)
            store.record_observation(
                dataset_id=DATASET_ID, entity_id=instrument_id, stable_id=stable_id, value=value,
                source_id="sec_receipt", source_checksum=hashlib.sha256(
                    json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
                revision=revision, valid_from=event["sec_receipt_time"], published_at=event["sec_receipt_time"],
                observed_at=event["sec_receipt_time"], available_at=available_at, run_id=run_id,
                revised_at=revised_at if revision > 1 else None, availability_confidence=confidence,
            )


def earnings_information_features(store: BitemporalStore, feature_store: LocalFeatureStore, instrument_id: str) -> pd.DataFrame:
    """Register the features and return panel input rows; one row per event and availability time.

    A withdrawn (retracted) feature reads as ``None`` from its retraction time. ``availability_confidence`` is
    ``inferred`` when any feature value of the row comes from an inferred observation.
    """
    for feature in FEATURES:
        feature_store.register_feature(FeatureDefinition(
            feature, feature, units="ratio" if feature.startswith("sue") else "decimal", source_dataset=DATASET_ID))
    rows: dict[tuple[str, str], dict] = {}
    known: dict[str, dict] = {}
    inferred: dict[str, set[str]] = {}
    grade: dict[str, str] = {}
    for item in sorted(store.observations(DATASET_ID, entity_id=instrument_id), key=lambda o: (o.available_at, o.revision)):
        event, feature = item.stable_id.rsplit(":", 1)
        state = known.setdefault(event, {name: None for name in FEATURES})
        marks = inferred.setdefault(event, set())
        if item.status == "retracted":
            state[feature] = None
            marks.discard(feature)
        elif item.status == "active":
            state[feature] = item.value["value"]
            grade[event] = item.value["pit_grade"]
            (marks.add if item.availability_confidence == "inferred" else marks.discard)(feature)
        else:
            continue
        rows[(event, item.available_at)] = {
            "instrument_id": instrument_id, "date": item.valid_from[:10], "available_at": item.available_at,
            "pit_grade": grade.get(event, "observed"), "availability_confidence": "inferred" if marks else "exact", **state,
        }
    return pd.DataFrame(list(rows.values()), columns=["instrument_id", "date", "available_at", "pit_grade", "availability_confidence", *FEATURES])
