"""Canonical store and refresh for normal-stock fundamentals (one path per source, one merge rule).

Three small tables live under ``data/clean``:

* ``stock_fundamentals.parquet`` - statement and analyst evidence, by source and known_at version
* ``stock_snapshots.parquet``    - one row per fetch: profile, status and reason
* ``stock_fx.parquet``           - daily FX closes needed to compare a quote currency with the statements

Rows are only ever appended (a value that did not change is not re-appended), so ``known_at`` keeps
the first time each value was seen and the point-in-time view is exact for later replays.
Source order comes from ``configs/stock_fundamentals_v1.yaml``: filings first, then yfinance.
"""

from __future__ import annotations

import bisect
import functools
import hashlib
import json
import math
import os
import threading
from collections import Counter, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import yaml

from etf_cockpit.analysis.stock_metrics import (
    PERIOD_FIELDS, USABLE_STATUSES, VALUE_STATUSES, Period, as_utc, statement_usable_at,
)
from etf_cockpit.core.atomic_io import atomic_write_bytes, parquet_payload, validate_parquet_file
from etf_cockpit.core.code_digest import code_digest
from etf_cockpit.core.paths import ROOT
from etf_cockpit.core.values import in_rotation_week
from etf_cockpit.data import stock_sources as src
from etf_cockpit.data.duckdb_store import load_prices, price_store_exists
from etf_cockpit.data.fundamentals import (
    CONSTITUENT_METRIC_KEYS, CONSTITUENT_METRICS_PATH, load_constituent_metric_digests, write_constituent_metrics,
)
from etf_cockpit.data.esef_provider import fetch_stock_fundamentals as fetch_esef_fundamentals
from etf_cockpit.data.fx_data import load_fx_rates
from etf_cockpit.data.sec_edgar_provider import fetch_stock_fundamentals as fetch_sec_fundamentals
from etf_cockpit.data.sec_pit_facts import fact_known_at

CONFIG_NAME = "stock_fundamentals_v1.yaml"
ANALYST_FIELDS = ("eps_current", "eps_90d_ago", "revisions_up_30d", "revisions_down_30d")
# Additive identity and evidence-state columns (older stores read them as missing = unverified).
IDENTITY_FIELDS = ("period_days", "reporting_standard", "consolidation_scope", "share_class")
STATE_COLUMNS = (*IDENTITY_FIELDS, "value_status")  # value_status: JSON {field: state} for non-plain facts
FIELD_CURRENCY_COLUMNS = tuple(f"{name}_currency" for name in PERIOD_FIELDS)
PERIOD_COLUMNS = [
    "instrument_id", "period_end", "period_type", "fiscal_year", "currency", "source", "source_ref", "known_at", "available_at",
    *PERIOD_FIELDS, *FIELD_CURRENCY_COLUMNS, *ANALYST_FIELDS, *STATE_COLUMNS,
]
SNAPSHOT_COLUMNS = [
    "instrument_id", "known_at", "source", "status", "reason", "quote_currency", "financial_currency", "long_name",
    "sector", "industry", "country", "quote_type", "market_cap_provider", "shares_outstanding", "cik",
]
FX_COLUMNS = ["pair", "date", "rate", "known_at"]
_CONFIG_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


@dataclass(frozen=True)
class StockTarget:
    instrument_id: str
    name: str
    yahoo_symbol: str
    cik: str | None = None
    region: str = ""
    sector: str = ""
    currency: str = ""


@dataclass
class RefreshReport:
    per_instrument: dict[str, str] = field(default_factory=dict)  # id -> one-line outcome
    rows_added: int = 0
    failures: dict[str, str] = field(default_factory=dict)
    heavy_failure: str = ""  # set when too many fetches of one source ended in an error: the run is not complete
    statements_rule: str = ""  # the Yahoo statements rule (W3): stocks not due, and of them those with new statement rows


def store_paths(root: Path | None = None) -> dict[str, Path]:
    base = Path(root or ROOT) / "data" / "clean"
    return {
        "periods": base / "stock_fundamentals.parquet",
        "snapshots": base / "stock_snapshots.parquet",
        "fx": base / "stock_fx.parquet",
    }


def config_path(root: Path | None = None) -> Path:
    candidate = Path(root or ROOT) / "configs" / CONFIG_NAME
    if candidate.is_file():
        return candidate
    return ROOT / "configs" / CONFIG_NAME


def load_stock_config(root: Path | None = None) -> dict[str, Any]:
    path = config_path(root)
    stamp = path.stat().st_mtime
    cached = _CONFIG_CACHE.get(str(path))
    if cached and cached[0] == stamp:
        return cached[1]
    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    _CONFIG_CACHE[str(path)] = (stamp, loaded)
    return loaded


# ---------------------------------------------------------------------------------------------
# Table I/O
# ---------------------------------------------------------------------------------------------


def _read(path: Path, columns: Sequence[str]) -> pd.DataFrame:
    if not path.is_file():
        return pd.DataFrame(columns=list(columns))
    try:
        frame = pd.read_parquet(path)
    except Exception:  # unreadable store: treated as empty, never as data
        return pd.DataFrame(columns=list(columns))
    for column in columns:
        if column not in frame.columns:
            frame[column] = math.nan  # as a later write stores it; pd.NA made `value or ""` raise in the period merge
    return frame


def _write(path: Path, frame: pd.DataFrame) -> None:
    atomic_write_bytes(path, parquet_payload(frame.reset_index(drop=True)), validate_parquet_file)


def read_periods(root: Path | None = None) -> pd.DataFrame:
    frame = read_fundamentals(root)
    return frame[frame["period_type"].astype(str) != "ANALYST"].copy()


def read_fundamentals(root: Path | None = None) -> pd.DataFrame:
    """Read every canonical fundamentals row, including point-in-time analyst evidence."""

    return _read(store_paths(root)["periods"], PERIOD_COLUMNS)


def read_snapshots(root: Path | None = None) -> pd.DataFrame:
    return _read(store_paths(root)["snapshots"], SNAPSHOT_COLUMNS)


def read_fx(root: Path | None = None, *, include_canonical: bool = True) -> pd.DataFrame:
    """Read snapshot closes plus direct canonical quotes for PIT fallback, without persisting them."""

    snapshot = _read(store_paths(root)["fx"], FX_COLUMNS)
    if not include_canonical:
        return snapshot
    try:
        canonical = load_fx_rates(Path(root or ROOT) / "data" / "clean" / "fx.parquet")
    except Exception:  # unreadable fallback is unavailable, just like the snapshot store
        return snapshot
    if canonical.empty or not {"pair", "as_of_date", "rate", "available_at"}.issubset(canonical.columns):
        return snapshot
    fallback = canonical.loc[:, ["pair", "as_of_date", "rate", "available_at"]].rename(
        columns={"as_of_date": "date", "available_at": "known_at"}
    )
    fallback["pair"] = fallback["pair"].astype(str).str.replace("/", "", regex=False)
    snapshot = snapshot.assign(_canonical_fx=False)
    fallback["_canonical_fx"] = True
    if snapshot.empty:
        return fallback.reset_index(drop=True)
    return pd.concat([snapshot, fallback], ignore_index=True)


def _concat(frames: Sequence[pd.DataFrame], columns: Sequence[str]) -> pd.DataFrame:
    parts = [frame.reindex(columns=list(columns)).astype(object) for frame in frames if not frame.empty]
    if not parts:
        return pd.DataFrame(columns=list(columns))
    combined = pd.concat(parts, ignore_index=True)
    return combined.infer_objects()


