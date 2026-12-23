"""Offline nflverse NFL schedule parser and admission-gated import (issue #76).

Format source: the published nflreadr schedule dictionary
(``nflverse/nflreadr`` ``data-raw/dictionary_schedules.csv``). Only the columns
below are read; other columns (betting lines, weather, IDs) are ignored, and
extra columns are tolerated because the published file already carries some
the dictionary does not list.

Strict and fail-closed: one malformed row rejects the whole file. Nothing is
guessed: an empty ``gametime`` leaves the kickoff unknown, a game is completed
only when both scores are present, and team codes are kept exactly as given
(no relocation merging). No file paths or network IO; only ``store_schedule``
writes to the Store, under source-scoped IDs (owner decision #82).
"""
import csv
import io
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from .artifacts import ArtifactAdmission
from .store import _ts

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
    game is played. Returns parsed games only; ``store_schedule`` writes them.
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


TEAM_PREFIX = "nflverse:nfl:team:"
GAME_PREFIX = "nflverse:nfl:game:"


def team_id(code: str) -> str:
    """Source-scoped team ID (owner decision #82); never merged with other sources."""
    if not isinstance(code, str) or not _TEAM.fullmatch(code):
        raise ValueError("invalid nflverse team code")
    return TEAM_PREFIX + code


def game_id(source_game_id: str) -> str:
    return GAME_PREFIX + source_game_id


@dataclass(frozen=True)
class StoreImport:
    added: tuple[str, ...]                 # scoped game IDs inserted
    unchanged: tuple[str, ...]             # already present with identical details
    skipped_unknown_kickoff: tuple[str, ...]
    rescheduled: tuple[str, ...] = ()      # future games whose kickoff moved (owner decision 2026-12-22)


_RESCHEDULE_TABLE = """CREATE TABLE IF NOT EXISTS nflverse_reschedules (
    game_id TEXT NOT NULL REFERENCES games(game_id),
    old_scheduled_at TEXT NOT NULL,
    new_scheduled_at TEXT NOT NULL,
    known_at TEXT NOT NULL,
    grant_id TEXT NOT NULL,
    PRIMARY KEY (game_id, known_at)
)"""


def reschedules(store, game_id: str) -> list[tuple[datetime, datetime, datetime]]:
    """(old kickoff, new kickoff, known at) for one game, oldest first."""
    store.db.execute(_RESCHEDULE_TABLE)
    return [tuple(datetime.fromisoformat(v) for v in row) for row in store.db.execute(
        "SELECT old_scheduled_at, new_scheduled_at, known_at FROM nflverse_reschedules "
        "WHERE game_id = ? ORDER BY known_at", (game_id,))]


def store_schedule(store, schedule: AdmittedSchedule) -> StoreImport:
    """Write admitted games into the Store under source-scoped IDs (owner decision #82).

    All or nothing. A game already stored with a different season or teams
    refuses the whole import, and so does a changed kickoff for a game that
    had started by the snapshot's acquisition time. A changed kickoff for a
    game that had not started, moving to a time still after acquisition (for
    example NFL flex scheduling), updates the stored kickoff and appends the
    old and new times to ``nflverse_reschedules`` (owner decision 2026-12-22). Games
    with an unknown kickoff are skipped and listed, never given a guessed
    time. Teams are created on first use with their source code as the name.
    Scores are not stored here; player stats are a separate import.

    Limitation: the Store's games table is not revisioned, so this records
    the schedule as admitted, not every past version of it.
    """
    from .history import Sport
    if not isinstance(schedule, AdmittedSchedule):
        raise ValueError("an AdmittedSchedule from import_schedule is required")
    added, unchanged, skipped, moved = [], [], [], []
    acquired = _ts(schedule.acquired_at)
    with store._tx():
        db = store.db
        db.execute(_RESCHEDULE_TABLE)
        for action in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS nflverse_reschedules_no_{action.lower()}
                BEFORE {action} ON nflverse_reschedules BEGIN
                SELECT RAISE(ABORT,'reschedule history is append-only'); END""")
        for g in schedule.games:
            if g.kickoff is None:
                skipped.append(game_id(g.game_id))
                continue
            gid, home, away = game_id(g.game_id), team_id(g.home_team), team_id(g.away_team)
            for tid, code in ((home, g.home_team), (away, g.away_team)):
                row = db.execute("SELECT sport FROM teams WHERE team_id = ?", (tid,)).fetchone()
                if row is None:
                    store.add_team(tid, Sport.NFL, code)
                elif row[0] != Sport.NFL.value:
                    raise ScheduleRejected(f"{tid}: team exists for another sport")
            want = (Sport.NFL.value, str(g.season), g.kickoff, home, away)
            row = db.execute("SELECT sport, season, scheduled_at, home_team_id, away_team_id "
                             "FROM games WHERE game_id = ?", (gid,)).fetchone()
            if row is None:
                store.add_game(gid, Sport.NFL, str(g.season), g.kickoff, home, away)
                added.append(gid)
            elif (row[0], row[1], datetime.fromisoformat(row[2]), row[3], row[4]) == want:
                unchanged.append(gid)
            elif ((row[0], row[1], row[3], row[4]) == (want[0], want[1], want[3], want[4])
                  and row[2] > acquired and _ts(g.kickoff) > acquired):
                db.execute("INSERT INTO nflverse_reschedules VALUES (?, ?, ?, ?, ?)",
                           (gid, row[2], _ts(g.kickoff), acquired, schedule.grant_id))
                db.execute("UPDATE games SET scheduled_at = ? WHERE game_id = ?",
                           (_ts(g.kickoff), gid))
                moved.append(gid)
            else:
                raise ScheduleRejected(f"{gid}: conflicts with the stored game")
    return StoreImport(tuple(added), tuple(unchanged), tuple(skipped), tuple(moved))
