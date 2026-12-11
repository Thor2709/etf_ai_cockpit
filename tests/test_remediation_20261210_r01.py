"""T-R01 (B-02, C-07): the revenue SUE reader honours features that T-B02 withdrew (a separate ``retracted`` row)."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from etf_cockpit.application import sec_evidence_refresh as sec
from etf_cockpit.data.bitemporal import BitemporalStore
from etf_cockpit.data.earnings_surprise import record_earnings_events

UTC = timezone.utc
FIRST, WITHDRAWN, REVISED = (datetime(2024, 5, 3, tzinfo=UTC), datetime(2024, 8, 1, tzinfo=UTC), datetime(2024, 10, 1, tzinfo=UTC))


def _event(result: dict) -> dict:
    return {"quarter_end": "2024-03-31", "sec_receipt_time": "2024-05-02T20:00:00+00:00", "exact_acceptance": True,
            "public_announcement_time": "unavailable", "features": {"sue_revenue_v2": result}}


def _available(value: float) -> dict:
    return {"status": "available", "value": value, "inputs": {}, "available_at": "2024-05-03T00:00:00+00:00"}


def _ledger(root, *steps: tuple[dict, datetime]) -> None:
    with BitemporalStore(root) as store:
        for number, (result, revised_at) in enumerate(steps, 1):
            record_earnings_events(store, "AAA", [_event(result)], run_id=f"r{number}", revised_at=revised_at)


def test_r01_1_a_withdrawn_feature_reads_as_unavailable(tmp_path) -> None:
    _ledger(tmp_path, (_available(1.5), FIRST), ({"status": "unavailable", "reason": "x"}, WITHDRAWN))
    value, _detail, reason = sec.sue_revenue_feature(tmp_path, "AAA", datetime(2024, 9, 1, tzinfo=UTC))
    assert value is None and reason  # R01-1: the retraction row hides its target from its available_at on


def test_r01_2_a_revision_after_the_retraction_is_read(tmp_path) -> None:
    _ledger(tmp_path, (_available(1.5), FIRST), ({"status": "unavailable", "reason": "x"}, WITHDRAWN), (_available(2.5), REVISED))
    assert sec.sue_revenue_feature(tmp_path, "AAA", datetime(2024, 11, 1, tzinfo=UTC))[0] == 2.5  # R01-2
    assert sec.sue_revenue_feature(tmp_path, "AAA", datetime(2024, 9, 1, tzinfo=UTC))[0] is None  # still withdrawn between


def test_r01_3_a_retraction_recorded_later_does_not_hide_the_value_earlier(tmp_path) -> None:
    _ledger(tmp_path, (_available(1.5), FIRST), ({"status": "unavailable", "reason": "x"}, WITHDRAWN))
    value, _detail, reason = sec.sue_revenue_feature(tmp_path, "AAA", datetime(2024, 7, 1, tzinfo=UTC))
    assert value == 1.5 and reason is None  # R01-3: point in time, the retraction is not yet known


def test_r02_a_negative_nci_gives_the_nci_reason_for_parent_income() -> None:
    """T-R02 (B-02 review F2): a loss share (negative NCI) blocks parent income and the reason names it."""
    from copy import deepcopy

    from etf_cockpit.analysis import stock_metrics as sm
    from etf_cockpit.analysis.stock_evidence import MarketInputs, build_stock_evidence
    from etf_cockpit.data import stock_fundamentals as store
    from etf_cockpit.data import stock_sources as sources
    from tests.test_fund_p0_semantics import CONFIG, DECISION, _nci_payload

    config = deepcopy(CONFIG)
    config["sec_edgar_concepts"]["net_income_parent"] = ["ProfitLoss"]  # consolidated income only: no parent income reported
    payload = _nci_payload()
    gaap = payload["facts"]["us-gaap"]
    gaap["ProfitLoss"] = gaap["NetIncomeLoss"]
    gaap["MinorityInterest"]["units"]["USD"][0]["val"] = -20.0
    gaap["Assets"]["units"]["USD"][0]["val"] = 160.0  # the residual follows the minority interest
    row = next(r for r in sources.parse_edgar_companyfacts(payload, config, source_ref="test") if r["period_type"] == "FY")
    periods = store.periods_for("T", pd.DataFrame([{**row, "instrument_id": "T"}]), ["sec_edgar"])
    evidence = build_stock_evidence("T", periods, DECISION, MarketInputs(), None, CONFIG)
    assert evidence.metrics["net_income"].status == sm.UNAVAILABLE
    assert "non-controlling interests" in str(evidence.metrics["net_income"].reason)  # R02
