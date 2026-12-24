"""PR-3b: the weekly SEC evidence refresh (INT-06, INT-17, INT-18) with a fake SEC transport."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import statistics
from types import SimpleNamespace
from urllib.error import HTTPError

import pandas as pd
import pytest

from etf_cockpit.application import sec_evidence_refresh as ser
from etf_cockpit.data.bitemporal import BitemporalStore
from etf_cockpit.data.earnings_surprise import DATASET_ID
from etf_cockpit.data.sec_edgar_provider import SecEdgarProvider
from etf_cockpit.data.stock_fundamentals import SNAPSHOT_COLUMNS, store_paths
from tests.test_earnings_surprise import _REVENUE, _case

AGENT = "ETF AI Cockpit tests research@company.org"
NOW = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)
FIXTURES = Path(__file__).parent / "fixtures"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK0000777001.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK0000777001.json"


def _shift(value):
    """The `_case()` issuer moved four years later, so its last quarter is reported in 2026."""
    if isinstance(value, dict):
        return {key: _shift(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_shift(item) for item in value]
    return re.sub(r"20(19|2[0-3])", lambda m: str(int(m[0]) + 4), value) if isinstance(value, str) else value


def _sec_documents(filings: tuple[tuple[str, str, str, str, str, str], ...] = ()) -> dict[str, bytes]:
    """companyfacts and submissions; ``filings`` adds (accession, form, filed, accepted, items, primary document) rows."""
    facts, submissions = (_shift(item) for item in _case())
    facts["cik"] = submissions["cik"] = 777001
    recent = submissions["filings"]["recent"]
    recent["primaryDocument"] = [""] * len(recent["accessionNumber"])
    for row in filings:
        for column, value in zip(("accessionNumber", "form", "filingDate", "acceptanceDateTime", "items", "primaryDocument"), row):
            recent[column].append(value)
    return {FACTS_URL: json.dumps(facts).encode(), SUBMISSIONS_URL: json.dumps(submissions).encode()}


class FakeSec:
    """Serves fixed bytes per URL and records every request; an unknown URL is a 404, never a real request."""

    def __init__(self, documents: dict[str, bytes]):
        self.documents, self.calls = documents, []

    def __call__(self, url: str, _headers: dict[str, str]):
        self.calls.append(url)
        return (self.documents[url], 200, {}) if url in self.documents else (b"", 404, {})


def _setup(tmp_path: Path, documents: dict[str, bytes]) -> tuple[SimpleNamespace, FakeSec, SecEdgarProvider]:
    snapshots = pd.DataFrame([
        {"instrument_id": "ZZA", "known_at": "2026-10-01T00:00:00+00:00", "source": "yfinance", "status": "ok", "country": "United States", "cik": "0000777001"},
        {"instrument_id": "SAP", "known_at": "2026-10-01T00:00:00+00:00", "source": "yfinance", "status": "ok", "country": "Germany"},
    ], columns=SNAPSHOT_COLUMNS)
    path = store_paths(tmp_path)["snapshots"]
    path.parent.mkdir(parents=True, exist_ok=True)
    snapshots.to_parquet(path)
    config = SimpleNamespace(
        universe=SimpleNamespace(etfs=[
            {"id": "ZZA", "name": "ZZA Corp", "instrument_type": "stock", "provider_symbol": "ZZA", "enabled": True},
            {"id": "SAP", "name": "SAP SE", "instrument_type": "stock", "provider_symbol": "SAP.DE", "enabled": True},
        ]),
        targets=SimpleNamespace(positions={"ZZA": object()}),
    )
    fake = FakeSec(documents)
    return config, fake, SecEdgarProvider(AGENT, cache_dir=tmp_path / "sec_cache", transport=fake, rate_limit_seconds=0)


def _sue(i: int) -> float:
    history = [_REVENUE[j] - _REVENUE[j - 4] for j in range(max(4, i - 8), i)]
    return (_REVENUE[i] - _REVENUE[i - 4] - statistics.fmean(history)) / statistics.stdev(history)


def test_int06_weekly_refresh_stores_sec_receipt_earnings_rows_once_and_skips_non_us_issuers(tmp_path: Path, monkeypatch) -> None:
    from etf_cockpit.features.feature_store import LocalFeatureStore

    config, fake, provider = _setup(tmp_path, _sec_documents())
    first = ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert first["earnings_rows"] > 0
    assert first["reasons"]["SAP"] == "non_us_issuer"
    assert all("SAP" not in url for url in fake.calls)
    with BitemporalStore(tmp_path) as store:
        rows = store.observations(DATASET_ID, entity_id="ZZA")
    assert rows and all(datetime.fromisoformat(row.available_at) >= datetime.fromisoformat(row.value["sec_receipt_time"]) for row in rows)
    monkeypatch.setattr(LocalFeatureStore, "register_feature", lambda *_a: pytest.fail("the page reader must not write"))

    calls = len(fake.calls)
    again = ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert again["earnings_rows"] == 0
    assert set(fake.calls[calls:]) <= {FACTS_URL, SUBMISSIONS_URL}

    before_10q = datetime(2026, 5, 1, tzinfo=timezone.utc)  # the 2026Q1 figure is filed in the 10-Q of 05-05
    value, _detail, reason = ser.sue_revenue_feature(tmp_path, "ZZA", before_10q)
    assert value == pytest.approx(_sue(11)) and reason is None
    assert ser.sue_revenue_feature(tmp_path, "ZZA", datetime(2026, 6, 15, tzinfo=timezone.utc))[0] == pytest.approx(_sue(12))
    assert ser.sue_revenue_feature(tmp_path, "ZZA", NOW)[0] == pytest.approx(_sue(13))  # 2026Q2, filed 08-05
    value, detail, reason = ser.sue_revenue_feature(tmp_path, "ZZA", datetime(2020, 1, 1, tzinfo=timezone.utc))
    assert (value, detail) == (None, "—") and reason


ACC_F4 = "0000777001-26-000001"
F4_URL = "https://www.sec.gov/Archives/edgar/data/777001/000077700126000001/form4.xml"


def test_int17_new_form4_filings_are_stored_at_acceptance_and_never_fetched_twice(tmp_path: Path, monkeypatch) -> None:
    pytest.importorskip("edgar")
    documents = _sec_documents((
        (ACC_F4, "4", "2026-08-13", "2026-08-13T12:00:00.000Z", "", "xslF345X05/form4.xml"),
        ("0000777001-26-000002", "4", "2026-01-02", "2026-01-02T12:00:00.000Z", "", "old.xml"),  # older than 120 days
        ("0000777001-26-000003", "4", "2026-09-01", "", "", "noacceptance.xml"),  # no acceptance time: fail closed
    ))
    xml = (FIXTURES / "sec_ownership" / "form4_mixed.xml").read_bytes()
    documents[F4_URL] = xml.replace(b"<issuerCik>0000012345</issuerCik>", b"<issuerCik>0000777001</issuerCik>")
    config, fake, provider = _setup(tmp_path, documents)

    with monkeypatch.context() as patch:  # without the parser no Form 4 is downloaded only to be dropped
        patch.setattr(ser, "find_spec", lambda _name: None)
        missing = ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert missing["insider_rows"] == 0 and F4_URL not in fake.calls and "edgartools" in missing["reasons"]["ZZA"]

    first = ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert first["insider_rows"] == 1 and fake.calls.count(F4_URL) == 1
    assert not any(name in url for url in fake.calls for name in ("old.xml", "noacceptance.xml"))
    assert "0000777001-26-000003" in first["reasons"]["ZZA"]
    with BitemporalStore(tmp_path) as store:
        (row,) = store.observations(ser.INSIDER_DATASET, entity_id="ZZA")
    accepted = datetime(2026, 8, 13, 12, tzinfo=timezone.utc)
    assert datetime.fromisoformat(row.available_at) == datetime.fromisoformat(row.value["known_at"]) == accepted
    assert row.availability_confidence == "exact"

    again = ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert again["insider_rows"] == 0 and fake.calls.count(F4_URL) == 1

    name = "insider_net_open_market_shares"
    assert ser.insider_features(tmp_path, "ZZA", "0000777001", NOW)[name].value == 1300.0
    early = ser.insider_features(tmp_path, "ZZA", "0000777001", datetime(2026, 8, 13, 11, tzinfo=timezone.utc))[name]
    assert (early.value, early.reason) == (None, "no_insider_filing_known_by_decision_time")


ACC_8K, ACC_10K = "0000777001-26-000010", "0000777001-26-000004"
EIGHT_K_URL = f"https://www.sec.gov/Archives/edgar/data/777001/{ACC_8K}.txt"
TEN_K_URL = f"https://www.sec.gov/Archives/edgar/data/777001/{ACC_10K}.txt"


def _filing_documents() -> dict[str, bytes]:
    documents = _sec_documents((
        (ACC_8K, "8-K", "2026-07-30", "2026-07-30T20:15:00.000Z", "2.02,9.01", "ex991.htm"),  # the 2026Q2 release
        (ACC_10K, "10-K", "2026-02-27", "2026-02-27T21:30:00.000Z", "", "form10k.htm"),
    ))
    directory = FIXTURES / "sec_filing_documents"
    documents[EIGHT_K_URL] = (directory / "8k_earnings.txt").read_bytes()
    documents[TEN_K_URL] = (directory / "10k_sections.txt").read_bytes()
    return documents


def _count_8k_parses(monkeypatch) -> list[str]:
    parsed: list[str] = []
    real = ser.fetch_8k
    monkeypatch.setattr(ser, "fetch_8k", lambda provider, cik, accession, **kw: parsed.append(accession) or real(provider, cik, accession, **kw))
    return parsed


def test_int18_8k_release_time_reaches_the_earnings_rows_and_the_latest_10k_of_a_position_is_searchable(tmp_path: Path, monkeypatch) -> None:
    import sqlite3

    from etf_cockpit.application.research_evidence import search_document_chunks
    from etf_cockpit.data.document_chunks import CHUNK_STORE_NAME

    pytest.importorskip("edgar")
    config, fake, provider = _setup(tmp_path / "unheld", _filing_documents())
    config.targets.positions = {}
    ser.refresh_sec_evidence(config, root=tmp_path / "unheld", provider=provider, now=NOW)
    assert EIGHT_K_URL in fake.calls and TEN_K_URL not in fake.calls  # 10-K scope: target positions only

    config, fake, provider = _setup(tmp_path, _filing_documents())
    first = ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert first["ten_k_chunks"] == 2
    with BitemporalStore(tmp_path) as store:
        stored = {(o.value["event_key"], o.value["feature"]): o.value for o in store.observations(DATASET_ID, entity_id="ZZA")}
    assert stored[("2026-06-30", "sue_revenue_v2")]["public_announcement_time"] == "2026-07-30T20:05:00+00:00"
    assert stored[("2026-06-30", "sue_revenue_v2")]["sec_receipt_time"] == "2026-07-30T20:15:00+00:00"

    hits = search_document_chunks(tmp_path, "competition larger vendors", as_of="2026-03-01T00:00:00Z")["hits"]
    assert hits and hits[0]["source_id"].endswith(":risk_factors")
    assert search_document_chunks(tmp_path, "competition", as_of="2026-02-27T21:00:00Z")["hits"] == []  # before acceptance

    def chunk_count() -> int:
        with sqlite3.connect(tmp_path / "data" / CHUNK_STORE_NAME) as connection:
            return connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]

    count, calls = chunk_count(), len(fake.calls)
    parsed = _count_8k_parses(monkeypatch)
    again = ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert (again["earnings_rows"], again["ten_k_chunks"], chunk_count()) == (0, 0, count)
    assert ACC_8K not in parsed  # a parsed 8-K is never read again
    assert set(fake.calls[calls:]) <= {FACTS_URL, SUBMISSIONS_URL}  # the 10-K comes from the raw cache


def test_an_8k_full_submission_is_parsed_in_memory_and_only_its_ledger_row_is_kept(tmp_path: Path) -> None:
    import hashlib

    pytest.importorskip("edgar")
    documents = _filing_documents()
    config, fake, provider = _setup(tmp_path, documents)
    ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert EIGHT_K_URL in fake.calls
    stored = [path.name for path in (tmp_path / "sec_cache" / "filings").glob("*")]
    assert not [name for name in stored if name.startswith(ACC_8K)]  # no raw 8-K on disk
    assert [name for name in stored if name.startswith(ACC_10K)]  # the position's 10-K stays cached
    with BitemporalStore(tmp_path) as store:
        (row,) = store.observations(ser.EIGHT_K_DATASET, entity_id="ZZA")
    assert row.source_checksum == row.value["source_sha256"] == hashlib.sha256(documents[EIGHT_K_URL]).hexdigest()


def test_the_weekly_8k_parse_skips_the_earnings_tables_so_a_table_failure_still_stores_the_release_time(tmp_path: Path, monkeypatch) -> None:
    pytest.importorskip("edgar")
    from etf_cockpit.data import sec_filing_documents as sfd

    real = sfd._edgar()

    def broken_tables(_filing):
        raise RuntimeError("table parser failed")

    monkeypatch.setattr(sfd, "_edgar", lambda: SimpleNamespace(**{**vars(real), "get_earnings_tables": broken_tables}))
    source = _filing_documents()[EIGHT_K_URL]
    with pytest.raises(sfd.SecFilingDocumentUnavailable, match="RuntimeError"):  # the default parse still reads the tables
        sfd.parse_8k(source, known_at=datetime(2026, 7, 30, 20, 15, tzinfo=timezone.utc))
    config, _fake, provider = _setup(tmp_path, _filing_documents())
    report = ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert ACC_8K not in report["reasons"].get("ZZA", "")
    with BitemporalStore(tmp_path) as store:
        (row,) = store.observations(ser.EIGHT_K_DATASET, entity_id="ZZA")
    assert row.value["public_announcement_time"] == "2026-07-30T20:05:00+00:00" and row.value["tables"] == []


def test_int18_a_failed_8k_is_retried_and_its_release_time_is_then_recorded_as_a_new_revision(tmp_path: Path, monkeypatch) -> None:
    pytest.importorskip("edgar")
    documents = _filing_documents()
    config, fake, provider = _setup(tmp_path, documents)
    with monkeypatch.context() as patch:  # without the parser no filing document is downloaded
        patch.setattr(ser, "find_spec", lambda _name: None)
        skipped = ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert EIGHT_K_URL not in fake.calls and TEN_K_URL not in fake.calls and "edgartools" in skipped["reasons"]["ZZA"]

    def announcement() -> tuple[str, str]:
        with BitemporalStore(tmp_path) as store:
            rows = [o for o in store.observations(DATASET_ID, entity_id="ZZA") if o.stable_id == "2026-06-30:sue_revenue_v2"]
        latest = max(rows, key=lambda o: o.revision)
        return latest.value["public_announcement_time"], latest.available_at

    assert announcement()[0] == "unavailable"  # stored without the 8-K
    later = datetime(2026, 10, 16, 12, tzinfo=timezone.utc)
    documents[EIGHT_K_URL + ":down"] = documents.pop(EIGHT_K_URL)  # the SEC refuses the 8-K once (404)
    failed = ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=later)
    assert ACC_8K in failed["reasons"]["ZZA"] and announcement()[0] == "unavailable"
    assert failed["incomplete"] is True

    documents[EIGHT_K_URL] = documents.pop(EIGHT_K_URL + ":down")
    recovered = ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=later)
    assert recovered["incomplete"] is False
    announced, available_at = announcement()
    assert announced == "2026-07-30T20:05:00+00:00" and datetime.fromisoformat(available_at) == later  # no look-back

    parsed = _count_8k_parses(monkeypatch)
    ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=later)
    assert ACC_8K not in parsed and announcement()[0] == announced


@pytest.mark.parametrize(("gap", "reason"), [
    ("download", f"8-K {ACC_8K}: OSError: filing download failed"),
    ("cik", "no SEC CIK resolved"),
    ("country", "issuer country unavailable"),
    ("8-k", f"8-K {ACC_8K}: no acceptance time"),
    ("form4", f"Form 4 {ACC_F4}: no acceptance time"),
])
def test_weekly_stamp_waits_for_requested_sec_filings(tmp_path: Path, monkeypatch, gap, reason) -> None:
    import shutil
    import subprocess
    import sys
    from textwrap import dedent

    from tests.test_scheduled_refresh_runner import RUNNER

    if sys.platform != "win32" or shutil.which("powershell.exe") is None:
        pytest.skip("requires Windows PowerShell")
    pytest.importorskip("edgar")

    repo = RUNNER.parent.parent
    monkeypatch.setenv("PYTHONPATH", f"{repo / 'src'};{repo}")
    monkeypatch.setenv("ETF_TEST_SEC_GAP", gap)
    scripts, root = tmp_path / "scripts", tmp_path / "data"
    scripts.mkdir()
    runner = RUNNER.read_text(encoding="utf-8").replace(
        r"Global\ETF-Cockpit-Data-Jobs", f"ETF-Cockpit-Test-{tmp_path.name}",
    )
    (scripts / RUNNER.name).write_text(runner, encoding="utf-8")
    for name in ("refresh_macro.py", "sparebank_refresh.py"):
        (scripts / name).write_text("raise SystemExit(0)\n", encoding="utf-8")
    (scripts / "refresh_stock_fundamentals.py").write_text(dedent("""\
        import json
        import os
        from pathlib import Path
        from unittest.mock import patch

        from scripts import refresh_stock_fundamentals as script
        from tests.test_sec_evidence_refresh import ACC_F4, ACC_8K, NOW, SUBMISSIONS_URL, _filing_documents, _setup, ser

        root = Path(os.environ["ETF_COCKPIT_ROOT"])
        gap = None if (root / "service-restored").exists() else os.environ["ETF_TEST_SEC_GAP"]
        documents = _filing_documents()
        if gap in ("8-k", "form4"):
            submissions = json.loads(documents[SUBMISSIONS_URL])
            recent = submissions["filings"]["recent"]
            if gap == "8-k":
                recent["acceptanceDateTime"][recent["accessionNumber"].index(ACC_8K)] = ""
            else:
                for name, value in {
                    "accessionNumber": ACC_F4, "form": "4", "filingDate": "2026-08-13",
                    "acceptanceDateTime": "", "items": "", "primaryDocument": "form4.xml",
                }.items():
                    recent[name].append(value)
            documents[SUBMISSIONS_URL] = json.dumps(submissions).encode()
        config, _, provider = _setup(root, documents)
        if gap in ("cik", "country"):
            snapshots = ser.sf.read_snapshots(root)
            snapshots.loc[snapshots["instrument_id"].eq("ZZA"), gap] = None
            snapshots.to_parquet(ser.sf.store_paths(root)["snapshots"])
        refresh = ser.refresh_sec_evidence
        failure = OSError("filing download failed") if gap == "download" else None
        with (
            patch("etf_cockpit.core.config.load_config", return_value=config),
            patch("etf_cockpit.application.stock_service.refresh_universe_stock_fundamentals") as stocks,
            patch("etf_cockpit.application.data_service.DataService.refresh_reference_data", return_value=[]),
            patch("etf_cockpit.data.sec_balance_face.refresh_balance_faces", return_value=0),
            patch("etf_cockpit.data.sec_balance_face.refresh_cover_shares", return_value=0),
            patch.object(ser, "sec_provider", return_value=provider),
            patch.object(ser, "fetch_8k", wraps=ser.fetch_8k, side_effect=failure),
            patch.object(ser, "refresh_sec_evidence", side_effect=lambda *a, **kw: refresh(*a, root=root, now=NOW, **kw)),
        ):
            stocks.return_value.heavy_failure = False
            raise SystemExit(script.main())
        """), encoding="utf-8")

    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(scripts / RUNNER.name),
               "-Job", "Weekly", "-Root", str(root), "-Python", sys.executable, "-IncludeSecEvidence"]
    logs = root / "logs" / "scheduled"
    stamp = logs / "weekly-fundamentals.ok"
    sec_stamp = logs / "weekly-fundamentals-sec.ok"
    assert subprocess.run(command[:-1], timeout=60, check=False).returncode == 0
    assert stamp.is_file() and not sec_stamp.exists()

    assert subprocess.run(command, timeout=60, check=False).returncode == 1
    assert any(
        reason in log.read_text(encoding="utf-8-sig")
        for log in logs.glob("Weekly-*.log")
    )
    assert stamp.is_file() and not sec_stamp.exists()

    (root / "service-restored").touch()
    assert subprocess.run(command, timeout=60, check=False).returncode == 0
    assert stamp.is_file() and sec_stamp.is_file()


def test_only_an_item_202_8k_filed_in_the_last_120_days_is_fetched(tmp_path: Path, monkeypatch) -> None:
    pytest.importorskip("edgar")
    now = datetime(2027, 9, 3, 12, tzinfo=timezone.utc)  # ACC_8K (filed 2026-07-30) is 400 days old
    recent = "0000777001-27-000011"  # filed 30 days before now
    documents = _sec_documents((
        (ACC_8K, "8-K", "2026-07-30", "2026-07-30T20:15:00.000Z", "2.02,9.01", "ex991.htm"),
        (recent, "8-K", "2027-08-04", "2027-08-04T20:15:00.000Z", "2.02", "ex991.htm"),
    ))
    documents[EIGHT_K_URL] = (FIXTURES / "sec_filing_documents" / "8k_earnings.txt").read_bytes()
    config, _fake, provider = _setup(tmp_path, documents)
    parsed = _count_8k_parses(monkeypatch)
    ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=now)
    assert parsed == [recent]
    with BitemporalStore(tmp_path) as store:
        stored = {o.stable_id: o.value for o in store.observations(DATASET_ID, entity_id="ZZA")}
    assert stored["2026-06-30:sue_revenue_v2"]["public_announcement_time"] == "unavailable"


def test_empty_prices_build_no_trading_calendar(monkeypatch) -> None:
    from etf_cockpit.data import earnings_surprise

    monkeypatch.setattr(earnings_surprise.xcals, "get_calendar", lambda *_a, **_k: pytest.fail("no calendar for empty prices"))
    facts, submissions = (_shift(item) for item in _case())
    empty = pd.DataFrame(columns=ser._PRICE_COLUMNS)
    events = earnings_surprise.compute_earnings_events("ZZA", facts, submissions, empty, empty, country="US")["events"]
    assert {e["features"]["filing_reaction_3s"]["reason"] for e in events if e["exact_acceptance"]} == {"ZZA:entry_close_missing"}


def test_an_8k_without_a_stored_html_primary_document_is_refused_without_a_network_fallback(monkeypatch) -> None:
    pytest.importorskip("edgar")
    from edgar.sgml.sgml_common import FilingSGML

    from etf_cockpit.data import sec_filing_documents as sfd
    from etf_cockpit.plugins.registry import _network_probe

    sfd._edgar()
    source = (FIXTURES / "sec_filing_documents" / "8k_earnings.txt").read_bytes()
    monkeypatch.setattr(FilingSGML, "html", lambda _self: None)
    with _network_probe() as calls, pytest.raises(sfd.SecFilingDocumentUnavailable, match="HTML primary document"):
        sfd.parse_8k(source, known_at=datetime(2026, 7, 30, 20, 15, tzinfo=timezone.utc))
    assert calls == []


def test_without_a_user_agent_every_target_has_the_reason_and_no_request_is_made(tmp_path: Path, monkeypatch) -> None:
    config, _fake, _provider = _setup(tmp_path, {})
    monkeypatch.delenv("ETF_COCKPIT_SEC_EDGAR_USER_AGENT", raising=False)
    monkeypatch.setattr(ser, "get_checked", lambda *_a, **_k: pytest.fail("no request without a User-Agent"))
    result = ser.refresh_sec_evidence(config, root=tmp_path, now=NOW)
    assert set(result["reasons"]) == {"ZZA", "SAP"} and "User-Agent" in result["reasons"]["ZZA"]


def test_transport_maps_304_to_a_response_and_refuses_a_body_above_50_mb(monkeypatch) -> None:
    seen = {}

    def not_modified(url, **kwargs):
        seen.update(kwargs)
        raise HTTPError(url, 304, "Not Modified", {"ETag": "abc"}, None)

    monkeypatch.setattr(ser, "get_checked", not_modified)
    payload, status, headers = ser._sec_transport(FACTS_URL, {"User-Agent": AGENT})
    assert (payload, status, dict(headers)) == (b"", 304, {"ETag": "abc"})
    assert seen["max_bytes"] == 50_000_000 and seen["allowed"](FACTS_URL) and not seen["allowed"]("https://example.org/x")

    monkeypatch.setattr(ser, "get_checked", lambda url, **kwargs: (b"x" * (kwargs["max_bytes"] + 1), 200, {}))
    with pytest.raises(ValueError, match="response too large"):
        ser._sec_transport(FACTS_URL, {})
    monkeypatch.setattr(ser, "get_checked", lambda url, **kwargs: (_ for _ in ()).throw(HTTPError(url, 403, "Forbidden", {}, None)))
    with pytest.raises(HTTPError):
        ser._sec_transport(FACTS_URL, {})


def test_weekly_fundamentals_script_parks_the_sec_evidence_and_keeps_companyfacts(tmp_path: Path, monkeypatch) -> None:
    import sys

    from etf_cockpit.application import stock_service
    from etf_cockpit.core import config as config_module
    from etf_cockpit.data import stock_sources
    from etf_cockpit.data.stock_fundamentals import read_periods
    from scripts import refresh_stock_fundamentals as script

    config, fake, provider = _setup(tmp_path, _sec_documents())
    real_refresh = stock_service.refresh_universe_stock_fundamentals
    monkeypatch.setattr(sys, "argv", ["refresh_stock_fundamentals.py", "--ids", "ZZA", "--sources", "sec_edgar"])
    monkeypatch.setattr(config_module, "load_config", lambda: config)
    monkeypatch.setenv("ETF_COCKPIT_SEC_EDGAR_USER_AGENT", AGENT)
    tickers = {"0": {"ticker": "ZZA", "cik_str": 777001}}
    monkeypatch.setattr(stock_sources, "http_get_json",
                        lambda url, _agent: tickers if url == stock_sources.SEC_TICKERS_URL else pytest.fail(f"direct request: {url}"))
    monkeypatch.setattr(ser, "sec_provider", lambda **_k: provider)  # the SEC transport is the fake
    monkeypatch.setattr(stock_service, "refresh_universe_stock_fundamentals", lambda *a, **k: real_refresh(*a, root=tmp_path, now=NOW, **k))
    monkeypatch.setattr(ser, "refresh_sec_evidence", lambda *_a, **_k: pytest.fail("the SEC evidence refresh is parked"))

    assert script.main() == 0
    assert FACTS_URL in fake.calls and all("/Archives/" not in url for url in fake.calls)  # no Form 4 / 8-K / 10-K document
    periods = read_periods(tmp_path)
    assert not periods.loc[periods["instrument_id"].eq("ZZA") & periods["source"].eq("sec_edgar")].empty  # companyfacts used


def test_full_weekly_fundamentals_run_refreshes_etf_reference_data(monkeypatch, capsys) -> None:
    import sys

    from etf_cockpit.application import stock_service
    from etf_cockpit.application.data_service import DataService
    from etf_cockpit.core import config as config_module
    from scripts import refresh_stock_fundamentals as script

    monkeypatch.setattr(sys, "argv", ["refresh_stock_fundamentals.py"])
    monkeypatch.setattr(config_module, "load_config", lambda: "cfg")
    monkeypatch.setattr(stock_service, "refresh_universe_stock_fundamentals", lambda *a, **k: SimpleNamespace(rows_added=0, failures={}, heavy_failure="", statements_rule=""))
    monkeypatch.setattr(ser, "refresh_sec_evidence", lambda *a, **k: {"earnings_rows": 0, "insider_rows": 0, "ten_k_chunks": 0, "reasons": {}})
    monkeypatch.setattr(DataService, "refresh_reference_data", lambda self: [f"reference refreshed with {self.config}"])
    assert script.main() == 0
    assert "reference refreshed with cfg" in capsys.readouterr().out

    monkeypatch.setattr(DataService, "refresh_reference_data", lambda self: (_ for _ in ()).throw(OSError("yahoo down")))
    assert script.main() == 0  # the weekly job keeps its exit code
    assert "ETF reference data refresh unavailable: OSError: yahoo down" in capsys.readouterr().out
