from __future__ import annotations

import contextlib
import copy
from dataclasses import replace
from datetime import date
import json
import os
import pickle
import time
from types import SimpleNamespace

import conftest
import numpy as np
import pandas as pd
import pytest

from etf_cockpit.app import router
from etf_cockpit.app.router import PAGES, _page_route, navigate_to
from etf_cockpit.app.pages.instrument_detail import _render_crowding_attribution_panel, _render_evidence_section, instrument_detail_page
from etf_cockpit.application.instrument_detail_view import _attribution_panel, _backtest_panel, _derived_evidence_panel, _etf_disclosure_panel, _feature_driver_panel, _friction_panel, _fundamentals_panel, _instrument_rows, _news_item_record, _parsed_panel, _price_panel, _risk_panel, _run_changes_panel, _safe_bool, _score_panel, build_instrument_detail
from etf_cockpit.backtest.engine import BacktestReport
from etf_cockpit.app.components.simple_scores import simple_score_grouped_sections
from etf_cockpit.core.config import ETFConfig
from etf_cockpit.application.snapshot_builder import build_snapshot
from etf_cockpit.signals.simple_scores import SimpleInstrumentScore, SimpleScoreComponent


REQUIRED_SECTIONS = {
    "valuation",
    "identity",
    "price",
    "scores",
    "risk",
    "attribution",
    "fundamentals",
    "etf_disclosures",
    "news",
    "forecasts",
    "backtests",
    "paper_trades",
    "model_cards",
    "factor_risk",
    "journal",
    "run_changes",
}


_SNAPSHOT_TEMPLATE = None


@pytest.fixture(scope="module", autouse=True)
def _snapshot_template(synthetic_sample_opt_in_module):
    global _SNAPSHOT_TEMPLATE
    _SNAPSHOT_TEMPLATE = build_snapshot()
    yield
    _SNAPSHOT_TEMPLATE = None


def _share_template_backtest(snapshot) -> None:
    """The xdist workers of one run share the template backtest (1-2 min cold): the first one computes it, the others
    load its pickle instead of computing it again."""

    run_uid = os.environ.get("PYTEST_XDIST_TESTRUNUID")
    if not run_uid or object.__getattribute__(snapshot, "backtest") is not None:
        return
    shared = conftest._SYSTEM_TEMP / "etf_ai_cockpit_task19_backtest"
    shared.mkdir(exist_ok=True)
    result, claim = shared / f"{run_uid}.pickle", shared / f"{run_uid}.claim"
    try:
        descriptor = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        # Wait while the builder lives, at most 15 min; if it died, failed (pid 0) or is too slow, this worker computes
        # its own report.
        deadline = time.monotonic() + 900
        while not result.exists() and time.monotonic() < deadline:
            try:
                builder = int(claim.read_text(encoding="ascii") or os.getpid())
            except (OSError, ValueError):
                builder = os.getpid()
            if not conftest._pid_alive(builder):
                break
            time.sleep(1)
        if result.exists():
            snapshot.backtest = pickle.loads(result.read_bytes())
        return
    os.write(descriptor, str(os.getpid()).encode("ascii"))
    os.close(descriptor)
    for stale in shared.iterdir():  # left by runs of earlier days
        with contextlib.suppress(OSError):
            if time.time() - stale.stat().st_mtime > 86400:
                stale.unlink()
    partial = result.with_suffix(".partial")
    try:
        partial.write_bytes(pickle.dumps(snapshot.ensure_backtest()))
        os.replace(partial, result)
    except BaseException:
        claim.write_text("0", encoding="ascii")
        raise


def _snapshot_copy():
    assert _SNAPSHOT_TEMPLATE is not None
    snapshot = _SNAPSHOT_TEMPLATE
    _share_template_backtest(snapshot)
    return replace(
        snapshot,
        config=copy.deepcopy(snapshot.config),
        prices=snapshot.prices.copy(deep=True),
        holdings=snapshot.holdings.copy(deep=True),
        features=snapshot.features.copy(deep=True),
        latest_features=snapshot.latest_features.copy(deep=True),
        data_report=replace(
            snapshot.data_report,
            issues=copy.deepcopy(snapshot.data_report.issues),
            dataset_metadata=copy.deepcopy(snapshot.data_report.dataset_metadata),
        ),
        signals=[
            replace(
                signal,
                blocked_by=copy.deepcopy(signal.blocked_by),
                warnings=copy.deepcopy(signal.warnings),
                supporting_metrics=copy.deepcopy(signal.supporting_metrics),
                model_versions_used=copy.deepcopy(signal.model_versions_used),
                authority_decision=copy.deepcopy(signal.authority_decision),
                canonical_score=copy.deepcopy(signal.canonical_score),
            )
            for signal in snapshot.signals
        ],
        forecasts=snapshot.forecasts.copy(deep=True),
        model_status=copy.deepcopy(snapshot.model_status),
        model_inventory=copy.deepcopy(snapshot.model_inventory),
        candidate_price_binding=copy.deepcopy(snapshot.candidate_price_binding),
        etf_economics_records=copy.deepcopy(snapshot.etf_economics_records),
        etf_fund_total_return=copy.deepcopy(snapshot.etf_fund_total_return),
        etf_benchmark_total_return=copy.deepcopy(snapshot.etf_benchmark_total_return),
        etf_closure_policy=copy.deepcopy(snapshot.etf_closure_policy),
        benchmark_reference_registry=copy.copy(snapshot.benchmark_reference_registry),
        benchmark_reference_instrument=copy.deepcopy(snapshot.benchmark_reference_instrument),
        benchmark_reference_portfolio_ids=copy.deepcopy(snapshot.benchmark_reference_portfolio_ids),
        vwce_anchor_evidence=copy.copy(snapshot.vwce_anchor_evidence),
        vwce_conversion_evidence=copy.deepcopy(snapshot.vwce_conversion_evidence),
        backtest=replace(
            snapshot.backtest,
            results=snapshot.backtest.results.copy(deep=True),
            equity_curves=snapshot.backtest.equity_curves.copy(deep=True),
            trade_log=snapshot.backtest.trade_log.copy(deep=True),
            signal_log=snapshot.backtest.signal_log.copy(deep=True),
            quality_notes=(
                None
                if snapshot.backtest.quality_notes is None
                else copy.deepcopy(snapshot.backtest.quality_notes)
            ),
            metadata=copy.deepcopy(snapshot.backtest.metadata),
            quality_momentum_evidence=snapshot.backtest.quality_momentum_evidence.copy(deep=True),
        ),
    )


@pytest.fixture
def valuation_scenario_evidence(tmp_path, monkeypatch):
    from etf_cockpit.application import instrument_detail_view as selector

    values = {"free_cash_flow": 10.0, "shares_outstanding": 10.0, "net_debt": 5.0,
              "market_cap": 150.0, "equity": 80.0, "net_income": 12.0}
    rows = [{"instrument_id": "ACME", "canonical_metric": metric, "value": value,
             "available_at": "2026-01-01T08:00:00Z", "end": "2025-12-31", "source_id": "known-filing"}
            for metric, value in values.items()]
    # Future date-only rows must not affect precision or financial values.
    rows.append(rows[0] | {"available_at": "2027-01-01", "value": 900.0, "source_id": "future"})
    path = tmp_path / "scenario-statements.parquet"
    pd.DataFrame(rows).to_parquet(path)
    monkeypatch.setattr(selector, "STATEMENT_FACTS_PATH", path)
    assumptions = {"forecast_years": 5, "discount_rate": 0.1, "terminal_growth": 0.02,
                   "scenarios": {"bear": {"growth": -0.1}, "base": {"growth": 0.03}, "bull": {"growth": 0.1}}}
    return path, assumptions


def test_valuation_scenario_results_and_context(valuation_scenario_evidence):
    from etf_cockpit.application.instrument_detail_view import _valuation_panel

    _, assumptions = valuation_scenario_evidence
    panel = _valuation_panel("ACME", "stock", "2026-07-01", assumptions)
    scenarios = panel["intrinsic_value"]["scenarios"]
    assert scenarios["bear"]["per_share"] < scenarios["base"]["per_share"] < scenarios["bull"]["per_share"]
    assert panel["reverse_dcf"]["status"] == panel["residual_income"]["status"] == "available"
    assert len(panel["model_disagreement"]["range"]) == 2
    assert panel["source_lineage"]["source_ids"] == ["known-filing"]
    assert panel["source_lineage"]["knowledge_precision"] == ["timestamp"]
    assert "assumptions" not in panel["source_lineage"]
    assert panel["assumption_context"] == {"kind": "local_user_scenario_assumption", "instrument_id": "ACME",
        "decision_time": "2026-07-01T23:59:59+00:00", "session_preview_only": True,
        "score_authority": False, "execution_allowed": False, "assumptions": assumptions}
    assert panel["execution_allowed"] is False
    assert panel["comparability_mode"] == "diagnostic_only"
    assert panel["valuation_status"] in {"current", "provisional"} and "expires_at" in panel and "refresh_reason" in panel
    assert panel["operator_weights"]["status"] == "not_supplied" and panel["cost_of_capital"]["basis"] == "scenario"
    assert _valuation_panel("ACME", "etf", "2026-07-01", assumptions)["status"] == "not_applicable"


@pytest.mark.parametrize("patch", [
    {"forecast_years": True}, {"forecast_years": 1.0}, {"forecast_years": 0}, {"forecast_years": 51},
    {"discount_rate": 0}, {"discount_rate": 1.01}, {"discount_rate": float("inf")},
    {"terminal_growth": -1.01}, {"terminal_growth": 0.1}, {"terminal_growth": float("nan")},
    {"market_cap": 1}, {"cost_of_equity": 0.1}, {"scenarios": {}},
    {"scenarios": {"bear": {"growth": -0.1}, "base": {"growth": -0.1}, "bull": {"growth": 0.1}}},
    {"scenarios": {"bear": {"growth": -0.51}, "base": {"growth": 0}, "bull": {"growth": 0.1}}},
    {"scenarios": {"bear": {"growth": -0.1}, "base": {"growth": 0}, "bull": {"growth": 1.01}}},
    {"scenarios": {"bear": {"growth": False}, "base": {"growth": 0}, "bull": {"growth": 0.1}}},
    {"scenarios": {"bear": {"growth": -0.1, "margin": 0.1}, "base": {"growth": 0}, "bull": {"growth": 0.1}}},
])
def test_valuation_scenario_rejects_malformed(valuation_scenario_evidence, patch):
    from etf_cockpit.application.ui_facade import load_valuation_evidence

    path, assumptions = valuation_scenario_evidence
    result = load_valuation_evidence(path, instrument_id="ACME", decision_time="2026-07-01", assumptions=assumptions | patch)
    assert result["status"] == "unavailable"
    assert "relative_metrics" not in result
    assert result["execution_allowed"] is False


