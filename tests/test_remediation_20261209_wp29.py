"""Remediation WP29 (2026-12-09): T-L12 Lab pages (AUD-040, X-16)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from etf_cockpit.app.pages import _lab_style, backtests, paper_bots, training_centre
from etf_cockpit.portfolio.paper_trading import ShadowCostPolicy
from tests.test_remediation_20261209_wp24 import _cash, _check, _flat_130, _flow, _shadow


def _scope_seen_during_a_build(monkeypatch) -> str:
    """The page name that `_lab_style` holds while `training_centre_page` runs."""
    seen: list[str] = []

    def list_workflows(_self, limit=100):
        seen.append(str(_lab_style._SCOPE["page"]))
        return ()

    monkeypatch.setattr(training_centre, "load_training_evidence", lambda _root: {})
    monkeypatch.setattr(training_centre, "load_optimisation_evidence", lambda _root: {"trials": (), "summaries": ()})
    monkeypatch.setattr(training_centre.DurableJobScheduler, "list_workflows", list_workflows)
    training_centre.training_centre_page(SimpleNamespace(go=lambda _route: None), SimpleNamespace(snapshot=None))
    return seen[0]


def test_l12_1_the_scope_is_on_the_page_builder_not_the_sort_key(monkeypatch) -> None:
    # T-L12 (AUD-040.a): the decorator wraps the page builder. Present: the scope is "lab" during the build.
    # The page builds no `panel` today (its panel helpers have no caller), so the scope is read directly.
    assert not hasattr(training_centre._step_key, "__wrapped__")
    assert hasattr(training_centre.training_centre_page, "__wrapped__")
    assert _scope_seen_during_a_build(monkeypatch) == "training_centre"
    assert _lab_style._SCOPE["page"] == "lab"


def test_l12_2_the_dead_legacy_builders_are_deleted() -> None:
    # T-L12 (X-16): no caller existed for either builder.
    assert not hasattr(training_centre, "_legacy_training_centre_page")
    assert not hasattr(backtests, "_legacy_backtests_page")


def test_l12_3_the_shadow_account_invests_its_cash_and_the_page_says_cash_flow_matched(monkeypatch, tmp_path: Path) -> None:
    # T-L12 (AUD-040.b): after T-K12 the claim of the Bots page is true.
    policy = ShadowCostPolicy(lot_size=Decimal("1"))
    frame = _flat_130().assign(open=300.0, close=300.0, adjusted_close=300.0)
    check = _check(frame)
    shadow = _shadow(tmp_path, policy)
    _flow(shadow, frame, check, policy, "f1", "2025-03-03", 1000)
    _flow(shadow, frame, check, policy, "f2", "2025-03-07", 1000)
    assert _cash(shadow) < Decimal("300")
    monkeypatch.setattr(paper_bots, "load_paper_bots_view", lambda: {})
    page = paper_bots.paper_bots_page(None, SimpleNamespace())
    assert "cash-flow-matched" in page.chrome.subtitle
