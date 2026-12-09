# Android source and release readiness

The app remains **research only**. No Android compilation, APK, or automated Android build is enabled by this work.

## Stored schedule slice

`sportsodds.mobile_schedule.read_schedule` provides the mobile backend a bounded projection from the existing SQLite games and teams. The caller selects an IANA timezone and optional NBA/NFL/MLB filter; DST days use actual local-calendar boundaries. The snapshot must already exist, is opened read-only, and is not a live or verified-fresh feed. An unavailable snapshot is distinct from an empty slate. Filtering does not dispatch providers or spend credits.

## Optional authenticated FastAPI preview

The Python-only preview exposes `GET /v1/games` and [registered research index and detail routes](MOBILE_RESEARCH_API.md). It exposes no write or provider routes. It requires a single owner-configured, randomly generated bearer token and does not implement multi-user authorization. Supply the server's SQLite path and a URL-safe token through `SPORTSODDS_MOBILE_DB` and `SPORTSODDS_MOBILE_TOKEN`; generate tokens with `secrets.token_urlsafe(32)`. Runtime dependencies are kept separate in `requirements-mobile-api.txt`, so the Python research core stays dependency-free. Keep the service on loopback unless fronted by a trusted TLS terminator with restricted access. Do not reuse provider tokens or embed the token in an APK.

Use `uvicorn sportsodds.mobile_api:create_configured_app --factory --host 127.0.0.1 --port 8787`. The optional query parameters are `zone` (default UTC), `day` (defaults to today in the selected zone), `sport`, and `limit`. Responses identify stored coverage and unverified freshness, and use `Cache-Control: no-store`. An unavailable snapshot returns 503, while an empty slate is a successful response with no games. For optional local API contract tests, install `requirements-mobile-api-test.txt` and run `python -m unittest discover -s api_tests`. No live providers are called.

## Bootstrap audit

The saved API bootstrap ZIP is a standalone Python CLI for provider connectivity probes. It has no mobile client or FastAPI routes. Its local probe ledger and provider registry are not imported: this repo already owns persistent ingestion, credential binding, and quota policy. Reconcile any future probe or provider addition with those controls rather than creating a second ledger. No archived code or provider probes were executed.

## Remaining gates

1. Move beyond the current single-owner schedule and stored-report preview before exposing private data to multiple users. Add per-user authorization and retain separation from provider credentials. Python API contract tests already run in CI independently of any future Android build.
2. Connect authorized schedule ingestion and independently verified eligible-game manifests. Keep provider calls free-first, disabled until approved, and preserve the 15-game/13-hit checks, freshness rules and source provenance. Treat missing evidence as unavailable; never fabricate historical stats or classify stored snapshots as live.
3. The source-only [Kotlin/Jetpack Compose module](../android/README.md) has a schedule slate, league filters, stored freshness warnings, and an explicitly synthetic offline demo. The source can also browse owner-registered snapshots. Its separate detail panel presents the stored comparison, league/role and evidence at the declared cutoff, or explains unavailability. Notebook writing/sync and the conversational assistant are not implemented. Complete their authorized backend and source, accessibility checks, and credential lifecycle before general availability.
4. Complete the owner-approved source checklist and review; only then enable Android tooling at the owner's direction. Build a single APK, verify its signing and checksum, test emulator and physical-device install/startup, and check app behavior against both authorized and missing-data environments. Record exact source and test evidence. Do not call these checks complete before they run.