@pytest.mark.parametrize("years", [1, 50])
def test_valuation_scenario_accepts_boundaries(valuation_scenario_evidence, years):
    from etf_cockpit.application.ui_facade import load_valuation_evidence

    path, assumptions = valuation_scenario_evidence
    # -100 % terminal growth is rejected by the DCF, so the preview boundary is just above it (#940 B06-C2-N002; flagged for Opus).
    assumptions.update(forecast_years=years, discount_rate=1, terminal_growth=-0.99,
                       scenarios={"bear": {"growth": -0.5}, "base": {"growth": 0}, "bull": {"growth": 1}})
    result = load_valuation_evidence(path, instrument_id="ACME", decision_time="2026-07-01", assumptions=assumptions)
    assert result["status"] == "available"


@pytest.mark.parametrize("shares", [None, 0.0, -10.0])
def test_valuation_scenario_missing_nonpositive_shares(valuation_scenario_evidence, monkeypatch, shares):
    from etf_cockpit.application.ui_facade import load_valuation_evidence

    path, assumptions = valuation_scenario_evidence
    frame = pd.read_parquet(path)
    if shares is None:
        frame = frame.loc[frame.canonical_metric != "shares_outstanding"]
    else:
        frame.loc[frame.canonical_metric == "shares_outstanding", "value"] = shares
    frame.to_parquet(path)
    if shares is not None:
        def unexpected_producer(*args, **kwargs):
            pytest.fail("Nonpositive sourced shares must be rejected before valuation")
        monkeypatch.setattr("etf_cockpit.application.valuation_views.valuation_analysis", unexpected_producer)
    result = load_valuation_evidence(path, instrument_id="ACME", decision_time="2026-07-01", assumptions=assumptions)
    assert (result["intrinsic_value"]["status"] if shares is None else result["status"]) == "unavailable"
    if shares is not None:
        assert "Nonpositive sourced share count" in result["message"]
    assert result["execution_allowed"] is False


@pytest.mark.parametrize("scope", ["future", "foreign"])
def test_valuation_scenario_nonpositive_shares_respect_scope(valuation_scenario_evidence, scope):
    from etf_cockpit.application.ui_facade import load_valuation_evidence

    path, assumptions = valuation_scenario_evidence
    frame = pd.read_parquet(path)
    invalid = frame.loc[frame.canonical_metric == "shares_outstanding"].iloc[0].to_dict()
    invalid.update(value=-10.0, source_id="excluded-negative-shares")
    invalid.update({"available_at": "2027-01-01"} if scope == "future" else {"instrument_id": "OTHER"})
    pd.concat([frame, pd.DataFrame([invalid])], ignore_index=True).to_parquet(path)
    result = load_valuation_evidence(path, instrument_id="ACME", decision_time="2026-07-01", assumptions=assumptions)
    assert result["status"] == result["intrinsic_value"]["status"] == "available"
    assert all(row["per_share"] > 0 for row in result["intrinsic_value"]["scenarios"].values())
    assert result["source_lineage"]["source_ids"] == ["known-filing"]
    assert result["execution_allowed"] is False


@pytest.mark.parametrize("failure", ["nested", "arithmetic"])
def test_valuation_scenario_producer_fail_closed(valuation_scenario_evidence, monkeypatch, failure):
    from etf_cockpit.application import ui_facade, valuation_views

    path, assumptions = valuation_scenario_evidence
    def producer(*args, **kwargs):
        if failure == "arithmetic":
            raise ZeroDivisionError
        return {"intrinsic_value": {"scenarios": {"bull": {"per_share": float("inf")}}}}
    monkeypatch.setattr(valuation_views, "valuation_analysis", producer)
    assert ui_facade.load_valuation_evidence(path, instrument_id="ACME", decision_time="2026-07-01", assumptions=assumptions)["status"] == "unavailable"


def test_valuation_scenario_controls_are_local_and_invalidate(valuation_scenario_evidence, monkeypatch):
    from etf_cockpit.app.pages.instrument_detail import _render_valuation_scenarios
    from etf_cockpit.application.instrument_detail_view import InstrumentDetailViewModel, _valuation_panel

    _, assumptions = valuation_scenario_evidence
    initial = _valuation_panel("ACME", "stock", "2026-07-01")
    model = InstrumentDetailViewModel("ACME", "Acme", "available", {"asset_type": "stock"}, {"valuation": initial})
    page = SimpleNamespace(update=lambda: None)
    view = _render_valuation_scenarios(page, model, "2026-07-01")
    def controls(root):
        return {getattr(item, "key", None): item for item in _walk(root)}
    keyed = controls(view)
    fields = {name: keyed[f"instrument-detail.valuation-input.{name}"] for name in ("forecast_years", "discount_rate", "terminal_growth", "bear", "base", "bull")}
    assert all(field.value == "" for field in fields.values())
    for name, value in {"forecast_years": "5", "discount_rate": "10", "terminal_growth": "2", "bear": "-10", "base": "3", "bull": "10"}.items():
        fields[name].value = value
    preview = keyed["instrument-detail.preview-valuation"]
    preview.on_click(None)
    assert "local_user_scenario_assumption" in str(_text_values(view))
    fields["base"].value = "4"
    fields["base"].on_change(None)
    assert "Inputs changed" in str(_text_values(view))
    assert "local_user_scenario_assumption" not in str(_text_values(view))
    preview.on_click(None)
    fields["forecast_years"].value = ""
    preview.on_click(None)
    assert "Invalid explicit scenario" in str(_text_values(view))
    assert "local_user_scenario_assumption" not in str(_text_values(view))
    keyed["instrument-detail.clear-valuation"].on_click(None)
    assert all(field.value == "" for field in fields.values())
    assert model.sections["valuation"] == initial
    fresh = controls(_render_valuation_scenarios(page, model, "2026-07-01"))
    assert all(fresh[f"instrument-detail.valuation-input.{name}"].value == "" for name in fields)
    etf = replace(model, identity={"asset_type": "etf"})
    assert "instrument-detail.preview-valuation" not in controls(_render_valuation_scenarios(page, etf, "2026-07-01"))


def test_valuation_uses_only_selected_point_in_time_statements(tmp_path, monkeypatch) -> None:
    from etf_cockpit.application import instrument_detail_view as selector

    rows = []
    for instrument, available, source, market_cap in (
        ("ACME", "2026-01-01", "known-filing", 100.0),
        ("ACME", "2026-08-01", "future-filing", 900.0),
        ("OTHER", "2026-01-01", "foreign-filing", 700.0),
    ):
        for metric, value in (("market_cap", market_cap), ("net_income", 10.0)):
            rows.append({"instrument_id": instrument, "canonical_metric": metric, "value": value,
                         "available_at": available, "filed": available, "end": "2025-12-31",
                         "period_type": "annual", "source_id": source, "private_notes": "PRIVATE-SENTINEL"})
    path = tmp_path / "statements.parquet"
    pd.DataFrame(rows).to_parquet(path)
    monkeypatch.setattr(selector, "STATEMENT_FACTS_PATH", path)
    panel = selector._valuation_panel("ACME", "stock", "2026-07-01")
    assert panel["relative_metrics"]["price_to_earnings"]["value"] == 10.0
    assert panel["source_lineage"]["source_ids"] == ["known-filing"]
    assert panel["source_lineage"]["statement_view"] == "as_known_at"
    assert panel["intrinsic_value"]["status"] == "unavailable"
    assert panel["reverse_dcf"]["status"] == "unavailable"
    assert panel["execution_allowed"] is False
    assert "PRIVATE-SENTINEL" not in str(panel)
    assert selector._valuation_panel("ACME", "stock", "2025-01-01")["status"] == "unavailable"


@pytest.mark.parametrize("cutoff", [None, "invalid", ["2026-01-01"]])
def test_valuation_missing_decision_time_does_not_load(monkeypatch, cutoff) -> None:
    from etf_cockpit.application import instrument_detail_view as selector

    def unexpected(*args, **kwargs):
        pytest.fail("Missing decision time must not load statement evidence")
    monkeypatch.setattr(selector, "load_valuation_evidence", unexpected)
    assert selector._valuation_panel("ACME", "stock", cutoff)["status"] == "unavailable"


@pytest.mark.parametrize("field,bad_value", [
    ("available_at", "0000-not-a-date"), ("available_at", None),
    ("available_at", "2026-07-01T08:00:00"),
    ("value", float("inf")), ("value", float("nan")), ("value", True),
    ("end", ["2025-12-31"]), ("end", "not-a-date"),
])
def test_valuation_invalid_selected_evidence_blocks_panel(tmp_path, monkeypatch, field, bad_value) -> None:
    from etf_cockpit.application import instrument_detail_view as selector

    valid = {"instrument_id": "ACME", "canonical_metric": "net_income", "value": 10.0,
             "available_at": "2026-01-01", "filed": "2026-01-01", "end": "2025-12-31", "source_id": "known"}
    bad = valid | {"canonical_metric": "market_cap", "value": 100.0, field: bad_value}
    frame = pd.DataFrame([valid, bad])
    path = tmp_path / "statements.parquet"
    path.touch()
    monkeypatch.setattr(selector, "STATEMENT_FACTS_PATH", path)
    monkeypatch.setattr("pandas.read_parquet", lambda *_args: frame)
    panel = selector._valuation_panel("ACME", "stock", "2026-07-01T12:00:00Z")
    assert panel["status"] == "unavailable"
    assert panel["execution_allowed"] is False
    assert "relative_metrics" not in panel
    assert "unavailable" in panel["message"]


def test_valuation_exact_same_day_cutoff_and_date_only_precision(tmp_path, monkeypatch) -> None:
    from etf_cockpit.application import instrument_detail_view as selector

    rows = []
    for availability, source, cap in (("2026-07-01T08:00:00Z", "morning", 100.0),
                                      ("2026-07-01T13:00:00Z", "afternoon", 200.0)):
        for metric, value in (("market_cap", cap), ("net_income", 10.0)):
            rows.append({"instrument_id": "ACME", "canonical_metric": metric, "value": value,
                         "available_at": availability, "filed": availability, "end": "2025-12-31", "source_id": source})
    path = tmp_path / "statements.parquet"
    pd.DataFrame(rows).to_parquet(path)
    monkeypatch.setattr(selector, "STATEMENT_FACTS_PATH", path)
    panel = selector._valuation_panel("ACME", "stock", "2026-07-01T12:00:00Z")
    assert panel["relative_metrics"]["price_to_earnings"]["value"] == 10.0
    assert panel["source_lineage"]["source_ids"] == ["morning"]
    assert panel["source_lineage"]["as_known_at"] == "2026-07-01T12:00:00+00:00"
    assert panel["source_lineage"]["knowledge_precision"] == ["timestamp"]
    later = selector._valuation_panel("ACME", "stock", "2026-07-01T14:00:00Z")
    assert later["relative_metrics"]["price_to_earnings"]["value"] == 20.0
    for row in rows:
        row["available_at"] = "2026-07-01"
    pd.DataFrame(rows).to_parquet(path)
    assert selector._valuation_panel("ACME", "stock", "2026-07-01T12:00:00Z")["status"] == "unavailable"
    dated = selector._valuation_panel("ACME", "stock", "2026-07-01")
    assert dated["status"] == "available"
    assert dated["source_lineage"]["knowledge_precision"] == ["date_only_utc_end_of_day"]


