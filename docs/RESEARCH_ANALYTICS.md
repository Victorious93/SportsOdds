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

## Hit-rate views (L5, L10, L15, season, head-to-head)

These descriptive counts use only stored rows. A filled window is not proof that all appearances are present, and an absent row does not prove a game was not played. The view reports `participation_coverage_verified: false`; it cannot satisfy or replace coverage-verified qualification. `hit_rates.py`:

- `hit_rates()` counts hits, misses, pushes and missing values against one line for the newest 5, 10 and 15 stored current-season rows, all stored rows for the current season, and optionally head-to-head games against one opponent (newest 15 meetings). Over hits above the line, under hits below it; a value on the line is a push; a missing value is never a hit or a miss. Input checks are the same as `history.summarize()`.
- `stored_hit_rates()` builds the view for one player, metric and upcoming game at a cutoff: the latest line known then, the opponent from `Store.game_context()` for the target game, and meetings from the current season plus one earlier season by default (`prior_seasons`, 0 to 3; "2026" → "2025", "2026-27" → "2025-26"). With no eligible line, the view has no rates. If the known market line is stale, only its timestamp and fetch ID are retained; a recent retrieval does not refresh it. With no known opponent, head-to-head is left out and a note says so. Past games with no known opponent are left out of head-to-head and counted in a note, never guessed.
- Every view lists the fetch IDs it read, flags a sample under 5 counted games, and says when a window is short ("only 3 of 10 stored game rows"). No percentages or probabilities are produced. These views are descriptive and do not change the 15-game rule.
- The owner can read a view over the mobile API with `GET /v1/hit-rates` ([MOBILE_RESEARCH_API.md](MOBILE_RESEARCH_API.md#stored-hit-rates)).

## MLB pitcher starts vs relief — issue #28

- `Store.record_pitching_roles()` records each MLB pitching appearance as `start` or `relief`, append-only with provenance; non-MLB players/games and unknown roles reject the whole batch.
- `Store.observations_by_role()` returns observations only from games whose role, as known at the cutoff, matches, plus the newest-first list of games with no role known yet. Callers must treat a non-empty unknown list as an incomplete sample rather than mixing starts and relief or silently shrinking the window. A later fetch corrects an earlier role.
- The 15-game rule is unchanged; run it on the starts-only (or relief-only) list.

Coordination: `balldontlie.py` and other ChatGPT paths untouched. Mapping a provider's `games_started` into roles is a follow-up for the adapter owner.

## Injury and availability — issue #34

- `Store.record_availability()` stores (player, game, status, reason) reports append-only with provenance. Status is one of `available`, `questionable`, `doubtful`, `out`, `unknown`; `reason` is optional untrusted text (single line, ≤ 200 characters) kept for display only.
- `availability.availability_check()` returns the latest report known at a time. Its `check_times()` supplies the `injury` and `availability` timestamps for `Candidate.checks_verified_at`; `matchup` and `news` still need their own verification.
- `Candidate.availability_status` (optional, default `None` so existing callers are unchanged): `out`, `doubtful` or (since owner decision #73) `questionable` fails qualification with reason "player reported …". `available` and `unknown` do not fail on their own.
- Backtests apply the same rule using the report known at the cutoff. (Labels were extended in #38 below; run summaries report `"mixed"` when records differ.)
- Alerts: `availability_recorded` / `availability_changed`.

## News and full context checks — issue #38

- `Store.record_news()` records a news check for one or more players, append-only with provenance, plus any attributed items (player, headline, https URL, published time). A check with no items still counts as a news check. Headlines and URLs are untrusted text kept for display only (single-line headline ≤ 300 characters; https URL ≤ 2000 characters, no whitespace; published time not after retrieval). Nothing is recorded if any row is invalid.
- `context.context_checks()` derives all four required checks from stored evidence known at a time: `injury` and `availability` from the latest availability report, `matchup` from the latest recorded team for the player in that game, `news` from the latest news check. Missing evidence stays missing; freshness is applied by the caller.
- Backtests now label `context_checks` as `"replayed"` when all four checks have evidence retrieved by the cutoff and no older than `max_check_age` (default 2 hours, same as live), `"partial:<names>"` for a subset, otherwise `"not_replayed"`. Missing context still does not fail a record.
- Alerts: `news_item_added` (after = `headline | url`) for items retrieved in the window, oldest first.
- No news provider or parser exists yet; this only stores and uses what a future adapter records.

## Anomaly and false-trend flags — issue #42

`trends.trend_flags()` reports descriptive flags on the same 15-game window as the rule (ties and missing values are never hits). Owner decision #73 (2026-12-06): `outlier_dependent`, `thin_margin` and `recent_misses` fail `qualify()` and backtest records ("trend flag: …"); `incomplete` is already covered by the 15-game rule. `Candidate.trend_flags` must be supplied; `None` fails closed with "trend flags not checked". Owner decision #79: the thin-margin band is relative to the line, the larger of 0.5 and 10% of the line (`TrendReport.thin_band`), so a 2 on a 1.5 line is not thin; records evaluated earlier keep their stored flags. Thresholds are heuristics with stated defaults, not statistical tests; outputs are counts, never probabilities.

| Flag | Meaning (defaults) |
|---|---|
| `incomplete` | fewer than 15 observed values |
| `outlier_dependent` | a passing window falls below 13 hits once outlier hits are removed; outlier = more than 3 scaled MADs from the window median (none when the MAD is 0) |
| `thin_margin` | a passing window falls below 13 hits once thin hits are removed; a hit is thin when it clears the line by less than max(0.5, 10% of the line) |
| `recent_misses` | 2+ non-hits (misses, ties, missing) in the most recent 5 games |

The report also gives the outlier game IDs and the counts behind each flag.

## Calibration and drift breakdown — issue #45

`calibration.breakdown(store, run_id, by)` groups a backtest run's evaluation records and reports counts only:

- `by="tier"`: `preferred`, `minimum` (passed records) and `failed` (did not pass), so selection effects stay visible.
- `by="month"`: passed records by the UTC month of the cutoff.
- `by="flag"` (issue #52, regrouped in #73): records that passed the 15-game history rule (`tier` set), per trend flag recorded on the evaluation, plus `none`. A record with several flags is counted in each. Since #73 failing flags fail the record, so this compares flagged and unflagged history passes.

Each bucket has the record count, every result kind (hit, miss, push, void, pending, no_line), `graded` (hit + miss), `outcome_hits`, summed 15-game `window_hits` and `window_games` (15 per record with a line), and `small_sample` (graded < 30, a heuristic). Comparing window hits/games with outcome hits/graded is how calibration and drift are read; neither ratio is a calibrated probability, and no probability or rate field is produced.

## Candidate research report — issue #55

`report.candidate_report(store, player_id, game_id, metric, direction, as_of, role=None)` composes the pieces above into one pre-game report, read as known at `as_of` (which must be before the game starts). It adds no rules.

- Line (value, observed time) and live `qualify()`, using context checks from `context.py` and the stored availability status (same 30-minute line and 2-hour check defaults). `reasons` lists every reason it does not qualify.
- 15-game windows, trend flags, margin profile, line sensitivity, venue/opponent splits and the full-season aggregate.
- MLB `role` (`start` / `relief`) uses role-filtered history. Games with no role known are listed in `unknown_role_games`, and the report does not qualify while any remain.
- With no line known, the report still gives context and season figures, with `qualification = None` and the reason "no line known".
- `source_fetch_ids` lists every fetch behind the observations and line used. Counts and recorded values only; `note` states it is not a calibrated probability.

## Selection-bias-free backtest runs — issue #58

`backtest.run_universe(store, run_id, sport, metric, start, end, lead, evaluated_at)` evaluates, instead of a hand-picked list, every (player, game) whose `metric` line was known by its cutoff (game start minus `lead`), for games scheduled in [start, end), in both directions and in a fixed order.

- Lines first seen after the cutoff are counted in `excluded_late_line`, so the selection itself uses no look-ahead.
- A run ID that already has records is refused, so a run cannot be topped up after results are seen. The run is written in one transaction: all records or none.
- Same rule, grades and append-only records as `evaluate()`; use `summarize_run` and `calibration.breakdown` on the result. Counts only.
- `Store.line_universe()` is the read-only query behind it.

## Dependence evidence and comparisons — issue #60

- `comparison.dependence_evidence(store, items, as_of)` lists, for each pair of 2–3 (player, game) items, the links known at `as_of`: `same_player`, `same_game`, `same_date` (UTC), `same_team`, `faces_other_team` (one player's team is the other's opponent), `same_opponent`. When a team is not recorded, the pair gets `team_unknown`, never a guess. No coefficient or probability is estimated.
- `comparison.compare(store, reports, correlation_reviewed, size=2)` takes `candidate_report` results made at one `as_of` and returns `precision.build_comparison`'s result plus the evidence. With no comparison it gives reasons: no line, does not qualify, shared player/game, or review not attested. The evidence informs the caller's correlation review; it never replaces the attestation. Rules are unchanged.
- `comparison.strict_compare(store, results, correlation_reviewed, size=2)` (issue #69) is the coverage-verified variant. It takes only `covered_research()` results (ChatGPT, #63) and refuses any item whose eligible-game coverage is incomplete, passing the coverage reasons through. Otherwise it uses the same evidence and rule. `compare()` over `candidate_report()` stays available but is not coverage-verified; the two input types cannot be mixed.

## Coverage-verified backtest replay — issue #71 (part 2)

- `backtest.evaluate(..., manifest=...)` takes the 15-game history from `covered_research()` coverage (ChatGPT, #63) instead of raw stored observations. Incomplete coverage fails the record with the coverage reasons. A manifest for a different cutoff, player or season is refused.
- `backtest.run_universe(..., manifest_at=...)` calls `manifest_at(player_id, season, cutoff)` for each candidate. It must return only a manifest known at that cutoff; `None` fails the record with "no coverage manifest known at cutoff". The run is still all-or-nothing.
- Each evaluation records `coverage`: `not_checked` (no strict mode), `verified`, or `unverified: <reasons>`. `calibration.breakdown(by="coverage")` groups every record by those three kinds.
- Point-in-time manifest storage (part 1 of #71) is ChatGPT's. Any function with the `manifest_at` signature can be plugged in.
- `Store._tx()` now nests via a savepoint: an inner failure rolls back only the inner block and still propagates.

## Not included

Statistical significance tests, UI.
