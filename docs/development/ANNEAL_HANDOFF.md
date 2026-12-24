# Google Anneal audit handoff

The audit evaluated Google Anneal on ETF AI Cockpit at commit
`9ae42602f1c2c48c85a9f0dbcb384472236add94`, confirmed as the GitHub
`main` tip on December 24, 2026. The latest application changes at
that point are listed below.

- [#1294](https://github.com/Thor2709/etf_ai_cockpit/pull/1294) writes
  score-history run times in a consistent UTC format and accepts existing
  ISO 8601 forms on read.
- [#1293](https://github.com/Thor2709/etf_ai_cockpit/pull/1293) treats SEC
  companyfacts HTTP 404 responses as missing data without retrying them.
- [#1292](https://github.com/Thor2709/etf_ai_cockpit/pull/1292) reads
  per-class share counts for named multi-class and Up-C issuers from XBRL
  filings.

## What the audit established

| Check | Outcome |
| --- | --- |
| Published toolchain | Built `cargo-anneal 0.2.0-alpha.19` from the published Cargo package with locked dependencies and verified the SHA-256 of the matching Linux toolchain archive. |
| Positive and negative proof controls | Anneal verified the isolated inclusive comparison `x <= cut` for every valid signed 64-bit pair with Linux Bubblewrap containment and zero taint flags. Changing the comparison to `x < cut` caused the same proof to fail. |
| Stronger cutoff claim | The combined effective-date and knowledge-time unit passed capture. The proof reached Lean's computation limit at both 200,000 and 1,000,000 heartbeats. |
| Coverage | 14 of 36 distinct release probes passed capture in each tested mode. Anneal refused all 13 unmodified helper and method bodies tried in isolation. Zero production functions received a proof. |
| Ordinary tests | 44 tests passed. The installed extension matched independent reference calculations on 593,775 selector cases and 1,265 cost cases. The audit did not independently establish source-to-wheel provenance. |

The published CLI and the earlier development build used different
toolchain archives. The December 22 development capture driver was
also checked separately. Its experimental Tree Borrows mode captured
a plain integer-slice loop, but the selector's `partition_point`
closure still stopped capture. Drawdown and filing parsing also reached
unsupported operations. See the [published alpha](https://github.com/google/anneal/releases/tag/anneal-v0.2.0-alpha.19),
[matching Linux archive](https://github.com/google/anneal/releases/tag/anneal-toolchain-30f745ebcf00-1f7a3997b2e7f11c),
and [upstream iterator change](https://github.com/google/anneal/pull/1114).

## Where to resume

1. Prove a dependency-free upper-bound search over sorted signed
   timestamps. The result must be between zero and the slice length.
   Every entry before it must be at or before the cutoff, and every later
   entry must be after it. Include termination, empty inputs, equal
   timestamps, and cutoffs outside the range.
2. Extend that proof to unique latest-cost selection in
   [pit.rs](../../rust/etf_kernels/src/pit.rs). An absent eligible row
   and an ambiguous duplicate at the latest eligible timestamp must
   remain explicit. For two-axis evidence selection, preserve the exact
   first and last indices of the maximal eligible key. Knowledge times
   can decrease across effective dates.
3. Consider group offsets and version bounds after the cutoff proof.
   Preserve empty groups and validate conversion from signed offsets.
4. Before integrating any verified kernel, review the assumptions at the
   Python boundary and compare results and performance through the
   installed extension. Keep one implementation of each financial rule.
   Reconsider a release-gate role after a contained proof covers the
   implementation that the app actually calls.

## Reproducing the setup

On a Linux x86-64 glibc host with Bubblewrap or the supported Landlock
and seccomp containment, use the CLI and archive from the same release.
Use a task-local cache and verify the proof with containment enabled.

```bash
export XDG_CACHE_HOME="$PWD/anneal-cache"
cargo install --locked cargo-anneal --version '=0.2.0-alpha.19'
cargo anneal setup
cargo anneal init --standalone --proof-dir starter
cargo anneal verify --request starter/request.json --format json > starter-result.json
```

The starter validates the installation. For the financial kernel, review
the Rust inputs, the specification and proof, and the resulting receipt's
scope, assumptions, and sandbox. A successful capture or a finite
reference test supplies a different kind of evidence from a completed
proof. The [upstream verification guide](https://github.com/google/anneal/blob/67c96c46aa870c93d8bb0d4df4c82c163db879af/docs/alpha.md)
describes those stages and the limits of the alpha.