def test_valuation_corrupt_store_is_explicit(tmp_path, monkeypatch) -> None:
    from etf_cockpit.application import instrument_detail_view as selector

    path = tmp_path / "corrupt.parquet"
    path.write_bytes(b"invalid parquet")
    monkeypatch.setattr(selector, "STATEMENT_FACTS_PATH", path)
    panel = selector._valuation_panel("ACME", "stock", "2026-07-01")
    assert panel["status"] == "unavailable"
    assert "unreadable or malformed" in panel["message"]


@pytest.mark.parametrize("asset_type", ["stock", "etf"])
def test_valuation_visible_in_detail_for_stock_and_etf(tmp_path, monkeypatch, asset_type) -> None:
    from etf_cockpit.application import instrument_detail_view as selector

    monkeypatch.setattr(selector, "STATEMENT_FACTS_PATH", tmp_path / "missing.parquet")
    report = BacktestReport(
        results=pd.DataFrame({"strategy_name": ["signal_strategy"], "backtest_quality": ["low"], "calmar": [0.0]}),
        equity_curves=pd.DataFrame({"signal_strategy": [1.0]}),
        trade_log=pd.DataFrame(columns=["strategy_name", "etf_id", "date"]),
        signal_log=pd.DataFrame(columns=["strategy_name", "etf_id", "date"]),
        ai_added_value=False,
        quality_momentum_evidence=pd.DataFrame(columns=["etf_id", "date"]),
    )
    monkeypatch.setattr("etf_cockpit.application.backtest_service.run_backtest", lambda *_args, **_kwargs: report)
    snapshot = build_snapshot(force_sample=True)
    instrument = ETFConfig(id="valuation-example", name="Valuation Example", ticker="VAL", instrument_type=asset_type, role="watchlist")
    snapshot = replace(snapshot, config=snapshot.config.model_copy(update={
        "universe": snapshot.config.universe.model_copy(update={"etfs": [instrument]})
    }))
    panel = build_instrument_detail(snapshot, instrument.id).sections["valuation"]
    assert panel["status"] == ("not_applicable" if asset_type == "etf" else "unavailable")
    state = SimpleNamespace(snapshot=snapshot, selected_etf=instrument.id, last_export_path=None, last_message="Ready")
    rendered = "\n".join(_text_values(instrument_detail_page(SimpleNamespace(route=f"/instrument/{instrument.id}"), state)))
    assert "Stock valuation and scenarios" in rendered
    assert "execution_allowed=false" in rendered


@pytest.fixture(autouse=True)
def _isolated_detail_stores(tmp_path, monkeypatch):
    from etf_cockpit.app.pages import instrument_detail as detail_page
    from etf_cockpit.application import instrument_detail_view as selector
    from etf_cockpit.core import paths
    from etf_cockpit.data import bitemporal

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(selector, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(bitemporal, "ROOT", tmp_path)
    monkeypatch.setattr(detail_page, "ROOT", tmp_path)


@pytest.mark.parametrize("instrument_id", ["VWCE", "journal-stock"])
def test_normal_detail_route_reads_verified_scoped_journal(tmp_path, monkeypatch, instrument_id) -> None:
    from etf_cockpit.application import instrument_detail_view as selector
    from etf_cockpit.application.ui_facade import DecisionJournal, JournalEntry

    monkeypatch.setattr(selector, "DATA_DIR", tmp_path)
    store = DecisionJournal()
    for entry_id, instruments in (("selected-journal", ["VWCE", "journal-stock"]), ("foreign-journal", ["VWCE-extra"])):
        store.create(JournalEntry(
            journal_entry_id=entry_id, created_at="2026-07-13T12:00:00Z",
            thesis=entry_id + " thesis", decision="Hold", outcome="Pending",
            private_notes="PRIVATE-SENTINEL", portfolio_context={"secret": "CONTEXT-SENTINEL"},
            instrument_ids=instruments,
        ), root=tmp_path)
    snapshot = _snapshot_copy()
    stock = ETFConfig(id="journal-stock", name="Journal Stock", ticker="JRN", instrument_type="stock", role="watchlist")
    snapshot = replace(snapshot, config=snapshot.config.model_copy(update={
        "universe": snapshot.config.universe.model_copy(update={"etfs": [*snapshot.config.universe.etfs, stock]})
    }))
    state = SimpleNamespace(snapshot=snapshot, selected_etf="other", last_export_path=None, last_message="Ready")
    rendered = "\n".join(_text_values(instrument_detail_page(SimpleNamespace(route=f"/instrument/{instrument_id}"), state)))
    assert "selected-journal" in rendered
    assert "selected-journal thesis" not in rendered
    assert "foreign-journal" not in rendered
    assert "PRIVATE-SENTINEL" not in rendered
    assert "CONTEXT-SENTINEL" not in rendered
    assert selector._journal_panel(instrument_id)["execution_allowed"] is False


@pytest.mark.parametrize("state", ["empty", "corrupt", "locked"])
def test_local_detail_journal_failures_are_explicit(tmp_path, monkeypatch, state) -> None:
    from etf_cockpit.application import instrument_detail_view as selector

    monkeypatch.setattr(selector, "DATA_DIR", tmp_path)
    if state == "corrupt":
        (tmp_path / "decision_journal").mkdir()
        (tmp_path / "decision_journal" / "index.json").write_text("invalid", encoding="utf-8")
    elif state == "locked":
        def locked(self, *, root):
            raise PermissionError("PRIVATE-PATH")
        monkeypatch.setattr(selector.DecisionJournal, "list_entries", locked)
    panel = selector._journal_panel("VWCE")
    assert panel["status"] == "unavailable"
    assert panel["entries"] == []
    assert panel["execution_allowed"] is False
    assert "PRIVATE-PATH" not in str(panel)
    if state != "empty":
        assert "manual review required" in panel["message"]


def test_injected_journal_projection_excludes_private_fields() -> None:
    from etf_cockpit.application.instrument_detail_view import _journal_panel

    panel = _journal_panel("VWCE", pd.DataFrame([{
        "instrument_id": "VWCE", "journal_id": "public-id", "thesis": "Public thesis",
        "private_notes": "PRIVATE-SENTINEL", "portfolio_context": {"secret": "SECRET"},
    }]))
    assert panel["entries"] == [{"journal_id": "public-id"}]


def _candidate_score(instrument_id: str, *, asset_type: str, source_group: str) -> SimpleInstrumentScore:
    component = SimpleScoreComponent(
        "momentum",
        "Momentum",
        7.0,
        0.7,
        "OK",
        "",
        "",
        "Candidate score-row evidence.",
        as_of_date="2026-07-13",
        freshness_status="ok",
    )
    return SimpleInstrumentScore(
        instrument_key=f"candidate:{instrument_id}",
        display_id=instrument_id,
        source_group=source_group,
        asset_type=asset_type,
        name=f"Candidate {instrument_id}",
        yahoo_symbol=f"{instrument_id}.OL",
        latest_date="2026-07-13",
        latest_price=123.45,
        final_score_10=7.5,
        decision="Positive Evidence Candidate",
        one_line_reason="Candidate score-row reason.",
        components=[component],
        warnings=[],
        isin="needs_verification",
        analysis_tier="sparebanken" if source_group == "Sparebanken" else "secondary",
        data_policy="yfinance_only",
        evidence_score_10=7.5,
        evidence_quality_10=7.0,
        risk_friction_10=6.5,
        final_label="positive_evidence_candidate",
        final_action="add_candidate",
        cost_stress_scenario="base",
        gross_expected_edge_bps=25.0,
        estimated_total_cost_bps=8.0,
        net_expected_edge_bps=17.0,
        edge_to_cost_ratio=3.125,
    )


def test_instrument_detail_assembles_all_required_sections_and_derived_fields() -> None:
    snapshot = _snapshot_copy()
    model = build_instrument_detail(snapshot, "VWCE")

    assert REQUIRED_SECTIONS <= set(model.sections)
    assert model.identity["instrument_id"] == "VWCE"
    assert model.sections["price"]["latest_price"] is not None
    assert model.sections["price"]["latest_date"]
    assert model.sections["scores"]["execution_allowed"] is False
    assert "evidence_score" in model.sections["scores"]
    assert "blocked_gates" in model.sections["scores"]
    assert {"momentum", "trend", "relative_strength", "volatility", "drawdown", "liquidity", "cost"} <= set(model.sections["risk"])
    assert {"alpha", "beta", "correlation"} <= set(model.sections["attribution"])
    assert model.sections["model_cards"]["catalogue_only"] is True
    assert model.sections["model_cards"]["execution_allowed"] is False
    assert all(row["execution_allowed"] is False for row in model.sections["model_cards"]["cards"])
    assert model.sections["factor_risk"]["execution_allowed"] is False


def test_factor_risk_rejects_non_target_holdings_before_canonical_producer(monkeypatch) -> None:
    from etf_cockpit.application import instrument_detail_view as instrument_detail

    config = SimpleNamespace(
        universe=SimpleNamespace(etfs=[SimpleNamespace(id="VWCE", enabled=True), SimpleNamespace(id="EXTRA", enabled=True)]),
        targets=SimpleNamespace(positions={"VWCE": object()}),
    )
    snapshot = SimpleNamespace(
        config=config,
        prices=pd.DataFrame([{"date": "2026-07-13", "etf_id": "VWCE", "adjusted_close": 100.0}]),
        latest_features=pd.DataFrame([{"etf_id": "VWCE", "momentum_120d": 0.1}]),
        features=pd.DataFrame(),
        holdings=pd.DataFrame([
            {"etf_id": "VWCE", "current_weight": 1.0, "market_value_eur": 100.0},
            {"etf_id": "EXTRA", "current_weight": 0.0, "market_value_eur": 0.0},
        ]),
        data_report=SimpleNamespace(as_of_date=None),
    )
    monkeypatch.setattr(instrument_detail, "allocation_frame", lambda _config, _holdings: pd.DataFrame({"etf_id": ["VWCE"]}))
    monkeypatch.setattr("etf_cockpit.portfolio.factor_risk.build_factor_risk_report", lambda *_args: (_ for _ in ()).throw(AssertionError("incomplete allocation reached producer")))
    panel = instrument_detail._factor_risk_panel(snapshot, "VWCE")
    assert panel["status"] == "unavailable"
    assert panel["allocation_status"] == "incomplete"
    assert panel["non_target_held_ids"] == ["EXTRA"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("etf_id", " VWCE "),
        ("current_weight", float("nan")),
        ("current_weight", float("inf")),
        ("current_weight", -0.1),
        ("current_weight", True),
        ("market_value_eur", float("nan")),
        ("market_value_eur", -1.0),
    ],
)
def test_factor_risk_rejects_invalid_source_before_lossy_allocation(field, value, monkeypatch) -> None:
    from etf_cockpit.application import instrument_detail_view as instrument_detail

    row = {"etf_id": "VWCE", "current_weight": 1.0, "market_value_eur": 100.0}
    row[field] = value
    snapshot = SimpleNamespace(
        config=SimpleNamespace(),
        prices=pd.DataFrame([{"date": "2026-07-13", "etf_id": "VWCE", "adjusted_close": 100.0}]),
        latest_features=pd.DataFrame([{"etf_id": "VWCE", "momentum_120d": 0.1}]),
        holdings=pd.DataFrame([row]),
    )
    monkeypatch.setattr(instrument_detail, "allocation_frame", lambda *_args: (_ for _ in ()).throw(AssertionError("invalid source reached lossy allocation")))
    monkeypatch.setattr("etf_cockpit.portfolio.factor_risk.build_factor_risk_report", lambda *_args: (_ for _ in ()).throw(AssertionError("invalid source reached factor producer")))

    panel = instrument_detail._factor_risk_panel(snapshot, "VWCE")

    assert panel["status"] == "unavailable"
    assert panel["allocation_status"] == "invalid"
    assert panel["instrument_contributions"] == []
    assert panel["execution_allowed"] is False


