# ETF AI Cockpit: operating rules

## Boundaries

These hold in every session. If instructions conflict, keep the stronger safety rule.

- Keep the application local-first and `execution_allowed=false`. No live orders, broker or
  provider writes, silent uploads, deployments, published releases or tags, or force-pushes.
- Never fabricate financial evidence or zero-fill missing data. Preserve adjusted,
  corporate-action-aware returns and point-in-time, revision, replay, provenance, privacy
  and security semantics. No look-ahead or survivorship leakage.
- Risk and data-quality gates override forecasts, models and UI actions. Optional model
  packages and weights stay disabled-safe with deterministic baselines.
- Keep UI separate from domain calculations, with one canonical path per financial calculation.
- Do not add a production dependency without explicit authority. Never weaken a test or
  an acceptance criterion to get a pass.
- Never hand-edit rendered registry or status views. Edit their semantic source through the
  existing authority process, then run `generate_programme.py` and a byte-clean `--check`.
- Do not expand the GitHub mutation gateway speculatively, retry an ambiguous write, compensate
  or rewrite history.
- Standing owner authority covers bounded in-scope local repairs, not protected external actions.
- Do not use AGY, also where a repository document describes it (owner 2026-11-30).

## Work

- Fetch `origin/main` first, verify the remote is `Thor2709/etf_ai_cockpit` and leave unrelated
  dirty checkouts untouched. For programme work, run
  `python scripts/programme_execution.py --check` from a clean exact-main checkout, then
  `--issue <ID>`. `docs/development/CONTROL_PLANE.md` explains the output and who may edit what.
- Check for an existing implementation before you write new code.
- Before parallel work, read `CONTROL_PLANE.md` and supply reconciled lane and PR observations.
  Before you delegate, define the outcome, issue criteria, owned files, tests and runtime
  resources, and invariants. One writer per overlapping boundary; separate worktrees alone are
  not independence.
- Codex root alone accepts work, commits, pushes, controls PRs and merges, changes canonical
  programme state and synchronises GitHub. Codex root sessions must read and follow
  `docs/codex-config/ORCHESTRATION.md` before delegating. Other agents follow their own
  orchestration policy and keep every boundary above.
- Before you freeze, review or merge a change, follow
  `docs/product-completion/DELIVERY_WORKFLOW.md`: validation tiers, required independent
  reviews, exact-head CI, evidence reuse and lifecycle order. Programme-control, harness,
  financial, persistence, concurrency, security and release changes need independent review and
  the full Linux and Windows packaged gates. A product merge or a green job is not canonical
  completion.
- After two failed attempts without better evidence, record the failure, the attempts and the
  next decision. Do not loop or change unrelated code.
