"""Descriptive research analytics. Deterministic; no forecasts or probabilities.

Inputs follow the history.summarize contract: one player, metric and season,
the complete eligible-game sequence including missing values, no rows at or
after ``as_of``. Missing values are never treated as zero.
"""
import statistics
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .history import Observation, Sport, summarize
from .precision import BASE_MINIMUM, BASE_WINDOW, Direction


def _window(sport: Sport, observations: list[Observation], line: Decimal,
            as_of: datetime) -> list[Observation]:
    summarize(sport, observations, line, as_of)  # same validation as the core
    ordered = sorted(observations, key=lambda r: (r.played_at, r.game_id), reverse=True)
    return ordered[:BASE_WINDOW]


@dataclass(frozen=True)
class MarginProfile:
    observed: int
    missing: int
    complete: bool
    mean_margin: Decimal | None
    median_margin: Decimal | None
    min_margin: Decimal | None
    max_margin: Decimal | None
    stdev: Decimal | None     # sample standard deviation of values; None if < 2 values
    near_line: int            # values within +/- band of the line (inclusive)
    band: Decimal


def margin_profile(sport: Sport, observations: list[Observation], line: Decimal,
                   as_of: datetime, band: Decimal = Decimal("1")) -> MarginProfile:
    """Distance of each recent result from the line, over the 15-game window."""
    if not band.is_finite() or band < 0:
        raise ValueError("band must be a finite non-negative Decimal")
    rows = _window(sport, observations, line, as_of)
    values = [r.value for r in rows if r.value is not None]
    margins = [v - line for v in values]
    has = bool(margins)
    return MarginProfile(
        observed=len(values), missing=BASE_WINDOW - len(values),
        complete=len(values) == BASE_WINDOW,
        mean_margin=statistics.mean(margins) if has else None,
        median_margin=statistics.median(margins) if has else None,
        min_margin=min(margins) if has else None,
        max_margin=max(margins) if has else None,
        stdev=statistics.stdev(values) if len(values) >= 2 else None,
        near_line=sum(abs(m) <= band for m in margins), band=band)


@dataclass(frozen=True)
class Sensitivity:
    lines: tuple[tuple[Decimal, int], ...]  # (line, 15-game hits), ascending lines
    complete: bool
    fragile: bool | None  # one step against the pick falls below 13/15; None if incomplete


def line_sensitivity(sport: Sport, observations: list[Observation], line: Decimal,
                     direction: Direction, as_of: datetime, step: Decimal = Decimal("0.5"),
                     steps: int = 2) -> Sensitivity:
    """15-game hit counts if the line were moved by +/- k steps.

    Shows how much a result depends on the exact line. Ties are not hits.
    """
    if not step.is_finite() or step <= 0 or type(steps) is not int or not 1 <= steps <= 10:
        raise ValueError("positive finite step and 1-10 steps required")
    if not isinstance(direction, Direction):
        raise ValueError("direction must be a Direction")
    results = []
    complete = True
    for k in range(-steps, steps + 1):
        moved = line + k * step
        s = summarize(sport, observations, moved, as_of)[BASE_WINDOW]
        complete = complete and s.complete
        results.append((moved, s.above if direction is Direction.OVER else s.below))
    against = line + step if direction is Direction.OVER else line - step
    fragile = None
    if complete:
        fragile = dict(results)[against] < BASE_MINIMUM
    return Sensitivity(tuple(results), complete, fragile)


@dataclass(frozen=True)
class SeasonAggregate:
    games: int     # eligible games supplied
    observed: int
    missing: int
    total: Decimal | None
    mean: Decimal | None
    median: Decimal | None
    minimum: Decimal | None
    maximum: Decimal | None


def season_aggregate(sport: Sport, observations: list[Observation],
                     as_of: datetime) -> SeasonAggregate:
    """Full-season figures, kept separate from the rolling 15-game window."""
    summarize(sport, observations, Decimal(0), as_of)  # validation only
    values = [r.value for r in observations if r.value is not None]
    has = bool(values)
    return SeasonAggregate(
        games=len(observations), observed=len(values), missing=len(observations) - len(values),
        total=sum(values, Decimal(0)) if has else None,
        mean=statistics.mean(values) if has else None,
        median=statistics.median(values) if has else None,
        minimum=min(values) if has else None, maximum=max(values) if has else None)