def test_instrument_detail_uses_canonical_id_for_stock_and_sparebanken_rows() -> None:
    snapshot = _snapshot_copy()
    stock = ETFConfig(
        id="stock-1",
        name="A Display Name",
        ticker="STK.OL",
        role="watchlist",
        instrument_type="stock",
        source_group="Primary tier",
    )
    sparebanken = ETFConfig(
        id="spare-1",
        name="Sparebanken-like certificate",
        ticker="SPARE.OL",
        role="watchlist",
        instrument_type="equity_certificate",
        source_group="Sparebanken",
    )
    config = snapshot.config.model_copy(update={"universe": snapshot.config.universe.model_copy(update={"etfs": [*snapshot.config.universe.etfs, stock, sparebanken]})})
    prices = pd.concat(
        [
            snapshot.prices,
            pd.DataFrame([{"date": "2026-07-13", "etf_id": "stock-1", "adjusted_close": 10.0}, {"date": "2026-07-13", "etf_id": "spare-1", "adjusted_close": 20.0}]),
        ],
        ignore_index=True,
    )
    custom = replace(snapshot, config=config, prices=prices)

    stock_model = build_instrument_detail(custom, "stock-1")
    spare_model = build_instrument_detail(custom, "spare-1")
    assert stock_model.identity["instrument_id"] == "stock-1"
    assert stock_model.identity["asset_type"] == "stock"
    assert spare_model.identity["instrument_id"] == "spare-1"
    assert spare_model.identity["group"] == "Sparebanken"
    assert spare_model.identity["asset_type"] == "equity_certificate"


def test_instrument_detail_missing_or_corrupt_optional_stores_are_explicitly_unavailable(tmp_path, monkeypatch) -> None:
    import etf_cockpit.application.instrument_detail_view as selector

    snapshot = _snapshot_copy()
    for name in ("FEATURE_DRIVERS_PATH", "SCOREBOARD_PATH", "FUNDAMENTAL_CLEAN_PATH", "NEWS_CLEAN_PATH", "FUND_HOLDINGS_PATH"):
        path = tmp_path / f"{name}.parquet"
        path.write_bytes(b"not parquet")
        monkeypatch.setattr(selector, name, path)
    # The disclosure selector imports these readers directly.  Redirect them to
    # empty per-test frames so canonical generated registries cannot leak into an
    # unavailable-store test.
    monkeypatch.setattr(selector, "read_document_registry", lambda: pd.DataFrame())
    monkeypatch.setattr(selector, "read_priips_kid_records", lambda: pd.DataFrame())
    monkeypatch.setattr(selector, "read_index_methodology_records", lambda: pd.DataFrame())

    model = build_instrument_detail(snapshot, "VWCE")
    for key in ("fundamentals", "news", "etf_disclosures"):
        assert model.sections[key]["status"] == "unavailable"
    assert model.sections["scores"]["execution_allowed"] is False
    assert model.sections["paper_trades"]["status"] == "unavailable"
    assert model.sections["journal"]["status"] == "unavailable"


def test_instrument_detail_reads_holdings_csv_mirror_when_parquet_is_unavailable(tmp_path, monkeypatch) -> None:
    import etf_cockpit.application.instrument_detail_view as selector

    parquet_path = tmp_path / "data" / "clean" / "fund_holdings.parquet"
    parquet_path.parent.mkdir(parents=True)
    csv_path = parquet_path.with_suffix(".csv")
    pd.DataFrame(
        [{
            "instrument_id": "VWCE",
            "holding_symbol": "NVDA",
            "weight": 0.12,
            "as_of_date": "2026-05-31",
            "completeness": "partial",
            "freshness": "fresh",
            "confidence": 0.55,
            "source": "issuer",
            "authority": "issuer",
            "score_eligible": False,
        }]
    ).to_csv(csv_path, index=False)
    monkeypatch.setattr(selector, "FUND_HOLDINGS_PATH", parquet_path)
    original_load = selector.load_direct_holdings
    monkeypatch.setattr(selector, "load_direct_holdings", lambda: original_load(root=tmp_path))

    model = build_instrument_detail(_snapshot_copy(), "VWCE")

    assert model.sections["etf_disclosures"]["holdings"]["status"] == "available"
    assert model.sections["etf_disclosures"]["holdings"]["rows"][0]["holding_symbol"] == "NVDA"


def test_instrument_detail_route_and_legacy_etf_compatibility(monkeypatch) -> None:
    instrument_detail_route = getattr(router, "instrument_detail_route", None)
    assert callable(instrument_detail_route)
    assert instrument_detail_route("VWCE") == "/instrument/VWCE"
    assert _page_route("/instrument/VWCE") == "/instrument"
    assert PAGES["/etf"][0] == "Instrument Detail"
    assert PAGES["/etf"][1].resolve() is instrument_detail_page

    class Page:
        route = "/"

        def go(self, route: str) -> None:
            self.route = route

    page = Page()
    state = type("State", (), {"selected_etf": "VWCE", "snapshot": _snapshot_copy(), "last_message": "Ready"})()
    monkeypatch.setattr(router, "render_shell", lambda *_args: None)
    navigate_to(page, state, "/instrument/VWCE")
    assert page.route == "/instrument/VWCE"
    assert state.selected_etf == "VWCE"


@pytest.mark.parametrize(
    ("instrument_id", "asset_type", "source_group"),
    [
        ("candidate-etf", "ETF", "Secondary tier"),
        ("candidate-stock", "Stock", "Secondary tier"),
        ("candidate-spare", "Equity certificate", "Sparebanken"),
    ],
)
def test_candidate_score_context_builds_detail_for_non_configured_rows(instrument_id: str, asset_type: str, source_group: str) -> None:
    snapshot = _snapshot_copy()
    score = _candidate_score(instrument_id, asset_type=asset_type, source_group=source_group)

    model = build_instrument_detail(snapshot, instrument_id, candidate_score=score)

    assert model.status == "ready"
    assert model.identity["instrument_id"] == instrument_id
    assert model.identity["name"] == score.name
    assert model.identity["ticker"] == score.yahoo_symbol
    assert model.identity["group"] == source_group
    assert model.sections["price"]["status"] == "available"
    assert model.sections["price"]["latest_price"] == score.latest_price
    assert model.sections["scores"]["status"] == "available"
    assert model.sections["scores"]["evidence_score"] == score.evidence_score_10
    assert model.sections["scores"]["final_label"] == score.final_label
    assert model.sections["fundamentals"]["status"] == "unavailable"
    assert model.sections["news"]["status"] == "unavailable"
    assert model.sections["forecasts"]["status"] == "unavailable"
    assert model.sections["backtests"]["status"] == "unavailable"
    assert model.sections["scores"]["execution_allowed"] is False


def test_candidate_score_context_survives_score_row_navigation(monkeypatch) -> None:
    snapshot = _snapshot_copy()
    score = _candidate_score("candidate-nav", asset_type="Stock", source_group="Secondary tier")
    state = type("State", (), {"selected_etf": "VWCE", "snapshot": snapshot})()
    page = type("Page", (), {"route": "/"})()
    monkeypatch.setattr(router, "render_shell", lambda *_args: None)

    navigate_to(page, state, "/instrument/candidate-nav", candidate_score=score)

    assert page.route == "/instrument/candidate-nav"
    assert state.selected_etf == "candidate-nav"
    assert state.selected_instrument_score is score


def test_score_row_exposes_keyboard_operable_instrument_detail_action(monkeypatch) -> None:
    from etf_cockpit.signals.simple_scores import build_simple_instrument_scores

    snapshot = _snapshot_copy()
    state = type("State", (), {"selected_etf": "VWCE", "snapshot": snapshot})()
    page = type("Page", (), {"route": "/"})()
    monkeypatch.setattr(router, "render_shell", lambda *_args: None)
    scores = build_simple_instrument_scores(snapshot.config, [], pd.DataFrame(), pd.DataFrame())
    control = simple_score_grouped_sections([next(score for score in scores if score.display_id == "VWCE")], page=page, state=state)

    def walk(node):
        yield node
        for child in getattr(node, "controls", []) or []:
            yield from walk(child)
        content = getattr(node, "content", None)
        if content is not None:
            yield from walk(content)

    button = next(item for item in walk(control) if getattr(item, "key", "") == "dashboard.score-row-detail.VWCE")
    button.on_click(None)
    assert page.route == "/instrument/VWCE"
    assert state.selected_etf == "VWCE"
    assert state.selected_instrument_score.display_id == "VWCE"


def _text_values(control: object) -> list[str]:
    values: list[str] = []
    value = getattr(control, "value", None)
    if value is not None:
        values.append(str(value))
    for child in getattr(control, "controls", []) or []:
        values.extend(_text_values(child))
    content = getattr(control, "content", None)
    if content is not None:
        values.extend(_text_values(content))
    for row in getattr(control, "rows", []) or []:
        for cell in getattr(row, "cells", []) or []:
            values.extend(_text_values(getattr(cell, "content", None)))
    return values


def _walk(control: object):
    yield control
    for child in getattr(control, "controls", []) or []:
        yield from _walk(child)
    content = getattr(control, "content", None)
    if content is not None:
        yield from _walk(content)


def test_instrument_detail_renders_scoped_records_for_etf_panels() -> None:
    snapshot = _snapshot_copy()
    instrument_id = "VWCE"
    history = pd.DataFrame(
        [
            {"instrument_id": instrument_id, "run_id": "previous", "final_combined_score_10": 4.0, "final_action": "no_trade"},
            {"instrument_id": instrument_id, "run_id": "current", "final_combined_score_10": 7.0, "final_action": "buy"},
        ]
    )
    custom = replace(
        snapshot,
        forecasts=pd.DataFrame([{"etf_id": instrument_id, "forecast_id": "forecast-etf-1", "status": "ok"}]),
        backtest=BacktestReport(
            results=pd.DataFrame(),
            equity_curves=pd.DataFrame(),
            trade_log=pd.DataFrame([{"etf_id": instrument_id, "trade_id": "backtest-trade-etf-1", "return": 0.12}]),
            signal_log=pd.DataFrame([{"etf_id": instrument_id, "signal_id": "backtest-signal-etf-1", "action": "buy"}]),
            ai_added_value=False,
        ),
    )
    model = build_instrument_detail(
        custom,
        instrument_id,
        paper_trades=pd.DataFrame([{"instrument_id": instrument_id, "paper_trade_id": "paper-etf-1", "status": "open", "source_authority": "local_paper_ledger"}]),
        journal=pd.DataFrame([{"instrument_id": instrument_id, "journal_id": "journal-etf-1", "thesis": "ETF thesis"}]),
        score_history=history,
    )

    rendered = "\n".join(
        value
        for key in ("price", "forecasts", "backtests", "paper_trades", "journal", "run_changes")
        for value in _text_values(_render_evidence_section(key, model.sections[key]))
    )
    assert "forecast-etf-1" in rendered
    assert "backtest-signal-etf-1" in rendered
    assert "backtest-trade-etf-1" in rendered
    assert "paper-etf-1" in rendered
    assert "journal-etf-1" in rendered
    assert "current" in rendered


