"""Remediation 2026-12-09, lane WP18: T-J06 (look-through) and T-J09b (statement-fact parsers)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from etf_cockpit.analysis.look_through import _METRIC_NAMES, _latest_metric_row, _summary_from_unusable
from etf_cockpit.data.instrument_identity import CanonicalIdentity
from etf_cockpit.parsers.esef_ixbrl import map_ifrs_fact
from etf_cockpit.parsers.sec_facts import parse_companyfacts, statement_facts_from_esef

NAN = float("nan")


def _writer_rows(second_declares_pe: bool) -> list[dict[str, object]]:
    """Rows of the shape of produce_constituent_metrics: a metric the build cannot derive is NaN."""

    first = {
        "identity": "apple", "as_of_date": "2025-12-31", "available_at": "2026-01-10T00:00:00Z",
        "source_id": "metrics:1", "pe_ratio": 15.0, "pe_ratio_as_of": "2025-12-31",
        "ebit_margin": 0.20, "ebit_margin_as_of": "2025-12-31",
    }
    second = {
        "identity": "apple", "as_of_date": "2026-01-31", "available_at": "2026-02-10T00:00:00Z",
        "source_id": "metrics:2", "pe_ratio": NAN,
        "ebit_margin": 0.18, "ebit_margin_as_of": "2026-01-31",
    }
    if second_declares_pe:
        second["pe_ratio_as_of"] = "2026-01-31"
    return [first, second]


def test_j06_1_writer_shape_nan_with_as_of_retracts_the_older_value() -> None:
    rows = _writer_rows(second_declares_pe=True)
    assert _latest_metric_row(rows, "pe_ratio") == (None, False)
    winner, conflict = _latest_metric_row(rows, "ebit_margin")
    assert conflict is False
    assert winner is not None and winner["ebit_margin"] == 0.18


def test_j06_2_row_without_declaration_is_a_partial_update() -> None:
    # No pe_ratio_as_of and no pe_ratio_status: the row does not declare pe_ratio, so the first row stays.
    rows = _writer_rows(second_declares_pe=False)
    winner, conflict = _latest_metric_row(rows, "pe_ratio")
    assert conflict is False
    assert winner is not None and winner["pe_ratio"] == 15.0


def test_j06_3_unusable_summary_carries_all_six_metrics() -> None:
    summary = _summary_from_unusable(
        instrument_id="X", status="invalid", holdings_date="2026-01-31", analysis_date="2026-02-01",
        decision_time="2026-02-01T00:00:00+00:00", source=None, source_id=None, source_ids=(), revisions=(),
        completeness="invalid", freshness="unknown", reported_total=1.0, limitations=[], conventions=(),
        provider={}, lineage={},
    )
    assert len(_METRIC_NAMES) == 6
    assert set(summary.fundamental_data_coverage) == set(_METRIC_NAMES)
    assert set(summary.calculated_metrics) == set(_METRIC_NAMES)
    for name in _METRIC_NAMES:
        assert summary.fundamental_data_coverage[name]["status"] == "unavailable"
        assert summary.calculated_metrics[name]["status"] == "unavailable"
        assert summary.calculated_metrics[name]["value"] is None


def _identity() -> CanonicalIdentity:
    return CanonicalIdentity("X", "X Corp", None, "needs_verification", "X", "NASDAQ", "USD", "stock", {"yahoo": "X"}, "high", (), "1")


def _companyfacts(tmp_path: Path, concepts: dict[str, int]):
    entry = {"start": "2024-01-01", "end": "2024-12-31", "accn": "0001-24-000001", "fy": 2024, "fp": "FY", "form": "10-K", "filed": "2025-01-20"}
    payload = {"cik": 1, "facts": {"us-gaap": {name: {"units": {"USD": [{**entry, "val": value}]}} for name, value in concepts.items()}}}
    path = tmp_path / "facts.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return {record.concept: record.canonical_metric for record in parse_companyfacts(path, _identity()).records}


def test_j09_3_parent_and_consolidated_net_income_have_separate_names(tmp_path: Path) -> None:
    mapped = _companyfacts(tmp_path, {"NetIncomeLoss": 80, "ProfitLoss": 100})
    assert mapped["NetIncomeLoss"] == "net_income"
    assert mapped["ProfitLoss"] == "net_income_including_nci"


def test_j09_4_parent_and_consolidated_equity_have_separate_names(tmp_path: Path) -> None:
    mapped = _companyfacts(
        tmp_path,
        {"StockholdersEquity": 450, "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": 500},
    )
    assert mapped["StockholdersEquity"] == "equity"
    assert mapped["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"] == "equity_including_nci"


def test_j09_5_esef_total_equity_is_not_named_equity() -> None:
    namespace = "https://xbrl.ifrs.org/taxonomy/2023-03-23/ifrs-full"
    records = [
        SimpleNamespace(
            concept=concept, unit="EUR", value=value, period_start=None, period_end="2024-12-31",
            context_id=f"c{index}", namespace=namespace, context_dimensions=(), mapping_status="mapped",
            is_numeric=True, decode_status="decoded", consolidation_scope=None,
        )
        for index, (concept, value) in enumerate([("Equity", "500"), ("EquityAttributableToOwnersOfParent", "450")])
    ]
    facts = statement_facts_from_esef(records, instrument_id="X", source_sha256="a" * 64)
    mapped = {fact.concept: fact.canonical_metric for fact in facts}
    assert mapped["EquityAttributableToOwnersOfParent"] == "equity"
    assert mapped["Equity"] == "equity_including_nci"
    assert map_ifrs_fact("Equity", namespace) == "equity_including_nci"
