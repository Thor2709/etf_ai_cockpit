"""Data ingestion and refresh orchestration with validated commits (application; ADR-0002)."""

from __future__ import annotations

import dataclasses
import hashlib
import re
import threading
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import numpy as np
import pandas as pd
import yaml

from etf_cockpit.core.atomic_io import atomic_write_bytes
from etf_cockpit.core.config import AppConfig
from etf_cockpit.core.paths import CLEAN_DIR, FORECASTS_DIR, ROOT
from etf_cockpit.core.session_log import redact_text
from etf_cockpit.core.timing import record_cache_event
from etf_cockpit.core.types import DataQualityReport
from etf_cockpit.core.values import years_before
from etf_cockpit.core.workflow import (
    PublicationScopeFactory,
    WorkflowTransitionError,
    publication_scope,
)
from etf_cockpit.core.versioning import current_settings_revision
from etf_cockpit.data.duckdb_store import (
    PRICE_PARQUET,
    initialise_store,
    load_holdings,
    load_prices,
    migrate_price_store,
    price_manifest_path,  # noqa: F401 - the store API for presentation (app.state), which must not import data
    price_store_digest,
    price_store_index,
)
from etf_cockpit.data.fx_data import (
    commit_fx_import,
    fx_data_inventory,
    load_fx_rates,
    major_currency,
    merge_fx_rows,
    prefer_ecb_rates,
    validate_fx_rates,
)
from etf_cockpit.data.import_pipeline import (
    _parquet_bytes,
    _parquet_validator,
    commit_price_import,
    rollback_latest_price_import as rollback_price_store,
)
from etf_cockpit.data.manual_notes import (
    commit_manual_news_import,
    load_manual_news,
    validate_manual_news,
)
from etf_cockpit.data.providers import (
    GenericHTTPProvider,
    ManualLocalFileProvider,
    ProviderResult,
)
from etf_cockpit.data.reference_data import (
    commit_reference_import,
    normalise_reference_dataset_type,
    reference_data_inventory,
    validate_reference_dataset,
)
from etf_cockpit.data.sample_data import ensure_sample_files
from etf_cockpit.data.trade_candidate_analysis import (
    analyse_candidate_prices,
    fetch_candidate_prices,
    load_stored_candidate_prices,
    refresh_candidate_analysis,
    write_candidate_price_snapshot,
)
from etf_cockpit.data.price_quarantine import (
    quarantine_invalid_adjusted_close as _quarantine_invalid_adjusted_close,
    quarantine_invalid_ohlc as _quarantine_invalid_ohlc,
)
from etf_cockpit.data.validation import (
    _business_days_between,
    validate_holdings,
    validate_prices,
)
from etf_cockpit.data.provenance import metadata_from_frame
from etf_cockpit.data.yfinance_provider import YFinanceProvider, _single_or_mixed
from etf_cockpit.features.feature_pipeline import eur_basis_prices
from etf_cockpit.portfolio.risk import target_policy_issues
from etf_cockpit.application.derived_cache import (
    _cache_matches_universe,
    _calculation_window,
    _current_universe_revision,
    _forecast_request_identity,
    _price_snapshot_binding,
    _read_bound_cache_payload,
)
from etf_cockpit.application.reference_context import (
    _benchmark_reference_snapshot_inputs,
    _reference_context_from_inputs,
)
from etf_cockpit.application.forecast_service import (
    _config_with_optional_models_disabled,
    _forecast_frame_status_summary,
    _forecast_status_summary,
    ForecastService,
)


ADJ_CLOSE_RTOL = 1e-6
STALE_BLOCK_BUSINESS_DAYS = validate_prices.__kwdefaults__["block_stale_business_days"]  # the refresh gate's threshold
INCREMENTAL_OVERLAP_DAYS = 14
FX_OVERLAP_DAYS = 14
MAX_HISTORY_YEARS = 99  # ``years=None``: the span of yfinance's own ``period="max"``
# Thin tier (change 7 of 2026-12-08): median traded value of the last 60 stored sessions, at least 20 valued.
THIN_SESSIONS, THIN_MIN_SESSIONS, THIN_WINDOW_DAYS = 60, 20, 100
THIN_BATCH_IDS = 2_000  # ids per price read: the peak memory does not grow with the universe
# One history call per 4 sessions keeps the newest bar at most 3 business days old at the scored session (the
# stale_data_warning limit).
THIN_CYCLE_SESSIONS = 4
_BUSINESS_EPOCH = date(2000, 1, 3)  # a Monday: business-day ordinals count from it


def _normalised_price_dates(frame: pd.DataFrame) -> pd.Series:
    if "date" not in frame.columns:
        return pd.Series(pd.NaT, index=frame.index, dtype=object)
    parsed = pd.to_datetime(frame["date"], errors="coerce")
    # As ``parsed.dt.date``, with one date object per distinct session instead of one per row (memory).
    codes, sessions = pd.factorize(parsed, use_na_sentinel=False)
    days = pd.Series(sessions).dt.date.to_numpy()
    return pd.Series(days[codes], index=frame.index, name=parsed.name, dtype=object)


def _incremental_full_reasons(stored: pd.DataFrame, window: pd.DataFrame, mixed_ids: set[str]) -> dict[str, str | None]:
    """Per window instrument (sorted): why it needs a full refetch, or None (its window rows upsert). Both frames have
    normalised dates; ``stored`` holds the stored rows of the window sessions. In this order: more than one currency
    label in its stored history (``mixed_ids``, from the index) or in these stored rows, or another label on a shared
    session -> "currency mismatch"; no shared session -> "no overlap"; an adjusted close on a shared session that is
    missing or differs by more than ADJ_CLOSE_RTOL -> "adjusted mismatch". One join for all instruments."""

    def labels(series: pd.Series) -> pd.Series:
        return series.astype(str).str.strip()

    with_currency = "currency" in stored.columns and "currency" in window.columns
    columns = ["etf_id", "date"] + [c for c in ("currency", "adjusted_close") if c in stored.columns and c in window.columns]
    currency, overlap, adjusted_bad = set(), set(), set()
    if with_currency:
        stored_labels = labels(stored["currency"].dropna())
        counts = stored_labels.groupby(stored.loc[stored_labels.index, "etf_id"].astype(str)).nunique()
        currency.update(counts.index[counts > 1])
    if "date" in stored.columns and "date" in window.columns:
        shared = window[columns].assign(etf_id=window["etf_id"].astype(str)).merge(
            stored[columns].assign(etf_id=stored["etf_id"].astype(str)), on=["etf_id", "date"], how="inner",
            suffixes=("_fetched", "_stored"))
        dated = shared["date"].notna()
        overlap.update(shared.loc[dated, "etf_id"])
        if with_currency:
            both = dated & shared["currency_fetched"].notna() & shared["currency_stored"].notna()
            differs = both & labels(shared["currency_fetched"]).ne(labels(shared["currency_stored"]))
            currency.update(shared.loc[differs, "etf_id"])
        if "adjusted_close" in columns:
            ratio = (pd.to_numeric(shared["adjusted_close_fetched"], errors="coerce")
                     / pd.to_numeric(shared["adjusted_close_stored"], errors="coerce"))
            adjusted_bad.update(shared.loc[~((ratio - 1).abs() <= ADJ_CLOSE_RTOL), "etf_id"])
    reasons: dict[str, str | None] = {}
    for instrument_id in sorted(set(window["etf_id"].astype(str))):
        if instrument_id in currency or (instrument_id in mixed_ids and "currency" in window.columns):
            reasons[instrument_id] = "currency mismatch"
        elif instrument_id not in overlap:
            reasons[instrument_id] = "no overlap"
        elif "adjusted_close" not in columns or instrument_id in adjusted_bad:
            reasons[instrument_id] = "adjusted mismatch"
        else:
            reasons[instrument_id] = None
    return reasons


def _history_start(end_date: date, years: int | None, index: pd.DataFrame) -> date:
    """Fetch start: ``years`` back (``None`` = max), never after the oldest stored bar, so no refresh cuts history."""

    start = years_before(end_date, MAX_HISTORY_YEARS if years is None else years)
    oldest = index["first"].min() if not index.empty else pd.NaT
    return start if pd.isna(oldest) else min(start, oldest.date())


def _index_sessions(index: pd.DataFrame, column: str) -> pd.Series:
    """Per stored instrument of the store index: its oldest ``first`` or its newest ``last_as_of`` session, as dates."""

    if index.empty:
        return pd.Series(dtype=object)
    grouped = index.groupby("etf_id")[column]
    sessions = (grouped.min() if column == "first" else grouped.max()).dropna()
    return pd.Series(pd.to_datetime(sessions).dt.date.to_numpy(), index=sessions.index, dtype=object)


def _mixed_currency_ids(index: pd.DataFrame) -> set[str]:
    """Stored instruments whose history carries more than one currency label."""

    labels = index.dropna(subset=["currency"])
    counts = labels.assign(label=labels["currency"].astype(str).str.strip()).groupby("etf_id")["label"].nunique()
    return set(counts.index[counts > 1])


def _thin_slot(instrument_id: str) -> int:
    """The slot of a thin instrument's history call in the cycle of business days: a stable hash of its id."""

    return int.from_bytes(hashlib.sha256(instrument_id.encode("utf-8")).digest()[:8], "big") % THIN_CYCLE_SESSIONS


