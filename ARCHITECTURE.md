# Architecture — SportsOddsAIPlus

Map of the code **as it is** on `main` (`73d7850`, read 2026-12-12). Product direction and the
delivery sequence (the phase plan) are in [`docs/PRODUCT_BLUEPRINT.md`](docs/PRODUCT_BLUEPRINT.md);
current ownership and open coordination are in [`docs/HANDOFF.md`](docs/HANDOFF.md); rules for every
agent are in [`AGENTS.md`](AGENTS.md). Topic documents in `docs/` hold the detail for each module.
Part of the [Victorious Framework](https://victorious-framework.pages.dev).

## 1. Shape

```
sportsodds/          Python research core (stdlib base; optional extras below)
api_tests/           tests for the optional FastAPI read surface
tests/               core unit tests (stdlib unittest)
validation_tests/    optional Pandera frame validation tests (hash-pinned extra)
android/             Android source preview — on hold, not compiled, not in CI
docs/                one document per subsystem or provider
```

Three requirement sets, all exact pins installed with `--require-hashes`: `requirements-mobile-api.txt` (FastAPI surface),
`requirements-mobile-api-test.txt`, `requirements-validation.txt` (Pandera).
The core package itself has no third-party dependency.

## 2. Layers of the core

Data flows top to bottom. Each layer only reads from the store; writes go through admission or ingest.

| Layer | Modules | Role |
|---|---|---|
| Policy and access | `policy`, `providers`, `session_policy`, `credentials`, `pacing` | Free-first authorization, provider catalog and preflight, scoped sessions and grants, server-side secret resolution, rolling request pacing. |
| Fetch | `transport`, `ingest`, `operations`, `jobs` | Bounded fail-closed HTTPS GET; one dispatch = preflight → authorize → atomic quota reserve → transport → parser → `record_fetch`; trusted server-side operation dispatch; durable local worker queue. |
| Offline admission | `artifacts`, `manifest_import`, `manifest_store`, `checkpoints`, `news_review_import` | Admit trusted offline artifacts separately from HTTP quota; append-only, cutoff-exact coverage snapshots; import cursors. |
| Provider parsers and importers | `balldontlie`, `reference`, `stat_import`, `stat_batch_plan`, `chadwick`, `chadwick_import`, `nflverse_schedule`, `nflverse_rosters`, `nflverse_injuries`, `nflverse_stats`, `odds_api_nfl`, `odds_live`, `nflverse_refresh`, `gdelt_news` | Source-specific request builders and admission-gated imports. `odds_live` is the operator command that provisions and runs the free-tier Odds API pilot. `nflverse_refresh` downloads and imports the nflverse schedule and weekly rosters it matches against. GDELT is discovery only (stores nothing). |
| Store | `store`, `pg_schema`, `pg_store` | SQLite with source provenance: providers, quota, teams, players, games, observations, line snapshots, sessions/profiles, append-only fetch and dispatch logs. `pg_schema` is the PostgreSQL translation of the same schema, and `pg_store.PostgresStore` runs the core store on it through the optional pg8000 extra ([`docs/POSTGRES.md`](docs/POSTGRES.md)). |
| Evidence and context | `availability`, `context`, `eligibility`, `frame_validation` | Point-in-time injury, availability, matchup and news checks; eligible-game windows; optional dataframe validation. |
| Research rules | `history`, `precision`, `trends`, `research`, `covered_research` | 15-game window, 13/15 minimum and 14/15 preferred; line ≤ 30 min and context ≤ 2 h old by default; trend flags; strict qualification against a coverage manifest. Descriptive only, never a forecast. |
| Evaluation | `backtest`, `calibration`, `alerts` | Chronological backtests with immutable records; count-only calibration and drift; material-change detection (no delivery). |
| Reports and comparisons | `report`, `hit_rates`, `comparison`, `comparison_preview`, `comparison_result`, `registered_comparison`, `stored_research_preflight` | Point-in-time candidate reports; descriptive L5/L10/L15, season and head-to-head hit rates ([`docs/RESEARCH_ANALYTICS.md`](docs/RESEARCH_ANALYTICS.md)); 2- and 3-item comparisons with dependence evidence; same-game and same-player comparisons refused. |
| Read surface | `mobile_api`, `mobile_research`, `mobile_schedule` | Single-owner FastAPI entry point exposing stored evidence read-only to the mobile client. |
| Research chat | `research_chat`, `model_adapters` | Evidence-only chat: fixed read-only tools over the read surface and stored hit rates, a model-free default responder, a fail-closed AI profile gate, and local Ollama / OpenAI-compatible adapters. See [`docs/RESEARCH_CHAT.md`](docs/RESEARCH_CHAT.md). |

## 3. Invariants that shape the code

- External providers are disabled until configured and authorized; unknown cost or coverage fails closed.
- Quota is reserved atomically before any request; preflight refusals dispatch and log nothing.
- Credentials never live in source, logs or the Android binary; the transport refuses credential-like
  query parameters and redirects, and caps response size.
- Observations are append-only and tied to a fetch; corrections are new fetches. Reads are point-in-time.
- Historical frequency is kept separate from future probability; the app is research, not wagering.

## 4. Android client

`android/` (`com.victorious.sportsodds`, minSdk 26, targetSdk 35) is a source preview with two
Kotlin files: `MainActivity.kt` and `ScheduleClient.kt`. It talks to the owner-only FastAPI surface
over HTTPS with a session-held token. It has no Gradle wrapper and is not built in CI; the owner's
hold and `docs/MOBILE_READINESS.md` gate any build.

## 5. CI

`.github/workflows/ci.yml` ("Research core CI"): `compileall`, core `unittest`, the FastAPI tests
with their requirements, the Pandera validation tests with hash-pinned requirements, and the
PostgreSQL schema checks and the core store suites on `PostgresStore`, against a `postgres:16`
service with the hash-pinned pg8000 extra. No Android job.

## 6. Open items that touch the architecture (from `docs/HANDOFF.md` and open issues)

- #101 live NFL player-prop fetch needs a shared `credentials.Binding` path-pattern change.
- #99 no free NFL news source with storage rights is verified yet.
- #49 Phase A2: trusted offline artifact admission and Pandera validation.
- PostgreSQL port of the store: schema, pg8000 driver, store backend, the module tables, the job queue and pacer (`pg_workers`) and the manifest archive (`pg_manifest`) and the one-way SQLite data copy (`pg_copy`) done; `mobile_schedule` and `registered_comparison` are open (see `docs/POSTGRES.md`); authorized production of coverage manifests.

---
_Victorious Framework · SportsOddsAIPlus_
