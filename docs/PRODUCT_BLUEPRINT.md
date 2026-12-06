# Product direction — SportsOddsAIPlus

## Original design principles

Evidence-first, not a copy of a sportsbook or competitor's research dashboard. Original brand artwork and screen compositions; no borrowed proprietary designs, source code, icons or marketing copy. Trademark clearance deferred until release, not waived. Use descriptive feature labels and licensed data/imagery.

The primary experience is a conversation with a research notebook. Instead of odds tiles, the home screen shows today's schedule, data coverage, source timestamps and material changes. Each answer opens an evidence timeline: what changed, why it matters, underlying game logs and what remains unknown. A comparison view presents assumptions, historical margins, dependencies and counterevidence. Saved research is versioned, with a visible audit trail. No wagering, deposits, affiliate checkout or automated wager placement.

## Approved feature backlog

- Quick research, deep research, strict verification, multi-model review, scenario simulation, live intelligence and historical audit modes.
- Player profiles, all available correctly mapped NBA/NFL/MLB statistical categories, opportunity/workload, role shifts, teammate impacts, opponent similarity, fatigue, coaching, lineup changes, injury and news evidence.
- Historical margin and variance, anomaly and false trend detection, DNP/void/tie handling, chronological backtests, selection bias checks, calibration, sensitivity and drift monitoring.
- User-configurable research comparison sizes 2 and 3, default 2; historical 13/15 minimum and preferred 14/15; 15-game lookback for all sports (owner decision 2026-12-05; MLB 35-game extension removed); no weakening filters or inventing evidence. Keep historical frequencies distinct from future likelihood; preserve existing verification requirements. Research mode only.
- Schedule and broadcast discovery, player explorer, matchup notebook, injury/news center, line snapshots, screenshot import with confirmation, saved research, alerts, offline cache and accuracy audit.
- AI provider profiles, optional Droidcommand-AI, VictorBots and VictorLinux, independent operation, explicit scoped pairing. Include DeepSeek as a candidate compatible endpoint; verify provider-specific documentation before implementation.
- Authorized sources only; free-first credits, shared cache, atomic quota reservations, no automatic billing or paid upgrades; coverage and freshness warnings.
- Accessibility: scalable text, screen-reader descriptions, high contrast, non-color-only states, responsive layout. Original dark cyan/magenta brand is proposed, not implemented.

## Delivery sequence

1. Current PR: Python descriptive history primitives, pure free-first authorization policy, unit tests, CI, product specification.
2. Persistent normalized sport/player/game/market/observation schemas and provider ingestion with source provenance. Import existing API bootstrap after inspecting it. Atomic quota reservation, rate limits and secure credentials.
3. Verified contextual data, workload and opponent analysis; source timestamps, identity reconciliation, missingness and freshness. Sport-specific features, benchmark tests.
4. Read-only AI research tool gateway, provider adapters, evidence notebook API and optional fleet integration with contract tests.
5. Android shell, original home/research screens, accessibility and device testing. Later web client.
6. Historical audits, notification monitoring, security and licensing review, release gate.

## Working status

The core currently accepts caller-supplied observations of one metric/player/season. Step 2/3 groundwork adds:

- `sportsodds/store.py`: SQLite store (stdlib; PostgreSQL port pending) for providers, quota usage, teams, players, games and observations. Every observation belongs to an append-only fetch record (provider, source reference, UTC retrieval time); corrections are new fetches. Reads return the latest value known at a cutoff, exclude games on/after the cutoff and carry the fetch ID. `reserve()` atomically reserves quota units and fails closed unless the provider is enabled, free access is verified and a limit is set; reserved units are never refunded.
- `sportsodds/precision.py`: deterministic qualification. Requires a complete 15-game window with at least 13 hits (tier `preferred` at 14+), a line no older than 30 minutes and injury/availability/matchup/news checks no older than 2 hours (defaults, caller-adjustable). Ties and missing values are never hits. The same 15-game rule applies to NBA, NFL and MLB (owner decision 2026-12-05). Comparisons are 2 (default) or 3 already-qualified items from distinct games and players with an attested correlation review; otherwise none is returned.
- `sportsodds/transport.py`: stdlib HTTPS GET. Exact-host allow-list, no redirects, credentials only in a header (credential-like query parameters refused), timeout up to 60 s, response size cap (rejected, not truncated), request ID header, redacted errors.
- `sportsodds/ingest.py`: one dispatch runs preflight (`providers.py`), then request validation, then atomic `Store.reserve()`, then transport, then a caller-supplied provider parser, then `Store.record_fetch()`. Preflight refusals dispatch and log nothing; every attempt past preflight is written to an append-only `dispatch_log` (redacted detail). Reserved units stay consumed on failure. Parser output is untrusted and revalidated. No real provider parser ships; each needs documentation and terms review first.
- Sessions and profiles (issue #7): `Store` persists profiles, sessions and session-to-profile grants (same tenant only; records cannot move tenants). Quota scopes and usage are keyed by (provider, canonical quota subject, period). `ingest()` takes a session ID, profile ID and operation, and runs `session_policy.authorize()` before provider preflight, reservation or transport; refusals dispatch and log nothing. Disabling a session or profile, or removing a grant, blocks the next dispatch. Paid profiles stay denied; only API-type profiles can use the HTTP transport. The caller still supplies the credential: there is no vault to resolve `credential_ref` yet.
- Backtesting (issue #9): `Store.record_lines()` keeps append-only line snapshots tied to a fetch; `latest_line()` and `latest_value()` read what was known at a time. `backtest.evaluate()` rebuilds a past candidate from data retrieved by a cutoff before the game, applies the same 15-game rule and 30-minute line limit (`precision.history_rule()`), and grades against the result recorded by `evaluated_at`: hit, miss, push (equal to line), void (recorded with no value), pending (no result yet) or no_line. Every candidate is recorded whether or not it passed, in an append-only `evaluations` table. Injury/availability/matchup/news checks are replayed from stored evidence when present (issue #38) and every record labels its coverage (`replayed`, `partial:<names>`, `not_replayed`); each record also stores its trend flags (issue #52); since owner decision #73 a `questionable`/`doubtful`/`out` report and the `outlier_dependent`, `thin_margin` and `recent_misses` flags fail the record, as they fail live qualification. `summarize_run()` reports counts only, never a probability. It cannot establish upstream sample completeness, injuries, news, availability, line freshness or correlation by itself. No live providers, ranking, forecasts, Android UI, backend HTTP service, fleet integration or APK exist in this change. Do not claim verified data or working integrations.

## Contribution gate

All changes require a feature branch and pull request. Run CI on each PR. Merge only when every required check on the latest head is successful; missing/skipped/cancelled/pending checks are not green. Do not bypass checks. Verify main after merge. Branch protection should be enabled by repository owner when supported.