def test_instrument_detail_renders_scoped_records_for_stock() -> None:
    snapshot = _snapshot_copy()
    stock = ETFConfig(id="stock-render", name="Rendered Stock", ticker="STK.OL", instrument_type="stock", role="watchlist")
    config = snapshot.config.model_copy(update={"universe": snapshot.config.universe.model_copy(update={"etfs": [*snapshot.config.universe.etfs, stock]})})
    custom = replace(
        snapshot,
        config=config,
        prices=pd.concat([snapshot.prices, pd.DataFrame([{"etf_id": "stock-render", "date": "2026-07-13", "adjusted_close": 123.45}])], ignore_index=True),
        forecasts=pd.DataFrame([{"etf_id": "stock-render", "forecast_id": "forecast-stock-1", "status": "ok"}]),
    )
    model = build_instrument_detail(custom, "stock-render", paper_trades=pd.DataFrame([{"instrument_id": "stock-render", "paper_trade_id": "paper-stock-1", "source_authority": "local_paper_ledger"}]))
    rendered = "\n".join(_text_values(_render_evidence_section("Price history", model.sections["price"])))
    rendered += "\n".join(_text_values(_render_evidence_section("Forecast evidence", model.sections["forecasts"])))
    rendered += "\n".join(_text_values(_render_evidence_section("Paper-trade history", model.sections["paper_trades"])))
    assert "123.45" in rendered
    assert "forecast-stock-1" in rendered
    assert "paper-stock-1" in rendered


def test_etf_disclosures_reject_idless_registry_and_holdings() -> None:
    snapshot = _snapshot_copy()
    model = build_instrument_detail(
        snapshot,
        "VWCE",
        document_registry=pd.DataFrame({"document_type": ["factsheet"], "coverage_status": ["available"]}),
        holdings=pd.DataFrame({"holding_symbol": ["FOREIGN"], "weight": [1.0]}),
    )
    panel = model.sections["etf_disclosures"]
    assert panel["status"] in {"unavailable", "manual_review"}
    assert panel["manual_review"] is True
    assert panel["document_inventory"] == []
    assert panel["holdings"]["status"] in {"unavailable", "manual_review"}
    assert panel["holdings"]["rows"] == []


def test_etf_disclosures_do_not_use_foreign_ids() -> None:
    snapshot = _snapshot_copy()
    model = build_instrument_detail(
        snapshot,
        "VWCE",
        document_registry=pd.DataFrame({"etf_id": ["OTHER"], "document_type": ["factsheet"], "coverage_status": ["available"]}),
        holdings=pd.DataFrame({"etf_id": ["OTHER"], "holding_symbol": ["FOREIGN"], "weight": [1.0]}),
    )
    panel = model.sections["etf_disclosures"]
    assert all(row.get("coverage_status") != "available" for row in panel["document_inventory"])
    assert all(row.get("source") != "OTHER" for row in panel["document_inventory"])
    assert panel["holdings"]["status"] in {"unavailable", "manual_review"}
    assert panel["holdings"]["rows"] == []


def test_etf_disclosures_reject_contradictory_supported_ids() -> None:
    panel = _etf_disclosure_panel(
        "VWCE",
        document_registry=pd.DataFrame(
            {
                "instrument_id": ["VWCE"],
                "etf_id": ["OTHER"],
                "document_type": ["factsheet"],
                "coverage_status": ["available"],
            }
        ),
        holdings=pd.DataFrame(
            {
                "instrument_id": ["VWCE"],
                "etf_id": ["OTHER"],
                "as_of": ["2026-07-10"],
            }
        ),
    )

    assert panel["status"] == "manual_review"
    assert panel["manual_review"] is True
    assert panel["document_inventory"] == []
    assert panel["holdings"]["status"] == "manual_review"
    assert panel["holdings"]["rows"] == []


def test_etf_disclosures_nullable_holdings_metadata_fail_closed() -> None:
    panel = _etf_disclosure_panel(
        "VWCE",
        document_registry=pd.DataFrame(),
        holdings=pd.DataFrame(
            {
                "instrument_id": ["VWCE"],
                "as_of": [pd.NA],
                "as_of_date": [pd.NA],
                "completeness": [pd.NA],
                "freshness": [pd.NA],
                "confidence": [pd.NA],
                "source": [pd.NA],
                "authority": [pd.NA],
                "score_eligible": [pd.NA],
            }
        ),
    )

    assert panel["holdings"]["status"] == "manual_review"
    assert panel["holdings"]["manual_review"] is True
    assert panel["holdings"]["as_of"] == "unavailable"
    assert panel["holdings"]["rows"] == []


def test_instrument_rows_reject_foreign_and_contradictory_supported_ids_with_nullable_values() -> None:
    frame = pd.DataFrame(
        {
            "row_id": ["single-instrument", "single-etf", "both-target", "contradictory", "foreign-only", "idless"],
            "instrument_id": ["VWCE", pd.NA, "VWCE", "VWCE", "OTHER", pd.NA],
            "etf_id": [pd.NA, "VWCE", "VWCE", "OTHER", pd.NA, pd.NA],
            "display_id": [pd.NA, pd.NA, pd.NA, pd.NA, pd.NA, pd.NA],
        }
    )

    rows = _instrument_rows(frame, "VWCE", columns=("instrument_id", "etf_id", "display_id"))

    assert rows["row_id"].tolist() == ["single-instrument", "single-etf", "both-target"]


@pytest.mark.parametrize(
    ("kind", "fields"),
    [
        ("kid", ("product", "isin")),
        ("methodology", ("provider", "version")),
    ],
)
def test_parsed_panel_nullable_flags_fail_closed_for_kid_and_methodology(kind: str, fields: tuple[str, ...]) -> None:
    frame = pd.DataFrame(
        {
            "instrument_id": ["VWCE"],
            "success": [pd.NA],
            "manual_review": [pd.NA],
            "score_eligible": [pd.NA],
            "imported_at": ["2026-07-10"],
        }
    )

    panel = _parsed_panel(frame, "VWCE", kind, fields)

    assert panel["status"] == "manual_review"
    assert panel["manual_review"] is True
    assert panel["score_eligible"] is False


def test_parsed_panel_rejects_contradictory_supported_ids() -> None:
    frame = pd.DataFrame(
        {
            "instrument_id": ["VWCE"],
            "etf_id": ["OTHER"],
            "success": [True],
            "manual_review": [False],
            "score_eligible": [True],
            "imported_at": ["2026-07-10"],
        }
    )

    panel = _parsed_panel(frame, "VWCE", "kid", ("product",))

    assert panel["status"] == "unavailable"
    assert panel["manual_review"] is True
    assert panel["score_eligible"] is False


def test_derived_panels_reject_contradictory_supported_ids(monkeypatch, tmp_path) -> None:
    import etf_cockpit.application.instrument_detail_view as selector

    feature_path = tmp_path / "feature_drivers.parquet"
    scoreboard_path = tmp_path / "scoreboard.parquet"
    correlation_path = tmp_path / "correlation_clusters.parquet"
    attribution_path = tmp_path / "benchmark_attribution.parquet"
    pd.DataFrame(
        [{"instrument_id": "VWCE", "etf_id": "OTHER", "component": "foreign", "normalised_score": 9.0}]
    ).to_parquet(feature_path)
    pd.DataFrame(
        [{"display_id": "VWCE", "instrument_id": "VWCE", "etf_id": "OTHER", "gross_expected_edge_bps": 12.0}]
    ).to_parquet(scoreboard_path)
    pd.DataFrame([{"instrument_id": "VWCE", "etf_id": "OTHER", "status": "available"}]).to_parquet(correlation_path)
    pd.DataFrame([{"instrument_id": "VWCE", "etf_id": "OTHER", "status": "available"}]).to_parquet(attribution_path)
    monkeypatch.setattr(selector, "FEATURE_DRIVERS_PATH", feature_path)
    monkeypatch.setattr(selector, "SCOREBOARD_PATH", scoreboard_path)
    monkeypatch.setattr(selector, "CORRELATION_CLUSTERS_PATH", correlation_path)
    monkeypatch.setattr(selector, "BENCHMARK_ATTRIBUTION_PATH", attribution_path)

    assert _feature_driver_panel("VWCE")["status"] == "unavailable"
    assert _friction_panel("VWCE")["status"] == "unavailable"
    derived = _derived_evidence_panel("VWCE")
    assert derived["crowding"]["status"] == "unavailable"
    assert derived["attribution"]["status"] == "unavailable"
    history = pd.DataFrame(
        [
            {"instrument_id": "VWCE", "etf_id": "OTHER", "run_id": "previous", "final_action": "no_trade"},
            {"instrument_id": "VWCE", "etf_id": "OTHER", "run_id": "current", "final_action": "buy"},
        ]
    )
    assert _run_changes_panel("VWCE", history)["status"] == "unavailable"


def test_attribution_alpha_fallback_never_uses_sector_alpha() -> None:
    panel = _attribution_panel(
        {"attribution": {"alpha_proxy": 0.11, "sector_alpha_proxy": 0.42, "status": "available"}},
        {"sector_alpha_proxy": 0.42},
    )
    assert panel["alpha"] == 0.11
    assert panel["sector_alpha_proxy"] == 0.42


def test_safe_bool_accepts_numpy_and_pandas_boolean_scalars_but_fail_closes_malformed_values() -> None:
    pandas_boolean = pd.array([True], dtype="boolean")[0]

    assert _safe_bool(np.bool_(True)) is True
    assert _safe_bool(pandas_boolean) is True
    assert _safe_bool(np.bool_(False), default=True) is False
    assert _safe_bool(pd.NA, default=True) is True
    assert _safe_bool("not-a-boolean", default=True) is True


def test_parsed_panel_keeps_valid_numpy_boolean_rows_available_and_eligible() -> None:
    frame = pd.DataFrame(
        {
            "instrument_id": ["VWCE"],
            "success": pd.array([True], dtype="boolean"),
            "manual_review": pd.array([False], dtype="boolean"),
            "score_eligible": pd.array([True], dtype="boolean"),
            "freshness_status": ["fresh"],
            "imported_at": ["2026-07-10"],
        }
    )

    panel = _parsed_panel(frame, "VWCE", "kid", ("product",))

    assert panel["status"] == "available"
    assert panel["manual_review"] is False
    assert panel["score_eligible"] is True


def test_instrument_rows_rejects_contradictory_display_id_by_default() -> None:
    frame = pd.DataFrame(
        {
            "instrument_id": ["VWCE"],
            "display_id": ["OTHER"],
            "value": [1.0],
        }
    )

    assert _instrument_rows(frame, "VWCE").empty


