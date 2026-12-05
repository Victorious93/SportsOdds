# Descriptive research analytics — issue #16

Claude Code handoff for `sportsodds/research.py` (kept in its own file to avoid concurrent edits to HANDOFF.md).

## What it does

All functions take the same input as `history.summarize`: one player, metric and season, the complete eligible-game list including games with no value, nothing at or after the cutoff. Missing values are never counted as zero. Nothing here produces a probability or forecast.

- `margin_profile()`: over the most recent 15 games, how far results landed from the line (mean, median, min, max), the sample standard deviation of the values, and how many results fell within a band (default ±1) of the line. Reports observed/missing counts and whether the window is complete.
- `line_sensitivity()`: 15-game hit counts if the line moved by ±k steps (default ±2 steps of 0.5). `fragile` is true when one step against the pick (higher line for over, lower for under) drops below the 13/15 minimum; it is `None` when the window is incomplete. Ties are not hits.
- `season_aggregate()`: full-season games, observed, missing, total, mean, median, min and max, kept separate from the rolling 15-game window.

The 15-game rule itself (`precision.history_rule`) is unchanged; these are supporting evidence for the research notebook, not extra qualification gates.

## Not included

Opponent/home-away splits (need a per-game player-team mapping in the store), anomaly detection, drift and calibration, UI. Next candidates in this lane: per-game team/opponent mapping and matchup splits; first provider parser once its docs and terms can be reviewed (BALLDONTLIE chosen for NBA; docs host not reachable from the current environment).
