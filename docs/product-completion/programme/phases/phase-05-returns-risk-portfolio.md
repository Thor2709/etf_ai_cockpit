# Expected return, risk and portfolio construction

Phase `phase-05-returns-risk-portfolio` covers `ISSUE-0008, ISSUE-0028–ISSUE-0029, ISSUE-0046, ISSUE-0051–ISSUE-0052, ISSUE-0059–ISSUE-0060, ISSUE-0064–ISSUE-0065, ISSUE-0108–ISSUE-0116, ISSUE-0154, ISSUE-0156–ISSUE-0157, ISSUE-0159, ISSUE-0162, ISSUE-0164, ISSUE-0166, ISSUE-0168, ISSUE-0173–ISSUE-0174, ISSUE-0184, ISSUE-0192–ISSUE-0195, ISSUE-0198, ISSUE-0224–ISSUE-0225, ISSUE-0227, ISSUE-0230, ISSUE-0234, ISSUE-0236, ISSUE-0240, UPDATEV2-0026`. The issue registry remains the canonical source for titles, priorities, state and acceptance criteria; this document records phase-specific implementation guidance.

## Objective

Deliver the bounded expected return, risk and portfolio construction work with local-first behaviour, explicit evidence and the safety gates defined by the canonical records.

## Current delivery mechanics

Follow [`DELIVERY_WORKFLOW.md`](../../DELIVERY_WORKFLOW.md) for current E/O/H/C validation, exact-tree evidence reuse, ownership, review and automatic convergence. This phase document is implementation guidance only.

## Affected modules, schemas and UI

- Confirm the existing module boundary before implementation; keep UI orchestration separate from feature, signal, model, backtest and ChatGPT bridge logic.
- Keep persisted user data under `data/`, configuration under `configs/`, logs under `logs/` and optional model files under `models/`.
- Extend existing schemas and reusable components only where the acceptance criteria require it; document compatibility for every schema change.

## Tests and evidence

- Add deterministic tests for calculations, parsing and safety gates before claiming the phase is implemented.
- Cover empty, partial, stale, conflicting, provider-unavailable and permission-denied states where the phase handles those inputs.
- Preserve source evidence, provenance and point-in-time boundaries in outputs and audit records.

## Performance

- Measure the affected local operation with representative data before and after the change.
- Avoid network calls or model loading on the baseline launch path; optional Toto and TimesFM integrations must remain optional.

## Security and authority

- Keep the app advisory and local-first. Risk gates override forecasts, audits and UI actions.
- Automatic trading remains staged, disabled and non-default. No broker automation or external upload is part of this phase.
- Treat imported files, provider responses and model output as untrusted evidence; validate before use.

## Migration and compatibility

- Prefer additive, versioned changes with an explicit migration or compatibility path.
- Do not silently mix adjusted and raw prices for returns, signals or backtests.

## Blockers, dependencies and related links

- Resolve `blocking_dependencies` through issue evidence. A named `external:...` entry in `required_inputs` blocks implementation and activation while pending. Issue references in `required_inputs` are policy or evidence inputs. `downstream_issues` are generated reverse links and `related_issues` provide context.
- The registry's blocking graph is acyclic; dependency conversions are recorded in `docs/product-completion/reconciliation/2026-07-21-2337f69/dependency-reconciliation.csv`.

## Issue coverage

