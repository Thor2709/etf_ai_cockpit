# Stock fundamentals evidence

`ISSUE-0023` retains the existing five-section fundamentals contract as a compatibility surface while hardening its evidence boundary. Valuation, profitability, leverage, growth and shareholder return remain measurements, not actions or universally comparable recommendations.

Canonical rows require a valid, non-future as-of date and all five finite, non-boolean values to be score-eligible. Stale, malformed, future or incomplete rows remain visible with warnings but fail closed for screening ranks. Missing values are never converted to zero or negative evidence.

Source merging is deterministic only for matching canonical instrument and reporting period. Official evidence may outrank vendor evidence within that boundary; mismatched source rows are excluded and force manual review. Persisted rows retain compact per-section provenance alongside source authority, as-of date, missing fields, stale fields, limitations and sector-relative availability.

Screener and Instrument Detail expose the same five-section values and lineage. Instrument Detail also carries available canonical statement history, coverage and reconciliation evidence. All outputs set `execution_allowed=false` and `executable_authority=false`.

Sector-specific adapters, new remote provider integrations, universal scoring thresholds, forecast conversion and broker/execution authority remain outside this initial hardening slice.

## Readiness-gate rules (2026-12-16)

- T-J08c: the ordinary-earnings window (P/E, earnings yield, P/E history) accepts, per period, net income available to common stockholders or net income to the parent. Income to common is the filer's own EPS numerator and is net of non-controlling interests and preferred claims by definition; its currency is checked per period.
- T-A16d / OD-9: banks, insurers and lenders (Credit Services, Capital Markets, Mortgage Finance) score value and quality on the shipped `scoring.metric_sets` bank, insurer and lender_broker sets (P/TBV, ROTE, credit cost, NII/assets, combined ratio). A financial industry that no set lists, or a blank industry, stays unavailable (fail closed).
- Share count: without a usable cover-page count, the latest filed weighted diluted share count (at most `stale_days` old) is used. An all-class diluted count is checked against the provider market cap; without one, against the provider share count.
- T-A01 claims / OD-9: the face of the balance sheet (presentation linkbase of each 10-K / 10-Q, parsed by `etf_kernels.balance_sheet_face`) proves a zero temporary equity, preferred stock or non-controlling interest when it has no such caption (Reg S-X 5-02, ASC 480-10-S99-3A). Face rows (`source_ref` `sec_face:<accession>`, state `derived`) carry only claims no stored row of that balance states, and never override a reported value. A 10-K face is also the fourth-quarter balance. With both claims known, the claims outside parent equity are temporary equity plus non-controlling interest when the balance totals are missing. Each filing is read once; the weekly job reads the last 400 days.
- T-J08c EPS proof (2026-12-17): when no claim is proven zero, a period whose diluted EPS x weighted diluted shares equals net income to parent within 0.5 % has income to common equal to net income to parent; a fourth quarter derived as FY minus 9 months has no EPS of its own and is covered by the proof of its fiscal year (ASC 260-10-45-11: the EPS numerator is net of preferred dividends and redemption-value adjustments). 0.5 % is above cent rounding and below the smallest real preferred claim seen (0.9 %).
- T-A16d share count, last resort (2026-12-17): with no usable filed count (none, or older than `stale_days`), the provider share count known at the decision is used only when a provider market cap is known; market_cap() then requires price x shares within 25 % of it. Up-C and multi-class issuers whose provider cap counts other classes or partnership units stay unavailable.
