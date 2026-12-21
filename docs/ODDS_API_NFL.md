# NFL player-prop lines from The Odds API (issue #97)

`sportsodds/odds_api_nfl.py` imports one saved event-odds response into `line_snapshots`. It needs no network access and no key. Live fetch helpers also exist but require separately provisioned access through the ingest and transport gates.

## Source and terms

Checked on 2026-12-07 against the provider's own pages.

| Item | What the docs say |
|---|---|
| Endpoint | `GET https://api.the-odds-api.com/v4/sports/americanfootball_nfl/events/{eventId}/odds?regions=us&markets=...&oddsFormat=american` |
| Event list | `GET /v4/sports/americanfootball_nfl/events`, which uses no quota |
| Key | `apiKey` query parameter or `x-api-key` header. We use the header, because the transport refuses credential-like query parameters. |
| Cost | Unique markets returned x regions. No events returned means no cost. The quota headers are `x-requests-remaining`, `x-requests-used` and `x-requests-last`. |
| Free plan | Starter: 500 credits a month. Historical player props are on paid plans only. |
| Terms | Storing, displaying, research and derived values are permitted. Reselling or redistributing the raw feed is prohibited. Attribution is not required. |

With all 11 mapped markets, one game snapshot costs about 11 credits. That is about 45 snapshots a month on the free plan. No paid plan is used without owner approval.

**Free-plan budget against the real schedule.** Qualification needs a line under 30 minutes old, so each game needs its own snapshot just before kickoff. The 2025 regular season had 58–71 games a month (nflverse schedule). One snapshot per game therefore costs:

| Markets per snapshot | Props-only reservation in the 71-game example | Fits in 500 before discovery, retries and holdback? |
|---|---|---|
| 11 (all mapped) | 781 | No: about 45 games a month |
| 7 | 497 | Only just, with no retries |
| 6 | 426 | Yes, with some headroom |

