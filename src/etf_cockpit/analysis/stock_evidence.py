"""Stock evidence for one instrument: metrics, valuation context and the three score components.

Pure calculation over already-loaded periods and market inputs (no I/O, no clock). The score
(value, quality, analyst revision), the stock pages and Stock Research all read this one result,
so every number has a single calculation path (definitions: ``stock_metrics``).
"""

from __future__ import annotations

import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from etf_cockpit.analysis import stock_metrics as sm
from etf_cockpit.analysis import stock_text as tx
from etf_cockpit.analysis.peer_cohorts import bootstrap_percentile_interval, weighted_empirical_cdf
from etf_cockpit.analysis.stock_metrics import Metric, Period

NO_PERIODS_REASON = "no fundamentals have been loaded for this instrument"
# Cash roll-forward tolerance: the cash-flow statement may include restricted cash that the balance-sheet cash line excludes.
ROLLFORWARD_TOLERANCE = 0.05
DEFAULT_LABEL_BOUNDARIES = (4.0, 5.0, 6.5, 8.0)  # headline label steps (final_label_from_scores); scoring.uncertainty.label_boundaries overrides
# annual statement fields behind each shrinkable input (observation count n = fiscal years carrying all of them)
SHRINK_FIELDS: dict[str, tuple[str, ...]] = {
    "roe": ("net_income_parent", "equity_parent"),
    "roic": ("ebit", "income_tax", "pretax_income", "equity_parent", "ib_debt", "cash_sti"),
    "ebit_margin": ("revenue", "ebit"),
    "fcf_conversion": ("cfo", "capex", "net_income_parent"),
    "revenue_cagr": ("revenue",),
}
ANALYST_MAX_AGE_DAYS = 120  # 90-day estimate lookback plus 30 days; scoring.analyst_revision.max_age_days overrides
PIOTROSKI_FIELDS = ("net_income_parent", "cfo", "total_assets", "ib_debt", "current_assets", "current_liabilities", "gross_profit", "revenue", "share_issuance")
BENEISH_FIELDS = ("revenue", "receivables", "gross_profit", "current_assets", "ppe_net", "total_assets", "da", "sga", "total_liabilities", "net_income_parent", "cfo")
ALTMAN_FIELDS = ("current_assets", "current_liabilities", "retained_earnings", "ebit", "revenue", "total_assets", "total_liabilities")


@dataclass(frozen=True)
class MarketInputs:
    """Valuation data in as-traded share units, restored before construction.

    Stored-series callers use ``stock_universe.as_traded_close``; these prices
    must never be passed to returns, momentum or risk calculations.
    """

    price: float | None = None  # as-traded close in ``price_currency`` (a minor unit such as GBp is allowed)
    price_currency: str | None = None
    price_date: date | None = None
    fx_to_reporting: float | None = None  # reporting-currency units per one major quote-currency unit at ``price_date``
    dividends_per_share_12m: float | None = None  # quote-currency units, trailing 12 months
    dividend_reason: str | None = None
    price_series: tuple[tuple[date, float], ...] = ()  # as-traded month-end closes for valuation history
    shares_fallback: float | None = None
    shares_fallback_known_at: datetime | None = None
    unavailable_reason: str | None = None
    market_cap_provider: float | None = None  # independent provider market cap (reporting currency), consistency check only
    # How the provider cap reached the price date. A cap rolled forward by price alone assumes an unchanged share
    # count: it is a gross-error check (split, ADR, share class), not evidence of the price-date market cap.
    market_cap_provider_basis: str | None = None
    # Evidenced split events (date, new shares per old share) and the first date from which the split history is
    # evidenced. ``None`` means the caller supplies share counts and prices on one basis (no stored price history).
    splits: tuple[tuple[date, float], ...] = ()
    splits_evidenced_from: date | None = None


@dataclass(frozen=True)
class AnalystInputs:
    eps_current: float | None = None
    eps_90d_ago: float | None = None
    revisions_up_30d: float | None = None
    revisions_down_30d: float | None = None
    known_at: datetime | None = None
    source: str = "yfinance"
    unavailable_reason: str | None = None


@dataclass(frozen=True)
class SubScore:
    key: str
    label: str
    value: float | None
    display: str
    score: float | None
    reason: str | None = None
    cohort_level: str | None = None  # industry | sector | region | universe | absolute_unadjusted (no cohort context supplied)
    peer_count: int | None = None
    raw_value: float | None = None  # unshrunk estimate (== value); set only when the input was shrunk
    shrunk_value: float | None = None  # w * raw + (1 - w) * cohort median; the score uses this value
    observations: int | None = None  # annual observations n behind the estimate
    shrink_weight: float | None = None  # w = n / (n + k)
    band_low: float | None = None  # informational p10 of the 0-10 score; never raises the score
    band_high: float | None = None  # informational p90 of the 0-10 score


@dataclass(frozen=True)
class Component:
    key: str
    label: str
    score_10: float | None
    inputs: tuple[SubScore, ...]
    source_id: str
    as_of: str | None
    freshness: str
    why: str
    band_low: float | None = None  # informational uncertainty band of score_10 (weighted from the input bands)
    band_high: float | None = None
    label_stable: bool | None = None  # False when the band spans a label boundary; None = no band to assess
    band_basis: str | None = None

    @property
    def used(self) -> tuple[SubScore, ...]:
        return tuple(item for item in self.inputs if item.score is not None)

    @property
    def missing(self) -> tuple[SubScore, ...]:
        return tuple(item for item in self.inputs if item.score is None)

    @property
    def input_count(self) -> int:
        return len(self.inputs)

    @property
    def used_count(self) -> int:
        return len(self.used)

    @property
    def status(self) -> str:
        if self.freshness == "stale":
            return "stale"
        return "available" if self.score_10 is not None else "unavailable"


@dataclass(frozen=True)
class PeerStat:
    key: str
    own: float | None
    median: float | None
    count: int
    premium: float | None  # own / median - 1


@dataclass(frozen=True)
class StockEvidence:
    instrument_id: str
    decision_time: datetime
    reporting_currency: str | None
    metrics: Mapping[str, Metric]
    components: Mapping[str, Component]
    history_points: int
    peer_stats: Mapping[str, PeerStat]
    periods_used: tuple[str, ...]
    sources: tuple[str, ...]
    unavailable_reason: str | None
    notes: tuple[str, ...] = field(default_factory=tuple)

    def metric(self, key: str) -> Metric:
        return self.metrics[key]


# key -> (label, unit, formula text lives on the Metric itself)
METRIC_LABELS: dict[str, tuple[str, str]] = {
    "revenue": ("Revenue", "money"),
    "ebit": ("Operating profit (EBIT)", "money"),
    "net_income": ("Net income to parent", "money"),
    "fcf": ("Free cash flow", "money"),
    "net_debt": ("Net debt", "money"),
    "market_cap": ("Market cap", "money"),
    "ev": ("Enterprise value", "money"),
    "gross_margin": ("Gross margin", "ratio"),
    "ebit_margin": ("EBIT margin", "ratio"),
    "net_margin": ("Net margin", "ratio"),
    "roe": ("Return on equity", "ratio"),
    "roic": ("Return on invested capital", "ratio"),
    "fcf_conversion": ("FCF / net income", "ratio"),
    "fcf_yield": ("FCF yield", "ratio"),
    "earnings_yield": ("Earnings yield", "ratio"),
    "ebit_ev_yield": ("EBIT / EV", "ratio"),
    "net_debt_to_ebitda": ("Net debt / EBITDA", "multiple"),
    "debt_to_equity": ("Debt / equity", "multiple"),
    "pe": ("P/E", "multiple"),
    "ev_ebit": ("EV / EBIT", "multiple"),
    "ev_sales": ("EV / Sales", "multiple"),
    "pb": ("P/B", "multiple"),
    "dividend_yield": ("Dividend yield", "ratio"),
    "revenue_cagr": ("Revenue growth (CAGR)", "ratio"),
    "net_income_cagr": ("Net income growth (CAGR)", "ratio"),
    "pe_percentile": ("P/E percentile vs own history", "percentile"),
    "pe_vs_peers": ("P/E vs peer median", "ratio"),
    "implied_growth_pe": ("Implied growth (P/E)", "ratio"),
    "implied_growth_dcf": ("Implied growth (2-stage DCF)", "ratio"),
    "piotroski_f": ("Piotroski F-score", "count"),
    "altman_z": ("Altman Z-score", "ratio"),
    "beneish_m": ("Beneish M-score", "ratio"),
    "gross_profitability": ("Gross profitability", "ratio"),
    "accruals": ("Accruals ratio", "ratio"),
    "dilution": ("Share dilution", "ratio"),
    "sbc_adjusted_fcf": ("SBC-adjusted free cash flow", "money"),
    "buyback_yield": ("Buyback yield", "ratio"),
    "shareholder_yield": ("Shareholder yield", "ratio"),
    # F6 sector metrics (inputs of the sector metric sets, or display only until a bank/insurer set exists)
    "ffo": ("Funds from operations (FFO)", "money"),
    "ffo_yield": ("FFO yield", "ratio"),
    "ptbv": ("P/TBV", "multiple"),
    "rote": ("Return on tangible equity", "ratio"),
    "credit_cost": ("Credit cost", "ratio"),
    "nii_to_assets": ("Net interest income / assets", "ratio"),
    "combined_ratio": ("Combined ratio (claims + acquisition costs)", "ratio"),
    "sbc_fcf_yield": ("SBC-adjusted FCF yield", "ratio"),
    "ebit_ev_yield_5y": ("5-year mean EBIT / EV", "ratio"),
    "fcf_yield_3y": ("3-year mean FCF yield", "ratio"),
}
# Inputs a sector metric set may add to the default value/quality lists: label, format, lower is better, yield floor.
SET_INPUTS: dict[str, tuple[str, object, bool, bool]] = {
    "dividend_yield": ("Dividend yield", tx.pct, False, False),
    "gross_profitability": ("Gross profit/assets", tx.pct, False, False),
    "ffo_yield": ("FFO yield", tx.pct, False, True),
    "sbc_fcf_yield": ("SBC-adjusted FCF yield", tx.pct, False, True),
    "ebit_ev_yield_5y": ("5-y mean EBIT/EV", tx.pct, False, True),
    "fcf_yield_3y": ("3-y mean FCF yield", tx.pct, False, True),
    "ptbv": ("P/TBV", tx.times, True, False),
    "rote": ("Return on tangible equity", tx.pct, False, False),
    "credit_cost": ("Credit cost", tx.pct, True, False),
    "nii_to_assets": ("Net interest income / assets", tx.pct, False, False),
    "combined_ratio": ("Combined ratio", tx.pct, True, False),
}


def linear_score(value: float | None, low: float, high: float) -> float | None:
    """0 at ``low``, 10 at ``high`` (``low`` may be above ``high``), linear and clamped."""

    if value is None or low == high:
        return None
    fraction = (value - low) / (high - low)
    return round(10.0 * min(max(fraction, 0.0), 1.0), 4)


def _metric(key: str, **kwargs: object) -> Metric:
    label, unit = METRIC_LABELS[key]
    values: dict[str, object] = {"key": key, "label": label, "unit": unit}
    values.update(kwargs)
    return Metric(**values)  # type: ignore[arg-type]


_EV_FORMULA = "market cap + net debt + preferred equity (book) + claims outside parent equity (total assets - total liabilities - parent equity)"
_PB_FORMULA = "market cap / (parent equity - preferred equity)"
_PE_FORMULA = "market cap / income available to ordinary shareholders"
_EY_FORMULA = "income available to ordinary shareholders / market cap"
_CLAIMS_TOLERANCE = 1e-6  # share of total assets: above provider float noise, below any material claim
_EPS_PROOF_TOLERANCE = 0.005  # share of parent income: above cent rounding of EPS, below the smallest preferred claim seen (0.9 %)
_SMALLEST_CLAIM = 0.009  # share of parent income: a proof whose rounding bound reaches it cannot rule a claim out


def _preferred(period: sm.Period) -> float | None:
    """Reported equity-classified preferred stock of a balance; None when the tag is missing or invalid.

    A missing tag is not evidence of no preferred stock: an unknown senior claim is never a zero.
    """
    value = sm._finite(period.values.get("preferred_equity"))
    return value if value is not None and value >= 0 else None


def _claims_outside_parent_equity(period: sm.Period) -> tuple[float | None, str | None]:
    """Non-controlling interest plus temporary (mezzanine) equity of one balance: total assets - total liabilities - parent equity."""
    names = ("total_assets", "total_liabilities", "equity_parent")
    end = period.period_end.isoformat()
    missing = [name for name in names if not period.usable(name)]
    if missing and period.usable("temporary_equity") and period.usable("minority_interest"):
        # the face of the balance sheet states both claims (a zero when it has no such line; Reg S-X 5-02, ASC 480-10-S99-3A)
        if len({str(period.values.get(f"__currency_{name}") or period.currency) for name in ("temporary_equity", "minority_interest")}) != 1:
            return None, f"currency_mismatch: the temporary equity and the non-controlling interest of the {end} balance are not in one currency"
        return float(period.values["temporary_equity"]) + float(period.values["minority_interest"]), None
    if missing:
        return None, f"missing_balance_totals: the {end} balance has no usable {', '.join(missing)}, so the claims outside parent equity are unknown"
    used = (*names, "minority_interest") if period.usable("minority_interest") else names
    if len({str(period.values.get(f"__currency_{name}") or period.currency) for name in used}) != 1:
        return None, f"currency_mismatch: the totals and the non-controlling interest of the {end} balance are not in one currency"
    assets = float(period.values["total_assets"])
    residual = assets - float(period.values["total_liabilities"]) - float(period.values["equity_parent"])
    tolerance = _CLAIMS_TOLERANCE * abs(assets)
    if abs(residual) <= tolerance:
        return 0.0, None
    floor = float(period.values["minority_interest"]) if period.usable("minority_interest") else 0.0
    if residual - floor < -tolerance:
        return None, (f"claims_identity_inconsistent: total assets - total liabilities - parent equity of the {end} balance is {residual:,.0f}, "
                      f"below the reported non-controlling interest of {floor:,.0f}")
    return residual, None


