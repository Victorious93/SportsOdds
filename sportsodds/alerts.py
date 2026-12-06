"""Deterministic material-change detection for watched items. No delivery.

For one watch, compare what was known at ``since`` with what is known at
``until`` and report what changed. Pre-game state (line and the 15-game
rule) is evaluated at min(time, game start), so live in-game lines and the
watched game itself never feed the rule. Results are reported as recorded
values, never as probabilities. Sending notifications is out of scope.
"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .history import summarize
from .precision import Direction, history_rule
from .store import Store


@dataclass(frozen=True)
class Change:
    kind: str     # line_first_seen | line_moved | rule_changed | result_recorded |
                  # result_corrected | role_recorded | role_changed | team_recorded |
                  # team_changed | availability_recorded | availability_changed |
                  # news_item_added (after = "headline | url")
    before: str | None
    after: str | None


@dataclass(frozen=True)
class _State:
    line: Decimal | None
    rule_passed: bool | None
    result: tuple | None  # (value or None,) once a result is recorded
    role: str | None
    team: str | None
    availability: str | None


def _s(v) -> str | None:
    return None if v is None else str(v)


def _state(store: Store, w: dict, at: datetime) -> _State:
    sport, season, start = store.game(w["game_id"])
    pre = min(at, start)
    line_row = store.latest_line(w["player_id"], w["game_id"], w["metric"], pre)
    line = None if line_row is None else line_row[0]
    passed = None
    if line is not None:
        history = [o for o, _ in store.observations(w["player_id"], w["metric"], season, pre)]
        passed = history_rule(summarize(sport, history, line, pre), Direction(w["direction"])).passed
    outcome = store.latest_value(w["player_id"], w["game_id"], w["metric"], at)
    ctx = store.game_context(w["player_id"], [w["game_id"]], at).get(w["game_id"])
    avail = store.latest_availability(w["player_id"], w["game_id"], at)
    return _State(line, passed, None if outcome is None else (outcome[0],),
                  store.pitching_role(w["player_id"], w["game_id"], at),
                  None if ctx is None else ctx[0],
                  None if avail is None else avail[0])


def material_changes(store: Store, watch_id: int, tenant_id: str, since: datetime,
                     until: datetime, line_move: Decimal = Decimal("0.5")) -> list[Change]:
    """Changes for one active watch between ``since`` and ``until``.

    A line move counts when the absolute change is at least ``line_move``.
    Returns [] if the watch was not active at ``until``.
    """
    if since.utcoffset() is None or until.utcoffset() is None or until <= since:
        raise ValueError("timezone-aware since < until required")
    if not line_move.is_finite() or line_move <= 0:
        raise ValueError("line_move must be a positive finite Decimal")
    w = store.watch(watch_id, tenant_id)
    if w is None:
        raise ValueError("no watch with that ID for this tenant")
    if w["created_at"] > until or (w["removed_at"] is not None and w["removed_at"] <= until):
        return []
    a, b = _state(store, w, since), _state(store, w, until)
    out: list[Change] = []
    if a.line is None and b.line is not None:
        out.append(Change("line_first_seen", None, _s(b.line)))
    elif a.line is not None and b.line is not None and abs(b.line - a.line) >= line_move:
        out.append(Change("line_moved", _s(a.line), _s(b.line)))
    if a.rule_passed is not None and b.rule_passed is not None and a.rule_passed != b.rule_passed:
        out.append(Change("rule_changed", "pass" if a.rule_passed else "fail",
                          "pass" if b.rule_passed else "fail"))
    if a.result is None and b.result is not None:
        out.append(Change("result_recorded", None, _s(b.result[0])))
    elif a.result is not None and b.result is not None and a.result != b.result:
        out.append(Change("result_corrected", _s(a.result[0]), _s(b.result[0])))
    for kind, x, y in (("role", a.role, b.role), ("team", a.team, b.team),
                       ("availability", a.availability, b.availability)):
        if x is None and y is not None:
            out.append(Change(f"{kind}_recorded", None, y))
        elif x is not None and y is not None and x != y:
            out.append(Change(f"{kind}_changed", x, y))
    for headline, url, _, _ in reversed(store.news_items(w["player_id"], until, since)):
        out.append(Change("news_item_added", None, f"{headline} | {url}"))
    return out