def _same(left: object, right: object) -> bool:
    if pd.isna(left) and pd.isna(right):
        return True
    try:
        return abs(float(left) - float(right)) <= 1e-9 * max(1.0, abs(float(left)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return left == right


def _statement_stamp(value: object, source: object) -> datetime | None:
    if str(source) in {"sec_edgar", "sec_dei", "sec_cover", "sec_cover_units"}:
        text = str(value).strip()
        if len(text) == 10 and as_utc(text) is not None:
            return as_utc(fact_known_at({"filed": text}, {}))
    return as_utc(value)


def _period_version_key(row: Mapping[str, Any]) -> str:
    stamp = _statement_stamp(row.get("known_at"), row.get("source"))
    return "" if stamp is None else stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")


def append_period_rows(existing: pd.DataFrame, instrument_id: str, rows: Iterable[Mapping[str, Any]]) -> tuple[pd.DataFrame, int]:
    """Append changes against the stored versions visible at each incoming vintage."""
    ordered = sorted(rows, key=_period_version_key)
    added = append_period_rows_batch(existing, instrument_id, ordered)
    if not added:
        return existing, 0
    new = pd.DataFrame(added, columns=PERIOD_COLUMNS)
    combined = new if existing.empty else _concat([existing, new], PERIOD_COLUMNS)
    return combined, len(added)


def append_period_rows_batch(
    existing: pd.DataFrame,
    instrument_id: str,
    rows: Iterable[Mapping[str, Any]],
    *,
    should_skip: Callable[[Mapping[str, Any]], bool] | None = None,
    on_append: Callable[[Mapping[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    """Return rows ``append_period_rows`` would append across ordered vintages.

    The existing visible history is sorted and indexed once. As each knowledge
    time advances, only newly visible rows are added to the latest-version map.
    Callbacks let ingestion retain its durable-digest checks in the same order
    as the original one-row-at-a-time path.
    """
    mine = existing.loc[existing["instrument_id"].astype(str) == instrument_id]
    ordered = mine.sort_values("known_at", kind="mergesort").copy()
    ordered["__visible_at"] = [_period_version_key(row) for row in ordered.to_dict("records")]
    ordered["__rank"] = range(len(ordered))
    visible = ordered.sort_values("__visible_at", kind="mergesort").to_dict("records")
    latest: dict[tuple[str, ...], dict[str, Any]] = {}
    latest_order: dict[tuple[str, ...], tuple[str, int]] = {}

    def version_key(row: Mapping[str, Any]) -> tuple[str, ...]:
        key = (str(row["period_end"]), str(row["period_type"]), str(row["source"]))
        if str(row["period_type"]) == "SHARES":
            key += (str(row.get("source_ref")), str(row.get("available_at")), str(row.get("known_at")))
        return key

    def same_as_previous(previous: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
        return all(
            _same(previous.get(name), record.get(name))
            for name in (*PERIOD_FIELDS, *FIELD_CURRENCY_COLUMNS, *ANALYST_FIELDS, *STATE_COLUMNS, "currency")
        )

    added: list[dict[str, Any]] = []
    next_visible = 0
    next_rank = len(ordered)
    for row in rows:
        cutoff = _period_version_key(row)
        while next_visible < len(visible) and visible[next_visible]["__visible_at"] <= cutoff:
            stored = visible[next_visible]
            key = version_key(stored)
            order = (stored["__visible_at"], int(stored["__rank"]))
            if order >= latest_order.get(key, ("", -1)):
                latest[key] = stored
                latest_order[key] = order
            next_visible += 1

        if should_skip is not None and should_skip(row):
            continue
        key = version_key(row)
        record = {column: row.get(column) for column in PERIOD_COLUMNS}
        record["instrument_id"] = instrument_id
        previous = latest.get(key)
        if previous is not None and same_as_previous(previous, record):
            continue
        added.append(record)
        latest[key] = record
        latest_order[key] = (cutoff, next_rank)
        next_rank += 1
        if on_append is not None:
            on_append(row)
    return added


# ---------------------------------------------------------------------------------------------
# Point-in-time view
# ---------------------------------------------------------------------------------------------


def _present(value: object) -> bool:
    return value is not None and not pd.isna(value) and str(value) != ""


def _row_status(row: Mapping[str, Any]) -> dict[str, str]:
    """Per-field evidence states stored on a row (JSON); anything unreadable is treated as absent."""

    raw = row.get("value_status")
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except ValueError:
        return {}
    return {str(k): str(v) for k, v in loaded.items()} if isinstance(loaded, dict) else {}


_DURATION_TOLERANCE_DAYS = 4  # two durations of one period differ by at most a few days
# a 52/53-week fiscal period ends up to 7 days from the month end a provider labels it with; quarters are ~91 days apart


def period_merge_gate(anchor: Mapping[str, Any], row: Mapping[str, Any], *, snap_days: int = 7) -> tuple[bool, str | None]:
    """May ``row`` be merged into the period of ``anchor``?  (P1-11)

    The end-date drift is only a candidate filter. A merge needs a verified, matching reporting
    standard, consolidation/owner scope, share class and period duration on both rows, and the same
    currency; an attribute that is unknown on either row is unverified and refuses the merge. The one
    exception is a row of the same source and the same period end: that is a later version of the
    same provider period (restatement or sparse update), not a cross-source merge, so unknown
    attributes are tolerated there (known attributes must still match).
    """

    drift = abs((anchor["_end"] - row["_end"]).days)
    if drift > snap_days:
        return False, "period ends are too far apart"
    same_version_stream = drift == 0 and str(anchor.get("source")) == str(row.get("source"))
    for name in ("reporting_standard", "consolidation_scope", "share_class"):
        left, right = anchor.get(name), row.get(name)
        if _present(left) and _present(right):
            if str(left) != str(right):
                return False, f"{name} differs ({left} vs {right})"
        elif not same_version_stream:
            return False, f"{name} is not verified on both rows"
    left_days, right_days = anchor.get("period_days"), row.get("period_days")
    if _present(left_days) and _present(right_days):
        if abs(float(left_days) - float(right_days)) > _DURATION_TOLERANCE_DAYS:
            return False, f"period duration differs ({left_days} vs {right_days} days)"
    elif not same_version_stream:
        return False, "period duration is not verified on both rows"
    if not same_version_stream and str(anchor.get("currency") or "") != str(row.get("currency") or ""):
        return False, "currencies differ"
    return True, None


def _cluster_rows(visible: Sequence[dict[str, Any]], snap_days: int) -> list[dict[str, Any]]:
    """Group the rows known at one moment (sorted best source first) into periods.

    A row that fails the merge gate against every candidate anchor starts its own period. If a
    better-or-equal ranked row of a *different* source contradicts it, that period is suppressed:
    the contradicted evidence is not offered as a competing period from that moment on. Later versions
    of the same source stay as their own period.
    """

    clusters: list[dict[str, Any]] = []
    for row in visible:
        blockers: list[dict[str, Any]] = []
        for cluster in clusters:
            if abs((cluster["anchor"]["_end"] - row["_end"]).days) > snap_days:
                continue
            allowed, _why = period_merge_gate(cluster["anchor"], row, snap_days=snap_days)
            if allowed:
                cluster["rows"].append(row)
                break
            blockers.append(cluster["anchor"])
        else:
            contradicted = any(str(b["source"]) != str(row["source"]) and b["_rank"] <= row["_rank"] for b in blockers)
            clusters.append({"rows": [row], "anchor": row, "suppressed": contradicted})
    return clusters


def _row_period(row: Mapping[str, Any], fields: Mapping[str, str]) -> Period | None:
    known = _statement_stamp(row.get("known_at"), row.get("source"))
    end = as_utc(row.get("period_end"))
    if known is None or end is None:
        return None
    values: dict[str, Any] = {name: float(row[name]) for name in PERIOD_FIELDS if name in row and pd.notna(row.get(name))}
    for name in PERIOD_FIELDS:
        field_currency = row.get(f"_{name}_currency", row.get(f"{name}_currency"))
        if field_currency is not None and not pd.isna(field_currency):
            values[f"__currency_{name}"] = str(field_currency)
        field_known = row.get(f"_{name}_known_at")
        if field_known is not None:
            values[f"__known_at_{name}"] = str(field_known)
    return Period(
        value_status=_row_status(row),
        period_end=end.date(),
        period_type=str(row.get("period_type")),
        known_at=known,
        currency=str(row.get("currency") or ""),
        source=str(row.get("source") or ""),
        values=values,
        field_sources=dict(fields),
        source_ref=str(row.get("source_ref") or ""),
        available_at=_statement_stamp(row.get("available_at"), row.get("source")),
    )


# Valueless states that end a fact: carry-forward stops at them, and a lower-ranked source may not fill them in.
_NON_USABLE = tuple(state for state in VALUE_STATUSES if state not in USABLE_STATUSES)
_FILL_BLOCKING = ("conflicted", "not_applicable", "invalid")


def _merged_view(
    cluster_rows: Sequence[dict[str, Any]],
    moment: datetime,
    rank: Mapping[str, int],
    last: dict[tuple[str, str], tuple],
    key: tuple[str, str],
) -> Period | None:
    """One point-in-time version of a merged period: first source wins, later sources fill gaps."""

    by_source: dict[str, list[dict[str, Any]]] = {}
    for row in cluster_rows:
        by_source.setdefault(str(row["source"]), []).append(row)
    chosen: list[dict[str, Any]] = []
    for source in sorted(by_source, key=lambda name: rank.get(name, len(rank))):
        known = by_source[source][::-1]  # at an equal known_at the later-appended row is the newer version (a re-parse)
        latest = max(known, key=lambda item: item["_known"])
        merged_source = dict(latest)
        # A sparse later statement row is not evidence that an earlier field was retracted: carry each
        # field forward from its newest known version for this source and period. An explicit
        # non-usable state on a newer version (conflicted, unavailable, not_applicable, stale, invalid,
        # partial) is such evidence and ends the carry-forward; the state travels with the field.
        for name in PERIOD_FIELDS:
            for version in sorted(known, key=lambda item: item["_known"], reverse=True):
                if str(version.get("currency") or "") != str(latest.get("currency") or ""):
                    continue
                version_status = _row_status(version)
                has_value = name in version and pd.notna(version.get(name))
                if not has_value and version_status.get(name) in _NON_USABLE:
                    merged_source[f"_{name}_status"] = version_status[name]
                    merged_source.pop(name, None)
                    break
                if has_value:
                    merged_source.pop(f"_{name}_status", None)
                    if name in version_status:
                        merged_source[f"_{name}_status"] = version_status[name]
                    merged_source[name] = version[name]
                    merged_source[f"_{name}_known_at"] = version["_known"].isoformat()
                    currency_column = f"{name}_currency"
                    if currency_column in version and pd.notna(version.get(currency_column)):
                        merged_source[currency_column] = version[currency_column]
                    break
                currency_column = f"{name}_currency"
                if str(version.get(currency_column) or "") == "currency_mismatch":
                    merged_source[currency_column] = "currency_mismatch"
                    break
        chosen.append(merged_source)
    primary = chosen[0]
    values: dict[str, Any] = {}
    field_sources: dict[str, str] = {}
    field_status: dict[str, str] = {}
    for row in chosen:
        if str(row.get("currency") or "") != str(primary.get("currency") or ""):
            continue
        for name in PERIOD_FIELDS:
            if name in values:
                continue
            if field_status.get(name) in _FILL_BLOCKING:
                continue  # a conflicted / not applicable / invalid fact is not filled in from a lower-ranked source
            row_state = str(row.get(f"_{name}_status") or "")
            has_value = name in row and pd.notna(row.get(name))
            if not has_value and row_state in _NON_USABLE:
                field_status.setdefault(name, row_state)  # unavailable / stale may still be filled by a lower-ranked source
                continue
            if has_value:
                if row_state:
                    field_status[name] = row_state
                else:
                    field_status.pop(name, None)
                values[name] = row[name]
                field_sources[name] = str(row["source"])
                values[f"_{name}_known_at"] = row.get(f"_{name}_known_at", row["_known"].isoformat())
                field_currency = row.get(f"{name}_currency")
                if field_currency is not None and not pd.isna(field_currency):
                    values[f"_{name}_currency"] = str(field_currency)
            elif f"_{name}_currency" not in values and str(row.get(f"{name}_currency") or "") == "currency_mismatch":
                values[f"_{name}_currency"] = "currency_mismatch"
    # A non-zero NCI (a loss share is negative) invalidates unverified parent-income attribution across the
    # complete merged view: neither sparse carry-forward nor a fallback source
    # may restore income removed by a newer filing's ownership-scope guard.
    # The one exception is a source that verified the attribution itself and said so with an explicit
    # ``observed`` state on the field (ESEF: ProfitLossAttributableToOwnersOfParent is parent-only by definition).
    # SEC NetIncomeLoss is parent-only too; its state counts only when the income and the NCI come from one version,
    # whose parse saw the NCI and checked every selected concept.
    income_source, income_state = field_sources.get("net_income_parent"), field_status.get("net_income_parent")
    verified_parent_income = (income_source == "esef" and income_state == "observed") or (
        income_source == "sec_edgar" and income_state in ("observed", "derived")
        and values.get("_net_income_parent_known_at") == values.get("_minority_interest_known_at"))
    blocked_parent_income = (values.get("minority_interest") or 0.0) != 0.0 and not verified_parent_income
    if blocked_parent_income:
        for name in ("net_income_parent", "_net_income_parent_currency", "_net_income_parent_known_at"):
            values.pop(name, None)
        field_sources.pop("net_income_parent", None)
    signature = (
        tuple(sorted((k, float(v)) for k, v in values.items() if k in PERIOD_FIELDS)),
        tuple(sorted((k, str(v)) for k, v in values.items() if k.startswith("_") and k.endswith("_currency"))),
        str(primary.get("currency")),
        str(primary.get("source")),
        tuple(sorted(field_sources.items())),
        tuple(sorted(field_status.items())),
    )
    if signature == last.get(key):
        return None
    last[key] = signature
    merged = {**primary, **values, "known_at": moment.isoformat(), "period_end": primary["period_end"]}
    merged["value_status"] = json.dumps(field_status, sort_keys=True) if field_status else ""
    if blocked_parent_income:
        merged.pop("net_income_parent", None)
        merged.pop("net_income_parent_currency", None)
        merged.pop("_net_income_parent_currency", None)
        merged.pop("_net_income_parent_known_at", None)
    return _row_period(merged, field_sources)


def periods_for(instrument_id: str, frame: pd.DataFrame, chain: Sequence[str], *, snap_days: int = 7) -> list[Period]:
    """Merged point-in-time versions: the first source in ``chain`` wins, later sources fill gaps.

    A later source only fills a field for the same period (period ends within ``snap_days``) and the
    same currency; each field remembers its source. One version is produced per distinct ``known_at``
    so a replay at an earlier decision time never sees a value that was learned later.
    """

    mine = frame[frame["instrument_id"].astype(str) == str(instrument_id)]
    if mine.empty:
        return []
    rank = {name: index for index, name in enumerate(chain)}
    reported = []
    for _, row in mine[mine["period_type"].astype(str) == "SHARES"].iterrows():
        available, known = (_statement_stamp(row.get(name), row.get("source")) for name in ("available_at", "known_at"))
        if available is None or known is None:
            continue
        period = _row_period({**dict(row), "known_at": max(available, known)}, {"shares_outstanding": str(row["source"])})
        if period is not None:
            reported.append(period)
    rows = [dict(row) for _, row in mine.iterrows() if str(row.get("period_type")) not in ("ANALYST", "SHARES")]
    for row in rows:
        row["_rank"] = rank.get(str(row.get("source")), len(rank))
        row["_end"] = as_utc(row.get("period_end"))
        known_at = _statement_stamp(row.get("known_at"), row.get("source"))
        available_at = _statement_stamp(row.get("available_at"), row.get("source"))
        row["_known"] = None if known_at is None else statement_usable_at(known_at, available_at)
    rows = [row for row in rows if row["_end"] is not None and row["_known"] is not None]
    # Compatibility is decided per publication moment from the evidence known at that moment only:
    # a row is never discarded because of a source that was first known later (point-in-time replay).
    periods: list[Period] = []
    last: dict[tuple[str, str], tuple] = {}
    for period_type in sorted({str(row["period_type"]) for row in rows}):
        group = [row for row in rows if str(row["period_type"]) == period_type]
        for moment in sorted({row["_known"] for row in group}):
            visible = sorted((row for row in group if row["_known"] <= moment), key=lambda item: (item["_rank"], item["_end"], item["_known"]))
            for cluster in _cluster_rows(visible, snap_days):
                if cluster["suppressed"] or not any(row["_known"] == moment for row in cluster["rows"]):
                    continue
                period = _merged_view(cluster["rows"], moment, rank, last, (period_type, cluster["anchor"]["_end"].date().isoformat()))
                if period is not None:
                    periods.append(period)
    return periods + reported


def group_rows(frame: pd.DataFrame, column: str = "instrument_id") -> Callable[[str], pd.DataFrame]:
    """The rows of one id, as ``frame[frame[column].astype(str) == id]`` gives them (same rows, same order), grouped once."""

    positions = frame.groupby(frame[column].astype(str).to_numpy(), sort=False).indices
    empty = frame.iloc[0:0]

    def rows(instrument_id: str) -> pd.DataFrame:
        found = positions.get(str(instrument_id))
        return empty if found is None else frame.iloc[found]

    return rows


def latest_snapshot(instrument_id: str, snapshots: pd.DataFrame, decision_time: datetime, *, ok_only: bool = True) -> dict[str, Any] | None:
    mine = snapshots[snapshots["instrument_id"].astype(str) == str(instrument_id)]
    if ok_only:
        mine = mine[mine["status"].astype(str) == "ok"]
    # Only a Yahoo profile row has a quote currency. A filing row (SEC, ESEF) must not replace an older profile with
    # blanks when the Yahoo fetch of the newer run failed. The returned row keeps its own known_at.
    has_profile = mine["quote_currency"].notna().to_numpy()
    eligible: list[tuple[bool, datetime, int]] = []  # profile rows first, then newest, then last stored
    for position, value in enumerate(mine["known_at"]):
        known = as_utc(value)
        if known is not None and known <= decision_time:
            eligible.append((bool(has_profile[position]), known, position))
    if not eligible:
        return None
    eligible.sort(reverse=True)
    row = next(mine.iloc[[eligible[0][2]]].iterrows())[1]  # the values exactly as a row of iterrows gives them
    result = {k: (None if pd.isna(v) else v) for k, v in row.items()}
    # A partly failed Yahoo fetch can return a profile without its classification: keep the last known one. Dated
    # market values (cap, shares, currency) are never carried from another row.
    for name in ("sector", "industry", "country"):
        if not result.get(name) and name in mine:
            older = (mine[name].iloc[position] for _, _, position in eligible)
            result[name] = next((item for item in older if pd.notna(item) and item), result.get(name))
    return result


def latest_analyst(instrument_id: str, periods: pd.DataFrame, decision_time: datetime) -> dict[str, Any] | None:
    """Latest analyst evidence from the canonical fundamentals store, known by the decision time."""

    mine = periods[(periods["instrument_id"].astype(str) == str(instrument_id)) & (periods["period_type"].astype(str) == "ANALYST")]
    best: dict[str, Any] | None = None
    best_time: datetime | None = None
    for _, row in mine.iterrows():
        known = as_utc(row.get("known_at"))
        if known is None or known > decision_time:
            continue
        if best_time is None or known >= best_time:
            best = {name: (None if pd.isna(row.get(name)) else row.get(name)) for name in ANALYST_FIELDS}
            best.update(known_at=known.isoformat(), source=str(row.get("source") or "yfinance"))
            best_time = known
    return best


def no_data_reason(instrument_id: str, snapshots: pd.DataFrame, decision_time: datetime, periods_present: bool) -> str | None:
    """Why an instrument has no usable fundamentals: the newest fetch outcome, or 'never fetched'."""

    mine = snapshots[snapshots["instrument_id"].astype(str) == str(instrument_id)]
    if mine.empty:
        return "fundamentals were never fetched for this instrument: run 'Refresh stock fundamentals'"
    cutoff = pd.Timestamp(decision_time)
    cutoff = cutoff.tz_localize("UTC") if cutoff.tzinfo is None else cutoff.tz_convert("UTC")
    known_at = pd.to_datetime(mine["known_at"], errors="coerce", utc=True)
    mine = mine.loc[known_at.notna() & known_at.le(cutoff)].assign(__known_at=known_at.loc[known_at.notna() & known_at.le(cutoff)])
    if mine.empty:
        return "fundamentals were never fetched for this instrument: run 'Refresh stock fundamentals'"
    newest = mine.sort_values("__known_at").iloc[-1]
    if str(newest.get("status")) != "ok" and str(newest.get("reason") or ""):
        return str(newest["reason"])
    if not periods_present:
        return "the last fetch returned no statements for this instrument"
    return None


def fx_rate(
    pair: str,
    on_date: date,
    fx: pd.DataFrame,
    *,
    decision_time: datetime | None = None,
    max_age_days: int = 7,
) -> tuple[float | None, str | None]:
    """Latest eligible snapshot close, then canonical close; direct pairs first.

    Canonical ``available_at`` is carried as ``known_at`` by ``read_fx``. It needs
    an explicit decision time and obeys the same seven-day freshness limit. With no
    direct row, the canonical EUR pairs of one date and one cut-off answer the inverse
    pair (1 / rate) and the cross of two EUR pairs (EUR/b divided by EUR/a).
    """

    def eligible(name: str) -> list[tuple[bool, date, datetime, float]]:
        found = []
        for _, row in fx[fx["pair"].astype(str) == name].iterrows():
            canonical = bool(row.get("_canonical_fx", False))
            if canonical and decision_time is None:
                continue
            when = as_utc(row.get("date"))
            if when is None or pd.isna(when) or not 0 <= (on_date - when.date()).days <= max_age_days:
                continue
            known = as_utc(row.get("known_at"))
            if decision_time is not None and (known is None or pd.isna(known) or known > decision_time):
                continue
            try:
                rate = float(row["rate"])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(rate) or rate <= 0:
                continue
            found.append((not canonical, when.date(), known or datetime.min.replace(tzinfo=timezone.utc), rate))
        return found

    best: tuple[bool, date, datetime, float] | None = None
    conflict = False
    for candidate in eligible(pair):
        if best is None or candidate[:3] > best[:3]:
            best = candidate
            conflict = False
        elif candidate[:3] == best[:3] and candidate[3] != best[3]:
            conflict = True
    if conflict:
        return None, None
    if best is not None:
        return best[3], best[1].isoformat()
    if len(pair) != 6:
        return None, None

    def canonical_leg(name: str) -> dict[tuple[date, datetime], float]:
        # Keyed by (date, known_at); a key with two different rates is no evidence.
        legs: dict[tuple[date, datetime], set[float]] = {}
        for local, when, observed, rate in eligible(name):
            if not local:
                legs.setdefault((when, observed), set()).add(rate)
        return {key: next(iter(rates)) for key, rates in legs.items() if len(rates) == 1}

    left, right = pair[:3], pair[3:]
    if right == "EUR":  # the inverse of the canonical EUR/left pair
        numerator, denominator = None, canonical_leg(f"EUR{left}")
    elif left != "EUR":  # EUR/right divided by EUR/left
        numerator, denominator = canonical_leg(f"EUR{right}"), canonical_leg(f"EUR{left}")
    else:
        return None, None
    shared = [key for key in denominator if numerator is None or key in numerator]
    if not shared:
        return None, None
    key = max(shared)
    return (1.0 if numerator is None else numerator[key]) / denominator[key], key[0].isoformat()


# ---------------------------------------------------------------------------------------------
# Refresh
# ---------------------------------------------------------------------------------------------


STATEMENT_ROTATION_WEEKS = 13


def statements_due(instrument_id: str, stored: pd.DataFrame, today: date) -> bool:
    """Whether the Yahoo statement request can bring a new period (lever W3). ``stored``: the instrument's stored rows.

    Due without a stored Yahoo FY or Q row; in the instrument's rotation week (a stable hash of the id over the weeks
    since 0001-01-01, so every id is due once in any 13 consecutive weeks: a restatement waits at most that long);
    and from the newest stored period end + 3 months + 7 days on, + 6 months + 7 days when the stored period ends
    are 150 days or more apart (half-year and annual reporters).
    """

    if in_rotation_week(instrument_id, today, STATEMENT_ROTATION_WEEKS):
        return True
    mine = stored.loc[stored["source"].astype(str).eq("yfinance") & stored["period_type"].astype(str).isin(["FY", "Q"])]
    ends = sorted(set(pd.to_datetime(mine["period_end"], errors="coerce", utc=True).dropna().dt.tz_localize(None).dt.normalize()))
    if not ends:
        return True
    steps = [(later - earlier).days for earlier, later in zip(ends, ends[1:])]
    months = 6 if steps and min(steps[-3:]) >= 150 else 3
    return pd.Timestamp(today) >= ends[-1] + pd.DateOffset(months=months, days=7)


_SEC_WORKERS = 8  # requests take ~0.4-1 s; 8 in flight keep the shared SEC limiter (~8 requests/s) busy
_SEC_AHEAD = 16  # targets fetched ahead of the in-order apply: bounds the parsed results held in memory


def refresh_stock_fundamentals(
    targets: Sequence[StockTarget],
    *,
    root: Path | None = None,
    now: datetime | None = None,
    config: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
    yfinance_fetch: Callable[..., src.FetchResult] = src.fetch_yfinance,
    edgar_fetch: Callable[..., src.FetchResult] = fetch_sec_fundamentals,
    esef_fetch: Callable[..., src.FetchResult] = fetch_esef_fundamentals,
    cik_resolver: Callable[..., str | None] | None = None,
    fx_fetch: Callable[..., list[tuple[str, float]]] = src.fetch_fx_rates,
    progress: Callable[[str], None] | None = None,
) -> RefreshReport:
    """Fetch the configured source chain for each target and append new or changed facts."""

    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cfg = dict(config) if config is not None else load_stock_config(root)
    env = os.environ if environ is None else environ
    chain = list((cfg.get("sources", {}) or {}).get("chain", ["sec_edgar", "esef", "yfinance"]))
    agent = src.sec_user_agent(cfg, env)
    if cik_resolver is None:  # the SEC ticker file is downloaded once per run, not once per target
        cik_resolver = functools.partial(src.resolve_cik, fetch=functools.cache(src.http_get_json))
    paths = store_paths(root)
    stored = read_fundamentals(root)
    stored_rows = stored.groupby(stored["instrument_id"].astype(str).to_numpy(), sort=False).indices
    new_rows: dict[str, list[dict[str, Any]]] = {}
    added_rows: list[dict[str, Any]] = []

    def append(instrument_id: str, rows: Iterable[Mapping[str, Any]]) -> int:
        """``append_period_rows`` on this instrument's stored and new rows only; the store is concatenated once, at the end."""

        mine = stored.iloc[stored_rows[instrument_id]] if instrument_id in stored_rows else stored.iloc[0:0]
        extra = new_rows.setdefault(instrument_id, [])
        frame = _concat([mine, pd.DataFrame(extra, columns=PERIOD_COLUMNS)], PERIOD_COLUMNS) if extra else mine
        combined, count = append_period_rows(frame, instrument_id, rows)
        records = combined.iloc[len(combined) - count:].to_dict("records") if count else []
        extra.extend(records)
        added_rows.extend(records)
        return count

    snapshots = read_snapshots(root)
    for _, legacy in snapshots.iterrows():
        analyst = {name: legacy.get(name) for name in ANALYST_FIELDS if name in snapshots.columns}
        if not any(value is not None and not pd.isna(value) for value in analyst.values()):
            continue
        known_at = legacy.get("known_at")
        known_day = as_utc(known_at)
        if known_day is None:
            continue
        source = str(legacy.get("source") or "yfinance")
        migrated = {
            "period_end": known_day.date().isoformat(),
            "period_type": "ANALYST",
            "fiscal_year": known_day.year,
            "currency": legacy.get("financial_currency") or "",
            "source": source,
            "source_ref": "",
            "known_at": known_at,
            **analyst,
        }
        append(str(legacy.get("instrument_id") or ""), [migrated])
    fx = read_fx(root, include_canonical=False)
    report = RefreshReport()
    fetched: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    snapshot_rows: list[dict[str, Any]] = []
    fx_rows: list[dict[str, Any]] = []
    fx_cache: dict[tuple[str, str], list[tuple[str, float]]] = {}

    def cached_fx(base: str, quote: str) -> list[tuple[str, float]]:
        """One FX fetch per pair per run; an empty or failed fetch is not kept, so the next stock fetches it again."""

        series = fx_cache.get((base, quote)) or fx_fetch(base, quote)
        if series:
            fx_cache[(base, quote)] = series
        return series

    cik_locks: dict[str, threading.Lock] = {}

    def sec_fetch(cik: str) -> src.FetchResult:
        """Worker: network, parse and the provider's per-CIK cache files. Share classes of one CIK wait here, so the per-run cache answers the second."""

        with cik_locks.setdefault(str(cik).lstrip("0"), threading.Lock()):
            return edgar_fetch(cik, cfg, user_agent=agent)

    def start_sec(target: StockTarget) -> tuple[str | None, str | None, Future | None]:
        """Main thread: the CIK (the ticker file is fetched once, here) and its companyfacts fetch in a worker."""

        cik, note = target.cik, None
        if "sec_edgar" not in chain:
            return cik, None, None
        if cik is None and agent:
            try:
                cik = cik_resolver(target.yahoo_symbol, agent)
            except Exception as exc:
                note = f"SEC ticker lookup failed: {str(exc)[:80]}"
        return cik, note, (sec_pool.submit(sec_fetch, cik) if cik is not None else None)

    not_due: set[str] = set()  # stocks whose Yahoo statement request the rule skips (or, when off, would skip)
    delayed: list[str] = []  # of them, the stocks with new or changed Yahoo statement rows in this run
    if "yfinance" in chain and yfinance_fetch is src.fetch_yfinance:
        # One batched v7 quote per 500 targets instead of one per stock (lever W5); statement requests only where a new
        # period can exist (lever W3, config sources.yfinance_statements_only_when_due). The rule is off until 4 weeks of
        # comparison: every stock is then fetched, and the report counts what the rule would have skipped and delayed.
        quotes = src.fetch_yahoo_quotes([target.yahoo_symbol for target in targets])
        skip_rule = bool((cfg.get("sources", {}) or {}).get("yfinance_statements_only_when_due", False))

        def fetch_one(target: StockTarget) -> src.FetchResult:
            mine = stored.iloc[stored_rows[target.instrument_id]] if target.instrument_id in stored_rows else stored.iloc[0:0]
            if not statements_due(target.instrument_id, mine, stamp.date()):
                not_due.add(target.instrument_id)
                return src.fetch_yfinance(target.yahoo_symbol, cfg, now=stamp, quotes=quotes, with_statements=not skip_rule)
            return src.fetch_yfinance(target.yahoo_symbol, cfg, now=stamp, quotes=quotes)
    else:
        def fetch_one(target: StockTarget) -> src.FetchResult:
            return yfinance_fetch(target.yahoo_symbol, cfg, now=stamp)

    # Yahoo is fetched ahead in 4 threads (one shared session and rate limit); SEC companyfacts at most _SEC_AHEAD targets
    # ahead in _SEC_WORKERS threads (the provider's shared limiter). Every result is applied here, in target order.
    # The default SEC fetch has no shared limiter, only fetch_edgar's sleep per call: its requests stay serial, in one worker.
    pool = ThreadPoolExecutor(max_workers=4)
    sec_pool = ThreadPoolExecutor(max_workers=1 if edgar_fetch is fetch_sec_fundamentals else _SEC_WORKERS)
    try:
        yahoo = pool.map(fetch_one, targets) if "yfinance" in chain else iter(())
        sec_ahead = deque(start_sec(target) for target in targets[:_SEC_AHEAD])
        for index, target in enumerate(targets):
            if index + _SEC_AHEAD < len(targets):
                sec_ahead.append(start_sec(targets[index + _SEC_AHEAD]))
            resolved, lookup_note, sec_job = sec_ahead.popleft()
            notes: list[str] = []
            cik = target.cik
            for source in chain:
                if source == "sec_edgar":
                    cik = resolved
                    if lookup_note:
                        notes.append(lookup_note)
                        fetched[source] += 1
                        errors[source] += 1
                    if sec_job is None:
                        if "." not in target.yahoo_symbol:  # a non-US listing has no CIK: not a gap worth reporting
                            notes.append("SEC EDGAR skipped: " + ("no CIK resolved" if agent else "no SEC User-Agent configured (set ETF_COCKPIT_SEC_EDGAR_USER_AGENT)"))
                        continue
                    result = sec_job.result()
                elif source == "esef":
                    result = esef_fetch(target.instrument_id, cfg, root=root)
                    if result.status == "unavailable":  # nothing imported for this issuer (e.g. a US filer): not a gap worth reporting
                        continue
                elif source == "yfinance":
                    result = next(yahoo)
                else:
                    continue
                fetched[source] += 1
                errors[source] += result.status == "error"  # not_found and no_statements are answers, a retry changes nothing
                added = append(target.instrument_id, result.rows)
                report.rows_added += added
                if added and result.source == "yfinance" and target.instrument_id in not_due:
                    delayed.append(target.instrument_id)
                if result.source == "yfinance":
                    analyst = {name: result.snapshot.get(name) for name in ANALYST_FIELDS}
                    if any(value is not None and not pd.isna(value) for value in analyst.values()):
                        known_at = result.snapshot.get("known_at") or stamp.isoformat()
                        known_day = as_utc(known_at)
                        if known_day is not None:
                            analyst_row = {
                                    "period_end": known_day.date().isoformat(),
                                    "period_type": "ANALYST",
                                    "fiscal_year": known_day.year,
                                    "currency": result.snapshot.get("financial_currency") or "",
                                    "source": result.source,
                                    "source_ref": "",
                                    "known_at": known_at,
                                    **analyst,
                                }
                            append(target.instrument_id, [analyst_row])
                if result.status != "ok":
                    notes.append(f"{result.source}: {result.reason or result.status}")
                elif result.statement_errors:  # partial statements are recorded, never swallowed
                    notes.append(f"{result.source}: {result.reason or 'partial statements'}")
                if result.snapshot:
                    row = {column: result.snapshot.get(column) for column in SNAPSHOT_COLUMNS}
                    row.update(instrument_id=target.instrument_id, known_at=result.snapshot.get("known_at") or stamp.isoformat(), source=result.source, status=result.status, reason=result.reason, cik=cik)
                    snapshot_rows.append(row)
                if result.source == "yfinance" and result.status == "ok":
                    fx_rows.extend(_needed_fx(result.snapshot, cached_fx, stamp, cfg))
            report.per_instrument[target.instrument_id] = "; ".join(notes) if notes else "ok"
            if notes and target.instrument_id not in stored_rows and not new_rows.get(target.instrument_id):
                report.failures[target.instrument_id] = "; ".join(notes)
            if progress:
                progress(f"{target.instrument_id}: {report.per_instrument[target.instrument_id]}")
    finally:  # cancel both queues before any join; each pool is shut down even if the other's shutdown raises
        try:
            sec_pool.shutdown(wait=False, cancel_futures=True)
        finally:
            try:
                pool.shutdown(cancel_futures=True)
            finally:
                sec_pool.shutdown()
    if "yfinance" in chain and yfinance_fetch is src.fetch_yfinance:
        report.statements_rule = (
            f"Yahoo statements rule {'on' if skip_rule else 'off (shadow)'}: {len(not_due)} of {len(targets)} stocks not due; "
            f"{len(delayed)} of them stored new or changed statement rows"
            + (": " + ", ".join(delayed[:50]) + (", ..." if len(delayed) > 50 else "") if delayed else "")
        )
    limit = float((cfg.get("sources", {}) or {}).get("max_fetch_error_share", 0.10))
    report.heavy_failure = "; ".join(
        f"{source}: {errors[source]} of {count} fetches failed" for source, count in fetched.items() if errors[source] > limit * count
    )
    periods = _concat([stored, pd.DataFrame(added_rows, columns=PERIOD_COLUMNS)], PERIOD_COLUMNS) if added_rows else stored
    _write(paths["periods"], periods)
    if snapshot_rows:
        _write(paths["snapshots"], _concat([snapshots, pd.DataFrame(snapshot_rows, columns=SNAPSHOT_COLUMNS)], SNAPSHOT_COLUMNS))
    if fx_rows:
        incoming = pd.DataFrame(fx_rows, columns=FX_COLUMNS).drop_duplicates()
        fx_key = ["pair", "date"]
        recent = fx.assign(_stamp=pd.to_datetime(fx["known_at"], errors="coerce", format="mixed", utc=True))
        recent = recent.loc[recent["_stamp"].le(stamp)]
        latest = recent.loc[recent["_stamp"].eq(recent.groupby(fx_key)["_stamp"].transform("max"))]
        latest = latest.drop_duplicates(subset=[*fx_key, "rate"]).drop_duplicates(fx_key, keep=False)
        previous = latest[fx_key + ["rate"]].rename(columns={"rate": "_previous"})
        comparison = incoming.merge(previous, on=fx_key, how="left", validate="many_to_one")
        changed = comparison.loc[
            comparison["rate"].ne(comparison["_previous"]) | comparison.duplicated(fx_key, keep=False), FX_COLUMNS
        ]
        stored_keys = pd.MultiIndex.from_frame(fx[FX_COLUMNS])
        additions = changed.loc[~pd.MultiIndex.from_frame(changed).isin(stored_keys)]
        if not additions.empty:
            _write(paths["fx"], _concat([fx, additions], FX_COLUMNS))
    skipped = produce_constituent_metrics([target.instrument_id for target in targets], root=root, config=cfg)
    if skipped:
        for instrument_id in report.per_instrument:
            report.per_instrument[instrument_id] += f"; constituent metrics unavailable: {skipped}"
    return report


_METRIC_PRICE_BATCH = 250  # instruments per price read: all stock histories at once (21 M rows) need more than 4 GB


def _row_hashes(frame: pd.DataFrame) -> pd.Series:
    """One 64-bit hash per row of all its values. A whole-number or boolean column is hashed as float or object, so a
    value's hash does not depend on the dtype that the other rows of one read give its column."""

    total = np.zeros(len(frame), dtype=np.uint64)
    for name in sorted(frame.columns, key=str):
        values = frame[name]
        if values.dtype == bool:
            values = values.astype(object)
        elif values.dtype.kind in "iu":
            values = values.astype("float64")
        total = total * np.uint64(1_000_003) ^ pd.util.hash_pandas_object(values, index=False).to_numpy()
    return pd.Series(total, index=frame.index)


def _fx_rows_by_pair(fx: pd.DataFrame) -> dict[str, tuple[list[datetime], np.ndarray]]:
    """Per pair: the row stamps (``as_utc``, as ``fx_rate`` reads them; a row without one is never read) in order and
    the row hashes in that order. ``fx_rate`` does not depend on row order, so equal-stamp rows sort by hash."""

    rows: dict[str, list[tuple[datetime, int]]] = {}
    for pair, known, value in zip(fx["pair"].astype(str), fx["known_at"], _row_hashes(fx).to_numpy()):
        stamp = as_utc(known)
        if stamp is not None:
            rows.setdefault(pair, []).append((stamp, int(value)))
    return {pair: ([stamp for stamp, _ in sorted(items)], np.array([value for _, value in sorted(items)], dtype=np.uint64))
            for pair, items in rows.items()}


def produce_constituent_metrics(
    instrument_ids: Iterable[str],
    *,
    root: Path | None = None,
    config: Mapping[str, Any] | None = None,
) -> str | None:
    """Write one metric vintage per instrument and statement ``known_at`` for the ISSUE-0203 look-through roll-up.

    Each vintage runs the canonical stock-evidence build at that ``known_at``, so it holds only facts and
    prices (by their ``available_at``) known then. A metric the build cannot derive is written as NaN with
    its ``<metric>_as_of`` date: an explicit "unavailable" that the roll-up never zero-fills and that
    invalidates an older finite vintage. Each metric's ``_as_of`` is its effective date (for P/E also the
    price date). An instrument whose input digest equals the one stored with its vintages
    (``constituent_metrics.inputs.json``) keeps them: the stored rows are what a recompute would write.

    Returns None, or the reason nothing was rewritten: an unreadable input store leaves the metric store as is.
    """

    # imported here: stock_universe and stock_evidence import this module
    from etf_cockpit.analysis import stock_metrics as sm
    from etf_cockpit.analysis.stock_evidence import build_stock_evidence
    from etf_cockpit.analysis.stock_universe import _price_frame, market_inputs, with_as_traded_factors

    cfg = dict(config) if config is not None else load_stock_config(root)
    chain = list((cfg.get("sources", {}) or {}).get("chain", ["sec_edgar", "esef", "yfinance"]))
    base = Path(root or ROOT)
    price_path = base / "data" / "validated" / "prices" / "prices_daily.parquet"
    metrics_path = base / "data" / "clean" / CONSTITUENT_METRICS_PATH.name
    # The readers below treat an unreadable store as empty; here that would erase stored vintages, so check first.
    for path in (*store_paths(root).values(), base / "data" / "clean" / "fx.parquet", price_path, metrics_path):
        if path.is_file():
            try:
                pq.read_metadata(path)
            except Exception as exc:
                return f"{path.name} is unreadable ({type(exc).__name__})"
    frame, snapshots, fx = read_periods(root), read_snapshots(root), read_fx(root)
    wanted = sorted({str(item) for item in instrument_ids})
    read_prices = bool(wanted) and price_store_exists(price_path)  # no target reads no prices
    frame_rows, snapshot_rows = group_rows(frame), group_rows(snapshots)
    # Input digest per instrument (W1): a vintage reads its instrument's statement rows, the snapshots, price bars and
    # FX rows known by its known_at, the as-traded split factor of its bars (from the whole price history), the config
    # and the code. An instrument whose digest equals the stored one keeps its stored vintages; any doubt recomputes.
    minor = (cfg.get("reporting", {}) or {}).get("minor_currency_units", {}) or {}
    context = hashlib.sha256(json.dumps(
        ["constituent_metrics.v1", cfg, code_digest(Path(__file__).resolve().parents[1], __name__), pd.__version__, np.__version__,
         [[str(name), str(dtype)] for table in (frame, snapshots, fx) for name, dtype in table.dtypes.items()]],
        sort_keys=True, default=str).encode("utf-8")).digest()
    stored = load_constituent_metric_digests(metrics_path)
    period_hashes, snapshot_hashes = _row_hashes(frame), _row_hashes(snapshots)
    snapshot_known = pd.Series([as_utc(value) for value in snapshots["known_at"]], index=snapshots.index, dtype=object)
    fx_rows = _fx_rows_by_pair(fx)
    digests: dict[str, str] = {}
    rows: list[dict[str, Any]] = []
    for start in range(0, len(wanted), _METRIC_PRICE_BATCH):
        batch = wanted[start:start + _METRIC_PRICE_BATCH]
        prices = pd.DataFrame()
        if read_prices:
            try:  # only these instruments, each with its whole history (as-traded factors, month-end series, trailing dividends)
                prices = with_as_traded_factors(load_prices(price_path, etf_ids=batch))
            except Exception as exc:
                return f"{price_path.name} is unreadable ({type(exc).__name__})"
        by_instrument = prices.groupby(prices["etf_id"].astype(str).to_numpy(), sort=False).indices if "etf_id" in prices else {}
        price_hashes = _row_hashes(prices)
        price_columns = json.dumps([str(name) for name in prices.columns]).encode("utf-8")
        for instrument in batch:
            mine = frame_rows(instrument)
            own_snapshots = snapshot_rows(instrument)
            found = by_instrument.get(instrument)
            history = prices.iloc[0:0] if found is None else _price_frame(prices.iloc[found], instrument)
            # a price bar is usable once its availability stamp is reached; no stamp means unusable
            available = pd.to_datetime(history["available_at"], errors="coerce", utc=True) if "available_at" in history else None
            # The statement rows (with the config and the code in ``context``) decide the periods, so also the newest
            # known_at that any vintage reads: with an unchanged head the stored cutoff holds and periods_for can wait.
            head = hashlib.sha256(context + instrument.encode("utf-8") + period_hashes.loc[mine.index].to_numpy().tobytes()).hexdigest()

            def entry(cutoff: datetime | None) -> str:
                """``head cutoff digest``: the digest covers what the vintages up to ``cutoff`` read besides the statements."""

                digest = hashlib.sha256(head.encode("ascii"))
                if cutoff is not None:  # without a period there is no vintage: nothing else is read
                    seen = own_snapshots.loc[[known is not None and known <= cutoff for known in snapshot_known.loc[own_snapshots.index]]]
                    bars = history[available <= cutoff] if available is not None else history.iloc[0:0]
                    digest.update(price_columns + snapshot_hashes.loc[seen.index].to_numpy().tobytes() + price_hashes.loc[bars.index].to_numpy().tobytes())
                    # every pair market_inputs can ask fx_rate for (quote, cap and reporting currencies), with their EUR legs
                    currencies = {str(value).strip() for value in (*mine["currency"], *bars.get("currency", ()), *seen["quote_currency"])}
                    currencies |= {str(value or "").strip() for value in mine["currency"]}  # Period.currency
                    majors = currencies | {sm.minor_unit(currency, minor)[0] for currency in currencies}
                    pairs = {left + right for left in majors for right in majors}
                    pairs |= {"EUR" + leg for pair in pairs if len(pair) == 6 for leg in (pair[:3], pair[3:])}
                    for pair in sorted(pairs & fx_rows.keys()):
                        known_at, hashes = fx_rows[pair]
                        digest.update(pair.encode("utf-8") + hashes[:bisect.bisect_right(known_at, cutoff)].tobytes())
                return f"{head} {'-' if cutoff is None else cutoff.isoformat()} {digest.hexdigest()}"

            before = stored.get(instrument, "").split(" ")
            if len(before) == 3 and before[0] == head:
                digests[instrument] = entry(None if before[1] == "-" else datetime.fromisoformat(before[1]))
                if digests[instrument] == stored[instrument]:
                    continue
            periods = periods_for(instrument, mine, chain)
            digests[instrument] = entry(max((period.known_at for period in periods), default=None))
            if digests[instrument] == stored.get(instrument):
                continue
            for known in sorted({period.known_at for period in periods}):
                visible = sm.known_periods(periods, known)
                if not visible:
                    continue
                bars = history[available <= known] if available is not None else history.iloc[0:0]
                market = market_inputs(bars, latest_snapshot(instrument, own_snapshots, known), visible[-1].currency, known, fx, cfg)
                evidence = build_stock_evidence(instrument, periods, known, market, None, cfg)
                as_of_date = visible[-1].period_end.isoformat()
                row: dict[str, Any] = {
                    "instrument_id": instrument,
                    "as_of_date": as_of_date,
                    "known_at": known.isoformat(),
                    "source_id": "stock_evidence:" + "+".join(evidence.sources or ("unattributed",)),
                }
                for column, key in CONSTITUENT_METRIC_KEYS.items():
                    metric = evidence.metrics.get(key)
                    if metric is not None and metric.available and metric.value is not None and math.isfinite(metric.value):
                        row[column] = float(metric.value)
                        effective = str(metric.as_of or as_of_date)
                        if column == "pe_ratio" and market.price_date:
                            effective = max(effective, market.price_date.isoformat())  # the price is part of the P/E
                    else:
                        row[column] = math.nan
                        effective = as_of_date
                    row[f"{column}_as_of"] = effective
                rows.append(row)
    changed = [instrument for instrument in wanted if stored.get(instrument) != digests[instrument]]
    if changed:  # nothing changed: the stored file and its digests stay as they are
        write_constituent_metrics(rows, changed, metrics_path, digests={instrument: digests[instrument] for instrument in changed})
    return None


def _needed_fx(snapshot: Mapping[str, Any], fx_fetch: Callable[..., list[tuple[str, float]]], stamp: datetime, config: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Daily FX closes: quote -> statement currency (same-date comparison) and quote -> EUR (size bands)."""

    minor = (config.get("reporting", {}) or {}).get("minor_currency_units", {}) or {}
    quote = str(snapshot.get("quote_currency") or "")
    financial = str(snapshot.get("financial_currency") or "")
    if not quote:
        return []
    quote_major = str(minor.get(quote, [quote])[0])
    financial_major = str(minor.get(financial, [financial])[0]) if financial else ""
    rows: list[dict[str, Any]] = []
    for target in dict.fromkeys(item for item in (financial_major, "EUR") if item and item != quote_major):
        try:
            series = fx_fetch(quote_major, target)
        except Exception:
            continue
        rows.extend({"pair": f"{quote_major}{target}", "date": day, "rate": rate, "known_at": stamp.isoformat()} for day, rate in series if day)
    return rows


def targets_from_universe(
    records: Iterable[Mapping[str, Any]], *, excluded_sectors: Sequence[str], fundamentals_symbols: Mapping[str, str] | None = None
) -> list[StockTarget]:
    """Stock targets from universe records (dict-like). No ids are listed in code: type and sector decide.

    ``fundamentals_symbols`` (config sources.fundamentals_symbols) maps an instrument id to the Yahoo symbol its
    statements are read from; prices keep the universe symbol."""

    blocked = {item.casefold() for item in excluded_sectors}
    targets = []
    for record in records:
        kind = str(record.get("instrument_type") or record.get("asset_type") or "").casefold()
        if kind != "stock" or not bool(record.get("enabled", True)):
            continue
        if str(record.get("lifecycle") or ""):  # delisted or merged: stored history is kept, nothing new is fetched
            continue
        if str(record.get("sector") or "").casefold() in blocked:
            continue
        symbol = str((fundamentals_symbols or {}).get(str(record["id"])) or record.get("provider_symbol") or record.get("ticker") or "").strip()
        if not symbol:
            continue
        targets.append(
            StockTarget(
                str(record["id"]),
                str(record.get("name") or record["id"]),
                symbol,
                (str(record["cik"]).zfill(10) if record.get("cik") else None),
                str(record.get("region") or ""),
                str(record.get("sector") or ""),
                str(record.get("currency") or ""),
            )
        )
    return targets
