# Watchlists and material-change alerts — issue #31

Claude Code handoff for `sportsodds/alerts.py` and the watchlist methods in `sportsodds/store.py` (own file to avoid concurrent HANDOFF.md edits).

## Watchlists

`Store.add_watch(tenant, player, game, metric, direction, created_at)` adds a watch; player and game must exist in the same sport. `remove_watch()` removes it permanently and only for the owning tenant. Watches are never deleted: the database refuses deletes and any update other than setting `removed_at` once, so the watch history stays auditable. `active_watches(tenant, as_of)` lists what was active at a time.

## Material changes

`alerts.material_changes(store, watch_id, tenant, since, until, line_move=0.5)` compares what was known at `since` with what is known at `until`:

| Kind | Meaning |
|---|---|
| line_first_seen | a pre-game line became known |
| line_moved | the pre-game line changed by at least `line_move` |
| rule_changed | the 15-game rule flipped pass ↔ fail (new line or corrected stats) |
| result_recorded / result_corrected | the game's result appeared / changed |
| role_recorded / role_changed | MLB start/relief role appeared / changed |
| team_recorded / team_changed | the player's team for the game appeared / changed |
| availability_recorded / availability_changed | an injury/availability status appeared / changed (issue #34) |
| news_item_added | an attributed news item was retrieved in the window; after = `headline \| url` (issue #38) |

Pre-game state uses min(time, game start), so in-game lines and the watched game never feed the 15-game rule. A watch not active at `until` returns no changes. Output is values only, never probabilities.

## Not included

Delivering alerts (push, email, Firebase), scheduling periodic checks (could use the worker queue), UI.
