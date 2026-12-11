"""Remediation WP29 (2026-12-09): T-L12 Lab pages (AUD-040, X-16)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import flet as ft

from etf_cockpit.app.pages import backtests, paper_bots, training_centre
from etf_cockpit.portfolio.paper_trading import ShadowCostPolicy
from tests.test_remediation_20261209_wp24 import _cash, _check, _flat_130, _flow, _shadow


def _walk(control: object):
    yield control
    content = getattr(control, "content", None)
    if content is not None:
        yield from _walk(content)
    for child in getattr(control, "controls", ()) or ():
        yield from _walk(child)


def _build(monkeypatch):
    monkeypatch.setattr(training_centre, "load_training_evidence", lambda _root: {})
    monkeypatch.setattr(training_centre, "load_optimisation_evidence", lambda _root: {"trials": (), "summaries": ()})
    monkeypatch.setattr(training_centre.DurableJobScheduler, "list_workflows", lambda _self, limit=100: ())
    return training_centre.training_centre_page(SimpleNamespace(go=lambda _route: None), SimpleNamespace(snapshot=None))


def _panel_keys(page) -> list[str]:
    return [k for k in (getattr(c, "key", None) for c in _walk(page.body)) if isinstance(k, str) and k.startswith("lab.panel.")]


def test_l12_1_the_scope_is_on_the_page_builder_not_the_sort_key(monkeypatch) -> None:
    # T-L12 (AUD-040.a): the decorator wraps the page builder.
    assert not hasattr(training_centre._step_key, "__wrapped__")
    assert hasattr(training_centre.training_centre_page, "__wrapped__")
    first, second = _panel_keys(_build(monkeypatch)), _panel_keys(_build(monkeypatch))
    assert first and first == second
    assert all(key.startswith("lab.panel.training_centre.") for key in first)


def test_l12_2_the_dead_legacy_builders_are_deleted() -> None:
    # T-L12 (X-16): no caller existed for either builder.
    assert not hasattr(training_centre, "_legacy_training_centre_page")
    assert not hasattr(backtests, "_legacy_backtests_page")


def test_l12_3_the_shadow_account_invests_its_cash_and_the_page_says_cash_flow_matched(monkeypatch, tmp_path: Path) -> None:
    # T-L12 (AUD-040.b): after T-K12 the claim of the Bots page is true.
    policy = ShadowCostPolicy(lot_size=Decimal("1"))
    sessions = _flat_130().date
    import pandas as pd
    frame = pd.DataFrame({**_flat_130().to_dict("list"), "open": [300.0] * len(sessions), "close": [300.0] * len(sessions), "adjusted_close": [300.0] * len(sessions)})
    check = _check(frame)
    shadow = _shadow(tmp_path, policy)
    _flow(shadow, frame, check, policy, "f1", "2025-03-03", 1000)
    _flow(shadow, frame, check, policy, "f2", "2025-03-07", 1000)
    assert _cash(shadow) < Decimal("300")
    monkeypatch.setattr(paper_bots, "load_paper_bots_view", lambda: {})
    page = paper_bots.paper_bots_page(None, SimpleNamespace())
    assert "cash-flow-matched" in page.chrome.subtitle
