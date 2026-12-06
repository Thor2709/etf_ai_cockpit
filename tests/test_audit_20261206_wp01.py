"""Audit 2026-12-06 WP01: identity, vintage and statement ingress (one test per record)."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd

UTC = timezone.utc


def test_sup16_new_holdings_amendment_keeps_its_genuine_gaps() -> None:
    from etf_cockpit.data import sec_ownership as so

    def filing(accession: str, form: str, day: int, amendment: str | None, reasons: tuple[str, ...], holdings: tuple) -> so.Filing13F:
        return so.Filing13F(accession, form, "0000900001", date(2026, 6, 30), datetime(2026, 8, day, tzinfo=UTC),
                            "13F HOLDINGS REPORT", amendment, 1 if amendment else None, reasons, "x", holdings)

    row = so.Holding13F("000000000", "ISSUER", "COM", 10, "SH", "")
    base = filing("a-1", "13F-HR", 1, None, (), (row,))
    notice = filing("a-2", "13F-HR/A", 5, "NEW HOLDINGS", ("report_type_notice", "partial_new_holdings_only"), ())
    view = so.thirteenf_view([base, notice], manager_cik="900001", period_end=date(2026, 6, 30), decision_time=datetime(2026, 9, 1, tzinfo=UTC))
    assert "report_type_notice:a-2" in view.incomplete_reasons
    assert "amendment_without_table:a-2" in view.incomplete_reasons
    addendum = filing("a-3", "13F-HR/A", 6, "NEW HOLDINGS", ("partial_new_holdings_only",), (row,))
    clean = so.thirteenf_view([base, addendum], manager_cik="900001", period_end=date(2026, 6, 30), decision_time=datetime(2026, 9, 1, tzinfo=UTC))
    assert clean.incomplete_reasons == ()


def test_new83_benchmark_outcome_uses_the_latest_revision() -> None:
    from etf_cockpit.features import feature_store as fs

    bench = fs._prepare_benchmark(pd.DataFrame({
        "date": ["2026-01-02", "2026-01-09", "2026-01-09"],
        "adjusted_close": [100.0, 90.0, 110.0],
        "known_at": ["2026-01-02T22:00:00Z", "2026-01-09T22:00:00Z", "2026-01-12T22:00:00Z"],
    }), "date", "adjusted_close")
    start, end = pd.Timestamp("2026-01-05"), pd.Timestamp("2026-01-09")  # naive UTC, as the store prepares them
    assert abs(fs._forward_benchmark_return(bench, start, end) - 0.10) < 1e-12


def test_new67_coverage_audit_accepts_utc_price_dates() -> None:
    from etf_cockpit.models.coverage_audit import _observed_price_ids

    prices = pd.DataFrame({
        "etf_id": ["ETF_A", "ETF_A"],
        "date": pd.to_datetime(["2026-01-02", "2026-01-05"], utc=True),
        "adjusted_close": [10.0, 11.0],
    })
    assert _observed_price_ids(prices, "2026-01-05", 2) == {"ETF_A"}
