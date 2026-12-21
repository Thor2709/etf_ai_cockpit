"""Wave 1 adversarial audit regressions for N07 (nightly OOM), N08, N09, and N10."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest

from etf_cockpit.application import data_service
from etf_cockpit.data.duckdb_store import price_manifest_path
from etf_cockpit.data.capital_allocation import _currency_text, _split_factor
from etf_cockpit.data.market_adjustments import (
    CorporateAction,
    CorporateActionCoverage,
    MarketAdjustmentError,
    apply_total_return_adjustments,
)
from etf_cockpit.data.ohlcv_discrepancy import (
    OhlcvNormalisationError,
    build_discrepancy_report,
    normalise_ohlcv,
)
from etf_cockpit.data.providers import ProviderResult
from etf_cockpit.data.validation import validate_prices


# --- N07: Nightly incremental refresh avoids redundant full-store reads -------


def test_n07_incremental_refresh_reads_full_price_store_at_most_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean_dir = tmp_path / "data" / "clean"
    clean_dir.mkdir(parents=True)
    store_path = clean_dir / "prices.parquet"

    today = date.today()
    days = pd.bdate_range(end=pd.Timestamp(today) - pd.offsets.BDay(1), periods=260)
    rows = []
    for sym, px in (("VWCE", 100.0), ("STALE", 50.0)):
        for i, d in enumerate(days):
            if sym == "STALE" and i >= 240:
                continue
            rows.append(
                {
                    "date": d.date(),
                    "etf_id": sym,
                    "open": px + i * 0.1,
                    "high": px + i * 0.1 + 1.0,
                    "low": px + i * 0.1 - 1.0,
                    "close": px + i * 0.1,
                    "adjusted_close": px + i * 0.1,
                    "volume": 1000,
                    "currency": "EUR",
                    "provider_symbol": sym,
                    "source": "yfinance",
                    "is_adjusted": True,
                    "dividends": 0.0,
                    "stock_splits": 0.0,
                    "capital_gains": 0.0,
                }
            )
    pd.DataFrame(rows).to_parquet(store_path, index=False)

    # Fresh incremental window for VWCE (includes overlap + today), STALE fails to return.
    new_day = pd.Timestamp(today)
    overlap = [r for r in rows if r["etf_id"] == "VWCE"][-5:]
    fresh_rows = [
        *overlap,
        {
            **overlap[-1],
            "date": new_day.date(),
            "open": overlap[-1]["open"] + 0.2,
            "high": overlap[-1]["high"] + 0.2,
            "low": overlap[-1]["low"] + 0.2,
            "close": overlap[-1]["close"] + 0.2,
            "adjusted_close": overlap[-1]["adjusted_close"] + 0.2,
        },
    ]

    class _FakeProvider:
        def _symbol_map(self, _ids):
            return {"VWCE": "VWCE", "STALE": "STALE"}

        def fetch_prices(self, ids, start, end):
            return ProviderResult(
                "yfinance",
                "prices",
                "unavailable",
                "Partial refresh rejected; Failed download: STALE: no rows returned",
                pd.DataFrame(fresh_rows),
                None,
            )

    month_store = tmp_path / "data" / "validated" / "prices" / "prices_daily.parquet"
    parts = price_manifest_path(month_store).parent.resolve()
    full_reads: list[Path] = []
    real_read_table = pq.read_table

    def _spy_read_table(source, *args, **kwargs):
        # Every row and column of the legacy file or of a stored month (``pd.read_parquet`` reads through this too);
        # the atomic writer's check of its own ``.<name>.tmp`` candidate is not a store read.
        path = Path(str(getattr(source, "name", source))).resolve()  # pandas passes an open file
        stored = path == store_path.resolve() or (path.parent == parts and not path.name.startswith("."))
        if kwargs.get("columns") is None and kwargs.get("filters") is None and stored:
            full_reads.append(path)
        return real_read_table(source, *args, **kwargs)

    committed: dict[str, object] = {}

    def _fake_commit(res: ProviderResult, **mode):
        committed["data"] = res.data.copy()
        committed["mode"] = mode
        from types import SimpleNamespace

        return SimpleNamespace(rows=len(res.data), clean_path=store_path, previous_snapshot_path=None)

    monkeypatch.setattr(data_service, "CLEAN_DIR", clean_dir)
    monkeypatch.setattr(data_service, "ROOT", tmp_path)
    monkeypatch.setattr(data_service, "PRICE_PARQUET", month_store)  # the refresh migrates the legacy file into it
    monkeypatch.setattr(data_service.YFinanceProvider, "from_config", classmethod(lambda cls, cfg: _FakeProvider()))
    monkeypatch.setattr(data_service, "commit_price_import", _fake_commit)
    monkeypatch.setattr(pq, "read_table", _spy_read_table)

    from types import SimpleNamespace

    svc = data_service.DataService(SimpleNamespace())  # type: ignore[arg-type]
    svc.refresh_yfinance_data(
        years=2,
        include_reference_data=False,
        include_fundamentals=False,
        include_fx=False,
        incremental=True,
    )

    assert "data" in committed
    out, mode = committed["data"], committed["mode"]
    # The commit gets a delta: VWCE's fetched window upserts by session and STALE is neither in it nor replaced, so
    # the store keeps all 260 stored VWCE sessions plus the new one (261) and STALE's 240 sessions.
    assert sorted(out.loc[out["etf_id"] == "VWCE", "date"].map(str)) == sorted(str(row["date"]) for row in fresh_rows)
    assert "STALE" not in set(out["etf_id"])
    assert mode.get("replace_ids") is not None and not {"VWCE", "STALE"} & set(mode["replace_ids"])
    # No whole-store read (a multi-GiB OOM on 21.67M rows): no read of every row and column of the store.
    assert full_reads == [], f"Expected no full-store read, observed {full_reads}"


# --- N08: OHLCV discrepancy GBp/GBP 100x erasure & symbol mismatch -----------


def test_n08_ohlcv_discrepancy_preserves_gbp_pence_distinction_and_detects_symbol_mismatch() -> None:
    mixed = pd.DataFrame(
        [
            {"date": "2025-01-02", "close": 100.0, "currency": "GBP", "provider_symbol": "AZN.L"},
            {"date": "2025-01-03", "close": 10000.0, "currency": "GBp", "provider_symbol": "AZN.L"},
        ]
    )
    with pytest.raises(OhlcvNormalisationError, match="mixed currency"):
        normalise_ohlcv(mixed, source="yfinance")

    p_gbp = pd.DataFrame(
        [{"date": "2025-01-02", "close": 100.0, "adjusted_close": 100.0, "volume": 1000, "currency": "GBP", "provider_symbol": "AZN.L"}]
    )
    s_pence = pd.DataFrame(
        [{"date": "2025-01-02", "close": 100.0, "adjusted_close": 100.0, "volume": 1000, "currency": "GBp", "provider_symbol": "AZN.L"}]
    )
    report = build_discrepancy_report(p_gbp, s_pence, primary_name="stooq", secondary_name="yfinance")
    assert any(d.field == "currency" for d in report.discrepancies)
    assert report.quality_cap < 1.0

    # Cross-provider symbol mismatch when no explicit alias symbol= is supplied.
    aapl = pd.DataFrame(
        [{"date": "2025-01-02", "close": 150.0, "adjusted_close": 150.0, "volume": 1000, "currency": "USD", "provider_symbol": "AAPL"}]
    )
    msft = pd.DataFrame(
        [{"date": "2025-01-02", "close": 150.0, "adjusted_close": 150.0, "volume": 1000, "currency": "USD", "provider_symbol": "MSFT"}]
    )
    sym_report = build_discrepancy_report(aapl, msft, primary_name="primary", secondary_name="secondary")
    assert any(d.field == "provider_symbol" for d in sym_report.discrepancies)
    assert sym_report.quality_cap < 1.0


# --- N09: validate_prices currency consistency, GBp/GBP, whitespace, dup clash


def test_n09_validate_prices_blocks_mixed_currency_gbp_whitespace_and_dup_currency_conflict() -> None:
    days = pd.bdate_range("2025-01-02", periods=5)
    base = [
        {
            "date": d.date(),
            "etf_id": "AZN",
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "adjusted_close": 100.0,
            "volume": 1000.0,
            "currency": "GBP",
        }
        for d in days
    ]

    # 1. Mixed GBP / GBp within one instrument must block.
    mixed_gbp = [dict(r) for r in base]
    mixed_gbp[-1]["currency"] = "GBp"
    rep_gbp = validate_prices(pd.DataFrame(mixed_gbp), as_of_date=days[-1].date(), min_history_days=3, with_metadata=False)
    assert any(i.severity == "block" and i.code == "mixed_currency" for i in rep_gbp.issues)

    # 2. Mixed EUR / USD within one instrument must block.
    mixed_eur = [dict(r, currency="EUR") for r in base]
    mixed_eur[-1]["currency"] = "USD"
    rep_eur = validate_prices(pd.DataFrame(mixed_eur), as_of_date=days[-1].date(), min_history_days=3, with_metadata=False)
    assert any(i.severity == "block" and i.code == "mixed_currency" for i in rep_eur.issues)

    # 3. Whitespace-only currency must block as missing_currency.
    ws_cur = [dict(r) for r in base]
    ws_cur[0]["currency"] = "   "
    rep_ws = validate_prices(pd.DataFrame(ws_cur), as_of_date=days[-1].date(), min_history_days=3, with_metadata=False)
    assert any(i.severity == "block" and i.code == "missing_currency" for i in rep_ws.issues)

    # 4. Duplicate (etf_id, date) with identical prices but conflicting currency must block.
    dup_conflict = [dict(r) for r in base]
    dup_conflict.append(dict(base[0], currency="GBp"))
    rep_dup = validate_prices(pd.DataFrame(dup_conflict), as_of_date=days[-1].date(), min_history_days=3, with_metadata=False)
    assert any(i.severity == "block" and i.code == "conflicting_duplicate_rows" for i in rep_dup.issues)

    # 5. Positive control: clean single-currency GBP passes without currency/dup blocks.
    rep_ok = validate_prices(pd.DataFrame(base), as_of_date=days[-1].date(), min_history_days=3, with_metadata=False)
    assert not any(i.code in {"mixed_currency", "missing_currency", "conflicting_duplicate_rows"} for i in rep_ok.issues)


# --- N10: Cross-provider split dedup, intraday period_end, minor currency ----


def test_n10_split_factor_dedups_providers_includes_intraday_end_and_rejects_minor_currency() -> None:
    sha = "a" * 64
    coverage = CorporateActionCoverage(
        instrument_id="AAPL",
        coverage_through="2024-12-31T23:59:59Z",
        published_at="2025-01-05T00:00:00Z",
        retrieved_at="2025-01-05T00:00:00Z",
        known_at="2025-01-05T00:00:00Z",
        revision=1,
        source="sec_edgar",
        source_id="cov:1",
        source_checksum=sha,
    )
    # Two providers reporting the exact same 2:1 split with distinct action_ids must reconcile to 2.0, NOT 4.0.
    a1 = CorporateAction(
        action_id="sec:AAPL:2024-06-10",
        instrument_id="AAPL",
        action_type="split",
        announced_at="2024-05-01T00:00:00Z",
        effective_at="2024-06-10T00:00:00Z",
        ex_date="2024-06-10",
        payable_at=None,
        known_at="2024-06-10T00:00:00Z",
        revision=1,
        source="sec_edgar",
        source_id="sec:1",
        source_checksum=sha,
        ratio=2.0,
    )
    a2 = CorporateAction(
        action_id="yfinance:AAPL:2024-06-10",
        instrument_id="AAPL",
        action_type="split",
        announced_at="2024-05-01T00:00:00Z",
        effective_at="2024-06-10T00:00:00Z",
        ex_date="2024-06-10",
        payable_at=None,
        known_at="2024-06-10T00:00:00Z",
        revision=1,
        source="yfinance",
        source_id="yf:1",
        source_checksum=sha,
        ratio=2.0,
    )
    res = _split_factor(
        [a1, a2],
        coverage,
        instrument_id="AAPL",
        previous_end="2023-12-31",
        period_end="2024-12-31",
        decision_time=pd.Timestamp("2025-02-01T00:00:00Z"),
    )
    assert res["status"] == "available"
    assert res["split_factor"] == pytest.approx(2.0)

    # Intraday split on period_end with ex_date=None must NOT be omitted when period_end is date-only.
    intraday = CorporateAction(
        action_id="sec:AAPL:2024-12-31",
        instrument_id="AAPL",
        action_type="split",
        announced_at="2024-12-01T00:00:00Z",
        effective_at="2024-12-31T09:30:00Z",
        ex_date=None,
        payable_at=None,
        known_at="2024-12-31T09:30:00Z",
        revision=1,
        source="sec_edgar",
        source_id="sec:2",
        source_checksum=sha,
        ratio=2.0,
    )
    res_intra = _split_factor(
        [intraday],
        coverage,
        instrument_id="AAPL",
        previous_end="2023-12-31",
        period_end="2024-12-31",
        decision_time=pd.Timestamp("2025-02-01T00:00:00Z"),
    )
    assert res_intra["status"] == "available"
    assert res_intra["split_factor"] == pytest.approx(2.0)

    # Minor-unit currency codes must NEVER be silently uppercased to major ISO codes (100x dividend/price error).
    assert _currency_text("GBp") is None
    assert _currency_text("GBX") is None
    assert _currency_text("GBP") == "GBP"
    with pytest.raises(MarketAdjustmentError, match="minor-unit"):
        CorporateAction(
            action_id="div:AZN:2024-06-10",
            instrument_id="AZN",
            action_type="cash_dividend",
            announced_at="2024-05-01T00:00:00Z",
            effective_at="2024-06-10T00:00:00Z",
            ex_date="2024-06-10",
            payable_at="2024-06-20T00:00:00Z",
            known_at="2024-06-10T00:00:00Z",
            revision=1,
            source="yfinance",
            source_id="yf:div",
            source_checksum=sha,
            amount=50.0,
            currency="GBp",
        )
    # Prices in GBp vs cash dividend in GBP must block total-return adjustment, NOT merge as matching GBP!
    div_gbp = CorporateAction(
        action_id="div:AZN:2024-06-10:major",
        instrument_id="AZN",
        action_type="cash_dividend",
        announced_at="2024-05-01T00:00:00Z",
        effective_at="2024-06-10T00:00:00Z",
        ex_date="2024-06-10",
        payable_at="2024-06-20T00:00:00Z",
        known_at="2024-06-10T00:00:00Z",
        revision=1,
        source="sec_edgar",
        source_id="sec:div",
        source_checksum=sha,
        amount=1.0,
        currency="GBP",
    )
    px = pd.DataFrame(
        [
            {"date": "2024-06-07", "close": 10000.0, "currency": "GBp"},
            {"date": "2024-06-10", "close": 9900.0, "currency": "GBp"},
        ]
    )
    adj = apply_total_return_adjustments(px, [div_gbp])
    assert adj.status != "available"
    assert any("currency" in w for w in adj.warnings)
