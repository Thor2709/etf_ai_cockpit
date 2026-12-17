"""Readiness-gate fixes of 2026-12-16 (research: GATE-90-RESEARCH-20261216)."""

from __future__ import annotations

import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

import etf_cockpit.application.feature_service as feature_service
from etf_cockpit.core.config import load_config

AS_OF = date(2026, 12, 11)
WINDOW = {"start_date": "2025-12-11", "end_date": "2026-12-11", "decision_time": "2026-12-11T23:59:59+00:00"}


# --- fix 1 (T-A01): rolling features get warm-up history before the declared window -----------------------------------


def _thin_etf() -> pd.DataFrame:
    """600 sessions; a peak of 200 before the window start, then 150 inside it (fewer than 200 rows in the window)."""

    dates = pd.bdate_range(end="2026-12-11", periods=600)
    closes = np.where(dates < pd.Timestamp("2025-12-11"), np.linspace(100.0, 200.0, len(dates)), 150.0)
    inside = dates >= pd.Timestamp("2025-12-11")
    closes[inside] = np.linspace(140.0, 160.0, int(inside.sum()))
    keep = ~inside | (np.arange(len(dates)) % 2 == 0)  # thin trading: every other session inside the window
    return pd.DataFrame({
        "date": dates[keep], "etf_id": "VWCE", "adjusted_close": closes[keep], "close": closes[keep],
        "volume": 1000.0, "currency": "EUR", "source": "yfinance",
    })


def test_fix1_thin_etf_gets_200_session_trend_from_warm_up_rows(monkeypatch) -> None:
    prices = _thin_etf()
    monkeypatch.setattr(feature_service, "_calculation_window", lambda *_: dict(WINDOW))
    service = feature_service.FeatureService(load_config(), fx_rates=pd.DataFrame())
    features = service.compute_features(AS_OF, prices, publish=False)

    assert pd.to_datetime(features["date"]).min() >= pd.Timestamp(WINDOW["start_date"])  # warm-up rows are not output
    latest = features.loc[pd.to_datetime(features["date"]).idxmax()]
    closes = prices["adjusted_close"].to_numpy()
    assert latest["sma_200"] == pytest.approx(closes[-200:].mean())
    assert latest["trend_200"] == 1.0 and np.isfinite(latest["momentum_180d"])
    # path-dependent features keep the declared window: the running peak is 160 (inside), not 200 (warm-up)
    assert latest["drawdown_current"] == pytest.approx(0.0)
    inside = prices[pd.to_datetime(prices["date"]) >= pd.Timestamp(WINDOW["start_date"])]
    first = features.loc[pd.to_datetime(features["date"]).idxmin()]
    assert first["drawdown_current"] == pytest.approx(0.0) and np.isnan(first["ewma_vol_ann"])
    assert len(features) == len(inside)
    # the feature cache is bound to the warm-up rows, so the signal service's check matches it
    warm = feature_service._feature_window(WINDOW)
    assert features.attrs["price_binding"] == feature_service._price_snapshot_binding(prices, calculation_window=warm)


# --- fix 2 (T-J08c): the earnings window accepts net income to common -------------------------------------------------


def test_fix2_filer_with_only_income_to_common_gets_earnings_yield_and_pe() -> None:
    from tests.test_stock_evidence import _evidence, _period

    periods = []
    for year in (2022, 2023, 2024, 2025):
        period = _period(year)
        values = dict(period.values)
        values["net_income_common"] = values.pop("net_income_parent")  # e.g. only NetIncomeLossAvailableToCommonStockholdersBasic
        periods.append(type(period)(period.period_end, period.period_type, period.known_at, period.currency, period.source,
                                    values, field_sources=period.field_sources))
    ev = _evidence(periods)
    common = 100.0 * 1.1**3
    assert ev.metrics["earnings_yield"].value == pytest.approx(common / 500.0)
    assert ev.metrics["pe"].value == pytest.approx(500.0 / common)
    # a period with neither figure still has no earnings window
    periods[-1] = type(periods[-1])(periods[-1].period_end, "FY", periods[-1].known_at, "EUR", "sec_edgar",
                                    {k: v for k, v in periods[-1].values.items() if k != "net_income_common"},
                                    field_sources=periods[-1].field_sources)
    assert _evidence(periods).metrics["earnings_yield"].value is None


# --- fix 3 (T-A16d, OD-9): banks, insurers and lenders score on their configured metric sets ---------------------------

