"""Remediation 2026-12-09, lane WP12: signal input domain, scoring policy pins."""

from __future__ import annotations

import numpy as np
import pytest


def _legacy(total_score, **scalars):
    from etf_cockpit.core.config import load_config
    from etf_cockpit.signals.actions import preliminary_action

    options = {"confidence": 1.0, "current_weight": 0.0, "drift": 0.0, "hard_band": 0.05, "trend_200": 0.0, **scalars}
    return preliminary_action(load_config(), total_score=total_score, **options)


# ----- C09-1 (T-C09, REAUDIT-010, FC-03): the legacy total score is in [-1, 1] ----------------------

@pytest.mark.parametrize("value", [100, -1.5, 1.0000001, True, "0.5", float("nan")])
def test_c09_1_out_of_domain_total_score_holds(value: object) -> None:
    assert _legacy(value) == "hold"
    # A context in which an unbounded low score would sell.
    assert _legacy(value, current_weight=0.5, trend_200=-1.0) == "hold"


def test_c09_1_boundaries_are_valid() -> None:
    assert _legacy(1.0) == "buy"
    assert _legacy(-1.0, current_weight=0.5, trend_200=-1.0) == "sell"


# ----- A15-5 (T-A15b, CONSOL-054): the number parser rejects input that overflows a float -----------

def test_a15_5_number_parser_rejects_overflowing_input() -> None:
    from fractions import Fraction

    from etf_cockpit.signals.actions import _number

    assert _number(10**400) is None
    assert _number(Fraction(10**400)) is None
    assert _number(10**300) == 1e300  # still representable
    assert _legacy(0.9, confidence=10**400) == "hold"
