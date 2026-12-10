"""Remediation 2026-12-09, lane WP18: T-J06 (look-through) and T-J09b (statement-fact parsers)."""

from __future__ import annotations


from etf_cockpit.analysis.look_through import _METRIC_NAMES, _latest_metric_row, _summary_from_unusable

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
