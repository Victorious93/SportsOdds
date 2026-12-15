"""Precision Engine: deterministic research qualification. Not a forecast.

Output is historical frequency against a line. It is not a calibrated
probability and must not be presented as one.

Lookback (owner decision, 2026-12-05): NBA, NFL and MLB all use the same
rule on the most recent 15 eligible games; there are no longer windows.

Owner decision, 2026-12-06 (issue #73): a ``questionable`` status and the
trend flags in ``FAILING_TREND_FLAGS`` (see trends.py) fail qualification.
A candidate whose trend flags were not computed fails closed.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum

from .history import Sport, WindowSummary

BASE_WINDOW = 15
BASE_MINIMUM = 13
BASE_PREFERRED = 14
MAX_LINE_AGE = timedelta(minutes=30)
MAX_CHECK_AGE = timedelta(hours=2)
REQUIRED_CHECKS = ("injury", "availability", "matchup", "news")
UNAVAILABLE_STATUSES = ("out", "doubtful", "questionable")
FAILING_TREND_FLAGS = ("outlier_dependent", "thin_margin", "recent_misses")


def trend_reasons(flags: tuple[str, ...] | None) -> tuple[str, ...]:
    """Qualification failures from computed trend flags; None = not computed."""
    if flags is None:
        return ("trend flags not checked",)
    return tuple(f"trend flag: {f}" for f in FAILING_TREND_FLAGS if f in flags)


class Direction(str, Enum):
    OVER = "over"
    UNDER = "under"


class Tier(str, Enum):
    PREFERRED = "preferred"  # >= 14/15
    MINIMUM = "minimum"      # 13/15


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    sport: Sport
    game_id: str
    player_id: str
    direction: Direction
    windows: dict[int, WindowSummary]
    line_observed_at: datetime
    checks_verified_at: dict[str, datetime]
    # Latest stored availability status, if known (see availability.py).
    # UNAVAILABLE_STATUSES fail qualification; None means no report.
    availability_status: str | None = None
    # trends.trend_flags(...).flags for the same history and line; None fails.
    trend_flags: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Qualification:
    candidate_id: str
    qualified: bool
    tier: Tier | None
    hits: dict[int, int]
    reasons: tuple[str, ...]


def _hits(summary: WindowSummary, direction: Direction) -> int:
    # Ties (value == line) are never hits; missing values are never hits.
    return summary.above if direction is Direction.OVER else summary.below


@dataclass(frozen=True)
class HistoryCheck:
    """The statistical 15-game rule alone, without line or context checks."""
    passed: bool
    tier: Tier | None
    hits: int | None
    reasons: tuple[str, ...]


def history_rule(windows: dict[int, WindowSummary], direction: Direction) -> HistoryCheck:
    base = windows.get(BASE_WINDOW)
    if base is None or not base.complete:
        return HistoryCheck(False, None, None, ("incomplete 15-game sample",))
    hits = _hits(base, direction)
    if hits < BASE_MINIMUM:
        return HistoryCheck(False, None, hits, (f"15-game hits {hits} below {BASE_MINIMUM}",))
    return HistoryCheck(True, Tier.PREFERRED if hits >= BASE_PREFERRED else Tier.MINIMUM, hits, ())


def evidence_age_status(observed_at: datetime | None, as_of: datetime, max_age: timedelta) -> str:
    """Describe the timestamp check only, never an overall qualification."""
    if observed_at is None:
        return "missing"
    if observed_at.utcoffset() is None or as_of.utcoffset() is None:
        raise ValueError("timezone-aware evidence and cutoff required")
    # Subtraction with a shared ZoneInfo ignores fold. Measure elapsed UTC time.
    age = as_of.astimezone(timezone.utc) - observed_at.astimezone(timezone.utc)
    return "within_window" if timedelta(0) <= age <= max_age else "outside_window"


def qualify(candidate: Candidate, as_of: datetime,
            max_line_age: timedelta = MAX_LINE_AGE,
            max_check_age: timedelta = MAX_CHECK_AGE) -> Qualification:
    if as_of.utcoffset() is None:
        raise ValueError("timezone-aware cutoff required")
    reasons: list[str] = []
    hits: dict[int, int] = {}

    if evidence_age_status(candidate.line_observed_at, as_of, max_line_age) != "within_window":
        reasons.append("stale or future line")
    for check in REQUIRED_CHECKS:
        at = candidate.checks_verified_at.get(check)
        if evidence_age_status(at, as_of, max_check_age) != "within_window":
            reasons.append(f"{check} check missing or stale")
    if candidate.availability_status in UNAVAILABLE_STATUSES:
        reasons.append(f"player reported {candidate.availability_status}")
    reasons.extend(trend_reasons(candidate.trend_flags))

    rule = history_rule(candidate.windows, candidate.direction)
    reasons.extend(rule.reasons)
    if rule.hits is not None:
        hits[BASE_WINDOW] = rule.hits

    qualified = not reasons
    tier = rule.tier if qualified else None
    return Qualification(candidate.candidate_id, qualified, tier, hits, tuple(reasons))


@dataclass(frozen=True)
class Comparison:
    candidate_ids: tuple[str, ...]
    tiers: tuple[Tier, ...]


def build_comparison(candidates: list[Candidate], results: list[Qualification],
                     correlation_reviewed: bool, size: int = 2) -> Comparison | None:
    """Group already-qualified items into a 2- or 3-item research comparison.

    Returns None rather than forcing a combination. Items from one game or one
    player are refused: their outcomes are dependent. ``correlation_reviewed``
    must attest that the caller reviewed the remaining cross-item dependence.
    """
    if size not in (2, 3):
        raise ValueError("comparison size must be 2 or 3")
    if len(candidates) != size or len(results) != size or not correlation_reviewed:
        return None
    by_id = {r.candidate_id: r for r in results}
    if len(by_id) != size or {c.candidate_id for c in candidates} != set(by_id):
        return None
    if any(not r.qualified for r in results):
        return None
    if len({c.game_id for c in candidates}) != size or len({c.player_id for c in candidates}) != size:
        return None
    ordered = sorted(candidates, key=lambda c: c.candidate_id)
    return Comparison(tuple(c.candidate_id for c in ordered),
                      tuple(by_id[c.candidate_id].tier for c in ordered))
