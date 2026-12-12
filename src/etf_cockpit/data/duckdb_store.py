from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date
from functools import reduce
from io import BytesIO
from pathlib import Path
import hashlib
import json
import operator
import re
import shutil

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from etf_cockpit.core.atomic_io import AtomicWriteRequest, atomic_write_group, read_atomic_group, wait_for_atomic_group
from etf_cockpit.core.config import AppConfig, load_config
from etf_cockpit.core.file_guard import persistent_file_guard
from etf_cockpit.core.paths import FEATURES_DIR, PORTFOLIOS_DIR, VALIDATED_DIR
from etf_cockpit.core.workflow import PublicationScopeFactory, publication_scope
from etf_cockpit.core.versioning import current_settings_revision
from etf_cockpit.data.sample_data import ensure_sample_files
from etf_cockpit.data.validation import REQUIRED_HOLDINGS_COLUMNS, REQUIRED_PRICE_COLUMNS, validate_prices
from etf_cockpit.core.atomic_io import atomic_write_bytes, parquet_payload, validate_parquet_file

PRICE_PARQUET = VALIDATED_DIR / "prices" / "prices_daily.parquet"
FEATURE_PARQUET = FEATURES_DIR / "features_daily.parquet"
HOLDINGS_CSV = PORTFOLIOS_DIR / "current_holdings.csv"
SYNTHETIC_DISABLED_REASON = "no price data; synthetic sample data disabled"
SYNTHETIC_PRICE_SOURCES = frozenset({"synthetic_sample", "sample_generator"})
PRICE_MANIFEST = "manifest.json"
PREVIOUS_PRICE_MANIFEST = "manifest.previous.json"
PRICE_WRITER_GUARD = "writer.guard"
PRICE_WRITER_WAIT_SECONDS = 900.0  # a first migration of the whole store takes minutes
# Rows per row group of a part (sorted by instrument): an instrument filter skips the other groups by their statistics.
# Measured on a synthetic month of 90,300 rows and 4,300 instruments: 10,000 reads 1/9 of the bytes for one instrument.
PRICE_ROW_GROUP_ROWS = 10_000
_INDEX_BATCHES = 64  # price_store_index: batch facts held before they are combined
_STAMP_COLUMNS = ("ingested_at", "known_at", "available_at")


def price_manifest_path(path: Path = PRICE_PARQUET) -> Path:
    """The month store of the price path ``path``: the directory beside it; its manifest is the commit point.

    One immutable part file per calendar month of ``date`` (``<YYYY-MM>.<generation>.parquet``, rows sorted by
    instrument and date). The manifest lists per month the file, its rows and its sha256, plus the generation, the
    total rows and the store digest (sha256 of the ``"<month> <sha256>\\n"`` lines in month order).
    """

    return path.with_suffix("") / PRICE_MANIFEST


def read_price_manifest(path: Path = PRICE_PARQUET) -> bytes | None:
    """The committed manifest bytes of the month store of ``path``, or None when there is no month store."""

    manifest = price_manifest_path(path)
    if not manifest.is_file():
        return None
    wait_for_atomic_group(manifest)
    return manifest.read_bytes()


def price_manifest_payload(generation: int, months: Mapping[str, Mapping[str, object]], *, schema: pa.Schema) -> bytes:
    """``schema``: the one schema of the store (``price_store_schema``), as ``[name, Arrow type]`` pairs."""

    ordered = dict(sorted(months.items()))
    digest = hashlib.sha256("".join(f"{month} {entry['sha256']}\n" for month, entry in ordered.items()).encode("ascii"))
    pairs = [[field.name, str(field.type)] for field in schema]
    if _schema_of(pairs) != schema:
        raise ValueError(f"The price store cannot record these column types: {schema}")
    return json.dumps(
        {"generation": generation, "digest": digest.hexdigest(), "rows": sum(int(entry["rows"]) for entry in ordered.values()),
         "months": ordered, "schema": pairs},
        indent=2, sort_keys=True,
    ).encode("utf-8")


