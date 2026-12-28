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

## Update — Claude Code, state at 2026-12-06 (after #77)

The handoff had not been updated since #12. This is the current picture for ChatGPT/Codex; PR descriptions have the detail.

**Owner decisions now in code**
- All sports use the 15-game window: 13/15 minimum, 14/15 preferred. BALLDONTLIE is the NBA stats source.
- #73 (merged #74):
  - `questionable` fails qualification, as `out` and `doubtful` already did.
  - The trend flags `outlier_dependent`, `thin_margin` and `recent_misses` fail qualification. Unchecked flags (`None`) also fail.
  - This applies to live reports, backtests and `covered_research`.
- #49: Pandera is an optional, hash-pinned extra (#75). The base package stays stdlib-only.

**Claude-built modules**
| Module | PR | What it does |
|---|---|---|
| `context.py`, news tables | #41 | Point-in-time injury, availability, matchup and news checks |
| `trends.py` | #43 | Trend flags |
| `calibration.py` | #46, #54, #72 | Count-only breakdowns by tier, month, flag and coverage |
| `report.py` | #57 | Pre-game candidate report |
| `backtest.run_universe` | #59 | Evaluates every line known at the cutoff |
| `comparison.py` | #61, #70 | Dependence evidence; `strict_compare` over `CoveredResearch` |
| Coverage-verified replay | #72 | `evaluate(manifest=)`, `run_universe(manifest_at=)`; `Store._tx` now nests via SAVEPOINT |
| `frame_validation.py` | #75 | Optional Pandera validation of stat frames |
| `nflverse_schedule.py` | #77 | Admission-gated NFL schedule parser; no Store writes |

**Open coordination**
- #71 part (1) now has an append-only [point-in-time archive](MANIFEST_STORE.md) from ChatGPT. Its cutoff-exact callback connects to Claude's merged #72 replay without touching replay code. Authorized provider-backed production of manifests remains open.
- The rest of B1/B2 (NFL player stats, Store import) needs two things first:
  - a verified crosswalk from nflverse team codes to canonical team IDs, with relocation history;
  - owner confirmation of the data licence. The `nfldata` repo that holds `games.csv` has no LICENSE file.
- #48 conflicts with the merged `docs/UPSTREAM_INTEGRATION_PLAN.md`; the owner decides which version wins. #66 is a draft.

