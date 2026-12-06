"""Offline tests for the stock source parsers: yfinance statements and SEC EDGAR companyfacts."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pandas as pd

from etf_cockpit.data import stock_sources as src
from etf_cockpit.data import stock_fundamentals as store
from etf_cockpit.data.stock_fundamentals import load_stock_config
from etf_cockpit.parsers.esef_ixbrl import PER_SHARE_VERIFIED

CONFIG = load_stock_config()
NOW = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)


def _frame(columns: list[str], rows: dict[str, list[float]]) -> pd.DataFrame:
    """Statement frame like yfinance: row labels as index, period-end timestamps as columns."""

    return pd.DataFrame({pd.Timestamp(c): [rows[label][i] for label in rows] for i, c in enumerate(columns)}, index=list(rows))


def _ticker(info: dict, **frames: pd.DataFrame) -> SimpleNamespace:
    empty = pd.DataFrame()
    return SimpleNamespace(
        info=info,
        income_stmt=frames.get("income", empty),
        cashflow=frames.get("cash", empty),
        balance_sheet=frames.get("balance", empty),
        quarterly_income_stmt=empty,
        quarterly_cashflow=empty,
        quarterly_balance_sheet=empty,
        eps_trend=pd.DataFrame({"current": [4.4], "90daysAgo": [4.0]}, index=["0y"]),
        eps_revisions=pd.DataFrame({"upLast30days": [5.0], "downLast30days": [1.0]}, index=["0y"]),
    )


def test_yfinance_rows_use_positive_outflows_and_split_leases_from_debt() -> None:
    income = _frame(["2025-12-31"], {"Total Revenue": [1000.0], "Operating Income": [150.0], "Net Income Common Stockholders": [90.0]})
    cash = _frame(["2025-12-31"], {"Operating Cash Flow": [200.0], "Capital Expenditure": [-60.0], "Cash Dividends Paid": [-30.0]})
    balance = _frame(["2025-12-31"], {"Total Debt": [400.0], "Capital Lease Obligations": [50.0], "Stockholders Equity": [700.0]})
    info = {"financialCurrency": "EUR", "currency": "GBp", "quoteType": "EQUITY", "longName": "Test plc", "sharesOutstanding": 10.0}
    result = src.fetch_yfinance("T.L", CONFIG, now=NOW, ticker_factory=lambda _s: _ticker(info, income=income, cash=cash, balance=balance))
    row = result.rows[0]
    assert (row["capex"], row["dividends_paid"]) == (60.0, 30.0)
    assert (row["ib_debt"], row["lease_liabilities"]) == (350.0, 50.0)  # total debt includes leases
    assert row["currency"] == "EUR" and row["known_at"] == NOW.isoformat()  # known when fetched, never earlier
    assert result.snapshot["quote_currency"] == "GBp" and result.snapshot["eps_current"] == 4.4
    assert result.snapshot["revisions_up_30d"] == 5.0


def test_yfinance_missing_symbol_and_empty_statements_state_the_reason() -> None:
    def broken(_symbol: str):
        raise RuntimeError("HTTP Error 404: Quote not found")

    missing = src.fetch_yfinance("GONE.AS", CONFIG, now=NOW, ticker_factory=broken)
    assert missing.status == "not_found" and "GONE.AS" in missing.reason and missing.rows == []
    profile_only = src.fetch_yfinance("X.PA", CONFIG, now=NOW, ticker_factory=lambda _s: _ticker({"quoteType": "EQUITY", "longName": "X"}))
    assert profile_only.status == "no_statements" and "no income statement" in profile_only.reason
    unknown = src.fetch_yfinance("Y", CONFIG, now=NOW, ticker_factory=lambda _s: _ticker({}))
    assert unknown.status == "not_found" and "delisted" in unknown.reason


def _fact(start: str | None, end: str, val: float, filed: str) -> dict:
    entry = {"end": end, "val": val, "filed": filed}
    if start:
        entry["start"] = start
    return entry


def _companyfacts() -> dict:
    revenue = [
        _fact("2025-01-01", "2025-03-31", 100.0, "2025-05-01"),
        _fact("2025-01-01", "2025-06-30", 210.0, "2025-08-01"),
        _fact("2025-01-01", "2025-09-30", 333.0, "2025-11-01"),
        _fact("2025-01-01", "2025-12-31", 460.0, "2026-02-10"),
        _fact("2025-01-01", "2025-12-31", 470.0, "2027-02-01"),  # later restatement: must not replace what was known
    ]
    cfo = [
        _fact("2025-01-01", "2025-03-31", 30.0, "2025-05-01"),
        _fact("2025-01-01", "2025-06-30", 70.0, "2025-08-01"),
        _fact("2025-01-01", "2025-09-30", 120.0, "2025-11-01"),
        _fact("2025-01-01", "2025-12-31", 180.0, "2026-02-10"),
    ]
    equity = [_fact(None, d, v, f) for d, v, f in (("2025-03-31", 500.0, "2025-05-01"), ("2025-12-31", 560.0, "2026-02-10"))]
    return {
        "entityName": "Test Inc",
        "facts": {
            "us-gaap": {
                "Revenues": {"units": {"USD": revenue}},
                "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": cfo}},
                "StockholdersEquity": {"units": {"USD": equity}},
                "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [_fact(None, "2025-12-31", 40.0, "2026-02-10")]}},
                "ShortTermInvestments": {"units": {"USD": [_fact(None, "2025-12-31", 15.0, "2026-02-10")]}},
                "LongTermDebtNoncurrent": {"units": {"USD": [_fact(None, "2025-12-31", 90.0, "2026-02-10")]}},
                "LongTermDebtCurrent": {"units": {"USD": [_fact(None, "2025-12-31", 10.0, "2026-02-10")]}},
            },
            "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [_fact(None, "2026-02-01", 1000.0, "2026-02-10")]}}},
        },
    }


def test_edgar_differences_cumulative_flows_into_discrete_quarters_as_originally_filed() -> None:
    rows = src.parse_edgar_companyfacts(_companyfacts(), CONFIG, source_ref="test")
    by_key = {(r["period_end"], r["period_type"]): r for r in rows}
    assert by_key[("2025-03-31", "Q")]["revenue"] == 100.0
    assert by_key[("2025-06-30", "Q")]["revenue"] == 110.0  # H1 210 - Q1 100
    assert by_key[("2025-09-30", "Q")]["revenue"] == 123.0  # 9M 333 - H1 210
    assert by_key[("2025-12-31", "Q")]["revenue"] == 127.0  # FY 460 - 9M 333
    assert by_key[("2025-12-31", "FY")]["revenue"] == 460.0  # the 2027 restatement (470) is not used
    assert by_key[("2025-06-30", "Q")]["known_at"] == "2025-08-01"  # filing date of the later of the two facts
    assert by_key[("2025-12-31", "Q")]["cfo"] == 60.0 and by_key[("2025-09-30", "Q")]["cfo"] == 50.0


def test_edgar_withholds_conflicting_flows_before_differencing() -> None:
    payload = _companyfacts()
    facts = payload["facts"]["us-gaap"]["Revenues"]["units"]["USD"]
    facts[0]["accn"] = "original"
    facts.extend([
        dict(facts[0]),
        {**facts[3], "val": 999.0},
    ])
    rows = src.parse_edgar_companyfacts(payload, CONFIG, source_ref="test")
    by_key = {(row["period_end"], row["period_type"]): row for row in rows}
    assert by_key[("2025-03-31", "Q")]["revenue"] == 100.0
    assert by_key[("2025-09-30", "Q")]["revenue"] == 123.0
    for period_type in ("Q", "FY"):
        row = by_key[("2025-12-31", period_type)]
        assert "revenue" not in row
        assert json.loads(row["value_status"])["revenue"] == "conflicted"
        assert row["known_at"] == "2026-02-10"

    facts.reverse()
    assert src.parse_edgar_companyfacts(payload, CONFIG, source_ref="test") == rows


def test_edgar_keeps_currency_changes_and_withholds_parallel_units() -> None:
    payload = _companyfacts()
    gaap = payload["facts"]["us-gaap"]
    revenues = gaap["Revenues"]["units"]
    equity = gaap["StockholdersEquity"]["units"]
    revenues["EUR"] = [revenues["USD"].pop(0), dict(revenues["USD"][2])]
    equity["EUR"] = [dict(equity["USD"][1])]
    rows = src.parse_edgar_companyfacts(payload, CONFIG, source_ref="test")
    by_key = {(row["period_end"], row["period_type"]): row for row in rows}

    first = by_key[("2025-03-31", "Q")]
    assert (first["revenue"], first["revenue_currency"]) == (100.0, "EUR")
    second = by_key[("2025-06-30", "Q")]
    assert second["revenue_currency"] == "currency_mismatch"
    assert "revenue" not in second
    fy = by_key[("2025-12-31", "FY")]
    for field in ("revenue", "equity_parent"):
        assert field not in fy
        assert fy[f"{field}_currency"] == "currency_mismatch"
        assert json.loads(fy["value_status"])[field] == "conflicted"
    assert fy["cfo"] == 180.0

    gaap["Revenues"]["units"] = dict(reversed(revenues.items()))
    gaap["StockholdersEquity"]["units"] = dict(reversed(equity.items()))
    assert src.parse_edgar_companyfacts(payload, CONFIG, source_ref="test") == rows


def test_edgar_balance_items_sum_parts_and_attach_cover_page_shares() -> None:
    rows = src.parse_edgar_companyfacts(_companyfacts(), CONFIG, source_ref="test")
    fy = next(r for r in rows if r["period_end"] == "2025-12-31" and r["period_type"] == "FY")
    assert fy["cash_sti"] == 55.0 and fy["ib_debt"] == 100.0 and fy["equity_parent"] == 560.0
    assert "shares_outstanding" not in fy and fy["currency"] == "USD" and fy["source"] == "sec_edgar"
    cover = next(r for r in rows if r["period_type"] == "SHARES")
    assert cover["shares_outstanding"] == 1000.0 and cover["period_end"] == "2026-02-01"
    assert cover["source"] == "sec_dei" and cover["known_at"] == "2026-02-10"


def test_edgar_cash_and_investments_are_known_at_the_later_filing() -> None:
    payload = _companyfacts()
    gaap = payload["facts"]["us-gaap"]
    gaap["CashAndCashEquivalentsAtCarryingValue"]["units"]["USD"][0]["filed"] = "2026-02-10"
    gaap["ShortTermInvestments"]["units"]["USD"][0]["filed"] = "2026-03-10"
    fy = next(row for row in src.parse_edgar_companyfacts(payload, CONFIG, source_ref="test") if row["period_type"] == "FY")
    assert fy["cash_sti"] == 55.0
    assert fy["known_at"] == "2026-03-10"


def test_edgar_keeps_each_field_currency_instead_of_labeling_every_value_with_one_unit() -> None:
    payload = _companyfacts()
    payload["facts"]["us-gaap"]["NetIncomeLoss"] = {
        "units": {"EUR": [_fact("2025-01-01", "2025-12-31", 90.0, "2026-02-10")]}
    }
    fy = next(row for row in src.parse_edgar_companyfacts(payload, CONFIG, source_ref="test") if row["period_type"] == "FY")
    assert fy["revenue_currency"] == "USD" and fy["net_income_parent_currency"] == "EUR"


def test_edgar_debt_adds_disjoint_borrowings_and_normalizes_lease_inclusive_total() -> None:
    payload = _companyfacts()
    gaap = payload["facts"]["us-gaap"]
    concepts = {**CONFIG["sec_edgar_concepts"], "debt_total": ["LongTermDebt"], "debt_parts": ["ShortTermBorrowings"]}
    debt_config = {**CONFIG, "sec_edgar_concepts": concepts}
    gaap["LongTermDebt"] = {"units": {"USD": [_fact(None, "2025-12-31", 100.0, "2026-02-10")]}}
    gaap["ShortTermBorrowings"] = {"units": {"USD": [_fact(None, "2025-12-31", 50.0, "2026-02-10")]}}
    row = next(row for row in src.parse_edgar_companyfacts(payload, debt_config, source_ref="test") if row["period_type"] == "FY")
    assert row["ib_debt"] == 150.0

    lease_payload = _companyfacts()
    lease_gaap = lease_payload["facts"]["us-gaap"]
    lease_config = {**CONFIG, "sec_edgar_concepts": {**CONFIG["sec_edgar_concepts"], "debt_total": ["DebtAndCapitalLeaseObligations"]}}
    lease_gaap["DebtAndCapitalLeaseObligations"] = {"units": {"USD": [_fact(None, "2025-12-31", 125.0, "2026-02-10")]}}
    lease_gaap["FinanceLeaseLiabilityNoncurrent"] = {"units": {"USD": [_fact(None, "2025-12-31", 25.0, "2026-02-10")]}}
    lease_gaap["FinanceLeaseLiabilityCurrent"] = {"units": {"USD": [_fact(None, "2025-12-31", 0.0, "2026-02-10")]}}
    lease_row = next(row for row in src.parse_edgar_companyfacts(lease_payload, lease_config, source_ref="test") if row["period_type"] == "FY")
    assert lease_row["ib_debt"] == 100.0 and lease_row["lease_liabilities"] == 25.0


LEASE_DEBT_TAGS = ["LongTermDebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligationsCurrent", "DebtCurrent"]


def _debt_row(facts: dict[str, float], config: dict = CONFIG, euro: tuple[str, ...] = ()) -> dict:
    payload = _companyfacts()
    gaap = payload["facts"]["us-gaap"]
    del gaap["LongTermDebtNoncurrent"], gaap["LongTermDebtCurrent"]
    for name, value in facts.items():
        gaap[name] = {"units": {"EUR" if name in euro else "USD": [_fact(None, "2025-12-31", value, "2026-02-10")]}}
    row = next(row for row in src.parse_edgar_companyfacts(payload, config, source_ref="test") if row["period_type"] == "FY")
    return {**row, "_status": json.loads(row.get("value_status") or "{}").get("ib_debt")}


def test_edgar_lease_inclusive_debt_tags_count_finance_leases_once_in_the_configured_tags() -> None:
    # ABBV files only the debt-and-lease tags; finance leases inside them are counted once, in lease_liabilities
    row = _debt_row({"LongTermDebtAndCapitalLeaseObligations": 1000.0, "LongTermDebtAndCapitalLeaseObligationsCurrent": 100.0,
                     "ShortTermBorrowings": 0.0, "FinanceLeaseLiabilityNoncurrent": 20.0, "FinanceLeaseLiabilityCurrent": 5.0})
    assert (row["ib_debt"], row["_status"], row["lease_liabilities"]) == (1075.0, "derived", 25.0)


def test_edgar_debt_current_replaces_the_current_parts_it_already_holds() -> None:
    config = {**CONFIG, "sec_edgar_concepts": {**CONFIG["sec_edgar_concepts"], "debt_parts": [*CONFIG["sec_edgar_concepts"]["debt_parts"], *LEASE_DEBT_TAGS]}}
    row = _debt_row({"LongTermDebtNoncurrent": 900.0, "LongTermDebtCurrent": 50.0, "ShortTermBorrowings": 30.0,
                     "DebtCurrent": 85.0, "FinanceLeaseLiabilityCurrent": 5.0}, config)
    assert (row["ib_debt"], row["_status"]) == (980.0, "derived")  # 900 + 85 - 5 finance lease; 50 and 30 are inside DebtCurrent
    smaller = _debt_row({"LongTermDebtNoncurrent": 900.0, "LongTermDebtCurrent": 50.0, "CommercialPaper": 30.0, "DebtCurrent": 50.0}, config)
    assert smaller["ib_debt"] == 980.0  # IFF/BMY: a DebtCurrent below the parts it should hold does not hold them; the parts are used
    lease_parts = _debt_row({"LongTermDebtAndCapitalLeaseObligations": 1000.0, "LongTermDebtNoncurrent": 980.0,
                             "LongTermDebtAndCapitalLeaseObligationsCurrent": 100.0, "FinanceLeaseLiabilityNoncurrent": 20.0}, config)
    assert lease_parts["ib_debt"] == 1080.0  # LongTermDebtNoncurrent is inside the lease-inclusive tag: never added twice
    missing_leg = _debt_row({"DebtCurrent": 85.0}, config)
    assert (missing_leg["ib_debt"], missing_leg["_status"]) == (85.0, "partial")  # no non-current leg: never zero-filled
    unused_leg = _debt_row({"LongTermDebtNoncurrent": 900.0, "ShortTermBorrowings": 30.0, "CommercialPaper": 30.0, "DebtCurrent": 50.0}, config)
    assert (unused_leg["ib_debt"], unused_leg["_status"]) == (960.0, "partial")  # the current leg is only in the DebtCurrent that is not used
    lease_above_part = _debt_row({"LongTermDebtAndCapitalLeaseObligations": 1000.0, "FinanceLeaseLiabilityNoncurrent": 20.0,
                                  "LongTermDebtAndCapitalLeaseObligationsCurrent": 3.0, "FinanceLeaseLiabilityCurrent": 5.0}, config)
    assert lease_above_part["ib_debt"] == 983.0  # a lease above the part that should hold it is not inside it: never subtracted
    mixed = _debt_row({"LongTermDebtNoncurrent": 900.0, "LongTermDebtCurrent": 50.0, "DebtCurrent": 85.0}, config, euro=("LongTermDebtCurrent",))
    assert "ib_debt" not in mixed and mixed["ib_debt_currency"] == "currency_mismatch"  # no numeric comparison across currencies


def test_edgar_new_debt_tags_never_move_a_filings_end() -> None:
    payload = _companyfacts()  # GE 2015: a 10-Q tags current debt at a date after the balance sheet
    payload["facts"]["us-gaap"]["LongTermDebtAndCapitalLeaseObligationsCurrent"] = {"units": {"USD": [_fact(None, "2025-10-09", 5.0, "2025-11-01")]}}
    rows = src.parse_edgar_companyfacts(payload, CONFIG, source_ref="test")
    assert next(r for r in rows if (r["period_end"], r["period_type"]) == ("2025-09-30", "Q"))["revenue"] == 123.0


def test_edgar_debt_totals_never_add_a_part_they_already_hold() -> None:
    parts = [*CONFIG["sec_edgar_concepts"]["debt_parts"], *LEASE_DEBT_TAGS]
    including = {**CONFIG, "sec_edgar_concepts": {**CONFIG["sec_edgar_concepts"], "debt_parts": parts,
                                                  "debt_total": ["LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"]}}
    facts = {"LongTermDebtAndCapitalLeaseObligations": 1000.0, "LongTermDebtAndCapitalLeaseObligationsCurrent": 100.0,
             "ShortTermBorrowings": 40.0, "DebtCurrent": 145.0, "FinanceLeaseLiabilityNoncurrent": 20.0, "FinanceLeaseLiabilityCurrent": 5.0}
    row = _debt_row({**facts, "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 1100.0}, including)
    assert (row["ib_debt"], row["_status"]) == (1115.0, "derived")  # 1100 - 25 finance leases + 40 short-term borrowings
    small = _debt_row({"LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 10.0, "FinanceLeaseLiabilityNoncurrent": 20.0,
                       "FinanceLeaseLiabilityCurrent": 5.0}, including)
    assert small["ib_debt"] == 10.0  # leases above the total are not inside it: debt never goes negative
    long_term = {**CONFIG, "sec_edgar_concepts": {**CONFIG["sec_edgar_concepts"], "debt_parts": parts, "debt_total": ["LongTermDebt"]}}
    row = _debt_row({**facts, "LongTermDebt": 1050.0}, long_term)
    assert row["ib_debt"] == 1090.0  # LongTermDebt excludes leases; only the short-term borrowings are added


def test_edgar_without_user_agent_is_unavailable_with_the_exact_step() -> None:
    result = src.fetch_edgar("0000789019", CONFIG, user_agent=None)
    assert result.status == "unavailable" and "ETF_COCKPIT_SEC_EDGAR_USER_AGENT" in result.reason
    ok = src.fetch_edgar("789019", CONFIG, user_agent="Tester tester@example.org", fetch=lambda _u, _a: _companyfacts(), sleep=lambda _s: None)
    assert ok.status == "ok" and ok.rows
    assert src.sec_user_agent(CONFIG, {}) is None
    assert src.resolve_cik("SU.PA", "ua") is None  # exchange-suffixed symbols have no CIK
    tickers = {"0": {"cik_str": 789019, "ticker": "MSFT"}}
    assert src.resolve_cik("msft", "ua", fetch=lambda _u, _a: tickers) == "0000789019"



# --- INT-03 statement line items -------------------------------------------------------------------------
US_BALANCE = {"current_assets": "AssetsCurrent", "current_liabilities": "LiabilitiesCurrent", "receivables": "AccountsReceivableNetCurrent",
              "inventory": "InventoryNet", "retained_earnings": "RetainedEarningsAccumulatedDeficit", "ppe_net": "PropertyPlantAndEquipmentNet",
              "goodwill": "Goodwill"}
US_FLOW = {"sga": "SellingGeneralAndAdministrativeExpense", "rd_expense": "ResearchAndDevelopmentExpense",
           "stock_based_compensation": "ShareBasedCompensation", "gross_buybacks": "PaymentsForRepurchaseOfCommonStock",
           "share_issuance": "ProceedsFromIssuanceOfCommonStock"}
IFRS = {"current_assets": "CurrentAssets", "current_liabilities": "CurrentLiabilities", "receivables": "TradeAndOtherCurrentReceivables",
        "inventory": "Inventories", "retained_earnings": "RetainedEarnings", "ppe_net": "PropertyPlantAndEquipment", "goodwill": "Goodwill",
        "sga": "SellingGeneralAndAdministrativeExpense", "rd_expense": "ResearchAndDevelopmentExpense",
        "stock_based_compensation": "AdjustmentsForSharebasedPayments", "gross_buybacks": "PaymentsToAcquireOrRedeemEntitysShares",
        "share_issuance": "ProceedsFromIssuingShares", "eps_diluted": "DilutedEarningsLossPerShare", "shares_diluted": "AdjustedWeightedAverageShares"}
# per-share items: (US-GAAP concept, unit); neither is a currency amount and neither is ever differenced year to date
US_PER_SHARE = {"eps_diluted": ("EarningsPerShareDiluted", "USD/shares"), "shares_diluted": ("WeightedAverageNumberOfDilutedSharesOutstanding", "shares")}
LINE_ITEMS = (*US_BALANCE, *US_FLOW, *US_PER_SHARE)


def _before_line_items(config: dict) -> dict:
    """The config as it was before the line items: the existing-field outputs must not change."""
    old = copy.deepcopy(dict(config))
    for section in ("sec_edgar_concepts", "esef_concepts"):
        for name in LINE_ITEMS:
            old[section].pop(name, None)
    return old


def _existing_fields(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        kept = {key: value for key, value in row.items() if key.removesuffix("_currency") not in LINE_ITEMS}
        status = {key: value for key, value in json.loads(kept.pop("value_status", "") or "{}").items() if key not in LINE_ITEMS}
        out.append({**kept, **({"value_status": json.dumps(status, sort_keys=True)} if status else {})})
    return out


def _us_line_item_payload() -> dict:
    payload = _companyfacts()
    gaap = payload["facts"]["us-gaap"]
    for offset, concept in enumerate(US_BALANCE.values()):
        gaap[concept] = {"units": {"USD": [_fact(None, "2025-12-31", 10.0 + offset, "2026-02-10")]}}
    for offset, concept in enumerate(US_FLOW.values()):
        gaap[concept] = {"units": {"USD": [_fact("2025-01-01", "2025-03-31", 5.0 + offset, "2025-05-01"),
                                           _fact("2025-01-01", "2025-06-30", 12.0 + offset, "2025-08-01"),
                                           _fact("2025-01-01", "2025-12-31", 30.0 + offset, "2026-02-10")]}}
    for offset, (concept, unit) in enumerate(US_PER_SHARE.values()):
        gaap[concept] = {"units": {unit: [_fact("2025-01-01", "2025-03-31", 1.5 + offset, "2025-05-01"),
                                          _fact("2025-01-01", "2025-06-30", 3.0 + offset, "2025-08-01"),  # year to date only: no Q2 fact
                                          _fact("2025-01-01", "2025-12-31", 6.0 + offset, "2026-02-10")]}}
    return payload


def test_edgar_line_items_are_observed_and_a_year_to_date_flow_gives_the_discrete_quarter() -> None:
    payload = _us_line_item_payload()
    rows = src.parse_edgar_companyfacts(payload, CONFIG, source_ref="test")
    by_key = {(row["period_end"], row["period_type"]): row for row in rows}
    fy = store._row_period(by_key[("2025-12-31", "FY")], {})

    assert {name: fy.status_of(name) for name in LINE_ITEMS} == dict.fromkeys(LINE_ITEMS, "observed")
    assert by_key[("2025-06-30", "Q")]["gross_buybacks"] == 7.0  # H1 year-to-date 15 - Q1 8
    # A per-share fact is never differenced and keeps its own unit: Q1 is reported, Q2 is only year to date, FY is reported.
    assert (by_key[("2025-03-31", "Q")]["eps_diluted"], by_key[("2025-03-31", "Q")]["eps_diluted_currency"]) == (1.5, "USD/shares")
    assert by_key[("2025-12-31", "FY")]["shares_diluted_currency"] == "shares" and by_key[("2025-12-31", "FY")]["currency"] == "USD"
    q2 = store._row_period(by_key[("2025-06-30", "Q")], {})
    assert {q2.status_of("eps_diluted"), q2.status_of("shares_diluted")} == {"unavailable"} and "eps_diluted" not in by_key[("2025-06-30", "Q")]
    assert _existing_fields(rows) == src.parse_edgar_companyfacts(payload, _before_line_items(CONFIG), source_ref="test")


def test_edgar_new_tags_never_change_the_existing_fields() -> None:
    payload = _us_line_item_payload()
    gaap = payload["facts"]["us-gaap"]
    del gaap["ShareBasedCompensation"], gaap["EarningsPerShareDiluted"]
    gaap["WeightedAverageNumberOfDilutedSharesOutstanding"]["units"]["shares"].append(_fact("2025-01-01", "2025-12-31", 99.0, "2026-02-10"))  # same filing, two values
    gaap["EarningsPerShareDiluted"] = {"units": {"USD/shares": [_fact("2025-01-01", "2025-12-31", 6.0, "2026-02-10"), _fact("2025-01-01", "2025-03-31", 1.5, "2025-05-01"),
                                                              _fact("2025-01-10", "2025-03-31", 1.4, "2025-05-01"),  # 80 days, a start only SG&A uses: not the Q1 row's interval
                                                              _fact("2025-01-01", "bad", 9.0, "2025-05-01")],  # a malformed end is skipped
                                         "EUR/shares": [_fact("2025-01-01", "2025-12-31", 5.0, "2026-02-10")]}}  # same filing, two units
    gaap["Goodwill"]["units"]["USD"][0]["filed"] = "2026-03-15"  # only in a later amendment: never delays the row
    gaap["InventoryNet"]["units"]["USD"].append(_fact(None, "2025-04-15", 9.0, "2025-05-01"))  # a later end in the Q1 filing
    gaap["SellingGeneralAndAdministrativeExpense"]["units"]["USD"].append(_fact("2024-01-01", "2024-12-31", 9.0, "2025-02-10"))  # no existing field
    gaap["SellingGeneralAndAdministrativeExpense"]["units"]["USD"].append(_fact("2025-01-10", "2025-03-31", 4.0, "2025-05-01"))  # another field's start
    for concept in ("AssetsCurrent", "LiabilitiesCurrent", "AccountsReceivableNetCurrent", "RetainedEarningsAccumulatedDeficit", "PropertyPlantAndEquipmentNet"):
        gaap[concept]["units"] = {"EUR": gaap[concept]["units"]["USD"]}  # outnumbers the existing currency
    rows = src.parse_edgar_companyfacts(payload, CONFIG, source_ref="test")
    fy = store._row_period(next(row for row in rows if (row["period_end"], row["period_type"]) == ("2025-12-31", "FY")), {})

    assert {fy.status_of(name) for name in ("goodwill", "stock_based_compensation", "eps_diluted", "shares_diluted")} == {"unavailable"}
    q1 = next(row for row in rows if (row["period_end"], row["period_type"]) == ("2025-03-31", "Q"))
    assert q1["eps_diluted"] == 1.5  # the fact of the quarter's own interval, not the 80-day one, whatever the order
    assert _existing_fields(rows) == src.parse_edgar_companyfacts(payload, _before_line_items(CONFIG), source_ref="test")
    assert src.parse_edgar_companyfacts(_companyfacts(), CONFIG, source_ref="test") == src.parse_edgar_companyfacts(
        _companyfacts(), _before_line_items(CONFIG), source_ref="test")


def _esef(concept: str, value: float, known_at: str, *, flow: bool, unit: str = "EUR") -> dict:
    return {"instrument_id": "XX", "taxonomy": "ifrs-full", "concept": concept, "unit": unit, "value": value,
            "start": "2024-01-01" if flow else None, "end": "2024-12-31", "instant": None if flow else "2024-12-31",
            "known_at": known_at, "dimensions": "", "consolidation_scope": "consolidated", "mapping_confidence": PER_SHARE_VERIFIED}


def test_esef_line_items_are_observed_and_a_later_known_item_never_delays_the_row() -> None:
    first, later = "2025-03-01T00:00:00.000000+00:00", "2026-03-01T00:00:00.000000+00:00"
    base = [_esef("Revenue", 100.0, first, flow=True), _esef("EquityAttributableToOwnersOfParent", 50.0, first, flow=False)]
    items = [_esef(concept, -8.0 if name == "gross_buybacks" else 20.0, first, flow=name in (*US_FLOW, *US_PER_SHARE),
                   unit="EUR/shares" if name == "eps_diluted" else "shares" if name == "shares_diluted" else "EUR") for name, concept in IFRS.items()]
    row = src.parse_esef_statement_facts(pd.DataFrame(base + items), CONFIG, source_ref="esef:test")[0]
    period = store._row_period(row, {})

    assert {name: period.status_of(name) for name in LINE_ITEMS} == dict.fromkeys(LINE_ITEMS, "observed")
    assert row["gross_buybacks"] == 8.0  # a payment is stored as the positive outflow
    # A per-share fact the import did not verify (undecoded number or unresolved unit) is unavailable; the other items stay.
    unverified = src.parse_esef_statement_facts(pd.DataFrame(base + [{**item, "mapping_confidence": "manual_review"} for item in items]), CONFIG, source_ref="esef:test")[0]
    assert "eps_diluted" not in unverified and "shares_diluted" not in unverified and unverified["sga"] == 20.0
    late = [item if item["concept"] != "Goodwill" else {**item, "known_at": later} for item in items]
    late_row = src.parse_esef_statement_facts(pd.DataFrame(base + late), CONFIG, source_ref="esef:test")[0]
    assert "goodwill" not in late_row and late_row["known_at"] == first
    # Another currency, a year with no existing field and a second annual context for the same end change nothing.
    sga = _esef("SellingGeneralAndAdministrativeExpense", 9.0, first, flow=True)
    other = [{**item, "unit": "USD"} for item in late] + [{**sga, "start": "2023-12-25"}, {**sga, "start": "2023-01-01", "end": "2023-12-31"}]
    rows = src.parse_esef_statement_facts(pd.DataFrame(base + other), CONFIG, source_ref="esef:test")
    assert [(row["period_end"], row["sga"]) for row in rows] == [("2024-12-31", 20.0)]
    for facts in (base + late, base + other):
        old = src.parse_esef_statement_facts(pd.DataFrame(facts), _before_line_items(CONFIG), source_ref="esef:test")
        assert _existing_fields(src.parse_esef_statement_facts(pd.DataFrame(facts), CONFIG, source_ref="esef:test")) == old
