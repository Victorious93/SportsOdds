"""Offline nflverse NFL schedule parser and admission-gated import (issue #76).

Format source: the published nflreadr schedule dictionary
(``nflverse/nflreadr`` ``data-raw/dictionary_schedules.csv``). Only the columns
below are read; other columns (betting lines, weather, IDs) are ignored, and
extra columns are tolerated because the published file already carries some
the dictionary does not list.

Strict and fail-closed: one malformed row rejects the whole file. Nothing is
guessed: an empty ``gametime`` leaves the kickoff unknown, a game is completed
only when both scores are present, and team codes are kept exactly as given
(no relocation merging; no mapping to canonical IDs here). No file paths,
network IO or Store writes.
"""
import csv
import io
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from .artifacts import ArtifactAdmission

SOURCE_ID = "nflverse-schedules"
PURPOSE = "nfl-schedule"
MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 20_000
REQUIRED = ("game_id", "season", "game_type", "week", "gameday", "gametime",
            "away_team", "away_score", "home_team", "home_score", "location")
GAME_TYPES = ("REG", "WC", "DIV", "CON", "SB")
EASTERN = ZoneInfo("America/New_York")  # dictionary: gametime is Eastern time

_TEAM = re.compile(r"[A-Z]{2,3}")
_INT = re.compile(r"0|[1-9][0-9]{0,3}")


class ScheduleRejected(ValueError):
    """The whole file was refused; the message names the first problem."""


@dataclass(frozen=True)
class NflGame:
    game_id: str
    season: int
    game_type: str
    week: int
    gameday: date
    kickoff: datetime | None   # UTC; None when the source gives no time
    away_team: str
    home_team: str
    away_score: int | None
    home_score: int | None
    neutral_site: bool

    @property
    def completed(self) -> bool:
        return self.home_score is not None


def _int(value: str, field: str, line: int) -> int:
    if not _INT.fullmatch(value):
        raise ScheduleRejected(f"line {line}: invalid {field}")
    return int(value)


def _kickoff(day: date, text: str, line: int) -> datetime | None:
    if text == "":
        return None
    try:
        hh, mm = text.split(":")
        t = time(int(hh), int(mm))
    except ValueError:
        raise ScheduleRejected(f"line {line}: invalid gametime") from None
    if len(hh) != 2 or len(mm) != 2:
        raise ScheduleRejected(f"line {line}: invalid gametime")
    local = datetime.combine(day, t, EASTERN)
    utc = local.astimezone(timezone.utc)
    if utc.astimezone(EASTERN).replace(tzinfo=None) != local.replace(tzinfo=None):
        raise ScheduleRejected(f"line {line}: gametime does not exist in Eastern time")
    return utc


def parse_schedule(body: bytes) -> tuple[NflGame, ...]:
    if type(body) is not bytes or not 1 <= len(body) <= MAX_BYTES:
        raise ScheduleRejected("body must be 1 byte to 8 MiB")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ScheduleRejected("not UTF-8") from None
    if text.startswith("﻿"):
        text = text[1:]
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    header = reader.fieldnames or []
    if len(set(header)) != len(header):
        raise ScheduleRejected("duplicate column")
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise ScheduleRejected(f"schema drift: missing {', '.join(missing)}")
    games: dict[str, NflGame] = {}
    try:
        for row in reader:
            line = reader.line_num
            if len(games) >= MAX_ROWS:
                raise ScheduleRejected("too many rows")
            if None in row or None in row.values():
                raise ScheduleRejected(f"line {line}: wrong field count")
            season = _int(row["season"], "season", line)
            week = _int(row["week"], "week", line)
            if not 1920 <= season <= 2100 or not 1 <= week <= 25:
                raise ScheduleRejected(f"line {line}: season or week out of range")
            away, home = row["away_team"], row["home_team"]
            if not (_TEAM.fullmatch(away) and _TEAM.fullmatch(home)) or away == home:
                raise ScheduleRejected(f"line {line}: invalid team code")
            game_id = row["game_id"]
            if game_id != f"{season}_{week:02d}_{away}_{home}":
                raise ScheduleRejected(f"line {line}: game_id does not match season/week/teams")
            if row["game_type"] not in GAME_TYPES:
                raise ScheduleRejected(f"line {line}: invalid game_type")
            if row["location"] not in ("Home", "Neutral"):
                raise ScheduleRejected(f"line {line}: invalid location")
            try:
                day = date.fromisoformat(row["gameday"])
            except ValueError:
                raise ScheduleRejected(f"line {line}: invalid gameday") from None
            if len(row["gameday"]) != 10 or not season <= day.year <= season + 1:
                raise ScheduleRejected(f"line {line}: gameday outside season")
            scores = (row["away_score"], row["home_score"])
            if scores == ("", ""):
                away_score = home_score = None
            elif "" in scores:
                raise ScheduleRejected(f"line {line}: only one score present")
            else:
                away_score = _int(scores[0], "away_score", line)
                home_score = _int(scores[1], "home_score", line)
            if game_id in games:
                raise ScheduleRejected(f"line {line}: duplicate game_id {game_id}")
            games[game_id] = NflGame(game_id, season, row["game_type"], week, day,
                                     _kickoff(day, row["gametime"], line), away, home,
                                     away_score, home_score, row["location"] == "Neutral")
    except csv.Error as e:
        raise ScheduleRejected(f"malformed CSV: {e}") from None
    if not games:
        raise ScheduleRejected("no games")
    return tuple(games.values())


@dataclass(frozen=True)
class AdmittedSchedule:
    tenant_id: str
    session_id: str
    grant_id: str
    audit_id: int
    revision: str
    license_id: str          # recorded for attribution; rights were verified at approval
    acquired_at: datetime
    known_at: datetime       # the admission cutoff, never backdated
    games: tuple[NflGame, ...]


def import_schedule(admission: ArtifactAdmission, tenant_id: str, session_id: str,
                    grant_id: str, body: bytes, *, as_of: datetime) -> AdmittedSchedule:
    """Admit one approved schedule snapshot, then parse it.

    Nothing is parsed unless admission allows it. A completed game whose
    kickoff (or gameday, when the time is unknown) is not before the
    acquisition time rejects the file: a result cannot be known before the
    game is played. Returns parsed games only; it writes nothing to the Store
    because no verified nflverse-to-canonical team mapping exists yet.
    """
    result = admission.admit(tenant_id, session_id, grant_id, PURPOSE, body, as_of=as_of)
    if not result.allowed or result.grant is None or result.body is None:
        raise ScheduleRejected(f"admission refused: {result.reason}")
    g = result.grant
    if g.source_id != SOURCE_ID:
        raise ScheduleRejected("unexpected source")
    games = parse_schedule(result.body)
    acquired_day = g.acquired_at.astimezone(EASTERN).date()
    for game in games:
        if game.completed and (game.kickoff >= g.acquired_at if game.kickoff
                               else game.gameday >= acquired_day):
            raise ScheduleRejected(f"{game.game_id}: result dated after acquisition")
    return AdmittedSchedule(tenant_id, session_id, g.grant_id, result.audit_id, g.revision,
                            g.license_id, g.acquired_at, as_of, games)
