# Training, validation and model governance

Phase `phase-06-model-research` covers `ISSUE-0117–ISSUE-0124, ISSUE-0182, ISSUE-0190, ISSUE-0209, ISSUE-0221, ISSUE-0223, ISSUE-0226, ISSUE-0239, ISSUE-0244`. The issue registry remains the canonical source for titles, priorities, state and acceptance criteria; this document records phase-specific implementation guidance.

## Objective

Deliver the bounded training, validation and model governance work with local-first behaviour, explicit evidence and the safety gates defined by the canonical records.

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
| `ISSUE-0117` | `P0` | `integrated` | `model-governance` | `ISSUE-0027`, `ISSUE-0075` | - | `ISSUE-0118`, `ISSUE-0119`, `ISSUE-0121`, `ISSUE-0124` | - |
| `ISSUE-0118` | `P1` | `integrated` | `model-governance` | `ISSUE-0117` | - | - | - |
| `ISSUE-0119` | `P0` | `integrated` | `model-governance` | `ISSUE-0073`, `ISSUE-0117` | - | `ISSUE-0120` | - |
| `ISSUE-0120` | `P0` | `integrated` | `model-governance` | `ISSUE-0119` | - | `ISSUE-0121`, `ISSUE-0122`, `ISSUE-0123`, `ISSUE-0150`, `ISSUE-0157`, `ISSUE-0172` | - |
| `ISSUE-0121` | `P0/P1` | `integrated` | `model-governance` | `ISSUE-0117`, `ISSUE-0120` | - | `ISSUE-0175` | - |
| `ISSUE-0122` | `P1` | `integrated` | `model-governance` | `ISSUE-0120` | - | - | - |
| `ISSUE-0123` | `P0/P1` | `integrated` | `model-governance` | `ISSUE-0108`, `ISSUE-0120` | - | `ISSUE-0124`, `ISSUE-0157`, `ISSUE-0172`, `ISSUE-0174` | - |
| `ISSUE-0124` | `P0/P1` | `integrated` | `model-governance` | `ISSUE-0117`, `ISSUE-0123` | - | - | - |
| `ISSUE-0182` | `P0` | `integrated` | `model-governance` | - | - | `ISSUE-0186`, `ISSUE-0188`, `ISSUE-0190`, `ISSUE-0198` | `ISSUE-0119`, `ISSUE-0120`, `ISSUE-0126` |
| `ISSUE-0190` | `P1` | `integrated` | `model-governance` | `ISSUE-0182`, `ISSUE-0185` | - | `ISSUE-0197` | `ISSUE-0117`, `ISSUE-0119`, `ISSUE-0120`, `ISSUE-0121`, `ISSUE-0122` |
| `ISSUE-0209` | `P3` | `integrated` | `model-governance` | `ISSUE-0184`, `ISSUE-0185` | `external:approved-chronos-2-weights`, `external:chronos-forecasting-extra-approval` | - | `ISSUE-0108`, `ISSUE-0121`, `ISSUE-0123`, `ISSUE-0124` |
| `ISSUE-0221` | `P1` | `in_progress` | `model-governance` | `ISSUE-0215`, `ISSUE-0216`, `ISSUE-0223`, `ISSUE-0224` | - | `ISSUE-0222`, `ISSUE-0229`, `ISSUE-0234`, `ISSUE-0244` | - |
| `ISSUE-0223` | `P0` | `in_progress` | `model-governance` | `ISSUE-0215` | - | `ISSUE-0221`, `ISSUE-0224`, `ISSUE-0225`, `ISSUE-0229`, `ISSUE-0243`, `ISSUE-0244` | - |
| `ISSUE-0226` | `P1` | `in_progress` | `model-governance` | `ISSUE-0215` | - | `ISSUE-0229` | - |
| `ISSUE-0239` | `P2` | `in_progress` | `model-governance` | `ISSUE-0215` | - | `ISSUE-0229` | - |
| `ISSUE-0244` | `P1` | `in_progress` | `model-governance` | `ISSUE-0215`, `ISSUE-0221`, `ISSUE-0223` | - | `ISSUE-0229` | - |
