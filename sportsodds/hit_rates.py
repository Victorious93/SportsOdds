"""Hit-rate views (L5, L10, L15, season, head-to-head) built from stored evidence.

These are the counts people expect from prop research apps, drawn only from
observations already in the store and the line known at the cutoff. They are
descriptive. They are not the 15-game research rule in ``precision.py``, not a
forecast, and not a probability: no percentages are produced, and a missing
value is never counted as a hit or a miss.

Hit direction follows the research convention: an over hits when the value is
above the line, an under hits when it is below. A value equal to the line is a
push and is shown on its own.

Head-to-head covers past games against the target game's opponent, as known at
the cutoff, in the current season and up to ``prior_seasons`` earlier seasons,
capped at the newest ``H2H_LIMIT`` meetings. Games whose opponent is unknown at
the cutoff are left out and counted in a note rather than guessed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import re
from typing import Any

from .history import WINDOWS, Observation, Sport, observation_order_key, summarize
from .precision import Direction, MAX_LINE_AGE, evidence_age_status
from .store import Store

H2H_LIMIT = 15
SMALL_SAMPLE = 5
MAX_PRIOR_SEASONS = 3
NOTE = ("Stored rows only; participation coverage is not verified. "
        "Not a forecast or a qualified research result. Missing values are not hits or misses.")

_YEAR = re.compile(r"\d{4}")
_SPLIT_YEAR = re.compile(r"(\d{4})-(\d{2})")


@dataclass(frozen=True)
class HitRate:
    """One view: which games were looked at and how they fell against the line."""
    label: str
    requested: int | None  # None for the season and head-to-head views
    games: int             # game rows looked at, including rows with no value
    hits: int
    misses: int
    pushes: int
    missing: int
    game_ids: tuple[str, ...]  # newest first

    @property
    def counted(self) -> int:
        return self.hits + self.misses + self.pushes

    @property
    def window_filled(self) -> bool:
        """All requested stored rows have values; this is not participation coverage."""
        short = self.requested is not None and self.games < self.requested
        return not short and self.missing == 0

    @property
    def small_sample(self) -> bool:
        return self.counted < SMALL_SAMPLE

    def text(self) -> str:
        parts = [f"{self.label}: {self.hits} of {self.counted}"]
        if self.pushes:
            parts.append(f"{self.pushes} push{'es' if self.pushes > 1 else ''}")
        if self.missing:
            parts.append(f"{self.missing} missing")
        if self.requested is not None and self.games < self.requested:
            parts.append(f"only {self.games} of {self.requested} stored game rows")
        if self.counted and self.small_sample:
            parts.append("small sample")
        return ", ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {"label": self.label, "requested": self.requested, "stored_game_rows": self.games,
                "hits": self.hits, "misses": self.misses, "pushes": self.pushes,
                "missing": self.missing,
                "small_sample": self.small_sample, "game_ids": list(self.game_ids),
                "text": self.text()}


def _ordered(rows: list[Observation]) -> list[Observation]:
    return sorted(rows, key=observation_order_key, reverse=True)


def _rate(label: str, requested: int | None, rows: list[Observation], line: Decimal,
          direction: Direction) -> HitRate:
    values = [row.value for row in rows if row.value is not None]
    above = sum(v > line for v in values)
    below = sum(v < line for v in values)
    hits, misses = (above, below) if direction is Direction.OVER else (below, above)
    return HitRate(label, requested, len(rows), hits, misses, len(values) - above - below,
                   len(rows) - len(values), tuple(row.game_id for row in rows))


def hit_rates(sport: Sport, history: list[Observation], line: Decimal, direction: Direction,
              as_of: datetime, *, h2h: list[Observation] | None = None,
              opponent: str | None = None) -> tuple[HitRate, ...]:
    """L windows and season from current-season ``history``; head-to-head from ``h2h``.

    ``history`` contains one player's current-season rows for one metric, including
    stored rows with missing values. ``h2h`` contains known opponent matches.
    Neither input establishes whether every eligible appearance is present.
    """
    if not isinstance(direction, Direction):
        raise ValueError("direction must be a Direction")
    summarize(sport, history, line, as_of)  # same input checks as the research windows
    ordered = _ordered(history)
    rates = [_rate(f"L{n}", n, ordered[:n], line, direction) for n in WINDOWS[sport]]
    rates.append(_rate("Season", None, ordered, line, direction))
    if h2h is not None:
        if not opponent:
            raise ValueError("head-to-head needs the opponent")
        summarize(sport, h2h, line, as_of)
        rates.append(_rate(f"vs {opponent}", None, _ordered(h2h)[:H2H_LIMIT], line, direction))
    return tuple(rates)


def prior_season(season: str) -> str | None:
    """The season label before ``season`` ("2026" -> "2025", "2026-27" -> "2025-26")."""
    if _YEAR.fullmatch(season):
        return str(int(season) - 1)
    split = _SPLIT_YEAR.fullmatch(season)
    if split and (int(split.group(1)) + 1) % 100 == int(split.group(2)):
        start = int(split.group(1)) - 1
        return f"{start}-{(start + 1) % 100:02d}"
    return None


@dataclass(frozen=True)
class HitRateView:
    player_id: str
    game_id: str
    metric: str
    direction: Direction
    as_of: datetime
    sport: Sport
    season: str
    line: Decimal | None
    line_observed_at: datetime | None
    opponent: str | None
    seasons: tuple[str, ...]  # seasons searched for head-to-head, newest first
    rates: tuple[HitRate, ...]
    notes: tuple[str, ...]
    source_fetch_ids: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "player_id": self.player_id, "game_id": self.game_id, "metric": self.metric,
            "direction": self.direction.value, "as_of": self.as_of.isoformat(),
            "sport": self.sport.value, "season": self.season,
            "line": None if self.line is None else str(self.line),
            "line_observed_at": (None if self.line_observed_at is None
                                 else self.line_observed_at.isoformat()),
            "opponent": self.opponent, "head_to_head_seasons": list(self.seasons),
            "rates": [rate.to_dict() for rate in self.rates], "notes": list(self.notes),
            "participation_coverage_verified": False,
            "note": NOTE, "source_fetch_ids": list(self.source_fetch_ids),
        }


def stored_hit_rates(store: Store, player_id: str, game_id: str, metric: str,
                     direction: Direction, as_of: datetime, *,
                     prior_seasons: int = 1) -> HitRateView:
    """Hit-rate view for one player, metric and upcoming game, as known at ``as_of``."""
    if not isinstance(direction, Direction):
        raise ValueError("direction must be a Direction")
    if as_of.utcoffset() is None:
        raise ValueError("timezone-aware as_of required")
    if not 0 <= prior_seasons <= MAX_PRIOR_SEASONS:
        raise ValueError(f"prior_seasons must be 0 to {MAX_PRIOR_SEASONS}")
    game = store.game(game_id)
    if game is None:
        raise ValueError(f"unknown game {game_id}")
    sport, season, start = game
    if as_of.astimezone(timezone.utc) >= start.astimezone(timezone.utc):
        raise ValueError("hit rates are pre-game only: as_of must be before the game starts")

    line_row = store.latest_line(player_id, game_id, metric, as_of)
    if line_row is None:
        return HitRateView(player_id, game_id, metric, direction, as_of, sport, season, None,
                           None, None, (), (), ("no line known",), ())
    line, observed_at, line_fetch = line_row
    # Compare actual instants even when a caller uses the repeated local DST hour.
    if evidence_age_status(observed_at.astimezone(timezone.utc),
                           as_of.astimezone(timezone.utc), MAX_LINE_AGE) != "within_window":
        return HitRateView(player_id, game_id, metric, direction, as_of, sport, season, None,
                           observed_at, None, (), (), ("stored line outside the freshness window",),
                           (line_fetch,))

    pairs = store.observations(player_id, metric, season, as_of)
    history = [obs for obs, _ in pairs]
    fetch_ids = {fid for _, fid in pairs}
    notes: list[str] = []
    fetch_ids.add(line_fetch)

    target = store.game_context(player_id, [game_id], as_of).get(game_id)
    opponent = target[1] if target else None
    seasons = [season]
    h2h: list[Observation] | None = None
    if opponent is None:
        notes.append("opponent not known at this cutoff, so no head-to-head view")
    else:
        for _ in range(prior_seasons):
            earlier = prior_season(seasons[-1])
            if earlier is None:
                notes.append(f"season label {seasons[-1]} has no known earlier season")
                break
            seasons.append(earlier)
        candidates = list(pairs)
        for earlier in seasons[1:]:
            candidates += store.observations(player_id, metric, earlier, as_of)
        context = store.game_context(player_id, [obs.game_id for obs, _ in candidates], as_of)
        unknown = sum(1 for obs, _ in candidates if obs.game_id not in context)
        meetings = [(obs, fid) for obs, fid in candidates
                    if obs.game_id in context and context[obs.game_id][1] == opponent]
        meetings.sort(key=lambda pair: observation_order_key(pair[0]), reverse=True)
        meetings = meetings[:H2H_LIMIT]
        h2h = [obs for obs, _ in meetings]
        fetch_ids.update(fid for _, fid in meetings)
        if unknown:
            notes.append(f"{unknown} past game(s) have no known opponent and are left out "
                         "of head-to-head")
    rates = hit_rates(sport, history, line, direction, as_of, h2h=h2h, opponent=opponent)
    return HitRateView(player_id, game_id, metric, direction, as_of, sport, season, line,
                       observed_at, opponent, tuple(seasons) if h2h is not None else (), rates,
                       tuple(notes), tuple(sorted(fetch_ids)))
