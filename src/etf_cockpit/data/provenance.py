from __future__ import annotations

import hashlib
import os
from datetime import date, datetime, timezone
from typing import Literal

import etf_kernels
import numpy as np
import pandas as pd

from etf_cockpit.core.atomic_io import sha256_file as sha256_file
from etf_cockpit.core.types import DatasetMetadata, StalenessStatus

DatasetKind = Literal["prices", "etf_factsheet", "etf_holdings", "manual_news", "fx", "unknown"]


_DIGEST_CHUNK_ROWS = 500_000


def sha256_dataframe(frame: pd.DataFrame) -> str:
    """SHA-256 of ``astype(str)`` per column as CSV (columns sorted, no index): the digest of every stored checksum.

    The same bytes, made in row chunks by the ``etf_kernels.csv_rows`` kernel. float64 and int64 cells are formatted
    there (``repr``/``str``). Datetime-like, other integer, bool and all-str or all-date object columns run ``str``
    once per distinct value over the whole column (a datetime's text depends on all its values, e.g. dates only);
    other columns run ``astype(str)`` per chunk, an object column once per distinct object. A text with ``,`` or
    ``"`` goes to the kernel quoted as ``to_csv`` quotes it; a chunk with an empty text or a line break is written
    by ``to_csv``.
    """
    if frame.empty:
        return hashlib.sha256(b"empty").hexdigest()
    if not (frame.columns.is_unique and all(isinstance(name, str) for name in frame.columns)):
        stable = frame.copy()
        for column in stable.columns:
            stable[column] = stable[column].astype(str)
        return hashlib.sha256(stable.sort_index(axis=1).to_csv(index=False).encode("utf-8")).hexdigest()
    columns = sorted(frame.columns)
    digest = hashlib.sha256(frame.iloc[0:0][columns].to_csv(index=False).encode("utf-8"))
    whole = {}  # each column's codes in the smallest unsigned integer that holds them; the kernel gets int64 per chunk
    for name in columns:
        if _whole_column(frame[name]):
            codes, *texts = _distinct_text(frame[name])
            whole[name] = (codes.astype(np.min_scalar_type(len(texts[0])), copy=False), *texts)
    for start in range(0, len(frame), _DIGEST_CHUNK_ROWS):
        stop = start + _DIGEST_CHUNK_ROWS
        specs = [_chunk_spec(frame[name], whole.get(name), start, stop) for name in columns]
        if any(spec[0] == "c" and spec[4][spec[1]].any() for spec in specs):  # a text is empty or has a line break
            texts = [
                spec[3][spec[1]] if spec[0] == "c" else frame[name].iloc[start:stop].astype(str).to_numpy(object)
                for name, spec in zip(columns, specs)
            ]
            digest.update(pd.DataFrame(dict(zip(columns, texts))).to_csv(index=False, header=False).encode("utf-8"))
        else:
            digest.update(etf_kernels.csv_rows([spec[:3] for spec in specs], os.linesep))
    return digest.hexdigest()


def _whole_column(values: pd.Series) -> bool:
    if values.dtype in (np.float64, np.int64):
        return False  # the kernel formats these cells itself
    if values.dtype.kind in "iubMm":
        return True
    # equal values with a different str(), e.g. 1, 1.0 and True, would share one code: only one exact kind
    return values.dtype == object and pd.api.types.infer_dtype(values, skipna=False) in ("string", "date")


def _distinct_text(values: pd.Series, by_id: bool = False) -> tuple[np.ndarray, list, np.ndarray, np.ndarray]:
    """Codes per row, kernel texts, ``astype(str)`` texts and unsafe flags of the distinct values (or objects).

    ``astype(str)`` runs on the original typed values; it is per element for an object column, so one object has
    one text. Unsafe texts are empty or have a line break.
    """
    keys = np.fromiter(map(id, values), np.uintp, len(values)) if by_id else values
    codes, uniques = pd.factorize(keys, use_na_sentinel=False)
    first = np.empty(len(uniques), dtype=np.intp)
    first[codes[::-1]] = np.arange(len(codes) - 1, -1, -1)  # the first row of each distinct value
    texts = values.iloc[first].astype(str).to_numpy(object)
    quoted = ['"' + text.replace('"', '""') + '"' if "," in text or '"' in text else text for text in texts]
    unsafe = np.fromiter((text == "" or "\n" in text or "\r" in text for text in texts), bool, len(texts))
    return codes.astype(np.int64, copy=False), quoted, texts, unsafe


def _chunk_spec(values: pd.Series, whole: tuple | None, start: int, stop: int) -> tuple:
    """The kernel's column spec of rows ``start:stop``; a text column adds its ``astype(str)`` texts and unsafe flags."""
    if values.dtype in (np.float64, np.int64):
        return ("f" if values.dtype == np.float64 else "i"), np.ascontiguousarray(values.to_numpy()[start:stop])
    if whole:
        return "c", whole[0][start:stop].astype(np.int64), *whole[1:]
    chunk = values.iloc[start:stop]
    return "c", *(_distinct_text(chunk, by_id=True) if chunk.dtype == object else _distinct_text(chunk.astype(str)))


def price_staleness_status(age_trading_days: int) -> StalenessStatus:
    if age_trading_days <= 3:
        return "ok"
    if age_trading_days <= 10:
        return "warning"
    return "block"


def calendar_staleness_status(kind: DatasetKind, age_days: int) -> StalenessStatus:
    if kind == "etf_factsheet":
        if age_days <= 45:
            return "ok"
        if age_days <= 120:
            return "warning"
        return "block"
    if kind == "etf_holdings":
        if age_days <= 60:
            return "ok"
        if age_days <= 180:
            return "warning"
        return "block"
    if kind == "manual_news":
        return "dated_only"
    return "unknown"


def metadata_from_frame(
    frame: pd.DataFrame,
    *,
    source_name: str,
    source_type: str,
    as_of_date: date | None,
    currency: str | None = None,
    timezone_name: str = "UTC",
    provider_or_manual_source: str = "manual",
    staleness_status: StalenessStatus = "unknown",
    age_days: int | None = None,
    notes: str | None = None,
) -> DatasetMetadata:
    return DatasetMetadata(
        source_name=source_name,
        source_type=source_type,
        as_of_date=as_of_date,
        ingested_at=datetime.now(timezone.utc),
        currency=currency,
        timezone=timezone_name,
        provider_or_manual_source=provider_or_manual_source,
        checksum=sha256_dataframe(frame),
        staleness_status=staleness_status,
        age_days=age_days,
        notes=notes,
    )