_VALUE_SET = ["earnings_yield", "ptbv", "pe_history_percentile", "pe_vs_peers_discount", "dividend_yield"]


@pytest.mark.parametrize("industry, quality", [
    ("Banks - Regional", ["roe", "rote", "credit_cost", "nii_to_assets"]),
    ("Insurance - Life", ["roe", "rote", "combined_ratio", "revenue_cagr"]),
    ("Credit Services", ["roe", "rote", "revenue_cagr", "credit_cost"]),
])
def test_fix3_shipped_sets_route_banks_insurers_and_lenders(industry: str, quality: list[str]) -> None:
    from etf_cockpit.analysis.stock_universe import FINANCIAL_SET_NOT_BUILT, financial_route_reason
    from tests.test_stock_metrics_20261123 import CONFIG, _build

    assert financial_route_reason("Financial Services", industry) is None
    assert financial_route_reason("Financial Services", industry, {}) == FINANCIAL_SET_NOT_BUILT  # no set: fails closed
    components = _build("Financial Services", industry, config=CONFIG).components
    assert [item.key for item in components["stock_value"].inputs] == _VALUE_SET
    assert [item.key for item in components["stock_quality"].inputs] == quality


def test_fix3_a_financial_industry_without_a_set_still_fails_closed() -> None:
    from etf_cockpit.analysis.stock_universe import FINANCIAL_SET_NOT_BUILT, financial_route_reason

    assert financial_route_reason("Financial Services", "Shell Companies") == FINANCIAL_SET_NOT_BUILT


# --- fix 4: filed weighted diluted shares when no usable cover-page count exists -----------------------------------------


def _without_cover_count(years):
    from tests.test_stock_evidence import _period

    periods = []
    for year in years:
        period = _period(year)
        values = {k: v for k, v in period.values.items() if k != "shares_outstanding"}
        values["shares_diluted"] = 10.0
        periods.append(type(period)(period.period_end, "FY", period.known_at, period.currency, period.source, values))
    return periods


def test_fix4_filer_without_cover_count_gets_market_cap_from_diluted_shares() -> None:
    from datetime import datetime, timezone

    from tests.test_stock_evidence import _evidence, _market

    checked = _market(shares_fallback=10.5, shares_fallback_known_at=datetime(2026, 10, 8, tzinfo=timezone.utc))
    ev = _evidence(_without_cover_count((2022, 2023, 2024, 2025)), checked)
    assert ev.metrics["market_cap"].value == pytest.approx(500.0)
    assert "diluted" in str(ev.metrics["market_cap"].source)
    # the latest diluted count was published more than 400 days before the decision: no market cap
    assert _evidence(_without_cover_count((2022, 2023, 2024)), checked).metrics["market_cap"].value is None
    # a one-class provider count far from the all-class diluted count: blocked without a provider market cap ...
    far = _market(shares_fallback=5.0, shares_fallback_known_at=datetime(2026, 10, 8, tzinfo=timezone.utc))
    assert _evidence(_without_cover_count((2022, 2023, 2024, 2025)), far).metrics["market_cap"].value is None
    # ... and checked against the provider market cap when one is known (multi-class filers)
    capped = _market(shares_fallback=5.0, shares_fallback_known_at=datetime(2026, 10, 8, tzinfo=timezone.utc), market_cap_provider=520.0)
    assert _evidence(_without_cover_count((2022, 2023, 2024, 2025)), capped).metrics["market_cap"].value == pytest.approx(500.0)
    wrong = _market(shares_fallback=5.0, shares_fallback_known_at=datetime(2026, 10, 8, tzinfo=timezone.utc), market_cap_provider=250.0)
    assert _evidence(_without_cover_count((2022, 2023, 2024, 2025)), wrong).metrics["market_cap"].value is None


# --- fix 5 (T-A01 claims, OD-9): balance-sheet face proof -------------------------------------------------------------


def _without_liabilities(years, **face):
    from tests.test_stock_evidence import _period

    periods = []
    for year in years:
        period = _period(year, minority_interest=0.0)
        values = {k: v for k, v in period.values.items() if k != "total_liabilities"}
        values.update(face)
        periods.append(type(period)(period.period_end, "FY", period.known_at, period.currency, period.source, values,
                                    field_sources=period.field_sources))
    return periods


