"""Document chunk store and lexical search (INT-23).

A standalone local SQLite file with an FTS5 index ranked by ``bm25()``. A chunk id hashes the document,
page, character span and chunker version, so re-indexing keeps ids and a new chunker adds rows. Chunk
text is untrusted document content; a citation that does not resolve fails closed.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing
from dataclasses import astuple, dataclass, fields, replace
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from etf_cockpit.data.local_storage import connect_local_database
from etf_cockpit.data.sec_cik_history import cik_text

CHUNK_STORE_NAME = "document_chunks.sqlite3"
CHUNKER_VERSION = "pages-v1"
CHUNK_CHARS = 1200


@dataclass(frozen=True)
class FilingScope:
    issuer_cik: str
    form: str | None = None
    accession: str | None = None
    period_end: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "issuer_cik", cik_text(self.issuer_cik))
        if self.form is not None and self.form not in {"10-K", "10-K/A"}:
            raise ValueError("SEC document search supports 10-K and 10-K/A")
        if self.accession is not None and not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", self.accession):
            raise ValueError("invalid SEC filing accession")
        if self.period_end is not None and date.fromisoformat(self.period_end).isoformat() != self.period_end:
            raise ValueError("period_end must be an ISO date")

    def matches(self, filing: FilingScope | None) -> bool:
        return filing is not None and all(
            expected is None or expected == getattr(filing, field.name)
            for field, expected in zip(fields(self), astuple(self))
        )


@dataclass(frozen=True)
class DocumentChunk:
    chunk_id: str
    chunker_version: str
    document_sha256: str
    source_id: str
    published_at: str
    known_at: str
    page: int
    char_start: int  # page-relative character span
    char_end: int
    text: str
    filing_scope: FilingScope | None = None
    available_at: str | None = None


def chunk_pages(
    pages: Sequence[str],
    *,
    document_sha256: str,
    source_id: str,
    published_at: str,
    known_at: str,
    chunker_version: str = CHUNKER_VERSION,
    filing_scope: FilingScope | None = None,
    available_at: str | None = None,
) -> list[DocumentChunk]:
    """Split each page into spans of at most ``CHUNK_CHARS``, ending at whitespace where one exists."""

    chunks = []
    for page, text in enumerate(pages, start=1):
        start = 0
        while start < len(text):
            end = len(text) if len(text) - start <= CHUNK_CHARS else (text.rfind(" ", start + 1, start + CHUNK_CHARS) + 1 or start + CHUNK_CHARS)
            identity = json.dumps([document_sha256, page, start, end, chunker_version]).encode("utf-8")
            chunks.append(DocumentChunk(hashlib.sha256(identity).hexdigest(), chunker_version, document_sha256, source_id,
                                        _utc(published_at), _utc(known_at), page, start, end, text[start:end],
                                        filing_scope, _utc(available_at) if available_at is not None else None))
            start = end
    return chunks


def index_document(path: Path, chunks: Sequence[DocumentChunk]) -> int:
    """Store the chunks not stored yet; returns how many were new."""

    added = 0
    with closing(_connect(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS sec_chunk_sources (document_sha256 TEXT PRIMARY KEY, issuer_cik TEXT NOT NULL, "
            "form TEXT NOT NULL, accession TEXT NOT NULL, period_end TEXT NOT NULL, available_at TEXT NOT NULL)"
        )
        connection.execute("CREATE INDEX IF NOT EXISTS sec_chunk_sources_issuer ON sec_chunk_sources (issuer_cik, available_at)")
        for original in chunks:
            chunk = replace(original, published_at=_utc(original.published_at), known_at=_utc(original.known_at))
            if chunk.filing_scope is not None:
                identity = astuple(chunk.filing_scope)
                available_at = _utc(chunk.available_at) if chunk.available_at is not None else chunk.known_at
                if not all(identity) or max(chunk.published_at, chunk.known_at) > available_at:
                    raise ValueError("SEC chunks require a complete filing identity and valid availability time")
                connection.execute(
                    "INSERT OR IGNORE INTO sec_chunk_sources VALUES (?, ?, ?, ?, ?, ?)",
                    (chunk.document_sha256, *identity, available_at),
                )
                existing = connection.execute(
                    "SELECT issuer_cik, form, accession, period_end FROM sec_chunk_sources WHERE document_sha256 = ?",
                    (chunk.document_sha256,),
                ).fetchone()
                if existing != identity:
                    raise ValueError("conflicting SEC identity for the same document")
            row = tuple(getattr(chunk, column) for column in _COLUMNS)
            inserted = connection.execute(f"INSERT OR IGNORE INTO chunks VALUES ({', '.join('?' * len(_COLUMNS))})", row)
            if inserted.rowcount:
                connection.execute("INSERT INTO chunks_fts (chunk_id, text) VALUES (?, ?)", (chunk.chunk_id, chunk.text))
                added += 1
    return added


def search(path: Path, query: str, *, as_of: str, limit: int = 10, chunker_version: str = CHUNKER_VERSION,
           scope: FilingScope | None = None) -> dict[str, object]:
    """bm25-ranked chunks known at ``as_of``; ``unavailable`` when the store or FTS5 is missing."""

    terms = " ".join(f'"{term}"' for term in re.findall(r"\w+", query))
    if not Path(path).is_file():
        return {"status": "unavailable", "reason": "no document chunk store", "hits": []}
    try:
        with closing(_connect(path)) as connection:
            selection, join, predicate, arguments = _filing_search_sql(connection, scope, as_of)
            rows = connection.execute(
                f"SELECT {', '.join('c.' + name for name in _COLUMNS)}{selection} "
                f"FROM chunks_fts JOIN chunks c USING (chunk_id) {join} WHERE chunks_fts MATCH ? "
                f"AND c.known_at <= ? AND c.chunker_version = ? {predicate} "
                "ORDER BY bm25(chunks_fts), c.chunk_id LIMIT ?",
                (terms, _utc(as_of), chunker_version, *arguments, limit),
            ).fetchall() if terms else []
    except sqlite3.OperationalError as exc:  # FTS5 missing from this SQLite build
        return {"status": "unavailable", "reason": str(exc), "hits": []}
    if scope is not None and not rows:
        return {"status": "unavailable", "reason": "no eligible filing evidence matches the query", "hits": []}
    return {"status": "available", "reason": None, "hits": [_search_hit(row) for row in rows]}


def resolve(path: Path, chunk_id: str, document_sha256: str) -> DocumentChunk | None:
    """The cited chunk, or None when it is missing, belongs to another document or fails its id check."""

    if not Path(path).is_file():
        return None
    with closing(_connect(path)) as connection:
        row = connection.execute(f"SELECT {', '.join(_COLUMNS)} FROM chunks WHERE chunk_id = ?", (chunk_id,)).fetchone()
        source = connection.execute(
            "SELECT issuer_cik, form, accession, period_end, available_at FROM sec_chunk_sources WHERE document_sha256 = ?",
            (document_sha256,),
        ).fetchone() if _has_filing_sources(connection) else None
    if row is None:
        return None
    chunk = DocumentChunk(*row)
    identity = json.dumps([chunk.document_sha256, chunk.page, chunk.char_start, chunk.char_end, chunk.chunker_version])
    if (chunk.document_sha256 != document_sha256 or hashlib.sha256(identity.encode("utf-8")).hexdigest() != chunk_id
            or chunk.page < 1 or not 0 <= chunk.char_start < chunk.char_end or len(chunk.text) != chunk.char_end - chunk.char_start):
        return None
    if source is not None:
        return replace(chunk, filing_scope=FilingScope(*source[:4]), available_at=source[4])
    return chunk


_COLUMNS = tuple(field.name for field in fields(DocumentChunk) if field.name not in {"filing_scope", "available_at"})
_FILING_COLUMNS = tuple(field.name for field in fields(FilingScope)) + ("available_at",)


def _has_filing_sources(connection: sqlite3.Connection) -> bool:
    return connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sec_chunk_sources'").fetchone() is not None


def _filing_search_sql(connection: sqlite3.Connection, scope: FilingScope | None,
                       as_of: str) -> tuple[str, str, str, tuple[str, ...]]:
    if scope is None:
        return "", "", "", ()
    if not _has_filing_sources(connection):
        return "", "", "AND 0", ()
    filters = [(column, value) for column, value in zip(_FILING_COLUMNS, astuple(scope)) if value is not None]
    return (
        ", " + ", ".join(f"f.{column}" for column in _FILING_COLUMNS),
        "JOIN sec_chunk_sources f USING (document_sha256)",
        "AND f.available_at <= ? AND c.published_at <= ? " + " ".join(f"AND f.{column} = ?" for column, _ in filters),
        (_utc(as_of), _utc(as_of), *(value for _, value in filters)),
    )


def _search_hit(row: tuple) -> dict[str, object]:
    return dict(zip(_COLUMNS + _FILING_COLUMNS, row))


def _connect(path: Path) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = connect_local_database(Path(path))
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS chunks (chunk_id TEXT PRIMARY KEY, chunker_version TEXT NOT NULL, "
            "document_sha256 TEXT NOT NULL, source_id TEXT NOT NULL, published_at TEXT NOT NULL, known_at TEXT NOT NULL, "
            "page INTEGER NOT NULL, char_start INTEGER NOT NULL, char_end INTEGER NOT NULL, text TEXT NOT NULL)"
        )
        connection.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(chunk_id UNINDEXED, text)")
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def _utc(value: str) -> str:
    """One sortable UTC text form, so ``known_at <= as_of`` compares instants."""

    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamps must carry a time zone")
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
