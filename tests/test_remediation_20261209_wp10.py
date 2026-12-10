"""Remediation burst 2026-12-09, lane WP10: optimiser tasks T-D17, T-E07, T-F01a, T-F01b."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.portfolio import optimiser as optimiser_module
from etf_cockpit.portfolio.optimiser import OptimiserConstraints, OptimiserSolution, PortfolioOptimiser


def _fixed_weight_solution(weights: dict[str, float]):
    def solve(self, method, *, constraints=None, current_weights=None, expected_returns=None):
        series = pd.Series(weights, dtype=float)
        return OptimiserSolution(str(method), series, "success", True, None, {"feasible": True, "warnings": ()})

    return solve


def _d17_frame(rows: int = 6) -> pd.DataFrame:
    # 6 rows: the training head is the first 4 and the validation tail the last 2.
    return pd.DataFrame({"A": [0.01, 0.02, -0.01, 0.0, 0.5, 0.5], "B": [0.0, 0.01, 0.0, 0.01, 0.0, 0.0]})


def test_D17_4_validation_path_is_one_buy_and_hold_trade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PortfolioOptimiser, "solve", _fixed_weight_solution({"A": 0.5, "B": 0.5}))
    optimiser = PortfolioOptimiser(_d17_frame())
    free = optimiser.compare(["equal_weight"], cost_bps=0.0).iloc[0]
    assert free["validation_observations"] == 2
    assert free["validation_return_ann"] == pytest.approx(math.log(1.625) * 126, abs=1e-6)
    assert free["validation_return_ann"] == pytest.approx(61.173985, abs=1e-6)
    costly = optimiser.compare(["equal_weight"], cost_bps=100.0).iloc[0]
    assert costly["turnover"] == pytest.approx(1.0)
    assert costly["validation_return_net_ann"] == pytest.approx(math.log(0.99 * 1.625) * 126, abs=1e-6)
    assert costly["validation_return_net_ann"] == pytest.approx(59.907642, abs=1e-6)


def test_D17_5_missing_validation_return_of_a_held_instrument_gives_no_figures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PortfolioOptimiser, "solve", _fixed_weight_solution({"A": 0.5, "B": 0.5}))
    optimiser = PortfolioOptimiser(_d17_frame())
    optimiser.returns.iloc[-1, 0] = np.nan
    row = optimiser.compare(["equal_weight"], cost_bps=0.0).iloc[0]
    assert row["reason_code"] == "validation_returns_incomplete"
    assert row["validation_return_ann"] is None or pd.isna(row["validation_return_ann"])
    assert row["validation_vol_ann"] is None or pd.isna(row["validation_vol_ann"])
    assert row["validation_return_net_ann"] is None or pd.isna(row["validation_return_net_ann"])


def test_E07_1_skfolio_methods_are_stated_as_risk_objectives() -> None:
    from etf_cockpit.portfolio import optimiser_skfolio

    assert optimiser_skfolio.SKFOLIO_METHODS == ("sk_mean_variance", "sk_min_cvar", "sk_hrp")
    assert "Risk objectives only" in (optimiser_skfolio.__doc__ or "")
