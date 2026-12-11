from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import date
from io import BytesIO
from pathlib import Path
import hashlib
import json
import shutil

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from etf_cockpit.core.atomic_io import AtomicWriteRequest, atomic_write_group, read_atomic_group, wait_for_atomic_group
from etf_cockpit.core.config import AppConfig, load_config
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


def price_manifest_payload(generation: int, months: Mapping[str, Mapping[str, object]]) -> bytes:
    ordered = dict(sorted(months.items()))
    digest = hashlib.sha256("".join(f"{month} {entry['sha256']}\n" for month, entry in ordered.items()).encode("ascii"))
    return json.dumps(
        {"generation": generation, "digest": digest.hexdigest(), "rows": sum(int(entry["rows"]) for entry in ordered.values()),
         "months": ordered},
        indent=2, sort_keys=True,
    ).encode("utf-8")


def price_id_column(names: Collection[str]) -> str:
    column = next((name for name in ("etf_id", "instrument_id") if name in names), None)
    if column is None:
        raise ValueError("Price rows need an etf_id or instrument_id column.")
    return column


def price_months(dates: pd.Series) -> np.ndarray:
    """``YYYY-MM`` of each date."""

    stamps = pd.to_datetime(dates)
    keys = (stamps.dt.year * 100 + stamps.dt.month).to_numpy()
    names = {key: f"{int(key) // 100:04d}-{int(key) % 100:02d}" for key in pd.unique(keys)}
    return np.array([names[key] for key in keys], dtype=object) if len(keys) else np.array([], dtype=object)


def write_price_part(
    directory: Path, month: str, generation: int, frame: pd.DataFrame, unchanged: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Write one month part, unless its bytes equal those of ``unchanged`` (the stored entry, which is returned)."""

    part = frame.copy(deep=False)  # only the date column is replaced
    part["date"] = pd.to_datetime(part["date"])
    part = part.sort_values([price_id_column(part.columns), "date"], kind="stable").reset_index(drop=True)
    payload = parquet_payload(part)
    digest = hashlib.sha256(payload).hexdigest()
    if unchanged is not None and unchanged.get("sha256") == digest:
        return dict(unchanged)
    entry = {"file": f"{month}.{generation}.parquet", "rows": len(part), "sha256": digest}
    atomic_write_bytes(directory / str(entry["file"]), payload, validate_parquet_file)
    return entry


def migrate_price_store(source: Path, path: Path = PRICE_PARQUET) -> bool:
    """One-time conversion of the single-file store ``source`` into the month store of ``path`` (generation 1).

    Streamed: one row group of ``source`` at a time is split into per-month spill files, then one month at a time is
    written as its part. The manifest is written last. False when the month store exists or ``source`` does not.
    """

    manifest = price_manifest_path(path)
    if manifest.is_file() or not source.is_file():
        return False
    directory = manifest.parent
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
    parts = {month: write_price_part(directory, month, 1, pd.read_parquet(spill / f"{month}.parquet"))
             for month in sorted(writers)}
    atomic_write_bytes(manifest, price_manifest_payload(1, parts), lambda candidate: json.loads(candidate.read_bytes()))
    shutil.rmtree(spill, ignore_errors=True)
    return True


def _read_price_months(
    path: Path, manifest: bytes, columns: list[str] | None, filters: list[tuple] | None,
    start: date | None, end: date | None,
) -> pd.DataFrame:
    """Exactly the parts the manifest lists, skipping months outside ``start``..``end``."""

    directory = price_manifest_path(path).parent
    months = json.loads(manifest)["months"]
    selected = [entry for month, entry in sorted(months.items())
                if (start is None or month >= f"{start:%Y-%m}") and (end is None or month <= f"{end:%Y-%m}")]
    selected = selected or list(months.values())[:1]  # no month in range: an empty read of one part keeps the schema
    tables = [pq.read_table(directory / entry["file"], columns=columns, filters=filters) for entry in selected]
    return pa.concat_tables(tables, promote_options="permissive").to_pandas()


def _unavailable_prices() -> pd.DataFrame:
    frame = pd.DataFrame(columns=sorted(REQUIRED_PRICE_COLUMNS))
    frame.attrs.update(status="unavailable", reason=SYNTHETIC_DISABLED_REASON, execution_allowed=False)
    return frame


def _without_synthetic(prices: pd.DataFrame, config: AppConfig | None) -> pd.DataFrame:
    """Consumption-time provenance gate: synthetic rows are never real evidence unless opted in."""
    cfg = config or load_config()
    if cfg.data.allow_synthetic_sample_data or "source" not in prices.columns:
        return prices
    return prices[~prices["source"].astype(str).isin(SYNTHETIC_PRICE_SOURCES)].reset_index(drop=True)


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
    stored = PRICE_PARQUET.exists() or price_manifest_path(PRICE_PARQUET).is_file()
    if (force_sample and cfg.data.allow_synthetic_sample_data) or not stored:
        prices = _without_synthetic(read_price_csv(price_csv), cfg)
        if prices.empty:
            return
        report = validate_prices(prices)
        if report.status == "Blocked":
            blocked = ", ".join(sorted(report.blocked_etfs))
            raise ValueError(f"Sample data unexpectedly blocked for: {blocked}")
        with publication_scope(publish_guard):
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


def price_store_digest(path: Path = PRICE_PARQUET) -> str | None:
    """The committed month store's digest (opaque; it changes with every commit that changes a part), or None."""

    manifest = read_price_manifest(path)
    return None if manifest is None else str(json.loads(manifest)["digest"])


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
    if manifest is None:
        wait_for_atomic_group(path)
        names = pq.read_schema(path).names
    else:
        first = next(iter(json.loads(manifest)["months"].values()), None)
        if first is None:  # a committed empty store
            return _unavailable_prices() if path == PRICE_PARQUET else pd.DataFrame(columns=list(columns or ()))
        names = pq.read_schema(price_manifest_path(path).parent / first["file"]).names
    read = None if columns is None else list(dict.fromkeys(
        [*columns, *(["source"] if path == PRICE_PARQUET and "source" in names else [])]
    ))
    filters = [
        *([(price_id_column(names), "in", sorted(map(str, etf_ids)))] if etf_ids is not None else []),
        *([("date", ">=", pd.Timestamp(start))] if start is not None else []),
        *([("date", "<=", pd.Timestamp(end))] if end is not None else []),
    ] or None
    if manifest is None:
        frame = pd.read_parquet(path, columns=read, filters=filters)
    else:
        frame = _read_price_months(path, manifest, read, filters, start, end)
    if path == PRICE_PARQUET:
        frame = _without_synthetic(frame, config)
        if frame.empty:
            return _unavailable_prices()
    if "date" in frame.columns:
        frame["date"] = pd.to_datetime(frame["date"]).dt.date
    if "calendar_identity" in frame.columns:
        frame["calendar_identity"] = frame["calendar_identity"].map(
            _normalise_calendar_identity
        )
    return frame if columns is None else frame[list(columns)]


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
