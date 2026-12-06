# Owner-authenticated stored research preview

`GET /v1/research/{game_id}` extends the [mobile FastAPI preview](MOBILE_READINESS.md). It is read-only and uses the existing owner bearer token. The route takes only a game ID, and rejects query parameters. It does not take client-supplied cutoff, player, metric, eligibility attestations, role, or comparison instructions. It does not call providers or show a probability.

## Supply trusted coverage separately

Set `SPORTSODDS_RESEARCH_CATALOG` to a service-account-readable JSON file on the server. Keep it outside the repo and restrict who can replace it. Publish replacements atomically. The service bounds the catalog and opens the existing evidence database read-only. Catalog entries must come from an independently verified coverage source; generating them from the set of stored statistics would turn missing games into false passes. No such producer is supplied or enabled by this slice.

The catalog root is `{"version": 1, "reports": {...}}`; keys inside `reports` are canonical target-game IDs, with one report per game. A report has:

- `player_id`, `sport` (NBA, NFL or MLB), `season`, `metric`, `direction` (over or under), and `scope` (all, or MLB starts/relief).
- Timezone-aware ISO-8601 `cutoff` and `verified_at`. The cutoff must not be in the future and must precede the target game.
- `universe_source`, boolean `universe_complete`, and `events`. Each event has `game_id`, `scheduled_at`, `status` (eligible/excluded/unknown), `reason`, `source_ref`, and `known_at`. Sport and season are inherited and checked against the stored games. Unknown or latest missing values are not replaced by older games.

## Interpret correctly

A qualified result is labeled **qualified at cutoff**, not currently qualified; report mode is always a stored pre-game snapshot and `live_verified` is always false. The existing strict engine checks the newest eligible 15 games, at least 13 historical hits, the line and context freshness at the specified cutoff, and availability. Incomplete evidence withholds qualification. A stale line blocks qualification. Opaque fetch IDs for the line and metric history and context timestamps are returned; raw server paths, catalog source strings, private provider URLs, and credentials are not. Context provenance remains limited to timestamps. This route does not silently fall back to legacy report or comparison paths.

Without the catalog, or when the catalog/store conflicts, responds 503. An unregistered game responds 404. No configured provider collector, current data guarantee, user-specific report access, or Android build is part of this preview. Future work: independently verified catalog publishing, scoped end-user access, authorized live ingestion and Compose report screens.
