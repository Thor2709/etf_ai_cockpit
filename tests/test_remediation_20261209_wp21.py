"""Remediation 2026-12-09, WP21: data-layer tests (T-K02, T-K04b, T-K05b)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from etf_cockpit.data.market_adjustments import (
    FXObservation,
    apply_total_return_adjustments,
    derive_fx_cross,
)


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
