# nflverse NFL injury reports import (B1 part 3; issue #89)

`sportsodds/nflverse_injuries.py` (stdlib only) records official NFL game-status reports as availability evidence. Under owner decision #73, `out`, `doubtful` and `questionable` fail qualification.

## Source and licence

- **Asset:** nflverse-data release `injuries`, asset `injuries_<season>.csv`.
- **Licence:** CC BY 4.0 (nflverse: all data except FTN). Credit nflverse wherever the data is shown.
- **Format:** the nflreadr injuries dictionary (`data-raw/dictionary_injuries.csv`) and the file header.
  - The dictionary lists `date_modified`, but the 2025 file doesn't carry it. It is neither required nor used.

## Rules

- **Status:** only `report_status` (the game designation) is read.
  - Out → `out`, Doubtful → `doubtful`, Questionable → `questionable`.
  - A blank status means the player is on the practice report only. Those rows are counted as `no_game_status` and skipped. They are **never** turned into `available`.
  - Any other status value rejects the file.
- **Rejecting the whole file:**
  - schema drift or a wrong field count;
  - an invalid season, week, season type or team;
  - an invalid player name or injury text;
  - a duplicate player/week report.
- **Set aside with a reason:** a row whose player ID isn't GSIS-style.
- **Matching the game:** each report maps to the team's stored nflverse game for that season and week (from `store_schedule`). If there isn't exactly one, the import is rejected.
- **Timing:** reports are pre-game evidence.
  - A report whose game had kicked off by the grant's acquisition time is skipped and counted (`after_kickoff`).
  - Everything recorded is timestamped at the acquisition time. Nothing is backdated to the report date.
- **Recording:**
  - Players are created as `nflverse:nfl:player:<GSIS>` if new.
  - Reports go through `Store.record_availability` (provider `nflverse`). The primary injury is kept as display-only text.
  - Each snapshot is imported at most once.
  - Any refusal records nothing.
  - If no report was pre-game, nothing is recorded and `fetch_id` is `None`.

**Real-data check (out of repo; nothing committed):** I used the 2025 file with a test acquisition time of 2025-12-30.
- 306 pre-game reports were recorded: 146 out, 150 questionable, 10 doubtful.
- 2,479 reports for games already played were skipped.
- 3,283 practice-only rows were skipped.
- Every row matched exactly one scheduled game.

## Derived `available` (owner decision #94)

Official reports list only injured players. When an injury snapshot is imported, it also records `available` for a player in a game only when all four conditions hold:

1. The player's latest nflverse **weekly roster** participation for the game is `ACT` on that team, and that roster was **retrieved by this snapshot's acquisition time**. Rosters must be imported first; participation from other sources is not used.
2. The snapshot has **at least one row** for that team and week, meaning the team's report was captured.
3. The player is **not listed** there as Out, Doubtful or Questionable. A practice-only listing still counts as not designated.
4. The game has **not started** at the acquisition time.

**Recording:** the derived rows get their own fetch. Its `source_ref` is the snapshot's plus `:derived-available`, and its reason is `derived: active roster, not on captured injury report`. Rows are timestamped at the acquisition time.

**Fail closed:**
- A team-week is skipped whenever any game-status row in it has an unreadable player ID.
- Anything missing leaves the check unmet.
- A later snapshot that lists the player overrides the derived status, because the latest report wins.

**Real-data check (out of repo):** 2025 rosters were acquired on 2025-12-29 and injuries on 2025-12-30. The import recorded 306 listed statuses plus 2,792 derived `available`.

## Limits

- Historical backtests only benefit from snapshots that were actually acquired before each game. A season file downloaded afterwards adds no pre-game evidence for past games, by design.
- The injury report's team is used to find the game. It is not recorded as participation.