def _thin_due(instrument_id: str, newest: date, end_date: date, sizing_days: int) -> bool:
    """A thin instrument gets its history call when its slot session (business-day ordinal modulo 4) is the newest
    session the call can return (the business day before ``end_date``; yfinance drops bars on or after ``end``) or the
    one before it, and is not stored yet; or when its newest stored bar is 4 or more sessions behind the newest
    session; or when the next night's paper decision (date ``end_date`` + 1 day) would find that bar more than
    ``sizing_days`` calendar days old (the sizing-price rule of the paper bot execution). So a failed call is sent
    again on the next run, and a missed run or an exchange holiday heals. A weekend run fetches the Friday slot, as
    the benchmark gets its Friday bar then."""

    last = np.busday_offset(end_date, -1, roll="forward")
    lag = int(np.busday_count(newest, last))
    behind = (int(np.busday_count(_BUSINESS_EPOCH, last)) - _thin_slot(instrument_id)) % THIN_CYCLE_SESSIONS
    on_slot = behind <= 1 and np.datetime64(newest) < np.busday_offset(last, -behind)
    return on_slot or lag >= THIN_CYCLE_SESSIONS or (end_date + timedelta(days=1) - newest).days > sizing_days


def _thin_ids(store: Path, ids: Sequence[str], configured_currency: dict[str, str | None], end_date: date,
              threshold: float) -> set[str]:
    """Ids whose median daily traded value (close x volume in EUR at the same-session rate: the canonical FX path of
    the liquidity gate) over their last 60 stored sessions is below ``threshold``. Unknown is never thin: fewer than
    20 valued sessions, no session with volume, or no EUR rate."""

    if not ids:
        return set()
    fx, known_by, thin = _read_clean_fx_store(), datetime.now(timezone.utc), set()
    for first in range(0, len(ids), THIN_BATCH_IDS):
        window = load_prices(store, columns=["etf_id", "date", "close", "adjusted_close", "volume", "currency"],
                             etf_ids=ids[first:first + THIN_BATCH_IDS], start=end_date - timedelta(days=THIN_WINDOW_DAYS),
                             end=end_date)
        if window.empty:
            continue
        window = window.sort_values(["etf_id", "date"], kind="stable").groupby("etf_id", sort=False).tail(THIN_SESSIONS)
        eur = eur_basis_prices(window, fx, configured_currency=configured_currency, known_by=known_by).frame
        value = (pd.to_numeric(eur["close"], errors="coerce") * pd.to_numeric(eur["volume"], errors="coerce")).dropna()
        stats = value.groupby(eur.loc[value.index, "etf_id"].astype(str)).agg(["count", "max", "median"])
        thin |= set(stats.index[stats["count"].ge(THIN_MIN_SESSIONS) & stats["max"].gt(0) & stats["median"].lt(threshold)])
    return thin


def _thin_tier(store: Path, index: pd.DataFrame, config: AppConfig, end_date: date) -> tuple[set[str], set[str]]:
    """The thin instruments of the store ``index``, and those of them not due on ``end_date`` (``_thin_due``).

    Never thin: the curated universe (``configs/universe.yaml``), the readiness calendar instrument, what a paper bot
    holds or targets and what a paper account holds, a history with two currency labels (a full refetch), and every
    instrument ``_thin_ids`` cannot value."""

    from etf_cockpit.portfolio import paper_bots_execution, paper_trading
    from etf_cockpit.portfolio.paper_bots_readiness import CALENDAR_INSTRUMENT_ID

    universe = ROOT / "configs" / "universe.yaml"
    rows = ((yaml.safe_load(universe.read_text(encoding="utf-8")) or {}).get("etfs") or []) if universe.is_file() else []
    excluded = {str(row.get("id")) for row in rows if isinstance(row, dict)} | {CALENDAR_INSTRUMENT_ID}
    excluded |= _mixed_currency_ids(index) | set(paper_bots_execution.pending_fill_instruments(ROOT, datetime.now(timezone.utc)))
    for ledger in (ROOT / "data" / "operations" / "paper" / "accounts").glob("*/ledger.jsonl"):
        positions = paper_trading.PaperLedger(ROOT, account_id=ledger.parent.name).snapshot().positions
        excluded.update(item.instrument_id for item in positions if item.quantity > 0)
    configured = {item.id: item.currency for item in config.universe.etfs}
    thin = _thin_ids(store, sorted(set(index["etf_id"]) - excluded), configured, end_date, float(config.data.thin_threshold_eur))
    newest = _index_sessions(index, "last_as_of")
    execution_config = paper_bots_execution._config_file(ROOT, "paper_bots_execution_v1.yaml", paper_bots_execution.EXECUTION_CONFIG_PATH)
    sizing_days = int(paper_bots_execution.load_execution_config(execution_config)[1]["sizing_price_max_age_days"])
    return thin, {key for key in thin if not _thin_due(key, newest[key], end_date, sizing_days)}


def _stored_rows(store: Path, etf_ids: Sequence[str], start: date) -> pd.DataFrame:
    """The stored rows of ``etf_ids`` from ``start`` on (a filtered read), with normalised dates."""

    stored = load_prices(store, etf_ids=etf_ids, start=start)
    return stored.assign(date=_normalised_price_dates(stored)) if "date" in stored.columns else stored


def _price_keys(frame: pd.DataFrame) -> pd.MultiIndex:
    return pd.MultiIndex.from_arrays([frame["etf_id"].astype(str), pd.to_datetime(frame["date"]).dt.normalize()])


def _checked_rows(store: Path, delta: pd.DataFrame, replace_ids: set[str], stored_ids: set[str]) -> pd.DataFrame:
    """The rows the refresh gate validates: the delta plus, for each instrument it upserts into a stored series, the
    stored rows it keeps from the delta's first session on (the new store there). Older stored rows were validated
    when they were committed."""

    if delta.empty or "etf_id" not in delta.columns:
        return delta
    upserted = delta.loc[~delta["etf_id"].astype(str).isin(replace_ids)]
    ids = sorted(set(upserted["etf_id"].astype(str)) & stored_ids)
    sessions = _normalised_price_dates(upserted.loc[upserted["etf_id"].astype(str).isin(ids)]).dropna()
    if sessions.empty:
        return delta
    stored = _stored_rows(store, ids, min(sessions))
    if stored.empty:
        return delta
    return pd.concat([stored.loc[~_price_keys(stored).isin(_price_keys(delta))], delta], ignore_index=True)


def _short_refetch_ids(stored_first: pd.Series, fetched: pd.DataFrame) -> set[str]:
    """Ids whose fetched series starts after their oldest stored session (``stored_first``, per id): such a refetch
    would erase history (D1)."""

    if stored_first.empty or not {"etf_id", "date"}.issubset(fetched.columns):
        return set()
    oldest = _normalised_price_dates(fetched).groupby(fetched["etf_id"].astype(str)).min().dropna()
    common = stored_first.index.intersection(oldest.index)
    return {str(instrument_id) for instrument_id in common if oldest[instrument_id] > stored_first[instrument_id]}


def _keep_stored_coverage(result: ProviderResult, stored_first: pd.Series) -> tuple[ProviderResult, list[str]]:
    """A non-incremental refresh keeps the stored series of each id whose fetch is shorter (same rule as the full
    refetch): its fetched rows leave the commit, so its stored rows stay."""

    if result.data is None:
        return result, []
    short = sorted(_short_refetch_ids(stored_first, result.data))
    if not short:
        return result, []
    return dataclasses.replace(result, data=result.data.loc[~result.data["etf_id"].astype(str).isin(short)]), short


def _latest_sessions(frame: pd.DataFrame, as_of: date) -> pd.Series:
    sessions = _normalised_price_dates(frame).dropna()
    sessions = sessions[sessions <= as_of]
    return sessions.groupby(frame.loc[sessions.index, "etf_id"].astype(str)).max()


def _ids_without_new_bar(
    data: pd.DataFrame, stored_latest: pd.Series, replace_ids: set[str], *, as_of: date,
) -> set[str]:
    """Stored instruments whose latest session up to ``as_of`` after the commit is not newer than the stored one
    (``stored_latest``, per id). The delta ``data`` upserts its rows, or replaces the series of ``replace_ids``."""

    fresh = _latest_sessions(data, as_of) if {"etf_id", "date"}.issubset(data.columns) else pd.Series(dtype=object)
    return {
        str(instrument_id) for instrument_id, stored in stored_latest.items()
        if ((instrument_id in fresh.index and fresh[instrument_id] <= stored) if instrument_id in replace_ids
            else not (instrument_id in fresh.index and fresh[instrument_id] > stored))
    }


def _price_store_digest() -> str:
    return price_store_digest(PRICE_PARQUET) or ""


def _price_starts(index: pd.DataFrame, delta: pd.DataFrame, replace_ids: set[str]) -> pd.DataFrame:
    """The oldest session per currency label of the committed store (``date``, ``currency``): the stored instruments
    the commit keeps, plus the delta."""

    kept = index.loc[~index["etf_id"].isin(replace_ids), ["first", "currency"]].rename(columns={"first": "date"})
    fresh = delta[["date", "currency"]] if {"date", "currency"}.issubset(delta.columns) else None
    return pd.concat([kept, fresh], ignore_index=True) if fresh is not None and not fresh.empty else kept


def _stage_prices(path: Path, data: pd.DataFrame, *, fetched_at: str, missing_ids: Sequence[str], start_date: date,
                  incremental: bool, replace_ids: set[str], store_digest: str) -> None:
    """The blocked batch: the delta the refresh would commit, with the instruments it replaces, bound to the store
    digest of the index it was validated with."""

    frame = data.copy()
    frame.attrs["staging"] = {
        "fetched_at": fetched_at, "missing_ids": list(missing_ids), "store_sha256": store_digest,
        "start_date": start_date.isoformat(), "incremental": incremental, "replace_ids": sorted(replace_ids),
    }
    atomic_write_bytes(path, _parquet_bytes(frame), _parquet_validator(len(frame)))
    for other in path.parent.glob("prices_*.parquet"):
        if other != path:
            other.unlink(missing_ok=True)  # only the latest session's batch is ever reused


