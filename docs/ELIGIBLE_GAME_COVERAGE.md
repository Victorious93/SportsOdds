# Eligible-game coverage contract — P02 / issue #50

Internal evidence boundary for stored strict research. The trusted producer must independently establish a complete current-season game universe for one player and scope, with explicit event eligibility or exclusion/unknown, source references, reasons and point-in-time knowledge. Scope separates MLB starts and relief appearances. The contract validates identity, season, timestamps, finite decimal metrics, uniqueness and completeness flags. It sorts newest first. An opaque game ID cannot choose which appearance belongs when equal timestamps straddle the 15-game boundary. Unknown events at or after that boundary also block coverage. Missing recent values remain placeholders rather than being replaced by older observations. Explicit zero remains valid. Distinct MLB doubleheader game IDs stay distinct. Excluded games and unknowns remain visible. A qualification-ready summary is refused if the eligible window has incomplete coverage.

This is not a provider-backed discovery implementation. A trusted upstream producer must verify the truth of the universe attestation, provenance, completion, actual participation, role, and metric/settlement rules; a caller cannot self-attest from a list of stats. The source references here are opaque internal evidence identifiers, not externally verified URLs or fetch IDs. The contract is not an authorization boundary. Strict stored research and strict replay can use an approved manifest archive; the contract is not connected to live dispatch. Same-opponent history remains a separate descriptive view. No new external dependencies, network calls, live data, or paid entitlements. No changes to Claude-owned modules.

Next: independently verify actual schedule and participation evidence before live use. Preserve existing 15-game, 13-hit and freshness rules; never imply a probability from historical frequency. P01 source/dependency review remains a separate prerequisite to activating additional providers.

## NFL participation source check (2026-12-10)

