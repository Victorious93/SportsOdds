"""Normalized research store with source provenance and atomic quota reservation.

SQLite (stdlib) is used for local development and tests. The schema avoids
SQLite-only types so it can be ported to the PostgreSQL target; that port is
not done here. Observations and fetch records are append-only: corrections
are new fetches, and reads take the most recent fetch per game.
"""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

from .history import Observation, Sport
from .policy import ProviderBudget

SCHEMA = """
CREATE TABLE IF NOT EXISTS providers (
    provider_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    free_access_verified INTEGER NOT NULL DEFAULT 0 CHECK (free_access_verified IN (0, 1)),
    monthly_limit INTEGER CHECK (monthly_limit IS NULL OR monthly_limit >= 0)
);
CREATE TABLE IF NOT EXISTS quota_usage (
    provider_id TEXT NOT NULL REFERENCES providers(provider_id),
    period TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0 CHECK (used >= 0),
    PRIMARY KEY (provider_id, period)
);
CREATE TABLE IF NOT EXISTS fetches (
    fetch_id INTEGER PRIMARY KEY,
    provider_id TEXT NOT NULL REFERENCES providers(provider_id),
    source_ref TEXT NOT NULL,
    retrieved_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS teams (
    team_id TEXT PRIMARY KEY,
    sport TEXT NOT NULL CHECK (sport IN ('NBA', 'NFL', 'MLB')),
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS players (
    player_id TEXT PRIMARY KEY,
    sport TEXT NOT NULL CHECK (sport IN ('NBA', 'NFL', 'MLB')),
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS games (
    game_id TEXT PRIMARY KEY,
    sport TEXT NOT NULL CHECK (sport IN ('NBA', 'NFL', 'MLB')),
    season TEXT NOT NULL,
    scheduled_at TEXT NOT NULL,
    home_team_id TEXT NOT NULL REFERENCES teams(team_id),
    away_team_id TEXT NOT NULL REFERENCES teams(team_id),
    CHECK (home_team_id <> away_team_id)
);
CREATE TABLE IF NOT EXISTS observations (
    player_id TEXT NOT NULL REFERENCES players(player_id),
    game_id TEXT NOT NULL REFERENCES games(game_id),
    metric TEXT NOT NULL,
    value TEXT,  -- exact decimal text; NULL means eligible game, value unavailable
    fetch_id INTEGER NOT NULL REFERENCES fetches(fetch_id),
    PRIMARY KEY (player_id, game_id, metric, fetch_id)
);
CREATE TABLE IF NOT EXISTS dispatch_log (
    request_id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL,
    period TEXT NOT NULL,
    units INTEGER NOT NULL,
    url TEXT NOT NULL,  -- credential-free by transport validation
    logged_at TEXT NOT NULL,
    outcome TEXT NOT NULL,
    detail TEXT NOT NULL,  -- redacted
    fetch_id INTEGER REFERENCES fetches(fetch_id)
);
CREATE TRIGGER IF NOT EXISTS dispatch_log_immutable_u BEFORE UPDATE ON dispatch_log
BEGIN SELECT RAISE(ABORT, 'dispatch_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS dispatch_log_immutable_d BEFORE DELETE ON dispatch_log
BEGIN SELECT RAISE(ABORT, 'dispatch_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS observations_immutable_u BEFORE UPDATE ON observations
BEGIN SELECT RAISE(ABORT, 'observations are append-only'); END;
CREATE TRIGGER IF NOT EXISTS observations_immutable_d BEFORE DELETE ON observations
BEGIN SELECT RAISE(ABORT, 'observations are append-only'); END;
CREATE TRIGGER IF NOT EXISTS fetches_immutable_u BEFORE UPDATE ON fetches
BEGIN SELECT RAISE(ABORT, 'fetches are append-only'); END;
CREATE TRIGGER IF NOT EXISTS fetches_immutable_d BEFORE DELETE ON fetches
BEGIN SELECT RAISE(ABORT, 'fetches are append-only'); END;
"""


