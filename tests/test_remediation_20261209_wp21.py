"""Remediation 2026-12-09, WP21: data-layer tests (T-K02, T-K04b, T-K05b)."""

from __future__ import annotations

from decimal import Decimal

import pandas as pd
import pytest

from etf_cockpit.data.market_adjustments import (
    FXObservation,
    apply_total_return_adjustments,
    derive_fx_cross,
)
from etf_cockpit.data import stock_fundamentals as store


def _fx(observation_id: str, authority: str, instant: str, rate: str) -> FXObservation:
    return FXObservation(
        observation_id=observation_id,
        base_currency="USD",
        quote_currency="EUR",
        rate=Decimal(rate),
        valid_at=instant,
        published_at=instant,
        retrieved_at=instant,
        known_at=instant,
        revision=1,
        source=f"fixture:{authority}",
        source_id=f"fixture:{authority}:{observation_id}",
        source_checksum=f"sha256:{observation_id}",
        authority=authority,
    )


def test_k02_4_official_quote_wins_over_a_later_provider_quote_of_the_same_day() -> None:
    result = derive_fx_cross(
        [
            _fx("official", "official", "2024-01-10T16:00:00Z", "1.10"),
            _fx("provider", "provider", "2024-01-10T16:00:01Z", "1.20"),
        ],
        "USD",
        "EUR",
        "2024-01-10T18:00:00Z",
    )

    assert result.available
    assert result.rate == pytest.approx(1.10, rel=1e-12, abs=1e-12)


def test_k02_5_docstring_names_the_price_only_column() -> None:
    assert "price_adjusted_close" in (apply_total_return_adjustments.__doc__ or "")


# --- T-K04b ----------------------------------------------------------------------------------

def _period_row(**values: object) -> pd.DataFrame:
    row = {
        "instrument_id": "T", "period_end": "2025-12-31", "period_type": "FY", "currency": "USD",
        "source": "yfinance", "known_at": "2026-02-15", "available_at": "2026-02-15", **values,
    }
    return pd.DataFrame([row])


def test_k04_4_a_missing_value_with_a_currency_entry_reads_currency_mismatch() -> None:
    frame = _period_row(net_income_parent=100.0, revenue=float("nan"), revenue_currency="currency_mismatch")
    period = store.periods_for("T", frame, ["yfinance"])[0]

    assert period.values["__currency_revenue"] == "currency_mismatch"


@pytest.mark.parametrize("minority_interest, blocked", [(5.0, True), (-5.0, True), (0.0, False)])
def test_k04_5_a_nonzero_minority_interest_blocks_unverified_parent_income(minority_interest: float, blocked: bool) -> None:
    frame = _period_row(net_income_parent=100.0, minority_interest=minority_interest)
    period = store.periods_for("T", frame, ["yfinance"])[0]

    assert ("net_income_parent" not in period.values) is blocked
