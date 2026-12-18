"""Canonical stock ratio definitions (one function per calculation, pure, no I/O).

Every function here is the single implementation of its definition; the stock score, the stock
pages and Stock Research all call these. Definitions (owner coordinator addendum 2026-10-09):

* TTM = sum of the last 4 reported quarters, each counted only once its ``known_at`` is on or
  before the decision time; with fewer than 4 quarters the last fiscal year is used and labelled FY.
* ROE = net income attributable to parent (window) / closing parent equity.
* ROIC = NOPAT / closing (equity + interest-bearing debt + leases - cash);
  NOPAT = EBIT x (1 - effective tax rate), the rate clamped to 0..40 %.
* Margins (gross, EBIT, net) = item / revenue over the same window.
* FCF = cash from operations - capex (PP&E and intangibles). FCF yield = FCF / market cap.
* Net debt = interest-bearing debt + lease liabilities (when reported) - cash and short-term investments.
* Net debt / EBITDA uses window EBITDA = EBIT + D&A. Debt / equity = interest-bearing debt / parent equity.
* Market cap = decision-time price x shares of the latest filing known at the decision time.
* EV = market cap + net debt + preferred equity + claims outside parent equity (total assets - total liabilities - parent equity).
  P/E = market cap / income available to ordinary shareholders (reported, or net income to parent - preferred dividends);
  EV/EBIT and EV/Sales follow the same rule; a loss is "not meaningful (loss)", never a negative multiple.
* P/B = market cap / (parent equity - preferred equity); an unreported preferred claim is unknown, not zero. Dividend yield = dividends per share of the trailing 12 months / price.
* Growth = CAGR over the stated window; a zero or negative start is "not meaningful".
* Valuation versus history = percentile of the current multiple within the instrument's own
  point-in-time history; versus peers = median of the peer set excluding the instrument itself.
* Currency: ratios never mix currencies; a mismatch without an FX rate is ``currency_mismatch``.
* Evidence states (``VALUE_STATUSES``): a missing fact is ``unavailable``, never 0; a reported 0 is ``reported_zero``.
* Accounting identities (cash roll-forward, balance identity) and anomaly guards are validations: a failure
  blocks the matched score, it is never clamped into range.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from numbers import Real
from typing import Iterable, Mapping, Sequence

from etf_cockpit.core.values import finite_non_bool_float_or_none

# Statement line items (INT-03): parsed and stored like the fields above; the quality scores below use them.
# F6: sector inputs (REIT FFO legs, bank and insurer lines) follow the same line-item rules.
LINE_ITEM_FLOW_FIELDS = ("sga", "rd_expense", "stock_based_compensation", "gross_buybacks", "share_issuance",
                         "gain_on_property_sales", "real_estate_impairment", "credit_loss_provision", "net_interest_income",
                         "premiums_earned", "claims_incurred", "acquisition_cost_amortization", "preferred_dividends", "net_income_common")
LINE_ITEM_BALANCE_FIELDS = ("current_assets", "current_liabilities", "receivables", "inventory", "retained_earnings", "ppe_net", "goodwill",
                            "intangibles_ex_goodwill", "loans_net", "preferred_equity")
# Per-share items are neither currency amounts nor cumulative: each is reported for its own period and never differenced.
LINE_ITEM_PER_SHARE_FIELDS = ("eps_diluted", "shares_diluted", "eps_basic", "shares_basic")
LINE_ITEM_FIELDS = LINE_ITEM_FLOW_FIELDS + LINE_ITEM_BALANCE_FIELDS + LINE_ITEM_PER_SHARE_FIELDS
FLOW_FIELDS = (
    "revenue",
    "gross_profit",
    "ebit",
    "da",
    "pretax_income",
    "income_tax",
    "interest_expense",
    "net_income_parent",
    "cfo",
    "capex",
    "capex_extra",
    "dividends_paid",
    "cfi",  # accounting-identity legs (cash roll-forward); signed as reported
    "cff",
    "fx_effect",
    *LINE_ITEM_FLOW_FIELDS,
)
BALANCE_FIELDS = (
    "equity_parent",
    "minority_interest",
    "temporary_equity",
    "ib_debt",
    "lease_liabilities",
    "cash_sti",
    "cash",
    "total_assets",
    "total_liabilities",  # accounting-identity leg (balance identity)
    "shares_outstanding",
    *LINE_ITEM_BALANCE_FIELDS,
)
PERIOD_FIELDS = FLOW_FIELDS + BALANCE_FIELDS + LINE_ITEM_PER_SHARE_FIELDS

OK = "ok"
NOT_MEANINGFUL = "not_meaningful"
UNAVAILABLE = "unavailable"

# Evidence states of one financial fact (Blueprint Part 1 §3/§5). "observed" and "reported_zero" are
# facts as reported; "derived" was computed from reported facts; nothing is ever filled in with 0.
VALUE_STATUSES = (
    "observed",
    "reported_zero",
    "derived",
    "estimated_scenario",
    "partial",
    "unavailable",
    "not_applicable",
    "conflicted",
    "stale",
    "invalid",
)
# Only these states may feed a ratio; every other state is reported as such and never used as a number.
USABLE_STATUSES = ("observed", "reported_zero", "derived")
FCF_PROXY_LABEL = "CFO−capex, not FCFE"


@dataclass(frozen=True)
class Period:
    """One reported period of one instrument; ``values`` holds only fields that were reported."""

    period_end: date
    period_type: str  # "Q" quarter, "FY" fiscal year, "SHARES" filing instant
    known_at: datetime
    currency: str
    source: str
    values: Mapping[str, float]
    field_sources: Mapping[str, str] = field(default_factory=dict)
    source_ref: str = ""
    value_status: Mapping[str, str] = field(default_factory=dict)  # per-field state when not plain "observed"
    available_at: datetime | None = None  # optional source publication or availability time

    def has_numeric(self, *names: str) -> bool:
        """Every name carries a finite number, whatever its evidence state."""

        return all(_finite(self.values.get(name)) is not None for name in names)

    def usable(self, name: str) -> bool:
        """A finite number whose explicit evidence state allows use (stale, invalid, partial, conflicted... do not)."""

        explicit = str(self.value_status.get(name) or "")
        return (_finite(self.values.get(name)) is not None
                and (not explicit or explicit in USABLE_STATUSES)
                and self.status_of(name) in USABLE_STATUSES)

    def has(self, *names: str) -> bool:
        return all(self.usable(name) for name in names)

    def blocked_state(self, name: str) -> str | None:
        """The explicit non-usable state of a field (number or not), else None."""

        if str(self.values.get(f"__currency_{name}") or "") == "currency_mismatch":
            return "conflicted"
        explicit = str(self.value_status.get(name) or "")
        if explicit and explicit not in USABLE_STATUSES:
            return explicit
        return None

    def status_of(self, name: str) -> str:
        """Evidence state of one field: missing is ``unavailable`` (never 0), a reported 0 is ``reported_zero``."""

        if str(self.values.get(f"__currency_{name}") or "") == "currency_mismatch":
            return "conflicted"
        explicit = str(self.value_status.get(name) or "")
        if explicit in VALUE_STATUSES:
            return explicit
        number = _finite(self.values.get(name))
        if number is None:
            return "unavailable"
        return "reported_zero" if number == 0.0 else "observed"

    def source_of(self, name: str) -> str:
        return str(self.field_sources.get(name) or self.source)


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    value: float | None
    unit: str  # ratio | multiple | money | count | percentile
    status: str  # ok | not_meaningful | unavailable
    reason: str | None = None
    basis: str | None = None  # TTM | FY | latest balance | spot
    as_of: str | None = None  # period end or price date, ISO
    currency: str | None = None
    source: str | None = None
    formula: str = ""

    @property
    def available(self) -> bool:
        return self.status == OK and self.value is not None


@dataclass(frozen=True)
class Window:
    basis: str  # TTM | FY
    end: date
    periods: tuple[Period, ...]
    currency: str
    known_at: datetime

    @property
    def sources(self) -> tuple[str, ...]:
        return tuple(sorted({period.source for period in self.periods}))


def _finite(value: object) -> float | None:
    return finite_non_bool_float_or_none(value)  # a flag is not a reported amount


def as_utc(value: object) -> datetime | None:
    """Parse an ISO date/time (or datetime) to an aware UTC datetime; a bare date is end of that day."""

    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, 23, 59, 59, tzinfo=timezone.utc)
    text = str(value).strip()
    if not text or text.lower() in {"nan", "nat", "none"}:
        return None
    try:
        if len(text) == 10:
            parsed = date.fromisoformat(text)
            return datetime(parsed.year, parsed.month, parsed.day, 23, 59, 59, tzinfo=timezone.utc)
        parsed_dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed_dt if parsed_dt.tzinfo else parsed_dt.replace(tzinfo=timezone.utc)


def _unavailable(key: str, label: str, reason: str, *, formula: str = "", unit: str = "ratio") -> Metric:
    return Metric(key, label, None, unit, UNAVAILABLE, reason, formula=formula)


def _not_meaningful(key: str, label: str, reason: str, *, formula: str = "", unit: str = "ratio") -> Metric:
    return Metric(key, label, None, unit, NOT_MEANINGFUL, reason, formula=formula)


def _ok(key: str, label: str, value: float, unit: str, *, formula: str) -> Metric:
    """The one constructor of an ``ok`` metric: a value outside the representable range is never ok."""

    if not math.isfinite(value):
        return _not_meaningful(key, label, "result is outside the representable range", formula=formula, unit=unit)
    return Metric(key, label, value, unit, OK, formula=formula)


# ---------------------------------------------------------------------------------------------
# Point-in-time period selection
# ---------------------------------------------------------------------------------------------


def statement_usable_at(known_at: datetime, available_at: datetime | None) -> datetime:
    """Earliest cutoff at which a statement with these timestamps may be used."""
    return max(known_at, available_at) if available_at is not None else known_at


def known_periods(periods: Iterable[Period], decision_time: datetime) -> list[Period]:
    """Latest known statement versions; share publications use ``latest_reported_shares``."""

    best: dict[tuple[date, str], Period] = {}
    for period in periods:
        if period.period_type == "SHARES":
            continue
        usable_at = statement_usable_at(period.known_at, period.available_at)
        if usable_at > decision_time:
            continue
        key = (period.period_end, period.period_type)
        current = best.get(key)
        source = period.source.casefold()
        current_source = current.source.casefold() if current is not None else ""
        source_rank = int(any(token in source for token in ("sec", "esef", "oam", "filing", "official")))
        current_rank = int(any(token in current_source for token in ("sec", "esef", "oam", "filing", "official")))
        candidate_key = (source_rank, source, period.source_ref)
        current_key = (current_rank, current_source, current.source_ref) if current is not None else None
        current_usable_at = statement_usable_at(current.known_at, current.available_at) if current is not None else None
        if current_usable_at is None or usable_at > current_usable_at or (
            usable_at == current_usable_at and candidate_key > current_key
        ):
            best[key] = period
    return sorted(best.values(), key=lambda item: (item.period_end, item.period_type))


def flow_window(
    periods: Sequence[Period],
    fields: Sequence[str],
    *,
    quarters: int = 4,
    span_days: tuple[int, int] = (240, 300),
) -> Window | None:
    """Select the latest TTM/FY basis first, then require every field to be usable.

    Incomplete quarterly history can use FY; an unusable selected window cannot
    fall back to an older window or skip an intervening invalid quarter.
    """

    quarterly_by_end = {
        p.period_end: p for p in sorted(
            (p for p in periods if p.period_type == "Q"),
            key=lambda p: (p.known_at, p.source, p.source_ref),
        )
    }
    quarterly = sorted(quarterly_by_end.values(), key=lambda p: p.period_end, reverse=True)
    ttm: Window | None = None
    if len(quarterly) >= quarters:
        chosen = quarterly[:quarters]
        ordered = sorted(chosen, key=lambda item: item.period_end)
        gaps = [(b.period_end - a.period_end).days for a, b in zip(ordered, ordered[1:])]
        span = (ordered[-1].period_end - ordered[0].period_end).days
        currencies = {p.currency for p in ordered}
        if all(55 <= gap <= 130 for gap in gaps) and span_days[0] <= span <= span_days[1] and len(currencies) == 1:
            ttm = Window("TTM", ordered[-1].period_end, tuple(ordered), ordered[-1].currency, max(p.known_at for p in ordered))
    annual = [p for p in periods if p.period_type == "FY"]
    annual.sort(key=lambda item: (item.period_end, item.known_at), reverse=True)
    fiscal = Window("FY", annual[0].period_end, (annual[0],), annual[0].currency, annual[0].known_at) if annual else None
    selected = ttm if ttm and (fiscal is None or ttm.end >= fiscal.end) else fiscal
    return selected if selected and all(p.has(*fields) for p in selected.periods) else None


def window_sum(window: Window, name: str) -> float | None:
    values = [_finite(period.values.get(name)) for period in window.periods]
    if any(value is None for value in values):
        return None
    return float(sum(values))  # type: ignore[arg-type]


def source_label(window: Window) -> str:
    return "+".join(window.sources)


def balance_near(periods: Sequence[Period], target: date, names: Sequence[str], *, tolerance_days: int = 40) -> Period | None:
    """The statement period closest to ``target``, within the tolerance.

    The nearest reporting period decides: if its evidence state is not usable the result is None, an
    older or farther balance never stands in for it.
    """

    # Share-count publications are not balance-sheet reporting periods.
    best = min(
        (p for p in periods if p.period_type != "SHARES"
         and abs((p.period_end - target).days) <= tolerance_days),
        key=lambda p: (abs((p.period_end - target).days), -p.known_at.timestamp(),
                       p.period_type != "FY", p.source, p.source_ref),
        default=None,
    )
    return best if best is not None and best.has(*names) else None


def opening_balance(periods: Sequence[Period], window_end: date, names: Sequence[str]) -> Period | None:
    """Balance sheet one year before the window end (the opening of a TTM/FY window)."""

    return balance_near(periods, window_end - timedelta(days=365), names)


def latest_balance(periods: Sequence[Period], names: Sequence[str]) -> Period | None:
    """Latest statement period; unusable or missing fields yield None without older fallback."""

    candidates = [period for period in periods if period.period_type != "SHARES"]
    latest = max(candidates, key=lambda item: (item.period_end, item.known_at, item.period_type == "FY",
                                              item.source, item.source_ref), default=None)
    return latest if latest is not None and latest.has(*names) else None


def latest_reported_shares(periods: Sequence[Period], decision_time: datetime) -> Period | None:
    """Latest reported-share publication known at the decision, then its most recent instant.

    Only explicit reported-share provenance (sec_dei, esef_reported, sec_cover: the per-class cover counts of an issuer
    that sources.share_class_terms names) qualifies; a provider or
    statement count never hides it. A derived count or ambiguous latest filing fails closed
    without an older fallback.
    """
    candidates = [p for p in periods if (p.period_type == "SHARES" or "shares_outstanding" in p.values
                                        or "shares_outstanding" in p.value_status)
                  and p.source_of("shares_outstanding") in ("sec_dei", "esef_reported", "sec_cover")
                  and p.known_at <= decision_time and (p.available_at or p.known_at) <= decision_time
                  and p.period_end <= (p.available_at or p.known_at).date()]
    if not candidates:
        return None
    latest_key = max((p.available_at or p.known_at, p.period_end) for p in candidates)
    latest = [p for p in candidates if (p.available_at or p.known_at, p.period_end) == latest_key]
    if any(p.status_of("shares_outstanding") != "observed" or not p.has("shares_outstanding")
           or p.values["shares_outstanding"] <= 0 for p in latest):
        return None
    return latest[0] if len({p.values["shares_outstanding"] for p in latest}) == 1 else None


def share_count_is_stale(publication: Period, when: datetime, max_age_days: int) -> bool:
    """True when the latest reported share count was published more than ``max_age_days`` before ``when``."""
    return (when - (publication.available_at or publication.known_at)).days > max_age_days


# ---------------------------------------------------------------------------------------------
# Currency
# ---------------------------------------------------------------------------------------------


def minor_unit(currency: str, table: Mapping[str, Sequence[object]]) -> tuple[str, float]:
    """``GBp`` -> (``GBP``, 0.01); a major currency maps to itself with factor 1."""

    entry = table.get(currency)
    if entry:
        return str(entry[0]), float(entry[1])  # type: ignore[arg-type]
    return currency, 1.0


def to_currency(
    amount: float | None,
    source_currency: str,
    target_currency: str,
    *,
    fx_rate: float | None,
    minor_units: Mapping[str, Sequence[object]],
) -> tuple[float | None, str | None]:
    """Convert ``amount``; ``fx_rate`` is target units per one source major unit at the same date.

    Returns ``(value, reason)``. Same major currency needs no rate; otherwise a missing rate gives
    ``currency_mismatch``. Minor units (GBp) are scaled to the major unit first.
    """

    amount = _finite(amount)
    if amount is None:
        return None, "amount_unavailable"
    major, factor = minor_unit(source_currency, minor_units)
    scaled = amount * factor
    target_major, target_factor = minor_unit(target_currency, minor_units)
    scaled = scaled / target_factor if target_factor != 1.0 else scaled
    if major == target_major:
        return scaled, None
    rate = _finite(fx_rate)
    if rate is None or rate <= 0:
        return None, "currency_mismatch"
    return scaled * rate, None


# ---------------------------------------------------------------------------------------------
# Pure formulas
# ---------------------------------------------------------------------------------------------


def roe(net_income_parent: float | None, equity_open: float | None, equity_close: float | None) -> Metric:
    key, label, formula = "roe", "Return on equity", "net_income / equity"
    if (_finite(net_income_parent) is None or _finite(equity_close) is None
            or (equity_open is not None and _finite(equity_open) is None)):
        return _unavailable(key, label, "needs net income to parent and closing parent equity", formula=formula)
    if equity_close <= 0:
        return _not_meaningful(key, label, "closing parent equity was zero or negative", formula=formula)
    return _ok(key, label, float(net_income_parent) / float(equity_close), "ratio", formula=formula)


def effective_tax_rate(income_tax: float | None, pretax_income: float | None) -> float | None:
    """Tax / pretax income clamped to 0..40 %; a non-positive pretax income gives 0 (no tax shield assumed)."""

    if _finite(income_tax) is None or _finite(pretax_income) is None:
        return None
    if pretax_income <= 0:
        return 0.0
    return min(max(income_tax / pretax_income, 0.0), 0.40)


def nopat(ebit: float | None, tax_rate: float | None) -> float | None:
    if _finite(ebit) is None or _finite(tax_rate) is None:
        return None
    return ebit * (1.0 - tax_rate)


def invested_capital(equity: float | None, ib_debt: float | None, lease: float | None, cash: float | None) -> float | None:
    """equity + interest-bearing debt + leases (when reported) - cash and short-term investments."""

    if (_finite(equity) is None or _finite(ib_debt) is None or _finite(cash) is None
            or (lease is not None and _finite(lease) is None)):
        return None
    return equity + ib_debt + (lease or 0.0) - cash


def roic(nopat_value: float | None, capital_open: float | None, capital_close: float | None) -> Metric:
    """Closing-capital ROIC; capital_open is validated (finite, positive) and is not part of the denominator."""

    key, label = "roic", "Return on invested capital"
    formula = "NOPAT / invested_capital"
    if (_finite(nopat_value) is None or _finite(capital_close) is None
            or (capital_open is not None and _finite(capital_open) is None)):
        return _unavailable(key, label, "needs NOPAT and closing invested capital", formula=formula)
    if capital_close <= 0:
        return _not_meaningful(key, label, "closing invested capital is zero or negative", formula=formula)
    if capital_open is not None and capital_open <= 0:
        # a negative or zero endpoint makes the capital base of the window meaningless, whichever end it is
        return _not_meaningful(key, label, "opening invested capital is zero or negative", formula=formula)
    return _ok(key, label, nopat_value / capital_close, "ratio", formula=formula)


def margin(key: str, label: str, item: float | None, revenue: float | None) -> Metric:
    formula = f"{label.lower()} / revenue over the same window"
    if _finite(item) is None or _finite(revenue) is None:
        return _unavailable(key, label, "needs the item and revenue in the same window", formula=formula)
    if revenue <= 0:
        return _not_meaningful(key, label, "revenue is zero or negative", formula=formula)
    return _ok(key, label, item / revenue, "ratio", formula=formula)


def free_cash_flow(cfo: float | None, capex: float | None) -> float | None:
    """Cash from operations - capex, where capex is the (positive) outflow for PP&E and intangibles."""

    if _finite(cfo) is None or _finite(capex) is None:
        return None
    return cfo - abs(capex)


def net_debt(ib_debt: float | None, lease: float | None, cash: float | None) -> float | None:
    if (_finite(ib_debt) is None or _finite(cash) is None
            or (lease is not None and _finite(lease) is None)):
        return None
    return ib_debt + (lease or 0.0) - cash


def ebitda(ebit: float | None, da: float | None) -> float | None:
    if _finite(ebit) is None or _finite(da) is None:
        return None
    return ebit + abs(da)


def net_debt_to_ebitda(net_debt_value: float | None, ebitda_value: float | None) -> Metric:
    key, label, formula = "net_debt_to_ebitda", "Net debt / EBITDA", "net debt / (EBIT + D&A) over the window"
    if _finite(net_debt_value) is None or _finite(ebitda_value) is None:
        return _unavailable(key, label, "needs net debt and EBIT plus D&A", formula=formula, unit="multiple")
    if ebitda_value <= 0:
        return _not_meaningful(key, label, "EBITDA is zero or negative", formula=formula, unit="multiple")
    return _ok(key, label, net_debt_value / ebitda_value, "multiple", formula=formula)


def debt_to_equity(ib_debt: float | None, equity_parent: float | None) -> Metric:
    key, label, formula = "debt_to_equity", "Debt / equity", "interest-bearing debt / parent equity"
    if _finite(ib_debt) is None or _finite(equity_parent) is None:
        return _unavailable(key, label, "needs interest-bearing debt and parent equity", formula=formula, unit="multiple")
    if equity_parent <= 0:
        return _not_meaningful(key, label, "parent equity is zero or negative", formula=formula, unit="multiple")
    return _ok(key, label, ib_debt / equity_parent, "multiple", formula=formula)


def market_cap(price: float | None, shares: float | None) -> float | None:
    if not isinstance(price, Real) or not isinstance(shares, Real):
        return None
    price = finite_non_bool_float_or_none(price)
    shares = finite_non_bool_float_or_none(shares)
    if price is None or shares is None or price <= 0 or shares <= 0:
        return None
    value = price * shares
    return value if math.isfinite(value) and value > 0 else None


def enterprise_value(mcap: float | None, net_debt_value: float | None, minority: float | None) -> float | None:
    minority = 0.0 if minority is None else minority
    if not all(isinstance(value, Real) for value in (mcap, net_debt_value, minority)):
        return None
    mcap = finite_non_bool_float_or_none(mcap)
    net_debt_value = finite_non_bool_float_or_none(net_debt_value)
    minority = finite_non_bool_float_or_none(minority)
    if mcap is None or net_debt_value is None or minority is None:
        return None
    return _finite(mcap + net_debt_value + minority)


def multiple(key: str, label: str, numerator: float | None, denominator: float | None, *, formula: str, denominator_name: str) -> Metric:
    """numerator / denominator where a non-positive denominator is a loss/negative base, never a negative multiple."""

    if _finite(numerator) is None or _finite(denominator) is None:
        return _unavailable(key, label, f"needs {denominator_name} and the numerator in one currency", formula=formula, unit="multiple")
    if denominator <= 0:
        return _not_meaningful(key, label, f"not meaningful (loss): {denominator_name} is zero or negative", formula=formula, unit="multiple")
    if numerator <= 0:
        return _not_meaningful(key, label, "not meaningful: the numerator (market cap or enterprise value) is zero or negative", formula=formula, unit="multiple")
    return _ok(key, label, numerator / denominator, "multiple", formula=formula)


def yield_of(key: str, label: str, amount: float | None, mcap: float | None, *, formula: str) -> Metric:
    if _finite(amount) is None or _finite(mcap) is None:
        return _unavailable(key, label, "needs the amount and market cap", formula=formula)
    if mcap <= 0:
        return _unavailable(key, label, "market cap is not positive", formula=formula)
    return _ok(key, label, amount / mcap, "ratio", formula=formula)


def dividend_yield(dividends_per_share_12m: float | None, price: float | None) -> Metric:
    key, label, formula = "dividend_yield", "Dividend yield", "dividends per share paid over the trailing 12 months / price"
    if _finite(dividends_per_share_12m) is None or _finite(price) is None or price <= 0:
        return _unavailable(key, label, "needs dividends per share (12 months) and a price", formula=formula)
    if dividends_per_share_12m < 0:
        return _not_meaningful(key, label, "trailing dividends per share are negative", formula=formula)
    return _ok(key, label, dividends_per_share_12m / price, "ratio", formula=formula)


def cagr(start: float | None, end: float | None, years: float, *, key: str, label: str) -> Metric:
    formula = f"(end / start)^(1 / {years:g} years) - 1"
    if _finite(start) is None or _finite(end) is None or _finite(years) is None or years <= 0:
        return _unavailable(key, label, "needs the first and last value of the window", formula=formula)
    if start <= 0 or end <= 0:
        return _not_meaningful(key, label, "start or end value is zero or negative", formula=formula)
    try:
        value = math.expm1((math.log(end) - math.log(start)) / years)
    except OverflowError:
        value = math.inf
    if not math.isfinite(value):
        return _not_meaningful(key, label, "growth rate is outside the representable range", formula=formula)
    return _ok(key, label, value, "ratio", formula=formula)


def percentile_rank(history: Sequence[float], current: float | None) -> float | None:
    """Share of historical observations at or below ``current`` (0 cheapest .. 1 dearest)."""

    if _finite(current) is None:
        return None
    values = [v for v in (_finite(item) for item in history) if v is not None]
    if not values:
        return None
    return sum(1 for item in values if item <= current) / len(values)


def median(values: Iterable[float | None]) -> float | None:
    clean = sorted(v for v in (_finite(item) for item in values) if v is not None)
    if not clean:
        return None
    middle = len(clean) // 2
    return clean[middle] if len(clean) % 2 else (clean[middle - 1] + clean[middle]) / 2.0


def implied_growth_from_pe(pe: float | None, payout: float | None, cost_of_equity: float | None) -> Metric:
    """Growth g implied by a trailing P/E under the Gordon model: P/E = payout * (1 + g) / (r - g).

    Solving gives g = (r * P/E - payout) / (P/E + payout).  The numerator carries (1 + g) because a trailing
    P/E divides price by last year's earnings while the Gordon price discounts next year's dividend.  r must come
    from configuration; g at or below -100 % (or r at or below -100 %) is never presented as an available value.
    """

    key, label, formula = "implied_growth_pe", "Implied growth (P/E)", "g = (r * P/E - payout) / (P/E + payout), from trailing P/E = payout * (1 + g) / (r - g)"
    if _finite(cost_of_equity) is None:
        return _unavailable(key, label, "cost of equity is not configured (configs/stock_fundamentals_v1.yaml valuation.cost_of_equity)", formula=formula)
    if _finite(pe) is None:
        return _unavailable(key, label, "needs a meaningful P/E", formula=formula)
    if _finite(payout) is None or payout <= 0:
        return _unavailable(key, label, "needs a positive payout ratio (dividends / net income)", formula=formula)
    if cost_of_equity <= -1.0 or pe <= 0:
        return _not_meaningful(key, label, "cost of equity or P/E is outside the valid Gordon range", formula=formula)
    g = (cost_of_equity - payout / pe) / (1.0 + payout / pe)  # divided through by P/E: no overflow for large P/E
    if not math.isfinite(g) or g <= -1.0 or g >= cost_of_equity:
        return _not_meaningful(key, label, "implied growth is not between -100 % and the cost of equity", formula=formula)
    return _ok(key, label, g, "ratio", formula=formula)


def _dcf_value(fcf0: float, growth: float, cost: float, years: int, terminal: float) -> float:
    present = 0.0
    cash = fcf0
    for year in range(1, years + 1):
        cash *= 1.0 + growth
        present += cash / (1.0 + cost) ** year
    terminal_value = cash * (1.0 + terminal) / (cost - terminal)
    return present + terminal_value / (1.0 + cost) ** years


def implied_growth_from_dcf(
    mcap: float | None,
    fcf: float | None,
    cost_of_equity: float | None,
    terminal_growth: float | None,
    stage1_years: int,
) -> Metric:
    """Stage-1 FCF growth g such that the 2-stage DCF of FCF at ``cost_of_equity`` equals the market cap."""

    key, label = "implied_growth_dcf", "Implied growth (2-stage DCF)"
    formula = f"g such that sum FCF(1+g)^t/(1+r)^t over {stage1_years} years + terminal value = market cap"
    if _finite(cost_of_equity) is None or _finite(terminal_growth) is None:
        missing = "cost of equity" if _finite(cost_of_equity) is None else "terminal growth"
        return _unavailable(key, label, f"{missing} is not configured (configs/stock_fundamentals_v1.yaml valuation)", formula=formula)
    if isinstance(stage1_years, bool) or not isinstance(stage1_years, int) or stage1_years <= 0:
        return _unavailable(key, label, "stage-1 years must be a positive integer", formula=formula)
    if terminal_growth >= cost_of_equity or terminal_growth <= -1.0 or cost_of_equity <= -1.0:
        return _unavailable(key, label, "terminal growth must be above -100 % and below the cost of equity", formula=formula)
    if _finite(mcap) is None or _finite(fcf) is None:
        return _unavailable(key, label, "needs market cap and free cash flow", formula=formula)
    if fcf <= 0 or mcap <= 0:
        return _not_meaningful(key, label, "free cash flow or market cap is zero or negative", formula=formula)
    low, high = -0.5, 1.0
    if _dcf_value(fcf, low, cost_of_equity, stage1_years, terminal_growth) > mcap:
        return _not_meaningful(key, label, "market cap is below the DCF value even at -50 % growth", formula=formula)
    if _dcf_value(fcf, high, cost_of_equity, stage1_years, terminal_growth) < mcap:
        return _not_meaningful(key, label, "market cap needs more than +100 % stage-1 growth", formula=formula)
    for _ in range(80):
        mid = (low + high) / 2.0
        if _dcf_value(fcf, mid, cost_of_equity, stage1_years, terminal_growth) < mcap:
            low = mid
        else:
            high = mid
    return _ok(key, label, (low + high) / 2.0, "ratio", formula=formula)


# ---------------------------------------------------------------------------------------------
# Evidence states, accounting identities and anomaly guards (P1-08..P1-16)
# ---------------------------------------------------------------------------------------------


def metric_value_status(metric: Metric) -> str:
    """Evidence state of a computed metric, kept apart from its ok / not_meaningful / unavailable status."""

    reason = str(metric.reason or "").casefold()
    if metric.status == OK and metric.value is not None:
        return "derived"
    if metric.status == NOT_MEANINGFUL:
        return "not_applicable"
    if "stale report" in reason or reason.startswith("stale"):
        return "stale"
    for state in ("stale", "invalid", "conflicted", "partial", "not_applicable"):
        if f" is {state};" in reason:  # "<fact> for the period ending <date> is <state>; a fact in that state is not used"
            return state
    if "mismatch" in reason or "conflict" in reason:
        return "conflicted"
    if "partial" in reason:
        return "partial"
    return "unavailable"


@dataclass(frozen=True)
class IdentityCheck:
    """Result of one accounting identity or anomaly guard; ``failed`` blocks the matched score."""

    name: str
    status: str  # ok | failed | unavailable
    reason: str | None = None
    difference: float | None = None

    @property
    def blocks(self) -> bool:
        return self.status == "failed"


def _tolerance(scale: float, relative: float, absolute: float) -> float:
    return max(absolute, relative * abs(scale))


def cash_rollforward_check(
    opening_cash: float | None,
    cfo: float | None,
    cfi: float | None,
    cff: float | None,
    fx_effect: float | None,
    closing_cash: float | None,
    *,
    relative_tolerance: float = 0.01,
    absolute_tolerance: float = 1.0,
) -> IdentityCheck:
    """opening + CFO + CFI + CFF + FX effect = closing; a missing leg is unavailable, never 0."""

    name = "cash_rollforward"
    legs = {"opening cash": opening_cash, "CFO": cfo, "CFI": cfi, "CFF": cff, "FX effect": fx_effect, "closing cash": closing_cash}
    missing = [label for label, value in legs.items() if _finite(value) is None]
    if missing:
        return IdentityCheck(name, "unavailable", "cash roll-forward needs " + ", ".join(missing))
    expected = float(opening_cash) + float(cfo) + float(cfi) + float(cff) + float(fx_effect)  # type: ignore[arg-type]
    difference = float(closing_cash) - expected  # type: ignore[arg-type]
    if not math.isfinite(difference):
        return IdentityCheck(name, "failed", "identity legs are outside the representable range")
    if abs(difference) > _tolerance(float(closing_cash), relative_tolerance, absolute_tolerance):  # type: ignore[arg-type]
        return IdentityCheck(name, "failed", f"closing cash differs from the roll-forward by {difference:,.2f}", difference)
    return IdentityCheck(name, "ok", None, difference)


def balance_identity_check(
    total_assets: float | None,
    total_liabilities: float | None,
    equity_parent: float | None,
    non_controlling_interest: float | None,
    *,
    temporary_equity: float | None = None,
    relative_tolerance: float = 0.01,
    absolute_tolerance: float = 1.0,
) -> IdentityCheck:
    """assets = liabilities + parent equity + non-controlling interest (+ reported temporary equity)."""

    name = "balance_identity"
    legs = {"total assets": total_assets, "total liabilities": total_liabilities, "parent equity": equity_parent, "non-controlling interest": non_controlling_interest}
    missing = [label for label, value in legs.items() if _finite(value) is None]
    if missing:
        return IdentityCheck(name, "unavailable", "balance identity needs " + ", ".join(missing))
    difference = float(total_assets) - (float(total_liabilities) + float(equity_parent) + float(non_controlling_interest))  # type: ignore[arg-type]
    if not math.isfinite(difference):
        return IdentityCheck(name, "failed", "identity legs are outside the representable range")
    tolerance = _tolerance(float(total_assets), relative_tolerance, absolute_tolerance)  # type: ignore[arg-type]
    if abs(difference) > tolerance:
        temporary = _finite(temporary_equity)
        if temporary is not None and temporary > 0 and abs(difference - temporary) <= tolerance:
            return IdentityCheck(name, "ok", None, difference - temporary)
        return IdentityCheck(name, "failed", f"assets differ from liabilities + equity + NCI by {difference:,.2f}", difference)
    return IdentityCheck(name, "ok", None, difference)


def anomaly_guards(
    *,
    equity: float | None = None,
    total_assets: float | None = None,
    cash: float | None = None,
    denominators: Mapping[str, float | None] | None = None,
    scale: float | None = None,
    tiny_ratio: float = 1e-3,
) -> tuple[IdentityCheck, ...]:
    """Negative equity, cash above total assets and tiny denominators (relative to ``scale``, e.g. revenue)."""

    checks: list[IdentityCheck] = []
    if _finite(equity) is not None and float(equity) < 0:  # type: ignore[arg-type]
        checks.append(IdentityCheck("negative_equity", "failed", "parent equity is negative"))
    if _finite(cash) is not None and _finite(total_assets) is not None and float(cash) > float(total_assets):  # type: ignore[arg-type]
        checks.append(IdentityCheck("cash_above_assets", "failed", "cash exceeds total assets"))
    base = _finite(scale)
    if base is not None and base > 0:
        for label, value in (denominators or {}).items():
            number = _finite(value)
            if number is not None and abs(number) < tiny_ratio * base:
                checks.append(IdentityCheck(f"tiny_denominator:{label}", "failed", f"{label} is below {tiny_ratio:.2%} of the scale; a ratio on it is not reliable"))
    return tuple(checks)


def accruals_ratio(net_income: float | None, cfo: float | None, average_assets: float | None) -> Metric:
    key, label, formula = "accruals", "Accruals ratio", "(net income - CFO) / average total assets"
    if _finite(net_income) is None or _finite(cfo) is None or _finite(average_assets) is None:
        return _unavailable(key, label, "needs net income, CFO and total assets", formula=formula)
    if average_assets <= 0:
        return _not_meaningful(key, label, "total assets are zero or negative", formula=formula)
    return _ok(key, label, (net_income - cfo) / average_assets, "ratio", formula=formula)


def cash_conversion(cfo: float | None, net_income: float | None) -> Metric:
    key, label, formula = "cash_conversion", "Cash conversion", "CFO / net income to parent"
    if _finite(cfo) is None or _finite(net_income) is None:
        return _unavailable(key, label, "needs CFO and net income", formula=formula)
    if net_income <= 0:
        return _not_meaningful(key, label, "not meaningful (loss): net income is zero or negative", formula=formula)
    return _ok(key, label, cfo / net_income, "ratio", formula=formula)


def interest_cover(ebit: float | None, interest_expense: float | None) -> Metric:
    key, label, formula = "interest_cover", "Interest cover", "EBIT / interest expense"
    if _finite(ebit) is None or _finite(interest_expense) is None:
        return _unavailable(key, label, "needs EBIT and interest expense", formula=formula, unit="multiple")
    if abs(interest_expense) <= 0:
        return _not_meaningful(key, label, "interest expense is zero: no cover multiple", formula=formula, unit="multiple")
    return _ok(key, label, ebit / abs(interest_expense), "multiple", formula=formula)


def split_factor(splits: Sequence[tuple[date, float]], after: date, through: date) -> float:
    """Shares per pre-split share for the splits dated in (``after``, ``through``]; 1.0 when none."""

    return math.prod(ratio for day, ratio in splits if after < day <= through)


def dilution(shares_open: float | None, shares_close: float | None) -> Metric:
    key, label, formula = "dilution", "Share dilution", "closing shares / opening shares - 1"
    if _finite(shares_open) is None or _finite(shares_close) is None:
        return _unavailable(key, label, "needs the opening and closing share count", formula=formula)
    if shares_open <= 0 or shares_close <= 0:
        return _not_meaningful(key, label, "share count is zero or negative", formula=formula)
    return _ok(key, label, shares_close / shares_open - 1.0, "ratio", formula=formula)


SECTOR_REASON = "banks and insurers: the statement lines of this formula are not defined for financial institutions"


def _lacking(names: Sequence[str], *periods: Mapping[str, float]) -> list[str]:
    """Names missing (not a finite number) in any of the usable-value mappings, sorted; never filled with 0."""

    return sorted({name for period in periods for name in names if _finite(period.get(name)) is None})


def piotroski_f(cur: Mapping[str, float], prev: Mapping[str, float], *, sector_applicable: bool = True) -> Metric:
    """Piotroski F: count of 9 passed tests on two consecutive fiscal years (usable values of each year)."""

    key, label, unit = "piotroski_f", "Piotroski F-score", "count"
    formula = ("ROA > 0; CFO > 0; ROA up; CFO / assets > ROA; interest-bearing debt / assets down; current ratio up; "
               "no common-equity issuance; gross margin up; revenue / assets up")
    if not sector_applicable:
        return _not_meaningful(key, label, SECTOR_REASON, formula=formula, unit=unit)
    missing = sorted(set(_lacking(("net_income_parent", "cfo", "total_assets", "ib_debt", "current_assets", "current_liabilities",
                                   "gross_profit", "revenue"), cur, prev)) | set(_lacking(("share_issuance",), cur)))
    if missing:
        return _unavailable(key, label, "needs " + ", ".join(missing) + " in the fiscal years", formula=formula, unit=unit)
    if any(item["total_assets"] <= 0 or item["current_liabilities"] <= 0 or item["revenue"] <= 0 for item in (cur, prev)):
        return _not_meaningful(key, label, "total assets, current liabilities or revenue is zero or negative", formula=formula, unit=unit)

    def ratios(item: Mapping[str, float]) -> tuple[float, ...]:
        assets = item["total_assets"]
        return (item["net_income_parent"] / assets, item["cfo"] / assets, item["ib_debt"] / assets,
                item["current_assets"] / item["current_liabilities"], item["gross_profit"] / item["revenue"], item["revenue"] / assets)

    roa, cfo_assets, leverage, current, margin_now, turnover = ratios(cur)
    roa_0, _, leverage_0, current_0, margin_0, turnover_0 = ratios(prev)
    tests = (roa > 0, cur["cfo"] > 0, roa > roa_0, cfo_assets > roa, leverage < leverage_0, current > current_0,
             cur["share_issuance"] <= 0, margin_now > margin_0, turnover > turnover_0)
    return _ok(key, label, float(sum(tests)), unit, formula=formula)


def altman_z(values: Mapping[str, float], mcap: float | None, *, sector_applicable: bool = True) -> Metric:
    """Altman Z (original 1968 form): 1.2 WC/TA + 1.4 RE/TA + 3.3 EBIT/TA + 0.6 market cap/TL + revenue/TA."""

    key, label = "altman_z", "Altman Z-score"
    formula = "1.2 (CA - CL) / TA + 1.4 RE / TA + 3.3 EBIT / TA + 0.6 market cap / TL + revenue / TA"
    if not sector_applicable:
        return _not_meaningful(key, label, SECTOR_REASON, formula=formula)
    missing = _lacking(("current_assets", "current_liabilities", "retained_earnings", "ebit", "revenue", "total_assets",
                        "total_liabilities"), values)
    if _finite(mcap) is None:
        missing.append("market cap")
    if missing:
        return _unavailable(key, label, "needs " + ", ".join(missing), formula=formula)
    if values["total_assets"] <= 0 or values["total_liabilities"] <= 0 or mcap <= 0:
        return _not_meaningful(key, label, "total assets, total liabilities or market cap is zero or negative", formula=formula)
    assets = values["total_assets"]
    z = (1.2 * (values["current_assets"] - values["current_liabilities"]) / assets + 1.4 * values["retained_earnings"] / assets
         + 3.3 * values["ebit"] / assets + 0.6 * mcap / values["total_liabilities"] + values["revenue"] / assets)
    return _ok(key, label, z, "ratio", formula=formula)


def beneish_m(cur: Mapping[str, float], prev: Mapping[str, float], *, sector_applicable: bool = True) -> Metric:
    """Beneish M (8 indices, 1999) on two consecutive fiscal years; TATA = (net income - CFO) / ending total assets."""

    key, label = "beneish_m", "Beneish M-score"
    formula = "-4.84 + 0.920 DSRI + 0.528 GMI + 0.404 AQI + 0.892 SGI + 0.115 DEPI - 0.172 SGAI + 4.679 TATA - 0.327 LVGI"
    if not sector_applicable:
        return _not_meaningful(key, label, SECTOR_REASON, formula=formula)
    missing = sorted(set(_lacking(("revenue", "receivables", "gross_profit", "current_assets", "ppe_net", "total_assets", "da",
                                   "sga", "total_liabilities"), cur, prev)) | set(_lacking(("net_income_parent", "cfo"), cur)))
    if missing:
        return _unavailable(key, label, "needs " + ", ".join(missing) + " in the fiscal years", formula=formula)
    if cur["da"] < 0 or prev["da"] < 0:
        return _unavailable(key, label, "depreciation and amortisation is negative in the fiscal years", formula=formula)
    if any(item["revenue"] <= 0 or item["total_assets"] <= 0 for item in (cur, prev)):
        return _not_meaningful(key, label, "revenue or total assets is zero or negative", formula=formula)
    tata = accruals_ratio(cur["net_income_parent"], cur["cfo"], cur["total_assets"]).value
    if tata is None:
        return _not_meaningful(key, label, "result is outside the representable range", formula=formula)

    def non_current_share(item: Mapping[str, float]) -> float:
        return 1.0 - (item["current_assets"] + item["ppe_net"]) / item["total_assets"]

    try:
        dsri = (cur["receivables"] / cur["revenue"]) / (prev["receivables"] / prev["revenue"])
        gmi = (prev["gross_profit"] / prev["revenue"]) / (cur["gross_profit"] / cur["revenue"])
        aqi = non_current_share(cur) / non_current_share(prev)
        sgi = cur["revenue"] / prev["revenue"]
        depi = (prev["da"] / (prev["da"] + prev["ppe_net"])) / (cur["da"] / (cur["da"] + cur["ppe_net"]))
        sgai = (cur["sga"] / cur["revenue"]) / (prev["sga"] / prev["revenue"])
        lvgi = (cur["total_liabilities"] / cur["total_assets"]) / (prev["total_liabilities"] / prev["total_assets"])
    except ZeroDivisionError:
        return _not_meaningful(key, label, "an index has a zero denominator", formula=formula)
    m = (-4.84 + 0.920 * dsri + 0.528 * gmi + 0.404 * aqi + 0.892 * sgi + 0.115 * depi - 0.172 * sgai + 4.679 * tata
         - 0.327 * lvgi)
    return _ok(key, label, m, "ratio", formula=formula)


def gross_profitability(gross_profit: float | None, total_assets: float | None, *, sector_applicable: bool = True) -> Metric:
    key, label, formula = "gross_profitability", "Gross profitability", "gross profit / total assets"
    if not sector_applicable:
        return _not_meaningful(key, label, SECTOR_REASON, formula=formula)
    if _finite(gross_profit) is None or _finite(total_assets) is None:
        return _unavailable(key, label, "needs gross profit and total assets", formula=formula)
    if total_assets <= 0:
        return _not_meaningful(key, label, "total assets are zero or negative", formula=formula)
    return _ok(key, label, gross_profit / total_assets, "ratio", formula=formula)


def sbc_adjusted_fcf(fcf: float | None, sbc: float | None, *, sector_applicable: bool = True) -> Metric:
    key, label = "sbc_adjusted_fcf", "SBC-adjusted free cash flow"
    formula = f"CFO - capex - stock-based compensation ({FCF_PROXY_LABEL})"
    if not sector_applicable:
        return _not_meaningful(key, label, SECTOR_REASON, formula=formula, unit="money")
    if _finite(fcf) is None or _finite(sbc) is None:
        return _unavailable(key, label, "needs free cash flow and stock-based compensation", formula=formula, unit="money")
    return _ok(key, label, fcf - sbc, "money", formula=formula)


def buyback_yield(gross_buybacks: float | None, mcap: float | None, *, sector_applicable: bool = True) -> Metric:
    key, label, formula = "buyback_yield", "Buyback yield", "gross buybacks / market cap"
    if not sector_applicable:
        return _not_meaningful(key, label, SECTOR_REASON, formula=formula)
    return yield_of(key, label, gross_buybacks, mcap, formula=formula)


def shareholder_yield(dividends: float | None, gross_buybacks: float | None, share_issuance: float | None, mcap: float | None,
                      *, sector_applicable: bool = True) -> Metric:
    key, label, formula = "shareholder_yield", "Shareholder yield", "(dividends + gross buybacks - share issuance) / market cap"
    if not sector_applicable:
        return _not_meaningful(key, label, SECTOR_REASON, formula=formula)
    amounts = (dividends, gross_buybacks, share_issuance)
    total = None if any(_finite(amount) is None for amount in amounts) else dividends + gross_buybacks - share_issuance  # type: ignore[operator]
    return yield_of(key, label, total, mcap, formula=formula)


def price_shares_consistency(
    price: float | None,
    shares: float | None,
    provider_market_cap: float | None,
    *,
    tolerance: float = 0.25,
) -> tuple[bool | None, str | None]:
    """price x shares against an independent market cap; ``None`` when there is nothing to compare."""

    cap = market_cap(price, shares)
    if (cap is None or _finite(provider_market_cap) is None or provider_market_cap <= 0
            or _finite(tolerance) is None or tolerance < 0):
        return None, None
    ratio = cap / provider_market_cap
    if 1.0 / (1.0 + tolerance) <= ratio <= 1.0 + tolerance:
        return True, None
    return False, f"price x shares ({cap:,.0f}) and the provider market cap ({provider_market_cap:,.0f}) differ by more than {tolerance:.0%}"


# ---------------------------------------------------------------------------------------------
# Fiscal calendars (P1-10)
# ---------------------------------------------------------------------------------------------


def ytd_to_discrete(ytd: Mapping[int, float | None]) -> dict[int, float | None]:
    """Cumulative YTD values keyed by quarter number (1..4) to discrete quarters.

    A quarter is only derived when its own and the previous cumulative value are both known, so a
    missing H1 leaves Q2 and Q3 unavailable (never bridged). Example: 100/210/300/410 -> 100/110/90/110.
    """

    out: dict[int, float | None] = {}
    for quarter in (1, 2, 3, 4):
        current = _finite(ytd.get(quarter))
        if quarter == 1:
            out[quarter] = current
            continue
        previous = _finite(ytd.get(quarter - 1))
        out[quarter] = None if current is None or previous is None else current - previous
    return out


def funds_from_operations(net_income: float | None, da: float | None, gains: float | None, impairment: float | None) -> Metric:
    """FFO proxy (Nareit 2018 legs from tagged facts): every leg must be reported; a missing leg is never taken as 0."""

    key, label = "ffo", "Funds from operations (FFO)"
    formula = "net income to parent + D&A - gains on property sales + real-estate impairments"
    if any(_finite(item) is None for item in (net_income, da, gains, impairment)):
        return _unavailable(key, label, "needs net income, D&A, gains on property sales and real-estate impairments", formula=formula, unit="money")
    return _ok(key, label, net_income + da - gains + impairment, "money", formula=formula)


def tangible_equity(equity: float | None, goodwill: float | None, intangibles: float | None) -> float | None:
    if any(_finite(item) is None for item in (equity, goodwill, intangibles)):
        return None
    return equity - goodwill - intangibles


def flow_ratio(key: str, label: str, numerator: float | None, denominator: float | None, *, formula: str, denominator_name: str) -> Metric:
    """A flow over a positive base (average balance or premiums); a non-positive base is not meaningful."""

    if _finite(numerator) is None or _finite(denominator) is None:
        return _unavailable(key, label, f"needs the numerator and {denominator_name}", formula=formula)
    if denominator <= 0:
        return _not_meaningful(key, label, f"{denominator_name} is zero or negative", formula=formula)
    return _ok(key, label, numerator / denominator, "ratio", formula=formula)


def consecutive_fiscal_years(period_ends: Sequence[date], *, span_days: tuple[int, int] = (345, 385)) -> bool:
    """True when every neighbouring fiscal year end is one fiscal year apart (52/53-week years included)."""

    ordered = sorted(period_ends)
    return all(span_days[0] <= (b - a).days <= span_days[1] for a, b in zip(ordered, ordered[1:]))


def with_context(metric: Metric, **changes: object) -> Metric:
    return replace(metric, **changes)  # type: ignore[arg-type]