def test_fix5_face_zeros_prove_the_claims_when_total_liabilities_are_missing() -> None:
    from tests.test_stock_evidence import _evidence

    proven = _evidence(_without_liabilities((2022, 2023, 2024, 2025), temporary_equity=0.0))
    ni = 100.0 * 1.1**3
    assert proven.metrics["earnings_yield"].value == pytest.approx(ni / 500.0)
    assert proven.metrics["ev"].value == pytest.approx(500.0 + 200.0)  # market cap + net debt; no claim outside parent equity
    # without the explicit zero temporary equity nothing proves the claims: fail closed as before
    unproven = _evidence(_without_liabilities((2022, 2023, 2024, 2025)))
    assert unproven.metrics["earnings_yield"].value is None and unproven.metrics["ev"].value is None
    # a reported temporary equity is a claim outside parent equity
    claim = _evidence(_without_liabilities((2022, 2023, 2024, 2025), temporary_equity=40.0))
    assert claim.metrics["ev"].value == pytest.approx(740.0)


def _linkbase(role: str, *concepts: str, prefix: str = "link:") -> bytes:
    locs = "".join(f'<{prefix}loc xlink:type="locator" xlink:href="abc-20250930.xsd#{c}" xlink:label="l{i}"/>' for i, c in enumerate(concepts))
    return (f'<?xml version="1.0"?><{prefix}linkbase><{prefix}presentationLink xlink:type="extended" xlink:role="{role}">'
            f'{locs}</{prefix}presentationLink></{prefix}linkbase>').encode()


def _face_oracle(document: bytes) -> tuple[bool, bool, bool, bool]:
    """The Python regex form of the compiled parser (research sim/face.py, any element prefix)."""

    import re

    text = document.decode("utf-8", "replace")
    pattern = r'<(?:[\w.-]+:)?presentationLink\b[^>]*?\brole="([^"]+)"[^>]*>(.*?)</(?:[\w.-]+:)?presentationLink>'
    for role, body in re.findall(pattern, text, re.S):
        if re.search("balancesheet|financialposition|statementofcondition|statementsofcondition|financialcondition",
                     role.replace("_", "").lower()) and not re.search("parenthetical|details|tables|policies", role.lower()):
            concepts = [c.split("_", 1)[-1] for c in re.findall(r'href="[^"#]*#([^"]+)"', body)]
            concepts = [c for c in concepts if not c.endswith("Abstract")]
            if not {"Assets", "LiabilitiesAndStockholdersEquity"} & set(concepts):
                continue
            return (True, any(re.search("temporaryequity|redeemable|mezzanine", c, re.I) for c in concepts),
                    any(re.search("preferred", c, re.I) for c in concepts),
                    any(re.search("minorityinterest|noncontrolling", c, re.I) for c in concepts))
    return (False, False, False, False)


_FACES = [
    _linkbase("http://abc.com/role/CONSOLIDATEDBALANCESHEETS", "us-gaap_LiabilitiesAndStockholdersEquity", "us-gaap_StockholdersEquity"),
    _linkbase("http://abc.com/role/Consolidated_Balance_Sheets", "us-gaap_PreferredStockValue", "us-gaap_MinorityInterest", "us-gaap_Assets", prefix=""),
    _linkbase("http://abc.com/role/StatementOfFinancialPosition", "us-gaap_RedeemableNoncontrollingInterestEquityCarryingAmount", "us-gaap_Assets"),
    _linkbase("http://abc.com/role/BalanceSheetParenthetical", "us-gaap_PreferredStockSharesAuthorized"),
    _linkbase("http://abc.com/role/IncomeStatement", "us-gaap_Revenues"),
    _linkbase("http://abc.com/role/BalanceSheet", "us-gaap_TemporaryEquityAbstract", "us-gaap_Assets"),
    b"<xs:schema><xs:annotation><xs:appinfo>"
    + _linkbase("http://abc.com/role/StatementOfCondition", "abc_MezzanineCapital", "us-gaap_Assets")[21:] + b"</xs:appinfo></xs:annotation></xs:schema>",
]


def test_fix5_compiled_face_parser_matches_the_python_oracle() -> None:
    import etf_kernels

    flags = etf_kernels.balance_sheet_face(_FACES)
    assert flags == [_face_oracle(document) for document in _FACES]
    assert flags == [(True, False, False, False), (True, False, True, True), (True, True, False, True), (False, False, False, False),
                     (False, False, False, False), (True, False, False, False), (True, True, False, False)]


