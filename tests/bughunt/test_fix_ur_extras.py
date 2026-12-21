from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from etf_cockpit.portfolio.attribution import build_performance_attribution
from etf_cockpit.portfolio.stress_testing import reverse_stress


def _reference_context() -> SimpleNamespace:
    return SimpleNamespace(
        resolution=SimpleNamespace(
            declaration=SimpleNamespace(
                start_date="2025-01-02",
                end_date="2025-01-03",
                decision_time="2025-01-03T23:59:59.999999Z",
            )
        )
    )


def _prices() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"date": "2025-01-02", "etf_id": "ALT", "adjusted_close": 100.0},
            {"date": "2025-01-03", "etf_id": "ALT", "adjusted_close": 110.0},
        ]
    )


def test_explicit_tax_is_deducted_only_once_from_net_return() -> None:
    report = build_performance_attribution(
        _prices(),
        pd.DataFrame([{"etf_id": "ALT", "current_weight": 1.0}]),
        costs=pd.DataFrame(
            [
                {"date": "2025-01-03", "category": "commission", "amount": 3.0},
                {"date": "2025-01-03", "category": "tax", "amount": 2.0},
            ]
        ),
        reference_context=_reference_context(),
        nav_eur=100.0,
    )

    assert report["time_weighted_return"] == pytest.approx(0.1)
    # EUR 5 of costs on a EUR 100 NAV is 5% in return space (issue #967 D007-N001).
    assert report["net_return_after_explicit_costs"] == pytest.approx(0.05)


def test_liquidity_reverse_stress_probes_positive_shocks() -> None:
    allocation = pd.DataFrame([{"instrument_id": "ALT", "weight": 1.0}])

    result = reverse_stress(
        allocation,
        shock_name="liquidity",
        loss_limit=1_000.0,
        notional=100_000.0,
        upper_bound=0.1,
    )

    # T-L08a (AUD-034.a): liquidity is a cost, not coverage; a liquidity-only stress fails closed.
    assert result["status"] == "unavailable"
    assert result["reason"].startswith("stress_unavailable")
    assert result["threshold"] is None


def test_partially_excluded_cost_rows_are_reported_as_excluded() -> None:
    report = build_performance_attribution(
        _prices(),
        pd.DataFrame([{"etf_id": "ALT", "current_weight": 1.0}]),
        costs=pd.DataFrame(
            [
                {"date": "2025-01-03", "category": "commission", "amount": 3.0},
                {"date": "2025-01-04", "category": "tax", "amount": 2.0},
            ]
        ),
        reference_context=_reference_context(),
        nav_eur=100.0,
    )

    assert report["status"] == "partial"
    assert "explicit_costs_outside_canonical_window_excluded" in report["warnings"]
    assert report["net_return_after_explicit_costs"] == pytest.approx(0.07)
    assert set(report["cost_attribution"]["category"]) == {"commission"}