def _read_staged_prices(path: Path, *, start_date: date, incremental: bool) -> pd.DataFrame | None:
    """A staged batch is reused for the same span and a mode it covers; a full refetch never takes a window batch."""
    try:
        staged = pd.read_parquet(path) if path.is_file() else None
    except Exception:
        return None  # an unreadable batch cannot be validated: fetch as usual
    info = staged.attrs.get("staging", {}) if staged is not None else {}
    if staged is None or staged.empty or info.get("start_date") != start_date.isoformat():
        return None
    if info.get("store_sha256") != _price_store_digest():
        return None  # built on another store: fetch now rather than under the lock
    return staged if info.get("incremental") in (incremental, False) else None


def _staged_price_result(
    staged: pd.DataFrame, expected_ids: tuple[str, ...] | None, stored_ids: set[str],
) -> tuple[ProviderResult, str, set[str]] | None:
    info = staged.attrs["staging"]
    missing, replace_ids = tuple(info["missing_ids"]), set(info.get("replace_ids", ()))
    data = staged
    if expected_ids is not None:
        # An instrument no longer configured keeps its stored rows, as a fetch that skips it would.
        configured = set(expected_ids)
        data = staged.loc[staged["etf_id"].astype(str).isin(configured)].reset_index(drop=True)
        replace_ids &= configured
    data["date"] = _normalised_price_dates(data)
    data.attrs.clear()
    if data["date"].dropna().empty:
        return None
    if expected_ids is not None:
        missing = tuple(sorted(set(expected_ids) - set(data["etf_id"].astype(str)) - stored_ids))
    message = f"Staged Yahoo Finance prices fetched at {info['fetched_at']}."
    metadata = metadata_from_frame(
        data,
        source_name="yfinance",
        source_type="prices",
        as_of_date=max(data["date"].dropna()),
        currency=_single_or_mixed(data.get("currency")),
        provider_or_manual_source="Yahoo Finance via yfinance",
        notes=message,
    )
    if missing:
        result = PartialProviderResult("yfinance", "prices", "ok", message, data, metadata, missing_ids=missing)
    else:
        result = ProviderResult("yfinance", "prices", "ok", message, data, metadata)
    return result, info["fetched_at"], replace_ids


def _fx_pair_series(frame: pd.DataFrame) -> pd.Series:
    if "pair" in frame.columns:
        return frame["pair"].fillna("").astype(str).str.strip().str.upper()
    if {"base_currency", "quote_currency"}.issubset(frame.columns):
        return (
            frame["base_currency"].fillna("").astype(str).str.strip().str.upper()
            + "/"
            + frame["quote_currency"].fillna("").astype(str).str.strip().str.upper()
        )
    return pd.Series("", index=frame.index, dtype=object)


def _fx_date_series(frame: pd.DataFrame) -> pd.Series:
    column = next((name for name in ("as_of_date", "date", "rate_date") if name in frame.columns), None)
    if column is None:
        return pd.Series(pd.NaT, index=frame.index, dtype=object)
    return pd.to_datetime(frame[column], errors="coerce").dt.date


def _read_clean_fx_store() -> pd.DataFrame:
    path = CLEAN_DIR / "fx.parquet"
    return pd.read_parquet(path) if path.is_file() else pd.DataFrame()


def _refresh_yfinance_fx(
    provider: YFinanceProvider,
    config: AppConfig,
    *,
    start_date: date,
    full_history: bool,
    prices: pd.DataFrame,
    end_date: date,
    publish_guard: PublicationScopeFactory | None,
) -> list[str]:
    """FX at least as deep as the prices (D3).

    A pair without rows, every pair on a max-history run, and a pair whose oldest row is later than the oldest price
    session in its currency (beyond the overlap) are fetched from that price start; other pairs from the overlap.
    """

    base_currency = str(config.targets.base_currency).strip().upper()
    currencies = sorted(
        {
            str(instrument.currency).strip().upper()
            for instrument in config.universe.etfs
            if str(instrument.currency or "").strip()
        }
        - {base_currency}
    )
    pairs = [f"{currency}/{base_currency}" for currency in currencies]
    if not pairs:
        return []

    try:
        stored = _read_clean_fx_store()
    except Exception:
        return ["FX not refreshed: " + ", ".join(pairs) + "."]
    stored_pairs = _fx_pair_series(stored)
    stored_dates = _fx_date_series(stored)
    price_starts: dict[str, date] = {}
    if {"date", "currency"}.issubset(prices.columns):
        dates = pd.to_datetime(prices["date"], errors="coerce").groupby(prices["currency"].astype(str)).min().dropna()
        for label, oldest in dates.items():
            if (currency := major_currency(label)) is not None:
                price_starts[currency] = min(price_starts.get(currency, oldest.date()), oldest.date())
    pair_windows: dict[date, list[str]] = {}
    for pair in pairs:
        matches = stored_pairs.eq(pair)
        if pair == "IDR/EUR" and "source" in stored:
            matches |= stored_pairs.eq("EUR/IDR") & stored["source"].eq("ecb")
        if pair == "TWD/EUR" and "source" in stored:
            matches |= stored_pairs.eq("USD/TWD") & stored["source"].eq("cbc")
        pair_dates = stored_dates.loc[matches].dropna()
        needed = price_starts.get(pair.split("/")[0])
        if full_history or pair_dates.empty:
            start = start_date
        elif needed is not None and min(pair_dates) > needed + timedelta(days=FX_OVERLAP_DAYS):
            start = needed
        else:
            start = max(pair_dates) - timedelta(days=FX_OVERLAP_DAYS)
        pair_windows.setdefault(start, []).append(pair)

    failed_pairs: set[str] = set()
    fetched_parts: list[pd.DataFrame] = []
    successful_template: ProviderResult | None = None
    for start, window_pairs in pair_windows.items():
        try:
            result = provider.fetch_fx(window_pairs, start, end_date)
        except WorkflowTransitionError:
            raise
        except Exception:
            failed_pairs.update(window_pairs)
            continue
        if result.data is None or result.data.empty:
            failed_pairs.update(window_pairs)
            continue

        result_pairs = _fx_pair_series(result.data)
        reported_failures = set(re.findall(r"\b([A-Z]{3}/[A-Z]{3}):", str(result.message).upper()))
        if not result.ok and not reported_failures:
            failed_pairs.update(window_pairs)
            continue
        for pair in window_pairs:
            pair_rows = result.data.loc[result_pairs.eq(pair)].copy()
            if pair in reported_failures or pair_rows.empty:
                failed_pairs.add(pair)
                continue
            try:
                validation = validate_fx_rates(
                    pair_rows,
                    source_name=result.metadata.source_name if result.metadata else result.provider_name,
                    provider_or_manual_source=result.provider_name,
                )
            except Exception:
                failed_pairs.add(pair)
                continue
            if not validation.ok:
                failed_pairs.add(pair)
                continue
            fetched_parts.append(pair_rows)
            if successful_template is None:
                successful_template = result

    if "IDR/EUR" in failed_pairs:
        from etf_cockpit.data.ecb_fx import fetch_ecb_fx

        start = next(day for day, window in pair_windows.items() if "IDR/EUR" in window)
        try:
            rows = fetch_ecb_fx(["IDR"], start=start)
            dates = _fx_date_series(rows)
            rupiah = rows.loc[_fx_pair_series(rows).eq("EUR/IDR") & dates.ge(start) & dates.lt(end_date)].copy()
            if not rupiah.empty and validate_fx_rates(rupiah, source_name="ecb", provider_or_manual_source="ecb").ok:
                fetched_parts.append(rupiah)
                successful_template = successful_template or ProviderResult("ecb", "fx", "ok", "ECB reference rates", rupiah)
                failed_pairs.remove("IDR/EUR")
        except WorkflowTransitionError:
            raise
        except (OSError, ValueError, KeyError):
            pass  # retain the original missing-pair result

    if "TWD/EUR" in failed_pairs:
        from etf_cockpit.data.ecb_fx import fetch_twd_eur_legs, retain_first_cbc_observation

        start = next(day for day, window in pair_windows.items() if "TWD/EUR" in window)
        try:
            legs = fetch_twd_eur_legs(start=start, end=end_date)
            if not legs.empty and validate_fx_rates(legs, source_name="cbc", provider_or_manual_source="cbc").ok:
                legs = retain_first_cbc_observation(stored, legs)
                fetched_parts.append(legs)
                successful_template = successful_template or ProviderResult("cbc", "fx", "ok", "CBC and ECB cross-rate legs", legs)
                failed_pairs.remove("TWD/EUR")
        except WorkflowTransitionError:
            raise
        except (OSError, ValueError, KeyError, TypeError):
            pass  # retain the original missing-pair result

    if fetched_parts and successful_template is not None:
        fetched = pd.concat(fetched_parts, ignore_index=True, sort=False)
        fetched_pairs = _fx_pair_series(fetched)
        refreshed_pairs = set(fetched_pairs)
        fetched_dates = _fx_date_series(fetched)
        parts: list[pd.DataFrame] = []
        if not stored.empty:
            for pair in sorted(set(stored_pairs)):
                old_rows = stored.loc[stored_pairs.eq(pair)].copy()
                if pair not in refreshed_pairs:
                    parts.append(old_rows)
                    continue
                replacement_dates = set(fetched_dates.loc[fetched_pairs.eq(pair)].dropna())
                keep_old = ~stored_dates.loc[old_rows.index].isin(replacement_dates)
                parts.append(old_rows.loc[keep_old])
        parts.append(fetched)
        merged = prefer_ecb_rates(pd.concat(parts, ignore_index=True, sort=False))
        fx_result = dataclasses.replace(
            successful_template,
            status="ok",
            message=f"Fetched and merged FX rates for {len(refreshed_pairs)} pairs.",
            data=merged,
        )
        try:
            with publication_scope(publish_guard):
                commit_fx_import(fx_result)
        except WorkflowTransitionError:
            raise
        except Exception:
            failed_pairs.update(pairs)

    messages: list[str] = []
    if failed_pairs:
        messages.append("FX not refreshed: " + ", ".join(sorted(failed_pairs)) + ".")
    return messages


