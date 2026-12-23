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
- It does not write to the Store itself; `store_schedule` does that (see below).

## Approved source and IDs (owner decision #82)

- **Source:** the nflverse-data GitHub release `schedules`, asset `games.csv`.
  - Licence: CC BY 4.0. Per the nflreadpy docs, all nflverse data except FTN data is CC BY 4.0, and FTN data is CC BY-SA 4.0.
  - Credit nflverse wherever the data is shown. FTN-derived data is not used.
  - Do not use the `nflverse/nfldata` repository copy: it has no LICENSE file.
  - Each snapshot still needs an operator `ArtifactGrant` with its SHA-256.
- **Store import:** `store_schedule(store, admitted)` writes games under source-scoped IDs:
  - teams: `nflverse:nfl:team:<CODE>`
  - games: `nflverse:nfl:game:<game_id>`
  - season: the season year as text, e.g. `"2026"`
- **How the import behaves:**
  - It is all or nothing.
  - A re-import with identical details is reported as `unchanged`.
  - A stored game with a different season or teams refuses the whole import; nothing is overwritten.
  - A changed kickoff (owner decision 2026-12-22): for a game that had not started by the snapshot's acquisition time and whose new kickoff is still after it, the stored kickoff is updated and the old time, new time, acquisition time and grant are appended to `nflverse_reschedules` (append-only). Any other kickoff change, including one for a game already started, refuses the whole import.
  - Games with an unknown kickoff are skipped and listed.
  - Scores are not stored.
- **Identity:** these IDs are not merged with BALLDONTLIE IDs until a verified crosswalk exists. Relocated franchises keep their historical codes (`OAK` and `LV` stay distinct).
- **Limitation:** the games table holds the current kickoff only; earlier kickoffs of a moved game are in `nflverse_reschedules`.

## Operator refresh

`python -m sportsodds.nflverse_refresh --db PATH [--season YEAR]` (`sportsodds/nflverse_refresh.py`) downloads `schedules/games.csv.gz` and `weekly_rosters/roster_weekly_<season>.csv.gz` from the nflverse-data releases, approves each snapshot by its SHA-256 under decision #82, admits it, and imports it with `store_schedule` and `import_rosters`. The season defaults to the NFL season in progress (March onward is the new season).

- No credentials are sent. The release URL must answer with one redirect to `release-assets.githubusercontent.com` (or `objects.githubusercontent.com`) over HTTPS; that URL is fetched with the bounded transport. Any other answer is refused.
- Each run is a new snapshot at a new acquisition time. Rosters are known only from that time.
- A flexed kickoff for a game not yet played is applied and counted as `kickoffs moved`. Any other disagreement with stored games is refused as a whole; the command reports it and still imports rosters against the stored games. Exit code 1 means a part was refused.
- Real-data check on 2026-12-19: 7,289 games stored; 1,584 pre-game active roster rows recorded; a second run found every game unchanged.

## Not done

- NFL player game stats (rest of B1/B2) are not covered. They need the per-game team, not the player's most recent team.
- A verified crosswalk to other sources' team and game IDs does not exist yet.