def _ts(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("timezone-aware timestamp required")
    # Uniform UTC text so lexical order equals chronological order.
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


class Store:
    def __init__(self, path: str = ":memory:"):
        # Autocommit mode; transactions are explicit below.
        self.db = sqlite3.connect(path, isolation_level=None, timeout=10)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def _tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # Provider budget -----------------------------------------------------
    def configure_provider(self, provider_id: str, enabled: bool,
                           free_access_verified: bool, monthly_limit: int | None) -> None:
        if monthly_limit is not None and (type(monthly_limit) is not int or monthly_limit < 0):
            raise ValueError("monthly_limit must be a non-negative int or None")
        self.db.execute(
            "INSERT INTO providers VALUES (?, ?, ?, ?) ON CONFLICT(provider_id) DO UPDATE SET "
            "enabled=excluded.enabled, free_access_verified=excluded.free_access_verified, "
            "monthly_limit=excluded.monthly_limit",
            (provider_id, int(enabled), int(free_access_verified), monthly_limit))

    def reserve(self, provider_id: str, period: str, units: int = 1) -> bool:
        """Atomically reserve units before dispatch. Fails closed.

        Reserved units count as used whether or not the request succeeds;
        there is no refund, so a quota can never be over-spent.
        """
        if type(units) is not int or units <= 0 or not period:
            return False
        with self._tx():
            self.db.execute("INSERT OR IGNORE INTO quota_usage (provider_id, period, used) "
                            "SELECT provider_id, ?, 0 FROM providers WHERE provider_id = ?",
                            (period, provider_id))
            cur = self.db.execute(
                "UPDATE quota_usage SET used = used + ? WHERE provider_id = ? AND period = ? "
                "AND EXISTS (SELECT 1 FROM providers p WHERE p.provider_id = quota_usage.provider_id "
                "AND p.enabled = 1 AND p.free_access_verified = 1 AND p.monthly_limit IS NOT NULL "
                "AND quota_usage.used + ? <= p.monthly_limit)",
                (units, provider_id, period, units))
            return cur.rowcount == 1

    def budget(self, provider_id: str, period: str) -> ProviderBudget:
        """Snapshot for advisory preflight; reserve() remains the authority."""
        row = self.db.execute("SELECT enabled, free_access_verified, monthly_limit FROM providers "
                              "WHERE provider_id = ?", (provider_id,)).fetchone()
        if row is None:
            return ProviderBudget()
        return ProviderBudget(bool(row[0]), bool(row[1]), row[2], self.used(provider_id, period))

    def log_dispatch(self, request_id: str, provider_id: str, period: str, units: int, url: str,
                     logged_at: datetime, outcome: str, detail: str, fetch_id: int | None = None) -> None:
        self.db.execute("INSERT INTO dispatch_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (request_id, provider_id, period, units, url, _ts(logged_at),
                         outcome, detail, fetch_id))

    def used(self, provider_id: str, period: str) -> int:
        row = self.db.execute("SELECT used FROM quota_usage WHERE provider_id = ? AND period = ?",
                              (provider_id, period)).fetchone()
        return row[0] if row else 0

    # Reference data ------------------------------------------------------
    def add_team(self, team_id: str, sport: Sport, name: str) -> None:
        self.db.execute("INSERT INTO teams VALUES (?, ?, ?)", (team_id, sport.value, name))

    def add_player(self, player_id: str, sport: Sport, name: str) -> None:
        self.db.execute("INSERT INTO players VALUES (?, ?, ?)", (player_id, sport.value, name))

    def add_game(self, game_id: str, sport: Sport, season: str, scheduled_at: datetime,
                 home_team_id: str, away_team_id: str) -> None:
        with self._tx():
            sports = {r[0] for r in self.db.execute(
                "SELECT sport FROM teams WHERE team_id IN (?, ?)", (home_team_id, away_team_id))}
            if sports != {sport.value}:
                raise ValueError("teams must exist and match the game's sport")
            self.db.execute("INSERT INTO games VALUES (?, ?, ?, ?, ?, ?)",
                            (game_id, sport.value, season, _ts(scheduled_at),
                             home_team_id, away_team_id))

    # Ingestion -----------------------------------------------------------
    def record_fetch(self, provider_id: str, source_ref: str, retrieved_at: datetime,
                     rows: list[tuple[str, str, str, Decimal | None]]) -> int:
        """Record one provider response and its (player, game, metric, value) rows atomically."""
        if not source_ref:
            raise ValueError("source_ref required for provenance")
        for _, _, metric, value in rows:
            if not metric or (value is not None and (not isinstance(value, Decimal) or not value.is_finite())):
                raise ValueError("metric and finite Decimal or None value required")
        with self._tx():
            cur = self.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                (provider_id, source_ref, _ts(retrieved_at)))
            fetch_id = cur.lastrowid
            for player_id, game_id, metric, value in rows:
                ok = self.db.execute(
                    "SELECT 1 FROM players p JOIN games g ON g.sport = p.sport "
                    "WHERE p.player_id = ? AND g.game_id = ?", (player_id, game_id)).fetchone()
                if not ok:
                    raise ValueError(f"unknown or cross-sport player/game {player_id}/{game_id}")
                self.db.execute("INSERT INTO observations VALUES (?, ?, ?, ?, ?)",
                                (player_id, game_id, metric,
                                 None if value is None else str(value), fetch_id))
            return fetch_id

    def observations(self, player_id: str, metric: str, season: str,
                     as_of: datetime) -> list[tuple[Observation, int]]:
        """Latest-known value per game, as known at ``as_of`` (no look-ahead).

        Returns (Observation, fetch_id) pairs so every value stays attributable.
        Fetch ordering uses retrieved_at, then fetch_id. All timestamps are
        stored as uniform UTC text, so text order is chronological order.
        """
        cutoff = _ts(as_of)
        rows = self.db.execute(
            """
            SELECT g.game_id, g.scheduled_at, o.value, o.fetch_id
            FROM observations o
            JOIN fetches f ON f.fetch_id = o.fetch_id
            JOIN games g ON g.game_id = o.game_id
            WHERE o.player_id = ? AND o.metric = ? AND g.season = ?
              AND g.scheduled_at < ? AND f.retrieved_at <= ?
              AND NOT EXISTS (
                SELECT 1 FROM observations o2 JOIN fetches f2 ON f2.fetch_id = o2.fetch_id
                WHERE o2.player_id = o.player_id AND o2.game_id = o.game_id
                  AND o2.metric = o.metric AND f2.retrieved_at <= ?
                  AND (f2.retrieved_at > f.retrieved_at
                       OR (f2.retrieved_at = f.retrieved_at AND f2.fetch_id > f.fetch_id)))
            """, (player_id, metric, season, cutoff, cutoff, cutoff)).fetchall()
        return [(Observation(gid, datetime.fromisoformat(at), None if v is None else Decimal(v)), fid)
                for gid, at, v, fid in rows]
