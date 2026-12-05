"""Precision Engine: deterministic research qualification. Not a forecast.

Output is historical frequency against a line. It is not a calibrated
probability and must not be presented as one.

Lookback (owner decision): NBA/NFL up to 15 games, MLB up to 35. Every MLB
supplemental window the player's eligible history can fill must be complete
and meet its threshold; windows longer than the supplied eligible history are
reported as not evaluated. The best-looking window is never selected alone.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from .history import Sport, WindowSummary

BASE_WINDOW = 15
BASE_MINIMUM = 13
BASE_PREFERRED = 14
MLB_SUPPLEMENTAL = {20: 18, 25: 22, 30: 26, 35: 31}
REQUIRED_CHECKS = ("injury", "availability", "matchup", "news")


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


@dataclass(frozen=True)
class Qualification:
    candidate_id: str
    qualified: bool
    tier: Tier | None
    hits: dict[int, int]
    not_evaluated: tuple[int, ...]
    reasons: tuple[str, ...]


def _hits(summary: WindowSummary, direction: Direction) -> int:
    # Ties (value == line) are never hits; missing values are never hits.
    return summary.above if direction is Direction.OVER else summary.below


def qualify(candidate: Candidate, as_of: datetime,
            max_line_age: timedelta = timedelta(minutes=30),
            max_check_age: timedelta = timedelta(hours=2)) -> Qualification:
    if as_of.utcoffset() is None:
        raise ValueError("timezone-aware cutoff required")
    reasons: list[str] = []
    hits: dict[int, int] = {}
    not_evaluated: list[int] = []

    line_age = as_of - candidate.line_observed_at
    if line_age < timedelta(0) or line_age > max_line_age:
        reasons.append("stale or future line")
    for check in REQUIRED_CHECKS:
        at = candidate.checks_verified_at.get(check)
        if at is None or as_of - at < timedelta(0) or as_of - at > max_check_age:
            reasons.append(f"{check} check missing or stale")

    base = candidate.windows.get(BASE_WINDOW)
    if base is None or not base.complete:
        reasons.append("incomplete 15-game sample")
    else:
        hits[BASE_WINDOW] = _hits(base, candidate.direction)
        if hits[BASE_WINDOW] < BASE_MINIMUM:
            reasons.append(f"15-game hits {hits[BASE_WINDOW]} below {BASE_MINIMUM}")

    if candidate.sport is Sport.MLB:
        for size, threshold in MLB_SUPPLEMENTAL.items():
            summary = candidate.windows.get(size)
            if summary is None or summary.available < size:
                not_evaluated.append(size)
                continue
            if not summary.complete:
                reasons.append(f"incomplete {size}-game sample")
                continue
            hits[size] = _hits(summary, candidate.direction)
            if hits[size] < threshold:
                reasons.append(f"{size}-game hits {hits[size]} below {threshold}")

    qualified = not reasons
    tier = None
    if qualified:
        tier = Tier.PREFERRED if hits[BASE_WINDOW] >= BASE_PREFERRED else Tier.MINIMUM
    return Qualification(candidate.candidate_id, qualified, tier, hits,
                         tuple(not_evaluated), tuple(reasons))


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
