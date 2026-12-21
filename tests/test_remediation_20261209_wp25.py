from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.validation.tuning_panel import load_tuning_panel


def _rows(eligible=(True, True), gate=(True, True)):
    day = date(2026, 1, 5)
    comp = pd.DataFrame([{"decision_session": day, "instrument_id": name, "component_key": "momentum",
                          "raw_score": 0.1 * position, "eligible": eligible[position]} for position, name in enumerate(("A", "B"))])
    out = pd.DataFrame([{"decision_session": day, "instrument_id": name, "gate": gate[position], "net_forward_return": 0.01,
                         "benchmark_net_return": 0.004, "adv": 1e6} for position, name in enumerate(("A", "B"))])
    daily = pd.DataFrame([{"date": day, "instrument_id": name, "daily_return": 0.001} for name in ("A", "B")])
    return comp, out, daily


@pytest.mark.parametrize("bad", ["false", "0", None])
@pytest.mark.parametrize("column", ["eligible", "gate"])
def test_L04_11_non_boolean_eligible_and_gate_raise(column, bad) -> None:
    comp, out, daily = _rows()
    target = comp if column == "eligible" else out
    target[column] = pd.Series([bad, bad], dtype=object)
    with pytest.raises(ValueError, match=f"{column} must be a boolean column"):
        load_tuning_panel(comp, out, daily)


def test_L04_11_boolean_columns_give_the_present_panel() -> None:
    comp, out, daily = _rows(eligible=(True, False), gate=(False, True))
    panel = load_tuning_panel(comp, out, daily)
    assert panel.eligible[0, :, 0].tolist() == [True, False]
    assert panel.gate[0].tolist() == [False, True]
    assert panel.eligible.dtype == np.bool_ and panel.gate.dtype == np.bool_