def _sec_row(period_end: str, period_type: str = "Q", **values: float) -> dict:
    return {"instrument_id": "AMD", "period_end": period_end, "period_type": period_type, "fiscal_year": 2026, "currency": "USD",
            "source": "sec_edgar", "source_ref": "sec_edgar:CIK0000002488", "known_at": "2026-11-04", **values}


def test_fix5_face_rows_state_zeros_only_for_unstated_claims() -> None:
    from etf_cockpit.data.sec_balance_face import FACE_REF, face_rows

    rows = [_sec_row("2026-09-26", preferred_equity=0.0)]
    [row] = face_rows(rows, "0000002488-26-000050", "2026-09-26", "2026-11-04", (True, False, False, False))
    assert row["source_ref"] == FACE_REF + "0000002488-26-000050" and row["currency"] == "USD" and row["known_at"] == "2026-11-04"
    assert row["temporary_equity"] == 0.0 and row["minority_interest"] == 0.0 and "preferred_equity" not in row  # stated: not overridden
    assert face_rows(rows, "x", "2026-09-26", "2026-11-04", (True, True, False, True)) == []  # the face shows both claims
    assert face_rows(rows, "x", "2026-09-26", "2026-11-04", (False, False, False, False)) == []  # no face found: no proof
    assert face_rows(rows, "x", "2026-06-27", "2026-08-05", (True, False, False, False)) == []  # no stored period to join
    # a 10-K face is the balance of the fiscal year and of its fourth quarter
    year_end = [_sec_row("2025-12-27", "FY"), _sec_row("2025-12-27", "Q")]
    assert [r["period_type"] for r in face_rows(year_end, "k", "2025-12-27", "2026-02-04", (True, False, False, False))] == ["FY", "Q"]


def test_fix5_refresh_reads_each_filing_once_and_proves_the_claims(tmp_path) -> None:
    from types import SimpleNamespace

    from etf_cockpit.data import stock_fundamentals as store
    from etf_cockpit.data.sec_balance_face import refresh_balance_faces

    root = tmp_path
    (root / "data" / "clean").mkdir(parents=True)
    rows = [_sec_row(end, known_at=filed, preferred_equity=0.0, equity_parent=900.0, total_assets=2000.0)
            for end, filed in (("2026-03-28", "2026-05-06"), ("2026-06-27", "2026-08-05"), ("2026-09-26", "2026-11-04"))]
    store._write(store.store_paths(root)["periods"], pd.DataFrame(rows, columns=store.PERIOD_COLUMNS))
    submissions = {"filings": {"recent": {
        "accessionNumber": ["0000002488-26-000050", "0000002488-26-000040", "0000002488-26-000041", "0000002488-26-000030"],
        "form": ["10-Q", "10-Q", "10-Q/A", "8-K"], "reportDate": ["2026-09-26", "2026-06-27", "2026-06-27", ""],
        "filingDate": ["2026-11-04", "2026-08-05", "2026-09-01", "2026-07-01"]}}}
    calls: list[str] = []

    class Provider:
        def fetch_submissions(self, cik):
            path = tmp_path / "subs.json"
            path.write_text(__import__("json").dumps(submissions))
            return SimpleNamespace(path=path)

        def fetch_filing_index(self, cik, accession):
            calls.append(accession)
            return ["abc-20260926.htm", "abc-20260926_pre.xml"]

        def fetch_filing_document(self, url):
            path = tmp_path / "pre.xml"
            path.write_bytes(_FACES[0])
            return SimpleNamespace(path=path)

    assert refresh_balance_faces(Provider(), {"AMD": "2488"}, root=root, since=date(2026, 6, 1)) == 2
    assert sorted(calls) == ["0000002488-26-000040", "0000002488-26-000050"]  # originals only, since the cutoff
    assert refresh_balance_faces(Provider(), {"AMD": "2488"}, root=root, since=date(2026, 6, 1)) == 0
    assert len(calls) == 2  # incremental: a read filing is not fetched again
    periods = store.periods_for("AMD", store.read_fundamentals(root), ["sec_edgar"])
    latest = max((p for p in periods if p.period_end == date(2026, 9, 26)), key=lambda p: p.known_at)
    from etf_cockpit.analysis.stock_evidence import _claims_outside_parent_equity, _temporary_equity_is_zero

    assert _temporary_equity_is_zero(latest) and _claims_outside_parent_equity(latest) == (0.0, None)