def test_fundamentals_panel_fails_closed_for_nullable_score_eligibility() -> None:
    panel = _fundamentals_panel(
        "VWCE",
        pd.DataFrame(
            {
                "instrument_id": ["VWCE"],
                "as_of_date": ["2026-07-10"],
                "eligibility": ["eligible"],
                "score_eligible": pd.array([pd.NA], dtype="boolean"),
            }
        ),
    )

    assert panel["status"] == "manual_review"
    assert panel["score_eligible"] is False


def test_fundamentals_panel_exposes_five_values_provenance_and_stale_state() -> None:
    panel = _fundamentals_panel(
        "VWCE",
        pd.DataFrame(
            {
                "instrument_id": ["VWCE"],
                "as_of_date": ["2026-07-10"],
                "eligibility": ["eligible"],
                "score_eligible": [True],
                "valuation": [7.0],
                "profitability": [8.0],
                "leverage": [5.0],
                "growth": [9.0],
                "shareholder_return": [6.0],
                "source_authority": ["sec_edgar"],
                "source_id": ["sec-filing-2026-q2"],
                "warnings": ["stale_fundamentals"],
                "stale_fields": ["valuation|profitability"],
                "sections_json": ['{"valuation":{"period_end":"2026-06-30","source_id":"sec-filing-2026-q2","value":7.0}}'],
            }
        ),
    )

    assert panel["values"] == {
        "valuation": 7.0,
        "profitability": 8.0,
        "leverage": 5.0,
        "growth": 9.0,
        "shareholder_return": 6.0,
    }
    assert panel["section_metadata"]["valuation"]["period_end"] == "2026-06-30"
    assert panel["source_id"] == "sec-filing-2026-q2"
    assert panel["stale_fields"] == "valuation|profitability"
    assert panel["status"] == "manual_review"
    assert panel["score_eligible"] is False
    assert panel["execution_allowed"] is False


def test_fundamentals_panel_renders_complete_five_section_provenance() -> None:
    as_of = date.today().isoformat()
    values = {
        "valuation": 7.0,
        "profitability": 8.0,
        "leverage": 5.0,
        "growth": 9.0,
        "shareholder_return": 6.0,
    }
    sections = {
        field: {
            "value": value,
            "period_end": as_of,
            "source_id": "sec-filing-2026-q2",
            "source_authority": "sec_edgar",
        }
        for field, value in values.items()
    }
    panel = _fundamentals_panel(
        "VWCE",
        pd.DataFrame(
            [
                {
                    "instrument_id": "VWCE",
                    "as_of_date": as_of,
                    # PIT audit (d27b5d4c): evidence needs an explicit, non-future available_at to be score-eligible.
                    "available_at": as_of,
                    "eligibility": "eligible",
                    "score_eligible": True,
                    "source_authority": "sec_edgar",
                    "source_id": "sec-filing-2026-q2",
                    "warnings": "",
                    "stale_fields": "",
                    "sections_json": json.dumps(sections, sort_keys=True),
                    **values,
                }
            ]
        ),
    )

    control = _render_evidence_section("Fundamentals", panel, key="instrument-detail.fundamentals")
    text = "\n".join(_text_values(control))

    assert panel["status"] == "available"
    assert "valuation=7.0" in text
    assert "period_end" in text
    assert as_of in text
    assert "source_id=sec-filing-2026-q2" in text
    assert "freshness_status=fresh" in text
    assert "execution_allowed=False" in text


def test_fundamentals_panel_fails_closed_without_section_source_and_period() -> None:
    as_of = date.today().isoformat()
    values = {
        "valuation": 7.0,
        "profitability": 8.0,
        "leverage": 5.0,
        "growth": 9.0,
        "shareholder_return": 6.0,
    }
    panel = _fundamentals_panel(
        "VWCE",
        pd.DataFrame(
            [
                {
                    "instrument_id": "VWCE",
                    "as_of_date": as_of,
                    "eligibility": "eligible",
                    "score_eligible": True,
                    "source_authority": "sec_edgar",
                    "source_id": "sec-filing-2026-q2",
                    "warnings": "",
                    "sections_json": json.dumps({field: {"value": value} for field, value in values.items()}),
                    **values,
                }
            ]
        ),
    )

    assert panel["status"] == "manual_review"
    assert panel["score_eligible"] is False
    assert any(reason.endswith("_period") for reason in panel["review_reasons"])
    assert any(reason.endswith("_source_id") for reason in panel["review_reasons"])
    assert any(reason.endswith("_source_authority") for reason in panel["review_reasons"])


def test_fundamentals_panel_fails_closed_for_malformed_as_of_date() -> None:
    values = {
        "valuation": 7.0,
        "profitability": 8.0,
        "leverage": 5.0,
        "growth": 9.0,
        "shareholder_return": 6.0,
    }
    sections = {
        field: {
            "value": value,
            "period_end": "2026-06-30",
            "source_id": "sec-filing-2026-q2",
            "source_authority": "sec_edgar",
        }
        for field, value in values.items()
    }
    panel = _fundamentals_panel(
        "VWCE",
        pd.DataFrame(
            [
                {
                    "instrument_id": "VWCE",
                    "as_of_date": "unavailable",
                    "eligibility": "eligible",
                    "score_eligible": True,
                    "source_authority": "sec_edgar",
                    "source_id": "sec-filing-2026-q2",
                    "warnings": "",
                    "sections_json": json.dumps(sections),
                    **values,
                }
            ]
        ),
    )

    assert panel["status"] == "manual_review"
    assert panel["freshness_status"] == "unavailable"
    assert panel["score_eligible"] is False
    assert "ambiguous_as_of" in panel["review_reasons"]


def test_crowding_attribution_renders_canonical_broad_alpha_value() -> None:
    control = _render_crowding_attribution_panel(
        {
            "scores": {"crowding": {}, "friction": {}},
            "attribution": {
                "alpha": 0.11,
                "sector_alpha_proxy": 0.42,
                "status": "available",
            },
        }
    )

    assert "alpha 0.11" in "\n".join(_text_values(control))


def test_instrument_detail_exposes_functional_export_control_and_disabled_state() -> None:
    snapshot = _snapshot_copy()
    calls: list[bool] = []

    def export_audit_packet() -> str:
        calls.append(True)
        return "exports/instrument-detail.zip"

    state = type(
        "State",
        (),
        {
            "snapshot": snapshot,
            "selected_etf": "VWCE",
            "last_export_path": None,
            "last_message": "Ready",
            "export_audit_packet": staticmethod(export_audit_packet),
        },
    )()
    control = instrument_detail_page(None, state)
    export = next(item for item in _walk(control) if getattr(item, "key", "") == "instrument-detail.export-evidence")

    assert export.disabled is False
    assert export.content.value == "Export audit evidence"
    export.on_click(None)
    assert calls == [True]
    rendered = "\n".join(_text_values(control))
    assert "Exported audit evidence" in rendered
    assert "instrument evidence" not in rendered.casefold()

    unavailable_state = type("State", (), {"snapshot": snapshot, "selected_etf": "missing", "last_export_path": None, "last_message": "Ready"})()
    unavailable = instrument_detail_page(None, unavailable_state)
    disabled_export = next(item for item in _walk(unavailable) if getattr(item, "key", "") == "instrument-detail.export-evidence")
    assert disabled_export.disabled is True
    assert "unavailable" in "\n".join(_text_values(unavailable)).casefold()


def test_instrument_detail_registers_visible_fundamentals_acceptance_surface() -> None:
    snapshot = _snapshot_copy()
    state = type("State", (), {"snapshot": snapshot, "selected_etf": "VWCE", "last_export_path": None, "last_message": "Ready"})()

    control = instrument_detail_page(None, state)
    fundamentals = next(item for item in _walk(control) if getattr(item, "key", "") == "instrument-detail.fundamentals")
    text = "\n".join(_text_values(fundamentals))

    assert "Fundamentals" in text
    assert "Five-section values" in text
    assert "execution_allowed=false" in text


def test_evidence_section_preserves_fundamentals_key_when_unavailable() -> None:
    control = _render_evidence_section(
        "Fundamentals",
        "unavailable",
        key="instrument-detail.fundamentals",
    )

    assert any(getattr(item, "key", "") == "instrument-detail.fundamentals" for item in _walk(control))
    assert "unavailable" in "\n".join(_text_values(control)).casefold()


def test_news_item_record_nullable_provenance_fails_closed() -> None:
    item = _news_item_record(
        {
            "source_url": pd.NA,
            "url": pd.NA,
            "published_at": pd.NaT,
            "ingested_at": pd.NaT,
            "provider_name": pd.NA,
            "provider": pd.NA,
            "credibility": pd.NA,
            "instrument_mapping_method": pd.NA,
            "available_at_decision_time": pd.NA,
            "timestamp_status": pd.NA,
            "timestamp_confidence": pd.NA,
        }
    )

    assert item["source_url"] == "unavailable"
    assert item["published_at"] == "unavailable"
    assert item["ingested_at"] == "unavailable"
    assert item["provider_name"] == "unavailable"
    assert item["credibility"] == "unverified"
    assert item["instrument_mapping_method"] == "unavailable"
    assert item["available_at_decision_time"] is False
    assert item["timestamp_status"] == "unavailable"


@pytest.mark.parametrize("scenario", ["stress", ["high"], {"level": "high"}, np.array(["high"]), 123])
def test_friction_panel_malformed_scenarios_fail_closed_without_crashing(tmp_path, monkeypatch, scenario) -> None:
    import etf_cockpit.application.instrument_detail_view as selector

    frame = pd.DataFrame(
        [
            {
                "display_id": "VWCE",
                "gross_expected_edge_bps": 42.0,
                "estimated_total_cost_bps": 7.0,
                "net_expected_edge_bps": 35.0,
                "edge_to_cost_ratio": 5.0,
                "cost_stress_scenario": "placeholder",
            }
        ]
    )
    # Keep malformed containers as objects under pandas 3's Arrow-backed
    # string inference; otherwise lists/arrays are silently stringified.
    frame["cost_stress_scenario"] = frame["cost_stress_scenario"].astype(object)
    frame.at[0, "cost_stress_scenario"] = scenario
    scoreboard_path = tmp_path / "scoreboard.parquet"
    scoreboard_path.touch()
    monkeypatch.setattr(selector, "SCOREBOARD_PATH", scoreboard_path)
    monkeypatch.setattr(selector.pd, "read_parquet", lambda _path: frame)

    panel = _friction_panel("VWCE")

    assert panel["cost_stress_scenario"] == "unavailable"
    assert panel["status"] == "manual_review"
    assert panel["execution_allowed"] is False


@pytest.mark.parametrize("freshness", ["bogus", ["ok"], {"state": "ok"}, np.array(["ok"]), 123])
def test_parsed_panel_malformed_freshness_metadata_fails_closed(freshness) -> None:
    frame = pd.DataFrame(
        {
            "instrument_id": ["VWCE"],
            "success": [True],
            "manual_review": [False],
            "score_eligible": [True],
            "freshness_status": ["ok"],
            "imported_at": ["2026-07-10"],
        }
    )
    frame["freshness_status"] = frame["freshness_status"].astype(object)
    frame.at[0, "freshness_status"] = freshness

    panel = _parsed_panel(frame, "VWCE", "kid", ("product",))

    assert panel["status"] == "manual_review"
    assert panel["manual_review"] is True
    assert panel["freshness_status"] == "unavailable"
    assert panel["score_eligible"] is False


