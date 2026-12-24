"""Central-bank rates for the EUR FX store (owner decision OD-1 = b; ADR-0003).

A rate is available at its ECB publish time, 16:00 Frankfurt time on the rate day; a rate fetched before that time
(should the ECB publish early) is live and available at its fetch time. Rows keep the published direction: EXR
``D.USD.EUR.SP00.A`` = USD per EUR is stored as pair ``EUR/USD``. ``prefer_ecb_rates`` keeps one rate per day and
currency in the store.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import csv
from datetime import date, datetime
from pathlib import Path
import io
import json

import pandas as pd

from etf_cockpit.core.paths import RAW_DIR, SNAPSHOTS_DIR
from etf_cockpit.data.fx_data import (
    ECB_FX_SOURCE, ECB_PUBLICATION, FX_CLEAN_PATH, LIVE_INGESTION, FxImportCommit, commit_fx_import, ecb_publish_time,
    load_fx_rates, merge_fx_rows,
)
from etf_cockpit.data.macro_warehouse import fetch_bytes, fetch_time, legal_terms_block
from etf_cockpit.data.providers import ProviderResult

_URL = "https://data-api.ecb.europa.eu/service/data/EXR/D.{currencies}.EUR.SP00.A?startPeriod={start}&format=csvdata"
_CBC_TWD_URL = "https://cpx.cbc.gov.tw/api/OpenData/FTDOpenData_Day"


def parse_ecb_fx_csv(content: bytes, *, fetched_at: datetime) -> pd.DataFrame:
    """FX store rows from an ECB EXR ``csvdata`` payload of daily reference rates; a blank value is skipped, never filled."""

    fetched = pd.Timestamp(fetch_time(fetched_at))
    rows = []
    for row in csv.DictReader(io.StringIO(content.decode("utf-8-sig"))):
        value = (row["OBS_VALUE"] or "").strip()
        if not value:
            continue
        if (row["FREQ"].strip(), row["CURRENCY_DENOM"].strip(), row["EXR_TYPE"].strip(), row["EXR_SUFFIX"].strip()) != ("D", "EUR", "SP00", "A"):
            raise ValueError(f"not a daily ECB euro reference rate: {row['KEY'].strip()}")
        rows.append({
            "as_of_date": date.fromisoformat(row["TIME_PERIOD"].strip()), "base_currency": "EUR",
            "quote_currency": row["CURRENCY"].strip(), "rate": float(value), "provider_symbol": row["KEY"].strip(),
        })
    frame = pd.DataFrame(rows, columns=["as_of_date", "base_currency", "quote_currency", "rate", "provider_symbol"])
    frame.insert(3, "pair", frame["base_currency"] + "/" + frame["quote_currency"])
    frame["source"] = ECB_FX_SOURCE
    published = ecb_publish_time(frame["as_of_date"])
    live = published.gt(fetched)
    frame["ingested_at"] = fetched
    frame["available_at"] = published.where(~live, fetched)
    frame["availability_basis"] = pd.Series(ECB_PUBLICATION, index=frame.index).where(~live, LIVE_INGESTION)
    return frame.loc[frame["as_of_date"].le(fetched.date())].reset_index(drop=True)


def fetch_ecb_fx(
    currencies: Iterable[str], *, start: date, transport: Callable[[str], bytes] | None = None,
) -> pd.DataFrame:
    """Fetch the daily ECB reference rates of ``currencies`` against EUR from ``start`` (network; not run in tests)."""

    blocked = legal_terms_block("ecb")
    if blocked:
        raise ValueError(f"ECB FX blocked: {blocked}")
    url = _URL.format(currencies="+".join(sorted({str(code).strip().upper() for code in currencies})), start=start.isoformat())
    payload = transport(url) if transport else fetch_bytes(url, {"User-Agent": "ETF AI Evidence Cockpit/1.0", "Accept": "text/csv"})
    return parse_ecb_fx_csv(payload, fetched_at=fetch_time(None))


def fetch_twd_eur_legs(*, start: date, end: date, transport: Callable[[str], bytes] | None = None) -> pd.DataFrame:
    """Return native USD/TWD and EUR/USD quotes for dates present in both sources."""
    blocked = legal_terms_block("cbc")
    if blocked:
        raise ValueError(f"CBC FX blocked: {blocked}")
    payload = transport(_CBC_TWD_URL) if transport else fetch_bytes(
        _CBC_TWD_URL, {"User-Agent": "ETF AI Evidence Cockpit/1.0", "Accept": "application/json"},
    )
    fetched_at = fetch_time(None)
    observations = json.loads(payload)
    if not isinstance(observations, list):
        raise ValueError("invalid CBC exchange-rate response")
    rows = []
    for observation in observations:
        day = date.fromisoformat(observation["日期"])
        if start <= day < end and day <= fetched_at.date():
            rows.append({"as_of_date": day, "rate": float(observation["NTD_USD"])})
    if not rows:
        return pd.DataFrame()
    twd = pd.DataFrame(rows).assign(
        pair="USD/TWD", base_currency="USD", quote_currency="TWD", source="cbc",
        provider_symbol="FTDOpenData_Day.NTD_USD", ingested_at=fetched_at,
        available_at=fetched_at, availability_basis=LIVE_INGESTION,
    )
    usd = fetch_ecb_fx(["USD"], start=start, transport=transport)
    dates = set(twd["as_of_date"]) & set(usd["as_of_date"])
    return pd.concat([twd.loc[twd["as_of_date"].isin(dates)], usd.loc[usd["as_of_date"].isin(dates)]], ignore_index=True)


def retain_first_cbc_observation(stored: pd.DataFrame, incoming: pd.DataFrame) -> pd.DataFrame:
    """Keep the stored availability of an unchanged, final CBC quote."""
    if stored.empty or "source" not in stored or not incoming["source"].eq("cbc").any():
        return incoming
    cbc = incoming["source"].eq("cbc")
    old = stored.loc[stored["source"].eq("cbc") & stored["pair"].eq("USD/TWD"), ["as_of_date", "rate"]].copy()
    current = incoming.loc[cbc, ["as_of_date", "rate"]].copy()
    old["as_of_date"] = pd.to_datetime(old["as_of_date"]).dt.date
    current["as_of_date"] = pd.to_datetime(current["as_of_date"]).dt.date
    old_rates, current_rates = old.set_index("as_of_date")["rate"].align(current.set_index("as_of_date")["rate"], join="inner")
    if not old_rates.eq(current_rates).all():
        raise ValueError("CBC returned a conflicting quote for a recorded session")
    return incoming.loc[~(cbc & pd.to_datetime(incoming["as_of_date"]).dt.date.isin(old_rates.index))]


def commit_ecb_fx(
    rows: pd.DataFrame, *, clean_path: Path = FX_CLEAN_PATH, raw_dir: Path = RAW_DIR / "fx", snapshots_dir: Path = SNAPSHOTS_DIR / "fx",
) -> FxImportCommit:
    """Merge ECB rows into the FX store: a new ECB row replaces the stored row of its day and pair."""

    merged = merge_fx_rows(load_fx_rates(clean_path), rows)
    result = ProviderResult(ECB_FX_SOURCE, "fx", "ok", f"Merged {len(rows)} ECB reference rates.", merged)
    return commit_fx_import(result, clean_path=clean_path, raw_dir=raw_dir, snapshots_dir=snapshots_dir)
