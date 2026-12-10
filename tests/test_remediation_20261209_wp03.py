"""Remediation 2026-12-09, work package WP03: tests of T-A07, T-C06 and T-C03."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
from types import SimpleNamespace

from etf_cockpit.data import trade_candidate_analysis as tca
from etf_cockpit.signals import simple_scores


def _stub_refresh(monkeypatch, tmp_path: Path, fundamentals_fetch) -> Path:
    reports = tmp_path / "reports"
    forecasts = tmp_path / "forecasts"
    reports.mkdir()
    forecasts.mkdir()
    prices = pd.DataFrame(
        {
            "date": ["2026-07-07", "2026-07-08", "2026-07-09"],
            "etf_id": ["NONG"] * 3,
            "adjusted_close": [155.0, 157.2, 158.0],
            "close": [155.0, 157.2, 158.0],
        }
    )
    data = tca.CandidatePriceData(
        candidates=pd.DataFrame([{"instrument_id": "NONG", "yahoo_symbol": "NONG.OL"}]),
        prices=prices,
        effective_as_of=date(2026, 7, 9),
        source_message="local fixture",
    )
    monkeypatch.setattr(tca, "CANDIDATE_PRICE_SNAPSHOT_PATH", forecasts / "yfinance_candidate_prices_current.csv")
    monkeypatch.setattr(tca, "REPORTS_DIR", reports)
    monkeypatch.setattr(tca, "fetch_candidate_prices", lambda _config, **_kwargs: data)
    monkeypatch.setattr(tca, "fetch_candidate_fundamentals", fundamentals_fetch)
    return reports


def test_a07_1_historical_date_does_not_fetch_live_fundamentals(monkeypatch, tmp_path: Path) -> None:
    def must_not_fetch(_candidates):
        raise AssertionError("live vendor fundamentals fetched for a historical date")

    reports = _stub_refresh(monkeypatch, tmp_path, must_not_fetch)

    result = tca.refresh_candidate_analysis(SimpleNamespace(), as_of_date=date.today() - timedelta(days=30))

    rows = json.loads(result.json_path.read_text(encoding="utf-8"))
    assert rows and result.json_path.parent == reports
    for row in rows:
        assert row["fundamental_available"] is False
        assert row["fundamental_limitations"] == (
            "not point-in-time: live vendor fields are not joined to a historical price date"
        )
        for column in (
            "trailing_pe", "forward_pe", "price_to_book", "earnings_yield", "fcf_yield", "roe", "operating_margin",
            "profit_margin", "debt_to_equity", "recommendation_mean", "market_cap", "value_score_10",
            "quality_score_10", "analyst_revision_score_10", "fundamental_known_at",
            "forward_to_trailing_eps_ratio",
        ):
            assert row[column] is None, column


def test_a07_live_date_still_fetches_fundamentals(monkeypatch, tmp_path: Path) -> None:
    calls: list[int] = []

    def fetch(_candidates):
        calls.append(1)
        return pd.DataFrame()

    _stub_refresh(monkeypatch, tmp_path, fetch)

    tca.refresh_candidate_analysis(SimpleNamespace(), as_of_date=date.today() - timedelta(days=2))

    assert calls == [1]


def test_a07_2_forward_to_trailing_ratio_leaves_scores_unchanged() -> None:
    row = tca._fundamental_row("X", "X.US", {"trailingPE": 8.0, "forwardPE": 10.0})

    assert row["forward_to_trailing_eps_ratio"] == pytest.approx(0.8, rel=1e-12, abs=1e-12)
    assert "not verified" in row["forward_to_trailing_eps_note"]
    assert row["value_score_10"] == 10.0  # both P/E scores are 10.0: unchanged by the diagnostic
    known_at = datetime.fromisoformat(row["fundamental_known_at"])
    assert known_at.tzinfo is not None and known_at.utcoffset() == timedelta(0)


def test_a07_3_missing_forward_pe_gives_no_ratio() -> None:
    row = tca._fundamental_row("X", "X.US", {"trailingPE": 8.0})

    assert row["forward_to_trailing_eps_ratio"] is None
    assert row["forward_to_trailing_eps_note"] is None


def test_a07_report_rows_carry_the_new_columns() -> None:
    candidates = pd.DataFrame([{"instrument_id": "NONG", "yahoo_symbol": "NONG.OL", "instrument_type": "stock"}])
    prices = pd.DataFrame(
        {
            "date": pd.to_datetime(["2026-07-07", "2026-07-08"]),
            "etf_id": ["NONG", "NONG"],
            "adjusted_close": [155.0, 157.2],
            "close": [155.0, 157.2],
        }
    )
    fundamentals = pd.DataFrame([tca._fundamental_row("NONG", "NONG.OL", {"trailingPE": 8.0, "forwardPE": 10.0})])

    report = tca.analyse_candidate_prices(candidates, prices, fundamentals=fundamentals)

    assert report.loc[0, "forward_to_trailing_eps_ratio"] == pytest.approx(0.8)
    assert report.loc[0, "fundamental_known_at"]
    missing = tca.analyse_candidate_prices(candidates, prices.iloc[0:0], fundamentals=fundamentals)
    assert {"fundamental_known_at", "forward_to_trailing_eps_ratio", "forward_to_trailing_eps_note"} <= set(missing.columns)


def test_c06_1_recommendation_level_is_not_a_revision() -> None:
    row = tca._fundamental_row("X", "X.US", {"recommendationMean": 2.0})

    assert row["analyst_revision_score_10"] is None
    assert row["recommendation_mean"] == 2.0
    assert not hasattr(tca, "_analyst_score_10")


def test_c06_2_revision_component_from_that_row_is_not_available() -> None:
    row = pd.Series(tca._fundamental_row("X", "X.US", {"recommendationMean": 2.0}))

    component = simple_scores._optional_score_component(
        "analyst_revision",
        row.get("analyst_revision_score_10"),
        simple_scores._candidate_revision_why(row),
        authority="low",
    )

    assert component.status == "N/A"
    assert component.score_10 is None


def test_c03_1_positive_inputs_score_as_before() -> None:
    assert tca._value_score_10(trailing_pe=20.0, forward_pe=15.0, price_to_book=1.5, fcf_yield=0.08) == 9.0


def test_c03_2_known_losses_score_zero_not_missing() -> None:
    assert tca._value_score_10(trailing_pe=-5.0, forward_pe=-8.0, price_to_book=1.5, fcf_yield=0.08) == 5.0


def test_c03_3_loss_without_trailing_pe_scores_zero_but_missing_stays_missing() -> None:
    assert tca._value_score_10(
        trailing_pe=None, forward_pe=None, price_to_book=1.5, fcf_yield=0.08, profit_margin=-0.1
    ) == pytest.approx(6.7, abs=0.05)
    assert tca._value_score_10(
        trailing_pe=None, forward_pe=None, price_to_book=1.5, fcf_yield=0.08, profit_margin=None
    ) == 10.0


def test_c03_4_negative_book_value_scores_zero() -> None:
    assert tca._value_score_10(trailing_pe=None, forward_pe=None, price_to_book=-2.0, fcf_yield=None) == 0.0


def test_c03_5_roe_sign_is_checked_against_its_legs() -> None:
    def quality(**kwargs):
        base = dict(roe=0.20, operating_margin=None, profit_margin=None, debt_to_equity=None)
        return tca._quality_score_10(**{**base, **kwargs})

    # ROE 10.0 with a profit; profit-margin sub-score 8.8 -> mean 9.4.
    assert quality(profit_margin=0.10) == pytest.approx(9.4, abs=0.05)
    # ROE 0.0 and margin sub-score 0.0 for a loss (was 10.0 and 0.0 -> 5.0).
    assert quality(profit_margin=-0.10) == 0.0
    assert quality(price_to_book=-1.0) == 0.0


def test_c03_6_negative_debt_to_equity_scores_zero_and_unverifiable_roe_is_not_scored() -> None:
    assert tca._quality_score_10(roe=None, operating_margin=None, profit_margin=None, debt_to_equity=-50.0) == 0.0
    # ROE not scored: the mean is the debt/equity score alone (0.0), not (10.0 + 0.0) / 2.
    assert tca._quality_score_10(roe=0.20, operating_margin=None, profit_margin=None, debt_to_equity=250.0) == 0.0


def test_c03_fundamental_row_passes_margin_and_book_to_the_scores() -> None:
    row = tca._fundamental_row(
        "X", "X.US",
        {"profitMargins": -0.1, "priceToBook": 1.5, "marketCap": 1e9, "freeCashflow": 8e7, "returnOnEquity": 0.2},
    )

    assert row["value_score_10"] == pytest.approx(6.7, abs=0.05)
    assert row["quality_score_10"] == 0.0