def price_store_schema(*schemas: pa.Schema) -> pa.Schema:
    """The one schema of the store: the union of ``schemas`` with the usual numeric promotion (int64 and double give
    double); ``date`` is a timestamp without a zone and a timestamp stamp column is ``timestamp[ns, tz=UTC]``."""

    def fixed(field: pa.Field) -> pa.Field:
        if field.name == "date":
            return field.with_type(pa.timestamp("ns"))
        if field.name in _STAMP_COLUMNS and (pa.types.is_timestamp(field.type) or pa.types.is_null(field.type)
                                             or pa.types.is_string(field.type) or pa.types.is_large_string(field.type)):
            return field.with_type(pa.timestamp("ns", tz="UTC"))
        return field

    return pa.unify_schemas([pa.schema([fixed(field) for field in schema]) for schema in schemas],
                            promote_options="permissive")


def price_manifest_schema(manifest: bytes) -> pa.Schema:
    """The store schema a manifest records."""

    return _schema_of(json.loads(manifest)["schema"])


def _schema_of(pairs: Sequence[Sequence[str]]) -> pa.Schema:
    def arrow_type(text: str) -> pa.DataType:
        zoned = re.fullmatch(r"timestamp\[(\w+), tz=(.+)\]", text)
        return pa.timestamp(zoned[1], tz=zoned[2]) if zoned else pa.type_for_alias(text)

    return pa.schema([(name, arrow_type(text)) for name, text in pairs])


def price_id_column(names: Collection[str]) -> str:
    column = next((name for name in ("etf_id", "instrument_id") if name in names), None)
    if column is None:
        raise ValueError("Price rows need an etf_id or instrument_id column.")
    return column


def price_months(dates: pd.Series) -> np.ndarray:
    """``YYYY-MM`` of each date."""

    stamps = pd.to_datetime(dates)
    codes, keys = pd.factorize(stamps.dt.year * 100 + stamps.dt.month, use_na_sentinel=False)
    names = np.array([f"{int(key) // 100:04d}-{int(key) % 100:02d}" for key in keys], dtype=object)
    return names[codes]


def require_price_dates(dates: pd.Series) -> None:
    """A row without a valid date cannot be stored: raise before anything is written."""

    missing = int(pd.to_datetime(dates, errors="coerce").isna().sum())
    if missing:
        raise ValueError(f"{missing} price rows have no valid date; rows without a date cannot be stored.")


@contextmanager
def price_store_writer(path: Path = PRICE_PARQUET) -> Iterator[None]:
    """The one writer of the month store of ``path`` (commit, rollback, migration), across processes; a second one
    waits up to ``PRICE_WRITER_WAIT_SECONDS`` and then fails with ``TimeoutError``."""

    with persistent_file_guard(price_manifest_path(path).parent / PRICE_WRITER_GUARD,
                               timeout_seconds=PRICE_WRITER_WAIT_SECONDS):
        yield


