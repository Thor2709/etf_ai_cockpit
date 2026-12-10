"""Remediation of 2026-12-09, work package WP01 (tasks T-A03, T-A01, T-A16a, T-J08a)."""

from __future__ import annotations

import random
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from etf_cockpit.analysis import stock_metrics as sm
from etf_cockpit.analysis import stock_universe as su
from etf_cockpit.analysis.stock_evidence import MarketInputs, _Builder, build_stock_evidence
from etf_cockpit.data.stock_fundamentals import load_stock_config

UTC = timezone.utc
DECISION = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)
CONFIG = load_stock_config()


def _period(year: int, *, known: str | None = None, currency: str = "EUR", **overrides: float) -> sm.Period:
    values = {
        "revenue": 1000.0 * (1.1 ** (year - 2022)),
        "gross_profit": 400.0,
        "ebit": 200.0,
        "da": 60.0,
        "pretax_income": 180.0,
        "income_tax": 45.0,
        "net_income_parent": 100.0 * (1.1 ** (year - 2022)),
        "cfo": 220.0,
        "capex": 70.0,
        "dividends_paid": 30.0,
        "equity_parent": 900.0 + 100.0 * (year - 2022),
        "minority_interest": 30.0,
        "preferred_equity": 0.0,
        "ib_debt": 300.0,
        "lease_liabilities": 50.0,
        "cash_sti": 150.0,
        "shares_outstanding": 10.0,
    }
    values.update(overrides)
    known_at = datetime.fromisoformat(known or f"{year + 1}-02-15").replace(tzinfo=UTC)
    return sm.Period(date(year, 12, 31), "FY", known_at, currency, "sec_edgar", values, field_sources={"shares_outstanding": "sec_dei"})


def _market(price: float = 50.0, currency: str = "EUR", **extra: object) -> MarketInputs:
    return MarketInputs(price=price, price_currency=currency, price_date=date(2026, 10, 8), **extra)  # type: ignore[arg-type]


def _builder(periods, market) -> _Builder:
    return _Builder("T", periods, DECISION, market, None, CONFIG, None, None)


# ----- A-03: split-consistent share basis in history P/E; split evidence starts at the first stored bar ---------------

def _history_period() -> sm.Period:
    return _period(2025, net_income_parent=100.0, shares_outstanding=100.0, known="2026-02-15")


def test_a03_1_history_pe_is_constant_across_a_forward_split() -> None:
    market = _market(splits=((date(2026, 4, 15), 2.0),), splits_evidenced_from=date(2024, 1, 2))
    builder = _builder([_history_period()], market)
    assert builder._pe_at(date(2026, 3, 31), 100.0) == pytest.approx(100.0, rel=1e-12, abs=1e-12)
    assert builder._pe_at(date(2026, 5, 29), 50.0) == pytest.approx(100.0, rel=1e-12, abs=1e-12)


def test_a03_2_history_pe_is_constant_across_a_reverse_split() -> None:
    market = _market(splits=((date(2026, 4, 15), 0.2),), splits_evidenced_from=date(2024, 1, 2))
    builder = _builder([_history_period()], market)
    assert builder._pe_at(date(2026, 3, 31), 10.0) == pytest.approx(10.0, rel=1e-12, abs=1e-12)
    assert builder._pe_at(date(2026, 5, 29), 50.0) == pytest.approx(10.0, rel=1e-12, abs=1e-12)


def _frame(first: str, rows: int, *, split_on: dict[str, float] | None = None) -> pd.DataFrame:
    days = pd.bdate_range(first, periods=rows)
    ratios = [float((split_on or {}).get(str(day.date()), 0.0)) for day in days]
    return pd.DataFrame({"date": days, "stock_splits": ratios, "actions_evidenced": [True] * rows})


def _market_cap_of(period_end: date, events: dict[str, object]) -> sm.Metric:
    base = _period(2023, known="2024-02-15")
    period = sm.Period(period_end, "FY", base.known_at, "EUR", "sec_edgar", dict(base.values), field_sources={"shares_outstanding": "sec_dei"})
    market = MarketInputs(price=50.0, price_currency="EUR", price_date=date(2024, 2, 29), splits=events["splits"], splits_evidenced_from=events["splits_evidenced_from"])  # type: ignore[arg-type]
    return build_stock_evidence("T", [period], datetime(2024, 3, 1, 12, 0, tzinfo=UTC), market, None, CONFIG).metrics["market_cap"]


def test_a03_3_split_evidence_starts_at_the_first_stored_bar_and_older_share_counts_are_unavailable() -> None:
    events = su._split_events(_frame("2024-01-02", 10))
    assert events["splits_evidenced_from"] == date(2024, 1, 2)
    metric = _market_cap_of(date(2023, 12, 31), events)
    assert metric.value is None
    assert "split history is not evidenced" in (metric.reason or "")


def test_a03_4_a_share_count_dated_on_the_first_bar_keeps_market_cap() -> None:
    events = su._split_events(_frame("2024-01-02", 10))
    assert _market_cap_of(date(2024, 1, 2), events).available


def test_a03_5_history_pe_is_constant_for_any_sequence_of_evidenced_splits() -> None:
    rng = random.Random(20261209)
    for _ in range(40):
        count = rng.randint(1, 4)
        days = sorted(rng.sample(range(5, 160), count))
        ratios = [rng.choice([2.0, 3.0, 0.5, 0.2, 1.5, 4.0]) for _ in days]
        start = date(2026, 3, 1)
        splits = tuple((date.fromordinal(start.toordinal() + d), r) for d, r in zip(days, ratios))
        market = _market(splits=splits, splits_evidenced_from=date(2024, 1, 2))
        builder = _builder([_history_period()], market)
        cumulative = 1.0
        readings = []
        for sample in range(0, 170, 7):
            when = date.fromordinal(start.toordinal() + sample)
            cumulative = 1.0
            for day, ratio in splits:
                if day <= when:
                    cumulative *= ratio
            readings.append(builder._pe_at(when, 100.0 / cumulative))
        assert all(value is not None for value in readings)
        assert readings == pytest.approx([readings[0]] * len(readings), rel=1e-12)
