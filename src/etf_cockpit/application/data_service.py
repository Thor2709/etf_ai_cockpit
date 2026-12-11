"""Data ingestion and refresh orchestration with validated commits (application; ADR-0002)."""

from __future__ import annotations

import dataclasses
import gc
import hashlib
import re
import threading
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import numpy as np
import pandas as pd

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
    initialise_store,
    load_holdings,
    load_prices,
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
    validate_holdings,
    validate_prices,
)
from etf_cockpit.data.provenance import metadata_from_frame, sha256_dataframe
from etf_cockpit.data.yfinance_provider import YFinanceProvider, _single_or_mixed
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
INCREMENTAL_OVERLAP_DAYS = 14
FX_OVERLAP_DAYS = 14
MAX_HISTORY_YEARS = 99  # ``years=None``: the span of yfinance's own ``period="max"``


def _normalised_price_dates(frame: pd.DataFrame) -> pd.Series:
    if "date" not in frame.columns:
        return pd.Series(pd.NaT, index=frame.index, dtype=object)
    parsed = pd.to_datetime(frame["date"], errors="coerce")
    # As ``parsed.dt.date``, with one date object per distinct session instead of one per row (memory).
    codes, sessions = pd.factorize(parsed, use_na_sentinel=False)
    days = pd.Series(sessions).dt.date.to_numpy()
    return pd.Series(days[codes], index=frame.index, name=parsed.name, dtype=object)


def _adjusted_price_basis_matches(stored: pd.DataFrame, fetched: pd.DataFrame) -> bool:
    if not {"date", "adjusted_close"}.issubset(stored.columns) or not {"date", "adjusted_close"}.issubset(fetched.columns):
        return False
    old = stored[["date", "adjusted_close"]].copy()
    new = fetched[["date", "adjusted_close"]].copy()
    old["date"] = _normalised_price_dates(old)
    new["date"] = _normalised_price_dates(new)
    shared = new.merge(old, on="date", how="inner", suffixes=("_fetched", "_stored"))
    if shared.empty:
        return False
    fetched_adjusted = pd.to_numeric(shared["adjusted_close_fetched"], errors="coerce")
    stored_adjusted = pd.to_numeric(shared["adjusted_close_stored"], errors="coerce")
    relative_difference = (fetched_adjusted / stored_adjusted - 1).abs()
    return bool((relative_difference <= ADJ_CLOSE_RTOL).fillna(False).all())


def _currency_basis_mismatch(stored: pd.DataFrame, fetched: pd.DataFrame) -> bool:
    if "currency" not in stored.columns or "currency" not in fetched.columns:
        return False
    stored_currencies = stored["currency"].dropna().astype(str).str.strip()
    if stored_currencies.nunique() > 1:
        return True
    if "date" not in stored.columns or "date" not in fetched.columns:
        return False
    old = stored[["date", "currency"]].copy()
    new = fetched[["date", "currency"]].copy()
    old["date"] = _normalised_price_dates(old)
    new["date"] = _normalised_price_dates(new)
    old = old.dropna(subset=["date"])
    new = new.dropna(subset=["date"])
    shared = new.merge(old, on="date", how="inner", suffixes=("_fetched", "_stored"))
    shared = shared.dropna(subset=["currency_fetched", "currency_stored"])
    fetched_labels = shared["currency_fetched"].astype(str).str.strip()
    stored_labels = shared["currency_stored"].astype(str).str.strip()
    return bool(fetched_labels.ne(stored_labels).any())


def _incremental_full_reason(stored: pd.DataFrame, fetched: pd.DataFrame) -> str | None:
    if _currency_basis_mismatch(stored, fetched):
        return "currency mismatch"
    if "date" not in stored.columns or "date" not in fetched.columns:
        return "no overlap"
    stored_dates = set(_normalised_price_dates(stored).dropna())
    fetched_dates = set(_normalised_price_dates(fetched).dropna())
    if not stored_dates.intersection(fetched_dates):
        return "no overlap"
    if "adjusted_close" not in stored.columns or "adjusted_close" not in fetched.columns:
        return "adjusted mismatch"
    if not _adjusted_price_basis_matches(stored, fetched):
        return "adjusted mismatch"
    return None


