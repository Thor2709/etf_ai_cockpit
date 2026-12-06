"""Audit 2026-12-06 WP06: orders, fills and transaction costs (one test per record)."""

from __future__ import annotations

from datetime import datetime

import pytest


def test_calc051_fractional_lots_and_target_vol_are_honoured() -> None:
    from etf_cockpit.portfolio.rebalancing import RebalanceConstraints, _lot_quantity, proposed_new_weight

    assert _lot_quantity(275.0, 100.0, None, RebalanceConstraints(allow_fractional_lots=True)) == pytest.approx(2.75)
    assert proposed_new_weight(0.1, 0.3, "buy", 0.2, forecast_vol=0.2, target_vol=-0.16) is None


def test_new87_stop_at_or_beyond_the_entry_is_rejected() -> None:
    from etf_cockpit.analysis.candles.backtest_safety import backtest_candle_templates

    with pytest.raises(ValueError):
        backtest_candle_templates([], stop_pct=1.5)


def test_calc014_opportunity_cost_keeps_its_sign() -> None:
    from etf_cockpit.analysis.sparebank.valuation import implementation_shortfall

    result = implementation_shortfall(reference_price=100.0, filled_quantity=1.0, fill_price=100.0, unfilled_quantity=1.0, end_price=70.0)
    assert result["shortfall"] == pytest.approx(-30.0)
    sold = implementation_shortfall(reference_price=100.0, filled_quantity=1.0, fill_price=90.0, side="sell")
    assert sold["shortfall"] == pytest.approx(10.0)


def test_calc015_asks_are_consumed_from_the_best_price() -> None:
    from etf_cockpit.analysis.sparebank.valuation import executable_order

    result = executable_order(1.0, [{"price": 120.0, "quantity": 1.0}, {"price": 100.0, "quantity": 1.0}])
    assert result["vwap"] == pytest.approx(100.0)


def _calendar():
    from datetime import date, timezone

    from etf_cockpit.backtest.event_engine import CertifiedSessionCalendar
    from etf_cockpit.data.market_calendar import ListingCalendarEvidence

    return CertifiedSessionCalendar(ListingCalendarEvidence(
        listing_id="listing:ETF-A:XNYS", instrument_id="ETF-A", mic="XNYS", calendar_id="XNYS", timezone="America/New_York",
        source_id="identity:test-calendar", source_checksum="a" * 64, valid_from=date(2020, 1, 1),
        known_at=datetime(2020, 1, 2, tzinfo=timezone.utc)))


def test_new71_float_fills_complete_the_order() -> None:
    from etf_cockpit.backtest.event_engine import EventDrivenBacktest, MarketEvent, OrderRequest

    events = [OrderRequest(datetime(2026, 7, 17, 9, 59), "order-a", "ETF-A", "buy", 0.8)]
    events += [MarketEvent(datetime(2026, 7, 17, 10, minute), "ETF-A", 100.0, 102.0, 98.0, 101.0, available_quantity=0.1)
               for minute in range(1, 9)]
    result = EventDrivenBacktest(calendars={"ETF-A": _calendar()}).replay(events)
    assert result.fills[-1].remaining_quantity == 0.0
    assert len(result.fills) == 8


def test_calc050_price_improvement_is_negative_impact() -> None:
    from etf_cockpit.core.config import load_config
    from etf_cockpit.portfolio.costs import compare_realised_fill, estimate_execution_cost

    result = compare_realised_fill(estimate_execution_cost(load_config(), "VWCE", 5_000.0), reference_price=100.0, fill_price=99.5, side="buy")
    assert result["realised_price_impact_bps"] == pytest.approx(-50.0)
    assert result["absolute_slippage_bps"] == pytest.approx(50.0)


def _tca(**fill_changes: object):
    from etf_cockpit.trading.tca import TCACalculator
    from tests.test_tca import _fill, _order

    fill = _fill(quantity=10.0, price=110.0, fee=0.0)
    fill.update(fill_changes)
    return TCACalculator().calculate(fill, _order())


def test_new30_bps_cost_uses_the_arrival_notional() -> None:
    assert _tca().realised_cost_bps == pytest.approx(1000.0)


def test_new30_ccy_fee_in_another_currency_leaves_the_total_unavailable() -> None:
    record = _tca(fee=5.0, currency="USD", fee_currency="EUR")
    assert record.realised_total_cost is None


def test_new45_bool_is_not_a_number() -> None:
    from etf_cockpit.signals.strategy_templates import _number

    assert _number(True) is None
