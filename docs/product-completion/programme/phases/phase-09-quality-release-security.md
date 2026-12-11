# Quality, release, security and resilience

Phase `phase-09-quality-release-security` covers `ISSUE-0141–ISSUE-0146, ISSUE-0169, ISSUE-0176–ISSUE-0178, ISSUE-0180, ISSUE-0215, ISSUE-0228, ISSUE-0241–ISSUE-0242`. The issue registry remains the canonical source for titles, priorities, state and acceptance criteria; this document records phase-specific implementation guidance.

## Objective

Deliver the bounded quality, release, security and resilience work with local-first behaviour, explicit evidence and the safety gates defined by the canonical records.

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
| `ISSUE-0141` | `P0` | `integrated` | `quality-and-release` | `ISSUE-0075`, `ISSUE-0145` | - | `ISSUE-0143`, `ISSUE-0177`, `ISSUE-0178` | - |
| `ISSUE-0142` | `P0/P1` | `integrated` | `quality-and-release` | `ISSUE-0074`, `ISSUE-0127`, `ISSUE-0132` | - | `ISSUE-0169` | - |
| `ISSUE-0143` | `P0/P1` | `integrated` | `quality-and-release` | `ISSUE-0141` | - | `ISSUE-0177`, `ISSUE-0178` | - |
| `ISSUE-0144` | `P0` | `integrated` | `security-and-release` | `ISSUE-0076`, `ISSUE-0145` | - | `ISSUE-0146`, `ISSUE-0176` | - |
| `ISSUE-0145` | `P0` | `integrated` | `programme-governance` | - | - | `ISSUE-0079`, `ISSUE-0141`, `ISSUE-0144`, `ISSUE-0176` | `ISSUE-0079`, `ISSUE-0141` |
| `ISSUE-0146` | `P0/P1` | `integrated` | `security-and-release` | `ISSUE-0044`, `ISSUE-0144` | - | `ISSUE-0176` | - |
| `ISSUE-0169` | `P0` | `integrated` | `quality-and-release` | `ISSUE-0074`, `ISSUE-0136`, `ISSUE-0142`, `ISSUE-0161`, `ISSUE-0165`, `ISSUE-0167` | - | - | - |
| `ISSUE-0176` | `P0` | `integrated` | `security-and-release` | `ISSUE-0037`, `ISSUE-0076`, `ISSUE-0080`, `ISSUE-0144`, `ISSUE-0145`, `ISSUE-0146`, `ISSUE-0149` | - | `ISSUE-0171`, `ISSUE-0173` | - |
| `ISSUE-0177` | `P0` | `integrated` | `quality-release` | - | `ISSUE-0141`, `ISSUE-0143` | `ISSUE-0178`, `ISSUE-0180` | `ISSUE-0039` |
| `ISSUE-0178` | `P0` | `integrated` | `quality-release` | `ISSUE-0177` | `ISSUE-0141`, `ISSUE-0143` | `ISSUE-0179` | `ISSUE-0013`, `UPDATEV2-0029` |
| `ISSUE-0180` | `P1` | `integrated` | `quality-release` | `ISSUE-0177` | `ISSUE-0038`, `ISSUE-0072` | - | `ISSUE-0141`, `ISSUE-0143` |
| `ISSUE-0215` | `P1` | `in_progress` | `quality-release` | - | - | `ISSUE-0216`, `ISSUE-0217`, `ISSUE-0218`, `ISSUE-0219`, `ISSUE-0220`, `ISSUE-0221`, `ISSUE-0222`, `ISSUE-0223`, `ISSUE-0224`, `ISSUE-0225`, `ISSUE-0226`, `ISSUE-0227`, `ISSUE-0228`, `ISSUE-0229`, `ISSUE-0230`, `ISSUE-0231`, `ISSUE-0232`, `ISSUE-0233`, `ISSUE-0234`, `ISSUE-0235`, `ISSUE-0236`, `ISSUE-0237`, `ISSUE-0238`, `ISSUE-0239`, `ISSUE-0240`, `ISSUE-0241`, `ISSUE-0242`, `ISSUE-0243`, `ISSUE-0244` | - |
| `ISSUE-0228` | `P1` | `in_progress` | `quality-release` | `ISSUE-0215` | - | `ISSUE-0229` | - |
| `ISSUE-0241` | `P1` | `in_progress` | `security-and-release` | `ISSUE-0215` | - | `ISSUE-0229` | - |
| `ISSUE-0242` | `P1` | `in_progress` | `security-and-release` | `ISSUE-0215` | - | `ISSUE-0229` | - |