def _read_clean_price_store() -> pd.DataFrame:
    path = CLEAN_DIR / "prices.parquet"
    try:
        return pd.read_parquet(path) if path.is_file() else pd.DataFrame()
    except Exception:
        # An unreadable store cannot safely anchor a short-window merge.
        return pd.DataFrame()


def _read_clean_price_columns(columns: Sequence[str]) -> pd.DataFrame:
    """Read only the requested columns from the clean price store to avoid multi-GiB full loads."""

    path = CLEAN_DIR / "prices.parquet"
    if not path.is_file():
        return pd.DataFrame()
    try:
        return pd.read_parquet(path, columns=list(columns))
    except Exception:
        return _read_clean_price_store()


def _read_clean_price_subset(etf_ids: Sequence[str]) -> pd.DataFrame:
    """Read rows for a small subset of instruments using parquet predicate pushdown."""

    path = CLEAN_DIR / "prices.parquet"
    ids = list(etf_ids)
    if not ids or not path.is_file():
        return pd.DataFrame()
    try:
        return pd.read_parquet(path, filters=[("etf_id", "in", ids)])
    except Exception:
        stored = _read_clean_price_store()
        if "etf_id" not in stored.columns:
            return stored.iloc[0:0]
        return stored.loc[stored["etf_id"].astype(str).isin(set(ids))]


def _history_start(end_date: date, years: int | None) -> date:
    """Fetch start: ``years`` back (``None`` = max), never after the oldest stored bar, so no refresh cuts history."""

    start = years_before(end_date, MAX_HISTORY_YEARS if years is None else years)
    path = CLEAN_DIR / "prices.parquet"
    try:
        oldest = pd.to_datetime(pd.read_parquet(path, columns=["date"])["date"], errors="coerce").min() if path.is_file() else pd.NaT
    except Exception:
        oldest = pd.NaT  # an unreadable store has no history to keep
    return start if pd.isna(oldest) else min(start, oldest.date())


def _short_refetch_ids(stored: pd.DataFrame, fetched: pd.DataFrame) -> set[str]:
    """Ids whose fetched series starts after their oldest stored session: such a refetch would erase history (D1)."""

    if not {"etf_id", "date"}.issubset(stored.columns) or not {"etf_id", "date"}.issubset(fetched.columns):
        return set()
    oldest = [
        _normalised_price_dates(frame).groupby(frame["etf_id"].astype(str)).min().dropna() for frame in (stored, fetched)
    ]
    common = oldest[0].index.intersection(oldest[1].index)
    return {str(instrument_id) for instrument_id in common if oldest[1][instrument_id] > oldest[0][instrument_id]}


def _keep_stored_coverage(result: ProviderResult) -> tuple[ProviderResult, list[str]]:
    """A non-incremental refresh keeps the stored series of each id whose fetch is shorter (same rule as the full refetch)."""

    path = CLEAN_DIR / "prices.parquet"
    if result.data is None or not path.is_file():
        return result, []
    try:
        short = sorted(_short_refetch_ids(pd.read_parquet(path, columns=["etf_id", "date"]), result.data))
        stored = pd.read_parquet(path, filters=[("etf_id", "in", short)]) if short else None
    except Exception:
        return result, []  # an unreadable store has no history to keep
    if stored is None:
        return result, []
    kept = stored.assign(date=_normalised_price_dates(stored))
    data = pd.concat([result.data.loc[~result.data["etf_id"].astype(str).isin(short)], kept], ignore_index=True)
    metadata = dataclasses.replace(result.metadata, checksum=sha256_dataframe(data)) if result.metadata else None
    return dataclasses.replace(result, data=data, metadata=metadata), short


