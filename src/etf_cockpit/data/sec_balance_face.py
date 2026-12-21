"""Balance-sheet face proof from a filing's presentation linkbase (fix 5: T-A01 claims, OD-9).

The face of a balance sheet presents every claim between liabilities and parent equity as its own caption:
temporary (mezzanine) equity (Reg S-X 5-02.27, ASC 480-10-S99-3A), preferred stock and non-controlling
interest (Reg S-X 5-02). A face without such a caption states a zero for that claim. This module turns the
compiled parser's flags (``etf_kernels.balance_sheet_face``) into sec_edgar period rows with those zeros, and
fetches each 10-K / 10-Q filing once (one ``index.json`` and one linkbase), incrementally by accession.

A face row carries only claims that no stored sec_edgar row of the same period states; it never overrides a
reported value. Its currency and identity come from the stored period row.

Cover counts per share class (2026-12-18): companyfacts drops dimensional facts, so a multi-class or Up-C filer has no
usable cover count. For the issuers that ``sources.share_class_terms`` names, the latest filing's XBRL instance gives
one ``dei:EntityCommonStockSharesOutstanding`` per class; ``cover_rows`` weights them into a valuation count
(``sec_cover``) and, for an Up-C, a count with the unit-tracking voting class for the market-cap cross-check
(``sec_cover_units``). A class the terms do not name gives no count.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import etf_kernels
import pandas as pd

try:  # as the ESEF parser: defusedxml when the parser extras are installed
    from defusedxml import ElementTree
except ImportError:  # pragma: no cover
    from xml.etree import ElementTree  # noqa: S405

from etf_cockpit.data import stock_fundamentals as store
from etf_cockpit.data.sec_edgar_provider import SecEdgarError

FACE_REF = "sec_face:"
COVER_REF = "sec_cover:"
_CLASS_AXIS = "StatementClassOfStockAxis"
FORMS = ("10-K", "10-Q")
PERIOD_TYPES = ("FY", "Q")  # a 10-K face is also the balance of the fourth quarter
CLAIMS = ("temporary_equity", "preferred_equity", "minority_interest")  # flag positions 1, 2, 3
BATCH = 200  # linkbases held in memory per parse batch
FETCH_WORKERS = 4  # a request waits ~0.5 s; 4 in flight keep the provider's shared SEC limiter (~8 requests/s) busy


def filings(submissions: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """(accession, report date, filing date) of the first original 10-K / 10-Q per report date."""

    recent = (submissions.get("filings") or {}).get("recent") or {}
    first: dict[str, tuple[str, str, str]] = {}
    for accession, form, report, filed in zip(recent.get("accessionNumber", ()), recent.get("form", ()),
                                              recent.get("reportDate", ()), recent.get("filingDate", ())):
        if str(form) not in FORMS or not report or not filed:
            continue
        if str(report) not in first or str(filed) < first[str(report)][2]:
            first[str(report)] = (str(accession), str(report), str(filed))
    return sorted(first.values(), key=lambda item: item[1])


def _sec_rows(period_rows: Sequence[Mapping[str, Any]], period_end: str) -> list[Mapping[str, Any]]:
    return [row for row in period_rows if str(row.get("period_end"))[:10] == period_end
            and str(row.get("period_type")) in PERIOD_TYPES and str(row.get("source")) == "sec_edgar"]


def face_rows(period_rows: Sequence[Mapping[str, Any]], accession: str, period_end: str, filed: str,
              flags: tuple[bool, bool, bool, bool]) -> list[dict[str, Any]]:
    """Face-evidence rows of one filing, one per stored FY / Q period at its balance date: a derived zero for each
    claim the face does not present and no stored row of that balance states."""

    found, *present = flags
    mine = _sec_rows(period_rows, period_end) if found else []
    zeros = [name for name, shown in zip(CLAIMS, present) if not shown and not any(pd.notna(row.get(name)) for row in mine)]
    out: list[dict[str, Any]] = []
    for period_type in sorted({str(row.get("period_type")) for row in mine}) if zeros else ():
        base = max((row for row in mine if str(row.get("period_type")) == period_type), key=lambda row: str(row.get("known_at")))
        currency = str(base.get("currency") or "")
        row: dict[str, Any] = {
            "period_end": period_end, "period_type": period_type, "fiscal_year": base.get("fiscal_year"),
            "currency": currency, "source": "sec_edgar", "source_ref": FACE_REF + accession, "known_at": filed,
            **{name: base.get(name) for name in store.IDENTITY_FIELDS},
            "value_status": json.dumps({name: "derived" for name in zeros}, sort_keys=True),
        }
        for name in zeros:
            row[name], row[f"{name}_currency"] = 0.0, currency
        out.append(row)
    return out


def _needed(rows: pd.DataFrame, since: date) -> set[str]:
    """Balance dates since ``since`` of stored sec_edgar FY / Q periods that lack a stated claim."""

    sec = rows.loc[rows["source"].astype(str).eq("sec_edgar") & rows["period_type"].astype(str).isin(PERIOD_TYPES)]
    sec = sec.loc[pd.to_datetime(sec["period_end"], errors="coerce").dt.date.ge(since)]
    stated = sec.groupby(sec["period_end"].astype(str).str[:10])[list(CLAIMS)].count()
    return {end for end, counts in stated.iterrows() if (counts == 0).any()}


def cik_targets(root: Path | None = None, only_ids: set[str] | None = None) -> dict[str, str]:
    """Instrument id -> CIK from the latest stock snapshot that names one."""

    snapshots = store.read_snapshots(root)
    known = snapshots.dropna(subset=["cik"]).sort_values("known_at", kind="mergesort").drop_duplicates("instrument_id", keep="last")
    return {str(row.instrument_id): str(int(float(row.cik))) for row in known.itertuples()
            if only_ids is None or str(row.instrument_id) in only_ids}


def refresh_balance_faces(
    provider: Any,
    targets: Mapping[str, str],
    *,
    root: Path | None = None,
    since: date,
    progress: Callable[[str], None] | None = None,
) -> int:
    """Fetch the face of every not yet read 10-K / 10-Q since ``since`` that can add a claim; append its rows.

    ``targets`` maps instrument id -> CIK. ``provider`` is a ``SecEdgarProvider``. Returns the rows appended.
    """

    paths = store.store_paths(root)
    stored = store.read_fundamentals(root)
    done = {ref[len(FACE_REF):] for ref in stored["source_ref"].dropna().astype(str) if ref.startswith(FACE_REF)}
    by_id = stored.groupby(stored["instrument_id"].astype(str), sort=False)
    jobs: list[tuple[str, str, str, str, str]] = []  # instrument, cik, accession, report, filed
    for instrument_id, cik in targets.items():
        if instrument_id not in by_id.groups:
            continue
        needed = _needed(by_id.get_group(instrument_id), since)
        if not needed:
            continue
        try:
            submissions = json.loads(provider.fetch_submissions(cik).path.read_bytes())
        except (SecEdgarError, ValueError):
            continue  # no filing list this run: its filings are read next run
        jobs.extend((instrument_id, cik, *filing) for filing in filings(submissions)
                    if filing[1] in needed and filing[0] not in done)
    added: list[dict[str, Any]] = []
    failed = 0
    def fetch(job: tuple[str, str, str, str, str]) -> bytes | None | Exception:
        try:
            return _linkbase(provider, job[1], job[2])
        except (SecEdgarError, ValueError) as exc:
            return exc

    pool = ThreadPoolExecutor(max_workers=FETCH_WORKERS)
    try:
        for start in range(0, len(jobs), BATCH):
            chunk, documents = [], []
            for job, document in zip(jobs[start:start + BATCH], pool.map(fetch, jobs[start:start + BATCH])):
                if isinstance(document, Exception):
                    failed += 1  # not marked read: the next run fetches it again
                elif document is not None:
                    chunk.append(job)
                    documents.append(document)
            for (instrument_id, _, accession, report, filed), flags in zip(chunk, etf_kernels.balance_sheet_face(documents)):
                rows = face_rows(by_id.get_group(instrument_id).to_dict("records"), accession, report, filed, flags)
                added.extend({**row, "instrument_id": instrument_id} for row in rows)
            if progress:
                progress(f"balance faces: {min(start + BATCH, len(jobs))} of {len(jobs)} filings, {failed} failed, {len(added)} rows")
    finally:
        pool.shutdown(cancel_futures=True)
    if not added:
        return 0
    new: list[dict[str, Any]] = []  # per instrument on its own rows; the store is concatenated once (as the weekly refresh)
    for instrument_id in dict.fromkeys(row["instrument_id"] for row in added):
        mine = by_id.get_group(instrument_id)
        combined, appended = store.append_period_rows(mine, instrument_id, [row for row in added if row["instrument_id"] == instrument_id])
        new.extend(combined.iloc[len(combined) - appended:].to_dict("records") if appended else [])
    if new:
        store._write(paths["periods"], store._concat([stored, pd.DataFrame(new, columns=store.PERIOD_COLUMNS)], store.PERIOD_COLUMNS))
    return len(new)


def cover_classes(instance: bytes) -> tuple[str, dict[str, float]] | None:
    """(instant, class member -> count) of the cover share counts of one XBRL instance; a count without a class is
    keyed "". None when a count has another dimension, the classes have different instants or a class two values."""

    root = ElementTree.fromstring(instance)
    contexts: dict[str, tuple[str | None, list[str], bool]] = {}
    for context in root.iter():
        if context.tag.endswith("}context"):
            members = [m for m in context.iter() if m.tag.endswith("}explicitMember")]
            classes = [str(m.text or "").strip() for m in members if str(m.get("dimension") or "").endswith(_CLASS_AXIS)]
            instant = next((str(p.text or "").strip() for p in context.iter() if p.tag.endswith("}instant")), None)
            contexts[str(context.get("id"))] = (instant, classes, len(classes) != len(members))
    counts: dict[str, float] = {}
    instants: set[str] = set()
    for fact in root.iter():
        if not fact.tag.endswith("}EntityCommonStockSharesOutstanding"):
            continue
        instant, classes, other = contexts.get(str(fact.get("contextRef")), (None, [], True))
        if instant is None or other or len(classes) > 1:
            return None
        key, value = (classes[0] if classes else ""), float(str(fact.text or "").strip())
        if counts.get(key, value) != value:
            return None
        counts[key] = value
        instants.add(instant)
    return (instants.pop(), counts) if counts and len(instants) == 1 else None


def cover_rows(classes: tuple[str, Mapping[str, float]], terms: Mapping[str, object], accession: str, filed: str) -> list[dict[str, Any]]:
    """SHARES rows of one filing: the valuation count (each class x its factor) and, when a class is "units" (the
    Up-C voting class that tracks the partnership units), the cross-check count with that class at 1. A class the
    terms do not name, or an invalid factor, gives no rows."""

    instant, counts = classes
    if not counts or any(name not in terms for name in counts):
        return []
    economic, units = 0.0, 0.0
    for name, count in counts.items():
        term = terms[name]
        if term == "units":
            units += count
            continue
        if isinstance(term, bool) or not isinstance(term, (int, float)) or term < 0:
            return []
        economic += count * float(term)
    if economic <= 0:
        return []
    base = {"period_end": instant, "period_type": "SHARES", "fiscal_year": int(instant[:4]), "currency": "",
            "source_ref": COVER_REF + accession, "known_at": filed, "available_at": filed, "share_class": "all_classes"}
    rows = [{**base, "source": "sec_cover", "shares_outstanding": economic}]
    if units:
        rows.append({**base, "source": "sec_cover_units", "shares_outstanding": economic + units})
    return rows


def refresh_cover_shares(provider: Any, targets: Mapping[str, str], terms: Mapping[str, Mapping[str, object]], *,
                         root: Path | None = None, since: date) -> int:
    """Append the cover rows of each not yet read 10-K / 10-Q since ``since`` of the instruments ``terms`` names."""

    paths = store.store_paths(root)
    stored = store.read_fundamentals(root)
    done = {ref[len(COVER_REF):] for ref in stored["source_ref"].dropna().astype(str) if ref.startswith(COVER_REF)}
    new: list[dict[str, Any]] = []
    for instrument_id, cik in targets.items():
        if instrument_id not in terms:
            continue
        try:
            submissions = json.loads(provider.fetch_submissions(cik).path.read_bytes())
            for accession, _report, filed in filings(submissions):
                if filed < since.isoformat() or accession in done:
                    continue
                name = next((n for n in provider.fetch_filing_index(cik, accession) if n.endswith("_htm.xml")), None)
                if name is None:
                    continue
                url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{name}"
                classes = cover_classes(provider.fetch_filing_document(url).path.read_bytes())
                rows = cover_rows(classes, terms[instrument_id], accession, filed) if classes else []
                new.extend({**row, "instrument_id": instrument_id} for row in rows)
        except (SecEdgarError, ValueError, ElementTree.ParseError):
            continue  # this instrument is read again next run
    appended: list[dict[str, Any]] = []
    by_id = stored.groupby(stored["instrument_id"].astype(str), sort=False)
    for instrument_id in dict.fromkeys(row["instrument_id"] for row in new):
        mine = by_id.get_group(instrument_id) if instrument_id in by_id.groups else stored.iloc[0:0]
        combined, count = store.append_period_rows(mine, instrument_id, [row for row in new if row["instrument_id"] == instrument_id])
        appended.extend(combined.iloc[len(combined) - count:].to_dict("records") if count else [])
    if appended:
        store._write(paths["periods"], store._concat([stored, pd.DataFrame(appended, columns=store.PERIOD_COLUMNS)], store.PERIOD_COLUMNS))
    return len(appended)


def _linkbase(provider: Any, cik: str, accession: str) -> bytes | None:
    """The filing's presentation linkbase (``*_pre.xml``, else the ``.xsd`` that may embed it); None when it has neither."""

    names = provider.fetch_filing_index(cik, accession)
    name = next((n for n in names if n.endswith("_pre.xml")), None) or next((n for n in names if n.endswith(".xsd")), None)
    if name is None:
        return None
    url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{name}"
    return provider.fetch_filing_document(url).path.read_bytes()