def test_fix5_provider_reads_a_filing_index_and_admits_a_schema_document(tmp_path) -> None:
    from etf_cockpit.data.sec_edgar_provider import SecEdgarProvider

    seen: list[str] = []

    def transport(url, _headers):  # gzip, as www.sec.gov answers
        import gzip

        seen.append(url)
        body = b'{"directory": {"item": [{"name": "abc-20260926_pre.xml"}, {"name": "abc-20260926.xsd"}]}}' if url.endswith("index.json") else b"<xs:schema/>"
        return gzip.compress(body), 200, {"Content-Encoding": "gzip"}

    provider = SecEdgarProvider("ETF AI Cockpit tests research@company.org", cache_dir=tmp_path, rate_limit_seconds=0, transport=transport)
    assert provider.fetch_filing_index("2488", "0000002488-26-000050") == ["abc-20260926_pre.xml", "abc-20260926.xsd"]
    assert seen == ["https://www.sec.gov/Archives/edgar/data/2488/000000248826000050/index.json"]
    document = provider.fetch_filing_document("https://www.sec.gov/Archives/edgar/data/2488/000000248826000050/abc-20260926.xsd")
    assert document.path.suffix == ".xsd"
    with pytest.raises(ValueError):
        provider.fetch_filing_index("2488", "../x")
    with pytest.raises(ValueError):
        provider.fetch_filing_document("https://www.sec.gov/Archives/edgar/data/2488/000000248826000050/abc.htm")


def test_fix5_cik_targets_take_the_latest_snapshot_cik(tmp_path) -> None:
    from etf_cockpit.data import stock_fundamentals as store
    from etf_cockpit.data.sec_balance_face import cik_targets

    (tmp_path / "data" / "clean").mkdir(parents=True)
    rows = [{"instrument_id": "AMD", "known_at": "2026-01-01", "cik": "1"}, {"instrument_id": "AMD", "known_at": "2026-02-01", "cik": "2488.0"},
            {"instrument_id": "SAP", "known_at": "2026-02-01", "cik": None}]
    store._write(store.store_paths(tmp_path)["snapshots"], pd.DataFrame(rows, columns=store.SNAPSHOT_COLUMNS))
    assert cik_targets(tmp_path) == {"AMD": "2488"}
    assert cik_targets(tmp_path, {"SAP"}) == {}


# --- fix A (T-J08c): the EPS identity proves that no claim reduced the income to common ----------------------------------


def _unproven_claims(eps_factor: float | None):
    from tests.test_stock_evidence import _period

    periods = []
    for year in (2022, 2023, 2024, 2025):
        period = _period(year)
        values = {k: v for k, v in period.values.items() if k != "preferred_equity"}  # no proof of a zero preferred claim
        values.update(temporary_equity=25.0, shares_basic=10.0)  # redeemable non-controlling interest on the face
        if eps_factor is not None:
            values["eps_basic"] = round(values["net_income_parent"] * eps_factor / 10.0, 2)
        periods.append(type(period)(period.period_end, "FY", period.known_at, period.currency, period.source, values,
                                    field_sources=period.field_sources))
    return periods


def test_fixA_diluted_eps_times_diluted_shares_equal_to_parent_income_proves_income_to_common() -> None:
    from tests.test_stock_evidence import _evidence

    assert _evidence(_unproven_claims(None)).metrics["earnings_yield"].value is None  # no EPS: the claim stays unverified
    ev = _evidence(_unproven_claims(1.0))
    assert ev.metrics["earnings_yield"].value == pytest.approx(100.0 * 1.1**3 / 500.0)
    # EPS 3 % below parent income per share: a claim (e.g. a preferred dividend) reduced the income to common
    assert _evidence(_unproven_claims(0.97)).metrics["earnings_yield"].value is None


