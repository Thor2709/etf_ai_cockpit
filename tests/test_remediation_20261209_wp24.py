"""Remediation WP24 (2026-12-09): T-K12 benchmark shadow cash, T-K14a paper-bot ledger items."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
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
