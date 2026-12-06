"""Anomaly and false-trend flags on the Precision Engine's 15-game window.

Descriptive only: flags never change ``precision.qualify``; whether any flag
should fail qualification is an owner decision. Thresholds are heuristics
with stated defaults, not statistical tests, and outputs are counts, never
probabilities. Ties and missing values are never hits, as in the rule.

Flags:
- ``incomplete``: fewer than 15 observed values in the window.
- ``outlier_dependent``: a passing window (13+ hits) falls below 13 once
  outlier hits are removed. An outlier is a value more than ``outlier_k`` scaled MADs from the window
  median (none are flagged when the MAD is 0 or fewer than 3 values exist).
- ``thin_margin``: a passing window falls below 13 once hits within
  ``band`` of the line are removed.
- ``recent_misses``: at least ``recent_non_hits`` non-hits (misses, ties or
  missing values) among the most recent 5 games.
"""
import statistics
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .history import Observation, Sport
from .precision import BASE_MINIMUM, BASE_WINDOW, Direction
from .research import _window

RECENT = 5
_MAD_SCALE = Decimal("1.4826")  # makes the MAD comparable to a standard deviation for normal data


@dataclass(frozen=True)
class TrendReport:
    observed: int
    hits: int
    outliers: tuple[str, ...]  # game IDs, newest first
    outlier_hits: int
    thin_hits: int             # hits clearing the line by no more than band
    recent_non_hits: int       # among the most recent RECENT games
    flags: tuple[str, ...]


def trend_flags(sport: Sport, observations: list[Observation], line: Decimal,
                direction: Direction, as_of: datetime, band: Decimal = Decimal("1"),
                outlier_k: Decimal = Decimal("3"), recent_non_hits: int = 2) -> TrendReport:
    if not isinstance(direction, Direction):
        raise ValueError("direction must be a Direction")
    if not band.is_finite() or band < 0:
        raise ValueError("band must be a finite non-negative Decimal")
    if not outlier_k.is_finite() or outlier_k <= 0:
        raise ValueError("outlier_k must be a positive finite Decimal")
    if type(recent_non_hits) is not int or not 1 <= recent_non_hits <= RECENT:
        raise ValueError(f"recent_non_hits must be an int from 1 to {RECENT}")
    rows = _window(sport, observations, line, as_of)  # newest first, validated

    def hit(v):
        return v is not None and (v > line if direction is Direction.OVER else v < line)

    values = [r.value for r in rows if r.value is not None]
    outliers: list[str] = []
    if len(values) >= 3:
        med = statistics.median(values)
        mad = statistics.median([abs(v - med) for v in values]) * _MAD_SCALE
        if mad > 0:
            outliers = [r.game_id for r in rows
                        if r.value is not None and abs(r.value - med) > outlier_k * mad]
    hit_rows = [r for r in rows if hit(r.value)]
    hits = len(hit_rows)
    outlier_hits = sum(r.game_id in outliers for r in hit_rows)
    thin_hits = sum(abs(r.value - line) <= band for r in hit_rows)
    recent = sum(not hit(r.value) for r in rows[:RECENT]) + max(0, RECENT - len(rows))

    flags = []
    if len(values) < BASE_WINDOW:
        flags.append("incomplete")
    if outlier_hits and hits >= BASE_MINIMUM > hits - outlier_hits:
        flags.append("outlier_dependent")
    if thin_hits and hits >= BASE_MINIMUM > hits - thin_hits:
        flags.append("thin_margin")
    if recent >= recent_non_hits:
        flags.append("recent_misses")
    return TrendReport(len(values), hits, tuple(outliers), outlier_hits, thin_hits,
                       recent, tuple(flags))