def _merge_incremental_price_result(
    provider: YFinanceProvider,
    window_result: ProviderResult,
    *,
    store: Path,
    index: pd.DataFrame,
    expected_ids: tuple[str, ...] | None,
    start_date: date,
    end_date: date,
) -> tuple[ProviderResult, tuple[str, ...], pd.DataFrame | None, set[str]]:
    """The delta of an incremental refresh and the instruments it replaces: the window rows of each instrument whose
    stored rows on the same sessions agree (upserted), the full refetch of every other one (replaced). The stored rows
    come from the store ``index`` and one filtered read of the window; a stored row the delta does not hold stays."""

    stored_ids = set(index["etf_id"])
    if window_result.data is None or "etf_id" not in window_result.data.columns:
        carried = _carry_forward_failed_instruments(window_result, expected_ids=expected_ids, stored_ids=stored_ids)
        partial_missing = tuple(getattr(carried, "missing_ids", ()))
        if partial_missing and carried.data is not None:
            carried = dataclasses.replace(carried, status="ok")
        return carried, partial_missing, None, set()

    window_data = window_result.data.copy()
    window_data["date"] = _normalised_price_dates(window_data)
    window_ids = set(window_data["etf_id"].astype(str))
    not_returned_ids = tuple(sorted(set(expected_ids or ()) - window_ids))

    kept_non_window_ids = sorted(stored_ids - window_ids)
    if window_result.ok:
        base_message = str(window_result.message)
        partial_missing: tuple[str, ...] = ()
    else:
        wanted = set(expected_ids) if expected_ids is not None else set(_FAILED_SYMBOL.findall(str(window_result.message)))
        partial_missing = tuple(sorted(wanted - window_ids - stored_ids))
        base_message = (
            f"Downloaded fresh prices for {len(window_ids)} instruments. Not refreshed, stored history kept: "
            + (", ".join(kept_non_window_ids) if kept_non_window_ids else "none (no stored history)")
            + ". Provider detail: "
            + str(window_result.message).replace("Partial refresh rejected; no incomplete Yahoo Finance price set was committed. ", "")
        )

    # The checks compare the window with the stored rows on its sessions; a stored history with more than one
    # currency label (the index) also forces the full refetch.
    compared, sessions = sorted(window_ids & stored_ids), window_data["date"].dropna()
    stored = _stored_rows(store, compared, min(sessions)) if compared and not sessions.empty else pd.DataFrame()

    incremental_ids: list[str] = []
    full_ids: list[str] = []
    full_reason_counts = {"no overlap": 0, "adjusted mismatch": 0, "currency mismatch": 0}
    for instrument_id, full_reason in _incremental_full_reasons(stored, window_data, _mixed_currency_ids(index)).items():
        if full_reason is None:
            incremental_ids.append(instrument_id)
        else:
            full_ids.append(instrument_id)
            full_reason_counts[full_reason] += 1

    full_data = pd.DataFrame()
    full_quarantined = None
    failed_full_ids: set[str] = set()
    if full_ids:
        try:
            full_result = provider.fetch_prices(full_ids, start_date, end_date)
        except WorkflowTransitionError:
            raise
        except Exception:
            failed_full_ids.update(full_ids)
        else:
            full_result, full_quarantined = _quarantine_invalid_adjusted_close(full_result)
            if full_result.data is not None and "etf_id" in full_result.data.columns:
                full_data = full_result.data.copy()
                full_data["date"] = _normalised_price_dates(full_data)
                full_data = full_data[full_data["etf_id"].astype(str).isin(full_ids)]
            else:
                full_data = pd.DataFrame(columns=window_data.columns)
            if not full_result.ok:
                failed_full_ids = set(_FAILED_SYMBOL.findall(str(full_result.message))) & set(full_ids)
                if not failed_full_ids:
                    failed_full_ids = set(full_ids)
                full_data = full_data[~full_data["etf_id"].astype(str).isin(failed_full_ids)]

    short_ids = _short_refetch_ids(_index_sessions(index, "first"), full_data)
    if short_ids:
        failed_full_ids.update(short_ids)
        if not full_data.empty and "etf_id" in full_data.columns:
            full_data = full_data[~full_data["etf_id"].astype(str).isin(short_ids)]

    if "etf_id" in full_data.columns:
        succeeded_full_ids = set(full_data["etf_id"].astype(str))
        failed_full_ids.update(set(full_ids) - succeeded_full_ids)
    else:
        succeeded_full_ids = set()
        failed_full_ids.update(full_ids)

    parts: list[pd.DataFrame] = []
    if incremental_ids:
        inc_window = window_data.loc[window_data["etf_id"].astype(str).isin(set(incremental_ids))]
        if not inc_window.empty:
            parts.append(inc_window)
    if not full_data.empty:
        parts.append(full_data)
    del window_data, full_data, stored
    merged = pd.concat(parts, ignore_index=True) if parts else window_result.data.iloc[0:0].copy()
    if "date" in merged.columns:
        merged["date"] = _normalised_price_dates(merged)

    summary = (
        f"Incremental refresh: {len(incremental_ids)} incremental instruments, "
        f"{len(full_ids)} full refetches, {len(not_returned_ids)} not returned. "
        f"Full refetch reasons: {full_reason_counts['no overlap']} no overlap, "
        f"{full_reason_counts['adjusted mismatch']} adjusted mismatch, "
        f"{full_reason_counts['currency mismatch']} currency mismatch."
    )
    if failed_full_ids:
        summary += " Full refetch unavailable for: " + ", ".join(sorted(failed_full_ids)) + "."
    missing_after_full = tuple(sorted(set(partial_missing) | (failed_full_ids - stored_ids)))
    metadata = window_result.metadata
    message = f"{base_message} {summary}"
    if missing_after_full:
        result = PartialProviderResult(
            window_result.provider_name,
            window_result.dataset_type,
            "ok",
            message,
            merged,
            metadata,
            missing_ids=missing_after_full,
        )
    else:
        result = dataclasses.replace(window_result, status="ok", message=message, data=merged, metadata=metadata)
    return result, missing_after_full, full_quarantined, succeeded_full_ids


