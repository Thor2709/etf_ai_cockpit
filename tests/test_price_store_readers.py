"""Readers of the price store that need only its identity, its existence or one instrument.

Each test builds the store only as the month dataset (``commit_price_import``): no single price file exists.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import shutil
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from etf_cockpit.data import duckdb_store
from etf_cockpit.data.import_pipeline import commit_price_import
from etf_cockpit.data.providers import ProviderResult

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def price_bars(ids, days, *, currency: str = "EUR", volume=None, dividends=None) -> pd.DataFrame:
    rows = []
    for number, etf_id in enumerate(ids):
        for step, day in enumerate(days):
            close = 50.0 + number + 0.1 * step
            rows.append({
                "date": pd.Timestamp(day), "etf_id": etf_id, "open": close, "high": close + 1, "low": close - 1,
                "close": close, "adjusted_close": close * 0.9, "volume": 100.0 + step if volume is None else volume[step],
                "currency": currency, "provider_symbol": etf_id, "source": "yfinance", "is_adjusted": True,
                "dividends": 0.0 if dividends is None else dividends[step], "stock_splits": 0.0, "capital_gains": 0.0,
                "provider": "yfinance", "actions_evidenced": True,
            })
    return pd.DataFrame(rows)


def store_path(root: Path) -> Path:
    return root / "data" / "validated" / "prices" / "prices_daily.parquet"


def commit_store(root: Path, frame: pd.DataFrame):
    """Commit ``frame`` as the month store of ``root``; the single price files are never written."""

    return commit_price_import(
        ProviderResult("yfinance", "prices", "ok", "test", frame),
        clean_path=root / "data" / "clean" / "prices.parquet",
        compatibility_path=store_path(root),
        raw_dir=root / "data" / "raw" / "prices",
        snapshots_dir=root / "data" / "snapshots" / "prices",
    )


def spy_load_prices(monkeypatch, module_name: str) -> list[dict]:
    """Record the keyword arguments of every ``load_prices`` call made through ``module_name``."""

    calls: list[dict] = []
    original = duckdb_store.load_prices

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(module_name, spy, raising=False)
    return calls


# --- core/versioning ---------------------------------------------------------------------------------------------

def test_registry_prices_row_is_the_month_store_digest(tmp_path: Path) -> None:
    from etf_cockpit.core.versioning import build_run_manifest, build_version_registry
    from tests.test_versioning import _fixture_root

    root = _fixture_root(tmp_path)
    days = pd.bdate_range("2026-01-02", periods=5)
    commit = commit_store(root, price_bars(["AAA"], days))
    assert not store_path(root).exists()

    def row(registry: dict) -> dict:
        return next(item for item in registry["records"] if item["artifact_id"] == "dataset:prices")

    first = build_version_registry(root, code_revision="fixture")
    assert row(first)["available"] is True
    assert row(first)["content_hash"] == commit.checksum
    build_run_manifest("run_fixture", ["dataset:prices"], registry=first, root=root)  # a missing dataset raises

    commit_store(root, price_bars(["AAA", "BBB"], days))
    second = build_version_registry(root, code_revision="fixture")
    assert row(second)["content_hash"] != row(first)["content_hash"]
    assert second["registry_signature"] != first["registry_signature"]


# --- data/health -------------------------------------------------------------------------------------------------

def test_health_prices_row_reads_the_manifest_and_only_the_newest_part(tmp_path: Path, monkeypatch) -> None:
    from etf_cockpit.core.config import load_config
    from etf_cockpit.data import health

    days = pd.bdate_range("2025-11-03", "2026-01-30")  # three months
    commit = commit_store(tmp_path, price_bars(["AAA", "BBB"], days))
    reads: list[tuple] = []
    original = pd.read_parquet
    monkeypatch.setattr(health.pd, "read_parquet", lambda *a, **kw: reads.append((a, kw)) or original(*a, **kw))

    report = health.build_data_health(load_config(), tmp_path, as_of_date="2026-02-01")
    row = next(item for item in report.rows if item.dataset == "prices")

    assert row.status is health.DataHealthStatus.HEALTHY
    assert row.row_count == commit.rows == 2 * len(days)
    assert row.checksum == commit.checksum
    assert row.as_of == "2026-01-30"
    assert Path(row.path) == commit.clean_path
    prices_reads = [(a, kw) for a, kw in reads if "prices_daily" in str(a[0])]
    assert len(prices_reads) == 1 and prices_reads[0][1]["columns"] == ["date"]
    assert str(prices_reads[0][0][0]).split("prices_daily")[-1].lstrip("\\/").startswith("2026-01.")


# --- app/state ---------------------------------------------------------------------------------------------------

def test_data_fingerprint_moves_with_a_price_commit(tmp_path: Path, monkeypatch) -> None:
    from etf_cockpit.app import state

    monkeypatch.setattr(state, "ROOT", tmp_path)
    days = pd.bdate_range("2026-01-02", periods=5)
    first = commit_store(tmp_path, price_bars(["AAA"], days))
    old = first.clean_path.stat().st_mtime_ns - 3_600_000_000_000
    os.utime(first.clean_path, ns=(old, old))
    before = state._data_fingerprint()

    commit_store(tmp_path, price_bars(["AAA", "BBB"], days))

    assert state._data_fingerprint() != before


# --- application/mcp_data_views ----------------------------------------------------------------------------------

def test_rollback_preview_reads_the_previous_generation_of_the_store(tmp_path: Path, monkeypatch) -> None:
    from etf_cockpit.application import mcp_data_views
    from etf_cockpit.core.config import load_config

    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", store_path(tmp_path))
    monkeypatch.setattr(mcp_data_views, "_storage_config", lambda root: load_config())
    days = pd.bdate_range("2025-11-03", "2026-01-30")
    commit_store(tmp_path, price_bars(["AAA"], days))
    assert mcp_data_views.rollback_preview() == {
        "available": False, "unavailable_reason": "No previous clean price snapshot is available to roll back.",
    }

    commit_store(tmp_path, price_bars(["AAA", "BBB"], days))
    preview = mcp_data_views.rollback_preview()

    assert preview["available"] is True
    assert preview["rows"] == len(days)  # the first generation: one instrument
    assert preview["snapshot_name"] == "manifest.previous.json"
    assert isinstance(preview["validation_status"], str)


# --- data/import_export ------------------------------------------------------------------------------------------

def test_price_import_commit_returns_the_stamped_store_rows(tmp_path: Path) -> None:
    from etf_cockpit.data.import_export import ImportService, validate_import

    source = tmp_path / "prices.csv"
    pd.DataFrame({"date": ["2026-07-09", "2026-07-10"], "etf_id": ["A", "A"], "adjusted_close": [100.0, 101.0]}).to_csv(
        source, index=False)
    preview = validate_import("prices", source)
    service = ImportService(tmp_path)
    service.register(preview)

    result = service.commit(preview.preview_id)

    assert result.rows == 2 and len(result.frame) == 2
    assert result.destination == duckdb_store.price_manifest_path(store_path(tmp_path))
    assert "known_at" in result.frame.columns  # the stamped rows of the store, not the preview frame


# --- application/valuation_views ---------------------------------------------------------------------------------

def test_valuation_quote_reads_one_instrument_of_the_month_store(tmp_path: Path, monkeypatch) -> None:
    from etf_cockpit.application import ui_facade, valuation_views
    from tests.test_valuation_production import _statement_facts

    days = pd.bdate_range("2025-12-01", "2026-01-06")
    commit_store(tmp_path, pd.concat([price_bars(["ACME"], days, currency="USD"), price_bars(["OTHER"], days, currency="USD")]))
    monkeypatch.setattr(valuation_views, "PRICE_PARQUET", store_path(tmp_path))
    calls = spy_load_prices(monkeypatch, "etf_cockpit.application.valuation_views.load_prices")

    result = ui_facade.load_valuation_market_inputs(
        "ACME", statements=_statement_facts(), decision_time="2026-01-05T16:00:00Z",
    )

    assert result["status"] == "available"
    assert result["price_timestamp"] == "2026-01-02"  # the latest close before the decision day
    assert calls == [{"columns": ["etf_id", "date", "close", "currency"], "etf_ids": ["ACME"], "end": date(2026, 1, 5)}]


# --- application/financial_institution_views --------------------------------------------------------------------

def test_financial_institution_decision_price_reads_one_instrument_of_the_month_store(tmp_path: Path, monkeypatch) -> None:
    from etf_cockpit.application.financial_institution_views import load_financial_institution_projection
    from tests.test_sparebank_onboarding import _universe

    _universe(tmp_path, (("PRICEBANK", "Price Sparebank", "PRICE.OL", "FAKELEI0000000000001"),))
    days = [pd.Timestamp("2025-01-02"), pd.Timestamp("2025-01-03")]
    bars = price_bars(["PRICEBANK"], days, currency="NOK", volume=[12000.0, 16000.0], dividends=[0.0, 2.0])
    commit_store(tmp_path, pd.concat([bars, price_bars(["OTHER"], days, currency="NOK")]))
    calls = spy_load_prices(monkeypatch, "etf_cockpit.data.duckdb_store.load_prices")

    projection = load_financial_institution_projection("PRICEBANK", storage_root=tmp_path, universe_root=tmp_path)

    scorecard = projection["share_class_identity"]["sparebank_analysis"]["scorecard"]
    assert scorecard["axes"]["marketability_implementation"]["rating_10"] is not None  # the store's volume was read
    assert [call["etf_ids"] for call in calls] == [["PRICEBANK"]]


# --- scripts -----------------------------------------------------------------------------------------------------

def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cached_input_check_accepts_a_month_store_and_still_refuses_nothing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    cli = importlib.import_module("run_pipeline_cli")
    commit_store(tmp_path, price_bars(["AAA"], pd.bdate_range("2026-01-02", periods=3)))

    cli.require_cached_inputs(store_path(tmp_path))

    with pytest.raises(ValueError, match="Cached input unavailable"):
        cli.require_cached_inputs(store_path(tmp_path / "elsewhere"))


def test_vwce_anchor_script_reads_the_vwce_rows_of_the_month_store(tmp_path: Path, monkeypatch) -> None:
    from etf_cockpit.application import absolute_merit
    from etf_cockpit.portfolio import benchmark_reference_contract

    commit_store(tmp_path, price_bars(["VWCE", "OTHER"], pd.bdate_range("2026-01-02", periods=3)))
    monkeypatch.setenv("ETF_COCKPIT_ROOT", str(tmp_path))  # the script sets it: restored after the test
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", store_path(tmp_path))
    monkeypatch.setattr(benchmark_reference_contract, "local_benchmark_registry_path", lambda: tmp_path / "registry.json")
    seen: list[pd.DataFrame] = []
    monkeypatch.setattr(absolute_merit, "import_vwce_anchor", lambda prices: seen.append(prices) or tmp_path / "registry.json")
    calls = spy_load_prices(monkeypatch, "etf_cockpit.data.duckdb_store.load_prices")

    assert _script("import_vwce_anchor").main(["--root", str(tmp_path)]) == 0

    assert calls == [{"etf_ids": ["VWCE"]}]
    assert set(seen[0]["etf_id"]) == {"VWCE"}


def test_pit_cost_table_script_reads_the_month_store(tmp_path: Path) -> None:
    from etf_cockpit.core.paths import CONFIG_DIR

    days = pd.bdate_range("2024-01-01", "2024-06-28")
    frame = price_bars(["A", "B"], days, volume=[20_000.0 + 1_000.0 * (step % 5) for step in range(len(days))])
    roots = {name: tmp_path / name for name in ("dataset", "single")}
    for root in roots.values():
        shutil.copytree(CONFIG_DIR, root / "configs")
    commit_store(roots["dataset"], frame)
    store_path(roots["single"]).parent.mkdir(parents=True)
    frame.to_parquet(store_path(roots["single"]))
    script = _script("build_pit_cost_table")

    tables = {}
    for name, root in roots.items():
        manifest = script.build(root, root / "out" / "costs.parquet")
        assert manifest["prices_rows"] == len(frame)
        tables[name] = pd.read_parquet(root / "out" / "costs.parquet")

    assert len(tables["dataset"]) > 0
    pd.testing.assert_frame_equal(tables["dataset"], tables["single"])
    with pytest.raises(FileNotFoundError):
        script.build(tmp_path / "empty", tmp_path / "empty" / "out.parquet")


def test_ecb_cash_table_reads_the_session_dates_of_the_month_store(tmp_path: Path) -> None:
    from etf_cockpit.data.ecb_cash import fetch_overnight_rates
    from tests.test_ecb_cash import _sample

    estr = "".join(
        f"EST.B.EU000A2X2A25.WT,{day.date().isoformat()},3.0\n" for day in pd.bdate_range("2022-12-01", "2025-06-30")
    )
    payloads = {"EON": _sample("eonia"), "EST": f"KEY,TIME_PERIOD,OBS_VALUE\n{estr}".encode()}

    def rates(root: Path) -> None:
        fetch_overnight_rates(root, transport=lambda url: payloads[url.split("/data/")[1][:3]])

    days = pd.bdate_range("2023-01-02", "2023-06-30")
    script = _script("ecb_cash_rates")
    tables = {}
    for name in ("dataset", "single"):
        root = tmp_path / name
        rates(root)
        if name == "dataset":
            commit_store(root, price_bars(["AAA"], days))
        else:
            store_path(root).parent.mkdir(parents=True)
            price_bars(["AAA"], days).to_parquet(store_path(root))
        out = root / "cash.csv"
        assert script.write_cash_table(root, out) > 0
        tables[name] = out.read_text(encoding="utf-8")

    assert tables["dataset"] == tables["single"]
    rates(tmp_path / "no_prices")
    with pytest.raises(FileNotFoundError):
        script.write_cash_table(tmp_path / "no_prices", tmp_path / "x.csv")


def test_score_coverage_report_loads_a_store_that_exists_only_as_a_month_store(tmp_path: Path, monkeypatch) -> None:
    import sys

    from etf_cockpit.core.paths import CONFIG_DIR

    class Stop(BaseException):
        """Ends the report right after the prices are loaded."""

    seen: dict[str, object] = {}

    class FakeSignals:
        def __init__(self, config) -> None:
            pass

        def generate_signals(self, as_of_date=None):
            seen["as_of"] = as_of_date
            raise Stop

    days = pd.bdate_range("2026-01-02", periods=5)
    shutil.copytree(CONFIG_DIR, tmp_path / "configs")
    commit_store(tmp_path, price_bars(["VWCE"], days))
    monkeypatch.setenv("ETF_COCKPIT_ROOT", str(tmp_path))  # the script sets it: restored after the test
    monkeypatch.setattr(duckdb_store, "PRICE_PARQUET", store_path(tmp_path))
    monkeypatch.setattr("etf_cockpit.application.signal_service.SignalService", FakeSignals)
    monkeypatch.setattr(sys, "argv", ["score_coverage_report", "--root", str(tmp_path)])

    with pytest.raises(Stop):
        _script("score_coverage_report").main()

    assert seen["as_of"] == days[-1].date()