def test_fixA_a_fourth_quarter_without_eps_is_proven_by_its_fiscal_year() -> None:
    from datetime import datetime, timezone

    from etf_cockpit.analysis import stock_evidence as se
    from etf_cockpit.analysis import stock_metrics as sm

    known = datetime(2026, 2, 20, tzinfo=timezone.utc)
    claim = {"net_income_parent": 100.0, "temporary_equity": 25.0}

    def period(end: date, kind: str = "Q", **values: float) -> sm.Period:
        return sm.Period(end, kind, known, "USD", "sec_edgar", {**claim, **values})

    quarters = [period(date(2025, 3, 31), eps_basic=10.0, shares_basic=10.0),
                period(date(2025, 6, 30), eps_basic=10.0, shares_basic=10.0),
                period(date(2025, 9, 30), eps_basic=10.0, shares_basic=10.0),
                period(date(2025, 12, 31))]  # fourth quarter derived as FY - 9M: no EPS of its own
    window = sm.Window("TTM", date(2025, 12, 31), tuple(quarters), "USD", known)
    assert se._ordinary_income(window)[0] is None
    year = period(date(2025, 12, 31), "FY", net_income_parent=400.0, eps_basic=40.0, shares_basic=10.0)
    assert se._ordinary_income(window, [year])[0] == pytest.approx(400.0)
    short = period(date(2025, 12, 31), "FY", net_income_parent=400.0, eps_basic=38.0, shares_basic=10.0)
    assert se._ordinary_income(window, [short])[0] is None  # the year shows a claim: its fourth quarter is not proven
    # a derived fourth quarter with an EPS but no share count has no identity of its own either
    quarters[3] = period(date(2025, 12, 31), eps_basic=10.0)
    window = sm.Window("TTM", date(2025, 12, 31), tuple(quarters), "USD", known)
    assert se._ordinary_income(window, [year])[0] == pytest.approx(400.0)


def test_fixA_eps_rounded_to_the_cent_is_within_the_proof() -> None:
    from datetime import datetime, timezone

    from etf_cockpit.analysis import stock_evidence as se
    from etf_cockpit.analysis import stock_metrics as sm

    def quarter(eps: float) -> sm.Period:
        return sm.Period(date(2026, 3, 31), "Q", datetime(2026, 5, 1, tzinfo=timezone.utc), "USD", "sec_edgar",
                         {"net_income_parent": 7.04, "eps_basic": eps, "shares_basic": 10.0})

    assert se._eps_proves_common(quarter(0.70), 7.04, "USD")      # 0.57 % off: half a cent per share is 0.71 % of income
    assert not se._eps_proves_common(quarter(0.71), 7.04, "USD")  # a full cent per share: a claim


def test_review1_no_eps_proof_when_cent_rounding_could_hide_the_smallest_claim() -> None:
    from datetime import datetime, timezone

    from etf_cockpit.analysis import stock_evidence as se
    from etf_cockpit.analysis import stock_metrics as sm

    def year(eps: float, income: float) -> sm.Period:
        return sm.Period(date(2025, 12, 31), "FY", datetime(2026, 2, 20, tzinfo=timezone.utc), "USD", "sec_edgar",
                         {"net_income_parent": income, "eps_basic": eps, "shares_basic": 1e9})

    assert not se._eps_proves_common(year(0.01, 14.9e6), 14.9e6, "USD")  # half a cent is a third of the income
    assert not se._eps_proves_common(year(0.00, 4.9e6), 4.9e6, "USD")


# --- share count: the provider count known at the decision is the last resort, checked against the provider cap ---------


def test_share_fix_provider_count_is_the_last_resort_and_is_checked_against_the_provider_cap() -> None:
    from datetime import datetime, timezone

    from tests.test_stock_evidence import _evidence, _market, _period

    periods = []
    for year in (2022, 2023, 2024, 2025):
        period = _period(year)
        values = {k: v for k, v in period.values.items() if k != "shares_outstanding"}  # no filed count at all
        periods.append(type(period)(period.period_end, "FY", period.known_at, period.currency, period.source, values))
    known = datetime(2026, 10, 8, tzinfo=timezone.utc)
    ev = _evidence(periods, _market(shares_fallback=10.0, shares_fallback_known_at=known, market_cap_provider=520.0))
    assert ev.metrics["market_cap"].value == pytest.approx(500.0)
    assert "provider" in str(ev.metrics["market_cap"].source)
    # price x provider shares far from the provider market cap (e.g. a class count against an all-class cap): blocked
    assert _evidence(periods, _market(shares_fallback=10.0, shares_fallback_known_at=known, market_cap_provider=800.0)).metrics["market_cap"].value is None
    # no provider market cap to check against: blocked
    assert _evidence(periods, _market(shares_fallback=10.0, shares_fallback_known_at=known)).metrics["market_cap"].value is None


# --- tail fix 1: net income to parent = ProfitLoss - NetIncomeLossAttributableToNoncontrollingInterest ---------------------


