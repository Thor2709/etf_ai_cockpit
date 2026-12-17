"""Balance-sheet face proof from a filing's presentation linkbase (fix 5: T-A01 claims, OD-9).

The face of a balance sheet presents every claim between liabilities and parent equity as its own caption:
temporary (mezzanine) equity (Reg S-X 5-02.27, ASC 480-10-S99-3A), preferred stock and non-controlling
interest (Reg S-X 5-02). A face without such a caption states a zero for that claim. This module turns the
compiled parser's flags (``etf_kernels.balance_sheet_face``) into sec_edgar period rows with those zeros, and
fetches each 10-K / 10-Q filing once (one ``index.json`` and one linkbase), incrementally by accession.

A face row carries only claims that no stored sec_edgar row of the same period states; it never overrides a
reported value. Its currency and identity come from the stored period row.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import etf_kernels
import pandas as pd

from etf_cockpit.data import stock_fundamentals as store

FACE_REF = "sec_face:"
FORMS = {"10-K": "FY", "10-Q": "Q"}
CLAIMS = ("temporary_equity", "preferred_equity", "minority_interest")  # flag positions 1, 2, 3
BATCH = 200  # linkbases held in memory per parse batch


def filings(submissions: Mapping[str, Any]) -> list[tuple[str, str, str, str]]:
    """(accession, period type, report date, filing date) of the first original 10-K / 10-Q per report date."""

    recent = (submissions.get("filings") or {}).get("recent") or {}
    first: dict[tuple[str, str], tuple[str, str, str, str]] = {}
    for accession, form, report, filed in zip(recent.get("accessionNumber", ()), recent.get("form", ()),
                                              recent.get("reportDate", ()), recent.get("filingDate", ())):
        kind = FORMS.get(str(form))
        if kind is None or not report or not filed:
            continue
        key = (kind, str(report))
        if key not in first or str(filed) < first[key][3]:
            first[key] = (str(accession), kind, str(report), str(filed))
    return sorted(first.values(), key=lambda item: (item[2], item[1]))


def face_rows(period_rows: Sequence[Mapping[str, Any]], accession: str, period_type: str, period_end: str, filed: str,
              flags: tuple[bool, bool, bool, bool]) -> list[dict[str, Any]]:
    """Face-evidence rows for one filing: a derived zero for each claim the face does not present and no stored row states."""

    found, *present = flags
    if not found:
        return []
    mine = [row for row in period_rows if str(row.get("period_end"))[:10] == period_end
            and str(row.get("period_type")) == period_type and str(row.get("source")) == "sec_edgar"]
    if not mine:
        return []
    zeros = [name for name, shown in zip(CLAIMS, present)
             if not shown and not any(pd.notna(row.get(name)) for row in mine)]
    if not zeros:
        return []
    base = max(mine, key=lambda row: str(row.get("known_at")))
    currency = str(base.get("currency") or "")
    row: dict[str, Any] = {
        "period_end": period_end, "period_type": period_type, "fiscal_year": base.get("fiscal_year"),
        "currency": currency, "source": "sec_edgar", "source_ref": FACE_REF + accession, "known_at": filed,
        **{name: base.get(name) for name in store.IDENTITY_FIELDS},
        "value_status": json.dumps({name: "derived" for name in zeros}, sort_keys=True),
    }
    for name in zeros:
        row[name], row[f"{name}_currency"] = 0.0, currency
    return [row]


def _needed(rows: pd.DataFrame, since: date) -> set[tuple[str, str]]:
    """(period type, period end) of stored sec_edgar periods since ``since`` that lack a stated claim."""

    sec = rows.loc[rows["source"].astype(str).eq("sec_edgar") & rows["period_type"].astype(str).isin(FORMS.values())]
    sec = sec.loc[pd.to_datetime(sec["period_end"], errors="coerce").dt.date.ge(since)]
    stated = sec.groupby([sec["period_type"].astype(str), sec["period_end"].astype(str).str[:10]])[list(CLAIMS)].count()
    return {key for key, counts in stated.iterrows() if (counts == 0).any()}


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
    jobs: list[tuple[str, str, str, str, str, str]] = []  # instrument, cik, accession, type, report, filed
    for instrument_id, cik in targets.items():
        if instrument_id not in by_id.groups:
            continue
        needed = _needed(by_id.get_group(instrument_id), since)
        if not needed:
            continue
        submissions = json.loads(provider.fetch_submissions(cik).path.read_bytes())
        jobs.extend((instrument_id, cik, *filing) for filing in filings(submissions)
                    if (filing[1], filing[2]) in needed and filing[0] not in done)
    added: list[dict[str, Any]] = []
    for start in range(0, len(jobs), BATCH):
        chunk, documents = [], []
        for job in jobs[start:start + BATCH]:
            document = _linkbase(provider, job[1], job[2])
            if document is not None:
                chunk.append(job)
                documents.append(document)
        for (instrument_id, _, accession, kind, report, filed), flags in zip(chunk, etf_kernels.balance_sheet_face(documents)):
            rows = face_rows(by_id.get_group(instrument_id).to_dict("records"), accession, kind, report, filed, flags)
            added.extend({**row, "instrument_id": instrument_id} for row in rows)
        if progress:
            progress(f"balance faces: {min(start + BATCH, len(jobs))} of {len(jobs)} filings read, {len(added)} rows")
    if not added:
        return 0
    frame, count = stored, 0
    for instrument_id in dict.fromkeys(row["instrument_id"] for row in added):
        frame, appended = store.append_period_rows(frame, instrument_id, [row for row in added if row["instrument_id"] == instrument_id])
        count += appended
    store._write(paths["periods"], frame)
    return count


def _linkbase(provider: Any, cik: str, accession: str) -> bytes | None:
    """The filing's presentation linkbase (``*_pre.xml``, else the ``.xsd`` that may embed it); None when it has neither."""

    names = provider.fetch_filing_index(cik, accession)
    name = next((n for n in names if n.endswith("_pre.xml")), None) or next((n for n in names if n.endswith(".xsd")), None)
    if name is None:
        return None
    url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{name}"
    return provider.fetch_filing_document(url).path.read_bytes()
