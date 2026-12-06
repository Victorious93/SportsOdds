# Engineering handoff

Snapshot at this PR's start (2026-12-05; recheck GitHub for current state).

- Main: PR #1 merged at 6db017e039d5eae2f4f85d07de5068986fe62f83; post-merge Research core CI succeeded.
- Parallel branch ccr-784a4912-61c5t1: observed changes to sportsodds/store.py, sportsodds/precision.py, sportsodds/history.py, related tests, README and product blueprint. Leave those paths to that branch until reviewed/merged. Branch attribution to Claude is inferred from the user's parallel work, not independently confirmed.
- ChatGPT branch chatgpt/quota-and-coordination: provider catalog, validation of requested operation and policy preflight, tests, shared coordination docs. Does not create a second persistent quota store or touch the parallel branch's files.
- Next after merging: wire catalog and preflight into the reviewed store's atomic quota reservation and a bounded transport; implement provider-specific parsers only after authoritative documentation review. Never interpret a preflight as authorization to dispatch or as a live API test.
- Android shell, model gateway, actual authenticated API integration, fleet connectors and APK remain unverified/not delivered by this branch. No paid accounts or subscriptions created.

Use GitHub issues/PRs as the live task ownership log. Recheck branch diffs and CI before every new task. Avoid editing this handoff simultaneously; append/update it when ownership is clear.

## Update — Claude Code, issue #4 (branch ccr-784a4912-61c5t1)

- Merged before this task: PR #2 (store, precision rules) and PR #3 (catalog, coordination docs).
- This task wires catalog preflight into `Store.reserve()` with a bounded transport: new `sportsodds/transport.py`, `sportsodds/ingest.py`, tests; `store.py` gains `budget()` and an append-only `dispatch_log`.
- Tested offline only with fake transports; no live request made, no credentials used, no provider host reachable from this environment.
- Owner decision (2026-12-05, supersedes an earlier same-day 35-game answer): MLB uses the same 15-game lookback and Precision Engine rule as NBA and NFL. MLB 20/25/30/35 windows removed from `history.py`, `precision.py`, README, AGENTS.md and blueprint.
- Still open for owner decision: same-game/same-player comparison refusal, freshness defaults (30 min line / 2 h checks).
- Next candidates: first provider parser once its docs/terms are reviewed and the owner picks a provider; PostgreSQL port; bootstrap import (archive not in repo).

## Update — Claude Code, issue #7 (branch ccr-784a4912-61c5t1)

- Merged before this task: PR #5 (transport, ingest) and PR #6 (session/provider access policy, ChatGPT).
- This task persists profiles/sessions/grants, re-keys quota by (provider, quota_subject, period) and makes `session_policy.authorize()` a mandatory gate in `ingest()`. Breaking API change inside the library: `Store.configure_provider()` is replaced by `configure_quota()`; `reserve/used/budget` take a quota subject; `ingest()` takes session, profile and operation. No persisted data existed to migrate.
- `session_policy.py` and `providers.py` were used unchanged.
- Codex is also building on this repo: claim work in an issue before editing and check open PRs/branches first.
- Next candidates: credential vault resolving `credential_ref`; first provider parser (owner to choose provider; docs/terms review needed); PostgreSQL port; worker queue with leases and idempotency.

## Update — Claude Code, issue #9 (branch ccr-784a4912-61c5t1)

- Merged before this task: PR #8 (sessions/profiles, dispatch gate, 15-game lookback for all sports).
- This task adds line snapshots, point-in-time line/result reads, `precision.history_rule()` (same rule, separated from live checks) and `sportsodds/backtest.py` with append-only evaluation records and count-only run summaries.
- Limits: context checks were not replayed (since #38 they are replayed from stored evidence when present); no historical lines exist until a provider line parser is built; no calibration or probability output.
- Next candidates: credential vault for `credential_ref`; first provider parser (owner to choose; docs/terms review needed); PostgreSQL port; worker queue.

## Update — ChatGPT, issue #12

- Adds environment-injected credential binding and mandatory resolution before ingest reservation. Existing session/profile checks and quota remain authoritative. Trusted binding pins tenant, profile, provider, operation, reference and HTTPS host/path. No caller credential overrides.
- Breaking internal change: ingest() now requires the server-managed `credentials` resolver. Offline fixtures updated. No live calls, encrypted persistent vault or API configuration UI. See [CREDENTIALS.md](CREDENTIALS.md) for limitations and next steps.
- Next: trusted provider-specific adapter registry and secure managed-secret provisioning, authenticated service API and worker leases. Coordinate with Claude before modifying shared paths.