def _latest_sessions(frame: pd.DataFrame, as_of: date) -> pd.Series:
    sessions = _normalised_price_dates(frame).dropna()
    sessions = sessions[sessions <= as_of]
    return sessions.groupby(frame.loc[sessions.index, "etf_id"].astype(str)).max()


def _ids_without_new_bar(data: pd.DataFrame, stored: pd.DataFrame, *, as_of: date) -> set[str]:
    """Stored instruments whose latest session in `data` up to `as_of` is not newer than the stored one."""
    if not {"etf_id", "date"}.issubset(stored.columns) or not {"etf_id", "date"}.issubset(data.columns):
        return set()
    stored_latest = _latest_sessions(stored, as_of)
    data_latest = _latest_sessions(data, as_of)
    common = data_latest.index.intersection(stored_latest.index)
    return {str(instrument_id) for instrument_id in common if data_latest[instrument_id] <= stored_latest[instrument_id]}


def _price_store_digest() -> str:
    path = CLEAN_DIR / "prices.parquet"
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def _stage_prices(path: Path, data: pd.DataFrame, *, fetched_at: str, missing_ids: Sequence[str], start_date: date,
                  incremental: bool) -> None:
    frame = data.copy()
    frame.attrs["staging"] = {
        "fetched_at": fetched_at, "missing_ids": list(missing_ids), "store_sha256": _price_store_digest(),
        "start_date": start_date.isoformat(), "incremental": incremental,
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


def _staged_price_result(staged: pd.DataFrame, expected_ids: tuple[str, ...] | None) -> tuple[ProviderResult, str] | None:
    info = staged.attrs["staging"]
    parts, missing = [staged], tuple(info["missing_ids"])
    if expected_ids is not None:
        # An instrument no longer configured keeps its stored rows, as a fetch that skips it would.
        configured = set(expected_ids)
        stored = _read_clean_price_store()
        kept = stored[~stored["etf_id"].astype(str).isin(configured)] if "etf_id" in stored.columns else stored
        # The batch is consumed: drop the unconfigured rows in place, so no second full copy is held.
        staged.drop(index=staged.index[~staged["etf_id"].astype(str).isin(configured).to_numpy()], inplace=True)
        parts = [staged, kept]
        del stored, kept
    data = pd.concat(parts, ignore_index=True)  # one copy; the date column is normalised once below
    del parts
    data["date"] = _normalised_price_dates(data)
    data.attrs.clear()
    if data["date"].dropna().empty:
        return None
    if expected_ids is not None:
        missing = tuple(sorted(set(expected_ids) - set(data["etf_id"].astype(str))))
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
        return PartialProviderResult("yfinance", "prices", "ok", message, data, metadata, missing_ids=missing), info["fetched_at"]
    return ProviderResult("yfinance", "prices", "ok", message, data, metadata), info["fetched_at"]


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
        pair_dates = stored_dates.loc[stored_pairs.eq(pair)].dropna()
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

    if fetched_parts and successful_template is not None:
        fetched = pd.concat(fetched_parts, ignore_index=True, sort=False)
        fetched_pairs = _fx_pair_series(fetched)
        fetched_dates = _fx_date_series(fetched)
        parts: list[pd.DataFrame] = []
        if not stored.empty:
            for pair in sorted(set(stored_pairs)):
                old_rows = stored.loc[stored_pairs.eq(pair)].copy()
                if pair not in pairs or pair in failed_pairs:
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
            message=f"Fetched and merged FX rates for {len(set(fetched_pairs))} pairs.",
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


def _rows_by_instrument(frame: pd.DataFrame) -> Callable[[str], pd.DataFrame]:
    """Index ``frame`` by ``etf_id`` once; the lookup returns the rows a per-instrument ``etf_id`` mask selects, in order."""

    if "etf_id" not in frame.columns:
        return lambda _instrument_id: frame.iloc[0:0]
    positions = frame.groupby(frame["etf_id"].astype(str).to_numpy(), sort=False).indices
    empty = frame.iloc[0:0]
    return lambda instrument_id: frame.iloc[positions[instrument_id]] if instrument_id in positions else empty


def _merge_incremental_price_result(
    provider: YFinanceProvider,
    window_result: ProviderResult,
    *,
    stored: pd.DataFrame,
    expected_ids: tuple[str, ...] | None,
    window_start: date,
    start_date: date,
    end_date: date,
) -> tuple[ProviderResult, tuple[str, ...], pd.DataFrame | None]:
    if window_result.data is None or "etf_id" not in window_result.data.columns:
        carried = _carry_forward_failed_instruments(window_result, expected_ids=expected_ids, stored=stored)
        partial_missing = tuple(getattr(carried, "missing_ids", ()))
        if partial_missing and carried.data is not None:
            carried = dataclasses.replace(carried, status="ok")
        return carried, partial_missing, None

    window_data = window_result.data.copy()
    window_data["date"] = _normalised_price_dates(window_data)
    window_ids = set(window_data["etf_id"].astype(str))
    not_returned_ids = tuple(sorted(set(expected_ids or ()) - window_ids))

    # Build carry-forward message/missing_ids without allocating a full carried DataFrame copy.
    stored_id_series = stored["etf_id"].astype(str) if "etf_id" in stored.columns else pd.Series([], index=stored.index, dtype=object)
    stored_ids = set(stored_id_series.unique())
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

    stored_dates = _normalised_price_dates(stored) if "date" in stored.columns else pd.Series(pd.NaT, index=stored.index, dtype=object)
    stored_positions = stored.groupby(stored_id_series.to_numpy(), sort=False).indices if "etf_id" in stored.columns else {}
    window_rows = _rows_by_instrument(window_data)

    incremental_ids: list[str] = []
    full_ids: list[str] = []
    full_reason_counts = {"no overlap": 0, "adjusted mismatch": 0, "currency mismatch": 0}
    for instrument_id in sorted(window_ids):
        pos = stored_positions.get(instrument_id)
        old_rows = stored.iloc[pos] if pos is not None else stored.iloc[0:0]
        new_rows = window_rows(instrument_id)
        full_reason = _incremental_full_reason(old_rows, new_rows)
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

    short_ids = _short_refetch_ids(stored, full_data)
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

    # Single boolean mask over `stored` avoids per-instrument copies and multi-GiB peak duplication.
    keep_mask = np.ones(len(stored), dtype=bool)
    for instrument_id in succeeded_full_ids:
        pos = stored_positions.get(instrument_id)
        if pos is not None:
            keep_mask[pos] = False
    stored_dates_arr = stored_dates.to_numpy()
    for instrument_id in incremental_ids:
        pos = stored_positions.get(instrument_id)
        if pos is None:
            continue
        new_dates = set(_normalised_price_dates(window_rows(instrument_id)).dropna())
        if not new_dates:
            continue
        for idx in pos:
            d = stored_dates_arr[idx]
            if d is not None and not pd.isna(d) and d >= window_start and d in new_dates:
                keep_mask[idx] = False

    del stored_positions, stored_id_series, stored_dates_arr

    parts: list[pd.DataFrame] = []
    if len(stored) > 0 and keep_mask.any():
        kept_stored = stored.iloc[np.flatnonzero(keep_mask)]
        if "date" in kept_stored.columns:
            kept_stored = kept_stored.assign(date=stored_dates.iloc[np.flatnonzero(keep_mask)])
        parts.append(kept_stored)
    del stored_dates, keep_mask
    if incremental_ids:
        inc_set = set(incremental_ids)
        inc_window = window_data.loc[window_data["etf_id"].astype(str).isin(inc_set)]
        if not inc_window.empty:
            parts.append(inc_window)
    if not full_data.empty:
        parts.append(full_data)

    del window_data, full_data
    merged = pd.concat(parts, ignore_index=True) if parts else window_result.data.iloc[0:0].copy()
    del parts
    gc.collect()
    if "date" in merged.columns:
        # Stored bars older than the fetch span are kept: the merge never cuts history (D1).
        merged["date"] = _normalised_price_dates(merged)
    if {"etf_id", "date"}.issubset(merged.columns):
        merged = merged.sort_values(["etf_id", "date"], kind="mergesort", na_position="last").reset_index(drop=True)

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
    metadata = window_result.metadata  # the one caller hashes the frame it commits, just before the commit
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
    return result, missing_after_full, full_quarantined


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
        prices = load_prices(config=self.config, columns=["etf_id"])  # T-J11b (X-18): only emptiness is read
        self.last_operation_succeeded = not prices.empty
        self.last_operation_status = "available" if self.last_operation_succeeded else "unavailable"
        self.last_operation_reason = str(prices.attrs.get("reason", "")) if prices.empty else ""

    def load_prices(self, etf_ids: list[str] | None = None, start: date | None = None, end: date | None = None) -> pd.DataFrame:
        prices = load_prices(config=self.config)
        if etf_ids:
            prices = prices[prices["etf_id"].isin(etf_ids)]
        prices["date"] = pd.to_datetime(prices["date"]).dt.date
        if start:
            prices = prices[prices["date"] >= start]
        if end:
            prices = prices[prices["date"] <= end]
        return prices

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
        """``years=None`` fetches the maximum history, and every FX pair from the same start."""

        self.last_operation_succeeded = False
        end_date = date.today()
        start_date = _history_start(end_date, years)
        provider = YFinanceProvider.from_config(self.config)
        messages: list[str] = []
        incremental_window_start: date | None = None
        symbol_map = getattr(provider, "_symbol_map", None)
        expected_ids = tuple(symbol_map([])) if callable(symbol_map) else None
        staging_path = ROOT / "data" / "staging" / f"prices_{end_date.isoformat()}.parquet"
        staged = _read_staged_prices(staging_path, start_date=start_date, incremental=incremental)
        if staged is None:
            if incremental:
                stored_dates_only = _read_clean_price_columns(("date",))
                if not stored_dates_only.empty and "date" in stored_dates_only.columns:
                    valid_dates = _normalised_price_dates(stored_dates_only).dropna()
                    if not valid_dates.empty:
                        latest_stored_date = max(valid_dates)
                        incremental_window_start = max(
                            start_date,
                            latest_stored_date - timedelta(days=INCREMENTAL_OVERLAP_DAYS),
                        )
                stored_dates_only = None
            result = provider.fetch_prices([], incremental_window_start or start_date, end_date)
            fetched_at = datetime.now(timezone.utc).isoformat()
        # Merge-with-stored and commit are one critical section: two concurrent partial refreshes
        # must not both start from the same stored snapshot and overwrite each other's rows.
        with _PRICE_REFRESH_LOCK:
            if staged is not None:
                # The batch extends only the store it was built on: check and merge it under the lock.
                unchanged = staged.attrs["staging"]["store_sha256"] == _price_store_digest()
                staged_result = _staged_price_result(staged, expected_ids) if unchanged else None
                if staged_result is None:
                    staged = None
                    result = provider.fetch_prices([], start_date, end_date)
                    fetched_at = datetime.now(timezone.utc).isoformat()
                else:
                    result, fetched_at = staged_result
            from_staging = staged is not None
            staged = staged_result = None  # the batch now lives in `result`: hold no second copy of it
            if incremental_window_start is not None:
                stored = _read_clean_price_store()
                if stored.empty:
                    result = provider.fetch_prices([], start_date, end_date)
                    incremental_window_start = None
            fresh_result = result
            result, adjusted_quarantined = _quarantine_invalid_adjusted_close(result)
            if adjusted_quarantined is None and incremental_window_start is None:
                fresh_result = None  # read only to restore rejected ids (none here): hold no second copy of the batch
            full_quarantined = None
            # Set where the frame changes without a new checksum: then it is hashed once, just before the commit.
            stale_checksum = incremental_window_start is not None  # the merge keeps the window checksum
            if incremental_window_start is not None:
                result, partial_missing, full_quarantined = _merge_incremental_price_result(
                    provider,
                    result,
                    stored=stored,
                    expected_ids=expected_ids,
                    window_start=incremental_window_start,
                    start_date=start_date,
                    end_date=end_date,
                )
                stored = None
                gc.collect()
            if incremental_window_start is None:
                result = _carry_forward_failed_instruments(result, expected_ids=expected_ids)
                partial_missing = tuple(getattr(result, "missing_ids", ()))
                if partial_missing and result.data is not None:
                    result = dataclasses.replace(result, status="ok")  # fresh + stored rows are real data; success stays False
                result, short_kept = _keep_stored_coverage(result)
                if short_kept:
                    messages.append("Full refetch unavailable for: " + ", ".join(short_kept) + ".")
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
            stale_checksum = stale_checksum or quarantined is not None
            if rejected_ids:
                # Restore from the locked store, including history outside the incremental span.
                stored = _read_clean_price_store()
                stored_ids = set(stored["etf_id"].astype(str)) if "etf_id" in stored.columns else set()
                data = result.data
                restore_ids = rejected_ids if result.ok else stored_ids
                kept = stored.loc[stored["etf_id"].astype(str).isin(restore_ids)] if stored_ids else stored
                data = pd.concat([data, kept], ignore_index=True)
                result = dataclasses.replace(result, status="ok", data=data)
                stale_checksum = True
                wanted = set(expected_ids) if expected_ids is not None else set(_FAILED_SYMBOL.findall(str(fresh_result.message)))
                partial_missing = tuple(sorted(
                    set(partial_missing) | ((wanted | rejected_ids) - stored_ids - set(data["etf_id"].astype(str)))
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
            report = validate_prices(result.data, as_of_date=end_date, with_metadata=False)  # only its issues are read
            # Vendor OHLC glitches are quarantined row by row above, and a short history is a per-instrument
            # signal gate the snapshot re-applies; neither should block committing every other instrument.
            # The same holds for an instrument that got no new bar this run: its stored history is kept
            # unchanged and the downstream staleness gates exclude it. Stale new bars still block.
            commit_tolerated = {"insufficient_history"}
            stored_meta = _read_clean_price_columns(("etf_id", "date"))
            no_new_bar_ids = _ids_without_new_bar(result.data, stored_meta, as_of=end_date)
            stale_kept = sorted({
                str(issue.etf_id) for issue in report.issues
                if issue.severity == "block" and issue.code == "stale_data" and str(issue.etf_id) in no_new_bar_ids
            })
            # A new instrument (no stored rows) with only stale bars is left out: stale bars never enter the store.
            stored_ids = set(stored_meta["etf_id"].astype(str)) if "etf_id" in stored_meta.columns else set()
            stored_meta = None
            new_stale = sorted({
                str(issue.etf_id) for issue in report.issues
                if issue.severity == "block" and issue.code == "stale_data" and str(issue.etf_id) not in stored_ids
            })
            block_issues = [
                f"{issue.etf_id}: {issue.message}" for issue in report.issues
                if issue.severity == "block" and issue.code not in commit_tolerated
                and not (issue.code == "stale_data" and str(issue.etf_id) in stale_kept)
                and str(issue.etf_id) not in new_stale
            ]
            if new_stale:
                data = result.data.take(np.flatnonzero(~result.data["etf_id"].astype(str).isin(new_stale).to_numpy()))
                data.index = pd.RangeIndex(len(data))  # as reset_index(drop=True), without a second copy
                result = dataclasses.replace(result, data=data)  # free the old frame
                stale_checksum = True
                partial_missing = tuple(sorted(set(partial_missing) | set(new_stale)))
                messages.append("New instrument with only stale bars, not committed: " + ", ".join(new_stale) + ".")
                if result.data.empty:
                    block_issues.append("ALL: No price rows remain to commit.")
            if stale_kept:
                # A tolerated instrument commits exactly its stored rows: read only those instruments, not all 21M rows.
                tolerated = result.data["etf_id"].astype(str).isin(stale_kept)
                kept = _read_clean_price_subset(stale_kept)
                kept = kept.assign(date=_normalised_price_dates(kept))
                data = result.data.loc[~tolerated]
                result = dataclasses.replace(result, data=None)  # free the full frame before the concat copy
                data = pd.concat([data, kept], ignore_index=True)
                result = dataclasses.replace(result, data=data)
                stale_checksum = True
            gc.collect()
            if block_issues and not from_staging and not result.data.empty:
                # A blocked batch is kept: the next refresh for the same end date validates it again without fetching.
                try:
                    _stage_prices(
                        staging_path, result.data, fetched_at=fetched_at, missing_ids=partial_missing,
                        start_date=start_date, incremental=incremental_window_start is not None,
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
            if stale_checksum and result.metadata:
                result = dataclasses.replace(
                    result, metadata=dataclasses.replace(result.metadata, checksum=sha256_dataframe(result.data))
                )
            with publication_scope(publish_guard):
                commit_result = commit_price_import(result)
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
                    prices=result.data,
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

        from etf_cockpit.data.etf_e1_fetch import fetch_etf_e1_reference_data

        if provider is None:
            provider = YFinanceProvider.from_config(self.config)
        messages: list[str] = []
        context = self._reference_context()
        reference_results, source_messages = fetch_etf_e1_reference_data(
            self.config, provider, checkpoint=lambda: _cancellation_checkpoint(publish_guard)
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
        prices = load_prices(config=self.config)
        if not prices.empty:
            # Bind to the enabled universe, exactly like the snapshot and score consumers do.
            prices = prices[prices["etf_id"].astype(str).isin(set(self.config.universe.enabled_ids))]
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

        restored = pd.read_parquet(rollback.compatibility_path)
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
    stored: pd.DataFrame | None = None,
) -> ProviderResult:
    """One instrument the provider could not return must not block every other refresh.

    The price store is replaced on commit, so the instruments missing from a partial fetch keep
    their stored history unchanged (they turn stale and the staleness gate reports them) instead
    of being dropped. Nothing is filled or estimated. A configured instrument with neither fresh
    nor stored prices makes the result a `PartialProviderResult` (status unavailable), never ok."""

    if result.ok or result.data is None or result.data.empty:
        return result
    path = clean_path or CLEAN_DIR / "prices.parquet"
    fetched = set(result.data["etf_id"].astype(str))
    if stored is None:
        stored = pd.read_parquet(path) if path.is_file() else pd.DataFrame(columns=["etf_id"])
    stored_ids = set(stored["etf_id"].astype(str))
    kept = stored[~stored["etf_id"].astype(str).isin(fetched)]
    data = pd.concat([result.data, kept], ignore_index=True) if not kept.empty else result.data
    kept_ids = sorted(set(kept["etf_id"].astype(str)))
    wanted = set(expected_ids) if expected_ids is not None else set(_FAILED_SYMBOL.findall(str(result.message)))
    missing = tuple(sorted(wanted - fetched - stored_ids))
    message = (
        f"Downloaded fresh prices for {len(fetched)} instruments. Not refreshed, stored history kept: "
        + (", ".join(kept_ids) if kept_ids else "none (no stored history)")
        + ". Provider detail: "
        + str(result.message).replace("Partial refresh rejected; no incomplete Yahoo Finance price set was committed. ", "")
    )
    metadata = dataclasses.replace(result.metadata, checksum=sha256_dataframe(data)) if result.metadata else None
    if missing:
        return PartialProviderResult(
            result.provider_name,
            result.dataset_type,
            "unavailable",
            message + " No data at all for: " + ", ".join(missing) + ".",
            data,
            metadata,
            missing_ids=missing,
        )
    return ProviderResult(result.provider_name, result.dataset_type, "ok", message, data, metadata)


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
