"""Admission-gated import of nflverse weekly NFL player stats (issue #84).

Source: the nflverse-data release ``stats_player`` asset
``stats_player_week_<season>.csv`` (CC BY 4.0 per nflverse; owner decision
#82, extended in #84). The column names come from the file's own header.
Each row carries ``game_id``, ``team`` and ``opponent_team``; the importer
enforces that the two teams are exactly the stored schedule game's teams, so
the game-side team is checked rather than assumed.

Games must already be in the Store from ``nflverse_schedule.store_schedule``.
Missing rows stay missing: nothing is turned into zero, and completeness of
a player's eligible games is established by coverage manifests, not here.
Stdlib only; no file paths or network IO.
"""
import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .artifacts import ArtifactAdmission
from .history import Sport
from .nflverse_schedule import game_id as scoped_game_id, team_id as scoped_team_id

SOURCE_ID = "nflverse-stats-player"
PURPOSE = "nfl-player-stats"
PROVIDER_ID = "nflverse"
PLAYER_PREFIX = "nflverse:nfl:player:"
MAX_BYTES = 32 * 1024 * 1024
MAX_ROWS = 100_000
METRICS = ("completions", "attempts", "passing_yards", "passing_tds", "passing_interceptions",
           "carries", "rushing_yards", "rushing_tds", "receptions", "targets",
           "receiving_yards", "receiving_tds")
REQUIRED = ("player_id", "player_display_name", "season", "week", "season_type", "game_id",
            "team", "opponent_team", *METRICS)

_PLAYER = re.compile(r"00-[0-9]{7}")
_GAME = re.compile(r"(\d{4})_(\d{2})_([A-Z]{2,3})_([A-Z]{2,3})")
_TEAM = re.compile(r"[A-Z]{2,3}")
_COUNT = re.compile(r"-?(0|[1-9][0-9]{0,4})")


class StatsRejected(ValueError):
    """The whole file or import was refused."""


def player_id(gsis_id: str) -> str:
    """Source-scoped player ID; never merged with other sources' IDs."""
    if not isinstance(gsis_id, str) or not _PLAYER.fullmatch(gsis_id):
        raise ValueError("invalid nflverse player id")
    return PLAYER_PREFIX + gsis_id


@dataclass(frozen=True)
class StatRow:
    player_id: str          # source GSIS ID
    name: str
    game_id: str            # source game ID
    season: int
    team: str
    opponent: str
    values: tuple[tuple[str, Decimal], ...]   # (metric, value) in METRICS order


@dataclass(frozen=True)
class ParsedStats:
    rows: tuple[StatRow, ...]
    quarantined: tuple[tuple[int, str], ...]  # (CSV line, reason)


def parse_player_stats(body: bytes) -> ParsedStats:
    if type(body) is not bytes or not 1 <= len(body) <= MAX_BYTES:
        raise StatsRejected("body must be 1 byte to 32 MiB")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise StatsRejected("not UTF-8") from None
    reader = csv.DictReader(io.StringIO(text.removeprefix("﻿"), newline=""), strict=True)
    header = reader.fieldnames or []
    if len(set(header)) != len(header):
        raise StatsRejected("duplicate column")
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise StatsRejected(f"schema drift: missing {', '.join(missing)}")
    rows, quarantined, seen = [], [], set()
    try:
        for row in reader:
            line = reader.line_num
            if len(rows) + len(quarantined) >= MAX_ROWS:
                raise StatsRejected("too many rows")
            if None in row or None in row.values():
                raise StatsRejected(f"line {line}: wrong field count")
            m = _GAME.fullmatch(row["game_id"])
            if not m or row["season"] != m.group(1) or row["week"].lstrip("0") != m.group(2).lstrip("0"):
                raise StatsRejected(f"line {line}: game_id does not match season/week")
            team, opp = row["team"], row["opponent_team"]
            if not (_TEAM.fullmatch(team) and _TEAM.fullmatch(opp)) or {team, opp} != {m.group(3), m.group(4)}:
                raise StatsRejected(f"line {line}: team/opponent do not match game_id")
            if row["season_type"] not in ("REG", "POST"):
                raise StatsRejected(f"line {line}: invalid season_type")
            values = []
            for metric in METRICS:
                if not _COUNT.fullmatch(row[metric]):
                    raise StatsRejected(f"line {line}: {metric} is not an integer count")
                values.append((metric, Decimal(row[metric])))
            pid = row["player_id"]
            if pid == "":
                quarantined.append((line, "no player id"))
                continue
            if not _PLAYER.fullmatch(pid):
                quarantined.append((line, "unrecognised player id"))
                continue
            name = row["player_display_name"]
            if not name.strip() or len(name) > 128 or any(ord(c) < 32 for c in name):
                raise StatsRejected(f"line {line}: invalid player name")
            if (pid, row["game_id"]) in seen:
                raise StatsRejected(f"line {line}: duplicate player/game row")
            seen.add((pid, row["game_id"]))
            rows.append(StatRow(pid, name, row["game_id"], int(m.group(1)), team, opp,
                                tuple(values)))
    except csv.Error as e:
        raise StatsRejected(f"malformed CSV: {e}") from None
    if not rows:
        raise StatsRejected("no attributable rows")
    return ParsedStats(tuple(rows), tuple(quarantined))


