"""Remediation 2026-12-09, WP21: data-layer tests (T-K02, T-K04b, T-K05b)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_cockpit.data.market_adjustments import (
    FXObservation,
    apply_total_return_adjustments,
    derive_fx_cross,
)
from etf_cockpit.data import import_pipeline, stock_fundamentals as store, yfinance_provider
from etf_cockpit.data.statement_normalisation import _latest_per_period


def _fx(observation_id: str, authority: str, instant: str, rate: str) -> FXObservation:
    return FXObservation(
        observation_id=observation_id,
        base_currency="USD",
        quote_currency="EUR",
        rate=Decimal(rate),
        valid_at=instant,
        published_at=instant,
        retrieved_at=instant,
        known_at=instant,
        revision=1,
        source=f"fixture:{authority}",
        source_id=f"fixture:{authority}:{observation_id}",
        source_checksum=f"sha256:{observation_id}",
        authority=authority,
    )


def test_k02_4_official_quote_wins_over_a_later_provider_quote_of_the_same_day() -> None:
    result = derive_fx_cross(
        [
            _fx("official", "official", "2024-01-10T16:00:00Z", "1.10"),
            _fx("provider", "provider", "2024-01-10T16:00:01Z", "1.20"),
        ],
        "USD",
        "EUR",
        "2024-01-10T18:00:00Z",
    )

    assert result.available
    assert result.rate == pytest.approx(1.10, rel=1e-12, abs=1e-12)


def test_k02_5_docstring_names_the_price_only_column() -> None:
    assert "price_adjusted_close" in (apply_total_return_adjustments.__doc__ or "")


# --- T-K04b ----------------------------------------------------------------------------------

def _period_row(**values: object) -> pd.DataFrame:
    row = {
        "instrument_id": "T", "period_end": "2025-12-31", "period_type": "FY", "currency": "USD",
        "source": "yfinance", "known_at": "2026-02-15", "available_at": "2026-02-15", **values,
    }
    return pd.DataFrame([row])


def test_k04_4_a_missing_value_with_a_currency_entry_reads_currency_mismatch() -> None:
    frame = _period_row(net_income_parent=100.0, revenue=float("nan"), revenue_currency="currency_mismatch")
    period = store.periods_for("T", frame, ["yfinance"])[0]

    assert period.values["__currency_revenue"] == "currency_mismatch"


@pytest.mark.parametrize("minority_interest, blocked", [(5.0, True), (-5.0, True), (0.0, False)])
def test_k04_5_a_nonzero_minority_interest_blocks_unverified_parent_income(minority_interest: float, blocked: bool) -> None:
    frame = _period_row(net_income_parent=100.0, minority_interest=minority_interest)
    period = store.periods_for("T", frame, ["yfinance"])[0]

    assert ("net_income_parent" not in period.values) is blocked


# --- T-K05b ----------------------------------------------------------------------------------


def _yahoo_stub(fast_info: object) -> SimpleNamespace:
    frame = pd.DataFrame(
        {"Open": [250.0], "High": [260.0], "Low": [240.0], "Close": [255.0], "Adj Close": [255.0], "Volume": [10.0]},
        index=pd.to_datetime(["2026-10-02"]),
    )
    return SimpleNamespace(download=lambda *args, **kwargs: frame, Ticker=lambda symbol, **kwargs: SimpleNamespace(fast_info=fast_info))


class _FailingFastInfo:
    def __getitem__(self, key: str) -> str:
        raise RuntimeError("fast_info is unavailable")


def test_k05_2_a_failed_minor_unit_lookup_raises_and_writes_no_row(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(yfinance_provider, "_import_yfinance", lambda: _yahoo_stub(_FailingFastInfo()))
    provider = yfinance_provider.YFinanceProvider({}, instrument_metadata={"ABC": {"currency": "GBP"}})

    with pytest.raises(ValueError, match="minor"):
        provider._download_one(symbol="ABC.L", etf_id="ABC", start_date=date(2026, 10, 1), end_date=date(2026, 10, 5))


def test_k05_4_a_missing_filing_date_never_wins_over_a_dated_row() -> None:
    def row(filed: object, value: float) -> dict[str, object]:
        return {
            "instrument_id": "T", "canonical_metric": "revenue", "concept": "Revenues", "unit": "USD", "currency": "USD",
            "period_type": "annual", "period_key": "2025", "dimensions": "", "consolidation_scope": "consolidated",
            "filed": filed, "restatement_kind": "original", "accession": "a", "source_id": "s", "value": value,
        }

    for rows in ([row(None, 1.0), row("2025-02-01", 2.0)], [row("2025-02-01", 2.0), row(None, 1.0)]):
        assert _latest_per_period(pd.DataFrame(rows))["value"].tolist() == [2.0]


def test_k05_5_a_rollback_keeps_the_stamps_of_the_restored_bars(tmp_path) -> None:
    def bars(closes: tuple[float, ...]) -> pd.DataFrame:
        days = [date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 5)]
        return pd.DataFrame({
            "date": days, "etf_id": "AAA", "open": closes, "high": closes, "low": closes, "close": closes,
            "adjusted_close": closes, "volume": 1000.0, "currency": "USD", "source": "test", "is_adjusted": True,
        })

    retrieved = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
    restored = import_pipeline.stamp_price_availability(None, bars((100.0, 101.0, 102.0)), retrieved_at=retrieved)
    current = import_pipeline.stamp_price_availability(restored, bars((100.0, 101.0, 105.0)), retrieved_at=datetime(2026, 2, 1, tzinfo=timezone.utc))
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    restored.to_parquet(snapshots / "001_previous_prices.parquet", index=False)
    clean = tmp_path / "clean" / "prices.parquet"
    clean.parent.mkdir()
    current.to_parquet(clean, index=False)

    import_pipeline.rollback_latest_price_import(
        clean_path=clean, compatibility_path=tmp_path / "validated" / "prices.parquet", snapshots_dir=snapshots
    )

    stored = pd.read_parquet(clean)
    assert stored["close"].tolist() == [100.0, 101.0, 102.0]
    assert stored["available_at"].map(pd.Timestamp).tolist() == restored["available_at"].map(pd.Timestamp).tolist()
    assert stored["available_at"].map(pd.Timestamp).max() <= pd.Timestamp(retrieved)