@pytest.mark.parametrize("quality", ["bogus", ["medium"], {"quality": "medium"}, np.array(["medium"]), 123])
def test_backtest_panel_malformed_trust_quality_fails_closed(quality) -> None:
    snapshot = _snapshot_copy()
    custom = replace(
        snapshot,
        backtest=BacktestReport(
            results=pd.DataFrame(),
            equity_curves=pd.DataFrame(),
            trade_log=pd.DataFrame([{"instrument_id": "VWCE", "trade_id": "trade-1"}]),
            signal_log=pd.DataFrame([{"instrument_id": "VWCE", "signal_id": "signal-1"}]),
            ai_added_value=False,
        ),
    )

    panel = _backtest_panel(custom, "VWCE", {"backtest_trust_label": quality})

    assert panel["status"] == "manual_review"
    assert panel["trust"] == "unavailable"
    assert panel["execution_allowed"] is False


@pytest.mark.parametrize("eligibility", ["bogus", pd.NA, ["eligible"], {"state": "eligible"}, np.array(["eligible"])])
def test_fundamentals_malformed_eligibility_fails_closed_even_when_score_eligible(eligibility) -> None:
    panel_frame = pd.DataFrame(
        {
            "instrument_id": ["VWCE"],
            "as_of_date": ["2026-07-10"],
            "eligibility": [eligibility],
            "score_eligible": [True],
        }
    )

    panel = _fundamentals_panel("VWCE", panel_frame)

    assert panel["status"] == "manual_review"
    assert panel["manual_review"] is True
    assert panel["score_eligible"] is False


def test_score_panel_nullable_scoreboard_and_signal_values_fail_closed() -> None:
    class Signal:
        blocked_by = pd.NA
        authority_decision = type("Decision", (), {"gates": [type("Gate", (), {"passed": pd.NA, "gate_id": pd.NA})()]})()
        total_score = pd.NA
        research_state = pd.NA
        reason_long = pd.NA
        warnings = pd.NA

    panel = _score_panel(
        Signal(),
        {
            "final_label": pd.NA,
            "final_action": pd.NA,
            "one_line_reason": pd.NA,
            "reason": pd.NA,
            "freshness_status": pd.NA,
        },
        {"crowding": {}, "attribution": {}},
        {},
    )

    assert panel["status"] == "manual_review"
    assert panel["final_label"] == "manual_review"
    assert panel["final_reason"] == "Score reason unavailable."
    assert panel["freshness"] == "unavailable"
    assert panel["signal_score"] is None
    assert panel["blocked_gates"] == ["unavailable"]
    assert panel["warnings"] == []


def test_score_panel_numeric_evidence_with_malformed_required_metadata_fails_closed() -> None:
    class Signal:
        blocked_by = []
        authority_decision = None
        total_score = 0.8
        research_state = pd.NA
        reason_long = {"reason": "malformed"}
        warnings = []

    panel = _score_panel(
        Signal(),
        {
            "evidence_score_10": 8.0,
            "evidence_quality_10": 7.0,
            "final_label": pd.NA,
            "final_action": ["hold"],
            "one_line_reason": {"reason": "malformed"},
            "reason": pd.NA,
            "freshness_status": np.array(["fresh"]),
        },
        {"crowding": {}, "attribution": {}},
        {},
    )

    assert panel["status"] == "manual_review"
    assert panel["final_label"] == "manual_review"
    assert panel["final_reason"] == "Score reason unavailable."
    assert panel["freshness"] == "unavailable"
    assert panel["execution_allowed"] is False


def test_backtest_panel_nullable_quality_fails_closed() -> None:
    snapshot = _snapshot_copy()
    custom = replace(
        snapshot,
        backtest=BacktestReport(
            results=pd.DataFrame(),
            equity_curves=pd.DataFrame(),
            trade_log=pd.DataFrame([{"instrument_id": "VWCE", "trade_id": "trade-1"}]),
            signal_log=pd.DataFrame([{"instrument_id": "VWCE", "signal_id": "signal-1"}]),
            ai_added_value=False,
        ),
    )

    panel = _backtest_panel(
        custom,
        "VWCE",
        {"backtest_trust_label": pd.NA, "backtest_validity": pd.NA},
    )

    assert panel["status"] == "manual_review"
    assert panel["trust"] == "unavailable"
    assert panel["signal_rows"]
    assert panel["trade_rows"]


def test_backtest_panel_renders_strategy_tail_context_without_claiming_instrument_trust() -> None:
    snapshot = _snapshot_copy()
    custom = replace(
        snapshot,
        backtest=BacktestReport(
            results=pd.DataFrame(
                [
                    {
                        "strategy_name": "signal_strategy",
                        "diagnostic_status": "available",
                        "diagnostic_method": "historical_tail_diagnostics.v2",
                        "worst_1d_return": -0.08,
                        "worst_5d_return": -0.12,
                        "worst_10d_return": -0.15,
                        "loss_cluster_max_days": 3,
                        "largest_negative_contribution_periods": [{"date": date(2026, 6, 3), "return": -0.08}],
                        "negative_return_concentration_share": None,
                        "negative_return_concentration_status": "unavailable",
                        "negative_return_concentration_reason": "no finite negative return observations are available",
                        "negative_return_concentration_method": "five worst observed loss sessions divided by total observed loss magnitude",
                        "few_days_explain_most_performance": True,
                        "losses_during_high_volatility": True,
                        "high_volatility_loss_status": "available",
                        "losses_during_regime_stress": None,
                        "regime_stress_loss_status": "unavailable",
                        "regime_stress_loss_reason": "regime observations were not supplied",
                        "execution_allowed": False,
                    }
                ]
            ),
            equity_curves=pd.DataFrame(),
            trade_log=pd.DataFrame(),
            signal_log=pd.DataFrame(),
            ai_added_value=False,
        ),
    )

    panel = _backtest_panel(custom, "VWCE", {})
    rendered = "\n".join(_text_values(_render_evidence_section("Backtest trust", panel)))

    assert panel["status"] == "unavailable"
    assert panel["trust"] == "unavailable"
    assert panel["execution_allowed"] is False
    assert len(panel["tail_diagnostics"]) == 1
    assert panel["tail_diagnostics"][0]["scope"] == "portfolio_strategy_backtest"
    assert panel["tail_diagnostics"][0]["execution_allowed"] is False
    assert "Strategy-level payoff and tail diagnostics; not instrument-specific evidence." in rendered
    assert "historical_tail_diagnostics.v2" in rendered
    assert "negative_return_concentration_status=unavailable" in rendered
    assert "no finite negative return observations are available" in rendered
    assert "signal_strategy" in rendered
    assert "VWCE" not in rendered


def test_evidence_sections_render_source_authority_and_conflict_badges() -> None:
    control = _render_evidence_section(
        "Evidence",
        {
            "source_id": "provider:alpha",
            "source_authority": "official",
            "conflict_id": "conflict-1",
        },
    )
    rendered = "\n".join(_text_values(control))

    assert "Source ID" in rendered
    assert "provider:alpha" in rendered
    assert "Authority" in rendered
    assert "official" in rendered
    assert "Conflict" in rendered
    assert "conflict-1" in rendered


def test_evidence_section_preserves_declared_ui_acceptance_key() -> None:
    control = _render_evidence_section(
        "ETF direct overlap",
        {"status": "missing", "execution_allowed": False},
        key="instrument-detail.etf-overlap",
    )
    keys = [getattr(item, "key", None) for item in _walk(control)]

    assert "instrument-detail.etf-overlap" in keys


def test_price_panel_rejects_missing_or_malformed_latest_dates() -> None:
    snapshot = _snapshot_copy()
    for date_value in (None, "not-a-date"):
        custom = replace(snapshot, prices=pd.DataFrame([{"instrument_id": "VWCE", "date": date_value, "adjusted_close": 100.0}]))
        panel = _price_panel(custom, "VWCE")
        assert panel["status"] in {"unavailable", "manual_review"}
        assert panel["freshness"] in {"unknown", "unavailable"}


def test_price_panel_drops_malformed_rows_before_selecting_latest() -> None:
    snapshot = _snapshot_copy()
    custom = replace(
        snapshot,
        prices=pd.DataFrame(
            [
                {"instrument_id": "VWCE", "date": "2026-07-10", "adjusted_close": 100.0},
                {"instrument_id": "VWCE", "date": "not-a-date", "adjusted_close": 999.0},
            ]
        ),
    )
    panel = _price_panel(custom, "VWCE")
    assert panel["status"] == "available"
    assert panel["latest_date"] == "2026-07-10"
    assert panel["latest_price"] == 100.0


def test_risk_panel_rejects_empty_or_malformed_feature_rows() -> None:
    assert _risk_panel(pd.DataFrame([{"instrument_id": "VWCE", "date": "2026-07-13"}]), {}, {})["status"] in {"unavailable", "manual_review"}
    malformed = pd.DataFrame([{"instrument_id": "VWCE", "date": "not-a-date", "momentum_60d": "bad", "trend_200": pd.NA}])
    panel = _risk_panel(malformed, {}, {})
    assert panel["status"] in {"unavailable", "manual_review"}
    assert panel["execution_allowed"] is False


def test_candidate_price_panel_rejects_malformed_latest_date() -> None:
    snapshot = _snapshot_copy()
    score = _candidate_score("candidate-invalid-date", asset_type="ETF", source_group="Secondary tier")
    score = replace(score, latest_date="not-a-date")
    panel = _price_panel(snapshot, "candidate-invalid-date", candidate_score=score)
    assert panel["status"] in {"unavailable", "manual_review"}
    assert panel["freshness"] in {"unknown", "unavailable"}


@pytest.mark.parametrize("date_value", [["2026-07-13"], {"date": "2026-07-13"}, np.array(["2026-07-13"])])
def test_risk_panel_rejects_container_dates(date_value) -> None:
    frame = pd.DataFrame([{"instrument_id": "VWCE", "date": date_value, "momentum_60d": 0.1}])
    panel = _risk_panel(frame, {}, {})
    assert panel["status"] in {"unavailable", "manual_review"}
    assert panel["execution_allowed"] is False

@pytest.mark.parametrize("feature_source", ["latest_features", "features"])
@pytest.mark.parametrize("holding_date", [None, "2026-09-01", "2020-01-01"])
def test_factor_risk_unbound_historical_inputs_never_reach_producer(monkeypatch, feature_source, holding_date):
    from etf_cockpit.application import instrument_detail_view as instrument_detail

    snapshot = _unbound_factor_snapshot()
    snapshot.latest_features = pd.DataFrame()
    snapshot.features = pd.DataFrame()
    setattr(snapshot, feature_source, pd.DataFrame([
        {"etf_id": "VWCE", "date": "2026-09-01", "momentum_120d": 9.0},
    ]))
    if holding_date is not None:
        snapshot.holdings["as_of_date"] = holding_date
    _block_factor_producer(monkeypatch)
    monkeypatch.setattr(instrument_detail, "allocation_frame", lambda *_args: pd.DataFrame({"etf_id": ["VWCE"]}))

    panel = instrument_detail._factor_risk_panel(snapshot, "VWCE")

    assert panel["status"] == "unavailable"
    assert panel["historical_binding_status"] == "unavailable"
    assert panel["selected_instrument_status"] == "unverified"
    assert panel["global_report_status"] == "unavailable"
    assert panel["factor_exposures"] == []
    assert panel["specific_risk"] == []
    assert panel["instrument_contributions"] == []
    assert panel["execution_allowed"] is False


