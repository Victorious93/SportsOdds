"""Admission-gated import of nflverse weekly NFL rosters (issue #91).

Source: nflverse-data release ``weekly_rosters`` asset
``roster_weekly_<season>.csv`` (CC BY 4.0 per nflverse). Format from the
nflreadr rosters dictionary and the file header.

Only ``ACT`` rows are used: they record the player's team for that week's
game as participation, which supplies the pre-game ``matchup`` context check.
Other status codes are only loosely documented, so they are counted and
skipped; none is read as availability. Only games not yet started at the
acquisition time are recorded, timestamped at that time.
"""
import csv
import io
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from .artifacts import ArtifactAdmission
from .history import Sport
from .nflverse_schedule import GAME_PREFIX, team_id as scoped_team_id
from .nflverse_stats import PROVIDER_ID, player_id as scoped_player_id

SOURCE_ID = "nflverse-weekly-rosters"
PURPOSE = "nfl-weekly-roster"
MAX_BYTES = 32 * 1024 * 1024
MAX_ROWS = 100_000
REQUIRED = ("season", "team", "week", "game_type", "gsis_id", "full_name", "status")
GAME_TYPES = ("REG", "WC", "DIV", "CON", "SB")

_PLAYER = re.compile(r"00-[0-9]{7}")
_TEAM = re.compile(r"[A-Z]{2,3}")
_INT = re.compile(r"[1-9][0-9]{0,3}")
_STATUS = re.compile(r"[A-Z]{3}")


class RostersRejected(ValueError):
    """The whole file or import was refused."""


@dataclass(frozen=True)
class RosterRow:
    line: int
    gsis_id: str
    name: str
    season: int
    week: int
    team: str


@dataclass(frozen=True)
class ParsedRosters:
    active: tuple[RosterRow, ...]
    skipped_status: tuple[tuple[str, int], ...]   # (status code, rows), sorted
    quarantined: tuple[tuple[int, str], ...]


def parse_rosters(body: bytes) -> ParsedRosters:
    if type(body) is not bytes or not 1 <= len(body) <= MAX_BYTES:
        raise RostersRejected("body must be 1 byte to 32 MiB")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise RostersRejected("not UTF-8") from None
    reader = csv.DictReader(io.StringIO(text.removeprefix("﻿"), newline=""), strict=True)
    header = reader.fieldnames or []
    if len(set(header)) != len(header):
        raise RostersRejected("duplicate column")
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise RostersRejected(f"schema drift: missing {', '.join(missing)}")
    rows, quarantined, statuses, total = [], [], Counter(), 0
    try:
        for row in reader:
            line = reader.line_num
            total += 1
            if total > MAX_ROWS:
                raise RostersRejected("too many rows")
            if None in row or None in row.values():
                raise RostersRejected(f"line {line}: wrong field count")
            if not (_INT.fullmatch(row["season"]) and _INT.fullmatch(row["week"])):
                raise RostersRejected(f"line {line}: invalid season or week")
            if row["game_type"] not in GAME_TYPES or not _TEAM.fullmatch(row["team"]):
                raise RostersRejected(f"line {line}: invalid game_type or team")
            if not _STATUS.fullmatch(row["status"]):
                raise RostersRejected(f"line {line}: invalid status code")
            if not _PLAYER.fullmatch(row["gsis_id"]):
                quarantined.append((line, "unrecognised player id"))
                continue
            name = row["full_name"]
            if not name.strip() or len(name) > 128 or any(ord(c) < 32 for c in name):
                raise RostersRejected(f"line {line}: invalid player name")
            rows.append((row["status"], RosterRow(line, row["gsis_id"], name, int(row["season"]),
                                                  int(row["week"]), row["team"])))
    except csv.Error as e:
        raise RostersRejected(f"malformed CSV: {e}") from None
    if total == 0:
        raise RostersRejected("no rows")
    copies = Counter((r.gsis_id, r.season, r.week) for _, r in rows)
    active = []
    for status, r in rows:
        if copies[(r.gsis_id, r.season, r.week)] > 1:
            quarantined.append((r.line, "conflicting roster rows for player and week"))
        elif status == "ACT":
            active.append(r)
        else:
            statuses[status] += 1
    return ParsedRosters(tuple(active), tuple(sorted(statuses.items())),
                         tuple(sorted(quarantined)))


@dataclass(frozen=True)
class RosterImport:
    grant_id: str
    audit_id: int
    fetch_id: int | None        # None when no active row was pre-game
    recorded: int
    players_added: int
    after_kickoff: int
    skipped_status: tuple[tuple[str, int], ...]
    quarantined: tuple[tuple[int, str], ...]


def import_rosters(admission: ArtifactAdmission, store, tenant_id: str, session_id: str,
                   grant_id: str, body: bytes, *, as_of: datetime) -> RosterImport:
    """Admit, parse, match each ACT row to its team's stored game, record pre-game rows."""
    result = admission.admit(tenant_id, session_id, grant_id, PURPOSE, body, as_of=as_of)
    if not result.allowed or result.grant is None or result.body is None:
        raise RostersRejected(f"admission refused: {result.reason}")
    g = result.grant
    if g.source_id != SOURCE_ID:
        raise RostersRejected("unexpected source")
    parsed = parse_rosters(result.body)
    source_ref = f"{g.source_id}:{g.revision}:{g.asset_id}:{g.grant_id}"
    rows, added, late = [], 0, 0
    with store._tx():
        db = store.db
        if db.execute("SELECT 1 FROM fetches WHERE provider_id = ? AND source_ref = ?",
                      (PROVIDER_ID, source_ref)).fetchone():
            raise RostersRejected("snapshot already imported")
        for r in parsed.active:
            team = scoped_team_id(r.team)
            prefix = f"{GAME_PREFIX}{r.season}_{r.week:02d}_"
            games = db.execute(
                "SELECT game_id, scheduled_at FROM games WHERE sport = ? AND season = ? "
                "AND substr(game_id, 1, ?) = ? AND ? IN (home_team_id, away_team_id)",
                (Sport.NFL.value, str(r.season), len(prefix), prefix, team)).fetchall()
            if len(games) != 1:
                raise RostersRejected(f"line {r.line}: no unique stored game for {r.team} "
                                      f"week {r.week}")
            if datetime.fromisoformat(games[0][1]) <= g.acquired_at:
                late += 1
                continue
            pid = scoped_player_id(r.gsis_id)
            known = db.execute("SELECT sport FROM players WHERE player_id = ?", (pid,)).fetchone()
            if known is None:
                store.add_player(pid, Sport.NFL, r.name)
                added += 1
            elif known[0] != Sport.NFL.value:
                raise RostersRejected(f"{pid}: player exists for another sport")
            rows.append((pid, games[0][0], team))
        fetch_id = (store.record_participations(PROVIDER_ID, source_ref, g.acquired_at, rows)
                    if rows else None)
    return RosterImport(g.grant_id, result.audit_id, fetch_id, len(rows), added, late,
                        parsed.skipped_status, parsed.quarantined)