def test_tail1_parent_income_is_consolidated_profit_less_the_non_controlling_share_of_one_filing() -> None:
    from tests.test_fund_p1_consistency import _fact, _payload, _rows

    fy = _rows(_payload(
        ProfitLoss=[_fact("2025-01-01", "2025-12-31", 500.0, "2026-02-10")],
        NetIncomeLossAttributableToNoncontrollingInterest=[_fact("2025-01-01", "2025-12-31", 20.0, "2026-02-10")],
        MinorityInterest=[_fact(None, "2025-12-31", 100.0, "2026-02-10")],
    ))[("2025-12-31", "FY")]
    assert fy["net_income_parent"] == pytest.approx(480.0)
    assert json.loads(fy["value_status"])["net_income_parent"] == "derived"
    other = _rows(_payload(
        ProfitLoss=[_fact("2025-01-01", "2025-12-31", 500.0, "2026-02-10")],
        NetIncomeLossAttributableToNoncontrollingInterest=[_fact("2025-01-01", "2025-12-31", 20.0, "2026-05-01")],
        MinorityInterest=[_fact(None, "2025-12-31", 100.0, "2026-02-10")],
    )).get(("2025-12-31", "FY"), {})
    assert "net_income_parent" not in other  # the two facts of different filings are not combined


# --- tail fix 2: a quarter conflict within the filer's rounding (1.5 reporting units, at most 2 %) is not a conflict -----


def test_tail2_rounding_to_whole_millions_is_not_a_quarter_conflict() -> None:
    from tests.test_fund_p1_consistency import _fact, _payload, _rows

    def q3(direct: float, scale: float = 1e6) -> dict:
        facts = [_fact("2025-01-01", "2025-03-31", 100 * scale, "2025-05-01"), _fact("2025-01-01", "2025-06-30", 211 * scale, "2025-08-01"),
                 _fact("2025-01-01", "2025-09-30", 300 * scale, "2025-11-01"), _fact("2025-07-01", "2025-09-30", direct * scale, "2025-11-01")]
        return _rows(_payload(Revenues=facts))[("2025-09-30", "Q")]

    rounded = q3(91.0)  # 300 - 211 = 89 vs 91 reported: 2.2 %, above the 2 % cap
    assert "revenue" not in rounded
    assert q3(90.0)["revenue"] == pytest.approx(90e6)  # 1.1 %, one unit: the reported quarter is taken
    assert "revenue" not in q3(9.0, 1e7)  # values that only look rounded (multiples of 1e7): the 2 % cap still holds


# --- tail fix 3: a lower-ranked source's period 5-7 days from a filed period (52/53-week year) is the same period ---------


def test_tail3_a_month_end_provider_quarter_beside_a_52_53_week_filed_quarter_is_not_a_second_period() -> None:
    from etf_cockpit.data import stock_fundamentals as store

    sec = {"instrument_id": "T", "period_end": "2026-07-26", "period_type": "Q", "source": "sec_edgar", "known_at": "2026-08-20",
           "currency": "USD", "revenue": 9.0e9, "reporting_standard": "us-gaap", "consolidation_scope": "consolidated",
           "share_class": "all_classes", "period_days": 91}
    yahoo = {"instrument_id": "T", "period_end": "2026-07-31", "period_type": "Q", "source": "yfinance", "known_at": "2026-11-08",
             "currency": "USD", "revenue": 9.0e9}
    periods = store.periods_for("T", pd.DataFrame([sec, yahoo]), ["sec_edgar", "yfinance"])
    assert sorted({p.period_end.isoformat() for p in periods}) == ["2026-07-26"]


# --- tail fix 4: the EPS proof uses basic EPS (its numerator is the income to common; diluted adds back convertibles) ----


def test_tail4_convertible_preferred_hidden_by_diluted_eps_is_caught_by_basic_eps() -> None:
    from datetime import datetime, timezone

    from etf_cockpit.analysis import stock_evidence as se
    from etf_cockpit.analysis import stock_metrics as sm

    # income to parent 100, preferred dividend 4: basic EPS = 96 / 10 shares; diluted (if-converted) = 100 / 10.4 shares
    year = sm.Period(date(2025, 12, 31), "FY", datetime(2026, 2, 20, tzinfo=timezone.utc), "USD", "sec_edgar",
                     {"net_income_parent": 100.0, "eps_basic": 9.6, "shares_basic": 10.0, "eps_diluted": 9.62, "shares_diluted": 10.4})
    assert not se._eps_proves_common(year, 100.0, "USD")
    clean = sm.Period(date(2025, 12, 31), "FY", datetime(2026, 2, 20, tzinfo=timezone.utc), "USD", "sec_edgar",
                      {"net_income_parent": 100.0, "eps_basic": 10.0, "shares_basic": 10.0})
    assert se._eps_proves_common(clean, 100.0, "USD")


