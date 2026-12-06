# nflverse NFL schedule parser (B1, part; issue #76)

`sportsodds/nflverse_schedule.py` parses the nflverse NFL schedule CSV offline
and admits it only through the existing `ArtifactAdmission` gate. It is
standard-library only (`csv`, `zoneinfo`).

## Format source

The published nflreadr schedule dictionary
(`nflverse/nflreadr`, `data-raw/dictionary_schedules.csv`). The column layout
was also checked against the header of the public `nflverse/nfldata`
`data/games.csv`, which carries one column (`ftn`) not in the dictionary. No
nflverse data is committed; tests use synthetic rows.

Columns read: `game_id, season, game_type, week, gameday, gametime,
away_team, away_score, home_team, home_score, location`. Every other column
(betting lines, weather, coaches, other IDs) is ignored. Extra columns are
allowed; a missing or duplicated required column rejects the file.

## Rules (fail closed: one bad row rejects the whole file)

- `game_id` must equal `season_WW_AWAY_HOME`, as the dictionary documents.
- `game_type` is one of `REG, WC, DIV, CON, SB`; `location` is `Home` or `Neutral`.
- `gameday` is `YYYY-MM-DD` in the season year or the next (January playoffs).
- `gametime` is `HH:MM` **Eastern time**, per the dictionary, and is converted
  to UTC with `America/New_York` (daylight saving handled). A time that does
  not exist in Eastern time is rejected. An empty `gametime` (common before
  about 2010) leaves `kickoff` as `None`; it is never guessed.
- A game is `completed` only when both scores are present. Both empty means
  not played; exactly one score rejects the file. Scores are non-negative
  integers.
- Team codes are uppercase 2–3 letters, kept exactly as given. Relocated
  franchises (e.g. `OAK`/`LV`) are **not** merged.
- Duplicate `game_id` rejects the file. Limits: 8 MiB and 20,000 rows.

## Admission-gated import

`import_schedule(admission, tenant, session, grant_id, body, as_of=...)`:

- Nothing is parsed unless admission allows it. Admission checks tenant,
  session, approval, revocation, cutoff, size and SHA-256.
- The grant must use source `nflverse-schedules` and purpose `nfl-schedule`.
- A completed game dated at or after the acquisition time rejects the file,
  because a result cannot be known before the game is played.
- The import returns parsed games, plus the grant, audit ID, revision,
  licence and `known_at` (the cutoff, never backdated).
- It **does not write to the Store**.

## Not done; owner decisions needed

- **Data licence.** The `nflverse-data` repository is CC BY 4.0. The `nfldata`
  repository that holds `games.csv` has no LICENSE file. An operator must
  confirm which asset and licence a grant covers before approving a real
  snapshot. The importer records the grant's licence; it does not decide it.
- **Store import.** This needs a verified crosswalk from nflverse team codes
  to canonical team IDs, with point-in-time history for relocations. Player
  stats need the per-game team, not a player's most recent team.
- NFL player game stats (rest of B1/B2) are not covered.
