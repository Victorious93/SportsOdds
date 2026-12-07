"""Admission-gated import of nflverse NFL injury reports (issue #89).

Source: nflverse-data release ``injuries`` asset ``injuries_<season>.csv``
(CC BY 4.0 per nflverse; owner decisions #82/#84/#89). Format from the
nflreadr injuries dictionary and the file header.

Only the official game status (``report_status``) is used. A blank status
(practice report only) is not itself recorded. Owner decision #94: players
``ACT`` on a pre-game roster (``nflverse_rosters``) whose team's report was
captured and who are not listed Out/Doubtful/Questionable are recorded as
``available`` (derived, with its own provenance). Reports are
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
from .store import _ts
from .nflverse_schedule import GAME_PREFIX, team_id as scoped_team_id
from .nflverse_stats import PLAYER_PREFIX, PROVIDER_ID, player_id as scoped_player_id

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
    captured: frozenset[tuple[int, int, str]] = frozenset()   # (season, week, team) with any row
    unresolved: frozenset[tuple[int, int, str]] = frozenset()  # a status row lacked a usable id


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
    captured, unresolved = set(), set()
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
            team_week = (int(row["season"]), int(row["week"]), row["team"])
            captured.add(team_week)
            status = row["report_status"]
            if status == "":
                blank += 1
                continue
            if status not in STATUS:
                raise InjuriesRejected(f"line {line}: unknown report_status")
            if not _PLAYER.fullmatch(row["gsis_id"]):
                quarantined.append((line, "unrecognised player id"))
                unresolved.add(team_week)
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
    return ParsedInjuries(tuple(rows), blank, tuple(quarantined), frozenset(captured),
                          frozenset(unresolved))


DERIVED_REASON = "derived: active roster, not on captured injury report"
ROSTER_SOURCE_PREFIX = "nflverse-weekly-rosters:"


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
    derived_fetch_id: int | None = None
    derived_available: int = 0  # owner decision #94


def _game_for(db, season: int, week: int, team: str):
    prefix = f"{GAME_PREFIX}{season}_{week:02d}_"
    return db.execute(
        "SELECT game_id, scheduled_at FROM games WHERE sport = ? AND season = ? "
        "AND substr(game_id, 1, ?) = ? AND ? IN (home_team_id, away_team_id)",
        (Sport.NFL.value, str(season), len(prefix), prefix, scoped_team_id(team))).fetchall()


def _active_roster(db, game_id: str, team: str, known_by: str) -> list[str]:
    """Players whose latest nflverse roster participation for the game, known by
    ``known_by``, is on ``team``. Other sources' participation is not used."""
    rows = db.execute(
        "SELECT p.player_id, p.team_id FROM participations p JOIN fetches f USING (fetch_id) "
        "WHERE p.game_id = ? AND f.provider_id = ? AND substr(f.source_ref, 1, ?) = ? "
        "AND f.retrieved_at <= ? ORDER BY f.retrieved_at, f.fetch_id",
        (game_id, PROVIDER_ID, len(ROSTER_SOURCE_PREFIX), ROSTER_SOURCE_PREFIX,
         known_by)).fetchall()
    latest = {}
    for player, team_id in rows:
        latest[player] = team_id
    return sorted(p for p, t in latest.items() if t == scoped_team_id(team))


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
    derived_ref = source_ref + ":derived-available"
    reports, added, late = [], 0, 0
    with store._tx():
        db = store.db
        if db.execute("SELECT 1 FROM fetches WHERE provider_id = ? AND source_ref IN (?, ?)",
                      (PROVIDER_ID, source_ref, derived_ref)).fetchone():
            raise InjuriesRejected("snapshot already imported")
        for r in parsed.rows:
            games = _game_for(db, r.season, r.week, r.team)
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
        # Owner decision #94: derive "available" for ACT roster players of each
        # captured team-week whose game has not started and who are not listed.
        listed = {(r.season, r.week, r.team, r.gsis_id) for r in parsed.rows}
        known_by = _ts(g.acquired_at)  # same text form as stored retrieved_at
        derived = []
        for season, week, team in sorted(parsed.captured - parsed.unresolved):
            games = _game_for(db, season, week, team)
            if len(games) != 1:
                raise InjuriesRejected(f"no unique stored game for {team} week {week}")
            game_id, kickoff = games[0]
            if datetime.fromisoformat(kickoff) <= g.acquired_at:
                continue
            for pid in _active_roster(db, game_id, team, known_by):
                if (season, week, team, pid.removeprefix(PLAYER_PREFIX)) not in listed:
                    derived.append((pid, game_id, "available", DERIVED_REASON))
        derived_id = (store.record_availability(PROVIDER_ID, derived_ref, g.acquired_at, derived)
                      if derived else None)
    return InjuryImport(g.grant_id, result.audit_id, fetch_id, len(reports), added,
                        parsed.no_game_status, late, parsed.quarantined, derived_id, len(derived))
