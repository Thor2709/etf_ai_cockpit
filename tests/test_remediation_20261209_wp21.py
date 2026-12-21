"""Remediation 2026-12-09, WP21: data-layer tests (T-K02, T-K04b, T-K05b)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_cockpit.data.market_adjustments import (
    CorporateAction,
    FXObservation,
    apply_total_return_adjustments,
    derive_fx_cross,
    reconcile_adjustments,
)
from etf_cockpit.core.config import load_config
from etf_cockpit.data import import_pipeline, stock_fundamentals as store, yfinance_provider
from etf_cockpit.data.statement_normalisation import _latest_per_period
from etf_cockpit.data.validation import validate_holdings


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


# --- T-K02 (AUD-012.a, AUD-012.c) -------------------------------------------------------------


def _cash_action(provider: str, action_id: str, kind: str, amount: float | None = None, ratio: float | None = None):
    return CorporateAction(
        action_id=action_id,
        instrument_id="US-ETF-001",
        action_type=kind,
        announced_at="2023-12-15T00:00:00Z",
        effective_at="2024-01-10T00:00:00Z",
        ex_date="2024-01-10",
        payable_at="2024-01-20",
        known_at="2024-01-02T00:00:00Z",
        revision=1,
        source=provider,
        source_id=f"{provider}:{action_id}",
        source_checksum=f"sha256:{provider}:{action_id}",
        amount=amount,
        ratio=ratio,
        currency="USD" if amount is not None else None,
    )


_K02_DAYS = ["2024-01-09", "2024-01-10"]


def _k02_prices(closes: list[float]) -> pd.DataFrame:
    return pd.DataFrame({"date": _K02_DAYS, "close": closes, "currency": "USD"})


def test_k02_1_one_dividend_from_two_providers_counts_once() -> None:
    result = apply_total_return_adjustments(
        _k02_prices([100.0, 100.0]),
        (_cash_action("provider:a", "a:1", "dividend", 1.0), _cash_action("provider:b", "b:9", "dividend", 1.0)),
    )

    assert result.status == "available"
    assert result.income_return == pytest.approx(0.01, rel=1e-12, abs=1e-12)


def test_k02_2_equal_claim_lists_give_two_events_and_unequal_lists_quarantine() -> None:
    agree = apply_total_return_adjustments(
        _k02_prices([100.0, 100.0]),
        (
            _cash_action("provider:a", "a:1", "dividend", 0.5),
            _cash_action("provider:a", "a:2", "dividend", 2.0),
            _cash_action("provider:b", "b:1", "dividend", 0.5),
            _cash_action("provider:b", "b:2", "dividend", 2.0),
        ),
    )
    assert agree.status == "available"
    assert agree.income_return == pytest.approx(0.025, rel=1e-12, abs=1e-12)

    differ = apply_total_return_adjustments(
        _k02_prices([100.0, 100.0]),
        (
            _cash_action("provider:a", "a:1", "dividend", 0.5),
            _cash_action("provider:a", "a:2", "dividend", 2.0),
            _cash_action("provider:b", "b:1", "dividend", 2.5),
        ),
    )
    # The spec names the status `conflict`; the code has no such status, a conflict is `quarantined`.
    assert differ.status == "quarantined"
    assert differ.income_return is None
    assert differ.total_return is None
    assert any(item.startswith("quarantined_action:") for item in differ.warnings)


def test_k02_3_a_dividend_is_per_post_split_share_in_the_frame_the_chain_index_and_the_income() -> None:
    result = apply_total_return_adjustments(
        _k02_prices([100.0, 55.0]),
        (_cash_action("provider:a", "a:s", "split", ratio=2.0), _cash_action("provider:a", "a:1", "dividend", 1.0)),
    )

    assert result.status == "available"
    assert result.price_return == pytest.approx(0.10, rel=1e-12, abs=1e-12)
    assert result.income_return == pytest.approx(0.02, rel=1e-12, abs=1e-12)
    assert result.total_return == pytest.approx(0.12, rel=1e-12, abs=1e-12)
    assert result.frame.loc[1, "local_total_return"] == pytest.approx(0.12, rel=1e-12, abs=1e-12)
    assert result.frame.loc[1, "total_return_index"] == pytest.approx(112.0, rel=1e-12, abs=1e-12)
    assert reconcile_adjustments(result).available


def test_k02_3_the_undated_path_with_a_split_and_cash_withholds_total_and_income() -> None:
    result = apply_total_return_adjustments(
        prices=(100.0, 55.0),
        actions=(_cash_action("provider:a", "a:s", "split", ratio=2.0), _cash_action("provider:a", "a:1", "dividend", 1.0)),
    )

    assert result.price_return == pytest.approx(0.10, rel=1e-12, abs=1e-12)
    assert result.income_return is None
    assert result.total_return is None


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

_DECISION = datetime(2026, 3, 2, 12, 0, tzinfo=timezone.utc)


def _canonical_fx(*rows: tuple[str, str, float, str]) -> pd.DataFrame:
    return pd.DataFrame(
        [{"pair": pair, "date": day, "rate": rate, "known_at": known, "_canonical_fx": True} for pair, day, rate, known in rows]
    )


def test_k04_2_canonical_rows_answer_the_inverse_and_the_eur_cross() -> None:
    fx = _canonical_fx(
        ("EURUSD", "2026-02-27", 1.25, "2026-02-27T15:00:00Z"),
        ("EURNOK", "2026-02-27", 11.0, "2026-02-27T15:00:00Z"),
    )
    on = date(2026, 2, 27)

    assert store.fx_rate("USDEUR", on, fx, decision_time=_DECISION)[0] == pytest.approx(0.8, rel=1e-12, abs=1e-12)
    assert store.fx_rate("USDNOK", on, fx, decision_time=_DECISION)[0] == pytest.approx(8.8, rel=1e-12, abs=1e-12)
    assert store.fx_rate("EURUSD", on, fx, decision_time=_DECISION)[0] == pytest.approx(1.25, rel=1e-12, abs=1e-12)
    # No cross from two legs of different dates, and none without a decision time.
    split = _canonical_fx(
        ("EURUSD", "2026-02-27", 1.25, "2026-02-27T15:00:00Z"),
        ("EURNOK", "2026-02-26", 11.0, "2026-02-26T15:00:00Z"),
    )
    assert store.fx_rate("USDNOK", on, split, decision_time=_DECISION) == (None, None)
    assert store.fx_rate("USDNOK", on, fx) == (None, None)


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


def test_k05_5_a_rollback_keeps_the_stamps_of_the_restored_bars(tmp_path, monkeypatch) -> None:
    from etf_cockpit.data.duckdb_store import load_prices
    from etf_cockpit.data.providers import ProviderResult

    def bars(closes: tuple[float, ...]) -> pd.DataFrame:
        days = [date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 5)]
        return pd.DataFrame({
            "date": days, "etf_id": "AAA", "open": closes, "high": closes, "low": closes, "close": closes,
            "adjusted_close": closes, "volume": 1000.0, "currency": "USD", "source": "test", "is_adjusted": True,
        })

    def commit_at(at: datetime, closes: tuple[float, ...]) -> None:
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return at

        monkeypatch.setattr(import_pipeline, "datetime", Clock)
        import_pipeline.commit_price_import(ProviderResult("test", "prices", "ok", "t", bars(closes)), **paths)

    retrieved = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
    store = tmp_path / "validated" / "prices.parquet"
    paths = {"clean_path": tmp_path / "clean" / "prices.parquet", "compatibility_path": store,
             "raw_dir": tmp_path / "raw", "snapshots_dir": tmp_path / "snapshots"}
    commit_at(retrieved, (100.0, 101.0, 102.0))
    restored = load_prices(store)
    commit_at(datetime(2026, 2, 1, tzinfo=timezone.utc), (100.0, 101.0, 105.0))

    import_pipeline.rollback_latest_price_import(
        clean_path=paths["clean_path"], compatibility_path=store, snapshots_dir=paths["snapshots_dir"]
    )

    stored = load_prices(store)
    assert stored["close"].tolist() == [100.0, 101.0, 102.0]
    assert stored["available_at"].map(pd.Timestamp).tolist() == restored["available_at"].map(pd.Timestamp).tolist()
    assert stored["available_at"].map(pd.Timestamp).max() <= pd.Timestamp(retrieved)


def _holdings_fx_check(currency: str, price: float, value_eur: float, rates: list[tuple[str, str, float]]):
    holdings = pd.DataFrame(
        [{"as_of_date": "2026-06-26", "etf_id": "VWCE", "units": 100, "market_price": price, "market_value_eur": value_eur,
          "current_weight": 0.10, "currency": currency, "source": "test"}]
    )
    fx = pd.DataFrame(
        [{"as_of_date": "2026-06-25", "base_currency": base, "quote_currency": quote, "pair": f"{base}/{quote}", "rate": rate,
          "source": "test", "ingested_at": "2026-06-25T18:00:00Z"} for base, quote, rate in rates]
    )
    report = validate_holdings(load_config(), holdings, as_of_date=date(2026, 6, 26), fx_rates=fx)
    return {issue.code for issue in report.issues}


def test_k04_3_a_holding_in_minor_units_reconciles_through_the_canonical_resolver() -> None:
    # T-K04c (AUD-014.c): 100 units at 250 GBp, GBP/EUR 1.17 -> 292.50 EUR (O-K04-1); the price in pence needs the factor 0.01.
    gbp_eur = [("GBP", "EUR", 1.17)]
    assert not {"holding_fx_value_mismatch", "missing_fx_rate"} & _holdings_fx_check("GBp", 250.0, 292.50, gbp_eur)
    # The same holding with the value of a price in pounds (29250) is a mismatch: the factor is applied.
    assert "holding_fx_value_mismatch" in _holdings_fx_check("GBp", 250.0, 29250.0, gbp_eur)
    # Only the inverse pair EUR/GBP is stored: the resolver crosses it.
    assert not {"holding_fx_value_mismatch", "missing_fx_rate"} & _holdings_fx_check("GBp", 250.0, 292.50, [("EUR", "GBP", 1 / 1.17)])
    # A major currency with a direct pair is as before.
    assert not {"holding_fx_value_mismatch", "missing_fx_rate"} & _holdings_fx_check("GBP", 2.5, 292.50, gbp_eur)
