"""WP23 remediation tests: financial sector adapter and bank gates (AUD-019)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from etf_cockpit.analysis.decision import gates
from etf_cockpit.analysis.financial_sector_adapters import (
    FinancialAdapterError,
    financial_formula_registry,
)
from etf_cockpit.data.classification import sector_adapter_route
from tests.test_financial_sector_adapters import DECISION, _build, _context, _metric
from tests.test_score_gates import DECISION as GATE_DECISION
from tests.test_score_gates import _fresh

_POLICY = Path(__file__).resolve().parents[1] / "configs" / "decision_domains_v1.yaml"
_THREE = ("price_to_book", "price_to_tangible_book", "issuance_dilution")


def _bank_metric(metric: str, direction: str | None = None, **kwargs):
    item = _metric(metric, "bank", **kwargs)
    return replace(item, direction=direction)


# K09-1 (AUD-019.a, H-25 default): the three metrics are lower is better.
@pytest.mark.parametrize("metric", _THREE)
def test_k09_1_valuation_and_dilution_metrics_are_lower_is_better(metric: str) -> None:
    projection = _build("bank", (_bank_metric(metric, "lower_is_better"),))
    assert [item.direction for item in projection.metrics] == ["lower_is_better"]
    with pytest.raises(FinancialAdapterError):
        _build("bank", (_bank_metric(metric, "higher_is_better"),))


# K09-2: every monotone financial_metrics shape of the YAML equals the adapter direction.
def test_k09_2_yaml_metric_shapes_equal_adapter_directions() -> None:
    adapter = {item.metric: item.direction for item in financial_formula_registry()}
    parsed = yaml.safe_load(_POLICY.read_text(encoding="utf-8"))
    checked: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for entry in node.get("financial_metrics", ()) or ():
                if entry["metric_shape"] in {"higher_is_better", "lower_is_better"}:
                    checked.append(entry["metric"])
                    assert adapter[entry["metric"]] == entry["metric_shape"], entry["metric"]
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(parsed)
    assert "issuance_dilution" in checked and len(checked) >= 10


# K09-3 (AUD-019.c): a sector with a capital letter routes to the financial adapter.
def test_k09_3_sector_with_capital_letter_routes_to_financials() -> None:
    context = _context("bank", sector="Financials")
    assert sector_adapter_route(context).adapter_id == "sector:financials"
    projection = _build_with_context(context)
    assert projection.adapter_id == "sector:financials"


def _build_with_context(context):
    from etf_cockpit.analysis.financial_sector_adapters import (
        build_financial_institution_projection,
        financial_adapter_definition,
    )
    from etf_cockpit.analysis.peer_cohorts import AdapterRegistry
    from tests.test_financial_sector_adapters import _shocks

    return build_financial_institution_projection(
        context,
        (_metric("roe", "bank"),),
        registry=AdapterRegistry([financial_adapter_definition()]),
        decision_time=DECISION,
        shocks=_shocks(),
    )


# K09-4 (AUD-019.d): the IFRS 9 stage metrics accept the IFRS category; other regulatory metrics do not.
def test_k09_4_stage_exposure_accepts_ifrs_category() -> None:
    projection = _build(
        "bank",
        (
            _metric("stage_3_exposure", "bank", fact_category="ifrs"),
            _metric("stage_2_exposure", "bank", fact_category="ifrs"),
            _metric("cet1_ratio", "bank", fact_category="ifrs"),
        ),
    )
    status = {item.metric: item.status for item in projection.metrics}
    assert status == {"cet1_ratio": "unavailable", "stage_2_exposure": "available", "stage_3_exposure": "available"}


# K09-5 (AUD-019.e): counts next to the unchanged status.
def test_k09_5_projection_counts_available_and_configured_metrics() -> None:
    projection = _build("bank", (_metric("cet1_ratio", "bank"), _metric("roe", "bank")))
    assert projection.status == "available"
    assert projection.metrics_available == 2
    assert projection.metrics_configured == 33


# K09-6 (AUD-019.b, H-26 default): a stock with a bank model has the class BANK_STOCK.
def test_k09_6_joint_stock_bank_gets_bank_stock_class() -> None:
    assert gates.critical_asset_class("Stock", "bank") == "BANK_STOCK"
    evidence = _fresh("cet1_ratio", "shares_outstanding")
    results = gates.evaluate_critical_gates("BANK_STOCK", evidence, decision_time=GATE_DECISION)
    assert {item.gate_id: item.status for item in results} == {"capital": "PASS", "owner_claim": "PASS"}
    assert gates.inapplicable_inputs("BANK_STOCK") == gates.inapplicable_inputs("BANK")
    # An equity certificate keeps the class BANK and still needs the eierbrok.
    assert gates.critical_asset_class("Equity certificate", "bank") == "BANK"
    certificate = gates.evaluate_critical_gates("BANK", _fresh("cet1_ratio"), decision_time=GATE_DECISION)
    assert {item.gate_id: item.status for item in certificate} == {
        "capital": "PASS",
        "owner_claim": "INSUFFICIENT_EVIDENCE",
    }