def _temporary_equity_is_zero(period: sm.Period) -> bool:
    """True only when the balance proves that no temporary (mezzanine) equity exists."""
    if period.usable("temporary_equity"):
        if float(period.values["temporary_equity"]) != 0.0:
            return False
        if not all(period.usable(name) for name in ("total_assets", "total_liabilities", "equity_parent")):
            return True  # stated zero on the face (a face without the line states zero) and no identity to check it against
    outside, _ = _claims_outside_parent_equity(period)
    if outside is None:
        return False
    if outside == 0.0:
        return True
    tolerance = _CLAIMS_TOLERANCE * abs(float(period.values["total_assets"]))
    return period.usable("minority_interest") and abs(outside - float(period.values["minority_interest"])) <= tolerance


def _eps_proves_common(period: sm.Period, income: float, currency: str) -> bool:
    """True when basic EPS x basic weighted shares equals net income to parent: the basic numerator is the income
    to common (ASC 260-10-45-11); a diluted numerator adds back convertible preferred and could hide the claim."""
    if not (period.usable("eps_basic") and period.usable("shares_basic")) or income == 0.0:
        return False
    if str(period.values.get("__currency_eps_basic") or period.currency) not in (currency, f"{currency}/shares"):
        return False
    implied = float(period.values["eps_basic"]) * float(period.values["shares_basic"])
    shares = float(period.values["shares_basic"])
    # EPS is reported in cents: half a cent per share is the rounding bound; at a small EPS it is too wide to prove anything
    if 0.005 * shares >= _SMALLEST_CLAIM * abs(income):
        return False
    return abs(implied - income) <= max(_EPS_PROOF_TOLERANCE * abs(income), 0.005 * shares)


def _ordinary_income(window: sm.Window, known: Sequence[sm.Period] = ()) -> tuple[float | None, str | None]:
    """Earnings of the ordinary shareholders for one flow window (IAS 33.12-14, ASC 260-10-45-11).

    ``known`` gives the fiscal years whose EPS proof also covers their own fourth quarter."""

    def reported(period: sm.Period, name: str) -> float | None:
        if not period.usable(name) or str(period.values.get(f"__currency_{name}") or period.currency) != window.currency:
            return None
        return float(period.values[name])

    total = 0.0
    for period in window.periods:
        end = period.period_end.isoformat()
        common = reported(period, "net_income_common")
        if common is not None:                      # (a) the filer's own figure
            total += common
            continue
        income = reported(period, "net_income_parent")
        if income is None:
            return None, "needs net income to parent"
        dividend = reported(period, "preferred_dividends")
        if dividend is not None:                    # (b) reported preferred dividends
            if dividend < 0:
                return None, f"preferred_dividends_invalid: negative amount for the period ending {end}"
            total += income - dividend
        elif _preferred(period) == 0.0 and _temporary_equity_is_zero(period):
            total += income                         # (c) no preferred stock and no temporary equity on this balance
        elif _eps_proves_common(period, income, window.currency) or (
                period.period_type == "Q" and not (period.usable("eps_basic") and period.usable("shares_basic")) and any(
                    year.period_type == "FY" and year.period_end == period.period_end and year.usable("net_income_parent")
                    and _eps_proves_common(year, float(year.values["net_income_parent"]), window.currency) for year in known)):
            total += income                         # (d) the filer's basic EPS (of the year, for a derived fourth quarter)
        else:
            return None, (f"preferred_claim_unverified: no income available to common shareholders, no preferred dividend and no proof "
                          f"of a zero preferred and temporary-equity claim for the period ending {end}")
    return total, None


def _earnings_window(periods: Sequence[Period], span: tuple[int, int]) -> sm.Window | None:
    """Flow window for ordinary earnings: each period carries net income to common or to parent (T-J08c).

    The currency is that of the field _ordinary_income uses per period (common first)."""

    window = sm.flow_window(periods, (), span_days=span)
    if window is None:
        return None
    currencies: set[str] = set()
    for period in window.periods:
        name = next((n for n in ("net_income_common", "net_income_parent") if period.has(n)), None)
        if name is None:
            return None
        currencies.add(str(period.values.get(f"__currency_{name}") or period.currency))
    if "currency_mismatch" in currencies or len(currencies) != 1:
        return None
    return sm.Window(window.basis, window.end, window.periods, next(iter(currencies)), window.known_at)


def _missing(key: str, reason: str, formula: str = "") -> Metric:
    return _metric(key, value=None, status=sm.UNAVAILABLE, reason=reason, formula=formula)


def _from(key: str, base: Metric, **context: object) -> Metric:
    label, unit = METRIC_LABELS[key]
    return sm.with_context(base, key=key, label=label, unit=unit, **context)


def _without_nci_income(period: Period) -> Period:
    if (period.values.get("minority_interest") or 0.0) == 0.0 or "net_income_parent" not in period.values:
        return period
    dropped = ("net_income_parent", "__currency_net_income_parent", "__known_at_net_income_parent")
    return replace(period, values={k: v for k, v in period.values.items() if k not in dropped},
                   value_status={k: v for k, v in period.value_status.items() if k != "net_income_parent"})


