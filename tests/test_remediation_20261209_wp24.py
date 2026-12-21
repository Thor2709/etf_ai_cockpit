"""Remediation WP24 (2026-12-09): T-K12 benchmark shadow cash, T-K14a paper-bot ledger items."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from etf_cockpit.portfolio.benchmark_reference import validate_vwce_reference_series
from etf_cockpit.portfolio.paper_trading import PaperLedger, ShadowCostPolicy
from tests.test_vwce_benchmark import _active_flow, _metadata

KNOWN_AT = "2027-01-15T12:00:00+00:00"
DECISION = datetime.fromisoformat("2027-01-20T09:00:00+00:00")


def _at(day: str, hour: int = 9) -> datetime:
    return datetime.fromisoformat(f"{day}T{hour:02d}:00:00+00:00")


def _frame(sessions: pd.DatetimeIndex, opens: list[float]) -> pd.DataFrame:
    return pd.DataFrame({
        "date": sessions, "open": opens, "close": opens, "adjusted_close": opens,
        "provider_symbol": "VWCE.DE", "source": "yfinance", "currency": "EUR",
        "is_adjusted": True, "stock_splits": 0, "dividends": 0, "capital_gains": 0,
    })


def _check(frame: pd.DataFrame):
    metadata = replace(_metadata(frame), ingested_at=datetime.fromisoformat(KNOWN_AT))
    return validate_vwce_reference_series(frame, known_at=KNOWN_AT, provider_metadata=metadata)


def _shadow(tmp_path: Path, policy: ShadowCostPolicy, opened: str = "2025-03-01") -> PaperLedger:
    active = PaperLedger(tmp_path, account_id="active")
    active.open_account(initial_cash=0, cost_policy=policy, occurred_at=_at(opened))
    shadow = PaperLedger(tmp_path, account_id="shadow")
    shadow.open_benchmark_shadow_account(cost_policy=policy, active_account=active, instrument_id="VWCE")
    return shadow


def _flow(shadow, frame, check, policy, flow_id, day, amount, kind="contribution", observed_open=None):
    active = PaperLedger(shadow.root, account_id="active")
    flow_at = _at(day)
    _active_flow(active, frame, policy, flow_id, kind, flow_at, amount)
    return shadow.record_shadow_flow(
        flow_id=flow_id, kind=kind, amount=amount, flow_at=flow_at, prices=frame, series_check=check,
        cost_policy=policy, decision_time=DECISION, observed_open=observed_open,
    )


def _cash(shadow: PaperLedger) -> Decimal:
    return shadow._replay(shadow._read_events())["cash"]


def _flat_130():
    sessions = pd.bdate_range("2025-03-03", "2025-03-14")
    return _frame(sessions, [130.0] * len(sessions))


def test_k12_1_second_contribution_invests_the_pooled_cash(tmp_path: Path) -> None:
    policy = ShadowCostPolicy(lot_size=Decimal("1"))
    frame = _flat_130()
    check = _check(frame)
    shadow = _shadow(tmp_path, policy)
    first = _flow(shadow, frame, check, policy, "f1", "2025-03-03", 100)
    assert first["side"] == "none" and Decimal(first["quantity"]) == 0 and _cash(shadow) == Decimal("100")
    second = _flow(shadow, frame, check, policy, "f2", "2025-03-07", 100)
    assert second["side"] == "buy" and Decimal(second["quantity"]) == 1
    assert _cash(shadow) == Decimal("70.00")


def test_k12_2_commission_is_paid_from_the_pooled_budget(tmp_path: Path) -> None:
    policy = ShadowCostPolicy(commission=Decimal("1"), lot_size=Decimal("1"))
    frame = _flat_130()
    check = _check(frame)
    shadow = _shadow(tmp_path, policy)
    _flow(shadow, frame, check, policy, "f1", "2025-03-03", 100)
    second = _flow(shadow, frame, check, policy, "f2", "2025-03-07", 100)
    assert second["side"] == "buy" and Decimal(second["quantity"]) == 1
    assert _cash(shadow) == Decimal("69.00")


def test_k12_3_missed_flow_keeps_its_cash_and_the_next_flow_invests_it(tmp_path: Path) -> None:
    policy = ShadowCostPolicy(lot_size=Decimal("1"))
    frame = _flat_130()
    check = _check(frame)
    shadow = _shadow(tmp_path, policy)
    known = lambda day: Decimal("130")  # noqa: E731
    _flow(shadow, frame, check, policy, "f1", "2025-03-03", 100, observed_open=known)
    missed = _flow(shadow, frame, check, policy, "f2", "2025-03-07", 100, observed_open=lambda day: None)
    assert missed["side"] == "none" and _cash(shadow) == Decimal("200")
    third = _flow(shadow, frame, check, policy, "f3", "2025-03-11", 100, observed_open=known)
    assert third["side"] == "buy" and Decimal(third["quantity"]) == 2
    assert _cash(shadow) == Decimal("40.00")


def test_k12_4_twelve_monthly_contributions_leave_less_than_one_share_of_cash(tmp_path: Path) -> None:
    policy = ShadowCostPolicy(lot_size=Decimal("1"))
    sessions = pd.bdate_range("2025-01-01", "2026-02-27")
    opens = [130.0 * 1.08 ** (((day.year - 2025) * 12 + day.month - 1) / 12) for day in sessions]
    frame = _frame(sessions, opens)
    check = _check(frame)
    shadow = _shadow(tmp_path, policy, "2024-12-01")
    for month in range(12):
        _flow(shadow, frame, check, policy, f"m{month}", f"2025-{month + 1:02d}-01", 250)
    assert _cash(shadow) == pytest.approx(Decimal("34.03"), abs=Decimal("0.005"))


# ---- T-K14a -------------------------------------------------------------------------------------------------


def test_k14_3_outcome_counts_split_and_dividend_once(tmp_path: Path) -> None:
    """Pin (AUD-024.d, POLICY): units x split factors x exit price + dividends - entry value."""
    from datetime import timezone

    from tests.test_paper_trading import _proposal

    def stamp(month: int, day: int) -> datetime:
        return datetime(2026, month, day, tzinfo=timezone.utc)

    ledger = PaperLedger(tmp_path)
    ledger.open_account(initial_cash=2_000, occurred_at=stamp(5, 1))
    order = ledger.accept_proposal(_proposal(source="k14-3"), execution_price=100, occurred_at=stamp(5, 2))
    ledger.record_fill(str(order["order_id"]), quantity=10, price=100, occurred_at=stamp(6, 1))
    ledger.apply_corporate_action(
        "VWCE", split_ratio=2, cash_dividend_per_unit=2.0, source_authority="fixture", source_checksum="a" * 64,
        occurred_at=stamp(6, 2),
    )
    result = ledger.mature_outcome(
        str(order["order_id"]), adjusted_close=55, benchmark_return=0, cash_return=0,
        source_authority="fixture", source_checksum="b" * 64, occurred_at=stamp(7, 20),
    )
    assert result["gross_return"] == pytest.approx(0.12)


def test_k14_4_fx_total_is_prior_value_times_rate_change() -> None:
    """Pin (AUD-024.e, DISPROVED): 1000 then 1100, rates 1.10 then 1.20: 1000 x 0.10."""
    from etf_cockpit.portfolio.performance_series import _fx_total

    days = pd.to_datetime(["2025-03-03", "2025-03-04"])
    rows = pd.DataFrame({
        "date": days, "total_value": [1000.0, 1100.0],
        "valuation_status": "available", "flow_status": "available",
    })
    rates = {days[0].date(): (1.10, None, None), days[1].date(): (1.20, None, None)}
    total, reason = _fx_total(rows, rates, calendar="XETR")
    assert reason is None and total == pytest.approx(100.0)


def test_k14_5_reconcile_rejected_after_a_partial_fill_cancels_and_releases_the_rest(tmp_path: Path) -> None:
    from tests.test_bug_ol1_ledger_lifecycle import (
        AT, OrderState, _lifecycle, _reconcile, _reserve, _unknown,
    )

    lifecycle = _lifecycle(tmp_path)
    _reserve(lifecycle)
    lifecycle.transition("order-1", OrderState.ACKNOWLEDGED, event_key="ack", occurred_at=AT)
    lifecycle.record_fill("order-1", fill_id="f1", quantity=Decimal("4"), price=Decimal("10"), occurred_at=AT)
    _unknown(lifecycle)
    event = _reconcile(lifecycle, OrderState.REJECTED, key="rej")
    assert event.state is OrderState.CANCELLED
    assert lifecycle.get_state("order-1") is OrderState.CANCELLED
    assert event.payload["partial_fill_committed"] is True
    assert event.payload["filled_quantity"] == "4"
    assert event.payload["execution_allowed"] is False
    reservation = lifecycle.get_reservation("order-1")
    assert reservation.reserved_amount == Decimal("0") and reservation.status == "released"
    assert len(lifecycle.fill_events()) == 1
    count = lifecycle.event_count()
    assert _reconcile(lifecycle, OrderState.REJECTED, key="rej").event_id == event.event_id
    assert lifecycle.event_count() == count


def test_k14_6_fx_conversion_takes_the_latest_instant_and_tolerates_a_missing_one(monkeypatch) -> None:
    from types import SimpleNamespace

    from etf_cockpit.portfolio import ledger_projection as projection

    first = SimpleNamespace(observation_id="o1", source_id="s1", valid_at="2026-03-01T23:30:00-05:00",
                            known_at="2026-03-01T23:30:00-05:00")
    second = SimpleNamespace(observation_id="o2", source_id="s2", valid_at="2026-03-02T01:00:00+00:00",
                             known_at="2026-03-02T01:00:00+00:00")
    nameless = SimpleNamespace(observation_id="o3", source_id="s3", valid_at=None, known_at=None)
    store = SimpleNamespace(as_of=lambda *args, **kwargs: (first, second, nameless))
    monkeypatch.setattr(projection, "derive_fx_cross", lambda *args, **kwargs: SimpleNamespace(
        available=True, rate=Decimal("1.1"), status="ok", source_ids=("s1", "s2", "s3")))
    balances = (projection.CashBalance("a", "USD", Decimal("10"), Decimal("10"), Decimal("0"), Decimal("0")),)
    (converted,) = projection._convert_cash(
        balances, fx_store=store, base_currency="EUR", as_of="2026-03-03T00:00:00Z", known_at="2026-03-03T00:00:00Z")
    assert converted.status == "available"
    assert converted.valid_at == "2026-03-01T23:30:00-05:00"
    assert converted.known_at == "2026-03-01T23:30:00-05:00"


# --- T-K15: delisting liquidation (AUD-025) -----------------------------------------------------------------------

PRICE_DAY_EUR_PER_USD = 0.92  # up to the last bar before the delisting
DISCOVERY_EUR_PER_USD = 0.90  # from the delisting day on, i.e. at the discovery (the closure is known on 2026-11-02)


def _write_two_rate_fx(root: Path) -> None:
    path = root / "data" / "clean" / "fx.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for day in pd.bdate_range("2026-10-01", "2026-11-30"):
        eur_per_usd = PRICE_DAY_EUR_PER_USD if day.date() <= date(2026, 10, 16) else DISCOVERY_EUR_PER_USD
        rows.append({"as_of_date": day.date().isoformat(), "base_currency": "EUR", "quote_currency": "USD", "rate": 1 / eur_per_usd,
                     "source": "ECB", "ingested_at": f"{day.date().isoformat()}T08:00:00Z"})
    pd.DataFrame(rows).to_parquet(path)


def _late_delisting_replay(monkeypatch, tmp_path: Path, readiness_pass):
    """AAA (USD) closes on 2026-10-19; the closure is known only on 2026-11-02. Returns (result, book, track, cutoff)."""

    from etf_cockpit.data.replay_membership import ListingHistory, MEMBERSHIP_POLICY
    from etf_cockpit.portfolio import paper_bots_execution as execution
    from etf_cockpit.portfolio.paper_bots_replay import run_historical_replay
    from tests.test_paper_bots import _rows
    from tests.test_paper_bots_execution import _allow, _book, _exec_config, _history_with_columns
    from tests.test_replay_pit_membership import _interval

    keys = ("VWCE", "AAA", "BBB", "BAD")
    listing = ListingHistory((
        *(_interval(key) for key in keys),
        _interval("AAA", end="2026-10-19", known="2026-11-02T00:00:00+00:00", revision=2),
    ))
    monkeypatch.setattr(ListingHistory, "from_root", classmethod(lambda cls, root, **_: listing))
    known = datetime(2026, 10, 14, 12, tzinfo=timezone.utc)
    history = pd.DataFrame(_history_with_columns(_rows(known)))
    history["as_of_date"], history["membership_policy"] = known.date().isoformat(), MEMBERSHIP_POLICY
    cutoff = datetime(2026, 11, 16, tzinfo=timezone.utc)
    _write_two_rate_fx(tmp_path)
    book = _book(currencies={"AAA": "USD"}, known_at=cutoff)
    track = execution.replay_track(tmp_path, _exec_config())
    _allow(tmp_path, track)
    result = run_historical_replay(cutoff, root=tmp_path, history=history, price_book=book, now=cutoff, history_source="backfill")
    return result, book, track, cutoff


def _liquidation_sales(result):
    return [row for row in result.records
            if row["instrument_id"] == "AAA" and row["side"] == "sell" and row["status"] == "filled"]


def test_k15_1_the_liquidation_uses_the_fx_rate_of_the_price_day(monkeypatch, tmp_path: Path, readiness_pass) -> None:
    result, book, track, _ = _late_delisting_replay(monkeypatch, tmp_path, readiness_pass)
    assert result.status in {"available", "partial"}, (result.reason, result.warnings)
    sales = _liquidation_sales(result)
    assert sales, (result.records, result.warnings)
    for sale in sales:
        assert sale["price_basis"] == "last_pre_delisting_close" and sale["price_as_of_date"] == "2026-10-16"
        assert sale["liquidation_at"].startswith("2026-11-02")  # booked at the discovery, as before
        assert float(sale["fx_rate"]) == pytest.approx(PRICE_DAY_EUR_PER_USD, abs=1e-9)  # 0.90 before the change
        assert Decimal(sale["traded_notional_eur"]) == Decimal(sale["quantity"]) * Decimal(sale["fill_price"]) * Decimal(sale["fx_rate"])


def test_k15_2_the_report_counts_the_liquidations_and_their_value(monkeypatch, tmp_path: Path, readiness_pass) -> None:
    from etf_cockpit.portfolio import paper_bots_execution as execution
    from etf_cockpit.portfolio.paper_bots_report import build_track_report
    from tests.test_paper_bots_execution import _exec_config

    result, book, track, cutoff = _late_delisting_replay(monkeypatch, tmp_path, readiness_pass)
    sales = _liquidation_sales(result)
    assert sales
    report = build_track_report(tmp_path, track, _exec_config(), cutoff, price_book=book)
    assert report["delisting_liquidations"] == len({(row["bot_id"], row["instrument_id"], row["delisting_date"]) for row in sales})
    assert report["delisting_liquidation_value_eur"] == pytest.approx(sum(float(row["traded_notional_eur"]) for row in sales))
    assert report["delisting_liquidation_value_eur"] > 0
    assert report["execution_allowed"] is False


def test_k15_3_a_forward_holding_without_a_bar_is_never_sold(monkeypatch, tmp_path: Path, readiness_pass) -> None:
    from etf_cockpit.portfolio import paper_bots_report as reports
    from tests.test_paper_bots_execution import SESSIONS, _book, _execute, _ready, _records

    last_bar = date(2026, 10, 15)
    gone = {("AAA", day) for day in SESSIONS if day > last_bar}
    book = _ready(monkeypatch, tmp_path, missing=gone)
    _execute(tmp_path, book, as_of=datetime(2026, 11, 20, 12, tzinfo=timezone.utc))
    # After more sessions than max_stale_mark_sessions (5) the daily value is unavailable ...
    assert reports._mark(book, "AAA", date(2026, 10, 15), None, 5) is not None
    assert reports._mark(book, "AAA", date(2026, 10, 29), None, 5) is None
    # ... and nothing is sold: no sale record and no delisting basis exists on the forward track.
    records = _records(tmp_path)
    assert not [row for row in records if row["instrument_id"] == "AAA" and row["side"] == "sell" and row["status"] == "filled"]
    assert not [row for row in records if row.get("price_basis") == "last_pre_delisting_close"]
