from __future__ import annotations

import pandas as pd

from etf_cockpit.core.config import load_config
from etf_cockpit.data.sample_data import generate_sample_prices
from etf_cockpit.data.validation import validate_prices


def test_stale_data_blocks_signal_generation() -> None:
    config = load_config()
    prices = generate_sample_prices(config, periods=300, end_date=pd.Timestamp("2026-01-01").date())
    report = validate_prices(prices, as_of_date=pd.Timestamp("2026-06-26").date())
    assert "stale_data" in {issue.code for issue in report.issues if issue.severity == "block"}


def test_invalid_ohlc_blocks_etf() -> None:
    config = load_config()
    prices = generate_sample_prices(config, periods=300, end_date=pd.Timestamp("2026-06-26").date())
    prices.loc[0, "high"] = 0
    report = validate_prices(prices, as_of_date=pd.Timestamp("2026-06-26").date())
    assert "invalid_ohlc" in {issue.code for issue in report.issues}


def test_missing_dates_block_explicitly_and_never_raise_nat_comparison_errors() -> None:
    config = load_config()
    as_of = pd.Timestamp("2026-06-26").date()
    prices = generate_sample_prices(config, periods=300, end_date=as_of)
    baseline = validate_prices(prices, as_of_date=as_of)
    assert "invalid_dates" not in {issue.code for issue in baseline.issues}

    damaged = prices.copy()
    damaged["date"] = pd.to_datetime(damaged["date"])
    damaged.loc[damaged.index[:2], "date"] = pd.NaT
    report = validate_prices(damaged, as_of_date=as_of)
    blocked = {issue.code for issue in report.issues if issue.severity == "block"}
    assert "invalid_dates" in blocked
    assert report.as_of_date == as_of

    # Without an explicit as-of the latest valid date is used, not a NaT/date comparison.
    assert validate_prices(damaged).as_of_date == max(pd.to_datetime(prices["date"]).dt.date)

    all_missing = prices.copy()
    all_missing["date"] = pd.NaT
    only = validate_prices(all_missing, as_of_date=as_of)
    assert [issue.code for issue in only.issues] == ["invalid_dates"]


def _one_instrument(rows: int = 60) -> pd.DataFrame:
    prices = generate_sample_prices(load_config(), periods=rows, end_date=pd.Timestamp("2026-06-26").date())
    return prices.loc[prices["etf_id"] == prices["etf_id"].iloc[0]].reset_index(drop=True)


def test_currency_units_are_normalised_per_cell_type_and_case() -> None:
    import numpy as np

    prices = _one_instrument()
    prices["currency"] = prices["currency"].astype(object)
    prices.loc[0:9, "currency"] = np.str_(" gbp ")
    prices.loc[10:19, "currency"] = "GBp"
    prices.loc[20:24, "currency"] = pd.NA
    report = validate_prices(prices, min_history_days=1)
    messages = {issue.code: issue.message for issue in report.issues}
    assert "missing_currency" in messages
    assert messages["mixed_currency"].endswith(f": {', '.join(sorted({'GBP', 'GBp', prices.loc[30, 'currency'].upper()}))}.")

    prices["currency"] = pd.Series([1, 1.0] * (len(prices) // 2), dtype=object)  # equal values whose texts differ stay two units
    report = validate_prices(prices, min_history_days=1)
    assert {issue.code: issue.message for issue in report.issues}["mixed_currency"].endswith(": 1, 1.0.")


def test_validation_never_writes_into_the_callers_frame() -> None:
    prices = _one_instrument()
    prices["close"] = prices["close"].astype(object)
    prices.loc[3, "close"] = "not a price"
    before = prices.copy()
    report = validate_prices(prices, min_history_days=1)
    assert "invalid_price_values" in {issue.code for issue in report.issues}
    pd.testing.assert_frame_equal(prices, before)


def test_unhashable_currency_cells_and_a_duplicated_currency_column_keep_the_old_outcome() -> None:
    import pytest

    prices = _one_instrument()
    prices["currency"] = pd.Series([[1] if row % 5 == 0 else "USD" for row in range(len(prices))], dtype=object)
    report = validate_prices(prices, min_history_days=1, with_metadata=False)
    assert {issue.code: issue.message for issue in report.issues}["mixed_currency"].endswith(": USD, [1].")

    doubled = pd.concat([_one_instrument(), _one_instrument()[["currency"]]], axis=1)
    with pytest.raises(TypeError):  # the per-row units of two columns are arrays: no set of them
        validate_prices(doubled, min_history_days=1, with_metadata=False)


def test_a_duplicated_calendar_identity_column_keeps_the_old_outcome() -> None:
    import numpy as np

    days = pd.bdate_range("2024-01-02", "2024-12-31")
    close = np.linspace(100, 110, len(days))
    prices = pd.DataFrame({
        "date": [day.date() for day in days], "etf_id": "AAA", "open": close, "high": close * 1.01, "low": close * 0.99,
        "close": close, "adjusted_close": close, "volume": 100.0, "currency": "USD", "calendar_identity": "x",
    })
    doubled = pd.concat([prices, prices[["calendar_identity"]]], axis=1)
    assert validate_prices(doubled, min_history_days=1, with_metadata=False).issues == []