class DataService:
    def __init__(self, config: AppConfig):
        self.config = config
        self.last_operation_succeeded = True
        self.last_operation_status = "available"
        self.last_operation_reason = ""

    def update_prices(
        self,
        force_sample: bool = False,
        *,
        publish_guard: PublicationScopeFactory | None = None,
    ) -> None:
        ensure_sample_files(
            self.config, force=force_sample, allow_synthetic=self.config.data.allow_synthetic_sample_data,
            publish_guard=publish_guard,
        )
        initialise_store(self.config, force_sample=force_sample, publish_guard=publish_guard)
        # T-J11b (X-18): only emptiness is read; the last month answers it unless it holds no visible row.
        prices = load_prices(config=self.config, columns=["etf_id"], start=date.today() - timedelta(days=31))
        if prices.empty:
            prices = load_prices(config=self.config, columns=["etf_id"])
        self.last_operation_succeeded = not prices.empty
        self.last_operation_status = "available" if self.last_operation_succeeded else "unavailable"
        self.last_operation_reason = str(prices.attrs.get("reason", "")) if prices.empty else ""

    def load_prices(self, etf_ids: list[str] | None = None, start: date | None = None, end: date | None = None) -> pd.DataFrame:
        return load_prices(config=self.config, etf_ids=etf_ids or None, start=start, end=end)

    def validate_prices(
        self,
        prices: pd.DataFrame | None = None,
        as_of_date: date | None = None,
        holdings: pd.DataFrame | None = None,
    ) -> DataQualityReport:
        report = validate_prices(prices if prices is not None else self.load_prices(), as_of_date=as_of_date, config=self.config)
        holdings_report = (
            validate_holdings(self.config, holdings, as_of_date=report.as_of_date, fx_rates=load_fx_rates())
            if holdings is not None
            else None
        )
        policy_issues = target_policy_issues(self.config)
        extra_issues = [*(holdings_report.issues if holdings_report else []), *policy_issues]
        extra_metadata = holdings_report.dataset_metadata if holdings_report else []
        if not extra_issues and not extra_metadata:
            return report
        return DataQualityReport(
            as_of_date=report.as_of_date,
            issues=[*report.issues, *extra_issues],
            dataset_metadata=[*report.dataset_metadata, *extra_metadata],
        )

    def dry_run_update(self) -> str:
        prices = self.load_prices()
        if prices.empty and prices.attrs.get("status") == "unavailable":
            return f"unavailable: {prices.attrs['reason']}"
        report = self.validate_prices(holdings=load_holdings(config=self.config))
        manual_notes = load_manual_news()
        meta_lines = [
            f"{meta.source_type}: {meta.staleness_status}, as_of={meta.as_of_date}, checksum={meta.checksum[:12]}"
            for meta in report.dataset_metadata
        ]
        if not manual_notes.empty:
            latest_note_date = pd.to_datetime(manual_notes["as_of_date"], errors="coerce").max()
            latest_note_label = latest_note_date.date().isoformat() if pd.notna(latest_note_date) else "unknown"
            manual_validation = validate_manual_news(manual_notes)
            checksum = manual_validation.metadata.checksum if manual_validation.metadata else "unknown"
            meta_lines.append(f"manual_news: dated_only, as_of={latest_note_label}, checksum={checksum[:12]}")
        for reference in reference_data_inventory():
            if not reference["present"]:
                continue
            meta_lines.append(
                (
                    f"{reference['dataset_type']}: {reference['staleness_status']}, "
                    f"as_of={reference['as_of_date']}, checksum={str(reference['checksum'])[:12]}"
                )
            )
        fx_inventory = fx_data_inventory()
        if fx_inventory["present"]:
            meta_lines.append(
                (
                    f"fx: {fx_inventory['staleness_status']}, as_of={fx_inventory['as_of_date']}, "
                    f"pairs={','.join(fx_inventory['pairs'])}, checksum={str(fx_inventory['checksum'])[:12]}"
                )
            )
        issue_lines = [f"{issue.severity.upper()} {issue.code}: {issue.message}" for issue in report.issues]
        return "\n".join(
            [
                "Dry run completed. Current local data was validated; no files were replaced.",
                f"Analysis hard block: {not report.analysis_allowed}",
                *(meta_lines or ["No dataset metadata available."]),
                *(issue_lines or ["No validation issues found."]),
            ]
        )

    def api_update_status(self, *, publish_guard: PublicationScopeFactory | None = None) -> str:
        section = self.config.data_providers.section("prices")
        if section.active_provider.lower() == "yfinance":
            return self.refresh_yfinance_data(publish_guard=publish_guard)
        result = GenericHTTPProvider(section).fetch_prices([], date.today(), date.today())
        self.last_operation_succeeded = result.ok
        return redact_text(str(result.message))

    def refresh_yfinance_data(
        self,
        *,
        years: int | None = 5,
        include_reference_data: bool = True,
        publish_guard: PublicationScopeFactory | None = None,
        incremental: bool = False,
        include_fundamentals: bool = True,
        include_fx: bool = False,
    ) -> str:
        """``years=None`` fetches the maximum history, and every FX pair from the same start.

        No whole store is held: the stored rows are read as the store index (streamed) and as filtered reads of the
        fetched window. The commit gets only the fetched rows (a delta): window rows upsert, a full refetch replaces
        its instrument, every other stored row stays as it is."""

        self.last_operation_succeeded = False
        end_date = date.today()
        store = PRICE_PARQUET
        migrate_price_store(CLEAN_DIR / "prices.parquet", store)  # once: the refresh reads the month store only
        digest = price_store_digest(store)
        index = price_store_index(store, as_of=end_date)
        start_date = _history_start(end_date, years, index)
        provider = YFinanceProvider.from_config(self.config)
        if hasattr(provider, "always_fetch") and not index.empty:
            # An instrument that traded in the last 10 days gets its history call even if Yahoo's quote does not know it.
            provider.always_fetch = set(index.loc[index["last"] >= pd.Timestamp(end_date - timedelta(days=10)), "etf_id"])
        messages: list[str] = []
        incremental_window_start: date | None = None
        symbol_map = getattr(provider, "_symbol_map", None)
        expected_ids = tuple(symbol_map([])) if callable(symbol_map) else None
        staging_path = ROOT / "data" / "staging" / f"prices_{end_date.isoformat()}.parquet"
        staged = _read_staged_prices(staging_path, start_date=start_date, incremental=incremental)
        if staged is None:
            if incremental and not index.empty and not pd.isna(latest := index["last"].max()):
                incremental_window_start = max(start_date, latest.date() - timedelta(days=INCREMENTAL_OVERLAP_DAYS))
            settings = getattr(self.config, "data", None)
            if incremental_window_start is not None and getattr(settings, "thin_tier_refresh", False) and hasattr(provider, "skip_history"):
                try:
                    thin, provider.skip_history = _thin_tier(store, index, self.config, end_date)
                except Exception as exc:  # no tier this run: every instrument gets its history call
                    messages.append(f"Thin tier skipped: {type(exc).__name__}.")
                else:
                    if expected_ids is not None:  # not due today is not "not returned"
                        expected_ids = tuple(key for key in expected_ids if key not in provider.skip_history)
                    messages.append(f"Thin tier: {len(thin)} thin instruments, {len(provider.skip_history)} not due today "
                                    "(no history call, stored rows kept).")
            result = provider.fetch_prices([], incremental_window_start or start_date, end_date)
            fetched_at = datetime.now(timezone.utc).isoformat()
        # Merge-with-stored and commit are one critical section: two concurrent partial refreshes
        # must not both start from the same stored snapshot and overwrite each other's rows.
        with _PRICE_REFRESH_LOCK:
            if (latest_digest := price_store_digest(store)) != digest:  # another commit since the index was read
                digest = latest_digest  # read before the index: a later commit can only make the binding older
                index = price_store_index(store, as_of=end_date)
            stored_ids = set(index["etf_id"])
            replace_ids: set[str] = set()
            if staged is not None:
                # The batch extends only the store it was built on: check and merge it under the lock.
                unchanged = staged.attrs["staging"]["store_sha256"] == (digest or "")
                staged_result = _staged_price_result(staged, expected_ids, stored_ids) if unchanged else None
                if staged_result is None:
                    staged = None
                    result = provider.fetch_prices([], start_date, end_date)
                    fetched_at = datetime.now(timezone.utc).isoformat()
                else:
                    result, fetched_at, replace_ids = staged_result
            from_staging = staged is not None
            staged = staged_result = None  # the batch now lives in `result`: hold no second copy of it
            if incremental_window_start is not None and index.empty:
                result = provider.fetch_prices([], start_date, end_date)
                incremental_window_start = None
            fresh_result = result
            result, adjusted_quarantined = _quarantine_invalid_adjusted_close(result)
            if adjusted_quarantined is None and incremental_window_start is None:
                fresh_result = None  # read only to report rejected ids (none here): hold no second copy of the batch
            full_quarantined = None
            if incremental_window_start is not None:
                result, partial_missing, full_quarantined, replace_ids = _merge_incremental_price_result(
                    provider,
                    result,
                    store=store,
                    index=index,
                    expected_ids=expected_ids,
                    start_date=start_date,
                    end_date=end_date,
                )
            elif from_staging:
                partial_missing = tuple(getattr(result, "missing_ids", ()))
            else:
                result = _carry_forward_failed_instruments(result, expected_ids=expected_ids, stored_ids=stored_ids)
                partial_missing = tuple(getattr(result, "missing_ids", ()))
                if partial_missing and result.data is not None:
                    result = dataclasses.replace(result, status="ok")  # fresh + stored rows are real data; success stays False
                result, short_kept = _keep_stored_coverage(result, _index_sessions(index, "first"))
                if short_kept:
                    messages.append("Full refetch unavailable for: " + ", ".join(short_kept) + ".")
                if result.data is not None and "etf_id" in result.data.columns:
                    replace_ids = set(result.data["etf_id"].astype(str))  # a full fetch replaces each fetched series
            rejected_ids: set[str] = set()
            for rejected_frame in (adjusted_quarantined, full_quarantined):
                if rejected_frame is not None:
                    rejected_ids.update(rejected_frame["etf_id"].astype(str))
            if not rejected_ids and (not result.ok or result.data is None):
                return redact_text(str(result.message))
            if rejected_ids:
                result = dataclasses.replace(
                    result, data=result.data.loc[~result.data["etf_id"].astype(str).isin(rejected_ids)]
                )
            result, quarantined = _quarantine_invalid_ohlc(result, rehash=False)
            if rejected_ids:
                # Their stored rows stay, including history outside the incremental span: they are not in the delta.
                result = dataclasses.replace(result, status="ok")
                wanted = set(expected_ids) if expected_ids is not None else set(_FAILED_SYMBOL.findall(str(fresh_result.message)))
                partial_missing = tuple(sorted(
                    set(partial_missing) | ((wanted | rejected_ids) - stored_ids - set(result.data["etf_id"].astype(str)))
                ))
                adjusted_quarantined = fresh_result.data.loc[
                    fresh_result.data["etf_id"].astype(str).isin(rejected_ids)
                ].copy()
                adjusted_quarantined["quarantine_reason"] = "invalid_adjusted_close"
                if full_quarantined is not None:
                    adjusted_quarantined = pd.concat([adjusted_quarantined, full_quarantined], ignore_index=True)
                messages.append("Adjusted close invalid from Yahoo, stored history kept: " + ", ".join(sorted(rejected_ids)) + ".")
            if not result.ok or result.data is None:
                return redact_text(str(result.message))
            # Owner decision: only the fetched instruments are validated (the delta and the stored rows it joins);
            # every other stored row was validated when it was committed.
            checked = _checked_rows(store, result.data, replace_ids, stored_ids)
            report = (
                validate_prices(checked, as_of_date=end_date, with_metadata=False)  # only its issues are read
                if not checked.empty or index.empty else DataQualityReport(as_of_date=end_date, issues=[])
            )
            # Vendor OHLC glitches are quarantined row by row above, and a short history is a per-instrument
            # signal gate the snapshot re-applies; neither should block committing every other instrument.
            # The same holds for an instrument that got no new bar this run: its stored history is kept
            # unchanged and the downstream staleness gates exclude it. Stale new bars still block.
            commit_tolerated = {"insufficient_history"}
            stored_latest = _index_sessions(index, "last_as_of")
            no_new_bar_ids = _ids_without_new_bar(result.data, stored_latest, replace_ids, as_of=end_date)
            stale_ids = {
                str(issue.etf_id) for issue in report.issues if issue.severity == "block" and issue.code == "stale_data"
            }
            # A stored instrument outside the validated rows keeps its rows: only its age is new (from the index).
            checked_ids = set(checked["etf_id"].astype(str)) if "etf_id" in checked.columns else set()
            stale_kept = sorted((stale_ids | {
                instrument_id for instrument_id, latest in stored_latest.items() if instrument_id not in checked_ids
                and _business_days_between(latest, end_date) > STALE_BLOCK_BUSINESS_DAYS
            }) & no_new_bar_ids)
            # A new instrument (no stored rows) with only stale bars is left out: stale bars never enter the store.
            new_stale = sorted(stale_ids - stored_ids)
            checked = None
            block_issues = [
                f"{issue.etf_id}: {issue.message}" for issue in report.issues
                if issue.severity == "block" and issue.code not in commit_tolerated
                and not (issue.code == "stale_data" and str(issue.etf_id) in stale_kept)
                and str(issue.etf_id) not in new_stale
            ]
            if new_stale:
                data = result.data.take(np.flatnonzero(~result.data["etf_id"].astype(str).isin(new_stale).to_numpy()))
                data.index = pd.RangeIndex(len(data))  # as reset_index(drop=True), without a second copy
                result = dataclasses.replace(result, data=data)
                partial_missing = tuple(sorted(set(partial_missing) | set(new_stale)))
                messages.append("New instrument with only stale bars, not committed: " + ", ".join(new_stale) + ".")
                if result.data.empty and incremental_window_start is None:  # incremental: an empty delta changes nothing
                    block_issues.append("ALL: No price rows remain to commit.")
            if stale_kept:
                # A tolerated instrument commits exactly its stored rows: its fetched rows leave the delta.
                result = dataclasses.replace(result, data=result.data.loc[~result.data["etf_id"].astype(str).isin(stale_kept)])
                replace_ids -= set(stale_kept)
            if block_issues and not from_staging and not result.data.empty:
                # A blocked batch is kept: the next refresh for the same end date validates it again without fetching.
                try:
                    _stage_prices(
                        staging_path, result.data, fetched_at=fetched_at, missing_ids=partial_missing,
                        start_date=start_date, incremental=incremental_window_start is not None, replace_ids=replace_ids,
                        store_digest=digest or "",
                    )
                except (OSError, ValueError) as exc:
                    messages.append(f"staging failed: {type(exc).__name__}: {exc}")
            quarantine_parts = [frame for frame in (adjusted_quarantined, quarantined) if frame is not None and not frame.empty]
            if quarantine_parts:
                quarantine_path = _unused_quarantine_path(ROOT / "data" / "quality", end_date)
                quarantine_path.parent.mkdir(parents=True, exist_ok=True)
                pd.concat(quarantine_parts, ignore_index=True).to_parquet(quarantine_path, index=False)
                if quarantined is not None and not quarantined.empty:
                    messages.append(f"Quarantined {len(quarantined)} invalid OHLC rows to {quarantine_path.name}.")
            if block_issues:
                if partial_missing:
                    messages.insert(0, "PARTIAL refresh, not ok: no price data for " + ", ".join(sorted(partial_missing)) + ".")
                messages.insert(0, "Yahoo Finance prices fetched but not committed because validation blocked them: " + "; ".join(block_issues))
                return "\n".join(messages)
            with publication_scope(publish_guard):
                commit_result = commit_price_import(result, replace_ids=sorted(replace_ids))
            try:
                staging_path.unlink(missing_ok=True)
            except OSError as exc:  # the commit stands; a held batch no longer matches the new store
                messages.append(f"Staged batch not removed: {type(exc).__name__}.")
        messages.append(
            (
                f"{result.message} Validated and committed {commit_result.rows} price rows. "
                f"Clean prices: {commit_result.clean_path}. Previous snapshot: {commit_result.previous_snapshot_path or 'none'}."
            )
        )
        if stale_kept:
            messages.append("No new bar, stored history kept (stale): " + ", ".join(stale_kept) + ".")
        if partial_missing:
            messages.insert(0, "PARTIAL refresh, not ok: no price data for " + ", ".join(sorted(partial_missing)) + ".")

        if include_fx:
            messages.extend(
                _refresh_yfinance_fx(
                    provider,
                    self.config,
                    start_date=start_date,
                    full_history=years is None,
                    prices=_price_starts(index, result.data, replace_ids),
                    end_date=end_date,
                    publish_guard=publish_guard,
                )
            )

        if include_reference_data:
            messages.extend(self.refresh_reference_data(provider, publish_guard))
        if include_fundamentals:
            messages.append(_refresh_stock_fundamentals(self.config, publish_guard))
        else:
            messages.append("Stock fundamentals skipped (weekly job).")
        from etf_cockpit.data.holdings_registry import collect_daily

        try:
            for status in collect_daily(ROOT, publish_guard=publish_guard):
                messages.append("iShares holdings: " + ", ".join(f"{key}={value}" for key, value in status.items()))
        except WorkflowTransitionError:
            raise
        except Exception as exc:
            messages.append(f"iShares holdings unavailable ({type(exc).__name__}).")
        self.last_operation_succeeded = True
        return "\n".join(messages)

    def refresh_reference_data(
        self,
        provider: YFinanceProvider | None = None,
        publish_guard: PublicationScopeFactory | None = None,
    ) -> list[str]:
        """Fetch and commit the ETF reference datasets; return the status messages."""

        from etf_cockpit.core.paths import CONFIG_DIR
        from etf_cockpit.data.etf_e1_fetch import curated_etf_ids, fetch_etf_e1_reference_data
        from etf_cockpit.data.reference_data import load_reference_dataset

        if provider is None:
            provider = YFinanceProvider.from_config(self.config)
        messages: list[str] = []
        context = self._reference_context()
        try:  # the stored rows decide which sources are due (lever W2); without them every source is fetched
            stored = load_reference_dataset("etf_metadata")
        except Exception as exc:
            stored = None
            messages.append(f"etf_metadata: stored rows not readable ({type(exc).__name__}); every source fetched.")
        reference_results, source_messages = fetch_etf_e1_reference_data(
            self.config, provider, checkpoint=lambda: _cancellation_checkpoint(publish_guard),
            stored=stored, curated=curated_etf_ids(CONFIG_DIR / "universe.yaml"),
        )
        messages.extend(redact_text(message) for message in source_messages)
        for dataset_type, reference_result in reference_results:
            if not reference_result.ok or reference_result.data is None:
                messages.append(f"{dataset_type}: {redact_text(str(reference_result.message))}")
                continue
            try:
                with publication_scope(publish_guard):
                    reference_commit = commit_reference_import(
                        reference_result,
                        dataset_type,
                        known_etfs=context["known_etfs"],
                        isin_to_etf_id=context["isin_to_etf_id"],
                        ticker_to_etf_id=context["ticker_to_etf_id"],
                    )
            except WorkflowTransitionError:
                raise
            except Exception as exc:
                messages.append(
                    f"{dataset_type}: fetched but not committed because validation failed ({type(exc).__name__})."
                )
                continue
            warning_suffix = f" Warnings: {'; '.join(reference_commit.warnings)}" if reference_commit.warnings else ""
            messages.append(
                (
                    f"{redact_text(str(reference_result.message))} Validated and committed {reference_commit.rows} {dataset_type} rows. "
                    f"Clean data: {reference_commit.clean_path}.{warning_suffix}"
                )
            )
        return messages

    def run_stored_candidate_analysis(
        self,
        *,
        years: int = 5,
        identifiers: Sequence[str] | None = None,
        root: Path = ROOT,
    ) -> dict[str, object]:
        """Run the canonical price analysis from verified local evidence without fetching."""

        data = load_stored_candidate_prices(root=root, years=years, identifiers=identifiers)
        report = analyse_candidate_prices(data.candidates, data.prices)
        return {
            "rows": report.astype(object).where(pd.notna(report), None).to_dict(orient="records"),
            "effective_as_of": data.effective_as_of.isoformat(),
            "source_message": data.source_message,
        }

    def run_yfinance_candidate_analysis(
        self,
        *,
        years: int = 5,
        identifiers: Sequence[str] | None = None,
        publish_guard: PublicationScopeFactory | None = None,
    ) -> str:
        result = refresh_candidate_analysis(
            self.config, years=years, identifiers=identifiers, publish_guard=publish_guard,
        )
        return (
            f"YFinance candidate algorithms refreshed for {result.rows} instruments as of {result.effective_as_of}. "
            f"Report: {result.csv_path}."
        )

    def run_yfinance_forecasts(
        self,
        *,
        years: int = 5,
        include_candidates: bool = True,
        horizons: list[int] | None = None,
        use_cache: bool = True,
        live_optional_models: bool = True,
        progress_callback: Callable[[str, int, int], None] | None = None,
        publish_guard: PublicationScopeFactory | None = None,
    ) -> str:
        self.last_operation_succeeded = False
        settings_revision = current_settings_revision()
        # Bind to the enabled universe, exactly like the snapshot and score consumers do.
        prices = load_prices(config=self.config, etf_ids=set(self.config.universe.enabled_ids))
        if prices.empty:
            return "No clean yfinance prices are available. Refresh yfinance data first."
        prices = prices.copy()
        prices["date"] = pd.to_datetime(prices["date"], errors="coerce")
        effective_as_of = prices["date"].max().date()
        reference_inputs = _benchmark_reference_snapshot_inputs(
            self.config,
            effective_as_of,
            load_holdings(config=self.config),
        )
        reference_context = _reference_context_from_inputs(
            reference_inputs,
            purpose="comparison",
            analysis_id=f"forecast:{effective_as_of.isoformat()}",
        )
        calculation_window = _calculation_window(reference_context, effective_as_of, prices)
        if calculation_window is None:
            return "Forecast calculation skipped because the canonical calculation window is unavailable."
        price_binding = _price_snapshot_binding(prices, calculation_window=calculation_window)
        if price_binding is None:
            return "Forecast calculation skipped because the adjusted-price snapshot identity is unavailable."
        try:
            request_identity = _forecast_request_identity(
                self.config,
                horizons,
                live_optional_models=live_optional_models,
            )
        except ValueError as exc:
            return f"Forecast calculation skipped because the request identity is invalid: {exc}."
        forecast_config = self.config if live_optional_models else _config_with_optional_models_disabled(self.config)
        forecast_service = ForecastService(forecast_config, reference_context=reference_context)
        universe_revision = _current_universe_revision()
        output = FORECASTS_DIR / f"forecast_results_yfinance_{effective_as_of:%Y%m%d}.csv"
        if use_cache and output.exists() and _cache_matches_universe(
            output, universe_revision, settings_revision, reference_context.identity, price_binding, request_identity
        ):
            try:
                cached_payload = _read_bound_cache_payload(
                    output,
                    universe_revision,
                    settings_revision,
                    reference_context.identity,
                    price_binding,
                    request_identity,
                )
                if cached_payload is None:
                    raise ValueError("forecast cache pair changed during read")
                universe_forecast_frame = pd.read_csv(BytesIO(cached_payload))
            except Exception:
                record_cache_event("forecast", "invalidation", action_id="forecasts", detail="unreadable output")
                universe_forecast_frame = None
            if universe_forecast_frame is not None:
                if progress_callback is not None:
                    progress_callback("Running baseline forecasts", 1, 4)
                    progress_callback("Checking cached TimesFM forecasts", 2, 4)
                    progress_callback("Checking cached Toto forecasts", 3, 4)
                record_cache_event("forecast", "hit", action_id="forecasts")
                universe_summary = _forecast_frame_status_summary(universe_forecast_frame)
                universe_mode = "reused from cache"
            else:
                record_cache_event("forecast", "miss", action_id="forecasts")
                universe_forecasts = forecast_service.run_forecasts(
                    effective_as_of,
                    self.config.universe.enabled_ids,
                    prices,
                    output_path=output,
                    horizons=horizons,
                    progress_callback=progress_callback,
                    publish_guard=publish_guard,
                    cache_request_identity=request_identity,
                    live_optional_models=live_optional_models,
                    promotion_prices=prices,
                )
                universe_summary = _forecast_status_summary(universe_forecasts)
                universe_mode = "refreshed"
        else:
            if use_cache and output.exists():
                record_cache_event("forecast", "invalidation", action_id="forecasts", detail="universe revision changed or metadata missing")
            record_cache_event("forecast", "miss", action_id="forecasts")
            universe_forecasts = forecast_service.run_forecasts(
                effective_as_of,
                self.config.universe.enabled_ids,
                prices,
                output_path=output,
                horizons=horizons,
                progress_callback=progress_callback,
                publish_guard=publish_guard,
                cache_request_identity=request_identity,
                live_optional_models=live_optional_models,
                promotion_prices=prices,
            )
            universe_summary = _forecast_status_summary(universe_forecasts)
            universe_mode = "refreshed"
        messages = [
            (
                f"Configured ETF forecasts {universe_mode} "
                f"as of {effective_as_of}: {universe_summary}. Output: {output}."
            )
        ]
        if include_candidates:
            try:
                candidate_data = fetch_candidate_prices(self.config, years=years)
            except RuntimeError as exc:
                # Candidate forecasts are optional extras; the configured forecasts above stand.
                messages.append(f"Candidate forecasts skipped: {redact_text(str(exc))[:300]}")
                self.last_operation_succeeded = True
                return "\n".join(messages)
            candidate_ids = list(candidate_data.candidates["instrument_id"].astype(str))
            candidate_output = FORECASTS_DIR / f"yfinance_candidate_forecasts_{candidate_data.effective_as_of:%Y%m%d}.csv"
            candidate_window = _calculation_window(
                reference_context, candidate_data.effective_as_of, candidate_data.prices
            )
            candidate_binding = (
                None
                if candidate_window is None
                else _price_snapshot_binding(candidate_data.prices, calculation_window=candidate_window)
            )
            if candidate_binding is None:
                messages.append(
                    "Candidate forecasts unavailable because the adjusted-price snapshot identity is unavailable; "
                    "no disk cache was accepted or published."
                )
                self.last_operation_succeeded = True
                return "\n".join(messages)
            write_candidate_price_snapshot(
                candidate_data.prices,
                candidate_binding,
                publish_guard=publish_guard,
            )
            if use_cache and candidate_output.exists() and _cache_matches_universe(
                candidate_output,
                universe_revision,
                settings_revision,
                reference_context.identity,
                candidate_binding,
                request_identity,
            ):
                try:
                    cached_payload = _read_bound_cache_payload(
                        candidate_output,
                        universe_revision,
                        settings_revision,
                        reference_context.identity,
                        candidate_binding,
                        request_identity,
                    )
                    if cached_payload is None:
                        raise ValueError("candidate forecast cache pair changed during read")
                    candidate_frame = pd.read_csv(BytesIO(cached_payload))
                except Exception:
                    record_cache_event("candidate_forecast", "invalidation", action_id="forecasts", detail="unreadable output")
                    candidate_frame = None
                if candidate_frame is not None:
                    record_cache_event("candidate_forecast", "hit", action_id="forecasts")
                    candidate_summary = _forecast_frame_status_summary(candidate_frame)
                    candidate_as_of = candidate_data.effective_as_of
                    candidate_mode = "reused from cache"
                else:
                    candidate_forecasts = forecast_service.run_forecasts(
                        candidate_data.effective_as_of,
                        candidate_ids,
                        candidate_data.prices,
                        output_path=candidate_output,
                        horizons=horizons,
                        publish_guard=publish_guard,
                        cache_request_identity=request_identity,
                        live_optional_models=live_optional_models,
                        promotion_prices=prices,
                    )
                    candidate_summary = _forecast_status_summary(candidate_forecasts)
                    candidate_as_of = candidate_data.effective_as_of
                    candidate_mode = "refreshed"
            else:
                if use_cache and candidate_output.exists() and not _cache_matches_universe(
                    candidate_output,
                    universe_revision,
                    settings_revision,
                    reference_context.identity,
                    candidate_binding,
                    request_identity,
                ):
                    record_cache_event("candidate_forecast", "invalidation", action_id="forecasts", detail="universe revision changed or metadata missing")
                record_cache_event("candidate_forecast", "miss", action_id="forecasts")
                candidate_forecasts = forecast_service.run_forecasts(
                    candidate_data.effective_as_of,
                    candidate_ids,
                    candidate_data.prices,
                    output_path=candidate_output,
                    horizons=horizons,
                    publish_guard=publish_guard,
                    cache_request_identity=request_identity,
                    live_optional_models=live_optional_models,
                    promotion_prices=prices,
                )
                candidate_summary = _forecast_status_summary(candidate_forecasts)
                candidate_as_of = candidate_data.effective_as_of
                candidate_mode = "refreshed"
            messages.append(
                (
                    f"Candidate forecasts {candidate_mode} as of {candidate_as_of}: "
                    f"{candidate_summary}. Output: {candidate_output}."
                )
            )
        self.last_operation_succeeded = True
        return "\n".join(messages)

    def import_local_file(
        self,
        path: Path,
        dataset_type: str = "prices",
        *,
        commit: bool = False,
        publish_guard: PublicationScopeFactory | None = None,
    ) -> ProviderResult:
        result = ManualLocalFileProvider().import_file(path, dataset_type)
        if dataset_type == "prices" and result.ok and result.data is not None:
            report = validate_prices(result.data)
            if report.status == "Blocked":
                issues = "; ".join(issue.message for issue in report.issues if issue.severity == "block")
                return ProviderResult(result.provider_name, dataset_type, "error", f"Imported prices failed validation: {issues}", result.data, result.metadata)
            if commit:
                with publication_scope(publish_guard):
                    commit_result = commit_price_import(result)
                return ProviderResult(
                    result.provider_name,
                    dataset_type,
                    "ok",
                    (
                        f"{result.message} Validated and committed {commit_result.rows} rows. "
                        f"Raw copy: {commit_result.raw_path}. Clean prices: {commit_result.clean_path}. "
                        f"Previous snapshot: {commit_result.previous_snapshot_path or 'none'}."
                    ),
                    result.data,
                    result.metadata,
                )
        if dataset_type == "manual_news" and result.ok and result.data is not None:
            known_etfs = self.config.universe.enabled_ids
            validation = validate_manual_news(
                result.data,
                source_name=result.metadata.source_name if result.metadata else path.name,
                provider_or_manual_source=str(path),
                known_etfs=known_etfs,
            )
            if not validation.ok:
                return ProviderResult(
                    result.provider_name,
                    dataset_type,
                    "error",
                    f"Imported manual notes failed validation: {'; '.join(validation.errors)}",
                    result.data,
                    result.metadata,
                )
            if commit:
                with publication_scope(publish_guard):
                    commit_result = commit_manual_news_import(result, known_etfs=known_etfs)
                warning_suffix = f" Warnings: {'; '.join(commit_result.warnings)}" if commit_result.warnings else ""
                return ProviderResult(
                    result.provider_name,
                    dataset_type,
                    "ok",
                    (
                        f"{result.message} Validated and committed {commit_result.rows} manual notes. "
                        f"Raw copy: {commit_result.raw_path}. Clean notes: {commit_result.clean_path}. "
                        f"Previous snapshot: {commit_result.previous_snapshot_path or 'none'}. "
                        "Executable authority forced to false."
                        f"{warning_suffix}"
                    ),
                    validation.frame,
                    commit_result.metadata,
                )
            return ProviderResult(
                result.provider_name,
                dataset_type,
                "ok",
                f"{result.message} Manual notes validated. Executable authority will be forced to false on commit.",
                validation.frame,
                validation.metadata,
            )
        if dataset_type in {"etf_metadata", "etf_factsheet", "etf_factsheets", "etf_holdings"} and result.ok and result.data is not None:
            resolved_type = normalise_reference_dataset_type(dataset_type)
            context = self._reference_context()
            validation = validate_reference_dataset(
                result.data,
                resolved_type,
                known_etfs=context["known_etfs"],
                isin_to_etf_id=context["isin_to_etf_id"],
                ticker_to_etf_id=context["ticker_to_etf_id"],
                source_name=result.metadata.source_name if result.metadata else path.name,
                provider_or_manual_source=str(path),
            )
            if not validation.ok:
                return ProviderResult(
                    result.provider_name,
                    resolved_type,
                    "error",
                    f"Imported {resolved_type} failed validation: {'; '.join(validation.errors)}",
                    result.data,
                    result.metadata,
                )
            if commit:
                with publication_scope(publish_guard):
                    commit_result = commit_reference_import(
                        result,
                        resolved_type,
                        known_etfs=context["known_etfs"],
                        isin_to_etf_id=context["isin_to_etf_id"],
                        ticker_to_etf_id=context["ticker_to_etf_id"],
                    )
                warning_suffix = f" Warnings: {'; '.join(commit_result.warnings)}" if commit_result.warnings else ""
                return ProviderResult(
                    result.provider_name,
                    resolved_type,
                    "ok",
                    (
                        f"{result.message} Validated and committed {commit_result.rows} {resolved_type} rows. "
                        f"Raw copy: {commit_result.raw_path}. Clean data: {commit_result.clean_path}. "
                        f"Previous snapshot: {commit_result.previous_snapshot_path or 'none'}. "
                        f"Staleness: {commit_result.metadata.staleness_status}."
                        f"{warning_suffix}"
                    ),
                    validation.frame,
                    commit_result.metadata,
                )
            return ProviderResult(
                result.provider_name,
                resolved_type,
                "ok",
                f"{result.message} {resolved_type} validated. Staleness: {validation.metadata.staleness_status if validation.metadata else 'unknown'}.",
                validation.frame,
                validation.metadata,
            )
        if dataset_type == "fx" and result.ok and result.data is not None:
            validation = validate_fx_rates(
                result.data,
                source_name=result.metadata.source_name if result.metadata else path.name,
                provider_or_manual_source=str(path),
            )
            if not validation.ok:
                return ProviderResult(
                    result.provider_name,
                    dataset_type,
                    "error",
                    f"Imported FX rates failed validation: {'; '.join(validation.errors)}",
                    result.data,
                    result.metadata,
                )
            if commit:
                imported = validation.frame
                if "ingested_at" not in imported.columns:  # the stored rows carry theirs; the commit stamped file rows itself
                    ingested = result.metadata.ingested_at if result.metadata and result.metadata.ingested_at else datetime.now(timezone.utc)
                    imported = imported.assign(ingested_at=pd.Timestamp(ingested))
                merged = merge_fx_rows(load_fx_rates(), imported)
                with publication_scope(publish_guard):
                    commit_result = commit_fx_import(dataclasses.replace(result, data=merged))
                warning_suffix = f" Warnings: {'; '.join(commit_result.warnings)}" if commit_result.warnings else ""
                return ProviderResult(
                    result.provider_name,
                    dataset_type,
                    "ok",
                    (
                        f"{result.message} Validated and committed {commit_result.rows} FX rows. "
                        f"Raw copy: {commit_result.raw_path}. Clean FX: {commit_result.clean_path}. "
                        f"Previous snapshot: {commit_result.previous_snapshot_path or 'none'}. "
                        f"Staleness: {commit_result.metadata.staleness_status}."
                        f"{warning_suffix}"
                    ),
                    validation.frame,
                    commit_result.metadata,
                )
            return ProviderResult(
                result.provider_name,
                dataset_type,
                "ok",
                f"{result.message} FX rates validated. Staleness: {validation.metadata.staleness_status if validation.metadata else 'unknown'}.",
                validation.frame,
                validation.metadata,
            )
        return result

    def _reference_context(self) -> dict[str, object]:
        etfs = self.config.universe.etfs
        return {
            "known_etfs": [etf.id for etf in etfs],
            "isin_to_etf_id": {etf.isin: etf.id for etf in etfs if etf.isin},
            "ticker_to_etf_id": {etf.ticker: etf.id for etf in etfs if etf.ticker},
        }

    def rollback_latest_price_import(
        self,
        *,
        publish_guard: PublicationScopeFactory | None = None,
    ) -> str:
        try:
            try:
                rollback = rollback_price_store(publish_guard=publish_guard)
            except TypeError as exc:
                if "publish_guard" not in str(exc):
                    raise
                rollback = rollback_price_store()
        except FileNotFoundError as exc:
            return str(exc)

        restored = load_prices(rollback.compatibility_path, config=self.config)
        report = validate_prices(restored)
        if report.status == "Blocked":
            issues = "; ".join(issue.message for issue in report.issues if issue.severity == "block")
            return f"Rollback restored a snapshot, but validation is blocked: {issues}"
        return (
            f"Rolled back prices to {rollback.restored_snapshot_path}. "
            f"Rows: {rollback.rows}. Current replaced copy: {rollback.current_snapshot_path or 'none'}."
        )


