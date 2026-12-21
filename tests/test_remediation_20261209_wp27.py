"""T-L10 (WP27): digest-checked worker frame, bounded read from one handle, sanitised export pack (AUD-036)."""

from __future__ import annotations

import pathlib
import sqlite3
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.application import score_backfill
from etf_cockpit.chatgpt_bridge import export_pack as ep
from etf_cockpit.core import http_fetch
from etf_cockpit.data import local_storage
from etf_cockpit.data.replay_membership import ListingHistory
from etf_cockpit.security.policy import SecurityPolicyError, read_bounded_file


def _run(note: list[object]) -> score_backfill._RunPrices:
    frame = pd.DataFrame(
        {
            "date": pd.to_datetime(["2024-01-02", "2024-01-03"]).date,
            "etf_id": ["AAA", "BBB"],
            "close": [1.0, 2.0],
            "note": pd.Series(note, dtype=object),  # NaN in a text column: stored pickled
        }
    )
    return score_backfill._RunPrices.parse(frame, ListingHistory())


def test_l10_1_run_frame_digest(tmp_path, monkeypatch) -> None:
    path = tmp_path / "frame.arrow"
    run = _run(["a", np.nan])
    digest = score_backfill._write_run_frame(path, run)
    back = score_backfill._read_run_frame(path, run.membership, digest)
    assert back.prices["note"].iloc[0] == "a" and np.isnan(back.prices["note"].iloc[1])

    score_backfill._write_run_frame(path, _run(["evil", np.nan]))  # replaced after the parent wrote it
    called: list[bytes] = []

    def _no_loads(payload, *args, **kwargs):
        called.append(payload)
        raise AssertionError("pickle.loads must not run on a changed frame")

    monkeypatch.setattr(score_backfill.pickle, "loads", _no_loads)
    with pytest.raises(ValueError, match="changed after it was written"):
        score_backfill._read_run_frame(path, run.membership, digest)
    assert not called


class _Handle:
    def __init__(self, inner, reads: list[int]) -> None:
        self._inner, self._reads = inner, reads

    def __enter__(self):
        self._inner.__enter__()
        return self

    def __exit__(self, *exc):
        return self._inner.__exit__(*exc)

    def read(self, size: int = -1):
        self._reads.append(size)
        return self._inner.read(size)


def test_l10_2_bounded_read_asks_for_one_byte_more_than_the_limit(tmp_path, monkeypatch) -> None:
    exact, big = tmp_path / "exact.bin", tmp_path / "big.bin"
    exact.write_bytes(b"0123456789")
    big.write_bytes(b"x" * 1000)
    reads: list[int] = []
    original = pathlib.Path.open

    def spy(self, *args, **kwargs):
        return _Handle(original(self, *args, **kwargs), reads)

    monkeypatch.setattr(pathlib.Path, "open", spy)
    assert read_bounded_file(exact, max_bytes=10) == b"0123456789"
    assert reads == [11]
    reads.clear()
    with pytest.raises(SecurityPolicyError, match="safety limit"):
        read_bounded_file(big, max_bytes=10)
    assert reads == [11]


def test_l10_3_export_pack_neutralises_formula_cells(tmp_path, monkeypatch) -> None:
    rows = [{"etf_id": value} for value in ("=CMD()", "@x", "-1.5")]
    monkeypatch.setattr(ep, "_signal_rows", lambda signals, config: rows)
    monkeypatch.setattr(ep, "allocation_frame", lambda config, holdings: pd.DataFrame())
    monkeypatch.setattr(ep, "_audit_portfolio_holdings", lambda config, allocation, holdings: [])
    stop = RuntimeError("signal table written")

    def _stop(*_args, **_kwargs):
        raise stop

    monkeypatch.setattr(ep, "_features_known_by", _stop)
    config = SimpleNamespace(
        targets=SimpleNamespace(base_currency="EUR"),
        risks=SimpleNamespace(portfolio_limits=SimpleNamespace(model_dump=lambda: {})),
    )
    holdings = pd.DataFrame({"market_value_eur": [1.0], "current_weight": [0.5]})
    from datetime import date

    with pytest.raises(RuntimeError, match="signal table written"):
        ep._stage_review_pack(
            tmp_path / "pack", config, holdings, pd.DataFrame(), [], None,
            as_of_date=date(2026, 1, 2), data_report=None, publish_guard=None,
        )
    lines = (tmp_path / "pack" / "02_signal_table.csv").read_text(encoding="utf-8").splitlines()
    assert [line.split(",")[0] for line in lines[1:]] == ["'=CMD()", "'@x", "-1.5"]


def test_l10_4_read_only_snapshot_fails_closed_under_an_active_journal(tmp_path) -> None:
    writer = local_storage.connect_storage(tmp_path)
    try:
        writer.execute("CREATE TABLE pin (v INTEGER)")
        writer.execute("INSERT INTO pin VALUES (7)")
        writer.commit()
        with pytest.raises(local_storage.StorageSchemaError, match="active SQLite journal"):
            local_storage.connect_storage_read_only(tmp_path)
    finally:
        writer.close()
    reader = local_storage.connect_storage_read_only(tmp_path)
    try:
        assert reader.execute("SELECT v FROM pin").fetchone()[0] == 7
        with pytest.raises(sqlite3.OperationalError):
            reader.execute("INSERT INTO pin VALUES (8)")
    finally:
        reader.close()


def test_l10_5_requests_get_checked_empty_location_ends_at_the_limit() -> None:
    calls: list[str] = []

    def get(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(status_code=302, headers={"Location": ""})

    first = "https://data.example.test/a"
    with pytest.raises(ValueError, match="source_redirect_limit"):
        http_fetch.requests_get_checked(get, first, allowed=http_fetch.same_host_https(first), max_redirects=3)
    assert calls == [first] * 4

    other: list[str] = []

    def get_other(url, **kwargs):
        other.append(url)
        return SimpleNamespace(status_code=302, headers={"Location": "https://evil.example.test/x"})

    with pytest.raises(ValueError, match="source_redirect_not_supported"):
        http_fetch.requests_get_checked(get_other, first, allowed=http_fetch.same_host_https(first), max_redirects=3)
    assert other == [first]
