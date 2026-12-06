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
  or ``"not_replayed"``. An ``out``/``doubtful``/``questionable`` report fails the rule;
  so do the trend flags in ``precision.FAILING_TREND_FLAGS`` (owner decision #73).
  Missing context does not fail a record; the label shows what was covered.
- Strict coverage (issue #71): with a ``manifest`` (``evaluate``) or a
  ``manifest_at`` function (``run_universe``) the 15-game history comes from
  ``covered_research`` coverage instead of raw stored observations.
  Incomplete coverage, or no manifest known at the cutoff, fails the record
  with the reasons. ``coverage`` is ``not_checked``, ``verified`` or
  ``unverified: <reasons>``. The manifest must contain only what was known
  at the cutoff; supplying a later one would be look-ahead.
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
from .covered_research import covered_research
from .eligibility import CoverageManifest
from .precision import (REQUIRED_CHECKS, UNAVAILABLE_STATUSES, Direction, history_rule,
                        trend_reasons)
from .store import Store
from .trends import trend_flags

CONTEXT_NOT_REPLAYED = "not_replayed"
CONTEXT_PARTIAL = "partial:injury,availability"  # example of a partial label
CONTEXT_REPLAYED = "replayed"
COVERAGE_NOT_CHECKED = "not_checked"
COVERAGE_VERIFIED = "verified"
_NO_MANIFEST = object()  # run_universe: strict mode with no manifest known at cutoff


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
             max_check_age: timedelta = timedelta(hours=2),
             manifest: CoverageManifest | None = None) -> Evaluation:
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
    coverage = COVERAGE_NOT_CHECKED
    history = None
    if manifest is _NO_MANIFEST:
        coverage = "unverified: no coverage manifest known at cutoff"
        reasons.append("no coverage manifest known at cutoff")
    elif manifest is not None:
        covered = covered_research(store, player_id, game_id, metric, direction, cutoff,
                                   manifest, scope=manifest.scope)
        if covered.coverage.complete:
            coverage = COVERAGE_VERIFIED
            history = list(covered.coverage.observations)
        else:
            coverage = "unverified: " + "; ".join(covered.coverage.reasons)
            reasons.extend(covered.coverage.reasons)
    elif line is not None:
        history = [o for o, _ in store.observations(player_id, metric, season, cutoff)]
    if line is not None and history is not None:
        rule = history_rule(summarize(sport, history, line, cutoff), direction)
        hits, tier = rule.hits, rule.tier
        reasons.extend(rule.reasons)
        flags = trend_flags(sport, history, line, direction, cutoff).flags
        if rule.passed:
            reasons.extend(trend_reasons(flags))
    evidence = context_checks(store, player_id, game_id, cutoff)
    if evidence.availability_status in UNAVAILABLE_STATUSES:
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
        "context_checks": context_label, "trend_flags": ",".join(flags), "coverage": coverage,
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
                 max_check_age: timedelta = timedelta(hours=2),
                 manifest_at=None) -> UniverseRun:
    """Evaluate every line known at its cutoff, both directions; nothing hand-picked.

    For each ``sport`` game scheduled in [start, end), cutoff = start - ``lead``.
    Every (player, game) whose ``metric`` line was retrieved by that cutoff is
    evaluated OVER and UNDER, in a fixed order. Lines first seen later are only
    counted. A run ID that already has records is refused, so a run cannot be
    topped up selectively after results are seen.

    ``manifest_at(player_id, season, cutoff)`` enables strict coverage: it
    must return the CoverageManifest known at ``cutoff`` or None.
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
            manifest = None
            if manifest_at is not None:
                manifest = manifest_at(player_id, store.game(game_id)[1], cutoff) or _NO_MANIFEST
            for direction in (Direction.OVER, Direction.UNDER):
                evaluate(store, run_id, player_id, game_id, metric, direction, cutoff,
                         evaluated_at, max_line_age, max_check_age, manifest)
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
