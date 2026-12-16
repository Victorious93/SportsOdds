"""Read-only schedule projection for the mobile API.

The schedule is a database snapshot, not verified live data. Reads do not
create or migrate the database, fetch providers, or expose tenant tables.
"""
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .history import Sport
from .store import _ts


@dataclass(frozen=True)
class ScheduledGame:
    game_id: str
    sport: Sport
    season: str
    starts_at: datetime
    home_team: str
    away_team: str


@dataclass(frozen=True)
class ScheduleDay:
    date: date
    timezone: str
    games: tuple[ScheduledGame, ...]
    truncated: bool
    source: str = "stored"
    freshness_verified: bool = False


class ScheduleUnavailable(RuntimeError):
    """Snapshot cannot be opened or its schedule has invalid data."""


def _stored_label(value: object, max_length: int) -> bool:
    return (isinstance(value, str) and 1 <= len(value) <= max_length
            and bool(value.strip()) and value.isprintable())


def read_schedule(path: str | Path, day: date, timezone_name: str, *,
                  sport: Sport | None = None, limit: int = 100) -> ScheduleDay:
    """Read a local calendar day, with inclusive start and exclusive end."""
    if type(day) is not date or not 1900 <= day.year <= 9998:
        raise ValueError("invalid day")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    if sport is not None and not isinstance(sport, Sport):
        raise ValueError("invalid sport")
    if (not isinstance(timezone_name, str) or not 1 <= len(timezone_name) <= 80
            or any(not (c.isascii() and (c.isalnum() or c in "_+-/")) for c in timezone_name)):
        raise ValueError("invalid timezone")
    try:
        zone = ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("unknown IANA timezone") from None
    lo = _ts(datetime.combine(day, time.min, tzinfo=zone))
    hi = _ts(datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone))
    query = """
        SELECT g.game_id, g.sport, g.season, g.scheduled_at, h.name, a.name
        FROM games g
        LEFT JOIN teams h ON h.team_id=g.home_team_id AND h.sport=g.sport
        LEFT JOIN teams a ON a.team_id=g.away_team_id AND a.sport=g.sport
        WHERE g.scheduled_at >= ? AND g.scheduled_at < ?
    """
    args = [lo, hi]
    if sport is not None:
        query += " AND g.sport = ? "
        args.append(sport.value)
    query += " ORDER BY g.scheduled_at, g.game_id LIMIT ?"
    args.append(limit + 1)
    try:
        uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as connection:
            connection.execute("PRAGMA query_only = ON")
            rows = connection.execute(query, args).fetchall()
        games = []
        # Lexical SQLite bounds and order depend on the store's exact UTC format.
        # Validate selected rows, including the lookahead, before returning a page.
        for game_id, raw_sport, season, starts_at, home, away in rows:
            if not all(_stored_label(value, limit) for value, limit in (
                (game_id, 128), (season, 128), (home, 200), (away, 200),
            )):
                raise ValueError("invalid stored schedule label")
            start = datetime.fromisoformat(starts_at)
            if (start.utcoffset() is None or starts_at != _ts(start)
                    or start.astimezone(zone).date() != day):
                raise ValueError("inconsistent stored game timestamp")
            games.append(ScheduledGame(game_id, Sport(raw_sport), season,
                                       start.astimezone(timezone.utc), home, away))
    except (OSError, sqlite3.Error, TypeError, ValueError):
        raise ScheduleUnavailable("Stored schedule unavailable") from None
    return ScheduleDay(day, zone.key, tuple(games[:limit]), len(games) > limit)