def test_tail4_the_sec_parser_reads_basic_eps_and_basic_weighted_shares() -> None:
    from tests.test_fund_p1_consistency import _fact, _payload, _rows

    payload = _payload(Revenues=[_fact("2025-01-01", "2025-12-31", 500.0, "2026-02-10")])
    payload["facts"]["us-gaap"]["EarningsPerShareBasic"] = {"units": {"USD/shares": [_fact("2025-01-01", "2025-12-31", 2.5, "2026-02-10")]}}
    payload["facts"]["us-gaap"]["WeightedAverageNumberOfSharesOutstandingBasic"] = {"units": {"shares": [_fact("2025-01-01", "2025-12-31", 40.0, "2026-02-10")]}}
    fy = _rows(payload)[("2025-12-31", "FY")]
    assert fy["eps_basic"] == 2.5 and fy["shares_basic"] == 40.0


def test_review2_a_stated_zero_temporary_equity_does_not_override_a_balance_identity_that_shows_a_claim() -> None:
    from datetime import datetime, timezone

    from etf_cockpit.analysis import stock_evidence as se
    from etf_cockpit.analysis import stock_metrics as sm

    def balance(**extra: float) -> sm.Period:
        return sm.Period(date(2025, 12, 31), "FY", datetime(2026, 2, 20, tzinfo=timezone.utc), "USD", "sec_edgar",
                         {"total_assets": 10_000.0, "total_liabilities": 6_000.0, "temporary_equity": 0.0, "minority_interest": 0.0, **extra})

    assert not se._temporary_equity_is_zero(balance(equity_parent=3_500.0))  # 500 sits outside parent equity
    assert se._temporary_equity_is_zero(balance(equity_parent=4_000.0))      # the identity agrees with the face
    assert se._temporary_equity_is_zero(sm.Period(date(2025, 12, 31), "FY", datetime(2026, 2, 20, tzinfo=timezone.utc), "USD",
                                                  "sec_edgar", {"temporary_equity": 0.0}))  # no totals: the face zero stands


def test_review3_the_face_is_a_role_with_a_balance_total_and_bank_titles_match() -> None:
    import etf_kernels

    offsetting = _linkbase("http://abc.com/role/BalanceSheetOffsetting", "us-gaap_OffsettingAssetsTableTextBlock")
    condition = _linkbase("http://abc.com/role/ConsolidatedStatementsOfFinancialCondition", "us-gaap_Assets",
                          "us-gaap_MinorityInterest", "us-gaap_TemporaryEquityCarryingAmountAttributableToParent")
    plural = _linkbase("http://abc.com/role/ConsolidatedStatementsOfCondition", "us-gaap_Assets", "us-gaap_PreferredStockValue")
    both = offsetting.replace(b"</link:linkbase>", b"") + condition[condition.index(b"<link:presentationLink"):]
    docs = [offsetting, condition, plural, both]
    flags = etf_kernels.balance_sheet_face(docs)
    assert flags == [_face_oracle(document) for document in docs]
    assert flags == [(False, False, False, False), (True, True, False, True), (True, False, True, False), (True, True, False, True)]


def test_review4_a_weighted_diluted_count_is_split_adjusted_from_its_filing_not_its_period_end() -> None:
    from datetime import datetime, timezone

    from tests.test_stock_evidence import _evidence, _market

    periods = _without_cover_count((2022, 2023, 2024, 2025))
    filed = periods[-1].known_at.date()
    # a 6:5 split after the year end and before the filing: the filed weighted count is already restated (ASC 260-10-55-12)
    split = date.fromordinal(filed.toordinal() - 1)
    assert periods[-1].period_end < split
    market = _market(shares_fallback=10.5, shares_fallback_known_at=datetime(2026, 10, 8, tzinfo=timezone.utc),
                     splits=((split, 1.2),), splits_evidenced_from=date(2020, 1, 1))
    assert _evidence(periods, market).metrics["market_cap"].value == pytest.approx(500.0)
