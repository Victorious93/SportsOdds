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

## Limits

- Historical backtests only benefit from snapshots that were actually acquired before each game. A season file downloaded afterwards adds no pre-game evidence for past games, by design.
- The injury report's team is used to find the game. It is not recorded as participation.