@pytest.mark.parametrize("missing_source", ["all", "prices", "features"])
def test_factor_risk_selected_instrument_absence_is_explicit(monkeypatch, missing_source):
    from etf_cockpit.application import instrument_detail_view as instrument_detail

    snapshot = _unbound_factor_snapshot()
    selected = "OTHER" if missing_source == "all" else "VWCE"
    if missing_source == "prices":
        snapshot.prices["etf_id"] = "OTHER"
    elif missing_source == "features":
        snapshot.latest_features["etf_id"] = "OTHER"
    _block_factor_producer(monkeypatch)
    monkeypatch.setattr(instrument_detail, "allocation_frame", lambda *_args: pd.DataFrame({"etf_id": ["VWCE"]}))

    panel = instrument_detail._factor_risk_panel(snapshot, selected)

    assert panel["selected_instrument_status"] == "absent"
    expected = ["prices", "features", "holdings", "allocation"] if missing_source == "all" else [missing_source]
    assert panel["selected_instrument_missing_sources"] == expected
    assert panel["coverage"] == {"status": "unavailable", "instrument_id": selected}
    assert panel["coverage_scope"] == "selected_instrument"
    assert panel["global_coverage"] == {}
    assert panel["status"] == "unavailable"
    assert panel["execution_allowed"] is False


def _unbound_factor_snapshot():
    return SimpleNamespace(
        config=SimpleNamespace(
            universe=SimpleNamespace(etfs=[SimpleNamespace(id="VWCE", enabled=True)]),
            targets=SimpleNamespace(positions={"VWCE": object()}),
        ),
        prices=pd.DataFrame([{"etf_id": "VWCE", "date": "2020-01-01", "adjusted_close": 100.0}]),
        latest_features=pd.DataFrame([{"etf_id": "VWCE", "date": "2020-01-01", "momentum_120d": 0.1}]),
        holdings=pd.DataFrame([{"etf_id": "VWCE", "current_weight": 1.0, "market_value_eur": 100.0}]),
        data_report=SimpleNamespace(as_of_date=date(2020, 1, 1)),
    )


def _block_factor_producer(monkeypatch):
    def unexpected_calculation(*args, **kwargs):
        pytest.fail("Unbound snapshot inputs reached numeric factor calculation")

    monkeypatch.setattr("etf_cockpit.portfolio.factor_risk.build_factor_risk_report", unexpected_calculation)
    monkeypatch.setattr("etf_cockpit.application.ui_facade.build_factor_risk_report", unexpected_calculation)
    monkeypatch.setattr("etf_cockpit.application.factor_risk_views.build_factor_risk_report", unexpected_calculation)


@pytest.mark.parametrize("instrument_id", ["VWCE", "metric-stock"])
def test_metric_history_local_route_preserves_all_scoped_components(tmp_path, monkeypatch, instrument_id):
    from etf_cockpit.application.ui_facade import load_score_metric_history_projection
    from etf_cockpit.data import trust_artifacts

    rows = []
    for selected in ("VWCE", "metric-stock", "foreign-private"):
        for run in ("run-one", "run-two"):
            for component in ("momentum", "risk"):
                record = dict.fromkeys(trust_artifacts.SCORE_METRIC_HISTORY_COLUMNS, "stored")
                record.update(instrument_id=selected, run_id=run, component_name=component,
                              raw_metric_value=1.25 if component == "momentum" else np.nan,
                              normalised_score_10=7.5 if component == "momentum" else np.nan,
                              score_available=component == "momentum", na_reason="missing price" if component == "risk" else "",
                              source_id="source-sentinel", formula_version="formula-sentinel",
                              formula_checksum="checksum-sentinel", source_vintage_hash="vintage-sentinel",
                              execution_allowed=False, private_notes="PRIVATE-SENTINEL")
                rows.append(record)
    path = tmp_path / "metrics.parquet"
    pd.DataFrame(rows).to_parquet(path)
    monkeypatch.setattr(trust_artifacts, "SCORE_METRIC_HISTORY_PATH", path)
    projection = load_score_metric_history_projection(instrument_id)
    assert len(projection["rows"]) == 4
    assert projection["rows"][1]["raw_metric_value"] is None
    assert projection["rows"][1]["normalised_score_10"] is None
    assert all(row["execution_allowed"] is False for row in projection["rows"])
    assert all(row["instrument_id"] == instrument_id for row in projection["rows"])
    assert "PRIVATE-SENTINEL" not in str(projection)
    snapshot = _snapshot_copy()
    stock = ETFConfig(id="metric-stock", name="Metric Stock", ticker="MET", instrument_type="stock", role="watchlist")
    snapshot = replace(snapshot, config=snapshot.config.model_copy(update={
        "universe": snapshot.config.universe.model_copy(update={"etfs": [*snapshot.config.universe.etfs, stock]})
    }))
    assert build_instrument_detail(snapshot, instrument_id).sections["metric_history"] == projection
    state = SimpleNamespace(snapshot=snapshot, selected_etf=instrument_id, last_export_path=None, last_message="Ready")
    rendered = "\n".join(_text_values(instrument_detail_page(SimpleNamespace(route=f"/instrument/{instrument_id}"), state)))
    for expected in ("Score-component metric history", "run-one", "run-two", "momentum", "missing price",
                     "source-sentinel", "formula-sentinel", "checksum-sentinel", "vintage-sentinel", "raw_metric_value=N/A"):
        assert expected in rendered
    assert "foreign-private" not in rendered
    assert "PRIVATE-SENTINEL" not in rendered


@pytest.mark.parametrize("state,reason", [
    ("missing", "missing_local_artifact"), ("corrupt", "unreadable_local_artifact"),
    ("locked", "unreadable_local_artifact"), ("malformed", "malformed_metric_history"),
    ("empty", "no_instrument_metric_history"),
])
def test_metric_history_local_failures_are_explicit(tmp_path, monkeypatch, state, reason):
    from etf_cockpit.application.ui_facade import load_score_metric_history_projection
    from etf_cockpit.data import trust_artifacts

    path = tmp_path / "metrics.parquet"
    monkeypatch.setattr(trust_artifacts, "SCORE_METRIC_HISTORY_PATH", path)
    if state == "corrupt":
        path.write_text("private-corrupt-content")
    elif state == "locked":
        def locked(*args, **kwargs):
            raise PermissionError("PRIVATE-PATH")
        monkeypatch.setattr(pd, "read_parquet", locked)
    elif state == "malformed":
        pd.DataFrame([{"instrument_id": "VWCE"}]).to_parquet(path)
    elif state == "empty":
        pd.DataFrame(columns=trust_artifacts.SCORE_METRIC_HISTORY_COLUMNS).to_parquet(path)
    panel = load_score_metric_history_projection("VWCE")
    assert panel["reason_code"] == reason
    assert panel["rows"] == []
    assert panel["execution_allowed"] is False
    assert "PRIVATE" not in str(panel)


@pytest.mark.parametrize("invalid", [float("inf"), "not-numeric", {"private": "SECRET"}])
def test_metric_history_rejects_malformed_numeric_values(invalid):
    from etf_cockpit.application.ui_facade import load_score_metric_history_projection
    from etf_cockpit.data.trust_artifacts import SCORE_METRIC_HISTORY_COLUMNS

    row = dict.fromkeys(SCORE_METRIC_HISTORY_COLUMNS, None)
    row.update(instrument_id="VWCE", run_id="run", component_name="momentum", raw_metric_value=invalid)
    panel = load_score_metric_history_projection("VWCE", frame=pd.DataFrame([row]))
    assert panel["reason_code"] == "malformed_metric_history"
    assert panel["rows"] == []


def test_detail_disclosure_keeps_every_record_and_bounds_scroll():
    import flet as ft

    records = [{"source_id": f"source-{index}", "value": index} for index in range(200)]
    rendered = _render_evidence_section("Complete history", {"status": "available", "history": records})
    assert rendered.data["kit"] == "GlassCard"
    assert rendered.data["title"] == "Complete history"
    disclosure = next(item for item in _walk(rendered) if isinstance(getattr(item, "data", None), dict) and item.data.get("label") == "Evidence records")
    assert disclosure.controls[1].visible is False
    disclosure.controls[0].on_click(None)
    assert disclosure.controls[1].visible is True
    text = "\n".join(_text_values(rendered))
    assert all(f"source_id=source-{index}, value={index}" in text for index in range(200))
    assert any(isinstance(control, ft.Column) and control.height == 320 for control in _walk(rendered))


def test_valuation_workspace_native_dialog_session_and_focus(monkeypatch):
    import asyncio
    import flet as ft
    from etf_cockpit.app.pages.instrument_detail import _valuation_workspace
    from etf_cockpit.application.instrument_detail_view import InstrumentDetailViewModel

    model = InstrumentDetailViewModel("ACME", "Acme", "available", {"asset_type": "stock"}, {"valuation": {"status": "unavailable"}})
    dialogs = []
    focused = []
    async def focus(control):
        focused.append(control)
    monkeypatch.setattr(ft.OutlinedButton, "focus", focus)
    page = SimpleNamespace(show_dialog=dialogs.append, pop_dialog=lambda: dialogs.pop(), update=lambda: None)
    rendered = _valuation_workspace(page, model, "2026-07-01")
    opener = next(control for control in _walk(rendered) if getattr(control, "key", None) == "instrument-detail.open-valuation")
    opener.on_click(None)
    dialog = dialogs[-1]
    assert isinstance(dialog, ft.AlertDialog)
    assert dialog.modal is False  # Native Escape/barrier dismissal remains enabled.
    assert "Closing this workspace discards" in " ".join(_text_values(dialog.content))
    fields = [control for control in _walk(dialog.content) if isinstance(control, ft.TextField)]
    assert len(fields) == 6 and fields[0].autofocus is True
    fields[-1].value = "private session"
    buttons = [control.key for control in _walk(dialog.content) if isinstance(control, ft.OutlinedButton)]
    assert buttons == ["instrument-detail.preview-valuation", "instrument-detail.clear-valuation"]
    asyncio.run(dialog.actions[0].on_click(None))
    assert dialog.open is False and dialog.content is None and focused == [opener]
    opener.on_click(None)
    assert all(control.value == "" for control in _walk(dialogs[-1].content) if isinstance(control, ft.TextField))
    asyncio.run(dialogs[-1].on_dismiss(None))
    assert focused[-1] is opener
    etf = replace(model, identity={"asset_type": "etf"})
    assert not any(getattr(control, "key", None) == "instrument-detail.open-valuation" for control in _walk(_valuation_workspace(page, etf, "2026-07-01")))
