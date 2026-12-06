from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
import sqlite3
from threading import Barrier

import pytest

from etf_cockpit.core.config import SettlementConfig, load_settlement_config
from etf_cockpit.portfolio.ledger import Ledger
from etf_cockpit.portfolio.paper_trading import PaperLedger
from etf_cockpit.trading.cash_reservation import InsufficientBuyingPower
from etf_cockpit.trading.order_lifecycle import (
    ALLOWED_TRANSITIONS,
    OrderLifecycle,
    OrderLifecycleError,
    OrderState,
    OrderTransitionError,
)


class FixedCashSource:
    cash_includes_unsettled_trades = False

    def __init__(self, amount: Decimal) -> None:
        self.amount = amount

    def cash_balance(self, *, account_id: str, currency: str, as_of: datetime) -> Decimal:
        assert account_id == "account-1"
        assert currency == "EUR"
        return self.amount


def _lifecycle(path: Path, cash: Decimal = Decimal("1000")) -> OrderLifecycle:
    return OrderLifecycle(
        path,
        FixedCashSource(cash),
        settlement=SettlementConfig(settlement_lags={"XETRA": {"etf": 2}}),
    )


def _reserve(
    lifecycle: OrderLifecycle,
    *,
    order_id: str = "order-1",
    idempotency_key: str = "request-1",
    quantity: Decimal = Decimal("10"),
    price: Decimal = Decimal("10"),
    fee: Decimal = Decimal("0"),
) -> object:
    return lifecycle.reserve_order(
        account_id="account-1",
        order_id=order_id,
        idempotency_key=idempotency_key,
        currency="EUR",
        side="buy",
        quantity=quantity,
        limit_price=price,
        fee_estimate=fee,
        venue="XETRA",
        instrument_type="etf",
        occurred_at=datetime(2026, 9, 30, 10, tzinfo=timezone.utc),
    )


def test_two_concurrent_reservations_cannot_double_spend_cash(tmp_path: Path) -> None:
    db_path = tmp_path / "orders.sqlite3"
    first = _lifecycle(db_path, Decimal("100"))
    second = _lifecycle(db_path, Decimal("100"))
    barrier = Barrier(2)

    def reserve(lifecycle: OrderLifecycle, suffix: str) -> str:
        barrier.wait()
        try:
            _reserve(
                lifecycle,
                order_id=f"order-{suffix}",
                idempotency_key=f"request-{suffix}",
                quantity=Decimal("8"),
            )
            return "reserved"
        except (InsufficientBuyingPower, OrderLifecycleError):
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda item: reserve(*item), [(first, "a"), (second, "b")]))

    assert sorted(outcomes) == ["rejected", "reserved"]
    assert first.available_buying_power(
        account_id="account-1",
        currency="EUR",
        as_of=datetime(2026, 9, 30, 10, tzinfo=timezone.utc),
    ) == Decimal("20")


