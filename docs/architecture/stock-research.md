# Stock research evidence

ISSUE-0092, ISSUE-0093 and ISSUE-0096 provide a local statement-derived Stock
Research workspace. Profitability, earnings quality, balance-sheet, solvency
and valuation outputs are transparent dictionaries carrying formulas, periods,
source IDs, coverage and confidence. Negative, missing and structurally
inapplicable values are separate states.

Valuation uses explicit scenario assumptions for relative measures, DCF,
reverse DCF and residual income. It exposes ranges and model disagreement
instead of a single fair-value claim. Special sectors are marked for adapters;
industrial distress evidence is contextual and is not a credit rating.

No remote provider, broker, order or action authority is introduced. All
outputs retain `execution_allowed=false`, and missing statement or market
inputs remain readable unavailable states in the `/stock-research` workspace.

Local SEC document search accepts a verified issuer CIK and optional 10-K
form, accession and reporting period. Retrieval applies these filters before
ranking and uses the local availability time as well as SEC acceptance time.
Older chunks without verified issuer metadata remain available for general
search. Indexing the stored original submission adds verified identity and
preserves chunk IDs. The source IDs identify the section, and each hit retains
the exact section-relative span.

Verified report excerpts require the issuer CIK, form, accession, reporting
period and exact text of an eligible cited chunk. Draft claims and supplied
metrics are labelled in Markdown and HTML exports.

## Full-universe and filing refresh

The full-universe price fetcher and the scheduled daily refresh retain native ECB and CBC FX observations when the corresponding Yahoo pairs are unavailable. If the direct and cross rates cover the same TWD/EUR quote date, keep the one available first. The cross-rate becomes available when both source quotes are available. The full-universe price fetcher limits each central-bank response to 50 MB and validates the merged FX store before publishing it against a specific universe revision.

Run the existing weekly job with `-IncludeSecEvidence` when SEC document collection is required. The SEC-inclusive job writes its own completion stamp. Missing issuer country, an unresolved CIK for a US issuer, or a missing acceptance time for an eligible Form 4 or earnings 8-K leaves the SEC refresh incomplete.

The historical SEC cover scan allows up to 8 MiB per submissions index or page.
Filing documents retain their 2 MiB limit. The scan applies the submissions
limit to downloads and to retained indexes and pages.

The ESEF history entry point accepts `--gleif-isin-map PATH` for a prepared GLEIF `LEI,ISIN` CSV and its `.meta.json` checksum sidecar. It records the original snapshot digest, reports missing and conflicting identities, and queries the filing registry once per resolved LEI in each run. Without a bulk map, the entry point uses its existing GLEIF API lookup. The filing package issuer and reporting period still need to match the registry evidence. [GLEIF relationship files](https://www.gleif.org/en/lei-data/lei-mapping/download-isin-to-lei-relationship-files)
