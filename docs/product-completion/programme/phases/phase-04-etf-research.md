# ETF economics, structure, exposure and context

Phase `phase-04-etf-research` covers `ISSUE-0103–ISSUE-0107, ISSUE-0172, ISSUE-0203, ISSUE-0211, ISSUE-0232`. The issue registry remains the canonical source for titles, priorities, state and acceptance criteria; this document records phase-specific implementation guidance.

## Objective

Deliver the bounded etf economics, structure, exposure and context work with local-first behaviour, explicit evidence and the safety gates defined by the canonical records.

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
| `ISSUE-0103` | `P0/P1` | `integrated` | `etf-research` | `ISSUE-0084`, `UPDATEV2-0015` | - | - | - |
| `ISSUE-0104` | `P0/P1` | `integrated` | `etf-research` | `UPDATEV2-0015`, `UPDATEV2-0018` | - | `ISSUE-0107` | - |
| `ISSUE-0105` | `P0` | `integrated` | `etf-research` | `ISSUE-0082`, `UPDATEV2-0016` | - | `ISSUE-0108`, `ISSUE-0162`, `ISSUE-0172` | - |
| `ISSUE-0106` | `P0/P1` | `integrated` | `etf-research` | `ISSUE-0128` | - | - | - |
| `ISSUE-0107` | `P1/P2` | `integrated` | `etf-research` | `ISSUE-0088`, `ISSUE-0104` | - | - | - |
| `ISSUE-0172` | `P0` | `integrated` | `etf-and-fund-research` | `ISSUE-0074`, `ISSUE-0098`, `ISSUE-0105`, `ISSUE-0108`, `ISSUE-0109`, `ISSUE-0112`, `ISSUE-0120`, `ISSUE-0123`, `ISSUE-0128`, `ISSUE-0170`, `ISSUE-0171`, `ISSUE-0173`, `ISSUE-0174`, `ISSUE-0175` | - | - | - |
| `ISSUE-0203` | `P2` | `integrated` | `etf-research` | `ISSUE-0183`, `ISSUE-0187` | - | `ISSUE-0211` | `ISSUE-0022`, `ISSUE-0092`, `ISSUE-0105` |
| `ISSUE-0211` | `P3` | `integrated` | `etf-research` | `ISSUE-0203` | - | - | `ISSUE-0203` |
| `ISSUE-0232` | `P1` | `in_progress` | `etf-research` | `ISSUE-0215` | - | `ISSUE-0229` | - |