@dataclass(frozen=True)
class StatsImport:
    grant_id: str
    audit_id: int
    participation_fetch_id: int
    stats_fetch_id: int
    players_added: int
    rows: int                                  # player-game rows recorded
    quarantined: tuple[tuple[int, str], ...]


def import_player_stats(admission: ArtifactAdmission, store, tenant_id: str, session_id: str,
                        grant_id: str, body: bytes, *, as_of: datetime) -> StatsImport:
    """Admit, parse, check against the stored schedule, then record atomically.

    Provenance: participations and observations are recorded as fetched at
    the grant's acquisition time, with ``source_ref`` naming grant, revision
    and asset. A snapshot (same source_ref) is imported at most once.
    """
    result = admission.admit(tenant_id, session_id, grant_id, PURPOSE, body, as_of=as_of)
    if not result.allowed or result.grant is None or result.body is None:
        raise StatsRejected(f"admission refused: {result.reason}")
    g = result.grant
    if g.source_id != SOURCE_ID:
        raise StatsRejected("unexpected source")
    parsed = parse_player_stats(result.body)
    source_ref = f"{g.source_id}:{g.revision}:{g.asset_id}:{g.grant_id}"
    participations, observations, added = [], [], 0
    with store._tx():
        db = store.db
        if db.execute("SELECT 1 FROM fetches WHERE provider_id = ? AND source_ref = ?",
                      (PROVIDER_ID, source_ref)).fetchone():
            raise StatsRejected("snapshot already imported")
        for r in parsed.rows:
            gid = scoped_game_id(r.game_id)
            game = db.execute("SELECT sport, season, scheduled_at, home_team_id, away_team_id "
                              "FROM games WHERE game_id = ?", (gid,)).fetchone()
            if game is None:
                raise StatsRejected(f"{r.game_id}: game not in the Store (import the schedule first)")
            if game[0] != Sport.NFL.value or game[1] != str(r.season):
                raise StatsRejected(f"{r.game_id}: stored game sport or season differs")
            if datetime.fromisoformat(game[2]) >= g.acquired_at:
                raise StatsRejected(f"{r.game_id}: not played before acquisition")
            if {game[3], game[4]} != {scoped_team_id(r.team), scoped_team_id(r.opponent)}:
                raise StatsRejected(f"{r.game_id}: teams differ from the stored game")
            pid = player_id(r.player_id)
            known = db.execute("SELECT sport FROM players WHERE player_id = ?", (pid,)).fetchone()
            if known is None:
                store.add_player(pid, Sport.NFL, r.name)
                added += 1
            elif known[0] != Sport.NFL.value:
                raise StatsRejected(f"{pid}: player exists for another sport")
            participations.append((pid, gid, scoped_team_id(r.team)))
            observations.extend((pid, gid, metric, value) for metric, value in r.values)
        part_id = store.record_participations(PROVIDER_ID, source_ref, g.acquired_at, participations)
        stats_id = store.record_fetch(PROVIDER_ID, source_ref, g.acquired_at, observations)
    return StatsImport(g.grant_id, result.audit_id, part_id, stats_id, added, len(parsed.rows),
                       parsed.quarantined)