class _Builder:
    """One evidence build; helpers close over the known periods and the decision time."""

    def __init__(
        self,
        instrument_id: str,
        periods: Sequence[Period],
        decision_time: datetime,
        market: MarketInputs,
        analyst: AnalystInputs | None,
        config: Mapping[str, object],
        peer_values: Mapping[str, Mapping[str, float]] | None,
        no_data_reason: str | None,
        cohort_values: Mapping[str, Mapping[str, Mapping[str, float]]] | None = None,
        sector: str | None = None,
        industry: str | None = None,
        blocks: dict[tuple[int, ...], dict[str, Metric]] | None = None,
    ) -> None:
        self.id = instrument_id
        self.blocks = blocks
        self.sector = (sector or "").strip()
        self.industry = (industry or "").strip()
        self.all_periods = list(periods)
        self.decision_time = decision_time
        self.market = market
        self.analyst = analyst
        self.config = config
        self.peer_values = peer_values or {}
        self.cohort_values = cohort_values  # level -> metric -> {peer id: value}, narrowest level first; None = legacy ladder
        self.no_data_reason = no_data_reason
        # B105-N001: under nonzero NCI, parent-only income is never combined with consolidated figures. Every metric
        # reads ``known``, without that income; only net income, P/E, ROE and net-income growth read the full list.
        self.known_with_parent_income = sm.known_periods(self.all_periods, decision_time)
        self.known = [_without_nci_income(period) for period in self.known_with_parent_income]
        reporting = config.get("reporting", {}) if isinstance(config.get("reporting"), Mapping) else {}
        self.minor = reporting.get("minor_currency_units", {}) or {}  # type: ignore[union-attr]
        self.span = tuple(reporting.get("ttm_span_days", (240, 300)))  # type: ignore[union-attr]
        self.stale_days = int(reporting.get("max_balance_staleness_days", 400))  # type: ignore[union-attr]
        valuation = config.get("valuation", {}) if isinstance(config.get("valuation"), Mapping) else {}
        self.valuation = valuation
        self.scoring = config.get("scoring", {}) if isinstance(config.get("scoring"), Mapping) else {}
        self.reporting_currency = (self.known[-1].currency or None) if self.known else None
        self.metrics: dict[str, Metric] = {}
        self.notes: list[str] = []
        self.peer_stats: dict[str, PeerStat] = {}
        self.history_points = 0
        self.share_count_reason: str | None = None
        self.mcap_result: tuple[float | None, str | None] = (None, None)

    # ----- windows ---------------------------------------------------------------------

    def window(self, *fields: str, parent: bool = False) -> sm.Window | None:
        window = sm.flow_window(self.known_with_parent_income if parent else self.known, fields, span_days=self.span)  # type: ignore[arg-type]
        if window is None:
            return None
        currencies = {
            str(period.values.get(f"__currency_{name}") or period.currency)
            for period in window.periods
            for name in fields
        }
        if "currency_mismatch" in currencies or len(currencies) != 1:
            return None
        return sm.Window(window.basis, window.end, window.periods, next(iter(currencies)), window.known_at)

    def _flow(self, window: sm.Window | None, name: str) -> float | None:
        return None if window is None else sm.window_sum(window, name)

    def _no_window(self, what: str, fields: Sequence[str] = (), parent: bool = False) -> str:
        known = self.known_with_parent_income if parent else self.known
        if not known:
            return self.no_data_reason or NO_PERIODS_REASON
        currencies: set[str] = set()
        for period in known:
            for name in fields:
                if not period.has(name):
                    continue
                currency = str(period.values.get(f"__currency_{name}") or period.currency)
                if currency == "currency_mismatch":
                    return "currency_mismatch between reported fields"
                currencies.add(currency)
        if len(currencies) > 1:
            return "currency_mismatch between reported fields"
        blocked = self._state_blocked(fields, known)
        if blocked is not None:
            return blocked
        missing = [name for name in fields if not any(p.has(name) for p in known)]
        if missing:
            if "capex" in fields and any(period.has("capex_extra") for period in known):
                return "capex total is partial: intangible capex is reported but PP&E capex is unavailable"
            if "net_income_parent" in fields and any(
                (period.values.get("minority_interest") or 0.0) != 0.0 for period in known  # NaN: not known, blocks too
            ):
                return "parent-attributable net income is unavailable; non-controlling interests are reported or not known and consolidated income cannot be used"
            return "not reported by the source: " + ", ".join(name.replace("_", " ") for name in missing)
        quarters = sum(1 for p in known if p.period_type == "Q" and p.has(*fields))
        years = sum(1 for p in known if p.period_type == "FY" and p.has(*fields))
        return (
            f"needs 4 consecutive quarters or one fiscal year with {what}; "
            f"{quarters} quarters (not consecutive or fewer than 4) and {years} fiscal years carry them"
        )

    def _ctx(self, window: sm.Window, **extra: object) -> dict[str, object]:
        return {"basis": window.basis, "as_of": window.end.isoformat(), "currency": window.currency, "source": sm.source_label(window), **extra}

    # ----- market cap ------------------------------------------------------------------

    def price_in_reporting(self) -> tuple[float | None, str | None]:
        market = self.market
        if market.unavailable_reason and market.price is None:
            return None, market.unavailable_reason
        if market.price is None or not market.price_currency:
            return None, "no decision-time price is available"
        if self.reporting_currency is None:
            return None, self.no_data_reason or NO_PERIODS_REASON
        price, reason = sm.to_currency(
            market.price,
            market.price_currency,
            self.reporting_currency,
            fx_rate=market.fx_to_reporting,
            minor_units=self.minor,
        )
        if price is None:
            return None, (
                f"currency_mismatch: price in {market.price_currency}, statements in {self.reporting_currency}, "
                "no FX rate at the price date"
                if reason == "currency_mismatch"
                else str(reason)
            )
        return price, None

    def shares(self) -> tuple[float | None, str | None, str | None]:
        market = self.market
        snapshot_known = bool(market.shares_fallback_known_at and market.shares_fallback_known_at <= self.decision_time)
        provider_ok = bool(market.shares_fallback and snapshot_known)
        balance = sm.latest_reported_shares(self.all_periods, self.decision_time)
        field, source = "shares_outstanding", None
        self.cap_check_ratio = 1.0
        if balance is None or sm.share_count_is_stale(balance, self.decision_time, self.stale_days):
            # no usable cover-page count: the latest filed weighted diluted count, under the same checks (fix 4)
            diluted = [p for p in self.known if p.period_type in ("Q", "FY") and p.usable("shares_diluted")
                       and not sm.share_count_is_stale(p, self.decision_time, self.stale_days)]
            if diluted:
                balance = max(diluted, key=lambda p: (p.period_end, p.known_at))
                field, source = "shares_diluted", f"{balance.source} weighted diluted shares"
        if ((balance is None or sm.share_count_is_stale(balance, self.decision_time, self.stale_days))
                and provider_ok and market.market_cap_provider is not None):
            # last resort, no usable filed count (multi-class filers): the provider count known at the decision;
            # market_cap() checks price x shares against the provider market cap
            count = float(market.shares_fallback)
            if market.splits_evidenced_from is not None and market.price_date is not None:
                count *= sm.split_factor(market.splits, market.shares_fallback_known_at.date(), market.price_date)
            return count, "provider snapshot shares", market.shares_fallback_known_at.date().isoformat()
        if balance is not None:
            if sm.share_count_is_stale(balance, self.decision_time, self.stale_days):
                self.share_count_reason = f"the filed share count of {balance.period_end.isoformat()} was published more than {self.stale_days} days before the decision time"
                self.notes.append(self.share_count_reason + "; market capitalization is unavailable.")
                return None, None, None
            if snapshot_known and not market.shares_fallback and market.market_cap_provider is None:
                # fail closed: an unchecked count (split, share class, ADR) can inflate every yield built on market cap
                self.share_count_reason = "no provider share count or market cap is known, so the filed shares cannot be cross-checked"
                self.notes.append(self.share_count_reason + "; market capitalization is unavailable.")
                return None, None, None
            filed = balance.values[field]
            provider = market.shares_fallback
            if market.splits_evidenced_from is not None and market.price_date is not None:
                # the filed count is dated by its filing; the price is as traded on the price date: put both on one share basis
                # a weighted count is restated for splits up to its filing (ASC 260-10-55-12): its basis is the filing date
                basis = balance.known_at.date() if field == "shares_diluted" else balance.period_end
                if basis < market.splits_evidenced_from:
                    self.share_count_reason = "split history is not evidenced since the filed share count's date, so its share basis is unverified"
                    self.notes.append(self.share_count_reason + "; market capitalization is unavailable.")
                    return None, None, None
                filed *= sm.split_factor(market.splits, basis, market.price_date)
                if provider and market.shares_fallback_known_at is not None:
                    # the provider count is dated by its snapshot: put it on the same price-date basis
                    provider *= sm.split_factor(market.splits, market.shares_fallback_known_at.date(), market.price_date)
            tolerance = float(self.valuation.get("share_count_tolerance", 0.25))
            # an all-class diluted count, or a per-class cover count, is checked against the provider market cap
            # (market_cap()), not a one-class provider count
            cap_checked = (field == "shares_diluted" or balance.source == "sec_cover") and market.market_cap_provider is not None
            if balance.source == "sec_cover":
                # Up-C: the provider cap counts the partnership units; the filing's unit-tracking class explains it
                units = [p for p in self.all_periods if p.source == "sec_cover_units" and p.source_ref == balance.source_ref
                         and p.period_end == balance.period_end and p.has("shares_outstanding")]
                if units:
                    self.cap_check_ratio = units[0].values["shares_outstanding"] / balance.values[field]
            if provider_ok and provider and not cap_checked and not (1 / (1 + tolerance) <= filed / provider <= 1 + tolerance):
                self.share_count_reason = (
                    f"filed shares ({filed:,.0f}) and the provider snapshot ({provider:,.0f}) "
                    f"differ by more than {tolerance:.0%}; explicit share-class, ADR or split reconciliation is unavailable"
                )
                self.notes.append(self.share_count_reason + "; market capitalization is unavailable.")
                return None, None, None
            return filed, source or balance.source_of(field), balance.period_end.isoformat()
        return None, None, None

    def market_cap(self) -> tuple[float | None, str | None, dict[str, object]]:
        price, reason = self.price_in_reporting()
        if price is None:
            return None, reason, {}
        shares, source, as_of = self.shares()
        if shares is None:
            return None, self.share_count_reason or "no share count from a source known at the decision time", {}
        value = sm.market_cap(price, shares)
        if value is None:
            return None, "price and shares must give a positive, finite market capitalization", {}
        check = shares * self.cap_check_ratio  # the Up-C units count of the same filing, else the count itself
        consistent, mismatch = sm.price_shares_consistency(price, check, self.market.market_cap_provider, tolerance=float(self.valuation.get("share_count_tolerance", 0.25)))
        if consistent is False:
            self.notes.append(f"{mismatch}; market capitalization is unavailable.")
            return None, str(mismatch), {}
        checked = f"; cross-checked against the {self.market.market_cap_provider_basis}" if self.market.market_cap_provider is not None and self.market.market_cap_provider_basis else ""
        return value, None, {"basis": "spot", "as_of": self.market.price_date.isoformat() if self.market.price_date else as_of, "source": f"price x shares ({source}){checked}"}

    # ----- build -----------------------------------------------------------------------

    def build(self) -> StockEvidence:
        if not self.known:
            reason = self.no_data_reason or NO_PERIODS_REASON
            for key in METRIC_LABELS:
                self.metrics[key] = _missing(key, reason)
            components = self.components()
            return self._finish(components, reason)
        # flow and balance metrics depend only on the known versions and the config: one build per version set
        key = tuple(map(id, self.known_with_parent_income))
        blocks = None if self.blocks is None else self.blocks.get(key)
        if blocks is None:
            self.flow_metrics()
            self.balance_metrics()
            if self.blocks is not None:
                self.blocks[key] = dict(self.metrics)
        else:
            self.metrics.update(blocks)
        self.net_debt_to_ebitda()
        self.valuation_metrics()
        self.quality_metrics()
        self.sector_metrics()
        components = self.components()
        return self._finish(components, None)

    def _finish(self, components: dict[str, Component], reason: str | None) -> StockEvidence:
        used = tuple(sorted({f"{p.period_type} {p.period_end.isoformat()}" for p in self.known[-6:]}))
        sources = tuple(sorted({p.source for p in self.known}))
        return StockEvidence(
            self.id,
            self.decision_time,
            self.reporting_currency,
            dict(self.metrics),
            components,
            self.history_points,
            dict(self.peer_stats),
            used,
            sources,
            reason,
            tuple(self.notes),
        )

    def flow_metrics(self) -> None:
        for key, item, formula_label in (
            ("gross_margin", "gross_profit", "gross profit"),
            ("ebit_margin", "ebit", "EBIT"),
            ("net_margin", "net_income_parent", "net income to parent"),
        ):
            window = self.window("revenue", item)
            if window is None:
                self.metrics[key] = _missing(key, self._no_window(f"revenue and {formula_label}", ("revenue", item)))
                continue
            metric = sm.margin(key, METRIC_LABELS[key][0], sm.window_sum(window, item), sm.window_sum(window, "revenue"))
            self.metrics[key] = _from(key, metric, **self._ctx(window))
        for key, item, label in (
            ("revenue", "revenue", "revenue"),
            ("ebit", "ebit", "EBIT"),
            ("net_income", "net_income_parent", "net income to parent"),
        ):
            window = self.window(item, parent=True)
            if window is None:
                self.metrics[key] = _missing(key, self._no_window(label, (item,), parent=True))
                continue
            self.metrics[key] = _metric(key, value=sm.window_sum(window, item), status=sm.OK, formula=f"{label}, {window.basis} window", **self._ctx(window))
        self.metrics["fcf"], fcf_window = self._fcf()
        self.roe_roic()
        self.growth()
        self.fcf_conversion()

    def _fcf(self) -> tuple[Metric, sm.Window | None]:
        window = self.window("cfo", "capex")
        if window is None:
            return _missing("fcf", self._no_window("cash from operations and capex", ("cfo", "capex")), f"cash from operations - capex ({sm.FCF_PROXY_LABEL})"), None
        value = sm.free_cash_flow(sm.window_sum(window, "cfo"), sm.window_sum(window, "capex"))
        return _metric("fcf", value=value, status=sm.OK, formula=f"cash from operations - capex (PP&E and intangibles); {sm.FCF_PROXY_LABEL}, a screening proxy not owner earnings", **self._ctx(window)), window

    def roe_roic(self) -> None:
        window = self.window("net_income_parent", parent=True)
        if window is None:
            self.metrics["roe"] = _missing("roe", self._no_window("net income to parent", ("net_income_parent",), parent=True))
        else:
            close = sm.balance_near(self.known, window.end, ["equity_parent"], tolerance_days=45)
            opening = sm.opening_balance(self.known, window.end, ["equity_parent"])
            state_reason = self._state_blocked(("equity_parent",)) if close is None else None
            identity_reason = next((block for block in (self._balance_block(close), self._balance_block(opening)) if block is not None), None)
            tiny = self._tiny_denominator(
                {"closing parent equity": None if close is None else close.values.get("equity_parent")},
                None if close is None or not close.has("total_assets") else close.values["total_assets"],
            )
            base = sm.roe(
                sm.window_sum(window, "net_income_parent"),
                None if opening is None else opening.values["equity_parent"],
                None if close is None else close.values["equity_parent"],
            )
            if close is not None and any(
                self._period_currency_mismatch(balance, ("equity_parent",), window.currency)
                for balance in (close, opening) if balance is not None
            ):
                base = _missing("roe", "currency_mismatch between income and equity")
            elif identity_reason is not None:
                base = _missing("roe", identity_reason)
            elif tiny is not None:
                base = _missing("roe", tiny)
            elif state_reason is not None:
                base = _missing("roe", state_reason)
            self.metrics["roe"] = _from(
                "roe",
                base,
                **{
                    **self._ctx(window),
                    "as_of": None if close is None else close.period_end.isoformat(),
                },
            )
        window = self.window("ebit", "income_tax", "pretax_income")
        if window is None:
            self.metrics["roic"] = _missing("roic", self._no_window("EBIT, income tax and pretax income", ("ebit", "income_tax", "pretax_income")))
            return
        names = ["equity_parent", "ib_debt", "cash_sti"]
        # Select the balance first: missing cash on the nearest balance must not
        # cause an older balance to stand in. A blocked cash+STI total stays blocked.
        cash_only = False

        def roic_balance(target: date, tolerance: int) -> Period | None:
            nonlocal cash_only
            balance = sm.balance_near(self.known, target, names[:2], tolerance_days=tolerance)
            if balance is None or balance.blocked_state("cash_sti") or balance.values.get("__currency_cash_sti") == "currency_mismatch":
                return None
            cash_name = "cash_sti" if balance.has_numeric("cash_sti") else "cash"
            if not balance.has(cash_name):
                return None
            if cash_name == "cash":
                cash_only = True
                return replace(balance, values={**balance.values, "cash_sti": balance.values["cash"],
                                               "__currency_cash_sti": balance.values.get("__currency_cash") or balance.currency})
            return balance

        close = roic_balance(window.end, 45)
        opening = roic_balance(window.end - timedelta(days=365), 40)
        if any(balance is not None and self._period_currency_mismatch(balance, names + ["lease_liabilities"], window.currency)
               for balance in (close, opening)):
            self.metrics["roic"] = _missing("roic", "currency_mismatch between NOPAT and invested capital")
            return
        if any((period.values.get("minority_interest") or 0.0) != 0.0
               for period in (*window.periods, close) if period is not None):
            self.metrics["roic"] = _missing("roic", "ownership scope mismatch: consolidated NOPAT and parent-only invested capital with non-controlling interests")
            return
        for balance in (close, opening):
            block = self._balance_block(balance)
            if block is not None:
                self.metrics["roic"] = _missing("roic", block)
                return
        state_reason = self._state_blocked(names) if close is None or opening is None else None
        if state_reason is not None:
            self.metrics["roic"] = _missing("roic", state_reason)
            return
        rate = sm.effective_tax_rate(sm.window_sum(window, "income_tax"), sm.window_sum(window, "pretax_income"))
        nopat = sm.nopat(sm.window_sum(window, "ebit"), rate)

        def capital(period: Period | None) -> float | None:
            if period is None:
                return None
            return sm.invested_capital(
                period.values.get("equity_parent"),
                period.values.get("ib_debt"),
                period.values.get("lease_liabilities"),
                period.values.get("cash_sti"),
            )

        capital_open, capital_close = capital(opening), capital(close)
        tiny = self._tiny_denominator(
            {"opening invested capital": capital_open, "closing invested capital": capital_close},
            None if close is None else (close.values.get("total_assets") if close.has("total_assets") else None),
        )
        if tiny is not None:
            self.metrics["roic"] = _missing("roic", tiny)
            return
        self.metrics["roic"] = _from(
            "roic",
            sm.roic(nopat, capital_open, capital_close),
            **{
                **self._ctx(window),
                "as_of": None if close is None else close.period_end.isoformat(),
            },
        )
        reasons = []
        if close is not None and not close.has("lease_liabilities"):
            reasons.append("lease liabilities are not reported; invested capital excludes leases")
        if cash_only:
            reasons.append("short-term investments are unknown; invested capital uses reported cash only")
        if reasons and self.metrics["roic"].available:
            self.metrics["roic"] = replace(self.metrics["roic"], reason="; ".join(reasons))

    def _balance_block(self, period: Period | None) -> str | None:
        """Why a balance sheet cannot feed leverage or capital ratios: a failed accounting identity or anomaly guard.

        Cash above total assets, the balance identity (assets = liabilities + parent equity + NCI + reported temporary equity) and
        the cash roll-forward block the matched ratios; an identity whose legs are not reported is
        unverifiable and does not by itself block (the metric then carries no identity evidence).
        Negative equity is enforced by the ratio functions themselves (not_meaningful, never clamped).
        """

        if period is None:
            return None

        def leg(name: str) -> float | None:
            return period.values.get(name) if period.has(name) else None

        cash_sti, cash = leg("cash_sti"), leg("cash")
        checks = [
            *sm.anomaly_guards(total_assets=leg("total_assets"), cash=cash_sti if cash_sti is not None else cash),
            sm.balance_identity_check(leg("total_assets"), leg("total_liabilities"), leg("equity_parent"), leg("minority_interest"),
                                      temporary_equity=leg("temporary_equity")),
            sm.cash_rollforward_check(
                self._opening_cash(period), leg("cfo"), leg("cfi"), leg("cff"), leg("fx_effect"), cash,
                relative_tolerance=ROLLFORWARD_TOLERANCE,
            ),
        ]
        for check in checks:
            if check.blocks:
                kind = "identity" if check.name in ("balance_identity", "cash_rollforward") else "anomaly"
                return f"accounting {kind} ({check.name}): {check.reason}; the matched ratios are blocked, not clamped"
        return None

    def _opening_cash(self, period: Period) -> float | None:
        """Cash of the immediately preceding period of the same type (the opening of the roll-forward)."""

        span = {"Q": (75, 110), "FY": (345, 385)}.get(period.period_type)
        if span is None:
            return None
        candidates = [
            other for other in self.known
            if other.period_type == period.period_type and span[0] <= (period.period_end - other.period_end).days <= span[1] and other.has("cash")
        ]
        return max(candidates, key=lambda other: other.period_end).values["cash"] if candidates else None

    def _state_blocked(self, fields: Sequence[str], known: Sequence[Period] | None = None) -> str | None:
        """Reason when the newest evidence for a field is in a non-usable state (stale, invalid, partial, conflicted...)."""

        for name in fields:
            blocked = [p for p in (self.known if known is None else known) if p.blocked_state(name)]
            if not blocked:
                continue
            latest = max(blocked, key=lambda p: (p.period_end, p.period_type == "FY"))
            state = str(latest.blocked_state(name))
            label = name.replace("_", " ")
            if name == "ib_debt" and state == "partial":
                return "partial: interest-bearing debt parts are incomplete (a missing part is not 0); leverage is unavailable"
            return f"{label} for the period ending {latest.period_end.isoformat()} is {state}; a fact in that state is not used"
        return None

    @staticmethod
    def _tiny_denominator(denominators: Mapping[str, float | None], scale: float | None) -> str | None:
        for check in sm.anomaly_guards(denominators=denominators, scale=scale):
            if check.blocks:
                return f"accounting anomaly ({check.name}): {check.reason}; the ratio is blocked, not clamped"
        return None

    @staticmethod
    def _period_currency_mismatch(period: Period, fields: Sequence[str], expected: str) -> bool:
        currencies = {str(period.values.get(f"__currency_{name}") or period.currency) for name in fields}
        return "currency_mismatch" in currencies or len(currencies) != 1 or next(iter(currencies)) != expected

    @staticmethod
    def _period_currency(period: Period, fields: Sequence[str]) -> str | None:
        currencies = {str(period.values.get(f"__currency_{name}") or period.currency) for name in fields}
        return next(iter(currencies)) if len(currencies) == 1 and "currency_mismatch" not in currencies else None

    def growth(self) -> None:
        years = int((self.config.get("growth", {}) or {}).get("years", 3))  # type: ignore[union-attr]
        annual = sorted((p for p in self.known_with_parent_income if p.period_type == "FY"), key=lambda item: item.period_end)
        for key, name in (("revenue_cagr", "revenue"), ("net_income_cagr", "net_income_parent")):
            label = METRIC_LABELS[key][0]
            series = [p for p in annual if p.has(name)]
            if len(series) < years + 1:
                self.metrics[key] = _missing(
                    key,
                    f"needs {years + 1} fiscal years of {name.replace('_', ' ')}; {len(series)} known at the decision time",
                    f"(end / start)^(1 / {years} years) - 1",
                )
                continue
            last, first = series[-1], series[-1 - years]
            chain = series[-1 - years :]
            if not sm.consecutive_fiscal_years([period.period_end for period in chain]):
                self.metrics[key] = _missing(
                    key,
                    f"a fiscal year is missing between FY{first.period_end.year} and FY{last.period_end.year}; growth across a gap is not bridged",
                    f"(end / start)^(1 / {years} years) - 1",
                )
                continue
            currencies = {
                str(period.values.get(f"__currency_{name}") or period.currency)
                for period in series[-1 - years :]
            }
            if "currency_mismatch" in currencies or len(currencies) != 1:
                self.metrics[key] = _missing(key, "currency_mismatch across fiscal reporting periods", "(end / start)^(1 / years) - 1")
                continue
            # Consecutive fiscal years (checked above, 52/53-week years included): the exponent is the number
            # of fiscal years between the endpoints. A transition year or a gap is unavailable, never rounded.
            base = sm.cagr(first.values[name], last.values[name], float(len(chain) - 1), key=key, label=label)
            self.metrics[key] = _from(
                key,
                base,
                basis="FY",
                as_of=last.period_end.isoformat(),
                currency=next(iter(currencies)),
                source=f"FY{first.period_end.year}->FY{last.period_end.year} ({last.source})",
            )

    def balance_metrics(self) -> None:
        latest = sm.latest_balance(self.known, ["ib_debt"])
        blocked = self._balance_block(latest)
        if blocked is not None:
            self.metrics["net_debt"] = _missing("net_debt", blocked, "debt + leases - cash and short-term investments")
            latest = None
        elif latest is None:
            mismatch = any(
                str(period.values.get(f"__currency_{name}") or "") == "currency_mismatch"
                for period in self.known for name in ("ib_debt", "cash_sti", "cash")
            )
            reason = "currency_mismatch between reported debt and cash" if mismatch else (self._state_blocked(("ib_debt",)) or "no balance sheet with interest-bearing debt is known at the decision time")
            self.metrics["net_debt"] = _missing("net_debt", reason, "debt + leases - cash and short-term investments")
        else:
            cash_field = "cash_sti" if latest.values.get("cash_sti") is not None else "cash"
            balance_fields = ["ib_debt", cash_field]
            balance_currency = self._period_currency(latest, balance_fields)
            if str(latest.values.get("__currency_cash_sti") or "") == "currency_mismatch":
                self.metrics["net_debt"] = _missing("net_debt", "currency_mismatch between cash and short-term investments")
                latest = None
            elif latest.blocked_state("cash_sti") or not latest.has(cash_field):
                self.metrics["net_debt"] = _missing("net_debt", "cash and short-term investments are unavailable on the latest debt balance", "debt + leases - cash and short-term investments")
                latest = None
            elif balance_currency is None:
                self.metrics["net_debt"] = _missing("net_debt", "currency_mismatch between debt, leases and cash", "debt + leases - cash and short-term investments")
                latest = None
        if latest is not None:
            lease = latest.values.get("lease_liabilities")
            lease_currency_mismatch = str(latest.values.get("__currency_lease_liabilities") or "") == "currency_mismatch"
            if lease_currency_mismatch or (lease is not None and self._period_currency_mismatch(latest, ("lease_liabilities",), balance_currency)):
                self.metrics["net_debt"] = _missing("net_debt", "currency_mismatch between debt and lease liabilities")
                latest = None
            elif latest.blocked_state("lease_liabilities") or (lease is not None and not latest.has("lease_liabilities")):
                self.metrics["net_debt"] = _missing("net_debt", "lease liabilities are unavailable on the latest debt balance")
                latest = None
        if latest is not None:
            lease = latest.values.get("lease_liabilities")
            cash_field = "cash_sti" if latest.values.get("cash_sti") is not None else "cash"
            cash_value = latest.values.get(cash_field)
            value = sm.net_debt(latest.values.get("ib_debt"), lease, cash_value)
            note = "" if lease is not None else " (leases not reported separately)"
            partial = cash_field == "cash"
            formula = "interest-bearing debt + lease liabilities - cash and short-term investments" + note
            reason = None
            if partial:
                formula = "interest-bearing debt + lease liabilities - reported cash only; liquidity lower bound and net debt upper bound because short-term investments are unknown" + note
                reason = "short-term investments are unknown; reported cash is a lower bound for liquidity"
            self.metrics["net_debt"] = _metric(
                "net_debt",
                value=value,
                status=sm.OK,
                reason=reason,
                basis="latest balance",
                as_of=latest.period_end.isoformat(),
                currency=balance_currency,
                source=latest.source,
                formula=formula,
            )
        equity = sm.latest_balance(self.known, ["equity_parent", "ib_debt"])
        equity_block = self._balance_block(equity) or (
            None if equity is None else self._tiny_denominator(
                {"parent equity": equity.values.get("equity_parent")},
                equity.values.get("total_assets") if equity.has("total_assets") else None,
            )
        )
        if equity_block is not None:
            self.metrics["debt_to_equity"] = _missing("debt_to_equity", equity_block)
        elif equity is None:
            mismatch = any(
                str(period.values.get(f"__currency_{name}") or "") == "currency_mismatch"
                for period in self.known for name in ("equity_parent", "ib_debt")
            )
            reason = "currency_mismatch between debt and equity" if mismatch else (self._state_blocked(("equity_parent", "ib_debt")) or "no balance sheet with parent equity and debt is known at the decision time")
            self.metrics["debt_to_equity"] = _missing("debt_to_equity", reason)
        else:
            equity_currency = self._period_currency(equity, ("equity_parent", "ib_debt"))
            if equity_currency is None:
                self.metrics["debt_to_equity"] = _missing("debt_to_equity", "currency_mismatch between debt and equity")
            else:
                self.metrics["debt_to_equity"] = _from(
                "debt_to_equity",
                sm.debt_to_equity(equity.values.get("ib_debt"), equity.values.get("equity_parent")),
                basis="latest balance",
                as_of=equity.period_end.isoformat(),
                currency=equity_currency,
                source=equity.source,
                )

    def net_debt_to_ebitda(self) -> None:
        """Not memoised: the net debt freshness depends on the decision time."""

        window = self.window("ebit", "da")
        net = self.metrics["net_debt"]
        if window is None or not net.available:
            reason = self._no_window("EBIT and D&A", ("ebit", "da")) if window is None else str(net.reason)
            self.metrics["net_debt_to_ebitda"] = _missing("net_debt_to_ebitda", reason, "net debt / (EBIT + D&A)")
        elif net.currency != window.currency:
            self.metrics["net_debt_to_ebitda"] = _missing("net_debt_to_ebitda", "currency_mismatch between debt and income")
        elif (mismatch := self._balance_flow_reason(net, window.end)) is not None:
            self.metrics["net_debt_to_ebitda"] = _missing("net_debt_to_ebitda", mismatch)
        else:
            value = sm.ebitda(sm.window_sum(window, "ebit"), sm.window_sum(window, "da"))
            tiny = self._tiny_denominator({"EBITDA": value}, sm.window_sum(window, "revenue"))
            if tiny is not None:
                self.metrics["net_debt_to_ebitda"] = _missing("net_debt_to_ebitda", tiny, "net debt / (EBIT + D&A)")
            else:
                self.metrics["net_debt_to_ebitda"] = _from("net_debt_to_ebitda", sm.net_debt_to_ebitda(net.value, value), **{**self._ctx(window), "as_of": min(str(net.as_of), window.end.isoformat())})

    def _balance_flow_reason(self, balance: Metric, flow_end: date) -> str | None:
        """Matched ratios retain the oldest leg; 45 days allows fiscal calendar drift."""
        if balance.as_of is None:
            return "balance-sheet date is unavailable"
        if (reason := self._metric_freshness_reason(balance)) is not None:
            return reason
        tolerance = int((self.config.get("reporting", {}) or {}).get("balance_flow_tolerance_days", 45))
        if abs((date.fromisoformat(balance.as_of) - flow_end).days) > tolerance:
            return f"period_mismatch between balance ({balance.as_of}) and flows ({flow_end.isoformat()}); maximum gap is {tolerance} days"
        return None

    def valuation_metrics(self) -> None:
        mcap, reason, ctx = self.market_cap()
        self.mcap_result = (mcap, reason)
        if mcap is None:
            for key in ("market_cap", "ev", "pe", "ev_ebit", "ev_sales", "pb", "fcf_yield", "earnings_yield", "ebit_ev_yield", "dividend_yield", "pe_percentile", "pe_vs_peers", "implied_growth_pe", "implied_growth_dcf"):
                if key == "dividend_yield":
                    continue
                self.metrics[key] = _missing(key, str(reason))
            self.dividend_yield()
            return
        self.metrics["market_cap"] = _metric("market_cap", value=mcap, status=sm.OK, currency=self.reporting_currency, formula="decision-time price x shares of the latest known filing", **ctx)
        net = self.metrics["net_debt"]
        balance = sm.latest_balance(self.known, [])
        outside, outside_reason = (None, "no balance sheet is known at the decision time") if balance is None else _claims_outside_parent_equity(balance)
        if outside is None:
            ev, ev_reason = None, outside_reason
        elif self._period_currency_mismatch(balance, ("total_assets", "total_liabilities", "equity_parent"), self.reporting_currency or ""):
            ev, ev_reason = None, "currency_mismatch between market cap and the balance totals"
        elif net.available and net.currency != self.reporting_currency:
            ev, ev_reason = None, "currency_mismatch between market cap and net debt"
        elif net.available and net.as_of != balance.period_end.isoformat():
            ev, ev_reason = None, (f"period_mismatch between net debt ({net.as_of}) and the balance totals ({balance.period_end.isoformat()}); "
                                   "an enterprise value never combines claims from different balance sheets")
        elif _preferred(balance) is None:
            ev, ev_reason = None, f"missing_preferred_equity: no valid preferred stock value on the {balance.period_end.isoformat()} balance (report zero explicitly when none exists)"
        elif self._period_currency_mismatch(balance, ("preferred_equity",), self.reporting_currency or ""):
            ev, ev_reason = None, "currency_mismatch between market cap and preferred equity"
        else:
            # every claim between liabilities and parent equity, plus the preferred stock inside parent equity (book value)
            ev = sm.enterprise_value(mcap, net.value if net.available else None, outside + float(_preferred(balance)))
            ev_reason = "enterprise value is outside the finite range" if net.available else f"needs net debt: {net.reason}"
        if ev is None:
            self.metrics["ev"] = _missing("ev", ev_reason, _EV_FORMULA)
        else:
            self.metrics["ev"] = _metric("ev", value=ev, status=sm.OK, currency=self.reporting_currency, formula=_EV_FORMULA, basis="spot", as_of=net.as_of, source=f"market cap + {net.source}")
        ni_window = _earnings_window(self.known_with_parent_income, self.span)
        ebit_window = self.window("ebit")
        revenue_window = self.window("revenue")
        equity = sm.latest_balance(self.known, ["equity_parent"])
        preferred = None if equity is None else _preferred(equity)
        ordinary, ordinary_reason = (None, None) if ni_window is None else _ordinary_income(ni_window, self.known_with_parent_income)
        self.multiple("pe", mcap, ni_window, "net_income_parent", _PE_FORMULA, "ordinary earnings", denominator=ordinary, denominator_reason=ordinary_reason)
        self.multiple("ev_ebit", ev, ebit_window, "ebit", "EV / EBIT", "EBIT")
        self.multiple("ev_sales", ev, revenue_window, "revenue", "EV / revenue", "revenue")
        if equity is None:
            self.metrics["pb"] = _missing("pb", "no parent equity is known at the decision time", _PB_FORMULA)
        elif preferred is None:
            self.metrics["pb"] = _missing("pb", f"missing_preferred_equity: no valid preferred stock value on the {equity.period_end.isoformat()} balance, so ordinary equity is unknown", _PB_FORMULA)
        elif self._period_currency_mismatch(equity, ("equity_parent", "preferred_equity"), self.reporting_currency or ""):
            self.metrics["pb"] = _missing("pb", "currency_mismatch between market cap and equity")
        elif (equity_block := self._balance_block(equity)) is not None:
            self.metrics["pb"] = _missing("pb", equity_block, _PB_FORMULA)
        elif (tiny := self._tiny_denominator({"ordinary equity": equity.values["equity_parent"] - preferred}, equity.values.get("total_assets") if equity.has("total_assets") else None)) is not None:
            self.metrics["pb"] = _missing("pb", tiny, _PB_FORMULA)
        else:
            base = sm.multiple("pb", "P/B", mcap, equity.values["equity_parent"] - preferred, formula=_PB_FORMULA, denominator_name="ordinary equity")
            self.metrics["pb"] = _from("pb", base, basis="latest balance", as_of=equity.period_end.isoformat(), currency=equity.currency, source=equity.source)
        fcf = self.metrics["fcf"]
        if fcf.available and fcf.currency == self.reporting_currency:
            self.metrics["fcf_yield"] = _from("fcf_yield", sm.yield_of("fcf_yield", "FCF yield", fcf.value, mcap, formula="free cash flow / market cap"), basis=fcf.basis, as_of=fcf.as_of, currency=None, source=fcf.source)
        else:
            self.metrics["fcf_yield"] = _missing("fcf_yield", str(fcf.reason or "currency_mismatch between FCF and market cap"), "free cash flow / market cap")
        if ni_window is None:
            self.metrics["earnings_yield"] = _missing("earnings_yield", self._no_window("net income to parent", ("net_income_parent",), parent=True), _EY_FORMULA)
        elif ni_window.currency != self.reporting_currency:
            self.metrics["earnings_yield"] = _missing("earnings_yield", "currency_mismatch between statements and market cap", _EY_FORMULA)
        elif ordinary is None:
            self.metrics["earnings_yield"] = _missing("earnings_yield", str(ordinary_reason), _EY_FORMULA)
        else:
            self.metrics["earnings_yield"] = _from("earnings_yield", sm.yield_of("earnings_yield", "Earnings yield", ordinary, mcap, formula=_EY_FORMULA), **self._ctx(ni_window))
        ebit = self.metrics["ebit"]
        if ebit.available and ev is not None and ev > 0 and ebit.currency == self.reporting_currency:
            mismatch = self._balance_flow_reason(self.metrics["ev"], date.fromisoformat(str(ebit.as_of)))
            if mismatch is not None:
                self.metrics["ebit_ev_yield"] = _missing("ebit_ev_yield", mismatch)
            else:
                self.metrics["ebit_ev_yield"] = _from("ebit_ev_yield", sm.yield_of("ebit_ev_yield", "EBIT / EV", ebit.value, ev, formula="EBIT / enterprise value"), basis=ebit.basis, as_of=min(str(ebit.as_of), str(self.metrics["ev"].as_of)), source=ebit.source)
        else:
            reason = self.metrics["ev"].reason if ev is None else "needs EBIT and a positive enterprise value"
            self.metrics["ebit_ev_yield"] = _missing("ebit_ev_yield", str(reason), "EBIT / enterprise value")
        self.dividend_yield()
        self.history(mcap)
        self.peer_context()
        self.reverse_valuation(mcap)

    def multiple(self, key: str, numerator: float | None, window: sm.Window | None, item: str, formula: str, denominator_name: str, *, denominator: float | None = None, denominator_reason: str | None = None) -> None:
        if window is None:
            self.metrics[key] = _missing(key, self._no_window(denominator_name, (item,), parent=key == "pe"), formula)
            return
        if window.currency != self.reporting_currency:
            self.metrics[key] = _missing(key, "currency_mismatch between statements and market cap", formula)
            return
        if numerator is None:
            reason = str(self.metrics["ev"].reason) if key.startswith("ev") and self.metrics.get("ev") is not None else "needs market cap"
            self.metrics[key] = _missing(key, reason, formula)
            return
        if key.startswith("ev_") and (mismatch := self._balance_flow_reason(self.metrics["ev"], window.end)) is not None:
            self.metrics[key] = _missing(key, mismatch, formula)
            return
        if denominator_reason is not None:
            self.metrics[key] = _missing(key, denominator_reason, formula)
            return
        if denominator is None:
            denominator = sm.window_sum(window, item)
        base = sm.multiple(key, METRIC_LABELS[key][0], numerator, denominator, formula=formula, denominator_name=denominator_name)
        context = self._ctx(window)
        if key.startswith("ev_"):
            context["as_of"] = min(str(self.metrics["ev"].as_of), window.end.isoformat())
        self.metrics[key] = _from(key, base, **context)

    def dividend_yield(self) -> None:
        market = self.market
        base = sm.dividend_yield(market.dividends_per_share_12m, market.price)
        if market.price is None and market.unavailable_reason:
            base = _missing("dividend_yield", market.unavailable_reason, base.formula)
        elif market.dividends_per_share_12m is None and market.price is not None:
            base = _missing("dividend_yield", market.dividend_reason or "no dividend history is stored for this instrument", base.formula)
        self.metrics["dividend_yield"] = _from(
            "dividend_yield", base, basis="12 months", as_of=market.price_date.isoformat() if market.price_date else None, source="price file dividends"
        )

    def fcf_conversion(self) -> None:
        window = self.window("cfo", "capex", "net_income_parent")
        formula = "free cash flow / net income to parent"
        if window is None:
            self.metrics["fcf_conversion"] = _missing("fcf_conversion", self._no_window("cash flow and net income", ("cfo", "capex", "net_income_parent")), formula)
            return
        net_income = sm.window_sum(window, "net_income_parent")
        fcf = sm.free_cash_flow(sm.window_sum(window, "cfo"), sm.window_sum(window, "capex"))
        if net_income is None or fcf is None:
            self.metrics["fcf_conversion"] = _missing("fcf_conversion", "needs free cash flow and net income", formula)
        elif net_income <= 0:
            self.metrics["fcf_conversion"] = _metric("fcf_conversion", value=None, status=sm.NOT_MEANINGFUL, reason="not meaningful (loss): net income is zero or negative", formula=formula, **self._ctx(window))
        else:
            self.metrics["fcf_conversion"] = _metric("fcf_conversion", value=fcf / net_income, status=sm.OK, formula=formula, **self._ctx(window))

    # ----- quality, earnings-quality and distress scores --------------------------------------

    @staticmethod
    def _usable_values(period: Period) -> dict[str, float]:
        return {name: value for name, value in period.values.items() if period.usable(name)}

    def _dilution(self, prev: Period, opening: float | None, cur: Period, closing: float | None, ctx: dict[str, object]) -> Metric:
        """Economic dilution: a pure split changes the count, not the owners' shares (FINAL-07)."""

        market = self.market
        if market.splits_evidenced_from is not None and opening is not None:
            if prev.period_end < market.splits_evidenced_from:
                return _missing("dilution", "split history is not evidenced across the fiscal years, so the share bases are unverified", "closing shares / opening shares - 1")
            opening *= sm.split_factor(market.splits, prev.period_end, cur.period_end)
        return _from("dilution", sm.dilution(opening, closing), **ctx)

    def quality_metrics(self) -> None:
        """Piotroski F, Beneish M, Altman Z, share dilution and the window-based quality ratios (never zero-filled).

        The evidence build has no sector input: callers pass ``sector_applicable=False`` to the ``stock_metrics`` functions
        for banks and insurers; this build leaves that gate to the route that already sends financials elsewhere.
        """

        mcap, mcap_reason = self.mcap_result
        annual = sorted((p for p in self.known if p.period_type == "FY"), key=lambda p: p.period_end)
        cur = annual[-1] if annual else None
        prev = annual[-2] if len(annual) > 1 else None
        ctx: dict[str, object] = {} if cur is None else {"basis": "FY", "as_of": cur.period_end.isoformat(), "currency": cur.currency, "source": cur.source}
        if cur is None or prev is None:
            pair_reason: str | None = f"needs two consecutive fiscal years; {len(annual)} known at the decision time"
        elif not sm.consecutive_fiscal_years([prev.period_end, cur.period_end]):
            pair_reason = f"a fiscal year is missing between FY{prev.period_end.year} and FY{cur.period_end.year}; not bridged"
        elif prev.currency != cur.currency:
            pair_reason = "currency_mismatch across fiscal reporting periods"
        else:
            pair_reason = None
        if pair_reason is None and cur is not None and prev is not None:
            now, before = self._usable_values(cur), self._usable_values(prev)
            block = self._balance_block(cur) or self._balance_block(prev)
            for key, score, fields in (("piotroski_f", sm.piotroski_f, PIOTROSKI_FIELDS), ("beneish_m", sm.beneish_m, BENEISH_FIELDS)):
                if block:
                    self.metrics[key] = _missing(key, block)
                elif any(self._period_currency_mismatch(item, fields, cur.currency) for item in (cur, prev)):
                    self.metrics[key] = _missing(key, "currency_mismatch between line items of the fiscal years")
                else:
                    self.metrics[key] = _from(key, score(now, before), **ctx)
            self.metrics["dilution"] = self._dilution(prev, before.get("shares_outstanding"), cur, now.get("shares_outstanding"), ctx)
        else:
            for key in ("piotroski_f", "beneish_m", "dilution"):
                self.metrics[key] = _missing(key, str(pair_reason))
        if cur is None:
            self.metrics["altman_z"] = _missing("altman_z", "no fiscal year is known at the decision time")
        elif mcap is None:
            self.metrics["altman_z"] = _missing("altman_z", str(mcap_reason))
        elif cur.currency != self.reporting_currency:
            self.metrics["altman_z"] = _missing("altman_z", "currency_mismatch between statements and market cap")
        elif (block := self._balance_block(cur)) is not None:
            self.metrics["altman_z"] = _missing("altman_z", block)
        elif self._period_currency_mismatch(cur, ALTMAN_FIELDS, cur.currency):
            self.metrics["altman_z"] = _missing("altman_z", "currency_mismatch between line items of the fiscal year")
        else:
            self.metrics["altman_z"] = _from("altman_z", sm.altman_z(self._usable_values(cur), mcap), **ctx)
        self._flow_over_assets("gross_profitability", ("gross_profit",), False,
                               lambda w, assets: sm.gross_profitability(sm.window_sum(w, "gross_profit"), assets))
        self._flow_over_assets("accruals", ("net_income_parent", "cfo"), True,
                               lambda w, assets: sm.accruals_ratio(sm.window_sum(w, "net_income_parent"), sm.window_sum(w, "cfo"), assets))
        window = self.window("cfo", "capex", "stock_based_compensation")
        if window is None:
            self.metrics["sbc_adjusted_fcf"] = _missing("sbc_adjusted_fcf", self._no_window("cash from operations, capex and stock-based compensation", ("cfo", "capex", "stock_based_compensation")))
        else:
            fcf = sm.free_cash_flow(sm.window_sum(window, "cfo"), sm.window_sum(window, "capex"))
            self.metrics["sbc_adjusted_fcf"] = _from("sbc_adjusted_fcf", sm.sbc_adjusted_fcf(fcf, sm.window_sum(window, "stock_based_compensation")), **self._ctx(window))
        for key, fields, score in (
            ("buyback_yield", ("gross_buybacks",),
             lambda w, cap: sm.buyback_yield(sm.window_sum(w, "gross_buybacks"), cap)),
            ("shareholder_yield", ("dividends_paid", "gross_buybacks", "share_issuance"),
             lambda w, cap: sm.shareholder_yield(sm.window_sum(w, "dividends_paid"), sm.window_sum(w, "gross_buybacks"), sm.window_sum(w, "share_issuance"), cap)),
        ):
            window = self.window(*fields)
            if mcap is None:
                self.metrics[key] = _missing(key, str(mcap_reason))
            elif window is None:
                self.metrics[key] = _missing(key, self._no_window(", ".join(f.replace("_", " ") for f in fields), fields))
            elif window.currency != self.reporting_currency:
                self.metrics[key] = _missing(key, "currency_mismatch between statements and market cap")
            else:
                self.metrics[key] = _from(key, score(window, mcap), **self._ctx(window))

    # ----- F6 sector metrics (SEC companyfacts line items; only periods known at the decision time) ---------------

    def sector_metrics(self) -> None:
        mcap, mcap_reason = self.mcap_result
        legs = ("net_income_parent", "da", "gain_on_property_sales", "real_estate_impairment")
        window = self.window(*legs)
        if window is None:
            self.metrics["ffo"] = _missing("ffo", self._no_window("net income, D&A, property-sale gains and impairments", legs))
        else:
            self.metrics["ffo"] = _from("ffo", sm.funds_from_operations(*(sm.window_sum(window, name) for name in legs)), **self._ctx(window))
        self._money_yield("ffo_yield", "ffo", mcap, mcap_reason, "FFO / market cap")
        self._money_yield("sbc_fcf_yield", "sbc_adjusted_fcf", mcap, mcap_reason, "(CFO - capex - stock-based compensation) / market cap")
        self._tangible_metrics(mcap, mcap_reason)
        self._average_ratio("credit_cost", "credit_loss_provision", "loans_net", "provisions for credit losses / average net loans", "average net loans")
        self._average_ratio("nii_to_assets", "net_interest_income", "total_assets", "net interest income / average total assets", "average total assets")
        fields = ("claims_incurred", "acquisition_cost_amortization", "premiums_earned")
        window = self.window(*fields)
        if window is None:
            self.metrics["combined_ratio"] = _missing("combined_ratio", self._no_window("claims, acquisition costs and earned premiums", fields))
        else:
            claims, costs, premiums = (sm.window_sum(window, name) for name in fields)
            ratio = sm.flow_ratio(
                "combined_ratio", METRIC_LABELS["combined_ratio"][0], None if claims is None or costs is None else claims + costs, premiums,
                formula="(claims incurred + amortised acquisition costs) / net earned premiums (proxy: other underwriting costs are not tagged)",
                denominator_name="net earned premiums",
            )
            self.metrics["combined_ratio"] = _from("combined_ratio", ratio, **self._ctx(window))
        self._fy_mean_yield("ebit_ev_yield_5y", "EBIT", lambda p: p.values["ebit"], ("ebit",), 5, 3, "ev",
                            "mean FY EBIT (3-5 consecutive years) / enterprise value")
        self._fy_mean_yield("fcf_yield_3y", "free cash flow", lambda p: sm.free_cash_flow(p.values["cfo"], p.values["capex"]), ("cfo", "capex"), 3, 3,
                            "market_cap", "mean FY free cash flow (3 consecutive years) / market cap")

    def _money_yield(self, key: str, source_key: str, mcap: float | None, mcap_reason: str | None, formula: str) -> None:
        item = self.metrics[source_key]
        if mcap is None:
            self.metrics[key] = _missing(key, str(mcap_reason), formula)
        elif not item.available or item.currency != self.reporting_currency:
            self.metrics[key] = _missing(key, str(item.reason or "currency_mismatch between the amount and market cap"), formula)
        else:
            metric = sm.yield_of(key, METRIC_LABELS[key][0], item.value, mcap, formula=formula)
            self.metrics[key] = _from(key, metric, basis=item.basis, as_of=item.as_of, source=item.source)

    def _tangible(self, period: Period) -> float | None:
        if self._period_currency_mismatch(period, ("equity_parent", "goodwill", "intangibles_ex_goodwill"), period.currency):
            return None
        return sm.tangible_equity(period.values["equity_parent"], period.values["goodwill"], period.values["intangibles_ex_goodwill"])

    def _balance_guard(self, periods: Sequence[Period], denominator: str, value: float | None, scale_period: Period) -> str | None:
        """The balance-sheet block and the tiny-denominator guard, as for pb and roe (blocked, never clamped)."""

        block = next((reason for reason in map(self._balance_block, periods) if reason is not None), None)
        assets = scale_period.values["total_assets"] if scale_period.has("total_assets") else None
        return block or self._tiny_denominator({denominator: value}, assets)

    def _tangible_metrics(self, mcap: float | None, mcap_reason: str | None) -> None:
        names = ("equity_parent", "goodwill", "intangibles_ex_goodwill")
        latest = sm.latest_balance(self.known, names)
        formula = "market cap / (parent equity - preferred stock - goodwill - other intangibles)"
        if mcap is None:
            self.metrics["ptbv"] = _missing("ptbv", str(mcap_reason), formula)
        elif latest is None or latest.currency != self.reporting_currency:
            self.metrics["ptbv"] = _missing("ptbv", "needs parent equity, goodwill and other intangibles of the latest balance sheet in the reporting currency", formula)
        elif (preferred := _preferred(latest)) is None:
            self.metrics["ptbv"] = _missing(
                "ptbv", f"missing_preferred_equity: no valid preferred stock value on the {latest.period_end.isoformat()} balance, so ordinary equity is unknown", formula)
        else:
            tangible = self._tangible(latest)
            ordinary = None if tangible is None else tangible - preferred
            if (guard := self._balance_guard([latest], "tangible equity", ordinary, latest)) is not None:
                self.metrics["ptbv"] = _missing("ptbv", guard, formula)
            else:
                base = sm.multiple("ptbv", "P/TBV", mcap, ordinary, formula=formula, denominator_name="tangible equity")
                self.metrics["ptbv"] = _from("ptbv", base, basis="latest balance", as_of=latest.period_end.isoformat(), currency=latest.currency, source=latest.source)
        window = self.window("net_income_parent", parent=True)
        close = None if window is None else sm.balance_near(self.known, window.end, names, tolerance_days=45)
        opening = None if window is None else sm.opening_balance(self.known, window.end, names)
        formula = "net income to parent / average tangible equity"
        if window is None or close is None or opening is None:
            self.metrics["rote"] = _missing("rote", "needs net income and tangible equity at the window end and one year earlier", formula)
            return
        if any(self._period_currency_mismatch(item, names, window.currency) for item in (close, opening)):
            self.metrics["rote"] = _missing("rote", "currency_mismatch between net income and tangible equity", formula)
            return
        ending, start = self._tangible(close), self._tangible(opening)
        average = None if ending is None or start is None else (ending + start) / 2.0
        if (guard := self._balance_guard([close, opening], "average tangible equity", average, close)) is not None:
            self.metrics["rote"] = _missing("rote", guard, formula)
            return
        ratio = sm.flow_ratio("rote", METRIC_LABELS["rote"][0], sm.window_sum(window, "net_income_parent"), average, formula=formula,
                              denominator_name="average tangible equity")
        self.metrics["rote"] = _from("rote", ratio, **self._ctx(window))

    def _average_ratio(self, key: str, flow: str, balance: str, formula: str, denominator_name: str) -> None:
        """A flow window over the average of the ending and opening balance (same currency, never an older stand-in)."""

        window = self.window(flow)
        if window is None:
            self.metrics[key] = _missing(key, self._no_window(flow.replace("_", " "), (flow,)), formula)
            return
        close = sm.balance_near(self.known, window.end, [balance], tolerance_days=45)
        opening = sm.opening_balance(self.known, window.end, [balance])
        if close is None or opening is None:
            self.metrics[key] = _missing(key, f"needs {balance.replace('_', ' ')} at the window end and one year earlier", formula)
        elif any(self._period_currency_mismatch(item, (balance,), window.currency) for item in (close, opening)):
            self.metrics[key] = _missing(key, f"currency_mismatch between {flow.replace('_', ' ')} and {balance.replace('_', ' ')}", formula)
        elif (guard := self._balance_guard([close, opening], denominator_name, (close.values[balance] + opening.values[balance]) / 2.0, close)) is not None:
            self.metrics[key] = _missing(key, guard, formula)
        else:
            average = (close.values[balance] + opening.values[balance]) / 2.0
            ratio = sm.flow_ratio(key, METRIC_LABELS[key][0], sm.window_sum(window, flow), average, formula=formula, denominator_name=denominator_name)
            self.metrics[key] = _from(key, ratio, **self._ctx(window))

    def _fy_mean_yield(self, key: str, what: str, value, fields: Sequence[str], years: int, minimum: int, base_key: str, formula: str) -> None:  # noqa: ANN001
        """Mean over the latest consecutive known fiscal years (the latest known version of each) / EV or market cap."""

        versions: dict[date, Period] = {}
        for period in sorted((p for p in self.known if p.period_type == "FY"), key=lambda p: p.known_at):
            versions[period.period_end] = period
        chosen: list[Period] = []
        for period in sorted(versions.values(), key=lambda p: p.period_end, reverse=True)[:years]:
            if not period.has(*fields) or period.currency != self.reporting_currency or self._period_currency_mismatch(period, fields, period.currency):
                break
            if chosen and not sm.consecutive_fiscal_years([period.period_end, chosen[-1].period_end]):
                break
            chosen.append(period)
        base = self.metrics.get(base_key)
        amounts = [value(period) for period in chosen]
        if len(chosen) < minimum:
            self.metrics[key] = _missing(key, f"needs {minimum} consecutive fiscal years with {what}; {len(chosen)} known at the decision time", formula)
        elif any(amount is None for amount in amounts):
            self.metrics[key] = _missing(key, f"needs {what} in each fiscal year", formula)
        elif base is None or not base.available or float(base.value) <= 0:  # type: ignore[arg-type]
            self.metrics[key] = _missing(key, str(getattr(base, "reason", None) or f"needs a positive {base_key.replace('_', ' ')}"), formula)
        else:
            years_label = f"FY{chosen[-1].period_end.year}-FY{chosen[0].period_end.year}"
            self.metrics[key] = _metric(
                key, value=sum(amounts) / len(amounts) / float(base.value), status=sm.OK, formula=formula,  # type: ignore[arg-type]
                basis=f"{len(chosen)} FY mean", as_of=min(chosen[0].period_end.isoformat(), str(base.as_of or chosen[0].period_end.isoformat())),
                source=f"{years_label} {'+'.join(sorted({p.source for p in chosen}))}",
            )

    def _flow_over_assets(self, key: str, fields: Sequence[str], average: bool, score) -> None:  # noqa: ANN001
        """A flow window over ending total assets, or over the average of the ending and opening total assets."""

        window = self.window(*fields)
        if window is None:
            self.metrics[key] = _missing(key, self._no_window(", ".join(name.replace("_", " ") for name in fields), fields))
            return
        close = sm.balance_near(self.known, window.end, ["total_assets"], tolerance_days=45)
        opening = sm.opening_balance(self.known, window.end, ["total_assets"]) if average else close
        if close is None or opening is None:
            self.metrics[key] = _missing(key, "needs total assets at the window end" + (" and one year earlier" if average else ""))
        elif any(self._period_currency_mismatch(item, ("total_assets",), window.currency) for item in (close, opening)):
            self.metrics[key] = _missing(key, "currency_mismatch between income and total assets")
        else:
            assets = (close.values["total_assets"] + opening.values["total_assets"]) / 2.0
            self.metrics[key] = _from(key, score(window, assets), **self._ctx(window))

    # ----- history / peers / reverse valuation -------------------------------------------

    def history(self, mcap: float) -> None:
        pe = self.metrics["pe"]
        min_points = int(self.valuation.get("history_min_points", 12))
        years = int(self.valuation.get("history_years", 5))
        key = "pe_percentile"
        if not pe.available:
            self.metrics[key] = _missing(key, f"needs a meaningful P/E: {pe.reason}")
            return
        series = self.market.price_series
        if not series:
            self.metrics[key] = _missing(key, "no stored price history to rebuild past P/E readings")
            return
        quote_major, _ = sm.minor_unit(self.market.price_currency or "", self.minor)
        reporting_major, _ = sm.minor_unit(self.reporting_currency or "", self.minor)
        if quote_major != reporting_major:
            self.metrics[key] = _missing(key, f"the price currency ({quote_major}) differs from the reporting currency ({reporting_major}); rebuilding past P/E needs a daily FX series, which is not loaded")
            return
        values: list[float] = []
        dates: list[date] = []
        start = self.decision_time.date() - timedelta(days=int(365.25 * years))
        for sample_date, close in series:
            if sample_date < start or sample_date > self.decision_time.date():
                continue
            value = self._pe_at(sample_date, close)
            if value is not None:
                values.append(value)
                dates.append(sample_date)
        self.history_points = len(values)
        if len(values) < min_points:
            self.metrics[key] = _missing(
                key,
                f"needs {min_points} month-end P/E readings in {years} years; only {len(values)} can be rebuilt "
                "from filings known at each date",
                "share of past month-end P/E readings at or below the current P/E",
            )
            return
        rank = sm.percentile_rank(values, pe.value)
        self.metrics[key] = _metric(
            key,
            value=rank,
            status=sm.OK,
            basis=f"{years}y point-in-time",
            as_of=max(dates).isoformat(),
            source=f"{len(values)} month-end readings",
            formula="share of the instrument's own past month-end P/E readings (each from filings known then) at or below today's P/E",
        )

    def _pe_at(self, when: date, close: float) -> float | None:
        moment = sm.as_utc(when)
        if moment is None:
            return None
        known = sm.known_periods(self.all_periods, moment)
        window = _earnings_window(known, self.span)
        balance = sm.latest_reported_shares(self.all_periods, moment)
        if window is None or balance is None:
            return None
        if (when - window.end).days > self.stale_days or sm.share_count_is_stale(balance, moment, self.stale_days):
            return None
        income, _ = _ordinary_income(window, known)
        price, _ = sm.to_currency(close, self.market.price_currency or "", window.currency, fx_rate=None, minor_units=self.minor)
        shares = balance.values["shares_outstanding"]
        market = self.market
        if market.splits_evidenced_from is not None:
            if balance.period_end < market.splits_evidenced_from:
                return None  # the share basis of that filing is unverified at `when`
            shares *= sm.split_factor(market.splits, balance.period_end, when)
        mcap = sm.market_cap(price, shares)
        if mcap is None or income is None or income <= 0:
            return None
        return mcap / income

    def peer_context(self) -> None:
        peers_cfg = self.config.get("peers", {}) if isinstance(self.config.get("peers"), Mapping) else {}
        for key in ("pe", "ev_ebit", "ev_sales", "pb", "roe", "ebit_margin", "fcf_yield", "dividend_yield", "revenue_cagr"):
            others = {pid: v for pid, v in (self.peer_values.get(key) or {}).items() if pid != self.id and v is not None}
            own = self.metrics.get(key)
            own_value = own.value if own is not None and own.available and self._metric_freshness_reason(own) is None else None
            median = sm.median(others.values())
            premium = None
            if own_value is not None and median not in (None, 0.0) and key in {"pe", "ev_ebit", "ev_sales", "pb"}:
                premium = own_value / median - 1.0  # type: ignore[operator]
            self.peer_stats[key] = PeerStat(key, own_value, median, len(others), premium)
        stat = self.peer_stats["pe"]
        minimum = int(peers_cfg.get("min_for_score", 3))
        if stat.premium is None:
            reason = "no meaningful own P/E" if stat.own is None else f"needs {minimum} peers with a meaningful P/E; have {stat.count}"
            self.metrics["pe_vs_peers"] = _missing("pe_vs_peers", reason, "own P/E / median peer P/E - 1")
        elif stat.count < minimum:
            self.metrics["pe_vs_peers"] = _metric("pe_vs_peers", value=stat.premium, status=sm.UNAVAILABLE, reason=f"only {stat.count} peer{'' if stat.count == 1 else 's'} with a meaningful P/E; {minimum} needed", formula="own P/E / median peer P/E - 1")
        else:
            self.metrics["pe_vs_peers"] = _metric("pe_vs_peers", value=stat.premium, status=sm.OK, basis="spot", source=f"median of {stat.count} peers (instrument excluded)", formula="own P/E / median peer P/E - 1")

    def reverse_valuation(self, mcap: float) -> None:
        r = sm._finite(self.valuation.get("cost_of_equity"))
        terminal = sm._finite(self.valuation.get("terminal_growth"))
        years = int(self.valuation.get("stage1_years", 5))
        pe = self.metrics["pe"]
        window = self.window("dividends_paid", "net_income_parent")
        payout = None
        payout_reason = None
        if window is not None:
            income = sm.window_sum(window, "net_income_parent")
            dividends = sm.window_sum(window, "dividends_paid")
            ordinary, _ = _ordinary_income(window, self.known)
            if ordinary is not None and ordinary > 0 and dividends is not None:
                if income is not None and ordinary < income:  # a prior claim took part of the parent income
                    payout_reason = "payout_scope_unverified: dividends paid may include preferred dividends"
                else:
                    payout = abs(dividends) / ordinary
        base = sm.implied_growth_from_pe(pe.value if pe.available else None, payout, r)
        if not pe.available and r is not None:
            base = _missing("implied_growth_pe", f"needs a meaningful P/E: {pe.reason}", base.formula)
        elif payout_reason is not None and r is not None and pe.available:
            base = _missing("implied_growth_pe", payout_reason, base.formula)
        self.metrics["implied_growth_pe"] = _from("implied_growth_pe", base, basis="spot", source="P/E, payout, configured cost of equity" if base.available else None)
        fcf = self.metrics["fcf"]
        dcf = sm.implied_growth_from_dcf(mcap, fcf.value if fcf.available else None, r, terminal, years)
        self.metrics["implied_growth_dcf"] = _from("implied_growth_dcf", dcf, basis="spot", source="FCF, market cap, configured cost of equity" if dcf.available else None)

    # ----- components ----------------------------------------------------------------

    def _sub(self, group: str, key: str, label: str, value: float | None, display: str, *, reason: str | None = None, forced: float | None = None) -> SubScore:
        cfg = (self.scoring.get(group, {}) or {}).get(key, {})  # type: ignore[union-attr]
        if forced is not None:
            return SubScore(key, label, value, display, forced, reason)
        if value is None:
            return SubScore(key, label, None, "—", None, reason or "unavailable")
        score = linear_score(value, float(cfg.get("low", 0.0)), float(cfg.get("high", 1.0)))
        return SubScore(key, label, value, display, score, reason)

    def _metric_sub(self, group: str, key: str, metric_key: str, label: str, fmt) -> SubScore:  # noqa: ANN001
        metric = self.metrics.get(metric_key)
        loss = float(self.scoring.get("loss_subscore", 0.0))
        if metric is None:
            return SubScore(key, label, None, "—", None, "not calculated")
        freshness_reason = self._metric_freshness_reason(metric)
        if freshness_reason is not None:
            display = fmt(metric.value) if metric.value is not None else "—"
            return SubScore(key, label, metric.value, display, None, freshness_reason)
        if metric.available:
            return self._sub(group, key, label, metric.value, fmt(metric.value))
        if metric.status == sm.NOT_MEANINGFUL and "loss" in str(metric.reason):
            return SubScore(key, label, None, "loss", loss, f"{metric.reason}; scored {loss:g} (a known loss, not missing data)")
        return SubScore(key, label, None, "—", None, metric.reason or "unavailable")

    def _cohort_cfg(self) -> Mapping[str, object]:
        cfg = self.scoring.get("cohort", {})
        return cfg if isinstance(cfg, Mapping) else {}

    def _pick_cohort(self, metric_key: str) -> tuple[str | None, list[float], int]:
        """First cohort level (industry -> sector -> region -> universe) with enough peers that report ``metric_key``."""

        minimum = int(self._cohort_cfg().get("min_peers", 3))
        best = 0
        for level, metrics in (self.cohort_values or {}).items():
            values = [float(v) for pid, v in (metrics.get(metric_key) or {}).items() if pid != self.id and sm._finite(v) is not None]
            best = max(best, len(values))
            if len(values) >= minimum:
                return level, values, len(values)
        return None, [], best

    def _shrink_cfg(self) -> Mapping[str, object]:
        cfg = self.scoring.get("shrinkage", {})
        return cfg if isinstance(cfg, Mapping) else {}

    def _uncertainty_cfg(self) -> Mapping[str, object]:
        cfg = self.scoring.get("uncertainty", {})
        return cfg if isinstance(cfg, Mapping) else {}

    def _observations(self, metric_key: str) -> int:
        """Fiscal years known at the decision time that carry every statement field behind ``metric_key`` (at least 1: a TTM window is one year)."""

        fields = SHRINK_FIELDS[metric_key]
        years = {p.period_end for p in self.known_with_parent_income if p.period_type == "FY" and (
            p.has(*fields) or (metric_key == "roic" and p.has(*fields[:-1], "cash") and not p.has_numeric("cash_sti") and not p.blocked_state("cash_sti"))
        )}
        return max(1, len(years))

    def _band(self, metric_key: str, values: Sequence[float], raw: float, shrunk: float, score: float, *, lower_is_better: bool, cap: float | None) -> tuple[float, float] | None:
        """Bootstrap p10/p90 of the cohort percentile of the shrunk value, widened to the unshrunk position; informational only."""

        cfg = self._uncertainty_cfg()
        try:
            lo_q, hi_q = float(cfg.get("lower_quantile", 0.10)), float(cfg.get("upper_quantile", 0.90))
            samples = int(cfg.get("bootstrap_samples", 200))
            ones = [1.0] * len(values)
            seed = zlib.crc32(f"{self.id}|{metric_key}".encode())
            low_p, high_p = bootstrap_percentile_interval(values, ones, shrunk, parent_percentile=0.5, shrinkage_strength=0.0, seed=seed, samples=samples, lower_quantile=lo_q, upper_quantile=hi_q)
        except (TypeError, ValueError, ZeroDivisionError):
            return None  # an unverifiable band is absent, never guessed
        raw_p = weighted_empirical_cdf(values, ones, raw)
        points = [10.0 * (1.0 - p if lower_is_better else p) for p in (low_p, high_p, raw_p)]
        low, high = min(points + [score]), max(points + [score])
        if cap is not None:
            high = max(min(high, cap), score)
        return round(low, 4), round(high, 4)

    def _cohort_sub(self, sub: SubScore, metric_key: str, group: str, *, lower_is_better: bool = False, yield_floor: bool = False) -> SubScore:
        """Re-score a ladder-scored input as its percentile inside the narrowest sufficiently large cohort.

        Noisy fundamentals are first shrunk toward the cohort median with weight n/(n+k); both values are stored and
        the percentile uses the shrunk one. Without a cohort median the input is unavailable.
        """

        if sub.score is None or sub.value is None:
            return sub  # unavailable (kept unavailable) or an explicit forced score such as a known loss
        shrinkable = metric_key in SHRINK_FIELDS
        if self.cohort_values is None:
            if shrinkable:
                return replace(
                    sub,
                    score=None,
                    cohort_level=None,
                    reason=f"no cohort median for {sub.label}; a short-history estimate is not scored without a prior",
                )
            return replace(sub, cohort_level="absolute_unadjusted")
        level, values, count = self._pick_cohort(metric_key)
        if level is None:
            minimum = int(self._cohort_cfg().get("min_peers", 3))
            return replace(sub, score=None, cohort_level=None, peer_count=count, reason=f"needs {minimum} peers with {sub.label} in the industry, sector, region or stock universe cohort; best cohort has {count}; not scored")
        raw = float(sub.value)
        target = raw
        extra: dict[str, object] = {}
        shrink = self._shrink_cfg()
        if shrinkable:
            median = sm.median(values)
            if median is None:
                return replace(sub, score=None, cohort_level=level, peer_count=count, reason=f"no cohort median for {sub.label}; a short-history estimate is not scored without a prior")
            n = self._observations(metric_key)
            try:
                k = float(shrink.get("k", 4))
            except (TypeError, ValueError):
                k = float("nan")
            if sm._finite(k) is None or k < 0:
                return replace(sub, score=None, cohort_level=level, peer_count=count, reason=f"shrinkage k is invalid for {sub.label}; not scored")
            weight = n / (n + k)
            target = weight * raw + (1.0 - weight) * median
            extra = {"raw_value": raw, "shrunk_value": target, "observations": n, "shrink_weight": weight}
        percentile = weighted_empirical_cdf(values, [1.0] * len(values), target)
        score = round(10.0 * ((1.0 - percentile) if lower_is_better else percentile), 4)
        reason = sub.reason
        cap: float | None = None
        if yield_floor and sub.value <= 0:
            cap = float(self._cohort_cfg().get("negative_yield_score_cap", 0.0))
            if score > cap:
                score = cap
                reason = "non-positive yield capped: a loss-making or cash-burning stock is never scored as cheap"
        band = self._band(metric_key, values, raw, target, score, lower_is_better=lower_is_better, cap=cap)
        if band is not None:
            extra.update(band_low=band[0], band_high=band[1])
        return replace(sub, score=score, cohort_level=level, peer_count=count, reason=reason, **extra)

    def _metric_freshness_reason(self, metric: Metric) -> str | None:
        return metric_freshness_reason(metric, self.decision_time, self.stale_days)

    def components(self) -> dict[str, Component]:
        reason = self._not_scorable_reason()
        if reason is not None:
            as_of, _freshness = self._freshness()
            source = f"{self._dataset()}:fundamentals"
            return {
                "stock_value": Component("stock_value", "Stock value", None, (), source, as_of, "unavailable", f"Stock value: {reason}."),
                "stock_quality": Component("stock_quality", "Stock quality", None, (), source, as_of, "unavailable", f"Stock quality: {reason}."),
                "analyst_revision": self.analyst_component(),
            }
        return {
            "stock_value": self.value_component(),
            "stock_quality": self.quality_component(),
            "analyst_revision": self.analyst_component(),
        }

    # ----- sector metric sets (scoring.metric_sets) ------------------------------------------

    def _metric_set(self) -> tuple[str | None, Mapping[str, object]]:
        """The configured set of this stock: an industry match wins over a sector match; none = the default lists."""

        sets = self.scoring.get("metric_sets", {})
        if not isinstance(sets, Mapping):
            return None, {}
        for text, field_name in ((self.industry, "industries"), (self.sector, "sectors")):
            if not text:
                continue
            for name, spec in sets.items():
                if isinstance(spec, Mapping) and text.casefold() in {str(item).casefold() for item in spec.get(field_name) or ()}:
                    return str(name), spec
        return None, {}

    def _not_scorable_reason(self) -> str | None:
        """Pre-revenue firms of the configured industries (biotech, junior miners) are not scorable, never ranked at 0."""

        cfg = self.scoring.get("not_scorable", {})
        industries = {str(item).casefold() for item in (cfg.get("industries") or ())} if isinstance(cfg, Mapping) else set()
        if not self.known or not self.industry or self.industry.casefold() not in industries:
            return None
        revenue = self.metrics.get("revenue")
        if revenue is not None and revenue.available and float(revenue.value) > 0:  # type: ignore[arg-type]
            return None
        return f"not scorable: no positive revenue is known at the decision time for this {self.industry} company (pre-revenue)"

    def _extra_sub(self, group: str, key: str) -> SubScore:
        """A set input outside the default lists: the metric of the same key, scored in its cohort."""

        label, fmt, lower_is_better, floor = SET_INPUTS.get(key, (METRIC_LABELS.get(key, (key, ""))[0], tx.pct, False, False))
        return self._cohort_sub(self._metric_sub(group, key, key, label, fmt), key, group, lower_is_better=lower_is_better, yield_floor=floor)

    def _apply_set(self, group: str, subs: list[SubScore]) -> tuple[list[SubScore], Mapping[str, float] | None, str, int | None]:
        """The set's inputs, weights and minimum input count for ``group``; the default inputs it leaves out are "not applicable" (never 0).

        The minimum is the set's ``<group>_min_inputs`` (an integer from 1 to the number of set inputs); None when it is
        missing or invalid, and then the component is not scored (IT-037).
        """

        name, spec = self._metric_set()
        chosen = spec.get(group) if spec else None
        if not isinstance(chosen, Mapping) or not chosen:
            return subs, None, "", None
        by_key = {item.key: item for item in subs}
        selected = [by_key.get(str(key)) or self._extra_sub(group, str(key)) for key in chosen]
        left_out = [item.label for item in subs if item.key not in chosen]
        note = f" Not applicable for the {name} metric set: {', '.join(left_out)}." if left_out else ""
        minimum = spec.get(f"{group}_min_inputs")
        if isinstance(minimum, bool) or not isinstance(minimum, int) or not 1 <= minimum <= len(chosen):
            minimum = None
            note += f" Not scored: metric set {name} has no valid {group}_min_inputs."
        return selected, {str(key): float(weight) for key, weight in chosen.items()}, note, minimum

    def _assemble(self, key: str, label: str, subs: list[SubScore], group: str, source_id: str, as_of: str | None, freshness: str) -> Component:
        cfg = self.scoring.get(group, {}) or {}
        min_inputs = int(cfg.get("min_inputs", 2)) if isinstance(cfg, Mapping) else 2
        subs, set_weights, note, set_minimum = self._apply_set(group, subs) if key in {"stock_value", "stock_quality"} else (subs, None, "", None)
        if set_minimum is not None:
            min_inputs = set_minimum  # a set states its own minimum; the group minimum does not apply to it
        if freshness == "stale":
            subs = [
                SubScore(
                    item.key,
                    item.label,
                    item.value,
                    item.display,
                    None,
                    f"stale report; display only, excluded from scoring ({item.reason or 'input was score-eligible'})",
                )
                for item in subs
            ]
        used = [s for s in subs if s.score is not None]
        weights = {s.key: float((cfg.get(s.key, {}) or {}).get("weight", 1.0)) for s in subs} if isinstance(cfg, Mapping) else {}
        if set_weights is not None:
            weights = dict(set_weights)
        total_weight = sum(weights.get(s.key, 1.0) for s in used)
        score = None
        if len(used) >= min_inputs and total_weight > 0 and (set_weights is None or set_minimum is not None):
            score = round(sum(float(s.score) * weights.get(s.key, 1.0) for s in used) / total_weight, 2)  # type: ignore[arg-type]
        why = self._why(label, score, subs, min_inputs) + note
        band_low = band_high = None
        stable: bool | None = None
        basis: str | None = None
        if score is not None and any(s.band_low is not None for s in used):
            lows = sum((s.band_low if s.band_low is not None else float(s.score)) * weights.get(s.key, 1.0) for s in used) / total_weight  # type: ignore[arg-type]
            highs = sum((s.band_high if s.band_high is not None else float(s.score)) * weights.get(s.key, 1.0) for s in used) / total_weight  # type: ignore[arg-type]
            band_low, band_high = round(min(lows, score), 2), round(max(highs, score), 2)
            stable = band_is_label_stable(band_low, band_high, self.label_boundaries())
            banded = sum(1 for s in used if s.band_low is not None)
            basis = (f"peer-rank sensitivity: bootstrap p10/p90 of cohort percentiles for {banded} of {len(used)} inputs, added as if the inputs move together; "
                     "the others are held at their point score; not accounting, forecast or return uncertainty; no coverage guarantee")
        if freshness == "stale":
            why = f"Stale: the newest reporting evidence is older than {self.stale_days} days, so it is shown but not scored. {why}"
        return Component(key, label, score, tuple(subs), source_id, as_of, freshness, why, band_low, band_high, stable, basis)

    def label_boundaries(self) -> tuple[float, ...]:
        return label_boundaries_from(self._uncertainty_cfg())

    def _why(self, label: str, score: float | None, subs: list[SubScore], min_inputs: int) -> str:
        used = [s for s in subs if s.score is not None]
        parts = [f"{s.label} {s.display} ({tx.score(s.score)}/10)" for s in used]
        missing = [f"{s.label} ({s.reason})" for s in subs if s.score is None]
        if score is None:
            lead = f"{label} has {len(used)} of {len(subs)} inputs; at least {min_inputs} are needed, so it is not scored."
        else:
            lead = f"{label} {score:.1f}/10 from {len(used)} of {len(subs)} inputs: " + "; ".join(parts) + "."
        if missing and score is not None:
            lead += " Not used: " + "; ".join(missing) + "."
        elif missing:
            lead += " Missing: " + "; ".join(missing) + "."
        return lead

    def _freshness(self) -> tuple[str | None, str]:
        if not self.known:
            return None, "unavailable"
        newest = max(self.known, key=lambda p: p.known_at)
        as_of = newest.known_at.date().isoformat()
        freshness_dates = [
            p.period_end
            for p in self.known
        ]
        latest_report_date = max(freshness_dates)
        age = (self.decision_time.date() - latest_report_date).days
        return as_of, "ok" if age <= self.stale_days else "stale"

    def _dataset(self) -> str:
        sources = sorted({p.source for p in self.known})
        return sources[0] if len(sources) == 1 else "sec_edgar" if "sec_edgar" in sources else (sources[0] if sources else "yfinance")

    def value_component(self) -> Component:
        group = "value"
        subs = [
            self._cohort_sub(self._metric_sub(group, key, key, label, tx.pct), key, group, yield_floor=True)
            for key, label in (("earnings_yield", "Earnings yield"), ("fcf_yield", "FCF yield"), ("ebit_ev_yield", "EBIT/EV"))
        ]
        pct = self.metrics.get("pe_percentile")
        pe = self.metrics.get("pe")
        if pct is not None and pct.available and self._metric_freshness_reason(pct) is None and pe is not None and pe.available and self._metric_freshness_reason(pe) is None:
            subs.append(self._sub(group, "pe_history_percentile", "P/E vs own history", pct.value, f"{pct.value * 100:.0f}th pct"))
        else:
            reason = (self._metric_freshness_reason(pe) if pe is not None else None) or (self._metric_freshness_reason(pct) if pct is not None else None) or getattr(pct, "reason", None) or "not calculated"
            subs.append(SubScore("pe_history_percentile", "P/E vs own history", None, "—", None, reason))
        rel = self.metrics.get("pe_vs_peers")
        if self.cohort_values is not None:
            if pe is not None and pe.available and self._metric_freshness_reason(pe) is None:
                own_pe = float(pe.value)  # type: ignore[arg-type]
                subs.append(self._cohort_sub(self._sub(group, "pe_vs_peers_discount", "P/E vs peers", own_pe, f"P/E {own_pe:.1f}"), "pe", group, lower_is_better=True))
            else:
                reason = (self._metric_freshness_reason(pe) if pe is not None else None) or getattr(pe, "reason", None) or "not calculated"
                subs.append(SubScore("pe_vs_peers_discount", "P/E vs peers", None, "—", None, reason))
        elif rel is not None and rel.available:
            subs.append(self._sub(group, "pe_vs_peers_discount", "P/E vs peers", -rel.value, f"{-rel.value * 100:+.0f}% discount"))
        else:
            subs.append(SubScore("pe_vs_peers_discount", "P/E vs peers", None, "—", None, getattr(rel, "reason", None) or "not calculated"))
        as_of, freshness = self._freshness()
        return self._assemble("stock_value", "Stock value", subs, group, f"{self._dataset()}:fundamentals", as_of, freshness)

    def quality_component(self) -> Component:
        group = "quality"
        subs = [
            self._cohort_sub(self._metric_sub(group, key, key, label, tx.pct), key, group, yield_floor=True)
            for key, label in (("roe", "ROE"), ("roic", "ROIC"), ("ebit_margin", "EBIT margin"))
        ]
        leverage = self.metrics.get("net_debt_to_ebitda")
        net = self.metrics.get("net_debt")
        if leverage is not None and leverage.available:
            subs.append(self._cohort_sub(self._sub(group, "net_debt_to_ebitda", "Net debt/EBITDA", leverage.value, tx.times(leverage.value)), "net_debt_to_ebitda", group, lower_is_better=True))
        elif leverage is not None and leverage.status == sm.NOT_MEANINGFUL and net is not None and net.available:
            if net.value <= 0:
                subs.append(SubScore("net_debt_to_ebitda", "Net debt/EBITDA", None, "net cash", 10.0, "EBITDA is not positive but the company holds net cash"))
            else:
                subs.append(SubScore("net_debt_to_ebitda", "Net debt/EBITDA", None, "n/m", 0.0, "EBITDA is not positive while net debt is positive"))
        else:
            subs.append(SubScore("net_debt_to_ebitda", "Net debt/EBITDA", None, "—", None, getattr(leverage, "reason", None) or "not calculated"))
        subs.append(self._cohort_sub(self._metric_sub(group, "fcf_conversion", "fcf_conversion", "FCF/net income", tx.pct), "fcf_conversion", group))
        subs.append(self._cohort_sub(self._metric_sub(group, "revenue_cagr", "revenue_cagr", "Revenue growth", tx.pct), "revenue_cagr", group))
        as_of, freshness = self._freshness()
        return self._assemble("stock_quality", "Stock quality", subs, group, f"{self._dataset()}:fundamentals", as_of, freshness)

    def analyst_component(self) -> Component:
        group = "analyst_revision"
        a = self.analyst
        cfg = self.scoring.get(group, {}) or {}
        subs: list[SubScore] = []
        reason = (a.unavailable_reason if a is not None else None) or "no analyst estimate snapshot is stored for this instrument"
        known = a is not None and a.known_at is not None and a.known_at <= self.decision_time
        if a is not None and a.known_at is not None and not known:
            reason = "analyst snapshot is dated after the decision time"
        max_age = int(cfg.get("max_age_days", ANALYST_MAX_AGE_DAYS)) if isinstance(cfg, Mapping) else ANALYST_MAX_AGE_DAYS
        if known:
            age = (self.decision_time - a.known_at).days  # type: ignore[union-attr, operator]
            fields = (a.eps_current, a.eps_90d_ago, a.revisions_up_30d, a.revisions_down_30d)  # type: ignore[union-attr]
            if age > max_age:
                known, reason = False, f"analyst snapshot is {age} days old; at most {max_age} are scored"
            elif any(value is None for value in fields):
                known, reason = False, "analyst snapshot is partial (missing estimate or revision fields); not scored"
            elif a.revisions_up_30d < 0 or a.revisions_down_30d < 0:  # type: ignore[union-attr, operator]
                known, reason = False, "analyst snapshot has a negative revision count; not scored"
        change = None
        if known and a.eps_current is not None and a.eps_90d_ago not in (None, 0.0):
            change = a.eps_current / a.eps_90d_ago - 1.0 if a.eps_90d_ago > 0 else None
        subs.append(
            self._sub(group, "eps_estimate_change_90d", "EPS estimate change (90d)", change, tx.pct(change), reason=None if change is not None else (reason if not known else "needs a positive EPS estimate 90 days ago"))
        )
        share = None
        min_analysts = float(cfg.get("min_analysts", 3)) if isinstance(cfg, Mapping) else 3.0
        if known and a.revisions_up_30d is not None and a.revisions_down_30d is not None:
            total = a.revisions_up_30d + a.revisions_down_30d
            share = a.revisions_up_30d / total if total >= min_analysts else None
        subs.append(
            self._sub(group, "up_share_30d", "Upward share of revisions (30d)", share, tx.pct(share), reason=None if share is not None else (reason if not known else f"fewer than {min_analysts:g} revisions in 30 days"))
        )
        as_of = a.known_at.date().isoformat() if known and a.known_at else None
        component = self._assemble("analyst_revision", "Analyst revision", subs, group, f"{(a.source if a else 'yfinance')}:analyst_estimates", as_of, "ok" if known else "unavailable")
        return component


