"""Chronological backtest of the 15-game rule with immutable evaluation records.

For one past (player, game, metric, direction) it rebuilds only what was
known at ``cutoff``: games scheduled before the cutoff, values and lines
retrieved by the cutoff. It applies the same history rule and line-age limit
as live qualification, then grades against the result recorded by
``evaluated_at``.

Limits, stated in every record and summary:
- Context checks are replayed from stored evidence (see context.py) when it
  was retrieved by the cutoff and is no older than ``max_check_age``:
  ``context_checks`` is ``"replayed"`` (all four), ``"partial:<names>"``
  or ``"not_replayed"``. An ``out``/``doubtful`` report fails the rule.
  Missing context does not fail a record; the label shows what was covered.
- ``trend_flags`` records the descriptive flags from ``trends.trend_flags``
  on the same history and line. They never change ``passed``.
- Results are historical counts. They are not calibrated probabilities and
  must not be presented as a likelihood of future outcomes.
- Every evaluated candidate is recorded, passed or not, so selection bias
  stays visible; callers should evaluate a predefined candidate list rather
  than choose candidates after seeing results.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from .history import summarize
from .context import context_checks
from .precision import REQUIRED_CHECKS, Direction, history_rule
from .store import Store
from .trends import trend_flags

CONTEXT_NOT_REPLAYED = "not_replayed"
CONTEXT_PARTIAL = "partial:injury,availability"  # example of a partial label
CONTEXT_REPLAYED = "replayed"


@dataclass(frozen=True)
class Evaluation:
    evaluation_id: int
    passed: bool
    result: str  # hit | miss | push | void | pending | no_line
    reasons: tuple[str, ...]


def _grade(actual, line, direction: Direction) -> str:
    if actual is None:
        return "void"  # recorded with no value, e.g. did not play
    if actual == line:
        return "push"
    over = actual > line
    return "hit" if over == (direction is Direction.OVER) else "miss"


def evaluate(store: Store, run_id: str, player_id: str, game_id: str, metric: str,
             direction: Direction, cutoff: datetime, evaluated_at: datetime,
             max_line_age: timedelta = timedelta(minutes=30),
             max_check_age: timedelta = timedelta(hours=2)) -> Evaluation:
    if not run_id:
        raise ValueError("run_id required")
    if not isinstance(direction, Direction):
        raise ValueError("direction must be a Direction")
    if cutoff.utcoffset() is None or evaluated_at.utcoffset() is None:
        raise ValueError("timezone-aware cutoff and evaluated_at required")
    game = store.game(game_id)
    if game is None:
        raise ValueError(f"unknown game {game_id}")
    sport, season, scheduled_at = game
    if cutoff >= scheduled_at:
        raise ValueError("cutoff must be before the game starts (no look-ahead)")
    if evaluated_at < cutoff:
        raise ValueError("evaluated_at must not precede cutoff")

    reasons: list[str] = []
    line_row = store.latest_line(player_id, game_id, metric, cutoff)
    line = line_fetch = None
    if line_row is None:
        reasons.append("no line known at cutoff")
    else:
        line, observed_at, line_fetch = line_row
        if cutoff - observed_at > max_line_age:
            reasons.append("stale line at cutoff")

    hits = tier = None
    flags: tuple[str, ...] = ()
    if line is not None:
        history = [o for o, _ in store.observations(player_id, metric, season, cutoff)]
        rule = history_rule(summarize(sport, history, line, cutoff), direction)
        hits, tier = rule.hits, rule.tier
        reasons.extend(rule.reasons)
        flags = trend_flags(sport, history, line, direction, cutoff).flags
    evidence = context_checks(store, player_id, game_id, cutoff)
    if evidence.availability_status in ("out", "doubtful"):
        reasons.append(f"player reported {evidence.availability_status}")
    covered = evidence.covered(cutoff, max_check_age)
    if len(covered) == len(REQUIRED_CHECKS):
        context_label = CONTEXT_REPLAYED
    else:
        context_label = "partial:" + ",".join(covered) if covered else CONTEXT_NOT_REPLAYED
    passed = not reasons

    actual = result_fetch = None
    if line is None:
        result = "no_line"
    else:
        outcome = store.latest_value(player_id, game_id, metric, evaluated_at)
        if outcome is None:
            result = "pending"
        else:
            actual, result_fetch = outcome
            result = _grade(actual, line, direction)

    evaluation_id = store.add_evaluation({
        "run_id": run_id, "player_id": player_id, "game_id": game_id, "metric": metric,
        "direction": direction.value, "cutoff": cutoff, "evaluated_at": evaluated_at,
        "line": None if line is None else str(line), "line_fetch_id": line_fetch,
        "passed": int(passed), "tier": None if tier is None else tier.value, "hits": hits,
        "reasons": "\n".join(reasons), "result": result,
        "actual": None if actual is None else str(actual), "result_fetch_id": result_fetch,
        "context_checks": context_label, "trend_flags": ",".join(flags),
    })
    return Evaluation(evaluation_id, passed, result, tuple(reasons))


@dataclass(frozen=True)
class UniverseRun:
    run_id: str
    evaluated: int           # records written (two directions per included line)
    excluded_late_line: int  # (player, game) pairs whose line was first seen after the cutoff


def run_universe(store: Store, run_id: str, sport, metric: str, start: datetime, end: datetime,
                 lead: timedelta, evaluated_at: datetime,
                 max_line_age: timedelta = timedelta(minutes=30),
                 max_check_age: timedelta = timedelta(hours=2)) -> UniverseRun:
    """Evaluate every line known at its cutoff, both directions; nothing hand-picked.

    For each ``sport`` game scheduled in [start, end), cutoff = start - ``lead``.
    Every (player, game) whose ``metric`` line was retrieved by that cutoff is
    evaluated OVER and UNDER, in a fixed order. Lines first seen later are only
    counted. A run ID that already has records is refused, so a run cannot be
    topped up selectively after results are seen.
    """
    if not run_id:
        raise ValueError("run_id required")
    if lead <= timedelta(0):
        raise ValueError("lead must be positive")
    universe = store.line_universe(sport, metric, start, end)  # validates start/end
    if evaluated_at.utcoffset() is None or evaluated_at < end - lead:
        raise ValueError("timezone-aware evaluated_at no earlier than every cutoff required")
    evaluated = late = 0
    with store._tx():  # all records or none
        if store.evaluations(run_id):
            raise ValueError("run_id already has records; use a new run ID")
        for player_id, game_id, scheduled_at, first_seen in universe:
            cutoff = scheduled_at - lead
            if first_seen > cutoff:
                late += 1
                continue
            for direction in (Direction.OVER, Direction.UNDER):
                evaluate(store, run_id, player_id, game_id, metric, direction, cutoff,
                         evaluated_at, max_line_age, max_check_age)
                evaluated += 1
    return UniverseRun(run_id, evaluated, late)


@dataclass(frozen=True)
class RunSummary:
    run_id: str
    evaluated: int
    passed: int
    results_passed: dict[str, int]  # result -> count, passed candidates only
    results_all: dict[str, int]     # result -> count, every candidate
    context_checks: str = CONTEXT_NOT_REPLAYED  # or "replayed", "partial:...", or "mixed"
    note: str = "Historical counts only; not a calibrated probability."


def summarize_run(store: Store, run_id: str) -> RunSummary:
    rows = store.evaluations(run_id)
    passed = [r for r in rows if r["passed"]]
    kinds = {r["context_checks"] for r in rows}
    context = kinds.pop() if len(kinds) == 1 else ("mixed" if kinds else CONTEXT_NOT_REPLAYED)
    return RunSummary(run_id, len(rows), len(passed),
                      dict(Counter(r["result"] for r in passed)),
                      dict(Counter(r["result"] for r in rows)), context)
