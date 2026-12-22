# Owner-authenticated stored research preview

`GET /v1/research/{game_id}` extends the [mobile FastAPI preview](MOBILE_READINESS.md). It is read-only and uses the existing owner bearer token. The route takes only a game ID, and rejects query parameters. It does not take client-supplied cutoff, player, metric, eligibility attestations, role, or comparison instructions. It does not call providers or show a probability.

## Recommended: read the approved point-in-time archive

Set `SPORTSODDS_RESEARCH_ARCHIVE` to an existing, privately permissioned [coverage archive](MANIFEST_STORE.md) and `SPORTSODDS_RESEARCH_CATALOG` to a selector-only JSON file. The selector catalog has `{"version": 2, "reports": {...}}`. Each game record contains **exactly** `player_id`, `sport`, `season`, `scope`, `metric`, `direction`, and a timezone-aware pre-game `cutoff`. Publish catalog changes atomically. The archive is opened read-only and the service evaluates only the revision for that exact cutoff known by that cutoff, using the same strict code as replay. It never substitutes an earlier cutoff, adopts post-cutoff corrections, or accepts inline manifest fields. Missing/corrupt records return 503; no archived evidence is recreated from stats. The response also includes opaque `coverage_revision_id` and `coverage_known_at`.

Use the [authorized coverage publisher](MANIFEST_IMPORT.md) with tenant- and purpose-bound grants and an independently verified source. The archive filesystem remains part of the operator trust boundary. This API is still single-owner, and should only be configured with that owner's archive. No live collector is enabled.

Catalog timestamps need a full date and time with seconds, a `Z` or `±HH:MM` offset, and at most six fractional digits. The service rejects a cutoff it cannot represent exactly instead of rounding it into an earlier evidence window.

## Browse registered snapshots

`GET /v1/research` lists the owner's registered historical report selectors
in archive mode only. It uses the same bearer token, accepts no query, and
returns at most 128 game IDs, sports and cutoffs (newest cutoff first).
The catalog must be selector-only. Future entries are not listed. An empty
catalog returns an empty list; missing or invalid configuration returns 503.

An entry is registered, **not verified** by this endpoint. The index does not
open the report database or coverage archive, expose player IDs or raw
selector data, or evaluate any qualification. Fetch the individual detail
to see the verified snapshot or the reason it is unavailable. This is a
read-only notebook foundation, not a synced notebook or a public catalog.

## Stored hit rates