**Decision (2026-12-15, delegated by the owner).** The free-plan pilot uses six markets: `player_pass_yds`, `player_pass_completions`, `player_rush_yds`, `player_reception_yds`, `player_receptions` and `player_rush_attempts` (metrics `passing_yards`, `completions`, `rushing_yards`, `receiving_yards`, `receptions`, `carries`). They are the six in the table that fit 500 units with headroom, and they cover passing, rushing and receiving. The free plan only: no paid plan, and the owner signs up for The Odds API key themselves (it is not done for them, because sign-up accepts the provider's terms). The key is stored as the `SPORTSODDS_SECRET_*` credential bound to the `x-api-key` header, never in source. Until the key, profile, binding, quota and pacing are provisioned by the operator, nothing is fetched.

The market count was an owner decision, recorded in #101. The figures are upper bounds for props requests; the provider charges only for markets actually returned. SportsOdds also reserves one local unit per events-list call, and reserves the full request cost again for each retry. Six markets for 71 games use 426 units before overhead. If discovery runs separately per game, the local bound is 497, or 503 with one retry. A reusable discovery result can reduce that overhead where its event mappings still apply.

`plan_free_pilot` is an offline planning helper, not a schedule or authorization. For example, with 71 games, six approved markets, five discovery calls, three retry attempts, 500 units remaining and 25 held back, the plan reserves at most 449 units and leaves 26 usable units. Pass the lower remaining balance if local and provider quotas differ, and retain the dispatch gate for actual calls. No live calls or defaults are enabled by the planner.

## Admission

| Field | Value |
|---|---|
| `source_id` | `the-odds-api-event-odds` |
| `purpose` | `nfl-player-prop-lines` |
| `provider_id` | `the_odds_api` |

Body: the response JSON, up to 4 MiB.

## Market map

| Market key | nflverse metric |
|---|---|
| `player_pass_attempts` | `attempts` |
| `player_pass_completions` | `completions` |
| `player_pass_interceptions` | `passing_interceptions` |
| `player_pass_tds` | `passing_tds` |
| `player_pass_yds` | `passing_yards` |
| `player_receptions` | `receptions` |
| `player_reception_tds` | `receiving_tds` |
| `player_reception_yds` | `receiving_yards` |
| `player_rush_attempts` | `carries` |
| `player_rush_tds` | `rushing_tds` |
| `player_rush_yds` | `rushing_yards` |

`targets` has no market. Other market keys, including alternates and Yes/No markets, are counted and skipped.

## Which line is recorded

No single bookmaker is verifiably the most accurate, so the importer records the consensus: the point offered by the most bookmakers in the snapshot.

- A bookmaker counts for a player and market only if it offers exactly one Over and one Under, at the same point. Otherwise that entry is quarantined.
- If two points are tied for most bookmakers, no line is recorded. The tie is reported in `no_consensus`.
- Prices are checked to be numbers but are not stored. The store keeps lines only.

## Mapping rules

Matching is exact, never fuzzy.

- **Teams.** Full names must be in `TEAMS`, which holds the nflverse `teams_colors_logos.csv` names for the 32 codes used in 2025–2026. Anything else rejects the response.
- **Game.** Exactly one stored nflverse game must have the same home and away teams, with a kickoff within 12 hours of `commence_time`. The docs say `commence_time` can differ from the official start.
- **Player.** The outcome `description` must equal the name of exactly one player on that game's nflverse roster known at acquisition, after NFKC normalisation, casefolding and whitespace collapsing. Otherwise the name is listed in `unmatched_players` and no line is recorded for it.
  - The same applies when two spellings resolve to one player.
  - Suffix or nickname differences, such as "Jr.", are therefore not matched. A verified alias table would be a separate change.

## Timing

- A line becomes visible to replay only at acquisition (the grant time or live retrieval time).
- Freshness uses the oldest market `last_update` among the bookmakers whose valid offers were tallied for that player and market, not the download time. Another market cannot refresh the line. An old line remains recorded for provenance but does not pass the 30-minute qualification gate.
- Older Odds API snapshots without a stored market time are not treated as known usable lines; their original audit and fetch provenance are unchanged.
- A market `last_update` later than the acquisition time rejects the response.
- A game that had started by acquisition rejects the response, so lines are pre-game only.
- A snapshot can be imported once.

`record_event_odds(store, body, acquired_at, source_ref)` is the shared core. The admitted-file path and live fetch share it; each passes its own acquisition time and source reference.

## Choosing which events to fetch

The docs say `GET /v4/sports/americanfootball_nfl/events` uses no quota. It returns each event's `id`, `commence_time`, `home_team` and `away_team`.

`match_events(store, body)` maps a saved events list to stored nflverse games using the same rules as odds import: exact team names, same home and away, kickoff within 12 hours. It writes nothing.

| Result field | What it holds |
|---|---|
| `matched` | (event ID, game ID, kickoff) for each event, sorted by kickoff |
| `unmatched` | Events with no unique stored game |
| `quarantined` | Events with unknown team names, such as Pro Bowl entries |

The whole list is refused when:
- its structure is malformed;
- an event ID is invalid or repeated;
- two events map to the same game.

## Live fetch (#101)

`fetch_events(...)` and `fetch_props(...)` run through the shared dispatch gate (`ingest._dispatch`). That gate checks, in order:
1. session and profile access, including the operation being on the profile;
2. provider preflight;
3. a credential bound to the exact host and path;
4. pacing;
5. atomic quota reservation.

No request runs unless all five pass. There is no fallback to another account.

**Profile:** only free-tier `the_odds_api` profiles are accepted.

**Operations and credential binding paths:**

| Operation | Binding path | Units reserved |
|---|---|---|
| `odds.nfl.events` | `/v4/sports/americanfootball_nfl/events` | 1 (the docs say the call is free; 1 is a conservative reservation) |
| `odds.nfl.player_props` | `/v4/sports/americanfootball_nfl/events/{id}/odds` | markets × regions, the documented upper bound |

**Credential bindings:** a binding path may contain whole `{id}` segments. Each matches one segment of 1–64 lowercase letters or digits, and every other part must match exactly. The key is sent in the `x-api-key` header from a `SPORTSODDS_SECRET_*` server environment variable, never in the URL or the repository.

**Request:** `regions=us`, only markets from the mapped table, `oddsFormat=american`.

**Recording:** lines are recorded by `record_event_odds` at the retrieval time. A response for a different event, or one the importer refuses, records nothing. Its reserved units stay spent.

**Operator command (`sportsodds/odds_live.py`).** It provisions the free-tier pilot the same way every time and then runs one step. Provisioning is idempotent and keeps units already reserved this month, so re-running never refills the quota.

| Item | Value |
|---|---|
| Profile / session | `odds-api-free` / `odds-api-pilot`, tenant `owner`, free tier, both operations |
| Credential | `SPORTSODDS_SECRET_ODDS_API_KEY`, sent as `x-api-key`; never printed, logged or stored |
| Quota | 500 units per UTC calendar month (`--monthly-limit` may lower it, never raise it) |
| Pacing | 10 requests a minute, our own conservative limit |
| Markets | the six from the 2026-12-15 decision |

```sh
python -m sportsodds.odds_live check  [--db PATH]          # no network: key set? budget
python -m sportsodds.odds_live events --db PATH --pacing-db PATH
python -m sportsodds.odds_live props  --db PATH --pacing-db PATH --event ID --yes
python -m sportsodds.odds_live window --db PATH --pacing-db PATH [--minutes 30] --yes
```

`window` is one timer tick. It reads stored kickoffs first and makes no call unless an NFL game starts within `--minutes` (default 30, the line-age gate). Then it calls the events list once, fetches props for each in-window game, and records nothing twice: an event with a recorded props snapshot in the last `--minutes` is skipped, and when every in-window game already has one, the events list is not called either. Budget: one events unit per kickoff slot plus six per game, about 450 units for a 71-game month.

`events` costs no provider credits (one local unit) and lists matched event IDs. Events match only games already imported from nflverse. `props` reserves six units per event and refuses without `--yes`. The local month may not line up with the provider's billing reset, so the provider's own count can run out first; that shows as an `http_status` outcome and records nothing.

**Key check from GitHub.** The manual workflow `Odds API key check` (`.github/workflows/odds-live-check.yml`) runs `events` on an empty store with the `ODDS_API_KEY` repository secret. It proves the key and endpoint work without the key leaving GitHub, costs no provider credits, and matches no games.

**Live use still needs:**
- the owner's free key, added by the owner as the `ODDS_API_KEY` repository secret and/or as `SPORTSODDS_SECRET_ODDS_API_KEY` on the machine that runs the research store;
- an nflverse schedule and rosters in that store, so events and players can match. `python -m sportsodds.nflverse_refresh --db PATH` downloads and imports both (see [NFLVERSE_SCHEDULE.md](NFLVERSE_SCHEDULE.md#operator-refresh)); run it before `events`, and again before `props` so rosters are fresh;
- the timers switched on by the owner on the machine that runs the store. `deploy/systemd/install.sh` installs two systemd user timers: `window` every 10 minutes and `nflverse_refresh` at 07:00 and 11:00 local time. It creates `~/.config/sportsodds/odds.env` (mode 600). Run in a terminal, it asks for the key without echoing it and saves it only there; press Enter to skip, and re-run the script any time to add or replace it. It also starts one nflverse refresh straight away. Until a key is saved, each tick refuses and calls nothing. A kickoff moved after the schedule was stored (flex scheduling) is refused by the schedule import, so `window` keeps the old time until that conflict is resolved.

## Offline qualification pilot

Run the synthetic integration fixture without a key, network, or Android:

```sh
python -m unittest discover -s tests -p test_nfl_pipeline.py
```

It imports a schedule, 16 weekly stat rows, an independent coverage
manifest, a roster, an injury report and saved consensus lines. The
strict pre-game report refuses the candidate without qualifying news,
then accepts it after a separately granted and timely offline review.
It still refuses a review only published after cutoff or a stale market
timestamp even when that line was downloaded recently. The fixture uses
the same strict eligibility gates as stored mobile research, not the
historical outcome-only backtest.

This proves the synthetic pipeline, not NFL coverage or live data.
Before a free live pilot, independently verify the eligible-game universe
and data rights, choose the agreed market subset and quota holdback, and
provision only the approved session, profile and key described above.
No live-provider approval or Android build is implied.