**Owner questions pending**
1. ~~Make `thin_margin` relative to the line?~~ Decided in #79: max(0.5, 10% of line).
2–4. Decided in #82 (delegated to Claude): freshness stays 30 min / 2 h; same-player and same-game comparisons stay refused; the plan on main wins over #48, and #48's register is kept as [UPSTREAM_DECISION_REGISTER.md](UPSTREAM_DECISION_REGISTER.md). Also decided in #82: NFL schedule source is the nflverse-data `schedules` release (CC BY 4.0), with source-scoped team and game IDs.
5. **NFL availability for healthy players.** The `injury` and `availability` checks need a report for that player and game. Official NFL injury reports list only injured players, so an unlisted healthy player can never pass and NFL candidates almost never qualify. Decided in #94 and built in `nflverse_injuries`: a player who is `ACT` on a pre-game weekly roster and absent from that team's captured pre-game injury report counts as `available`.
6. **NFL lines and news sources** (delegated to Claude, 2026-12-07).
   - **Lines:** The Odds API free plan. The consensus line across bookmakers is imported from saved responses (`odds_api_nfl.py`, #98), and the no-cost events list maps event IDs to stored games (#103). #102 shows end to end that an NFL candidate with every source loaded fails only the news check.
   - **Open in #101:**
     - who changes the shared `credentials.Binding` to take a path pattern, needed for the live fetch;
     - an owner decision on markets per game. All 11 need up to 781 credits a month against the 500 allowed.
   - **News (#99):** open. Brave's free plan has no storage rights. ChatGPT handles GDELT; its discovery adapter (#100) stores nothing and cannot satisfy the check.

## Update — SportsOdds coverage publication (ChatGPT)

[The offline coverage publisher](MANIFEST_IMPORT.md) connects tenant/session-specific offline admission to Claude's strict replay archive without modifying NFL stats import or mobile build tooling. It timestamps new publications at admission time rather than making later evidence retrospectively available. Current tests use only synthetic coverage fixtures. A real authorized independent producer remains next.

## Update — archived mobile research (ChatGPT)

The [mobile evidence API](MOBILE_RESEARCH_API.md) can read the same approved manifest archive used by Claude's strict replay. Set the archive path with a selector-only v2 catalog; archive mode refuses inline coverage and later or older fallback. Tested with synthetic admitted artifacts through the HTTP route, not with licensed provider data. No Android build or code changes.

## Update — Claude Code, architecture map (2026-12-12)

- Adds `ARCHITECTURE.md` (module layers, invariants, Android hold, CI) and a pointer in `CLAUDE.md`. Docs only; no code or tests changed.
- Paths owned by this PR: `ARCHITECTURE.md`, the last line of `CLAUDE.md`, this section.

## Update — Claude Code, research chat gateway (2026-12-13)

- Adds `sportsodds/research_chat.py`, `tests/test_research_chat.py` and [RESEARCH_CHAT.md](RESEARCH_CHAT.md): first slice of blueprint step 4. Fixed read-only tools over the stored schedule, report index and saved reports; a model-free default responder; a `ModelProfile` gate that keeps AI providers disabled and cloud off by default.
- Stdlib only. Reads go through the existing `mobile_schedule` and `mobile_research` functions; neither file is changed. No HTTP route, Android change, network adapter or credential.
- Tested offline with fake readers, scripted model turns and a synthetic stored schedule. Not checked against licensed data or a real model.
- Paths owned by this PR: `sportsodds/research_chat.py`, `tests/test_research_chat.py`, `docs/RESEARCH_CHAT.md`, the Research chat row in `ARCHITECTURE.md`, this section.
- Next candidates: a local model adapter (Ollama or OpenAI-compatible) behind the profile gate; then an owner-only chat route on the mobile API, coordinated with whoever is changing `mobile_api.py`.

## Update — Claude Code, local model adapters (2026-12-13)

- Merged before this task: PR #202 (research chat gateway).
- Adds `sportsodds/model_adapters.py` and `tests/test_model_adapters.py`: `LocalModelAdapter` for Ollama (`/api/chat`) and OpenAI-compatible servers (llama.cpp, VictorLinux; `/v1/chat/completions`). Local AI providers only; HTTP only to loopback, HTTPS otherwise; no redirects, bounded timeout and response size, strict reply validation. No API keys, no cloud adapter.
- `research_chat.py` now records the assistant's tool-call turn and gives each call an ID, which real models need to pair results with requests. The CLI gains `--provider`, `--model`, `--endpoint`, `--timeout`.
- Tested with recorded replies and a loopback test server only. No real model was run.
- Paths owned by this PR: `sportsodds/model_adapters.py`, `tests/test_model_adapters.py`, `sportsodds/research_chat.py`, `tests/test_research_chat.py`, `docs/RESEARCH_CHAT.md`, the Research chat row in `ARCHITECTURE.md`, this section.
- Next candidates: owner-only chat route on the mobile API (coordinate with whoever is changing `mobile_api.py`); cloud adapters through the credential binding.

## Update — Claude Code, PostgreSQL schema (2026-12-13)

- Adds `sportsodds/pg_schema.py`, a column-for-column PostgreSQL translation of `store.SCHEMA` (text columns `COLLATE "C"`, identity row IDs, append-only and TRUNCATE triggers, a version guard), with [POSTGRES.md](POSTGRES.md) for the step plan.
- Tests: `tests/test_pg_schema.py` (static parity, base CI) and `pg_tests/test_pg_schema_live.py` (new `postgres-schema` CI job with a `postgres:16` service, run through `psql`). No Python driver, no new dependency; `Store` is unchanged and still SQLite-only.
- Open for the owner: which PostgreSQL driver to add (psycopg 3, LGPL-3.0, or pg8000, BSD-3-Clause) before the store backend can be ported.
- Paths owned by this PR: `sportsodds/pg_schema.py`, `tests/test_pg_schema.py`, `pg_tests/`, `docs/POSTGRES.md`, the `postgres-schema` job in `.github/workflows/ci.yml`, the Store row, CI section and open-items line in `ARCHITECTURE.md`, this section.

## Update — Claude Code, PostgreSQL store backend (2026-12-13)

- The owner chose pg8000. Adds `requirements-postgres.txt` (pg8000 1.31.8 and its four dependencies, hash-pinned) and `sportsodds/pg_store.py`: `PostgresStore`, the existing `Store` on PostgreSQL through a sqlite3-style adapter, with TLS required for non-local hosts and errors mapped to the `sqlite3` classes.
- `store.py`: `line_universe` also groups by `g.scheduled_at` (PostgreSQL rejects the ungrouped column; SQLite results are the same).
- Tests: `tests/test_pg_store_sql.py` (base CI) and `pg_tests/test_pg_store.py`, which runs 17 existing store suites on PostgreSQL plus concurrency, append-only and rollback checks. The `postgres-schema` CI job now installs the pinned extra.
- Open: step 4 (modules with their own SQLite tables, listed in [POSTGRES.md](POSTGRES.md)) and step 5 (data copy). Nothing uses PostgreSQL by default; the API and CLI still open SQLite.
- Paths owned by this PR: `sportsodds/pg_store.py`, `requirements-postgres.txt`, `tests/test_pg_store_sql.py`, `pg_tests/test_pg_store.py`, the `line_universe` GROUP BY line in `sportsodds/store.py`, the `postgres-schema` job in `.github/workflows/ci.yml`, `docs/POSTGRES.md`, the Store row, CI section and open-items line in `ARCHITECTURE.md`, this section.

## Update — Claude Code, PostgreSQL module tables (2026-12-13)

- Stacked on the store backend PR (#221). `pg_schema` version 2 adds the tables that `reference`, `artifacts` and `checkpoints` create on first use, with their immutability triggers and SQLite's messages. Reapplying it upgrades a version 1 database.
- `pg_store` treats those modules' SQLite `CREATE ... IF NOT EXISTS` statements as satisfied and refuses any other, and adds `RETURNING` for `artifact_admission_audit`.
- `news_review_import` and `stat_import`: the `grant`/`session` table aliases in one query each are now `g`/`s` (`grant` is reserved in PostgreSQL). SQLite behaviour is unchanged.
- Tests: the parity tests read the modules' DDL from their source. The PostgreSQL run grows to 29 suites (266 tests). Three SQLite-only tests are skipped by name there, with reasons. A store file path now maps to a fixed schema, so reopen tests run.
- Open: standalone SQLite stores (`manifest_store`, `jobs`, `pacing`, `mobile_schedule`, `mobile_research`) and the data copy, listed in [POSTGRES.md](POSTGRES.md).
- Paths owned by this PR: `sportsodds/pg_schema.py`, `sportsodds/pg_store.py`, the alias lines in `sportsodds/news_review_import.py` and `sportsodds/stat_import.py`, `tests/test_pg_schema.py`, `tests/test_pg_store_sql.py`, `pg_tests/`, `docs/POSTGRES.md`, the open-items line in `ARCHITECTURE.md`, this section.

## Update — Claude Code, PostgreSQL job queue and pacer (2026-12-14)

- Stacked on the module tables PR (#223). Adds `sportsodds/pg_workers.py`: `PgJobQueue` and `PgRequestPacer`, the existing queue and pacer on PostgreSQL. Nothing uses them by default.
- `pg_store`: `open_connection()` now holds the connect, schema and DDL steps shared by the store and the new classes. With a `write_lock` key, `BEGIN IMMEDIATE` also takes a transaction-scoped advisory lock, so `claim` and `reserve` keep SQLite's one-writer behaviour. Rows read by column name when `row_factory` is set.
- Tests: `tests/test_pg_workers_sql.py` (base CI: column parity with SQLite, named rows, the lock statement). The PostgreSQL run adds `test_jobs` and `test_pacing` and two stress tests (8 workers on 30 jobs, 8 callers against a limit of 25); 281 tests there now.
- Open: `manifest_store`, `mobile_schedule`, `mobile_research` and the data copy, listed in [POSTGRES.md](POSTGRES.md).
- Paths owned by this PR: `sportsodds/pg_workers.py`, `sportsodds/pg_store.py`, `tests/test_pg_workers_sql.py`, `pg_tests/test_pg_store.py`, `docs/POSTGRES.md`, the open-items line in `ARCHITECTURE.md`, this section.

## Update — Claude Code, PostgreSQL manifest archive (2026-12-14)

- Stacked on the job queue and pacer PR (#224). Adds `sportsodds/pg_manifest.py`: `PgManifestArchive`, the coverage manifest archive on PostgreSQL, with immutable revisions, its own write lock, snapshot reads and read-only mode. Nothing uses it by default.
- A store and an archive in the same database and schema publish in one transaction, as a shared SQLite file does; each archive has a random identity row that the consent connection must also see.
- `pg_store`: read-only connections (`open_connection(None, ...)`), `pinned_reads` (a plain `BEGIN` starts a read-only REPEATABLE READ snapshot), internal `START TRANSACTION`, and `coverage_manifest_revisions` in `IDENTITY_KEYS`.
- Tests: `tests/test_pg_manifest_sql.py` (base CI). The PostgreSQL run adds the manifest import, NFL and NBA/MLB pipeline and stat batch plan suites (318 tests), skips three SQLite-specific archive tests by name, and adds PostgreSQL-only checks for immutability, damage detection, the shared consent transaction, ordering under 8 writers and read-only mode.
- Open: `mobile_schedule`, `mobile_research` (another agent's files), `registered_comparison` (SQLite backup API) and the data copy, listed in [POSTGRES.md](POSTGRES.md).
- Paths owned by this PR: `sportsodds/pg_manifest.py`, `sportsodds/pg_store.py`, `tests/test_pg_manifest_sql.py`, `tests/test_pg_workers_sql.py`, `pg_tests/test_pg_store.py`, `docs/POSTGRES.md`, the open-items line in `ARCHITECTURE.md`, this section.

## Update — Claude Code, PostgreSQL data copy (2026-12-14)

- Stacked on the manifest archive PR (#225). Adds `sportsodds/pg_copy.py`: a one-way, verified copy of a SQLite research file into an empty PostgreSQL schema, with a command line (`python -m sportsodds.pg_copy`). The SQLite file is only read.
- Refuses unknown tables, changed columns and a non-empty target before writing. Rows keep their IDs; identity sequences continue after them. Every table is compared by count and digest before commit, and any difference rolls back.
- Tests: `tests/test_pg_copy_sql.py` (base CI, 474 tests there now). `pg_tests/test_pg_copy.py` copies the databases written by eleven store suites and compares every row (323 PostgreSQL tests now).
- Open: `mobile_schedule`, `mobile_research` (another agent's files) and `registered_comparison` (SQLite backup API), listed in [POSTGRES.md](POSTGRES.md).
- Paths owned by this PR: `sportsodds/pg_copy.py`, `tests/test_pg_copy_sql.py`, `pg_tests/test_pg_copy.py`, `docs/POSTGRES.md`, the open-items line in `ARCHITECTURE.md`, this section.

## Update — Claude Code, hit-rate views (2026-12-15)

- Adds `sportsodds/hit_rates.py` and `tests/test_hit_rates.py`: L5, L10, L15, season and head-to-head hit counts against the stored line, from the gap report's top fix. Descriptive counts only; the 15-game rule, `report.py` and `precision.py` are unchanged.
- Adds a read-only `stored_hit_rates` tool to the research chat, with a fixed renderer and a model-free question form. Reads use `mobile_research.ReadSnapshot`; `mobile_research.py` is not changed.
- Not done here, for the owner of `mobile_api.py`: an owner-only route such as `GET /research/hit-rates?game_id=&player_id=&metric=&direction=` returning `HitRateView.to_dict()`, and an Android screen for it.
- Tested offline with synthetic stores only. Not checked against licensed data.
- Paths owned by this PR: `sportsodds/hit_rates.py`, `tests/test_hit_rates.py`, `sportsodds/research_chat.py`, `tests/test_research_chat.py`, `docs/RESEARCH_CHAT.md`, the hit-rate section of `docs/RESEARCH_ANALYTICS.md`, the Reports and Research chat rows in `ARCHITECTURE.md`, this section.

## Update — Claude Code, free-tier decisions for #101 and #99 (2026-12-15)

- The owner delegated these choices ("You decide all of this"). #101: six markets for the free-plan pilot, listed in [ODDS_API_NFL.md](ODDS_API_NFL.md); the owner adds The Odds API key. #99: automated news stays off; GDELT stays discovery-only; the owner-reviewed import is the only news route. See [GDELT_NEWS.md](GDELT_NEWS.md).
- Docs only. No code, default, credential, schedule or live call changed.
- Paths owned by this PR: the decision paragraphs in `docs/ODDS_API_NFL.md` and `docs/GDELT_NEWS.md`, this section.

## Update — Claude Code, hash-pinned mobile API packages (2026-12-16)

- Bug-test finding: `requirements-mobile-api.txt` and `requirements-mobile-api-test.txt` used open ranges with no hashes, while the validation and PostgreSQL sets were already hash-pinned. Every CI run could pick up a new FastAPI, Starlette or pydantic release unreviewed.
- Both files now pin the full dependency closure (14 API packages, 3 test-only) with SHA-256 for CPython 3.12 on Linux x86_64, the versions CI resolved on 2026-12-16. The `mobile-api-tests` job installs with `--require-hashes`.
- Other platforms need their own `pydantic-core` wheel hash; add it next to the existing one when needed.
- Paths owned by this PR: `requirements-mobile-api.txt`, `requirements-mobile-api-test.txt`, the `mobile-api-tests` install line in `ci.yml`, the requirement-set lines in `ARCHITECTURE.md`, `README.md` and `docs/MOBILE_READINESS.md`, this section.

## Update — Claude Code, comments in PostgreSQL store SQL (2026-12-16)

- Bug-test finding: `pg_store._translate` read `?` and `:` inside `--` and `/* */` comments as SQL, so a comment with a `?` changed the placeholder count and a comment with a `:` was refused. No current store statement has such a comment; this closes the gap before one does.
- Comments are now copied through unchanged. Nested or unterminated block comments are refused, because PostgreSQL nests them and SQLite does not.
- Tests: four new cases in `tests/test_pg_store_sql.py` (base CI, 549 tests there now).
- Paths owned by this PR: `_translate` in `sportsodds/pg_store.py`, `tests/test_pg_store_sql.py`, this section.

## Update — Claude Code, mobile hit-rate route (2026-12-16)

- Adds the owner-only `GET /v1/hit-rates` route left open by the hit-rate views section above. It maps the research chat's `stored_hit_rates` tool result onto HTTP: 400 for a bad query, 404 unknown game, 409 game started, 503 unavailable; file-backed tokens are rechecked after the lookup, as on the other routes.
- `mobile_research.py`, `mobile_schedule.py`, `research_chat.py` and `hit_rates.py` are unchanged. No Android screen yet; that is for whoever owns the Android source.
- Tests: `api_tests/test_mobile_hit_rates.py` (`mobile-api-tests` CI job), synthetic stores only. Not checked against licensed data.
- Paths owned by this PR: the hit-rate route and its two constants in `sportsodds/mobile_api.py`, `api_tests/test_mobile_hit_rates.py`, the Stored hit rates section of `docs/MOBILE_RESEARCH_API.md`, one line in the hit-rate section of `docs/RESEARCH_ANALYTICS.md`, this section.

## Update — Claude Code, Odds API operator command (2026-12-18)

- Adds `sportsodds/odds_live.py`: idempotent free-tier provisioning of the #101 pilot (profile, session, credential binding, quota, pacing) and a command line with `check`, `events` and `props`. Before this, the live fetch helpers existed but nothing provisioned them, so no live call could pass the dispatch gate.
- Adds the manual `Odds API key check` workflow, which runs the zero-cost events list with the `ODDS_API_KEY` repository secret.
- No default, schedule or Android change. No live call has been made; the owner has not added a key yet.
- Tests: `tests/test_odds_live.py` (base CI), with a fake transport and synthetic stores only.
- Paths owned by this PR: `sportsodds/odds_live.py`, `tests/test_odds_live.py`, `.github/workflows/odds-live-check.yml`, the operator-command part of the Live fetch section in `docs/ODDS_API_NFL.md`, the `odds_live` mention in `ARCHITECTURE.md`, this section.

## Update — Claude Code, nflverse refresh command (2026-12-19)

- Adds `sportsodds/nflverse_refresh.py`: downloads the owner-approved nflverse schedule and weekly roster assets (decision #82), approves each snapshot by SHA-256, admits and imports them with the existing importers. Live Odds API events and players match only stored games and rosters, so this is the step before `odds_live events`.
- Real-data check on 2026-12-19 (outside the repo, nothing committed): 7,289 games, 1,584 pre-game roster rows; re-run unchanged.
- No key, no paid call, no schedule or Android change.
- Tests: `tests/test_nflverse_refresh.py` (base CI), fake downloads and synthetic rows.
- Paths owned by this PR: `sportsodds/nflverse_refresh.py`, `tests/test_nflverse_refresh.py`, the Operator refresh section of `docs/NFLVERSE_SCHEDULE.md`, the nflverse bullet under Live use in `docs/ODDS_API_NFL.md`, the `nflverse_refresh` mention in `ARCHITECTURE.md`, this section.

## Update — Claude Code, pre-kickoff timer for live odds (2026-12-21)

- Adds `odds_live window`: one timer tick that fetches player props only for stored NFL games starting within 30 minutes, once per game, and calls nothing when no game is near.
- Adds `deploy/systemd/`: user units and timers for `window` (every 10 minutes) and `nflverse_refresh` (07:00 and 11:00), plus `install.sh`, which writes a mode-600 env file without a key. The owner runs it; nothing is installed by CI.
- No live call has been made; the owner has not added a key yet.
- Tests: `WindowTests` in `tests/test_odds_live.py` (base CI), fake transport and synthetic stores.
- Paths owned by this PR: the `window` parts of `sportsodds/odds_live.py`, `tests/test_odds_live.py`, `deploy/systemd/`, the window and timer paragraphs in `docs/ODDS_API_NFL.md`, this section.

## Update — Claude Code, one-step timer install (2026-12-21)

- `deploy/systemd/install.sh` now asks for the Odds API key in a terminal without echoing it, saves it only to the mode-600 env file, keeps an existing key on Enter, and runs one nflverse refresh right after enabling the timers. Owner request: no pasting into files.
- Tests: `tests/test_systemd_install.py` (base CI) runs the script with a stub `systemctl` and a temporary home. Units also pass `systemd-analyze verify` locally.
- Paths owned by this PR: `deploy/systemd/install.sh`, `tests/test_systemd_install.py`, the install sentence in `docs/ODDS_API_NFL.md`, this section.

## Update — Claude Code, mobile stored-lines route (2026-12-22)

- Adds the owner-only `GET /v1/lines?game_id=` route and `sportsodds/mobile_lines.py`: the latest stored line per player and metric for one upcoming game, with provider time and a fresh flag for the 30-minute gate. This is how the app can show what `odds_live window` records; `/v1/hit-rates` needs a player and metric the app could not list before.
- Read-only database open, no provider calls, no Android change yet.
- Tests: `tests/test_mobile_lines.py` (base CI) and `api_tests/test_mobile_lines.py` (`mobile-api-tests`), synthetic stores only.
- Paths owned by this PR: `sportsodds/mobile_lines.py`, the lines route in `sportsodds/mobile_api.py`, `tests/test_mobile_lines.py`, `api_tests/test_mobile_lines.py`, the Stored lines section of `docs/MOBILE_RESEARCH_API.md`, this section.

## Update — Claude Code, Android stored-lines view (2026-12-22)

- Adds `ScheduleClient.lines` and a **Load stored lines** section on the stored game screen, reading `GET /v1/lines` (#267). Owner asked to keep working on everything; the Android build hold stands, so this is source only: not compiled, installed or tested on a device.
- Paths owned by this PR: the lines types, `lines()` and the 409 mapping in `ScheduleClient.kt`, the lines state, section and `StoredLines` in `MainActivity.kt`, the Stored lines paragraph in `android/README.md`, this section.

## Update — Claude Code, flexed NFL kickoffs (2026-12-22)

- Owner decision 2026-12-22 ("Accept moved kickoffs"): `store_schedule` now updates the kickoff of a stored game that had not started by the snapshot's acquisition time, when the new kickoff is also after it, and appends old time, new time, acquisition time and grant to the new append-only `nflverse_reschedules` table. Season or team changes, moves of started games, and moves into the past still refuse the whole import.
- `nflverse_refresh` reports `kickoffs moved`. PostgreSQL: `nflverse_reschedules` is a module table with an immutability trigger; schema version 3.
- Tests: new cases in `tests/test_nflverse_schedule.py` and `tests/test_nflverse_refresh.py`; parity test reads the new module DDL; live PostgreSQL test covers the new trigger.
- Paths owned by this PR: `store_schedule`, `StoreImport` and `reschedules` in `sportsodds/nflverse_schedule.py`, the refresh counters in `sportsodds/nflverse_refresh.py`, the module table, version and trigger lines in `sportsodds/pg_schema.py` and `sportsodds/pg_store.py`, the matching tests, the reschedule lines in `docs/NFLVERSE_SCHEDULE.md`, `docs/ODDS_API_NFL.md` and `docs/POSTGRES.md`, this section.

## Update — GitHub bot, opt-in local research chat tracing (2026-12-27)

- Owner-approved follow-up to the Future AGI review. Adds `sportsodds/tracing.py`: off unless `SPORTSODDS_TRACING=1`; writes question, responder-turn and tool-call spans to a local JSON Lines file only; content redacted unless `SPORTSODDS_TRACE_CONTENT=1`.
- Uses plain OpenTelemetry, not traceAI: `fi-instrumentation-otel` 1.5.2 needs `opentelemetry-api<1.46` (repo pins 1.46.1), and traceAI exports to `api.futureagi.com` and records content by default. Optional SDK pins in `requirements-tracing.txt`; without the SDK a standard-library recorder writes the same records.
- Tests: `tests/test_tracing.py` (base CI), synthetic fixtures. Checked locally with the SDK, with `opentelemetry-api` only, and with neither.
- Paths owned by this PR: `sportsodds/tracing.py`, the tracing hooks in `sportsodds/research_chat.py`, `tests/test_tracing.py`, `requirements-tracing.txt`, `docs/TRACING.md`, the tracing section of `docs/RESEARCH_CHAT.md`, `sportsodds-traces.jsonl` in `.gitignore`, this section.
