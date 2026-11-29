from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from etf_cockpit.analysis.decision import shadow_run
from etf_cockpit.data import classification
from etf_cockpit.data.classification import ClassificationEvidence, ClassificationStore, read_instrument_context
from etf_cockpit.data.contracts import SourceAuthority
from etf_cockpit.data.local_storage import TransactionalStore

IDS = ("ETF.A", "ETF.B", "ETF.C", "ETF.D")


def _evidence(instrument_id: str, field: str, value: str) -> ClassificationEvidence:
    key = f"fixture:{instrument_id}:{field}"
    return ClassificationEvidence(
        evidence_id=key,
        instrument_id=instrument_id,
        field=field,
        value=value,
        authority=SourceAuthority("official"),
        confidence=0.95,
        source=key,
        source_id=key,
        source_checksum="",
        valid_from="2020-01-01T00:00:00Z",
        valid_to=None,
        available_at="2020-01-02T00:00:00Z",
    )


def _compose(monkeypatch: pytest.MonkeyPatch, root) -> tuple[list[tuple[str, object]], tuple]:
    config = SimpleNamespace(
        universe=SimpleNamespace(
            etfs=tuple(SimpleNamespace(id=item, instrument_type="ETF") for item in IDS), enabled_ids=IDS
        )
    )
    seen: list[tuple[str, object]] = []
    monkeypatch.setattr(shadow_run, "ROOT", root)
    monkeypatch.setattr(shadow_run, "load_etf_economics_records", lambda: ())
    monkeypatch.setattr(shadow_run, "load_total_return_evidence", lambda path, **k: None)
    monkeypatch.setattr(
        shadow_run,
        "_prepare_etf_candidate",
        lambda instrument, context, *a, **k: seen.append((instrument, context))
        or {"instrument": instrument, "asset_type": "ETF", "peer_id": "unavailable"},
    )
    monkeypatch.setattr(shadow_run, "_compose_etf_candidate", lambda prepared, *a, **k: prepared)
    rows = shadow_run._compose_universe(config, (), datetime.now(timezone.utc), latest_features=None)
    return seen, rows


def test_compose_universe_opens_one_classification_store_with_equal_contexts(monkeypatch, tmp_path) -> None:
    with ClassificationStore(tmp_path) as store:
        store.append_evidence(
            _evidence(item, field, value)
            for item in IDS
            for field, value in (("instrument_type", "ETF"), ("asset_class", "equity"), ("sector", "Technology"))
        )
    opens: list[object] = []
    original_init = ClassificationStore.__init__

    def counting_init(self, root):
        opens.append(root)
        original_init(self, root)

    monkeypatch.setattr(ClassificationStore, "__init__", counting_init)
    seen, _ = _compose(monkeypatch, tmp_path)

    assert len(opens) == 1
    assert [item for item, _ in seen] == list(IDS)
    for instrument, context in seen:
        expected = read_instrument_context(
            tmp_path, instrument, effective_at=context.effective_at, decision_time=context.decision_time
        )
        assert context == expected and context.classification_status == "resolved"


def test_compose_universe_records_a_corrupt_store_per_instrument(monkeypatch, tmp_path) -> None:
    with TransactionalStore(tmp_path) as raw:
        raw.put(classification._META_TYPE, classification._META_ID, {"schema_version": "corrupt"})

    seen, rows = _compose(monkeypatch, tmp_path)

    assert seen == []
    assert [row["failure_reason"] for row in rows] == ["COMPOSER_INPUTS_FAILED:ClassificationSchemaError"] * len(IDS)
