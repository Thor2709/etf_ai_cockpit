"""Remediation 2026-12-09, lane WP26: T-L08a stress test (AUD-034.a/b/c)."""

from __future__ import annotations

import pandas as pd
import pytest

from etf_cockpit.portfolio.stress_testing import StressScenario, run_stress_scenario


def _run(rows: dict[str, object], shocks: dict[str, float], notional: float = 1_000.0):
    return run_stress_scenario(StressScenario("s", "S", shocks), pd.DataFrame([rows]), notional=notional, base_currency="EUR")


def test_l08_1_liquidity_is_not_coverage() -> None:
    bond = {"instrument_id": "B", "weight": 1.0, "asset_class": "bond"}
    result = _run(bond, {"equity": -0.30, "liquidity": 0.0})
    assert result.coverage["missing_instruments"] == ["B"]
    assert result.total_pnl is None
    covered = _run(bond, {"rates": -0.05, "liquidity": 0.0})
    assert covered.coverage["missing_instruments"] == []
    assert covered.total_pnl == pytest.approx(-50.0)


def test_l08_2_equity_liquidity_cost_unchanged() -> None:
    result = _run({"instrument_id": "E", "weight": 1.0, "asset_class": "equity"}, {"equity": -0.30, "liquidity": 0.01})
    assert result.total_pnl == pytest.approx(-310.0, abs=1e-9)


def test_l08_3_fund_uses_look_through_currency_share() -> None:
    shocks = {"equity": -0.30, "fx": -0.10}
    fund = {"instrument_id": "F", "weight": 1.0, "asset_class": "etf", "currency": "EUR"}

    shared = _run({**fund, "fx_exposure_share": 0.65}, shocks).instrument_contributions[0]
    assert shared["factor_components"]["equity"] == pytest.approx(-0.30, abs=1e-12)
    assert shared["factor_components"]["fx"] == pytest.approx(-0.065, abs=1e-12)
    assert shared["factor_components"]["residual"] == pytest.approx(0.0195, abs=1e-12)
    assert shared["shock"] == pytest.approx(-0.3455, abs=1e-12)

    hedged = _run({**fund, "fx_exposure_share": 0.65, "hedge_ratio": 0.5}, shocks).instrument_contributions[0]
    assert hedged["factor_components"]["fx"] == pytest.approx(-0.0325, abs=1e-12)
    assert hedged["shock"] == pytest.approx(-0.32275, abs=1e-12)

    unknown = _run(fund, shocks)
    assert unknown.instrument_contributions[0]["shock"] == pytest.approx(-0.30, abs=1e-12)
    assert unknown.coverage["fx_exposure_unverified"] == ["F"]
    assert "fx_exposure_unverified:F" in unknown.limitations

    known = _run({**fund, "fx_exposure_share": 0.0}, shocks)
    assert "fx_exposure_unverified" not in known.coverage


def test_l08_3_share_outside_unit_interval_is_rejected() -> None:
    fund = {"instrument_id": "F", "weight": 1.0, "asset_class": "etf", "fx_exposure_share": 1.5}
    with pytest.raises(ValueError, match="fx_exposure_share"):
        _run(fund, {"equity": -0.30, "fx": -0.10})


def test_l08_4_local_and_currency_shocks_compound() -> None:
    stock = {"instrument_id": "S", "weight": 1.0, "asset_class": "equity", "currency": "USD"}
    row = _run(stock, {"equity": -0.30, "fx": -0.10}).instrument_contributions[0]
    assert row["shock"] == pytest.approx(-0.37, abs=1e-12)
    assert row["factor_components"]["residual"] == pytest.approx(0.03, abs=1e-12)
