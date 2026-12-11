from __future__ import annotations

from io import BytesIO
import dataclasses
import hashlib
import json
import shutil
from collections import deque
from collections.abc import Collection
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from etf_cockpit.core.atomic_io import (
    AtomicWriteRequest,
    atomic_write_bytes,
    atomic_write_group,
)
from etf_cockpit.core.paths import CLEAN_DIR, RAW_DIR, SNAPSHOTS_DIR
from etf_cockpit.core.workflow import PublicationScopeFactory, publication_scope
from etf_cockpit.core.types import DatasetMetadata
from etf_cockpit.data.duckdb_store import (
    PREVIOUS_PRICE_MANIFEST,
    PRICE_MANIFEST,
    PRICE_PARQUET,
    migrate_price_store_locked,
    price_id_column,
    price_manifest_path,
    price_manifest_payload,
    price_manifest_schema,
    price_months,
    price_store_schema,
    price_store_writer,
    read_price_manifest,
    require_price_dates,
    write_price_part,
)
from etf_cockpit.data.providers import ProviderResult


@dataclass(frozen=True)
class PriceImportCommit:
    raw_path: Path
    clean_path: Path
    compatibility_path: Path
    previous_snapshot_path: Path | None
    metadata_path: Path
    rows: int
    checksum: str


@dataclass(frozen=True)
class PriceImportRollback:
    restored_snapshot_path: Path
    current_snapshot_path: Path | None
    clean_path: Path
    compatibility_path: Path
    metadata_path: Path
    rows: int
    checksum: str


# Downloads that request actions (require_actions=True); universe_fetch promotes only staged rows whose actions its
# provider chain required (``_validated_stage``).
_ACTION_DOWNLOAD_PROVIDERS = frozenset({"yfinance", "universe_fetch"})
_REVISION_COLUMNS = ("open", "high", "low", "close", "volume", "currency", "is_adjusted",
                     "dividends", "stock_splits", "capital_gains")
RECONSTRUCTED_PIT = "reconstructed"
_PART_WRITERS = 4  # month parts serialised, hashed, written and checked at the same time (pyarrow frees the GIL)


