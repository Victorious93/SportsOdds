# nflverse NFL weekly rosters import (B1 part 4; issue #91)

`sportsodds/nflverse_rosters.py` (stdlib only) records each active player's team for an upcoming game. That team is the pre-game evidence for the `matchup` context check.

## Source and licence

- **Asset:** nflverse-data release `weekly_rosters`, asset `roster_weekly_<season>.csv`.
- **Licence:** CC BY 4.0 (nflverse: all data except FTN). Credit nflverse wherever the data is shown.
- **Format:** the nflreadr rosters dictionary plus the file header.

## Rules

- **Only `ACT` rows are used.** The dictionary describes `status` only loosely ("Active, Inactive, Injured Reserve, Practice Squad etc").
  - Every other code (`DEV`, `RES`, `INA`, `CUT`, …) is counted in `skipped_status` and ignored.
  - **No roster status is read as availability**: not `out`, and not `available`.
- **Matching the game:** an `ACT` row maps to its team's single stored nflverse game for that season and week, from `store_schedule`. If there is no such game, or more than one, the file is rejected.
- **Recording:**
  - Only games not yet started at the grant's acquisition time are recorded.
  - They are recorded as participation (`record_participations`, provider `nflverse`), timestamped at that acquisition time.
  - Games that had already started are counted in `after_kickoff`.
- **Rejecting the whole file:**
  - schema drift or a wrong field count;
  - an invalid season, week, game type, team or status code;
  - an invalid player name.
- **Set aside with a reason:**
  - rows whose player ID isn't GSIS-style;
  - every copy of a player listed more than once in the same week.
- **Imports:** each snapshot is imported once. Admission comes first. Any refusal records nothing.

**Real-data check (out of repo; nothing committed):** I used the 2025 file with a test acquisition time of 2025-12-30.
- 2,880 pre-game active rows were recorded.
- 24,497 active rows for games already played were skipped.
- Every active row matched exactly one scheduled game.
- 29 rows with no player ID were set aside. They were also the file's only duplicates.

## Limit

This gives the `matchup` check only. The `injury` and `availability` checks still need an availability report for that player and game. NFL injury reports list only injured players, so a healthy player has no such report. See the open owner question in [HANDOFF.md](HANDOFF.md).
