"""Admission-gated import of nflverse NFL injury reports (issue #89).

Source: nflverse-data release ``injuries`` asset ``injuries_<season>.csv``
(CC BY 4.0 per nflverse; owner decisions #82/#84/#89). Format from the
nflreadr injuries dictionary and the file header.

Only the official game status (``report_status``) is used. A blank status
(practice report only) is skipped, never read as "available". Reports are
pre-game evidence: a report whose game had kicked off by the acquisition time
is skipped, and everything is recorded at the acquisition time, never
backdated (the optional ``date_modified`` column is ignored).
"""
import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime

from .artifacts import ArtifactAdmission
from .history import Sport
from .nflverse_schedule import GAME_PREFIX, team_id as scoped_team_id
from .nflverse_stats import PROVIDER_ID, player_id as scoped_player_id

SOURCE_ID = "nflverse-injuries"
PURPOSE = "nfl-injury-report"
MAX_BYTES = 16 * 1024 * 1024
MAX_ROWS = 50_000
REQUIRED = ("season", "season_type", "team", "week", "gsis_id", "full_name",
            "report_primary_injury", "report_status")
STATUS = {"Out": "out", "Doubtful": "doubtful", "Questionable": "questionable"}

_PLAYER = re.compile(r"00-[0-9]{7}")
_TEAM = re.compile(r"[A-Z]{2,3}")
_INT = re.compile(r"[1-9][0-9]{0,3}")


class InjuriesRejected(ValueError):
    """The whole file or import was refused."""


@dataclass(frozen=True)
class InjuryRow:
    line: int
    gsis_id: str
    name: str
    season: int
    week: int
    team: str
    status: str            # out / doubtful / questionable
    reason: str | None     # primary injury, display only


@dataclass(frozen=True)
class ParsedInjuries:
    rows: tuple[InjuryRow, ...]
    no_game_status: int                        # practice-report-only rows skipped
    quarantined: tuple[tuple[int, str], ...]


def parse_injuries(body: bytes) -> ParsedInjuries:
    if type(body) is not bytes or not 1 <= len(body) <= MAX_BYTES:
        raise InjuriesRejected("body must be 1 byte to 16 MiB")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise InjuriesRejected("not UTF-8") from None
    reader = csv.DictReader(io.StringIO(text.removeprefix("﻿"), newline=""), strict=True)
    header = reader.fieldnames or []
    if len(set(header)) != len(header):
        raise InjuriesRejected("duplicate column")
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise InjuriesRejected(f"schema drift: missing {', '.join(missing)}")
    rows, quarantined, seen, blank, total = [], [], set(), 0, 0
    try:
        for row in reader:
            line = reader.line_num
            total += 1
            if total > MAX_ROWS:
                raise InjuriesRejected("too many rows")
            if None in row or None in row.values():
                raise InjuriesRejected(f"line {line}: wrong field count")
            if not (_INT.fullmatch(row["season"]) and _INT.fullmatch(row["week"])):
                raise InjuriesRejected(f"line {line}: invalid season or week")
            if row["season_type"] not in ("REG", "POST") or not _TEAM.fullmatch(row["team"]):
                raise InjuriesRejected(f"line {line}: invalid season_type or team")
            status = row["report_status"]
            if status == "":
                blank += 1
                continue
            if status not in STATUS:
                raise InjuriesRejected(f"line {line}: unknown report_status")
            if not _PLAYER.fullmatch(row["gsis_id"]):
                quarantined.append((line, "unrecognised player id"))
                continue
            name = row["full_name"]
            if not name.strip() or len(name) > 128 or any(ord(c) < 32 for c in name):
                raise InjuriesRejected(f"line {line}: invalid player name")
            reason = row["report_primary_injury"] or None
            if reason is not None and (len(reason) > 200 or any(ord(c) < 32 for c in reason)):
                raise InjuriesRejected(f"line {line}: invalid injury text")
            key = (row["gsis_id"], row["season"], row["week"], row["season_type"])
            if key in seen:
                raise InjuriesRejected(f"line {line}: duplicate player/week report")
            seen.add(key)
            rows.append(InjuryRow(line, row["gsis_id"], name, int(row["season"]),
                                  int(row["week"]), row["team"], STATUS[status], reason))
    except csv.Error as e:
        raise InjuriesRejected(f"malformed CSV: {e}") from None
    if total == 0:
        raise InjuriesRejected("no rows")
    return ParsedInjuries(tuple(rows), blank, tuple(quarantined))


@dataclass(frozen=True)
class InjuryImport:
    grant_id: str
    audit_id: int
    fetch_id: int | None        # None when no report was pre-game
    recorded: int
    players_added: int
    no_game_status: int
    after_kickoff: int          # reports skipped: game already started at acquisition
    quarantined: tuple[tuple[int, str], ...]


def import_injuries(admission: ArtifactAdmission, store, tenant_id: str, session_id: str,
                    grant_id: str, body: bytes, *, as_of: datetime) -> InjuryImport:
    """Admit, parse, match each report to its stored game, record pre-game reports."""
    result = admission.admit(tenant_id, session_id, grant_id, PURPOSE, body, as_of=as_of)
    if not result.allowed or result.grant is None or result.body is None:
        raise InjuriesRejected(f"admission refused: {result.reason}")
    g = result.grant
    if g.source_id != SOURCE_ID:
        raise InjuriesRejected("unexpected source")
    parsed = parse_injuries(result.body)
    source_ref = f"{g.source_id}:{g.revision}:{g.asset_id}:{g.grant_id}"
    reports, added, late = [], 0, 0
    with store._tx():
        db = store.db
        if db.execute("SELECT 1 FROM fetches WHERE provider_id = ? AND source_ref = ?",
                      (PROVIDER_ID, source_ref)).fetchone():
            raise InjuriesRejected("snapshot already imported")
        for r in parsed.rows:
            team = scoped_team_id(r.team)
            prefix = f"{GAME_PREFIX}{r.season}_{r.week:02d}_"
            games = db.execute(
                "SELECT game_id, scheduled_at FROM games WHERE sport = ? AND season = ? "
                "AND substr(game_id, 1, ?) = ? AND ? IN (home_team_id, away_team_id)",
                (Sport.NFL.value, str(r.season), len(prefix), prefix, team)).fetchall()
            if len(games) != 1:
                raise InjuriesRejected(f"line {r.line}: no unique stored game for {r.team} "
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
                raise InjuriesRejected(f"{pid}: player exists for another sport")
            reports.append((pid, games[0][0], r.status, r.reason))
        fetch_id = (store.record_availability(PROVIDER_ID, source_ref, g.acquired_at, reports)
                    if reports else None)
    return InjuryImport(g.grant_id, result.audit_id, fetch_id, len(reports), added,
                        parsed.no_game_status, late, parsed.quarantined)