def label_boundaries_from(uncertainty_cfg: Mapping[str, object]) -> tuple[float, ...]:
    raw = uncertainty_cfg.get("label_boundaries") if isinstance(uncertainty_cfg, Mapping) else None
    values = (
        sorted({value for item in raw if (value := sm._finite(item)) is not None and 0.0 <= value <= 10.0})
        if isinstance(raw, Sequence) and not isinstance(raw, str) and raw
        else []
    )
    return tuple(values) if values else DEFAULT_LABEL_BOUNDARIES


def band_is_label_stable(low: float, high: float, boundaries: Sequence[float]) -> bool:
    """False when the band spans a label boundary (a label is entered at ``score >= boundary``)."""

    low_value, high_value = sm._finite(low), sm._finite(high)
    if low_value is None or high_value is None or not 0.0 <= low_value <= high_value <= 10.0:
        return False
    valid_boundaries = [value for item in boundaries if (value := sm._finite(item)) is not None and 0.0 <= value <= 10.0]
    return sum(1 for boundary in valid_boundaries if boundary <= low_value) == sum(1 for boundary in valid_boundaries if boundary <= high_value)


def metric_freshness_reason(metric: Metric, decision_time: datetime, stale_days: int) -> str | None:
    """Why a metric may not enter a score (undated, future-dated or stale), else None."""

    if metric.status == sm.UNAVAILABLE:
        return None
    if metric.as_of is None:
        return "metric date is unavailable; not eligible for scoring"
    try:
        period_end = date.fromisoformat(str(metric.as_of)[:10])
    except ValueError:
        return "metric date is unverifiable; not eligible for scoring"
    # Publication proves availability, never renews the age of fiscal evidence.
    age = (decision_time.date() - period_end).days
    if age < 0:
        return "metric is dated after the decision time; not eligible for scoring"
    if age > stale_days:
        return f"stale report ({age} days); display only, excluded from scoring"
    return None


def build_stock_evidence(
    instrument_id: str,
    periods: Sequence[Period],
    decision_time: datetime,
    market: MarketInputs,
    analyst: AnalystInputs | None,
    config: Mapping[str, object],
    *,
    peer_values: Mapping[str, Mapping[str, float]] | None = None,
    cohort_values: Mapping[str, Mapping[str, Mapping[str, float]]] | None = None,
    no_data_reason: str | None = None,
    sector: str | None = None,
    industry: str | None = None,
    blocks: dict[tuple[int, ...], dict[str, Metric]] | None = None,
) -> StockEvidence:
    """Metrics, peer context and the three score components for one stock at ``decision_time``.

    ``sector`` (one label, ``stock_labels.sector_label``) and ``industry`` select the configured metric set.
    ``blocks``: the flow and balance metrics per known version set (keyed by the ``Period`` objects' ids), for one
    config; the caller keeps those objects alive as long as the dict.
    """

    return _Builder(instrument_id, periods, decision_time, market, analyst, config, peer_values, no_data_reason, cohort_values, sector, industry, blocks).build()