def stamp_price_availability(
    stored: pd.DataFrame | None, incoming: pd.DataFrame, *, retrieved_at: datetime,
    stored_before: pd.DataFrame | None = None, incoming_before: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Per-bar ``ingested_at``, ``known_at``, ``available_at`` and ``actions_evidenced`` (SDD contract C1).

    Key (``etf_id``, else ``instrument_id``; session). A new or revised bar gets ``retrieved_at``; a new bar is
    available at min(session 23:59:59 UTC, ``retrieved_at``), a revised bar at ``retrieved_at``. An unchanged bar
    takes the incoming values and keeps its stored stamps, except that an incoming ``actions_evidenced`` True (only an
    action-requesting fetch sets it) heals a stored False. A stored ``ingested_at`` without ``known_at`` gives
    ``known_at := ingested_at``; a bar with no stamps stays unstamped. ``stored_before``/``incoming_before``
    (``id``, ``date``, ``adjusted_close``): the last bar per instrument before these rows, so that the rows of one
    month get the session returns of the whole store.
    """

    return _with_stamps(incoming, _stamps(stored, incoming, retrieved_at, stored_before, incoming_before))


def _stamps(
    stored: pd.DataFrame | None, incoming: pd.DataFrame, retrieved_at: datetime, stored_before: pd.DataFrame | None,
    incoming_before: pd.DataFrame | None,
) -> dict[str, pd.Series]:
    """The stamp columns ``stamp_price_availability`` gives ``incoming``, in its row order."""

    now = pd.Timestamp(retrieved_at).tz_convert("UTC").as_unit("ns")  # the stored stamps' unit: copies stay exact
    new = incoming.copy(deep=False)  # read only: a positional index without copying the data
    new.index = pd.RangeIndex(len(new))
    new_keys = _keys(new)
    close = _session_close(pd.Series(new_keys.get_level_values(1).to_numpy(), index=new.index))
    stamps = {"ingested_at": pd.Series(now, index=new.index), "known_at": pd.Series(now, index=new.index),
              "available_at": close.where(close < now, now), "actions_evidenced": _true(new, "actions_evidenced")}
    if stored is not None and not stored.empty:
        old = stored.copy(deep=False)  # read only: a positional index without copying the data
        old.index = pd.RangeIndex(len(old))
        old_keys = _keys(old)
        kept_stamps = _stored_stamps(old)
        lookup = pd.Series(old.index, index=old_keys)
        position = lookup[~lookup.index.duplicated(keep="last")].reindex(new_keys)
        rows, at = np.flatnonzero(position.notna().to_numpy()), position.dropna().astype(int).to_numpy()
        changed = np.zeros(len(rows), dtype=bool)
        for column in (name for name in _REVISION_COLUMNS if name in new and name in old):
            changed |= _differs(new[column].iloc[rows], old[column].iloc[at], rtol=1e-9)
        if "adjusted_close" in new and "adjusted_close" in old:
            (new_gross, new_prev), (old_gross, old_prev) = (_session_gross(new, new_keys, incoming_before),
                                                             _session_gross(old, old_keys, stored_before))
            changed |= (new_prev.iloc[rows].to_numpy() & old_prev.iloc[at].to_numpy()
                        & _differs(new_gross.iloc[rows], old_gross.iloc[at], rtol=1e-6))
        stamps["available_at"].iloc[rows[changed]] = now
        incoming_evidence = stamps["actions_evidenced"].to_numpy(copy=True)
        for name, values in kept_stamps.items():
            stamps[name].iloc[rows[~changed]] = values.array[at[~changed]]  # no Timestamp object per row
        stamps["actions_evidenced"] |= incoming_evidence  # the same bar with its actions from this fetch is evidenced
    return stamps


def _stored_stamps(stored: pd.DataFrame) -> dict[str, pd.Series]:
    """The stamps an unchanged stored bar keeps: a ``known_at`` gap takes ``ingested_at``."""

    ingested = _utc(stored, "ingested_at")
    return {"ingested_at": ingested, "known_at": _utc(stored, "known_at").fillna(ingested),
            "available_at": _utc(stored, "available_at"), "actions_evidenced": _true(stored, "actions_evidenced")}


def _with_stamps(frame: pd.DataFrame, stamps: dict[str, pd.Series]) -> pd.DataFrame:
    out = frame.copy(deep=False)  # the stamp columns are replaced, never written in place
    for name, values in stamps.items():
        # An all-NaT (or empty) column keeps the dtype pandas inferred from objects before: no zone (object if empty).
        out[name] = values.array if values.notna().any() else values.to_numpy()
    return out


def reconstructed_price_availability(prices: pd.DataFrame) -> pd.DataFrame:
    """The one reconstructed PIT rule for historical replay (owner decision OD-1 = b; ADR-0003).

    Read time only: returns a shallow copy whose stamp columns are replaced, never written in place, so the stored fetch
    stamps stay. Every fetched bar counts as known and available at its session close (23:59:59 UTC) with its values as
    fetched (adjusted), also when its stamp is empty or has no timezone; an earlier stored stamp (a live fetch) stays.
    Every row gets ``pit_basis = "reconstructed"``. Replay readers only; live readers keep the stored stamps.
    """

    out = prices.copy(deep=False)  # no second copy of every column: the replaced columns are new arrays
    close = _session_close(pd.to_datetime(out["date"], errors="coerce").dt.normalize())
    for column in ("known_at", "available_at"):
        if column in out:
            stamp = _aware_utc(out[column])
            out[column] = stamp.where(stamp.le(close), close)
    out["pit_basis"] = RECONSTRUCTED_PIT
    return out


def _session_close(sessions: pd.Series) -> pd.Series:
    """The daily-bar availability proxy: session date 23:59:59 UTC."""

    return sessions.dt.tz_localize("UTC") + pd.Timedelta(hours=23, minutes=59, seconds=59)


def _aware_utc(values: pd.Series) -> pd.Series:
    """UTC stamps; an unparseable or tz-naive value is NaT (it states no usable knowledge time)."""

    if isinstance(values.dtype, pd.DatetimeTZDtype):
        return values.dt.tz_convert("UTC")
    if pd.api.types.is_datetime64_dtype(values):
        return pd.Series(pd.NaT, index=values.index, dtype="datetime64[ns, UTC]")

    def parse(value):
        try:
            stamp = pd.Timestamp(value)
        except (TypeError, ValueError):
            return pd.NaT
        return stamp.tz_convert("UTC") if not pd.isna(stamp) and stamp.tzinfo is not None else pd.NaT

    return pd.to_datetime(values.map(parse), utc=True)


def _keys(frame: pd.DataFrame) -> pd.MultiIndex:
    """(instrument, session) per row; the import path accepts ``etf_id`` or ``instrument_id``."""

    column = next((name for name in ("etf_id", "instrument_id") if name in frame), None)
    if column is None:
        raise ValueError("Price rows need an etf_id or instrument_id column for per-bar stamps.")
    sessions = pd.to_datetime(frame["date"], cache=False).dt.normalize()  # no Timestamp object per row
    return pd.MultiIndex.from_arrays([frame[column].astype(str), sessions])


def _utc(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame:
        return pd.Series(pd.NaT, index=frame.index, dtype="datetime64[ns, UTC]")
    return pd.to_datetime(frame[column], errors="coerce", utc=True, cache=False)  # no Timestamp per row of a month


def _true(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame:
        return pd.Series(False, index=frame.index)
    values = frame[column]
    if pd.api.types.is_bool_dtype(values):
        return values.fillna(False).astype(bool)
    # Mixed or text values: only a real boolean True counts.
    return values.map(lambda value: isinstance(value, (bool, np.bool_)) and bool(value)).astype(bool)


def _differs(new: pd.Series, old: pd.Series, *, rtol: float) -> np.ndarray:
    """Value inequality: numbers within ``rtol`` are equal; NaN equals NaN and differs from a number."""

    new, old = new.reset_index(drop=True), old.reset_index(drop=True)
    if pd.api.types.is_numeric_dtype(new) and pd.api.types.is_numeric_dtype(old):
        return ~np.isclose(new.to_numpy(float), old.to_numpy(float), rtol=rtol, atol=0.0, equal_nan=True)
    return ~((new == old) | (new.isna() & old.isna())).to_numpy()


def _session_gross(
    frame: pd.DataFrame, keys: pd.MultiIndex, before: pd.DataFrame | None = None,
) -> tuple[pd.Series, pd.Series]:
    """One-session gross return of ``adjusted_close`` per row, and whether the row has a previous session."""

    ordered = pd.DataFrame({"id": keys.get_level_values(0).to_numpy(), "session": keys.get_level_values(1).to_numpy(),
                            "adjusted": pd.to_numeric(frame["adjusted_close"], errors="coerce").to_numpy()},
                           index=frame.index)
    if before is not None and not before.empty:  # earlier sessions, at negative positions: dropped from the result
        context = pd.DataFrame({"id": before["id"].to_numpy(), "session": before["date"].to_numpy(),
                                "adjusted": pd.to_numeric(before["adjusted_close"], errors="coerce").to_numpy()},
                               index=pd.RangeIndex(-len(before), 0))
        ordered = pd.concat([context, ordered])
    ordered = ordered.sort_values(["id", "session"], kind="stable")
    previous = ordered["id"].eq(ordered["id"].shift(1))  # the row before is the same instrument's (no groupby)
    gross = ordered["adjusted"] / ordered["adjusted"].shift(1).where(previous)
    return gross.sort_index().loc[frame.index], previous.sort_index().loc[frame.index]


def commit_price_import(
    result: ProviderResult,
    *,
    clean_path: Path = CLEAN_DIR / "prices.parquet",
    compatibility_path: Path = PRICE_PARQUET,
    raw_dir: Path = RAW_DIR / "prices",
    snapshots_dir: Path = SNAPSHOTS_DIR / "prices",
    replace_ids: Collection[str] | None = None,
) -> PriceImportCommit:
    """Commit prices to the month store of ``compatibility_path`` (``price_manifest_path``), one month at a time.

    ``replace_ids`` None: ``result.data`` is the complete new store; months it lacks are removed. Otherwise a delta:
    the stored rows of the instruments in ``replace_ids`` are replaced by their incoming rows, other incoming rows
    upsert by (instrument, session) and every other stored row stays. Stamps as ``stamp_price_availability`` over the
    whole store. Only a month whose bytes change gets a new part; the manifest group write (metadata, previous
    manifest, manifest) is the commit point. A commit that changes no part writes only its raw copy and metadata
    record: no new generation, nothing deleted. The manifest records the one store schema (``price_store_schema``
    of the stored, the incoming and the written schemas). A single-file store at ``clean_path`` is first migrated (once).
    ``clean_path`` returns the manifest; ``previous_snapshot_path`` the previous manifest; ``raw_path`` the source
    file copy, else ``result.data`` as received; ``checksum`` the store digest. One writer at a time
    (``price_store_writer``); a row without a valid date raises ``ValueError`` before anything is written.
    """

    if not result.ok or result.data is None:
        raise ValueError("Cannot commit a provider result that did not load data.")

    incoming = result.data  # read only: no copy
    require_price_dates(incoming["date"])
    with price_store_writer(compatibility_path):
        return _commit_locked(result, incoming, clean_path, compatibility_path, raw_dir, snapshots_dir, replace_ids)


def _commit_locked(
    result: ProviderResult, incoming: pd.DataFrame, clean_path: Path, compatibility_path: Path, raw_dir: Path,
    snapshots_dir: Path, replace_ids: Collection[str] | None,
) -> PriceImportCommit:
    migrate_price_store_locked(clean_path, compatibility_path)
    manifest_path = price_manifest_path(compatibility_path)
    current = read_price_manifest(compatibility_path)
    generation = (json.loads(current)["generation"] if current else 0) + 1
    now = datetime.now(timezone.utc)
    # C1: only a download that asked for actions is action evidence; a local file never is.
    claimed = incoming if result.provider_name in _ACTION_DOWNLOAD_PROVIDERS else incoming.assign(actions_evidenced=False)
    stored = json.loads(current)["months"] if current else {}
    with ThreadPoolExecutor(max_workers=_PART_WRITERS) as pool:  # a failure waits for the parts being written
        months = _commit_months(claimed, stored, manifest_path.parent, generation, now, replace_ids, pool)
    changed = current is None or months != stored  # no part changed: no new generation, the rollback target stays
    if changed:
        written = [entry for month, entry in months.items() if stored.get(month) != entry]
        schema = price_store_schema(
            *([price_manifest_schema(current)] if current else []),
            pa.Schema.from_pandas(stamp_price_availability(None, claimed.iloc[0:0], retrieved_at=now), preserve_index=False),
            *(pq.read_schema(manifest_path.parent / entry["file"]) for entry in written),
        )
        manifest = price_manifest_payload(generation, months, schema=schema)
    else:
        generation, manifest = generation - 1, current
    checksum, rows = json.loads(manifest)["digest"], json.loads(manifest)["rows"]
    metadata = dataclasses.replace(result.metadata, checksum=checksum) if result.metadata else None
    timestamp = now.strftime("%Y%m%dT%H%M%S%fZ")
    raw_dir.mkdir(parents=True, exist_ok=True)
    snapshots_dir.mkdir(parents=True, exist_ok=True)

    raw_path = _store_raw_import(result, incoming, raw_dir, timestamp)
    previous_path = manifest_path.with_name(PREVIOUS_PRICE_MANIFEST)
    previous_path = previous_path if (current if changed else previous_path.is_file()) else None

    metadata_path = snapshots_dir / f"{timestamp}_{checksum[:12]}_prices_metadata.json"
    metadata_payload = json.dumps(
        {
            "dataset_type": result.dataset_type,
            "provider_name": result.provider_name,
            "message": result.message,
            "rows": rows,
            "checksum": checksum,
            "generation": generation,
            "replace_ids": None if replace_ids is None else sorted(map(str, replace_ids)),
            "raw_path": str(raw_path),
            "clean_path": str(manifest_path),
            "compatibility_path": str(compatibility_path),
            "previous_snapshot_path": str(previous_path) if previous_path else None,
            "metadata": _metadata_to_json(metadata),
        },
        indent=2,
        sort_keys=True,
    ).encode("utf-8")
    if not changed:  # the run keeps its metadata record; the manifests and every part stay as they are
        atomic_write_bytes(metadata_path, metadata_payload, _json_validator)
    else:
        # Metadata and manifest are one atomic group: prices are never visible without their metadata.
        atomic_write_group((
            AtomicWriteRequest(metadata_path, metadata_payload, _json_validator),
            *((AtomicWriteRequest(previous_path, current, _json_validator),) if previous_path else ()),
            AtomicWriteRequest(manifest_path, manifest, _json_validator),
        ))
        _remove_unreferenced_parts(manifest_path.parent)
    return PriceImportCommit(
        raw_path=raw_path,
        clean_path=manifest_path,
        compatibility_path=compatibility_path,
        previous_snapshot_path=previous_path,
        metadata_path=metadata_path,
        rows=rows,
        checksum=checksum,
    )


def _commit_months(
    incoming: pd.DataFrame, stored: dict[str, dict], directory: Path, generation: int, now: datetime,
    replace_ids: Collection[str] | None, pool: ThreadPoolExecutor,
) -> dict[str, dict]:
    """The new manifest months; holds the incoming rows plus one month at a time, and the months of up to
    ``_PART_WRITERS`` parts that ``pool`` writes meanwhile (a part's bytes depend on its month alone).

    Months from the first changed one on are visited in order, carrying the last bar per instrument of the old and
    the new store (``stored_before``/``incoming_before``); an untouched month there is read for those bars only, unless
    the carried bars of its instruments differ (a revised or new earlier bar changes their first session return): then
    it is restamped like a touched month. Before the first changed month both stores are equal: a bar needed from
    there is read back month by month.
    """

    id_column = price_id_column(incoming.columns)
    by_month = incoming.groupby(price_months(incoming["date"]), sort=True).indices
    replaced = None if replace_ids is None else set(map(str, replace_ids))
    if replaced is None:
        touched = set(by_month) | set(stored)
    else:
        touched = set(by_month) | {month for month, entry in stored.items() if replaced and pq.read_table(
            directory / entry["file"], columns=[id_column], filters=[(id_column, "in", sorted(replaced))]).num_rows}
    first = min(touched, default=None)
    months = {month: entry for month, entry in stored.items() if first is None or month < first}
    earlier = sorted(months, reverse=True)
    old_last = new_last = None
    searched: set[str] = set()
    writing: deque[Future] = deque()
    for month in sorted(month for month in set(stored) | set(by_month) if first is not None and month >= first):
        entry = stored.get(month)
        if month not in touched:  # delta: unchanged month, only its last bars
            bars = pq.read_table(directory / entry["file"], columns=[id_column, "date", "adjusted_close"]).to_pandas()
            if not _changed_bars(old_last, new_last) & set(bars[id_column].astype(str)):
                last = _last_bars(bars, id_column)
                old_last, new_last, months[month] = _later(old_last, last), _later(new_last, last), entry
                continue
        old = pd.read_parquet(directory / entry["file"]) if entry else None
        rows = by_month.get(month)
        new = incoming.iloc[rows] if rows is not None else incoming.iloc[0:0]
        if replaced is None and rows is None:  # whole store: a month it lacks is removed
            old_last = _later(old_last, _last_bars(old, id_column))
            continue
        mine, passed, affected = old, None, None
        if replaced is not None and old is not None:
            # Only the instruments of the delta and those with a changed earlier bar can change: the stored rows of
            # every other instrument pass through with the stamps an unchanged bar keeps.
            affected = replaced | set(new[id_column].astype(str)) | _changed_bars(old_last, new_last)
            ours = old[id_column].astype(str).isin(affected).to_numpy()
            mine, passed = old[ours], old[~ours]
            keep = ~mine[id_column].astype(str).isin(replaced) & ~_keys(mine).isin(_keys(new))
            new = pd.concat([mine[keep], new], ignore_index=True)
            missing = (set(mine[id_column].astype(str)) & set(new[id_column].astype(str))) - replaced - searched
            missing -= set() if old_last is None else set(old_last["id"])
            if missing:
                searched |= missing
                found = _bars_before(directory, stored, earlier, id_column, missing)
                old_last, new_last = _later(found, old_last), _later(found, new_last)  # found bars are older
        stamps = _stamps(mine, new, now, _of(old_last, affected), _of(new_last, affected))
        last = _last_bars(old, id_column)
        old_last = _later(old_last, last)
        if passed is not None and last is not None:  # a passed instrument's last bar is its stored one
            new_last = _later(new_last, last[~last["id"].isin(affected)])
        new_last = _later(new_last, _last_bars(new, id_column))
        if passed is not None:
            kept = _stored_stamps(passed)
            stamps = {name: pd.concat([kept[name].astype(values.dtype), values], ignore_index=True)
                      for name, values in stamps.items()}
            new = pd.concat([passed, new], ignore_index=True)
        stamped = _with_stamps(new, stamps)
        if stamped.empty:
            continue
        while len(writing) >= _PART_WRITERS:  # bounded memory; a failed write stops the commit here
            writing.popleft().result()
        writing.append(pool.submit(write_price_part, directory, month, generation, stamped, unchanged=entry))
        months[month] = writing[-1]
    return {month: entry.result() if isinstance(entry, Future) else entry for month, entry in months.items()}


def _changed_bars(old: pd.DataFrame | None, new: pd.DataFrame | None) -> set[str]:
    """The instruments whose carried last bar (session and adjusted close) differs in the old and the new store."""

    none = pd.DataFrame({"id": pd.Series(dtype=object), "date": pd.Series(dtype="datetime64[ns]"),
                         "adjusted_close": pd.Series(dtype=float)})
    both = (none if old is None else old).merge(none if new is None else new, on="id", how="outer", indicator=True)
    differs = (both["_merge"].ne("both").to_numpy() | both["date_x"].ne(both["date_y"]).to_numpy()
               | _differs(both["adjusted_close_x"], both["adjusted_close_y"], rtol=0.0))
    return set(both.loc[differs, "id"])


def _of(bars: pd.DataFrame | None, ids: set[str] | None) -> pd.DataFrame | None:
    """The carried bars of ``ids`` (None: all)."""

    return bars if bars is None or ids is None else bars[bars["id"].isin(ids)]


def _last_bars(frame: pd.DataFrame | None, id_column: str) -> pd.DataFrame | None:
    """The last bar (``id``, session ``date``, ``adjusted_close``) per instrument, in ``_session_gross`` order."""

    if frame is None or frame.empty or "adjusted_close" not in frame:
        return None
    bars = pd.DataFrame({"id": frame[id_column].astype(str).to_numpy(),
                         "date": pd.to_datetime(frame["date"], cache=False).dt.normalize().to_numpy(),
                         "adjusted_close": frame["adjusted_close"].to_numpy()})
    bars = bars.sort_values(["id", "date"], kind="stable")
    return bars[bars["id"].ne(bars["id"].shift(-1)).to_numpy()]  # each instrument's last row (no groupby)


def _later(last: pd.DataFrame | None, newer: pd.DataFrame | None) -> pd.DataFrame | None:
    if newer is None or last is None:
        return last if newer is None else newer
    return pd.concat([last[~last["id"].isin(newer["id"])], newer], ignore_index=True)


def _bars_before(directory: Path, stored: dict[str, dict], earlier: list[str], id_column: str,
                 ids: set[str]) -> pd.DataFrame | None:
    """The last stored bar of each of ``ids`` in the months ``earlier`` (newest first), read until all are found."""

    found, missing = None, set(ids)
    for month in earlier:
        if not missing:
            break
        part = pq.read_table(directory / stored[month]["file"], columns=[id_column, "date", "adjusted_close"],
                             filters=[(id_column, "in", sorted(missing))]).to_pandas()
        last = _last_bars(part, id_column)
        if last is not None:
            found, missing = _later(last, found), missing - set(last["id"])
    return found


def _remove_unreferenced_parts(directory: Path) -> None:
    """Delete parts no kept manifest lists; a file still open (Windows) stays until the next commit."""

    kept = {entry["file"] for name in (PRICE_MANIFEST, PREVIOUS_PRICE_MANIFEST) if (directory / name).is_file()
            for entry in json.loads((directory / name).read_bytes())["months"].values()}
    for part in directory.glob("*.parquet"):
        if part.name not in kept:
            try:
                part.unlink()
            except OSError:
                pass


def rollback_latest_price_import(
    *,
    clean_path: Path = CLEAN_DIR / "prices.parquet",
    compatibility_path: Path = PRICE_PARQUET,
    snapshots_dir: Path = SNAPSHOTS_DIR / "prices",
    publish_guard: PublicationScopeFactory | None = None,
) -> PriceImportRollback:
    """Swap the manifest and the previous manifest: the previous generation's parts are still on disk, so no data is
    copied and the restored bars keep their own stamps. A second rollback swaps back. ``restored_snapshot_path`` and
    ``clean_path`` return the manifest (now the restored generation, under a new generation number),
    ``current_snapshot_path`` the previous manifest (now the replaced generation), ``checksum`` the store digest.
    """

    manifest_path = price_manifest_path(compatibility_path)
    previous_path = manifest_path.with_name(PREVIOUS_PRICE_MANIFEST)
    if not previous_path.is_file():
        raise FileNotFoundError("No previous clean price snapshot is available to roll back.")

    with publication_scope(publish_guard), price_store_writer(compatibility_path):
        current = read_price_manifest(compatibility_path)
        previous = json.loads(previous_path.read_bytes())
        manifest = price_manifest_payload(json.loads(current)["generation"] + 1, previous["months"],
                                          schema=price_manifest_schema(previous_path.read_bytes()))
        checksum, rows = json.loads(manifest)["digest"], json.loads(manifest)["rows"]
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        snapshots_dir.mkdir(parents=True, exist_ok=True)
        metadata_path = snapshots_dir / f"{timestamp}_{checksum[:12]}_prices_rollback.json"
        metadata_payload = json.dumps(
            {
                "dataset_type": "prices",
                "operation": "rollback_latest_price_import",
                "rows": rows,
                "checksum": checksum,
                "restored_generation": previous["generation"],
                "replaced_generation": json.loads(current)["generation"],
                "restored_snapshot_path": str(manifest_path),
                "current_snapshot_path": str(previous_path),
                "clean_path": str(manifest_path),
                "compatibility_path": str(compatibility_path),
            },
            indent=2,
            sort_keys=True,
        ).encode("utf-8")
        atomic_write_group((
            AtomicWriteRequest(metadata_path, metadata_payload, _json_validator),
            AtomicWriteRequest(manifest_path, manifest, _json_validator),
            AtomicWriteRequest(previous_path, current, _json_validator),
        ))
    return PriceImportRollback(
        restored_snapshot_path=manifest_path,
        current_snapshot_path=previous_path,
        clean_path=manifest_path,
        compatibility_path=compatibility_path,
        metadata_path=metadata_path,
        rows=rows,
        checksum=checksum,
    )


def _store_raw_import(
    result: ProviderResult,
    frame: pd.DataFrame,
    raw_dir: Path,
    timestamp: str,
) -> Path:
    # The raw file name carries a hash of the bytes written, not of the stamped store.
    source_path = _source_path(result.metadata)
    if source_path and source_path.exists() and source_path.is_file():
        payload = source_path.read_bytes()
        raw_path = raw_dir / f"{timestamp}_{hashlib.sha256(payload).hexdigest()[:12]}_{source_path.name}"
        atomic_write_bytes(raw_path, payload, validator=lambda _: None)
        return raw_path

    payload = _parquet_bytes(frame)
    raw_path = raw_dir / f"{timestamp}_{hashlib.sha256(payload).hexdigest()[:12]}_prices.parquet"
    atomic_write_bytes(raw_path, payload, validator=_parquet_validator(len(frame)))
    return raw_path


def _parquet_bytes(frame: pd.DataFrame) -> bytes:
    output = BytesIO()
    stored = frame.copy(deep=False)  # only the date column is replaced
    if "date" in stored.columns:
        stored["date"] = pd.to_datetime(stored["date"])
    stored.to_parquet(output, index=False)
    return output.getvalue()


def _parquet_validator(expected_rows: int):
    def validate(path: Path) -> None:
        # Decode every row group, one at a time: the same full read, without a second in-memory copy of the file.
        with pq.ParquetFile(path) as parquet:  # closed before the atomic rename (Windows)
            rows = sum(parquet.read_row_group(index).num_rows for index in range(parquet.num_row_groups))
        if rows != expected_rows:
            raise ValueError(f"parquet row validation failed for {path.name}")

    return validate


def _json_validator(path: Path) -> None:
    json.loads(path.read_text(encoding="utf-8"))


def _snapshot_existing_clean(clean_path: Path, snapshots_dir: Path, timestamp: str) -> Path | None:
    if not clean_path.exists():
        return None
    snapshot_path = snapshots_dir / f"{timestamp}_previous_{clean_path.name}"
    shutil.copy2(clean_path, snapshot_path)
    return snapshot_path


def _source_path(metadata: DatasetMetadata | None) -> Path | None:
    if metadata is None:
        return None
    try:
        return Path(metadata.provider_or_manual_source)
    except Exception:
        return None


def _metadata_to_json(metadata: DatasetMetadata | None) -> dict[str, object] | None:
    if metadata is None:
        return None
    return {
        "source_name": metadata.source_name,
        "source_type": metadata.source_type,
        "as_of_date": metadata.as_of_date.isoformat() if metadata.as_of_date else None,
        "ingested_at": metadata.ingested_at.isoformat() if metadata.ingested_at else None,
        "currency": metadata.currency,
        "timezone": metadata.timezone,
        "provider_or_manual_source": metadata.provider_or_manual_source,
        "checksum": metadata.checksum,
        "staleness_status": metadata.staleness_status,
        "age_days": metadata.age_days,
        "notes": metadata.notes,
    }
