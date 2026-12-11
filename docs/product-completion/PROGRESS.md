# Completion programme progress

This file is generated from `issues/issue_registry.json`; it contains no wall-clock state.

## Status summary

| Programme status | Records |
|---|---:|
| `closed` | 17 |
| `deferred` | 2 |
| `in_progress` | 30 |
| `integrated` | 213 |
| `planned` | 1 |
| `research_only` | 2 |

## Ready issues

`ISSUE-0011`, `ISSUE-0012`, `ISSUE-0013`, `ISSUE-0070`, `ISSUE-0082`, `ISSUE-0084`, `ISSUE-0086`, `ISSUE-0089`, `ISSUE-0098`, `ISSUE-0127`, `ISSUE-0145`, `ISSUE-0152`, `ISSUE-0153`, `ISSUE-0154`, `ISSUE-0172`, `ISSUE-0175`, `ISSUE-0177`, `ISSUE-0178`, `ISSUE-0182`, `ISSUE-0185`, `UPDATEV2-0011`, `UPDATEV2-0012`, `UPDATEV2-0021`, `UPDATEV2-0027`, `UPDATEV2-0029`, `ISSUE-0014`, `ISSUE-0018`, `ISSUE-0019`, `ISSUE-0028`, `ISSUE-0030`, `ISSUE-0067`, `ISSUE-0068`, `ISSUE-0083`, `ISSUE-0085`, `ISSUE-0090`, `ISSUE-0099`, `ISSUE-0103`, `ISSUE-0104`, `ISSUE-0106`, `ISSUE-0112`, `ISSUE-0137`, `ISSUE-0138`, `ISSUE-0139`, `ISSUE-0148`, `ISSUE-0155`, `ISSUE-0156`, `ISSUE-0015`, `ISSUE-0016`, `ISSUE-0017`, `ISSUE-0020`, `ISSUE-0021`, `ISSUE-0022`, `ISSUE-0023`, `ISSUE-0025`, `ISSUE-0027`, `ISSUE-0031`, `ISSUE-0034`, `ISSUE-0040`, `ISSUE-0045`, `ISSUE-0047`, `ISSUE-0048`, `ISSUE-0049`, `ISSUE-0050`, `ISSUE-0052`, `ISSUE-0057`, `ISSUE-0060`, `ISSUE-0063`, `ISSUE-0064`, `ISSUE-0100`, `ISSUE-0101`, `ISSUE-0102`, `ISSUE-0140`, `ISSUE-0179`, `ISSUE-0180`, `ISSUE-0181`, `ISSUE-0183`, `ISSUE-0184`, `ISSUE-0215`, `UPDATEV2-0014`, `UPDATEV2-0018`, `UPDATEV2-0020`, `UPDATEV2-0023`, `UPDATEV2-0026`, `ISSUE-0024`, `ISSUE-0026`, `ISSUE-0029`, `ISSUE-0036`, `ISSUE-0037`, `ISSUE-0039`, `ISSUE-0041`, `ISSUE-0042`, `ISSUE-0044`, `ISSUE-0046`, `ISSUE-0051`, `ISSUE-0053`, `ISSUE-0054`, `ISSUE-0059`, `ISSUE-0007`, `ISSUE-0008`, `ISSUE-0010`, `ISSUE-0032`, `ISSUE-0033`, `ISSUE-0038`, `ISSUE-0043`, `ISSUE-0055`, `ISSUE-0056`, `ISSUE-0058`, `ISSUE-0065`, `ISSUE-0066`, `ISSUE-0214`, `UPDATEV2-0024`, `UPDATEV2-0025`, `UPDATEV2-0030`, `ISSUE-0061`, `ISSUE-0062`, `ISSUE-0205`

## Readiness reason summary

- `BLOCKED_EXTERNAL_INPUT`: 8
- `BLOCKED_UNRESOLVED_DEPENDENCY`: 131
- `CLOSED_LEDGER_NOT_IMPLEMENTATION_CANDIDATE`: 17
- `READY_BLOCKING_EDGES_RESOLVED`: 32
- `READY_NO_BLOCKING_DEPENDENCIES`: 84

Activation readiness is projected separately from implementation readiness. It never grants execution authority; `execution_allowed=false` remains mandatory.

## Phase coverage

| Phase | Records |
|---|---:|
| `phase-01-governance-scope` | 59 |
| `phase-02-data-policy-identity` | 47 |
| `phase-03-stock-research` | 24 |
| `phase-04-etf-research` | 9 |
| `phase-05-returns-risk-portfolio` | 43 |
| `phase-06-model-research` | 16 |
| `phase-07-backtest-paper-execution` | 22 |
| `phase-08-frontend-api` | 23 |
| `phase-09-quality-release-security` | 15 |
| `phase-10-audit-documentation-governance` | 6 |
| `phase-11-certification` | 1 |

## Safety boundaries

- `execution_allowed=false` remains the controlling product boundary.
- Optional providers and model integrations remain non-blocking.
- GitHub synchronisation remains dry-run by default and requires a reviewed plan checksum.
