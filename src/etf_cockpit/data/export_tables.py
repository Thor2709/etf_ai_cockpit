from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

import pandas as pd

from etf_cockpit.core.atomic_io import atomic_write_bytes, parquet_payload, validate_parquet_file

_NUMERIC_TEXT_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?%?$")
_FORMULA_PREFIXES = ("=", "+", "@", "-", "\t", "\r", "\n")


def _neutralize_csv_value(value: object) -> object:
    if not isinstance(value, str) or not value:
        return value
    stripped = value.lstrip(" \t\r\n")
    if not stripped:
        return value
    if stripped[0] in ("=", "+", "@") or value[0] in ("\t", "\r", "\n"):
        if _NUMERIC_TEXT_RE.fullmatch(stripped) and value[0] not in ("\t", "\r", "\n"):
            return value
        return "'" + value
    if stripped[0] == "-" and not _NUMERIC_TEXT_RE.fullmatch(stripped):
        return "'" + value
    return value


def _sanitize_csv_frame(frame: pd.DataFrame) -> pd.DataFrame:
    safe = frame.copy()
    safe.columns = [_neutralize_csv_value(str(col)) for col in safe.columns]
    for column in safe.columns:
        series = safe[column]
        if pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series):
            safe[column] = series.map(_neutralize_csv_value)
    return safe


@dataclass(frozen=True)
class ExportResult:
    table_id: str
    destination: Path | None
    rows: int
    ok: bool
    error: str = ""
    status: str = "exported"
    execution_allowed: bool = False

    @property
    def path(self) -> Path | None:
        return self.destination

    def __fspath__(self) -> str:
        return str(self.destination or "")

    def exists(self) -> bool:
        return bool(self.destination and self.destination.exists())


def export_table(table_id: str, frame: pd.DataFrame | None, destination: Path) -> ExportResult:
    output = Path(destination)
    if frame is None or not isinstance(frame, pd.DataFrame):
        return ExportResult(str(table_id), output, 0, False, f"Table {table_id} is unavailable", "failed")
    if output.suffix.lower() not in {".csv", ".parquet", ".pq"}:
        return ExportResult(str(table_id), output, 0, False, "Exports must use CSV or Parquet", "failed")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.suffix.lower() == ".csv":
            safe_frame = _sanitize_csv_frame(frame)
            atomic_write_bytes(output, safe_frame.to_csv(index=False).encode("utf-8"), lambda path: pd.read_csv(path))
        else:
            atomic_write_bytes(output, parquet_payload(frame), validate_parquet_file)
    except Exception as exc:
        return ExportResult(str(table_id), output, 0, False, f"export_failed:{type(exc).__name__}:{exc}", "failed")
    return ExportResult(str(table_id), output, len(frame), True)


def table_columns(frame: pd.DataFrame) -> tuple[str, ...]:
    return tuple(str(column) for column in frame.columns)
