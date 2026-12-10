"""Remediation 2026-12-09, work package WP17 (tasks T-J03, T-J04, T-J05): Sparebank valuation and claim guards."""

from __future__ import annotations

import pytest

from etf_cockpit.analysis.sparebank.bank_economics import credit_reconciliation
from etf_cockpit.analysis.sparebank.claim import _fact_number, build_claim_state
from etf_cockpit.analysis.sparebank.valuation import buyback_accretion, expected_irr, owner_valuation, valuation


def _state(earnings: float | None, book: float, tangible: float) -> dict[str, object]:
    return {
        "owner_attributable_book": book,
        "owner_attributable_earnings": earnings,
        "period_end_ec_count": 10,
        "outstanding_ec_count": 10,  # owner_valuation returns unavailable without the reconciling count
        "owner_attributable_tangible_book": tangible,
    }


# --- T-J03: ROE and ROTE need earnings and a positive base (AUD-003) ---------------------------------


def test_j03_1_missing_earnings_gives_no_ratio_and_no_exception() -> None:
    result = owner_valuation(_state(None, 1200.0, 1150.0), allow_partial=True)
    assert result["roe"] is None
    assert result["rote"] is None


def test_j03_2_loss_over_negative_equity_gives_no_ratio() -> None:
    result = owner_valuation(_state(-50.0, -1200.0, -1150.0), allow_partial=True)
    assert result["roe"] is None
    assert result["rote"] is None


def test_j03_3_loss_over_positive_equity_stays_negative() -> None:
    result = owner_valuation(_state(-50.0, 1200.0, 1150.0), allow_partial=True)
    assert result["roe"] == pytest.approx(-0.0416667, abs=5e-8)
    assert result["rote"] == pytest.approx(-0.0434783, abs=5e-8)


def test_j03_4_profit_over_positive_equity() -> None:
    result = owner_valuation(_state(100.0, 1200.0, 1150.0), allow_partial=True)
    assert result["roe"] == pytest.approx(0.0833333, abs=5e-8)
    assert result["rote"] == pytest.approx(0.0869565, abs=5e-8)


# --- T-J04: IRR without division, buy-back price, guarded reverse valuation (AUD-004) ----------------


def test_j04_1_irr_with_many_periods_does_not_divide_by_zero() -> None:
    assert expected_irr(100.0, [0.0] * 170 + [10.0]) == pytest.approx(-0.013375156821, abs=1e-9)


def test_j04_2_irr_unchanged_for_short_flows() -> None:
    assert expected_irr(100.0, [10.0, 10.0, 110.0]) == pytest.approx(0.10, abs=1e-12)
    assert expected_irr(100.0, [0.0] * 160 + [10.0]) == pytest.approx(-0.014199986251, abs=1e-9)


def test_j04_3_buyback_price_must_be_above_zero() -> None:
    with pytest.raises(ValueError):
        buyback_accretion(1000.0, 1500.0, 100.0, 10.0, -5.0)
    with pytest.raises(ValueError):
        buyback_accretion(1000.0, 1500.0, 100.0, 10.0, 0.0)
    result = buyback_accretion(1000.0, 1500.0, 100.0, 10.0, 5.0)
    assert result["book_per_ec_after"] == pytest.approx(10.555556, abs=1e-6)
    assert result["intrinsic_per_ec_after"] == pytest.approx(16.111111, abs=1e-6)


def _claim():
    facts = {
        "ec_capital": {"available": True, "value": 100.0},
        "overkursfond": {"available": True, "value": 50.0},
        "utjevningsfond": {"available": True, "value": 250.0},
        "sparebankens_fond": {"available": True, "value": 600.0},
        "gavefond": {"available": True, "value": 0.0},
        "registered_ec_count": {"available": True, "value": 4.0},
        "ec_attributable_result": {"available": True, "value": 48.0},
    }
    return build_claim_state({"facts": facts, "effective_at": "2024-12-31", "known_at": "2025-03-01T00:00:00Z", "source_url": "synthetic"})


def test_j04_4_reverse_valuation_with_k_not_above_g_is_unavailable() -> None:
    assumptions = {"price_to_book": 1.2, "k": 0.03, "g": 0.05}
    # Without a sustainable ROE, `valuation` replaces `reverse` with the book reverse (SUSTAINABLE_ROE_UNAVAILABLE):
    # the spec's reason code shows only when that replacement does not apply (spec/code mismatch, reported).
    assert valuation(_claim(), price=150.0, assumptions=assumptions, pit_verified=True)["reverse"]["status"] == "unavailable"
    result = valuation(_claim(), price=150.0, assumptions={**assumptions, "sustainable_roe": 0.12}, pit_verified=True)
    assert result["reverse"]["reason_code"] == "REVERSE_INPUTS_INVALID"


def test_j04_5_irr_root_below_the_bracket_is_none() -> None:
    assert expected_irr(100.0, [0.5]) is None


# --- T-J05: claim parser types, period date, stage 3 names (AUD-005) ---------------------------------


def test_j05_1_fact_number_rejects_booleans_and_overflow() -> None:
    assert _fact_number({"x": True}, "x") is None
    assert _fact_number({"x": 10**400}, "x") is None
    assert _fact_number({"x": 2}, "x") == 2.0


def _period_claim(effective_at: str, **fact_overrides: object):
    facts: dict[str, object] = {
        "ec_capital": {"available": True, "value": 100.0},
        "overkursfond": {"available": True, "value": 50.0},
        "utjevningsfond": {"available": True, "value": 250.0},
        "sparebankens_fond": {"available": True, "value": 600.0},
        "gavefond": {"available": True, "value": 0.0},
        "registered_ec_count": {"available": True, "value": 4.0},
    }
    facts.update(fact_overrides)
    return build_claim_state({"facts": facts, "effective_at": effective_at, "known_at": "2026-05-01T00:00:00Z", "source_url": "synthetic"})


def test_j05_2_period_date_is_compared_in_utc() -> None:
    claim = _period_claim("2026-03-31T23:30:00-05:00")
    assert "CLAIM_STATEMENT_PERIOD_CONFLICT" not in claim.reason_codes
    assert "CLAIM_STATEMENT_PERIOD_MISSING" not in claim.reason_codes


def test_j05_3_true_period_conflict_stays() -> None:
    claim = _period_claim("2026-03-31T00:00:00Z", ec_capital={"available": True, "value": 100.0, "period": "2025-12-31"})
    assert "CLAIM_STATEMENT_PERIOD_CONFLICT" in claim.reason_codes


def test_j05_4_stage3_net_carrying_amount_name() -> None:
    result = credit_reconciliation(closing_stage3=500.0, closing_allowance=120.0)
    assert result.stage3_net_carrying_amount == 380.0
    assert not hasattr(result, "writeoff_net_exposure")
