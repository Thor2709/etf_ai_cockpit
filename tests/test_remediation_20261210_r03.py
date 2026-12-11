"""T-R03 (J-13): the valuation price must be at most 5 business days old at the decision time."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from etf_cockpit.analysis.stock_universe import market_inputs
from etf_cockpit.data.stock_fundamentals import load_stock_config


def _bars(day: str) -> pd.DataFrame:
    return pd.DataFrame({
        "etf_id": ["AAA"], "date": pd.to_datetime([day]), "close": [10.0], "adjusted_close": [10.0], "volume": [100.0],
        "currency": ["USD"], "stock_splits": [0.0], "dividends": [0.0], "actions_evidenced": [True],
    })


def _market(price_day: str, decision_day: str):
    decision = datetime.fromisoformat(f"{decision_day}T12:00:00").replace(tzinfo=timezone.utc)
    return market_inputs(_bars(price_day), None, "USD", decision, pd.DataFrame(), load_stock_config())


def test_r03_price_six_business_days_old_gives_no_market_inputs_and_names_the_date():
    # 2026-05-20 is a Wednesday; 2026-05-28 is the 6th business day after it
    market = _market("2026-05-20", "2026-05-28")
    assert market.price is None
    assert "2026-05-20" in market.unavailable_reason and "5 business days" in market.unavailable_reason


def test_r03_price_five_business_days_old_is_kept():
    market = _market("2026-05-20", "2026-05-27")
    assert market.price == 10.0 and market.unavailable_reason is None


def test_r03_a_weekend_counts_as_no_business_days():
    # Friday price, Monday decision: one business day, plus a weekend that adds none
    assert _market("2026-05-22", "2026-05-25").price == 10.0
    # Friday price, the Friday after next (10 calendar days, 5 business days) is kept; one more business day is not
    assert _market("2026-05-15", "2026-05-22").price == 10.0
    assert _market("2026-05-15", "2026-05-25").price is None
    # Saturday decision with a Friday price is 0 business days after Friday
    assert _market("2026-05-22", "2026-05-23").price == 10.0


def test_r03_a_long_stale_price_has_no_market_cap_reason():
    market = _market("2026-03-01", "2026-05-10")
    assert market.price is None and "2026-03-01" in market.unavailable_reason