| ID | Priority | Programme state | Owner | Blocking dependencies | Required inputs | Downstream issues | Related issues |
|---|---|---|---|---|---|---|---|
| `ISSUE-0008` | `P2` | `integrated` | `analysis-and-validation` | - | - | `ISSUE-0070` | `ISSUE-0060`, `ISSUE-0070`, `ISSUE-0130`, `ISSUE-0133` |
| `ISSUE-0028` | `P0/P1` | `integrated` | `analysis-and-validation` | - | - | `ISSUE-0125` | `ISSUE-0120`, `ISSUE-0125`, `ISSUE-0128` |
| `ISSUE-0029` | `P1/P2` | `integrated` | `analysis-and-validation` | - | - | - | `ISSUE-0074`, `ISSUE-0075`, `ISSUE-0130` |
| `ISSUE-0046` | `P1/P2` | `integrated` | `analysis-and-validation` | - | - | - | `ISSUE-0108`, `ISSUE-0112`, `ISSUE-0115`, `ISSUE-0130` |
| `ISSUE-0051` | `P1/P2` | `integrated` | `analysis-and-validation` | - | - | `ISSUE-0112` | `ISSUE-0088`, `ISSUE-0112` |
| `ISSUE-0052` | `P1` | `integrated` | `analysis-and-validation` | - | - | `ISSUE-0110` | `ISSUE-0105`, `ISSUE-0110`, `ISSUE-0113`, `ISSUE-0115` |
| `ISSUE-0059` | `P1/P2` | `integrated` | `analysis-and-validation` | - | - | `ISSUE-0110`, `ISSUE-0112`, `ISSUE-0116` | `ISSUE-0105`, `ISSUE-0110`, `ISSUE-0116` |
| `ISSUE-0060` | `P1` | `integrated` | `analysis-and-validation` | - | - | `ISSUE-0070` | `ISSUE-0008`, `ISSUE-0070`, `ISSUE-0132`, `ISSUE-0133` |
| `ISSUE-0064` | `P1` | `integrated` | `analysis-and-validation` | - | - | `ISSUE-0128` | `ISSUE-0108`, `ISSUE-0128` |
| `ISSUE-0065` | `P2` | `integrated` | `analysis-and-validation` | - | - | - | `ISSUE-0049`, `ISSUE-0111`, `ISSUE-0125` |
| `ISSUE-0108` | `P0` | `integrated` | `returns-and-risk` | `ISSUE-0074`, `ISSUE-0096`, `ISSUE-0105` | - | `ISSUE-0109`, `ISSUE-0123`, `ISSUE-0157`, `ISSUE-0166`, `ISSUE-0168`, `ISSUE-0172`, `ISSUE-0174` | - |
| `ISSUE-0109` | `P0/P1` | `integrated` | `returns-and-risk` | `ISSUE-0108` | - | `ISSUE-0115`, `ISSUE-0157`, `ISSUE-0166`, `ISSUE-0168`, `ISSUE-0172`, `ISSUE-0174` | - |
| `ISSUE-0110` | `P0` | `integrated` | `returns-and-risk` | `ISSUE-0052`, `ISSUE-0059` | - | `ISSUE-0111`, `ISSUE-0113`, `ISSUE-0115`, `ISSUE-0166`, `ISSUE-0168`, `ISSUE-0174` | - |
| `ISSUE-0111` | `P0` | `integrated` | `returns-and-risk` | `ISSUE-0110` | - | `ISSUE-0113`, `ISSUE-0156`, `ISSUE-0166`, `ISSUE-0168`, `ISSUE-0174` | - |
| `ISSUE-0112` | `P0/P1` | `integrated` | `returns-and-risk` | `ISSUE-0051`, `ISSUE-0059` | - | `ISSUE-0157`, `ISSUE-0166`, `ISSUE-0172`, `ISSUE-0174` | - |
| `ISSUE-0113` | `P0` | `integrated` | `portfolio-construction` | `ISSUE-0021`, `ISSUE-0110`, `ISSUE-0111` | - | `ISSUE-0114`, `ISSUE-0164`, `ISSUE-0166` | - |
| `ISSUE-0114` | `P0/P1` | `integrated` | `portfolio-construction` | `ISSUE-0113` | - | `ISSUE-0130`, `ISSUE-0164`, `ISSUE-0167` | - |
| `ISSUE-0115` | `P0/P1` | `integrated` | `returns-and-risk` | `ISSUE-0109`, `ISSUE-0110` | - | `ISSUE-0164`, `ISSUE-0168` | - |
| `ISSUE-0116` | `P0/P1` | `integrated` | `returns-and-risk` | `ISSUE-0021`, `ISSUE-0059` | - | `ISSUE-0134`, `ISSUE-0164` | - |
| `ISSUE-0154` | `P0` | `integrated` | `returns-and-risk` | `ISSUE-0085`, `ISSUE-0088`, `ISSUE-0153` | - | `ISSUE-0156`, `ISSUE-0157`, `ISSUE-0158` | - |
| `ISSUE-0156` | `P0/P1` | `integrated` | `returns-and-risk` | `ISSUE-0091`, `ISSUE-0111`, `ISSUE-0154`, `ISSUE-0155` | - | `ISSUE-0157`, `ISSUE-0158` | - |
| `ISSUE-0157` | `P0/P1` | `integrated` | `returns-and-risk` | `ISSUE-0098`, `ISSUE-0108`, `ISSUE-0109`, `ISSUE-0112`, `ISSUE-0120`, `ISSUE-0123`, `ISSUE-0154`, `ISSUE-0155`, `ISSUE-0156` | - | `ISSUE-0158`, `ISSUE-0166` | - |
| `ISSUE-0159` | `P0` | `integrated` | `returns-and-risk` | `ISSUE-0084`, `ISSUE-0085`, `ISSUE-0127` | - | `ISSUE-0160`, `ISSUE-0161` | - |
| `ISSUE-0162` | `P1` | `integrated` | `returns-and-risk` | `ISSUE-0022`, `ISSUE-0083`, `ISSUE-0105`, `ISSUE-0127`, `ISSUE-0153` | - | `ISSUE-0158`, `ISSUE-0164` | - |
| `ISSUE-0164` | `P1` | `integrated` | `programme-governance` | `ISSUE-0113`, `ISSUE-0114`, `ISSUE-0115`, `ISSUE-0116`, `ISSUE-0127`, `ISSUE-0161`, `ISSUE-0162`, `ISSUE-0163` | - | - | - |
| `ISSUE-0166` | `P0/P1` | `integrated` | `returns-and-risk` | `ISSUE-0020`, `ISSUE-0108`, `ISSUE-0109`, `ISSUE-0110`, `ISSUE-0111`, `ISSUE-0112`, `ISSUE-0113`, `ISSUE-0128`, `ISSUE-0157`, `ISSUE-0165` | - | - | - |
| `ISSUE-0168` | `P1` | `integrated` | `returns-and-risk` | `ISSUE-0108`, `ISSUE-0109`, `ISSUE-0110`, `ISSUE-0111`, `ISSUE-0115`, `ISSUE-0127`, `ISSUE-0161` | - | - | - |
| `ISSUE-0173` | `P0` | `integrated` | `returns-and-risk` | `ISSUE-0076`, `ISSUE-0084`, `ISSUE-0088`, `ISSUE-0089`, `ISSUE-0149`, `ISSUE-0176` | - | `ISSUE-0172`, `ISSUE-0174` | - |
| `ISSUE-0174` | `P0` | `integrated` | `programme-governance` | `ISSUE-0074`, `ISSUE-0108`, `ISSUE-0109`, `ISSUE-0110`, `ISSUE-0111`, `ISSUE-0112`, `ISSUE-0123`, `ISSUE-0128`, `ISSUE-0173` | - | `ISSUE-0172` | - |
| `ISSUE-0184` | `P1` | `integrated` | `returns-and-risk` | - | - | `ISSUE-0196`, `ISSUE-0209` | `ISSUE-0108`, `ISSUE-0112`, `ISSUE-0123`, `ISSUE-0128`, `ISSUE-0130` |
| `ISSUE-0192` | `P2` | `integrated` | `portfolio-construction` | `ISSUE-0185` | - | `ISSUE-0193`, `ISSUE-0194`, `ISSUE-0196` | `ISSUE-0113` |
| `ISSUE-0193` | `P2` | `integrated` | `portfolio-construction` | `ISSUE-0192` | - | `ISSUE-0194` | `ISSUE-0111`, `ISSUE-0113` |
| `ISSUE-0194` | `P2` | `integrated` | `portfolio-construction` | `ISSUE-0192`, `ISSUE-0193` | - | - | `ISSUE-0111`, `ISSUE-0113`, `ISSUE-0114`, `ISSUE-0166` |
| `ISSUE-0195` | `P2` | `integrated` | `returns-and-risk` | `ISSUE-0185` | - | - | `ISSUE-0111`, `ISSUE-0115`, `ISSUE-0120`, `ISSUE-0121` |
| `ISSUE-0198` | `P2` | `integrated` | `returns-and-risk` | `ISSUE-0182` | - | - | `ISSUE-0088`, `ISSUE-0110`, `ISSUE-0116` |
| `ISSUE-0224` | `P1` | `in_progress` | `returns-and-risk` | `ISSUE-0215`, `ISSUE-0223` | - | `ISSUE-0221`, `ISSUE-0225`, `ISSUE-0229`, `ISSUE-0236`, `ISSUE-0238` | - |
| `ISSUE-0225` | `P1` | `in_progress` | `portfolio-construction` | `ISSUE-0215`, `ISSUE-0223`, `ISSUE-0224` | - | `ISSUE-0229` | - |
| `ISSUE-0227` | `P1` | `in_progress` | `returns-and-risk` | `ISSUE-0215` | - | `ISSUE-0229` | - |
| `ISSUE-0230` | `P1` | `in_progress` | `returns-and-risk` | `ISSUE-0215` | - | `ISSUE-0229` | - |
| `ISSUE-0234` | `P1` | `in_progress` | `returns-and-risk` | `ISSUE-0215`, `ISSUE-0221` | - | `ISSUE-0229` | - |
| `ISSUE-0236` | `P0` | `in_progress` | `returns-and-risk` | `ISSUE-0215`, `ISSUE-0224` | - | `ISSUE-0229` | - |
| `ISSUE-0240` | `P1` | `in_progress` | `returns-and-risk` | `ISSUE-0215` | - | `ISSUE-0229` | - |
| `UPDATEV2-0026` | `P1` | `integrated` | `analysis-and-validation` | - | - | - | `ISSUE-0084`, `ISSUE-0125`, `ISSUE-0128` |
