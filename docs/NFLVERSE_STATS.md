# nflverse NFL weekly player stats import (B1 part 2; issue #84)

`sportsodds/nflverse_stats.py` (stdlib only) imports approved snapshots of the
nflverse weekly player stats into the Store. It builds on the schedule import
in [NFLVERSE_SCHEDULE.md](NFLVERSE_SCHEDULE.md).

## Source and licence

- **Asset:** nflverse-data release `stats_player`, asset `stats_player_week_<season>.csv`.
- **Licence:** CC BY 4.0. The nflverse statement covers all data except FTN, which is CC BY-SA 4.0. Approval: owner decision #82, extended in #84.
- **Attribution:** credit nflverse wherever the data is shown. No FTN columns are read.
- **Column names:** taken from the file's own header. The reachable nflreadr dictionary describes the older `player_stats` layout, which had no per-game team.
- **Team columns are checked, not trusted:** each row's `team` and `opponent_team` must match the two teams in its `game_id`. They must also match the stored schedule game.

## Metrics

Integer counts, stored as exact `Decimal`s under these names:

`completions, attempts, passing_yards, passing_tds, passing_interceptions,
carries, rushing_yards, rushing_tds, receptions, targets, receiving_yards,
receiving_tds`

Yards can be negative. Every other column is ignored.

## Parsing (`parse_player_stats`)

These problems **reject the whole file**:
- a missing or duplicate required column;
- a wrong field count or malformed CSV;
- a `game_id` that doesn't match `season` and `week`;
- teams that don't match the `game_id`;
- a `season_type` other than REG or POST;
- a metric value that isn't an integer (`NA`, blank and decimals included);
- an invalid player name;
- a duplicate (player, game) row;
- no attributable rows at all.

Rows whose `player_id` is empty or not a GSIS-style `00-NNNNNNN` are **set aside with a reason** instead. The real 2025 file has 22 such rows, all zero-stat rows.

## Import (`import_player_stats`)

1. `ArtifactAdmission` must allow the bytes. The grant's source must be `nflverse-stats-player` and its purpose `nfl-player-stats`. Nothing is parsed before that.
2. Each game must already be in the Store from `store_schedule`. Its season must match. It must have kicked off before the grant's acquisition time. Its two teams must match the row's.
3. Everything is recorded in one transaction:
   - new players are created as `nflverse:nfl:player:<GSIS id>`;
   - the game-side team is recorded through `record_participations`;
   - the stats are recorded through `record_fetch`.

   Both recordings use the provider `nflverse`, the grant's acquisition time as `retrieved_at`, and a `source_ref` naming the grant, revision and asset.
4. A snapshot (same `source_ref`) is imported at most once. Any refusal records nothing.

A player who has no row for a game has **no observation**. Missing is never zero. Whether a player's eligible-game window is complete is decided by coverage manifests ([MANIFEST_STORE.md](MANIFEST_STORE.md)), not by this import.

**Real-data check (out of repo, nothing committed):**
- the 2025 file: 19,422 rows → 19,400 recorded for 2,024 players, plus 22 set aside;
- every row's teams matched the stored schedule;
- about 2.5 seconds in memory.

## Not done

- A crosswalk to BALLDONTLIE or other sources' player IDs.
- Stat corrections: a later snapshot appends a new fetch, and point-in-time reads pick the latest known value, but corrections are not diffed or audited separately.
- Producing coverage manifests from this data.