_PRICE_REFRESH_LOCK = threading.Lock()
_FAILED_SYMBOL = re.compile(r"(?:^|[;.]\s*)([^\s/;:]+)/[^\s:;]+: ")


@dataclasses.dataclass(frozen=True)
class PartialProviderResult(ProviderResult):
    """A refresh in which configured instruments have neither fresh nor stored prices: never ok."""

    missing_ids: tuple[str, ...] = ()


def _unused_quarantine_path(directory: Path, day: date) -> Path:
    """A same-day quarantine never overwrites an earlier one."""

    path = directory / f"price_quarantine_{day.isoformat()}.parquet"
    counter = 1
    while path.exists():
        counter += 1
        path = directory / f"price_quarantine_{day.isoformat()}_{counter}.parquet"
    return path


def _carry_forward_failed_instruments(
    result: ProviderResult,
    *,
    clean_path: Path | None = None,
    expected_ids: tuple[str, ...] | None = None,
    stored_ids: set[str] | None = None,
) -> ProviderResult:
    """One instrument the provider could not return must not block every other refresh.

    The commit changes only the instruments in its rows, so the instruments missing from a partial fetch keep
    their stored history unchanged (they turn stale and the staleness gate reports them). Nothing is filled or
    estimated. ``stored_ids``: the stored instruments, else those of the store at ``clean_path`` (default the price
    store). A configured instrument with neither fresh nor stored prices makes the result a
    `PartialProviderResult` (status unavailable), never ok."""

    if result.ok or result.data is None or result.data.empty:
        return result
    fetched = set(result.data["etf_id"].astype(str))
    if stored_ids is None:
        stored_ids = set(price_store_index(clean_path or PRICE_PARQUET)["etf_id"])
    kept_ids = sorted(stored_ids - fetched)
    wanted = set(expected_ids) if expected_ids is not None else set(_FAILED_SYMBOL.findall(str(result.message)))
    missing = tuple(sorted(wanted - fetched - stored_ids))
    message = (
        f"Downloaded fresh prices for {len(fetched)} instruments. Not refreshed, stored history kept: "
        + (", ".join(kept_ids) if kept_ids else "none (no stored history)")
        + ". Provider detail: "
        + str(result.message).replace("Partial refresh rejected; no incomplete Yahoo Finance price set was committed. ", "")
    )
    if missing:
        return PartialProviderResult(
            result.provider_name,
            result.dataset_type,
            "unavailable",
            message + " No data at all for: " + ", ".join(missing) + ".",
            result.data,
            result.metadata,
            missing_ids=missing,
        )
    return ProviderResult(result.provider_name, result.dataset_type, "ok", message, result.data, result.metadata)


def _refresh_stock_fundamentals(config: AppConfig, publish_guard: PublicationScopeFactory | None) -> str:
    """Normal-stock fundamentals ride along with the price refresh; a failure never blocks prices."""

    from etf_cockpit.application.stock_service import refresh_universe_stock_fundamentals

    try:
        with publication_scope(publish_guard):
            report = refresh_universe_stock_fundamentals(config)
    except WorkflowTransitionError:
        raise  # a user cancellation must reach the workflow, never become a soft message
    except Exception as exc:  # read-only, best-effort source; the reason is shown, prices stand
        return f"Stock fundamentals not refreshed: {type(exc).__name__}: {redact_text(str(exc))[:200]}"
    missing = f" Without data: {', '.join(sorted(report.failures))}." if report.failures else ""
    return f"Stock fundamentals refreshed: {report.rows_added} new rows.{missing}"


def _cancellation_checkpoint(publish_guard: PublicationScopeFactory | None) -> None:
    """Raise the workflow's cancellation error between long network steps (no-op otherwise)."""

    with publication_scope(publish_guard):
        pass
