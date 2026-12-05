# StatMuse integration — owner-approved provider target

Status: catalog registration and offline policy test only. No live calls, subscription, account creation, secrets or licensed data collected. This handoff is separate from the active backtesting PR.

## Official contracts reviewed 2026-12-05

- Developer portal: https://developer.statmuse.com/
- REST/MCP docs: https://developer.statmuse.com/docs/
- Auth: https://developer.statmuse.com/docs/auth/
- MCP: https://developer.statmuse.com/docs/mcp/
- REST natural-language GET: https://api.statmuse.com/sports/{league}/v1/ask?input=... (nba, nfl, mlb)
- REST and headless MCP key header: x-statmuse-api-key. Interactive MCP: OAuth. MCP endpoint https://api.statmuse.com/mcp (Streamable HTTP).
- REST and MCP use the same account quota; store one canonical billing scope per account, never one per protocol or worker. StatMuse+ beta access is advertised at $20/month; no free API entitlement assumed. Price/credit limits and contract must be checked again before enabling.

## Licensing gate

The public developer docs state personal, non-commercial use only. Obtain written permission covering SportsOddsAIPlus integration, storage, analysis, redistribution, and any VictorBots/Droidcommand-AI access before live integration. No scraping or account/quota circumvention. Do not assume personal subscription grants application integration rights. Keep disabled; no automatic spending. The existing free-first and session authorization gates remain mandatory.

## Planned adapter

Use a single canonical provider ID statmuse for API and MCP; both transports share account quota. Separate per-session profile/operation grants and explicit owner enablement; credentials resolved only server-side. Restrict to documented HTTPS origin; no redirects, no keys in URLs or logs. MCP allow-listed read-only tools; no feedback/write tools by default. Validate source provenance, timestamps, player identity, units, season, opponent and coverage; natural-language answers or aggregate values are not complete per-game observations. All NBA/NFL/MLB rolling research windows max 15; never fill missing data or infer a future probability from a historical count. Treat output as untrusted. StatMuse supplements independent sources, not a mandatory dependency.

Next: after rights and entitlement verified, add provider-specific REST response parser using synthetic fixtures, operation-specific credit costs, credential resolution and bounded transport; add MCP client with scoped tools, shared quota reservation and tests. Verify real reachability/auth only with authorized credentials and an explicit credit budget. Surface separate configured/reachable/authenticated/entitled/quota/operational states in the UI.

No current changes to Claude's backtesting paths; see GitHub PR for ownership.
