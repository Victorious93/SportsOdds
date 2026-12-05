# BALLDONTLIE adapter — issue #17

Official documentation accessed 2026-12-05:
- https://docs.balldontlie.io/ (NBA; legacy /v1 paths)
- https://nfl.balldontlie.io/ and https://mlb.balldontlie.io/
- https://www.balldontlie.io/ and https://www.balldontlie.io/terms.html
- https://www.balldontlie.io/openapi/nba.yml (linked from NBA docs)
- https://www.balldontlie.io/account/ (account API; not implemented)

All leagues use api.balldontlie.io and sports-data Authorization header with the API key (no Bearer prefix). Teams, players and games are free-tier endpoints for these three leagues. Per-game player stats require All-Star or higher; player props require GOAT or higher. Listed free limit 5 requests/minute, All-Star 60, GOAT 600. Pricing per league $9.99/$39.99 monthly; All-Access $299.99/month. Verify current account entitlement and limit before activation. No automatic trial signup (trial requires payment method), paid upgrade, credential sharing or quota evasion. Published terms permit application and AI analytics subject to restrictions, including no substitute third-party sports data API. Review actual subscription and third-party rights.

Implemented: typed fixed-host reference and stats request builders, pagination envelope parser, selected per-game metric normalization for all three leagues, namespaced identifiers, strict validation and synthetic tests. MLB uses game_id, NBA/NFL nested game and final lifecycle. Caller must supply independently verified completed eligible game IDs for the same player/season and metric; no claim of sample completeness. Null remains unknown; never turn it into zero. Return cursor, do not silently truncate or automatically fetch additional pages. Cross-page completeness, DNP eligibility, baseball batting/pitching role and pitcher starts must be established before historical analysis. No predictions.

Not implemented: reference entity persistence, actual authenticated calls, rate-limit scheduler, provider entitlement verification, integration with ingest dispatch, props, injuries, MCP, automated signup. Existing ingest requires server-controlled credentials, operation authorization and quota; paid execution remains disabled. Do not expose request builders or normalization as a live service until trusted server dispatch, rate limits and verified rights/coverage are in place. This is an offline adapter foundation, not a verified live data feed.

Next: use basic reference endpoints with authorized key; build typed entity upserts and provenance, complete pagination and participation coverage. Wire trusted request operations, shared billing quota and per-minute pacing; test against authorized account. Coordinate with Claude on shared store and ingestion paths.
