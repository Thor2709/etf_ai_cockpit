from __future__ import annotations

import hashlib
import json
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.application import daily_paper, snapshot_builder
from etf_cockpit.application.data_service import DataService
from etf_cockpit.application.headless_session import HeadlessSession
from etf_cockpit.core.config import UniverseConfig, load_config
from etf_cockpit.core.frame_signature import json_records_sha256
from etf_cockpit.core.paths import ROOT
from etf_cockpit.data import duckdb_store


def _allocate_too_much() -> None:
    raise MemoryError("x")


def test_j11_3_failed_stage_keeps_its_traceback(monkeypatch, tmp_path: Path) -> None:
    with pytest.raises(daily_paper._StageFailure) as caught:
        daily_paper._call("rescore", _allocate_too_much)
    failure = caught.value
    assert failure.reason == "MemoryError: x"  # the status line stays one line
    assert "Traceback (most recent call last)" in failure.traceback_text
    assert "_allocate_too_much" in failure.traceback_text

    monkeypatch.setattr(daily_paper, "_paper_stages", lambda *_args: "complete")
    monkeypatch.setattr(daily_paper, "_refresh", lambda _root: (SimpleNamespace(), "refreshed"))
    monkeypatch.setattr(daily_paper, "_rescore", lambda _session: _allocate_too_much())
    result = daily_paper.run_daily_paper(tmp_path)
    assert result.stage == "rescore" and result.details["error"] == "MemoryError: x"
    assert "Traceback (most recent call last)" in result.details["traceback"]
    assert "_allocate_too_much" in result.details["traceback"]


J11_4_ROWS = 100_000  # 20 instruments; a store of 2,000,000 rows took 9 minutes under tracemalloc (CI time)
J11_4_SESSIONS = 5_000  # the live table: about 5,100 rows per instrument
# T-J11b (X-18): the limit that the PR records, a tracemalloc peak of the stage on 100,000 rows. Measured 2026-12-11:
# 186 MiB before the change, 122 MiB after it; the limit is the "after" value plus 15 %.
# (At 2,000,000 rows: 3,724 MiB before, 2,431 MiB after.)
J11_4_PEAK_LIMIT_MIB = 140
J11_4_BEFORE_MIB = 186  # peak of the BASE2 code on the same store; the change must stay below 80 % of it


def _live_shaped_prices(ids: list[str]) -> pd.DataFrame:
    """The 21 columns of the live price table (6 of them strings once read: date, etf_id, currency, provider_symbol,
    source, calendar_identity); the name of the 21st column is not known without reading the live table."""

    sessions = pd.bdate_range(end="2026-12-04", periods=J11_4_SESSIONS)
    rows = len(ids) * J11_4_SESSIONS
    close = np.abs(50 + np.random.default_rng(0).standard_normal(rows).cumsum() * 0.01) + 1.0
    stamp = pd.Timestamp("2026-12-05", tz="UTC")
    return pd.DataFrame({
        "date": np.tile(sessions.date, len(ids)), "etf_id": np.repeat(np.array(ids, dtype=object), J11_4_SESSIONS),
        "open": close, "high": close * 1.01, "low": close * 0.99, "close": close, "adjusted_close": close,
        "volume": np.full(rows, 1000.0), "currency": "EUR",
        "provider_symbol": np.repeat(np.array([f"{i}.DE" for i in ids], dtype=object), J11_4_SESSIONS),
        "source": "yfinance", "is_adjusted": True, "dividends": np.zeros(rows), "stock_splits": np.zeros(rows),
        "capital_gains": np.zeros(rows), "actions_evidenced": True, "ingested_at": stamp, "known_at": stamp,
        "available_at": stamp, "calendar_identity": None, "extra_float": np.zeros(rows),
    })


def test_j11_4_rescore_of_a_live_shaped_store_stays_inside_the_memory_limit(monkeypatch, tmp_path: Path) -> None:
    ids = [f"WPX{number:04d}" for number in range(J11_4_ROWS // J11_4_SESSIONS)]
    config = load_config()
    template = next(etf for etf in config.universe.etfs if etf.id in set(config.universe.enabled_ids))
    config = config.model_copy(update={"universe": UniverseConfig(etfs=[
        template.model_copy(update={"id": item, "ticker": item, "isin": None, "provider_symbol": None}) for item in ids
    ])})
    path = tmp_path / "prices_daily.parquet"
    duckdb_store.write_prices(_live_shaped_prices(ids), path)
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", path)
    monkeypatch.setattr(snapshot_builder, "load_config", lambda: config)
    # The candidate analysis fetches a few candidates from Yahoo: it is not the memory site, so it is stubbed.
    monkeypatch.setattr(DataService, "run_yfinance_candidate_analysis", lambda self, **_kw: "stub")
    session = HeadlessSession(SimpleNamespace(config=config), root=ROOT)

    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        message = daily_paper._rescore(session)
        peak_mib = tracemalloc.get_traced_memory()[1] / 2**20
    finally:
        tracemalloc.stop()

    assert message == "stub"
    assert len(session.snapshot.prices) == J11_4_ROWS
    print(f"J11-4 peak {peak_mib:.0f} MiB")
    assert peak_mib < J11_4_PEAK_LIMIT_MIB
    assert peak_mib < 0.8 * J11_4_BEFORE_MIB


def test_j11_5_chunked_records_digest_equals_the_whole_list_digest() -> None:
    frame = pd.DataFrame({"etf_id": ["A", "B\u00e9", "C", "D", "E", "F", "G"], "volume": [1.0, None, 3.5, 4.0, None, 6.0, 7.0],
                          "date": ["2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]})
    frame["volume"] = frame["volume"].map(lambda value: None if pd.isna(value) else float(value))
    whole = hashlib.sha256(json.dumps(frame.to_dict(orient="records"), sort_keys=True, separators=(",", ":"),
                                      default=str).encode("utf-8")).hexdigest()
    for rows in (1, 3, 7, 50_000):  # more chunks than rows, uneven, exactly one, default
        assert json_records_sha256(frame, chunk_rows=rows) == whole
    empty = frame.iloc[0:0]
    assert json_records_sha256(empty) == hashlib.sha256(b"[]").hexdigest()
    with pytest.raises(ValueError):
        json_records_sha256(pd.DataFrame({"x": [1.0, float("nan")]}), allow_nan=False, chunk_rows=1)