`GET /v1/hit-rates?game_id=&player_id=&metric=&direction=` returns the
[descriptive hit-rate view](RESEARCH_ANALYTICS.md#hit-rate-views-l5-l10-l15-season-head-to-head)
(`HitRateView.to_dict()`) for one player, metric and upcoming game, as known
when the request arrives. It uses the same bearer token and needs exactly
those four parameters, each once; any other or repeated parameter is refused
with 400. `direction` is `over` or `under`. There is no client-supplied cutoff.

The route runs the research chat's `stored_hit_rates` tool, so arguments,
the read-only snapshot and the line freshness rule are the same in both
places. An unknown game returns 404, a game that has started returns 409
(hit rates are pre-game only), and an unreadable store returns 503. A stale
or missing line returns 200 with no rates and a note saying why. The view
reports `participation_coverage_verified: false`; it is not a qualified
research result, a forecast or a probability.

## Legacy: supply separately verified inline coverage

If no archive is configured, the existing v1 preview remains available for a service-account-readable JSON file configured as `SPORTSODDS_RESEARCH_CATALOG`. v1 is refused when an archive is configured; v2 is refused without an archive. Keep it outside the repo and restrict who can replace it. Publish replacements atomically. The service bounds the catalog and opens the existing evidence database read-only. Catalog entries must come from an independently verified coverage source; generating them from the set of stored statistics would turn missing games into false passes. No such producer is supplied or enabled by this slice.

The catalog root is `{"version": 1, "reports": {...}}`; keys inside `reports` are canonical target-game IDs, with one report per game. A report has:

- `player_id`, `sport` (NBA, NFL or MLB), `season`, `metric`, `direction` (over or under), and `scope` (all, or MLB starts/relief).
- Timezone-aware ISO-8601 `cutoff` and `verified_at`. The cutoff must not be in the future and must precede the target game.
- `universe_source`, boolean `universe_complete`, and `events`. Each event has `game_id`, `scheduled_at`, `status` (eligible/excluded/unknown), `reason`, `source_ref`, and `known_at`. Sport and season are inherited and checked against the stored games. Unknown or latest missing values are not replaced by older games.

## Interpret correctly

The additive `evidence_summary` field is a short, deterministic explanation of the same stored decision. It omits the hit count when qualification is withheld, labels evaluated counts as historical, and never emits a live claim or forecast. Use the structured status, cutoff, reasons and opaque provenance alongside it; the sentence is not a separate evaluation or an assistant endpoint.

`guided_answers` adds fixed, short answers: `decision`, `coverage`, `line`, and the additive `timing` answer. The additive `coverage.eligibility_complete` flag distinguishes an independently established game window from metric completeness. The coverage answer explains which of those steps is unfinished without claiming a partial hit count. Clients may see a new report revision when the structured flag is added. Timing distinguishes missing timestamps from outside-window evidence at the stored cutoff; it does not decide qualification. They use the same evaluated snapshot and opaque line reference already in the response, with no free-text prompt, separate request, new permissions, current line claim, or forecast. A missing line is explicitly reported as unavailable at the cutoff. Clients may fall back to structured details if an older server omits the field.

The additive `evidence_freshness` object classifies the line, injury, availability, matchup and news timestamps against the same historical cutoff and default windows used by the rule. Each is `within_window`, `outside_window`, or `missing`; this remains available when overall qualification is withheld. `within_window` means only that the timestamp fits. For example, a timely injury report can still rule a player out. These fields do not claim any current data or change qualification.

A qualified result is labeled **qualified at cutoff**, not currently qualified; report mode is always a stored pre-game snapshot and `live_verified` is always false. The existing strict engine checks the newest eligible 15 games, at least 13 historical hits, the line and context freshness at the specified cutoff, and availability. Incomplete evidence withholds qualification. A stale line blocks qualification and is not displayed or used to calculate a hit count. The report keeps its evidence timestamp and opaque fetch ID for review. The Android source accepts this evidence-only shape for a rejected line, but refuses a fresh timestamp or a score without a line value. It also refuses the entire report if a numeric line is present despite an out-of-window timestamp. After Android build approval, verify with a synthetic inconsistent reply that this refusal displays neither the numeric value nor the report details. This contract change is source-only; no device verification is claimed. Opaque fetch IDs for the line and metric history and context timestamps are returned; raw server paths, catalog source strings, private provider URLs, and credentials are not. When a line was evaluated for freshness, `line_fetch_id` and `line_freshness_at` identify its exact stored fetch and the timestamp used for the freshness check. The exact line fetch ID is also included in `line_and_stat_fetch_ids`; a different ID is not a valid reference for that report. A provider market timestamp takes precedence where present; ordinary legacy lines use their stored capture time. This timestamp can be stale and is never evidence of a live line. Both fields are absent when no eligible saved line could be read. The optional `news_check_fetch_id` refers to the exact stored news review selected at cutoff. `context_checked_at.news` is its review time, while optional `news_check_known_at` is when the same stored review became known to the service. The latter is not the underlying article publication time and does not refresh review age. Older servers may omit one or both provenance fields. If the selected saved review says it became known before it occurred, the report is unavailable rather than falling back to older news evidence. The source-only Android panel shows those opaque references and dates separately from qualification. Missing review evidence is labeled missing, never current. This route does not silently fall back to legacy report or comparison paths.

If the selected availability or matchup row has a timestamp outside the store’s fixed UTC microsecond format, the snapshot is unavailable. The service does not re-rank that row by normalizing the time or fall back to older evidence. This checks the selected rows, not every row in the archive.

`report_revision` is an opaque `v1:` reference to the structured response (including the cutoff and evidence references, but not the explanatory summary or guided-answer wording). A later download outside the cutoff does not change the reference. A different selected fetch can change it even when the displayed values or timestamps remain the same. Optional `availability_check_fetch_id` (shared by injury and availability) and `matchup_check_fetch_id` name the exact selected rows; they do not expose notes, team metadata, or source references. Existing notebook marks may see a revision change when the upgraded service first includes these references or the news review’s known time. Compare revisions only within the same owner service and report. A reference is not a signature, separate access grant, or a stored report-history endpoint.

Without the catalog, or when the catalog/store conflicts, responds 503. An unregistered game responds 404. No configured provider collector, current data guarantee, user-specific report access, or Android build is part of this preview. Remaining: real licensed independent coverage production, scoped end-user access, authorized live ingestion, and Android verification after the build hold.

The server-managed registration catalog must resolve to a local regular JSON file.
A nonregular input is unavailable; the service does not wait for a pipe writer.

### Android source acceptance: changing servers

An access token is entered for the selected HTTPS origin only. Editing the origin clears the token and the previous origin's schedule, notebook, marked reports, and saved chat. Editing the token clears the same loaded data, but keeps the origin. These edits invalidate in-flight UI results; they do not revoke a server token or undo a request that already started.

After the owner authorizes a build, use synthetic local servers with different origins and harmless test tokens. On the first server, load a schedule and notebook and ask a saved question. Edit the origin and confirm the password field, loaded data and answers clear, and load/ask controls remain disabled until a new token is entered. Check that no request to the second origin uses the first token; repeat with an in-flight response followed by Clear this session. Do not use production tokens or live providers for this check.

## Stored lines

`GET /v1/lines?game_id=<id>` (owner token, `Cache-Control: no-store`) lists the most recent stored player-prop line for each player and metric of one upcoming game, as known at request time (`sportsodds/mobile_lines.py`). Each row has `player_id`, `player_name`, `metric`, the exact `line` text, the provider's `observed_at`, the acquisition time `known_at`, and `fresh` (observed within the 30-minute gate). An Odds API capture without a market time is left out.

The database is opened read-only and nothing is fetched; lines exist only after `odds_live` recorded them. Refusals: 400 for any other query, 404 unknown game, 409 game started (pre-game only), 503 unavailable. At most 500 rows, with `truncated` set when more exist.