def write_price_part(
    directory: Path, month: str, generation: int, frame: pd.DataFrame, unchanged: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Write one month part, unless its bytes equal those of ``unchanged`` (the stored entry, which is returned)."""

    part = frame.copy(deep=False)  # only the date column is replaced
    part["date"] = pd.to_datetime(part["date"], cache=False)  # no Timestamp object per row
    if part["date"].dt.tz is not None:  # one session type in every part: the session date, without a zone
        part["date"] = part["date"].dt.tz_localize(None)
    part = part.sort_values([price_id_column(part.columns), "date"], kind="stable").reset_index(drop=True)
    # The bytes of ``part.to_parquet(index=False, row_group_size=...)``, converted in this thread: pandas lets pyarrow
    # start a thread pool for each part, which cost more than the conversion (parts are written 4 at a time).
    table = pa.Table.from_pandas(part, preserve_index=False, nthreads=1)
    if part.attrs:  # as pandas stores them
        table = table.replace_schema_metadata({**table.schema.metadata, "PANDAS_ATTRS": json.dumps(part.attrs)})
    buffer = BytesIO()
    pq.write_table(table, buffer, compression="snappy", row_group_size=PRICE_ROW_GROUP_ROWS)
    payload = buffer.getvalue()
    digest = hashlib.sha256(payload).hexdigest()
    if unchanged is not None and unchanged.get("sha256") == digest:
        return dict(unchanged)
    entry = {"file": f"{month}.{generation}.parquet", "rows": len(part), "sha256": digest}
    # The check decodes every column of the written file; without the conversion to pandas, which holds the GIL.
    atomic_write_bytes(directory / str(entry["file"]), payload, pq.read_table)
    return entry


def migrate_price_store(source: Path, path: Path = PRICE_PARQUET) -> bool:
    """One-time conversion of the single-file store ``source`` into the month store of ``path`` (generation 1).

    Streamed: one row group of ``source`` at a time is split into per-month spill files, then one month at a time is
    written as its part. The manifest is written last. False when the month store exists or ``source`` does not.
    Rows without a valid date raise ``ValueError`` before anything is written.
    """

    if price_manifest_path(path).is_file() or not source.is_file():
        shutil.rmtree(price_manifest_path(path).parent / ".migration", ignore_errors=True)  # left by a crash after the manifest
        return False
    with price_store_writer(path):
        return migrate_price_store_locked(source, path)


def migrate_price_store_locked(source: Path, path: Path) -> bool:
    """``migrate_price_store`` for a caller that holds ``price_store_writer(path)``."""

    manifest = price_manifest_path(path)
    directory = manifest.parent
    if manifest.is_file() or not source.is_file():
        shutil.rmtree(directory / ".migration", ignore_errors=True)  # left by a crash after the manifest write
        return False
    with pq.ParquetFile(source) as parquet:
        for index in range(parquet.num_row_groups):
            require_price_dates(parquet.read_row_group(index, columns=["date"]).column("date").to_pandas())
    spill = directory / ".migration"
    shutil.rmtree(spill, ignore_errors=True)  # a crashed earlier run
    spill.mkdir(parents=True)
    writers: dict[str, pq.ParquetWriter] = {}
    try:
        with pq.ParquetFile(source) as parquet:
            for index in range(parquet.num_row_groups):
                table = parquet.read_row_group(index)
                months = price_months(table.column("date").to_pandas())
                for month in pd.unique(months):
                    if month not in writers:
                        writers[month] = pq.ParquetWriter(spill / f"{month}.parquet", parquet.schema_arrow)
                    writers[month].write_table(table.filter(pa.array(months == month)))
    finally:
        for writer in writers.values():
            writer.close()
    # The one stamp the next whole-store commit gave an unchanged row: a ``known_at`` gap takes ``ingested_at`` (C1).
    # Every other stamp stays as stored, and a row without stamps stays unstamped: a delta commit later leaves the
    # months it does not touch as they are.
    parts = {}
    for month in sorted(writers):
        part = pd.read_parquet(spill / f"{month}.parquet")
        for column in _STAMP_COLUMNS:  # text stamps of an older writer: parsed as that commit did (import_pipeline._utc)
            if column in part and not pd.api.types.is_datetime64_any_dtype(part[column]):
                part[column] = pd.to_datetime(part[column], errors="coerce", utc=True)
        if "ingested_at" in part:
            ingested = pd.to_datetime(part["ingested_at"], errors="coerce", utc=True)
            known = pd.to_datetime(part.get("known_at"), errors="coerce", utc=True)
            if known is None or (known.isna() & ingested.notna()).any():
                part["known_at"] = ingested if known is None else known.fillna(ingested)
        parts[month] = write_price_part(directory, month, 1, part)
    schema = price_store_schema(pq.read_schema(source), *(pq.read_schema(directory / entry["file"]) for entry in parts.values()))
    atomic_write_bytes(manifest, price_manifest_payload(1, parts, schema=schema),
                       lambda candidate: json.loads(candidate.read_bytes()))
    shutil.rmtree(spill, ignore_errors=True)
    return True


def _read_price_months(
    path: Path, manifest: bytes, columns: Sequence[str] | None, etf_ids: Collection[str] | None,
    start: date | None, end: date | None,
) -> pd.DataFrame:
    """Exactly the parts the manifest lists, skipping months outside ``start``..``end``, in (instrument, date) order.
    Every part is read as the manifest's schema: a part without a column gives nulls there, and each column has the
    store's type, whichever parts a read touches. No part footer is opened for the schema."""

    directory = price_manifest_path(path).parent
    payload = json.loads(manifest)
    schema = _schema_of(payload["schema"])
    files = [directory / entry["file"] for month, entry in sorted(payload["months"].items())
             if (start is None or month >= f"{start:%Y-%m}") and (end is None or month <= f"{end:%Y-%m}")
             and (etf_ids is None or etf_ids)]
    id_column = price_id_column(schema.names)
    conditions = [
        *([ds.field(id_column).isin(sorted(map(str, etf_ids)))] if etf_ids is not None else []),
        *([ds.field("date") >= pd.Timestamp(start)] if start is not None else []),
        *([ds.field("date") <= pd.Timestamp(end)] if end is not None else []),
    ]
    wanted = None if columns is None else [
        name for name in dict.fromkeys([*columns, id_column, "date"]) if name in schema.names]  # with the order keys
    # The system allocator: memory Arrow frees is reused by the next column and by pandas. The default pool keeps it,
    # which took a whole read of 9 columns from 2.5 to 4.0 GB (measured on the 21.7 M row store, 2026-12-11).
    pool = pa.system_memory_pool()
    condition = reduce(operator.and_, conditions) if conditions else None
    order = None  # the rows to keep, in the order to keep them
    if not files:  # nothing in range: no part is read
        table = schema.empty_table() if wanted is None else schema.empty_table().select(wanted)
    else:
        dataset = ds.dataset(files, schema=schema, format="parquet")
        if condition is not None:  # only the row groups whose statistics can match (other instruments, other dates)
            dataset = ds.FileSystemDataset([part.subset(condition, schema=schema) for part in dataset.get_fragments()],
                                           schema, dataset.format, filesystem=dataset.filesystem)
        # No row filter in the scan: its output left the scanned buffers where the sorted table could not reuse them
        # (an all-column read of 4,260 ids: 7.4 GB, unfiltered 4.4 GB; 21.7 M rows, 2026-12-11). The rows are chosen
        # below with the same expression on the key columns alone.
        table = dataset.to_table(columns=wanted, memory_pool=pool)
        if condition is not None:
            keys = table.select([id_column, "date"]).append_column("__row", pa.array(np.arange(table.num_rows)))
            order = ds.dataset(keys).to_table(columns=["__row"], filter=condition).column("__row")
            del keys
    if len(files) > 1:  # each part is in (instrument, date) order; the months are not
        keys = table.select([id_column, "date"]) if order is None else pa.table(
            {name: pc.take(table.column(name), order) for name in (id_column, "date")})
        ranks = pc.sort_indices(keys, sort_keys=[(id_column, "ascending"), ("date", "ascending")], memory_pool=pool)
        order = ranks if order is None else pc.take(order, ranks)
        del keys, ranks
    if order is not None:
        schema, ordered = table.schema, []
        for name in table.column_names:  # one column at a time: the unsorted and the sorted table are never both held
            ordered.append(pc.take(table.column(name), order, memory_pool=pool))
            table = table.drop_columns([name])
        table = pa.Table.from_arrays(ordered, schema=schema)
        del ordered, order
    # One block per column, each Arrow column freed once converted: no second copy of the table.
    frame = table.to_pandas(split_blocks=True, self_destruct=True, memory_pool=pool)
    del table
    for name in columns or ():
        if name not in frame.columns:
            frame[name] = None
    return frame


def _unavailable_prices() -> pd.DataFrame:
    frame = pd.DataFrame(columns=sorted(REQUIRED_PRICE_COLUMNS))
    frame.attrs.update(status="unavailable", reason=SYNTHETIC_DISABLED_REASON, execution_allowed=False)
    return frame


def _without_synthetic(prices: pd.DataFrame, config: AppConfig | None) -> pd.DataFrame:
    """Consumption-time provenance gate: synthetic rows are never real evidence unless opted in."""
    cfg = config or load_config()
    if cfg.data.allow_synthetic_sample_data or "source" not in prices.columns:
        return prices
    synthetic = prices["source"].astype(str).isin(SYNTHETIC_PRICE_SOURCES)
    return prices[~synthetic].reset_index(drop=True) if synthetic.any() else prices  # no copy when nothing is dropped


def read_price_csv(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path)
    frame["date"] = pd.to_datetime(frame["date"]).dt.date
    if "calendar_identity" in frame.columns:
        frame["calendar_identity"] = frame["calendar_identity"].map(
            _normalise_calendar_identity
        )
    return frame


def _normalise_calendar_identity(value: object) -> dict[str, object] | None:
    if isinstance(value, Mapping):
        payload: object = dict(value)
    elif isinstance(value, str) and value.strip():
        try:
            payload = json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
    else:
        return None
    if not isinstance(payload, dict):
        return None
    try:
        return json.loads(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def _serialise_calendar_identity(value: object) -> str | None:
    normalised = _normalise_calendar_identity(value)
    if normalised is None:
        return None
    return json.dumps(normalised, sort_keys=True, separators=(",", ":"), allow_nan=False)


def initialise_store(
    config: AppConfig | None = None,
    force_sample: bool = False,
    *,
    publish_guard: PublicationScopeFactory | None = None,
) -> None:
    cfg = config or load_config()
    price_csv, _ = ensure_sample_files(
        cfg, force=force_sample, allow_synthetic=cfg.data.allow_synthetic_sample_data, publish_guard=publish_guard
    )
    if not price_csv.exists():
        return
    stored = price_store_exists(PRICE_PARQUET)
    if (force_sample and cfg.data.allow_synthetic_sample_data) or not stored:
        prices = _without_synthetic(read_price_csv(price_csv), cfg)
        if prices.empty:
            return
        report = validate_prices(prices)
        if report.status == "Blocked":
            blocked = ", ".join(sorted(report.blocked_etfs))
            raise ValueError(f"Sample data unexpectedly blocked for: {blocked}")
        with publication_scope(publish_guard):
            if price_manifest_path(PRICE_PARQUET).is_file():  # readers prefer the month store: replace it there
                from etf_cockpit.data.import_pipeline import commit_price_import
                from etf_cockpit.data.providers import ProviderResult

                commit_price_import(ProviderResult("sample", "prices", "ok", "Forced sample prices.", prices),
                                    compatibility_path=PRICE_PARQUET)
            else:
                write_prices(prices)


def write_prices(prices: pd.DataFrame, path: Path = PRICE_PARQUET) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = prices.copy()
    frame["date"] = pd.to_datetime(frame["date"])
    if "calendar_identity" in frame.columns:
        frame["calendar_identity"] = frame["calendar_identity"].map(
            _serialise_calendar_identity
        )
    # Readers (including concurrent processes) must only ever see a complete file.
    atomic_write_bytes(path, parquet_payload(frame), validate_parquet_file)


def price_store_exists(path: Path = PRICE_PARQUET) -> bool:
    """Whether prices are stored at ``path``: its month store or a legacy single file. Creates nothing."""

    return price_manifest_path(path).is_file() or path.is_file()


def price_store_digest(path: Path = PRICE_PARQUET) -> str | None:
    """The committed month store's digest (opaque; it changes with every commit that changes a part), or None."""

    manifest = read_price_manifest(path)
    return None if manifest is None else str(json.loads(manifest)["digest"])


def stored_price_columns(path: Path = PRICE_PARQUET) -> list[str]:
    """Column names of the stored prices at ``path``, without reading rows (``stored_price_schema``)."""

    return stored_price_schema(path).names


def stored_price_schema(path: Path = PRICE_PARQUET) -> pa.Schema:
    """The Arrow schema of the stored prices at ``path``, without reading rows: the schema its month store's manifest
    records, else the single file's. ``FileNotFoundError(path)`` when nothing is stored; creates nothing."""

    manifest = read_price_manifest(path)
    if manifest is None:
        if not path.exists():
            raise FileNotFoundError(path)
        wait_for_atomic_group(path)
        return pq.read_schema(path)
    return price_manifest_schema(manifest)


def price_store_index(path: Path = PRICE_PARQUET, *, as_of: date | None = None) -> pd.DataFrame:
    """One row per stored (instrument, currency label): ``etf_id`` (the instrument id), ``currency`` (NaN when missing),
    ``first`` and ``last`` session (midnight timestamps), ``rows``; with ``as_of`` also ``last_as_of``, the last session
    on or before it (NaT if none). Streamed one record batch at a time from the month store of ``path``, else from the
    single file ``path``; empty without a store. A part that a newer commit removed restarts the read once."""

    try:
        return _price_store_index(path, as_of)
    except FileNotFoundError:  # a newer commit removed a listed part: the current manifest lists its parts
        return _price_store_index(path, as_of)


def _price_store_index(path: Path, as_of: date | None) -> pd.DataFrame:
    manifest = read_price_manifest(path)
    if manifest is not None:
        directory = price_manifest_path(path).parent
        files = [directory / entry["file"] for _, entry in sorted(json.loads(manifest)["months"].items())]
    else:
        files = [path] if path.is_file() else []
    facts = {"first": ("first", "min"), "last": ("last", "max"), "rows": ("rows", "sum"),
             **({"last_as_of": ("last_as_of", "max")} if as_of is not None else {})}
    index = pd.DataFrame(columns=["etf_id", "currency", *facts]).set_index(["etf_id", "currency"])

    def combined(batches: list[pd.DataFrame]) -> pd.DataFrame:  # min, max and sum combine in any grouping
        return batches[0] if len(batches) == 1 else pd.concat(batches).groupby(
            level=["etf_id", "currency"], dropna=False, sort=False).agg(**facts)

    # The facts of up to ``_INDEX_BATCHES`` batches plus those combined so far: about one row per instrument held,
    # and one aggregation per ``_INDEX_BATCHES`` batches.
    batches = []
    for file in files:
        with pq.ParquetFile(file) as parquet:
            names = parquet.schema_arrow.names
            id_column = price_id_column(names)
            for batch in parquet.iter_batches(columns=[id_column, "date", *(["currency"] if "currency" in names else [])]):
                part = batch.to_pandas()
                sessions = pd.to_datetime(part["date"], errors="coerce", cache=False)  # no Timestamp per row
                if sessions.dt.tz is not None:
                    sessions = sessions.dt.tz_localize(None)
                sessions = sessions.dt.normalize()
                rows = pd.DataFrame({
                    "etf_id": part[id_column].astype(str), "currency": part.get("currency", np.nan),
                    "first": sessions, "last": sessions, "rows": 1,
                    **({"last_as_of": sessions.where(sessions <= pd.Timestamp(as_of))} if as_of is not None else {}),
                })
                batches.append(rows.groupby(["etf_id", "currency"], dropna=False, sort=False).agg(**facts))
                if len(batches) > _INDEX_BATCHES:
                    batches = [combined(batches)]
    if batches:
        index = combined(batches)
    return index.sort_index().reset_index()


def load_prices(
    path: Path | None = None, *, config: AppConfig | None = None, columns: Sequence[str] | None = None,
    etf_ids: Collection[str] | None = None, start: date | None = None, end: date | None = None,
) -> pd.DataFrame:
    """The validated price store. ``columns`` reads only those columns, in that order, and equals the full read's
    ``frame[columns]``; the synthetic gate still reads ``source`` (D4: 3 of 21 columns, fork A 1.70 -> 0.49 GB RSS).
    ``etf_ids``, ``start`` and ``end`` (inclusive) filter in the parquet read and equal the full read filtered.
    The month store of ``path`` (``price_manifest_path``) is read when it exists, else the single file ``path``.
    """

    path = PRICE_PARQUET if path is None else path
    manifest = read_price_manifest(path)
    if manifest is None:
        if not path.exists():
            if path != PRICE_PARQUET:
                raise FileNotFoundError(path)
            initialise_store(config)
            manifest = read_price_manifest(path)
            if manifest is None and not path.exists():
                return _unavailable_prices()
    read = None if columns is None else list(dict.fromkeys([*columns, *(["source"] if path == PRICE_PARQUET else [])]))
    if manifest is None and etf_ids is not None and not etf_ids:  # no instrument asked for: the file is not read
        frame = pd.DataFrame(columns=list(columns) if columns is not None else stored_price_columns(path))
    elif manifest is None:
        wait_for_atomic_group(path)
        names = pq.read_schema(path).names
        filters = [
            *([(price_id_column(names), "in", sorted(map(str, etf_ids)))] if etf_ids is not None else []),
            *([("date", ">=", pd.Timestamp(start))] if start is not None else []),
            *([("date", "<=", pd.Timestamp(end))] if end is not None else []),
        ] or None
        frame = pd.read_parquet(path, columns=None if read is None else [name for name in read if name in names],
                                filters=filters)
    else:
        try:
            frame = _read_price_months(path, manifest, read, etf_ids, start, end)
        except FileNotFoundError:  # a newer commit removed a listed part: the current manifest lists its parts
            frame = _read_price_months(path, read_price_manifest(path), read, etf_ids, start, end)
    if path == PRICE_PARQUET and not frame.empty:  # no matching row is an empty frame of the store's columns
        frame = _without_synthetic(frame, config)
        if frame.empty:
            return _unavailable_prices()
    if "date" in frame.columns:  # ``.dt.date`` of the distinct sessions: equal dates share one object
        codes, sessions = pd.factorize(pd.to_datetime(frame["date"]), use_na_sentinel=False)
        frame["date"] = pd.Series(sessions).dt.date.to_numpy(dtype=object)[codes]
    if "calendar_identity" in frame.columns:
        frame["calendar_identity"] = frame["calendar_identity"].map(
            _normalise_calendar_identity
        )
    if columns is None:
        return frame
    for name in [name for name in frame.columns if name not in columns]:  # dropped in place, not a copy of the rest
        del frame[name]
    return frame if list(frame.columns) == list(columns) else frame[list(columns)]


def load_holdings(path: Path | None = None, *, config: AppConfig | None = None) -> pd.DataFrame:
    path = HOLDINGS_CSV if path is None else path
    if not path.exists():
        if path != HOLDINGS_CSV:
            raise FileNotFoundError(path)
        initialise_store(config)
        if not path.exists():
            frame = pd.DataFrame(columns=sorted(REQUIRED_HOLDINGS_COLUMNS))
            frame.attrs.update(status="unavailable", reason="no holdings data; synthetic sample data disabled", execution_allowed=False)
            return frame
    frame = pd.read_csv(path)
    frame["as_of_date"] = pd.to_datetime(frame["as_of_date"]).dt.date
    return frame


def _features_payload(features: pd.DataFrame) -> bytes:
    frame = features.copy()
    frame["date"] = pd.to_datetime(frame["date"])
    buffer = BytesIO()
    frame.to_parquet(buffer, index=False)
    return buffer.getvalue()


def write_features(
    features: pd.DataFrame,
    path: Path = FEATURE_PARQUET,
    *,
    cache_metadata: Mapping[str, object] | None = None,
) -> None:
    payload = _features_payload(features)
    requests = [
        AtomicWriteRequest(
            path,
            payload,
            lambda candidate: pd.read_parquet(candidate),
        )
    ]
    if cache_metadata is not None:
        metadata = dict(cache_metadata)
        metadata["schema_version"] = 3
        metadata["payload_sha256"] = hashlib.sha256(payload).hexdigest()
        reference_identity = metadata.get("reference_identity")
        if isinstance(reference_identity, Mapping) and "reference_identity_hash" not in metadata:
            metadata["reference_identity_hash"] = _reference_identity_hash(reference_identity)
        metadata_path = Path(f"{path}.meta.json")
        requests.append(
            AtomicWriteRequest(
                metadata_path,
                json.dumps(metadata, sort_keys=True).encode("utf-8"),
                lambda candidate: json.loads(candidate.read_text(encoding="utf-8")),
            )
        )
    atomic_write_group(tuple(requests))


def load_features(
    path: Path = FEATURE_PARQUET,
    *,
    universe_revision: str | None = None,
    settings_revision: str | None = None,
    reference_identity: dict[str, object] | None = None,
    price_binding: Mapping[str, object] | None = None,
    extra_binding: Mapping[str, object] | None = None,
) -> pd.DataFrame:
    if isinstance(reference_identity, Mapping) and "analysis" in reference_identity and price_binding is None:
        return pd.DataFrame()
    if not path.exists():
        return pd.DataFrame()
    metadata_path = Path(f"{path}.meta.json")
    try:
        if metadata_path.exists():
            payload_bytes, metadata_bytes = read_atomic_group((path, metadata_path))
            metadata = json.loads(metadata_bytes.decode("utf-8"))
        else:
            if (
                universe_revision is not None
                or settings_revision is not None
                or reference_identity is not None
                or price_binding is not None
                or extra_binding is not None
            ):
                return pd.DataFrame()
            payload_bytes = path.read_bytes()
            metadata = None
        if metadata is not None:
            if not isinstance(metadata, dict):
                return pd.DataFrame()
            expected_settings = settings_revision or current_settings_revision()
            if universe_revision is not None and str(metadata.get("universe_revision") or "") != universe_revision:
                return pd.DataFrame()
            # Any identity-bound lookup must also match the settings revision, even when the
            # caller supplied only a price/reference/extra binding.
            bound_lookup = (
                universe_revision is not None
                or settings_revision is not None
                or reference_identity is not None
                or price_binding is not None
                or extra_binding is not None
            )
            if bound_lookup and str(metadata.get("settings_revision") or "") != expected_settings:
                return pd.DataFrame()
            if reference_identity is not None and (
                not _reference_identity_matches(
                    metadata.get("reference_identity"),
                    metadata.get("reference_identity_hash"),
                    reference_identity,
                )
                or metadata.get("payload_sha256") != hashlib.sha256(payload_bytes).hexdigest()
            ):
                return pd.DataFrame()
            if price_binding is not None and not _cache_binding_matches(metadata, price_binding):
                return pd.DataFrame()
            if extra_binding is not None and any(metadata.get(key) != value for key, value in extra_binding.items()):
                return pd.DataFrame()
            if metadata.get("payload_sha256") is not None and metadata["payload_sha256"] != hashlib.sha256(payload_bytes).hexdigest():
                return pd.DataFrame()
        frame = pd.read_parquet(BytesIO(payload_bytes))
        if "date" not in frame.columns:
            return pd.DataFrame()
        frame["date"] = pd.to_datetime(frame["date"], errors="raise").dt.date
    except (OSError, TypeError, ValueError, KeyError, RecursionError):
        return pd.DataFrame()
    return frame


def _cache_binding_matches(metadata: Mapping[str, object], expected: Mapping[str, object]) -> bool:
    checksum = expected.get("price_snapshot_checksum")
    revision = expected.get("price_snapshot_revision")
    cutoff = expected.get("effective_cutoff")
    window = expected.get("calculation_window")
    valid = (
        isinstance(checksum, str)
        and len(checksum) == 64
        and all(character in "0123456789abcdef" for character in checksum)
        and revision == checksum
        and isinstance(cutoff, str)
        and bool(cutoff)
        and isinstance(window, Mapping)
        and window.get("decision_time") == cutoff
        and all(isinstance(window.get(key), str) and window.get(key) for key in ("start_date", "end_date"))
    )
    return valid and all(metadata.get(key) == value for key, value in expected.items())


def _reference_identity_hash(identity: Mapping[str, object]) -> str:
    encoded = json.dumps(dict(identity), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _reference_identity_matches(
    stored: object,
    claimed_hash: object,
    expected: Mapping[str, object],
) -> bool:
    if not isinstance(stored, Mapping):
        return False
    try:
        expected_hash = _reference_identity_hash(expected)
        return (
            str(claimed_hash or "") == expected_hash
            and _reference_identity_hash(stored) == expected_hash
        )
    except (TypeError, ValueError, RecursionError):
        return False