The [nflverse participation dictionary](https://nflreadr.nflverse.com/articles/dictionary_participation.html) documents on-field player IDs per play. That shape is relevant for checking appearances without relying on a week's stat rows. It does not establish that any particular release is complete for a player and game.

**Not suitable for the in-season strict pilot.** The [publisher's update schedule](https://nflreadr.nflverse.com/articles/nflverse_data_schedule.html#nflverse-participation-data) says FTN participation releases for 2023 onward arrive after the postseason. A file acquired after the season cannot supply evidence known at an earlier pre-game cutoff. nflverse's separately updated FTN charting feed is not the same dataset and has not been shown to supply complete participation.

**Possible retrospective benchmark only.** The [loader documentation](https://nflreadr.nflverse.com/reference/load_participation.html) identifies CC BY-SA 4.0 and the applicable attribution. Before approving any saved bytes or derived data for the intended use, review the exact release and applicable rights. Do not bundle, ingest, call a provider, or mark a release approved on the strength of this check. A separately labeled hindsight benchmark cannot count as strict replay evidence or backdate an acquisition.

**In-season candidate, not approved:** The [nflverse PFR snap-count loader](https://nflreadr.nflverse.com/reference/load_snap_counts.html) documents game-level offensive, defensive and special-teams snap counts. The [update schedule](https://nflreadr.nflverse.com/articles/nflverse_data_schedule.html#pfr-snap-count-data) lists in-season runs and says availability depends on the upstream publisher. A positive, identity-matched count could corroborate appearance; missing or zero counts cannot establish non-participation without independently verified reporting coverage. The [Sports Reference data-use page](https://www.sports-reference.com/data_use.html) sets restrictions and cautions that redistribution is not always available. The [nflverse release page](https://github.com/nflverse/nflverse-data/releases/tag/snap_counts) does not itself resolve whether the planned app use is authorized. Review rights for the exact asset and intended use before provisioning any grant. Do not scrape, fetch, or ingest as part of this check.

For the in-season path, first find a timely, rights-reviewed source that can independently confirm played, did not play, and unknown for each relevant game, including games with no recorded stat. Require stable player/game identity, complete coverage of the relevant appearances, actual acquisition time and digest. Until a candidate meets those requirements, keep NFL strict production coverage unavailable; synthetic tests remain synthetic.

## NFL game books: source review, not an ingestion path (2026-12-13)

The [NFL's game book help page](https://support.nfl.com/hc/en-us/articles/35869678028180-Game-Books) points to PDFs attached to game recaps. An [official club-hosted example](https://static.clubs.nfl.com/image/upload/chargers/wlgcr2e6ao2fxovdvcas#page=1) separates lineups, substitutions and did-not-play entries. Those distinctions can corroborate a specific player's appearance without needing a stat row. One preseason example is format evidence only, not proof of complete or timely regular-season coverage, and not a pilot data source.

**Not a free app feed.** The [NFL.com terms, §1.3](https://www.nfl.com/legal/terms/) limit site use to individual noncommercial information and require written consent for systematic collection. For this project, do not automate downloads, mirror PDFs, extract a corpus by hand, or publish results on the strength of public accessibility. Applicable terms and rights must cover the exact asset, host, retention and intended downstream use. This review is not rights approval; no game books were ingested or stored.

**Acceptance criteria for any future rights-cleared participation source:** use final records and an independently complete schedule, reconcile team changes and canonical game/player IDs, and distinguish an explicit did-not-play/inactive state from missing or unreadable evidence. Do not use a weekly roster or absence of a stat row as proof. Record actual acquisition time and source revision; neither kickoff time nor a current final PDF establishes that a record was known at an earlier cutoff. A missed or ambiguous game remains unknown and blocks qualification when it could change the newest 15 appearances.

## NBA participation source check (2026-12-10)

**Existing stats input does not establish coverage.** The [BALLDONTLIE NBA documentation](https://docs.balldontlie.io/#game-player-stats) says game stats lack explicit inactive, did-not-play and did-not-dress classifications. Its [box-score documentation](https://docs.balldontlie.io/#box-scores) likewise describes available stat rows rather than a complete roster. Missing rows and zero minutes cannot resolve the reason. A positive matched observation may corroborate an appearance but cannot independently establish the whole eligible window.

**Lineups are neither a free tier nor a verified appearance record.** The [plan table](https://docs.balldontlie.io/#account-tiers) marks Lineups as GOAT-only. The [Lineups documentation](https://docs.balldontlie.io/#lineups) describes starters and bench players, from 2025–26 onward and only after the game begins. A bench listing is not evidence that the player entered. The [provider terms](https://www.balldontlie.io/terms.html) describe permitted analytics uses subject to their limits; review the exact asset, rights and plan separately. No subscription, trial, fetch, or grant is authorized here.

**Do not substitute the open-source NBA.com wrapper.** The [`nba_api` README](https://github.com/swar/nba_api/blob/master/README.md#license-and-terms-of-use) separates the software's MIT license from the upstream data terms. The [NBA.com terms](https://www.nba.com/termsofuse) restrict uses of NBA Statistics, including use connected with gambling and comprehensive regularly updated databases without consent. Do not assume permission for this product from the wrapper or from keyless access. Keep the strict NBA production gate closed until an independently rights-reviewed source covers the complete game universe with explicit appearance/exclusion/unknown states.

## MLB participation source check (2026-12-10)

**Retrospective benchmark candidate:** The [Retrosheet daily-log dictionary](https://www.retrosheet.org/downloads/csvcontents.html) defines game IDs, game numbers and suspension metadata in `gameinfo.csv`, and pitching order in `pitching.csv` (first pitcher is the starter). Together they could corroborate a particular completed game and pitching role without using strikeout totals to infer appearance. The [download terms](https://www.retrosheet.org/downloads/csvdownloads.html) permit broad use, with a specific prominent credit required for transfers or products. Review the exact release before approving bytes and preserve the publisher's required credit. No asset was downloaded or approved here.

**Not a current-season strict source.** Retrosheet announced its complete 2025 season files in the [second semi-annual release](https://www.retrosheet.org/fall2025release.html); its [summer 2026 release](https://www.retrosheet.org/summer2026release.html) also corrected prior seasons. These are retrospective revisions, not evidence of availability before each historical cutoff. A separately labeled benchmark is plausible, but cannot feed strict replay by backdating publication, acquisition or a correction.

Before benchmarking, verify a stable game and player crosswalk, distinguish doubleheader games and the dates on which suspended games were completed, and distinguish starts from relief using explicit role/order. Account for unknown or deduced rows; an absent pitcher row is not proof of non-participation without verified completeness for that game. The [MLB Games Started glossary](https://www.mlb.com/glossary/standard-stats/games-started) confirms that short starts still qualify as starts. The [MLB.com terms](https://www.mlb.com/official-information/terms-of-use) restrict automated interaction with covered MLB digital properties; do not treat an accessible endpoint or open-source wrapper as separate data authorization. The in-season evidence gap stays open.

## SportsDataIO participation source check (2026-12-11)

**A useful field, not an approved feed.** The [provider FAQ](https://sportsdata.io/help/faq) defines the `PlayerGame.Games` flag as positive or negative appearance evidence for a returned player-game record. That is closer to the required evidence than inferring play from a metric. It does not establish that the relevant edition returns an explicit record for every eligible player and game, that missing records mean non-participation, or that MLB starts and relief are separated correctly. Verify those conditions for the exact league and feed before any authorization.

**Free and delayed editions do not close the strict pilot.** The [developer guide](https://sportsdata.io/developers) distinguishes the scrambled trial from next-day Discovery Lab data, and the [Discovery Lab page](https://discoverylab.sportsdata.io/) limits the free offer to last season. The trial is suitable for format checks, not factual evidence. Last season's data is not current-season evidence; a delayed record might be usable at a later cutoff only if its timing and scope are established, and cannot cover the freshest same-day context. Do not backdate a replay to the game time or assume all appearances are known before each cutoff.

**Rights remain separate.** The [provider licensing FAQ](https://sportsdata.io/help/data-rights-and-licensing-questions) describes Discovery Lab as personal and non-commercial and requires a different license for public-facing use. A historical benchmark would still need its intended use, exact data rights and availability times reviewed separately. No account, trial, feed request, purchase, download, or authorization grant was made. Keep production eligibility and verified-news gates closed.

## Sportradar participation source check (2026-12-12)

**Strong technical candidate for the NFL, not an approved feed.** The [NFL Game Roster reference](https://developer.sportradar.com/football/reference/nfl-game-roster) describes complete game rosters and separates deactivated, did-not-play, played and started states. The [NFL game status guide](https://developer.sportradar.com/football/docs/nfl-ig-game-status-workflow) says participation is validated at `closed`, after `complete`. A prospective pilot should use only captured closed-game evidence, reconcile the full schedule and relevant roster memberships, and keep an unknown if any identity or game is missing. It must retain actual acquisition times and digests. A game marked closed today is not evidence of what was known at an earlier cutoff.

**NBA and MLB need separate acceptance.** The [NBA roster guide](https://developer.sportradar.com/basketball/docs/nba-ig-rosters) separates actual play from an active roster entry and documents explicit non-playing reasons. The [NBA FAQ](https://developer.sportradar.com/basketball/reference/nba-faq) also documents temporarily unmapped players. Do not turn absence or active-but-unplayed status into evidence of appearance. The [MLB lineup guide](https://developer.sportradar.com/baseball/docs/mlb-ig-tracking-lineups-game-rosters) documents inning and substitution sequence. Verify actual pitched roles rather than probable starters or nominal positions, reconcile suspensions and doubleheaders, and establish coverage without relying on metric rows. These documented fields do not prove completeness.

**No free production entitlement established.** The [non-betting terms](https://developer.sportradar.com/sportradar-updates/page/master-terms-and-conditions-for-non-betting-services) restrict trials to internal, non-commercial testing and evaluation. The [account guide](https://developer.sportradar.com/getting-started/docs/your-account) describes 30 days, not an ongoing free feed. Before any production use, confirm the exact edition and written rights for this research use, retention and derived results. No account, trial, provider data, spend, key or grant was used. Do not enable ingestion or close the coverage gate based on this review.

### MLB pilot acceptance: final participation and corrections (2026-12-14)

The [Sportradar MLB status workflow](https://developer.sportradar.com/baseball/docs/mlb-ig-game-status-workflow) distinguishes `complete` (play ended, statistics under review) from `closed` (participation validated). Require a captured `closed` record in a future offline pilot; a suspended or unverified game cannot supply a completed appearance. A suspension and resumption share one game ID, while the two games of a doubleheader have separate IDs. Reconcile actual completion and acquisition times separately from the scheduled start.

Use the [game summary](https://developer.sportradar.com/baseball/reference/mlb-game-summary) to cross-check lineup and actual pitching entries. A probable pitcher or an active roster entry alone does not establish an appearance. The pilot should cover a late starter replacement, a suspension spanning two dates, both games of a doubleheader, and an appearance with no value for the selected metric. A confirmed appearance can lack a metric; retain its missing value without inferring zero or substituting an older game. Never infer a non-appearance from a missing row without verified full game and roster coverage.

Treat a [Daily Change Log](https://developer.sportradar.com/baseball/reference/mlb-daily-change-log) entry as a lead to verify, not as proof by itself. Retain the original approved digest for older cutoffs. A correction needs independently approved bytes and its actual acquisition and knowledge times; never overwrite earlier replay evidence. Require rights for the exact feed edition, retention, replay and derived display separately from technical fit. No trial, download, provider API call or grant was made.

### NBA pilot acceptance: pregame flags are not appearances (2026-12-16)

The [NBA game status guide](https://developer.sportradar.com/basketball/docs/nba-ig-game-status-workflow) documents that an expected starter can be marked `played=true` before tipoff. Do not count that flag from a pregame or live snapshot. For a future offline pilot, take the canonical game and player IDs from a rights-cleared, independently complete schedule and use a captured `closed` Game Summary with verified game-roster coverage. `Complete` is not yet validated. Reconcile postponed games and roster changes against each game's own roster, not today's Team Profile. An unresolvable identity, conflicting participation fields, or absent roster coverage remains unknown.

Use the [NBA roster guide](https://developer.sportradar.com/basketball/docs/nba-ig-rosters) to distinguish appearances from active-roster status and explicit non-playing reasons. Test a pregame projected starter who never appears, a substitute who appears but has no value for the selected metric, an explicit did-not-play entry, and a player who changes teams during the window. A missing metric does not erase an eligible appearance or count as zero. A missing row does not prove a non-appearance. If the qualifying window depends on unknown evidence, withhold the result.

The [NBA Daily Change Log](https://developer.sportradar.com/basketball/reference/nba-daily-change-log) supplies change references, not replacement evidence. Test a late correction: approve new exact bytes separately, record their actual acquisition time and digest, and preserve the prior cutoff's result. These are acceptance cases for a future licensed source, not a production grant or a claim about verified game coverage. No feed, trial, account, or API call was used.

## MySportsFeeds participation source check (2026-12-15)

**Investigate only; not a free production source or verified coverage.** The [feed catalog](https://www.mysportsfeeds.com/data-feeds/) lists box scores, lineups and play-by-play for NFL, NBA and MLB. [Pricing](https://www.mysportsfeeds.com/feed-pricing/) lists those inputs under Details rather than base schedule and score feeds. The [registration page](https://www.mysportsfeeds.com/register) describes a contact-based non-commercial discount for current seasons; it does not establish public-app entitlement or say which exact feeds or retention rights that discount covers.

Before selecting a feed, require coverage for players who appeared without a metric row and an explicit distinction between did not play and unknown. A lineup and an absent stat row do not establish either state. Verify game and player identities, MLB pitching roles, finalization latency, actual receipt times and corrections. Neither that coverage nor rights for the intended app's use, retention and derived output were established. No contact, account, provider-data request, subscription, import or grant.

## Offline NBA and MLB stat batch planning

`plan_bdl_batch` reads the exact independently published archive revision
known by the requested cutoff and returns its revision ID and the newest 15
eligible, canonical BALLDONTLIE game IDs. It works before any metric exists
in the database, but that does **not** make the metric window complete or the
candidate qualify. MLB starts and relief use distinct archived scopes; a
doubleheader's two canonical game IDs remain separate. An uncertain recent
event, a short window, absent archive evidence, or a selected game without an
exact BALLDONTLIE ID refuses the batch. The helper does not synthesize a
coverage list from stats rows, resolve names, build provider requests,
reserve quota, or authorize a paid endpoint. It has no live configuration.

The server-internal `import_approved_batch` accepts only saved response
bytes approved through `ArtifactAdmission` for the tenant and session.
The operator binds the grant to `batch_asset_id(plan, metric)`, the exact
saved bytes, their verified rights and the covered period. The importer
recomputes the plan from the private archive, requires the full single
page, and rejects mismatched or revoked grants and contradictory MLB
pitching roles. The timestamp is sampled inside the write transaction,
after byte admission. A timestamp before admission or at/after grant expiry
refuses the write, and later imports do not appear in earlier replays. A missing metric value
is still missing, not zero. This path has no endpoint, provider activation,
or live-data approval; independent participation evidence remains required.