def test_duplicate_idempotency_key_creates_one_order_intent(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path / "orders.sqlite3")

    first = _reserve(lifecycle)
    duplicate = _reserve(lifecycle)

    assert first.order_id == duplicate.order_id
    assert lifecycle.event_count() == 2
    with sqlite3.connect(lifecycle.db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM order_intents").fetchone()[0] == 1


def test_partial_fill_keeps_exact_decimal_residual_reservation(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path / "orders.sqlite3")
    _reserve(lifecycle, fee=Decimal("0.25"))
    lifecycle.transition(
        "order-1",
        OrderState.ACKNOWLEDGED,
        event_key="paper-ack",
        occurred_at=datetime(2026, 9, 30, 10, tzinfo=timezone.utc),
    )

    _, reservation = lifecycle.record_fill(
        "order-1",
        fill_id="fill-1",
        quantity=Decimal("4"),
        price=Decimal("9.95"),
        fee=Decimal("0.10"),
        occurred_at=datetime(2026, 9, 30, 10, tzinfo=timezone.utc),
    )

    assert reservation.remaining_quantity == Decimal("6")
    assert reservation.reserved_amount == Decimal("60.15")
    assert lifecycle.available_buying_power(
        account_id="account-1",
        currency="EUR",
        as_of=datetime(2026, 9, 30, 10, 0, 1, tzinfo=timezone.utc),
    ) == Decimal("899.95")  # A16-F1..F7: 1000 - 39.90 filled debit - 60.15 residual buffer.


def test_partial_fill_unsettled_debit_requires_posting_on_settlement_date(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path / "orders.sqlite3")
    _reserve(lifecycle, fee=Decimal("0.25"))
    lifecycle.transition(
        "order-1",
        OrderState.ACKNOWLEDGED,
        event_key="paper-ack",
        occurred_at=datetime(2026, 9, 30, 10, tzinfo=timezone.utc),
    )

    lifecycle.record_fill(
        "order-1",
        fill_id="fill-1",
        quantity=Decimal("4"),
        price=Decimal("9.95"),
        fee=Decimal("0.10"),
        occurred_at=datetime(2026, 9, 30, 10, tzinfo=timezone.utc),
    )

    assert lifecycle.available_buying_power(
        account_id="account-1",
        currency="EUR",
        as_of=datetime(2026, 9, 30, 10, 0, 1, tzinfo=timezone.utc),
    ) == Decimal("899.95")  # A16-F1..F7: only the remaining quantity retains the fee buffer.
    assert lifecycle.available_buying_power(
        account_id="account-1",
        currency="EUR",
        as_of=datetime(2026, 10, 2, 0, tzinfo=timezone.utc),
    ) == Decimal("899.95")  # A16-F1..F7: settlement does not restore the spent fee buffer.


def test_fill_cannot_consume_cash_reserved_for_another_order(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path / "orders.sqlite3", Decimal("100"))
    _reserve(lifecycle, order_id="order-a", idempotency_key="request-a", quantity=Decimal("8"))
    _reserve(lifecycle, order_id="order-b", idempotency_key="request-b", quantity=Decimal("2"))
    lifecycle.transition("order-a", OrderState.ACKNOWLEDGED, event_key="ack-a")

    with pytest.raises(OrderLifecycleError, match="reserved for another"):
        lifecycle.record_fill(
            "order-a",
            fill_id="fill-a",
            quantity=Decimal("8"),
            price=Decimal("11"),
            occurred_at=datetime(2026, 9, 30, 10, tzinfo=timezone.utc),
        )

    assert lifecycle.get_state("order-a") is OrderState.ACKNOWLEDGED
    assert lifecycle.get_reservation("order-a").reserved_amount == Decimal("80")


def test_reconciled_fills_commit_cash_before_reservation_is_released(tmp_path: Path) -> None:
    at = datetime(2026, 9, 30, 10, tzinfo=timezone.utc)
    full = _lifecycle(tmp_path / "full.sqlite3", Decimal("1000"))
    _reserve(full, quantity=Decimal("10"))
    full.mark_unknown("order-1", event_key="full-unknown", reason="Submission result was lost", occurred_at=at)
    full.reconcile(
        "order-1",
        OrderState.FILLED,
        event_key="full-reconciled",
        reason="Broker fill evidence matched",
        fill_id="fill-full",
        fill_quantity=Decimal("10"),
        fill_price=Decimal("10"),
        fill_fee=Decimal("0"),
        fill_fx_rate=Decimal("1"),
        fill_cash_change=Decimal("-100"),
        occurred_at=at,
    )
    assert full.available_buying_power(account_id="account-1", currency="EUR", as_of=at) == Decimal("900")
    with pytest.raises(OrderLifecycleError, match="available buying power"):
        _reserve(full, order_id="full-second", idempotency_key="full-second", quantity=Decimal("91"))

    partial = _lifecycle(tmp_path / "partial.sqlite3", Decimal("1000"))
    _reserve(partial, quantity=Decimal("10"))
    partial.mark_unknown("order-1", event_key="partial-unknown", reason="Submission result was lost", occurred_at=at)
    partial.reconcile(
        "order-1",
        OrderState.PARTIALLY_FILLED,
        event_key="partial-reconciled",
        reason="Broker partial fill evidence matched",
        remaining_quantity=Decimal("6"),
        fill_id="fill-partial",
        fill_quantity=Decimal("4"),
        fill_price=Decimal("10"),
        fill_fee=Decimal("0"),
        fill_fx_rate=Decimal("1"),
        fill_cash_change=Decimal("-40"),
        occurred_at=at,
    )
    assert partial.get_reservation("order-1").reserved_amount == Decimal("60")
    assert partial.available_buying_power(account_id="account-1", currency="EUR", as_of=at) == Decimal("900")
    with pytest.raises(OrderLifecycleError, match="available buying power"):
        _reserve(partial, order_id="partial-second", idempotency_key="partial-second", quantity=Decimal("91"))

def test_unknown_state_requires_reconciliation_and_blocks_transitions(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path / "orders.sqlite3")
    _reserve(lifecycle)
    lifecycle.transition("order-1", OrderState.ACKNOWLEDGED, event_key="paper-ack")

    event = lifecycle.transition(
        "order-1",
        OrderState.UNKNOWN,
        event_key="callback-unknown",
        payload={"reason": "connection state unavailable"},
    )

    assert event.state is OrderState.RECONCILIATION_REQUIRED
    assert lifecycle.get_state("order-1") is OrderState.RECONCILIATION_REQUIRED
    with pytest.raises(OrderTransitionError):
        lifecycle.transition("order-1", OrderState.ACKNOWLEDGED, event_key="retry")


def test_illegal_transition_is_rejected_and_paper_shares_the_transition_table(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path / "orders.sqlite3")
    _reserve(lifecycle)

    with pytest.raises(OrderTransitionError):
        lifecycle.transition("order-1", OrderState.FILLED, event_key="illegal-fill")

    assert PaperLedger.ORDER_TRANSITIONS is ALLOWED_TRANSITIONS


@pytest.mark.parametrize(
    ("venue", "hour", "expected"),
    (
        ("XETR", 23, date(2026, 10, 1)),
        ("XOSL", 23, date(2026, 10, 1)),
        ("XLON", 23, date(2026, 10, 1)),
        ("XNYS", 1, date(2026, 9, 29)),
        ("XETRA", 23, date(2026, 10, 1)),
        ("unmapped", 23, None),
    ),
)
def test_order_trade_date_uses_exchange_local_time(tmp_path: Path, venue: str, hour: int, expected: date | None) -> None:
    lifecycle = _lifecycle(tmp_path / "orders.sqlite3")
    assert lifecycle._trade_date(venue, datetime(2026, 9, 30, hour, 30, tzinfo=timezone.utc)) == expected


def test_settlement_uses_configured_business_day_lag_and_unknown_fails_closed() -> None:
    settlement = SettlementConfig(settlement_lags={"XETRA": {"etf": 2}, "US": {"stock": 1}})

    assert settlement.settlement_date("XETRA", "etf", date(2026, 10, 2)) == date(2026, 10, 6)
    assert settlement.settlement_date("unknown", "etf", date(2026, 10, 2)) is None
    assert load_settlement_config(Path("configs")).settlement_date("XETRA", "etf", date(2026, 10, 2)) == date(2026, 10, 6)


def test_ledger_cash_source_returns_settled_decimal_balance() -> None:
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        """
        CREATE TABLE ledger_accounts(account_id TEXT, authority TEXT, account_role TEXT);
        CREATE TABLE ledger_entries(
            entry_id TEXT, authority TEXT, effective_at TEXT, settlement_at TEXT, recorded_at TEXT, status TEXT
        );
        CREATE TABLE ledger_postings(
            entry_id TEXT, authority TEXT, account_id TEXT, currency TEXT,
            debit_amount TEXT, credit_amount TEXT
        );
        INSERT INTO ledger_accounts VALUES ('cash-eur', 'broker', 'cash');
        INSERT INTO ledger_entries VALUES (
            'settled', 'broker', '2026-09-29T10:00:00Z', '2026-09-29T10:00:00Z', '2026-09-29T10:00:00Z', 'posted'
        );
        INSERT INTO ledger_entries VALUES (
            'unsettled', 'broker', '2026-09-30T10:00:00Z', '2026-10-01T10:00:00Z', '2026-09-30T10:00:00Z', 'posted'
        );
        INSERT INTO ledger_postings VALUES ('settled', 'broker', 'cash-eur', 'EUR', '100.25', '0');
        INSERT INTO ledger_postings VALUES ('unsettled', 'broker', 'cash-eur', 'EUR', '50', '0');
        """
    )

    balance = Ledger(connection).cash_balance(
        account_id="cash-eur",
        currency="EUR",
        as_of=datetime(2026, 9, 30, 10, tzinfo=timezone.utc),
    )

    assert balance == Decimal("100.25")
    connection.close()
