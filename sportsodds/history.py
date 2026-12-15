"""Deterministic descriptive research. No prediction or live data claims."""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from statistics import median

class Sport(str, Enum):
    NBA = "NBA"
    NFL = "NFL"
    MLB = "MLB"

# Owner decision (2026-12-05): every sport looks back at most 15 games.
WINDOWS = {Sport.NBA: (5, 10, 15), Sport.NFL: (5, 10, 15), Sport.MLB: (5, 10, 15)}

@dataclass(frozen=True)
class Observation:
    game_id: str
    played_at: datetime
    value: Decimal | None

def observation_order_key(row: Observation) -> tuple[datetime, str]:
    """Sort validated observations by actual time, with a stable game-ID tie-break."""
    return row.played_at.astimezone(timezone.utc), row.game_id


@dataclass(frozen=True)
class WindowSummary:
    requested: int
    observed: int
    above: int
    below: int
    equal: int
    missing: int
    median_value: Decimal | None
    median_margin: Decimal | None
    complete: bool
    available: int  # eligible game rows supplied, including missing values

def summarize(sport: Sport, observations: list[Observation], line: Decimal,
              as_of: datetime) -> dict[int, WindowSummary]:
    """Input must represent one player, metric and season, newest or oldest first.

    A missing observation is not a zero or a loss. Future rows are rejected.
    A caller must supply the complete eligible-game sequence, including missing
    values; completeness of upstream coverage must be independently verified.
    """
    if as_of.utcoffset() is None or not line.is_finite():
        raise ValueError("timezone-aware cutoff and finite line required")
    # At a repeated local hour, equal ZoneInfo instances compare by wall time.
    cutoff_utc = as_of.astimezone(timezone.utc)
    seen = set()
    for row in observations:
        if not row.game_id or row.game_id in seen:
            raise ValueError("empty or duplicate game ID")
        seen.add(row.game_id)
        if row.played_at.utcoffset() is None or row.played_at.astimezone(timezone.utc) >= cutoff_utc:
            raise ValueError("invalid or future observation timestamp")
        if row.value is not None and not row.value.is_finite():
            raise ValueError("non-finite observation")
    ordered = sorted(observations, key=observation_order_key, reverse=True)
    results = {}
    for n in WINDOWS[sport]:
        rows = ordered[:n]
        values = [row.value for row in rows if row.value is not None]
        results[n] = WindowSummary(
            requested=n, observed=len(values),
            above=sum(v > line for v in values),
            below=sum(v < line for v in values),
            equal=sum(v == line for v in values),
            missing=n-len(values),
            median_value=median(values) if values else None,
            median_margin=median([v-line for v in values]) if values else None,
            complete=len(values)==n,
            available=len(rows),
        )
    return results
