"""Read-only projection of the stored player-prop lines for one game.

The lines are a database snapshot recorded by ``odds_live`` (or an admitted
import), not a live quote. Reads open the database read-only, never create
or migrate it, and never call a provider. Each row is the most recent line
known at ``as_of`` for one player and metric, with its provider time and
whether it is fresh enough for the 30-minute qualification gate.
"""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sqlite3

from .mobile_research import GAME_ID
from .precision import MAX_LINE_AGE
from .store import ODDS_API_PROVIDER_ID, _ts

MAX_LINES = 500


@dataclass(frozen=True)
class StoredLine:
    player_id: str
    player_name: str
    metric: str
    line: str             # exact decimal text, as stored
    observed_at: datetime  # provider market time (acquisition time for sources without one)
    known_at: datetime     # when SportsOdds acquired it
    fresh: bool            # observed within MAX_LINE_AGE of as_of


@dataclass(frozen=True)
class GameLines:
    game_id: str
    starts_at: datetime
    as_of: datetime
    lines: tuple[StoredLine, ...]
    truncated: bool
    max_line_age_minutes: int = int(MAX_LINE_AGE.total_seconds() // 60)
    source: str = "stored"


class LinesNotFound(LookupError):
    """No stored game with this ID."""


class LinesStarted(RuntimeError):
    """The game has started; lines are pre-game only."""


class LinesUnavailable(RuntimeError):
    """The snapshot cannot be opened or holds invalid line data."""


def _time(text: object) -> datetime:
    value = datetime.fromisoformat(text)  # type: ignore[arg-type]
    if value.utcoffset() is None or text != _ts(value):
        raise ValueError("non-canonical stored time")
    return value


def read_lines(path: str | Path, game_id: str, as_of: datetime) -> GameLines:
    if not isinstance(game_id, str) or not GAME_ID.fullmatch(game_id):
        raise ValueError("invalid game id")
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("aware as_of required")
    try:
        uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            db.execute("PRAGMA query_only = ON")
            game = db.execute("SELECT scheduled_at FROM games WHERE game_id = ?",
                              (game_id,)).fetchone()
            if game is None:
                raise LinesNotFound(game_id)
            starts_at = _time(game[0])
            if starts_at <= as_of:
                raise LinesStarted(game_id)
            has_observed = any(col[1] == "observed_at"
                               for col in db.execute("PRAGMA table_info(line_snapshots)"))
            observed = "l.observed_at" if has_observed else "NULL"
            rows = db.execute(
                f"SELECT player_id, name, metric, line, observed, retrieved_at, provider_id "
                f"FROM (SELECT l.player_id, p.name, l.metric, l.line, {observed} AS observed, "
                "f.retrieved_at, f.provider_id, ROW_NUMBER() OVER ("
                "PARTITION BY l.player_id, l.metric "
                "ORDER BY f.retrieved_at DESC, l.fetch_id DESC) AS rank "
                "FROM line_snapshots l JOIN fetches f USING (fetch_id) "
                "JOIN players p ON p.player_id = l.player_id "
                "WHERE l.game_id = ? AND f.retrieved_at <= ?) "
                "WHERE rank = 1 ORDER BY name, player_id, metric LIMIT ?",
                (game_id, _ts(as_of), MAX_LINES + 1)).fetchall()
            lines = []
            for pid, name, metric, line, obs, retrieved, provider in rows:
                # An Odds API capture without a market time is not a usable line.
                if obs is None and provider == ODDS_API_PROVIDER_ID:
                    continue
                known = _time(retrieved)
                seen = known if obs is None else _time(obs)
                if not seen <= known <= as_of:
                    raise ValueError("invalid stored line chronology")
                if not all(isinstance(v, str) and v and v.isprintable() and len(v) <= 200
                           for v in (pid, name, metric, line)):
                    raise ValueError("invalid stored line label")
                if not Decimal(line).is_finite():
                    raise ValueError("invalid stored line")
                lines.append(StoredLine(pid, name, metric, line,
                                        seen.astimezone(timezone.utc),
                                        known.astimezone(timezone.utc),
                                        as_of - seen <= MAX_LINE_AGE))
    except (LinesNotFound, LinesStarted):
        raise
    except (OSError, sqlite3.Error, TypeError, ValueError, InvalidOperation):
        raise LinesUnavailable("Stored lines unavailable") from None
    return GameLines(game_id, starts_at.astimezone(timezone.utc), as_of.astimezone(timezone.utc),
                     tuple(lines[:MAX_LINES]), len(lines) > MAX_LINES)
