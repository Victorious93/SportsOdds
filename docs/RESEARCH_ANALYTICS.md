# Descriptive research analytics — issue #16

Claude Code handoff for `sportsodds/research.py` (kept in its own file to avoid concurrent edits to HANDOFF.md).

## What it does

All functions take the same input as `history.summarize`: one player, metric and season, the complete eligible-game list including games with no value, nothing at or after the cutoff. Missing values are never counted as zero. Nothing here produces a probability or forecast.

- `margin_profile()`: over the most recent 15 games, how far results landed from the line (mean, median, min, max), the sample standard deviation of the values, and how many results fell within a band (default ±1) of the line. Reports observed/missing counts and whether the window is complete.
- `line_sensitivity()`: 15-game hit counts if the line moved by ±k steps (default ±2 steps of 0.5). `fragile` is true when one step against the pick (higher line for over, lower for under) drops below the 13/15 minimum; it is `None` when the window is incomplete. Ties are not hits.
- `season_aggregate()`: full-season games, observed, missing, total, mean, median, min and max, kept separate from the rolling 15-game window.

The 15-game rule itself (`precision.history_rule`) is unchanged; these are supporting evidence for the research notebook, not extra qualification gates.

## Participation and matchup splits — issue #23

- `Store.record_participations()` records which team a player was on for each game, append-only with provenance. The team must be that game's home or away team, in the same sport; a bad row rejects the whole batch.
- `Store.game_context()` returns, per game, (team, opponent, is_home) as known at a cutoff. Games with nothing recorded by then are left out, never guessed.
- `research.matchup_splits()` splits the most recent 15 games by venue (home/away/unknown) and by opponent team: games, observed, missing, hits vs the line, median margin, and a `small_sample` flag below 5 observed values. Descriptive only; the 15-game rule is unchanged.

Coordination: no BALLDONTLIE entity upserts were added and `balldontlie.py` is untouched. Feeding a provider's per-game team into `record_participations()` is a follow-up for the adapter owner.

## Not included

Pitcher start vs relief roles, anomaly detection, drift and calibration, UI.
