"""Per-class cover share counts (2026-12-18): multi-class and Up-C issuers listed in sources.share_class_terms."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

INSTANCE = b"""<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
 xmlns:dei="http://xbrl.sec.gov/dei/2025" xmlns:us-gaap="http://fasb.org/us-gaap/2025">
 <xbrli:context id="a"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier><xbrli:segment>
  <xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonClassAMember</xbrldi:explicitMember>
 </xbrli:segment></xbrli:entity><xbrli:period><xbrli:instant>2026-11-03</xbrli:instant></xbrli:period></xbrli:context>
 <xbrli:context id="b"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier><xbrli:segment>
  <xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonClassBMember</xbrldi:explicitMember>
 </xbrli:segment></xbrli:entity><xbrli:period><xbrli:instant>2026-11-03</xbrli:instant></xbrli:period></xbrli:context>
 <dei:EntityCommonStockSharesOutstanding contextRef="a" unitRef="shares" decimals="INF">480</dei:EntityCommonStockSharesOutstanding>
 <dei:EntityCommonStockSharesOutstanding contextRef="b" unitRef="shares" decimals="INF">1400000</dei:EntityCommonStockSharesOutstanding>
</xbrli:xbrl>"""


def test_cover_classes_reads_each_class_count_and_its_instant() -> None:
    from etf_cockpit.data.sec_balance_face import cover_classes

    assert cover_classes(INSTANCE) == ("2026-11-03", {"us-gaap:CommonClassAMember": 480.0, "us-gaap:CommonClassBMember": 1400000.0})


def test_cover_rows_weight_each_class_and_keep_up_c_units_for_the_cross_check_only() -> None:
    from etf_cockpit.data.sec_balance_face import cover_rows

    classes = ("2026-11-03", {"us-gaap:CommonClassAMember": 480.0, "us-gaap:CommonClassBMember": 1400000.0})
    # multi-class: one Class A share is 1,500 Class B shares
    [row] = cover_rows(classes, {"us-gaap:CommonClassAMember": 1500, "us-gaap:CommonClassBMember": 1}, "acc-1", "2026-11-09")
    assert (row["source"], row["period_type"], row["period_end"], row["known_at"]) == ("sec_cover", "SHARES", "2026-11-03", "2026-11-09")
    assert row["shares_outstanding"] == 480.0 * 1500 + 1400000.0
    # Up-C: the paired voting class tracks the partnership units: in the cross-check count, not in the valuation count
    economic, units = cover_rows(classes, {"us-gaap:CommonClassAMember": 1, "us-gaap:CommonClassBMember": "units"}, "acc-1", "2026-11-09")
    assert economic["shares_outstanding"] == 480.0 and units["source"] == "sec_cover_units"
    assert units["shares_outstanding"] == 480.0 + 1400000.0
    # a class the terms do not name: no count (fail closed)
    assert cover_rows(classes, {"us-gaap:CommonClassAMember": 1}, "acc-1", "2026-11-09") == []


def _cover(source: str, value: float):
    from etf_cockpit.analysis import stock_metrics as sm

    known = datetime(2026, 10, 1, tzinfo=timezone.utc)
    return sm.Period(datetime(2026, 9, 30).date(), "SHARES", known, "", source, {"shares_outstanding": value},
                     field_sources={"shares_outstanding": source}, available_at=known)


def test_up_c_value_on_the_listed_class_cross_checked_with_the_units() -> None:
    from tests.test_gate_fixes_20261216 import _without_cover_count
    from tests.test_stock_evidence import _evidence, _market

    periods = _without_cover_count((2022, 2023, 2024, 2025))
    whole = _market(market_cap_provider=760.0)  # the provider counts the partnership units: price x 15.2 units
    ev = _evidence([*periods, _cover("sec_cover", 10.0), _cover("sec_cover_units", 15.0)], whole)
    assert ev.metrics["market_cap"].value == pytest.approx(500.0)
    # without the units count the listed-class cap and the whole-entity provider cap disagree: no market cap
    assert _evidence([*periods, _cover("sec_cover", 10.0)], whole).metrics["market_cap"].value is None
    # units that do not explain the provider cap: no market cap
    assert _evidence([*periods, _cover("sec_cover", 10.0), _cover("sec_cover_units", 30.0)], whole).metrics["market_cap"].value is None


def test_refresh_reads_each_filing_once_for_the_named_issuers(tmp_path) -> None:
    import json
    from datetime import date
    from types import SimpleNamespace

    from etf_cockpit.data import stock_fundamentals as store
    from etf_cockpit.data.sec_balance_face import refresh_cover_shares

    submissions = {"filings": {"recent": {"accessionNumber": ["0000000001-26-000002", "0000000001-26-000001"],
                                          "form": ["10-Q", "10-Q"], "reportDate": ["2026-09-30", "2025-06-30"],
                                          "filingDate": ["2026-11-09", "2025-08-01"]}}}
    calls: list[str] = []

    class Provider:
        def fetch_submissions(self, cik):
            path = tmp_path / "subs.json"
            path.write_text(json.dumps(submissions))
            return SimpleNamespace(path=path)

        def fetch_filing_index(self, cik, accession):
            calls.append(accession)
            return ["brk-20260930.htm", "brk-20260930_htm.xml"]

        def fetch_filing_document(self, url):
            path = tmp_path / "instance.xml"
            path.write_bytes(INSTANCE)
            return SimpleNamespace(path=path)

    terms = {"BRK_B": {"us-gaap:CommonClassAMember": 1500, "us-gaap:CommonClassBMember": 1}}
    targets = {"BRK_B": "1", "OTHER": "2"}
    assert refresh_cover_shares(Provider(), targets, terms, root=tmp_path, since=date(2026, 1, 1)) == 1
    assert calls == ["0000000001-26-000002"]  # the named issuer only, filings since the cutoff
    assert refresh_cover_shares(Provider(), targets, terms, root=tmp_path, since=date(2026, 1, 1)) == 0
    assert calls == ["0000000001-26-000002"]  # a read filing is not fetched again
    [row] = store.read_fundamentals(tmp_path).to_dict("records")
    assert (row["source"], row["shares_outstanding"]) == ("sec_cover", 480.0 * 1500 + 1400000.0)
