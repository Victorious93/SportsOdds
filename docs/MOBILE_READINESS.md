# Android source and release readiness

The app remains **research only**. No Android compilation, APK, or automated Android build is enabled by this work.

## Stored schedule slice

`sportsodds.mobile_schedule.read_schedule` provides the mobile backend a bounded projection from the existing SQLite games and teams. The caller selects an IANA timezone and optional NBA/NFL/MLB filter; DST days use actual local-calendar boundaries. The snapshot must already exist, is opened read-only, and is not a live or verified-fresh feed. An unavailable snapshot is distinct from an empty slate. Filtering does not dispatch providers or spend credits.

## Optional authenticated FastAPI preview

The Python-only preview exposes `GET /v1/games` and [registered research index and detail routes](MOBILE_RESEARCH_API.md). It exposes no data-write or provider routes. The stored-only, model-free [chat preview](RESEARCH_CHAT.md#optional-private-mobile-preview) is optional and off by default. It requires a single owner-configured, randomly generated bearer token and does not implement multi-user authorization. Supply the server's SQLite path and a URL-safe token through `SPORTSODDS_MOBILE_DB` and `SPORTSODDS_MOBILE_TOKEN`; generate tokens with `secrets.token_urlsafe(32)`. Runtime dependencies are kept separate in `requirements-mobile-api.txt`, so the Python research core stays dependency-free. Keep the service on loopback unless fronted by a trusted TLS terminator with restricted access. Do not reuse provider tokens or embed the token in an APK.

Use `uvicorn sportsodds.mobile_api:create_configured_app --factory --host 127.0.0.1 --port 8787`. The optional query parameters are `zone` (default UTC), `day` (an exact `YYYY-MM-DD` local date; defaults to today in the selected zone; timestamps are not accepted), `sport`, and `limit`. Each filter may appear only once; unknown names and repeated filters are rejected rather than silently ignored. Responses identify stored coverage and unverified freshness, and use `Cache-Control: no-store`. Invalid path or query values rejected by input validation return a generic 422 response without echoing the submitted value; semantic schedule errors keep their 400 status. An unavailable snapshot returns 503, while an empty slate is a successful response with no games. A missing team reference or noncanonical saved UTC game time in the selected page or its truncation check makes that selection unavailable, not empty or silently partial. This checks the selected rows; it is not a full snapshot audit. The Android schedule decoder requires JSON strings for game and team labels, checks the server’s printable code-point limits (128 for IDs, 200 for team names), and rejects a non-boolean truncation flag. Android runtime validation remains pending. For optional local API contract tests, install `requirements-mobile-api-test.txt` with `python -m pip install --require-hashes -r requirements-mobile-api-test.txt` and run `python -m unittest discover -s api_tests`. No live providers are called.

### Rotate or revoke the single-owner token without a restart

On POSIX deployments, set `SPORTSODDS_MOBILE_TOKEN_FILE` instead of `SPORTSODDS_MOBILE_TOKEN`; setting both is rejected. Use an absolute path in a private service-controlled directory. The file must be a regular file owned by the service account with no group or other permissions (e.g. mode 0600), not a symlink. Store just one regenerated URL-safe token and optionally one final newline. Replace the file atomically with a new private file to rotate it, or remove it to revoke access. Invalid or unavailable files deny requests, with no static fallback or cached token. This remains single-owner only; keep provider secrets separate. The server rechecks the file-backed token after reading stored data, even if that lookup found no report or the store was unavailable. If the token was rotated or removed by that check, the request is denied. This cannot recall a response already sent.

## Bootstrap audit

The saved API bootstrap ZIP is a standalone Python CLI for provider connectivity probes. It has no mobile client or FastAPI routes. Its local probe ledger and provider registry are not imported: this repo already owns persistent ingestion, credential binding, and quota policy. Reconcile any future probe or provider addition with those controls rather than creating a second ledger. No archived code or provider probes were executed.

## Offline no-material-news review format check

From the repository, run `python -m sportsodds.news_review_import /path/to/review.json` to validate the shape of an operator's saved no-material-news review before asking for its exact-byte approval. The command emits only a shape status, SHA-256, review timestamp and player count. It does not echo notes, player IDs or input paths in its report, create an approval, write research evidence or contact providers.

A valid format says nothing about whether an independent review occurred, who can publish it, whether the source rights are sufficient, or whether those bytes can be used at the stored cutoff. Publication still requires the existing matching grant, source, tenant, session, consent and timing checks. Publish only after the independent approval has committed, outside any caller-managed store transaction. Search results and discovery-only articles are not valid inputs. A selected saved review with a noncanonical timestamp, an invalid no-material-news note, a conflicting or malformed article, or an article published after the review makes the report unavailable rather than falling back to older evidence.

The Python mobile API contract suite exercises the synthetic approval-to-report path: without reviewed news the candidate does not qualify, discovery or an unapproved submission does not change that result, and a review independently approved and published at the registered cutoff is cited and allows the otherwise qualifying fixture to pass, and a review published after it cannot change the saved result. The API exposes evidence timing, not the operator’s notes or approval details. This test does not establish licensed live coverage.

## Redacted local preflight for one saved report

On the server, with files the operator is authorized to read:

```sh
python -m sportsodds.stored_research_preflight --db /path/stats.sqlite --catalog /path/selectors.json --archive /path/coverage.sqlite game-a
```

This uses the same exact-cutoff, read-only evidence path as the mobile report and requires a selector-only catalog. It has no fallback to inline evidence. Code 0 means the report was evaluated, not that it qualified. Code 3 means the result was withheld; code 1 means the report was unavailable. A market timestamp later than its own retrieval, or a present but invalid timestamp, makes the report unavailable without retrying an older line. A selected matchup that names a team outside the stored game is refused, without substituting older matchup evidence. Research and comparison reads also reject a target or manifest game whose saved schedule does not use the store's exact UTC format, even if parsing would turn it into the expected instant. The JSON shows only coverage and freshness states when available, not player or game identities, paths, lines, hit counts, source text, or a prediction. A command-line syntax error exits with code 2 and prints usage without echoing the supplied arguments. The preflight does not publish evidence, approve comparisons, contact providers, or replace a rights review.

For a private pilot checklist, add `--batch` and supply 2–12 distinct registered game IDs.
The command uses one check time and prints anonymous slots in input order. Each slot is
an independent read-only check, not an approval or a consistent multi-report comparison.
Exit code 1 means at least one slot was unavailable (or the selection was invalid), 3 means
none were unavailable but at least one was withheld, and 0 means all were evaluated.
It never prints the IDs, players, hit counts, lines, or qualification outcomes. This can
check independently approved local evidence when it exists; it does not fill any rights
or coverage gap for NBA, NFL, or MLB.

## Remaining gates

### Before asking the owner to authorize the first Android build

- **Evidence intake:** Document licensed sources for the supported league/role coverage. On independently approved saved inputs, verify the newest 15 eligible appearances can be established even when a stat row is missing. Check league and role separation, original timestamps, provenance, and unavailable/stale refusal. Live feeds remain off unless separately approved.
- **Authorization and credentials:** Define the intended owner and user scopes, revocation behavior, and credential lifecycle with deny-by-default tests. Do not serve another user's evidence through the current single-owner token. Keep provider credentials separate from mobile authorization.
- **Research experience:** Complete the agreed chatbot and notebook source. Answers must cite stored evidence, clearly distinguish synthetic from saved and live data, and say when a report is unavailable. The current Android source shows one stored candidate per registration, accepts fixed questions about that report, and has an optional saved-evidence question form over the owner-only HTTPS route. The form does not provide model access or a multi-player comparison. The report detail screen marks its title as a heading and announces loading, failure, or success without reading report contents automatically. Finish source-level accessibility and error-state review, then verify announcement behavior and the form on-device only after build approval.
- **Review:** Verify source against the API contracts and link the exact passing Python CI revision. Record what can only be checked on a device. Request the owner's explicit go-ahead only after the source gates are met; do not turn on Android CI or generate an APK before that.

### Offline comparison review groundwork

Trusted local code can use `prepare_strict_review` to see pair dependencies and strict refusals without producing a comparison, and `finish_strict_review` to recheck an authorized operator review against the exact ordered evidence. Eligibility evidence is included in that identity: a revised manifest requires a new review even when the same games and statistics still qualify. The review key is not identity or authority. The offline registered-review adapter accepts two or three distinct game IDs from the configured selector-only catalog. It reads the exact archive revisions and evaluates all inputs from pinned read-only views. Missing coverage or mismatched cutoffs cannot fall back to caller-provided evidence. The key binds the selected archive records as well as the evaluated evidence. No HTTP route, user credential, approval history, or live claim is provided. A mobile comparison still needs separately scoped operator authorization and UI source.

From the repository, the local operator can preview a pair or triple without creating an approval:

```sh
python -m sportsodds.comparison_preview --db /path/stats.sqlite --catalog /path/selectors.json --archive /path/coverage.sqlite game-a game-b
```

Pass a third registered game ID for a triple. The JSON shows dependency links and refusal reasons; it does not release a comparison. Code 0 means evidence is ready for local review, 3 means withheld by research checks, and 1 means the registered evidence was unavailable. A preview cannot write an approval file, expose raw source references, call providers, or change the Android build status.

For offline review under a dedicated POSIX operator account, `finish_locally_approved_review` reads a single `comparison-review.json` in an absolute, private (0700) operator-controlled directory with trusted parent directories. After reviewing the selected evidence, that operator can atomically replace a private regular file (0600) containing only `version: 1`, the exact `reviewed_key` from the registered preview, and an aware ISO 8601 `reviewed_at` timestamp. The decision is valid for 30 minutes and is checked again before a comparison is returned. Removing the file revokes it for subsequent checks. The reader does not create approvals, authenticate web users, or grant access to the archived reports. Do not wire this local file gate to a client endpoint.

After that manual approval, the same operator can reread the reviewed historical result without rewriting the decision:

```sh
python -m sportsodds.comparison_result --db /path/stats.sqlite --catalog /path/selectors.json --archive /path/coverage.sqlite --approval-dir /path/private-review game-a game-b
```

Use the same ordered IDs as the preview. Code 0 emits historic qualification tiers after the decision and exact evidence are rechecked. Code 3 withholds the result, and code 1 means the registered evidence was unavailable. This command does not accept a review key directly, create approvals, include a publisher payload, or provide a web or mobile route.

### Only after the owner approves the build

Verify the Android toolchain and dependencies, then compile the agreed APK from the reviewed revision. Record artifact signing and checksum. Test clean installs in an emulator and on a physical device, including offline or missing data, authorization failures, and screen-reader behavior. With TalkBack and synthetic data, verify that loading a schedule or notebook announces progress and then success, an empty result, or a failure without moving focus. Verify that clearing the session removes the old status. Python CI and an emulator run are not physical-device verification.
