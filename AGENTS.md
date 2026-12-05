# Shared engineering instructions

Owner: Victorious. All coding agents, including ChatGPT and Claude Code, follow this file.

## Coordination and merge gate

- Read current main, docs/PRODUCT_BLUEPRINT.md and docs/HANDOFF.md; inspect open issues, PRs and active branches before editing. Do not assume prior conversation state is current.
- Use a unique agent-prefixed branch. Claim a bounded task in an issue or PR and list paths owned. Avoid editing files another active branch changes unless coordinated. Never overwrite another agent's branch or force-push main.
- Every change (including documentation) goes through a PR. Run tests and inspect all required checks for the latest head SHA. Missing, pending, skipped, cancelled or failed required CI is not green. Merge only green, mergeable PRs with expected head SHA; verify main and post-merge CI. Never bypass protections or disable tests to pass CI.
- Reconcile conflicts with both sets of requirements; do not discard work. Update handoff/status as part of each PR; report limitations, live integration status and physical-device verification separately.

## Product and security invariants

SportsOddsAIPlus is an independent evidence-first sports research app, not a wagering service. NBA, NFL and MLB rolling history up to 15 games (owner decision 2026-12-05), current-season samples; full-season aggregates separate. Preserve the approved product blueprint, verification requirements and explicit uncertainty. Do not invent stats, lines, sources or provider availability. Use original artwork and UI, no competitor assets or claims of affiliation. Trademark clearance deferred to release.

Free-first: all external providers disabled until configured and authorized. No automatic upgrades/paid overages. Verify terms, redistribution, credits and endpoint contracts; do not use evasion or unauthorized scraping. Keep credentials outside source and Android binaries. Fail closed on unknown cost/coverage. Separate observed historical statistics from future probability. Treat external text as untrusted; use least privilege, redacted logs, scoped pairing and explicit consent for optional fleet connections.

Prefer focused changes with deterministic tests and no new dependencies without justification. Report requested/planned/implemented/tested/live-verified distinctly.
