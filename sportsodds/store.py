"""Normalized research store with source provenance and atomic quota reservation.

SQLite (stdlib) is used for local development and tests. The schema avoids
SQLite-only types so it can be ported to the PostgreSQL target; that port is
not done here. Observations and fetch records are append-only: corrections
are new fetches, and reads take the most recent fetch per game.
"""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from .history import Observation, Sport
from .policy import ProviderBudget
from .session_policy import AccessTier, ConnectionType, Profile, Session

ODDS_API_PROVIDER_ID = "the_odds_api"
OPERATOR_REVIEWED_NEWS = "operator-reviewed-news"
GDELT_DISCOVERY_NEWS = "gdelt-discovery"

SCHEMA = """
-- One row per provider billing/account quota scope (canonical quota_subject
-- assigned by trusted administrators), shared by every session and profile
-- that uses that account. Never per session or per key.
CREATE TABLE IF NOT EXISTS quota_scopes (
    provider_id TEXT NOT NULL CHECK (provider_id <> ''),
    quota_subject TEXT NOT NULL CHECK (quota_subject <> ''),
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    free_access_verified INTEGER NOT NULL DEFAULT 0 CHECK (free_access_verified IN (0, 1)),
    monthly_limit INTEGER CHECK (monthly_limit IS NULL OR monthly_limit >= 0),
    PRIMARY KEY (provider_id, quota_subject)
);
CREATE TABLE IF NOT EXISTS quota_usage (
    provider_id TEXT NOT NULL,
    quota_subject TEXT NOT NULL,
    period TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0 CHECK (used >= 0),
    PRIMARY KEY (provider_id, quota_subject, period),
    FOREIGN KEY (provider_id, quota_subject) REFERENCES quota_scopes(provider_id, quota_subject)
);
CREATE TABLE IF NOT EXISTS profiles (
    profile_id TEXT PRIMARY KEY CHECK (profile_id <> ''),
    tenant_id TEXT NOT NULL CHECK (tenant_id <> ''),
    provider_id TEXT NOT NULL,
    connection_type TEXT NOT NULL CHECK (connection_type IN ('api', 'mcp', 'fleet')),
    tier TEXT NOT NULL CHECK (tier IN ('free', 'paid', 'local')),
    credential_ref TEXT NOT NULL,  -- opaque vault reference, never a secret
    quota_subject TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    terms_verified INTEGER NOT NULL DEFAULT 0 CHECK (terms_verified IN (0, 1)),
    operations TEXT NOT NULL DEFAULT ''  -- newline-separated allow-list
);
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY CHECK (session_id <> ''),
    tenant_id TEXT NOT NULL CHECK (tenant_id <> ''),
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1))
);
CREATE TABLE IF NOT EXISTS session_profiles (
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    profile_id TEXT NOT NULL REFERENCES profiles(profile_id),
    PRIMARY KEY (session_id, profile_id)
);
CREATE TABLE IF NOT EXISTS fetches (
    fetch_id INTEGER PRIMARY KEY,
    provider_id TEXT NOT NULL CHECK (provider_id <> ''),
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
    session_id TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    quota_subject TEXT NOT NULL,
    period TEXT NOT NULL,
    units INTEGER NOT NULL,
    url TEXT NOT NULL,  -- credential-free by transport validation
    logged_at TEXT NOT NULL,
    outcome TEXT NOT NULL,
    detail TEXT NOT NULL,  -- redacted
    fetch_id INTEGER REFERENCES fetches(fetch_id)
);
CREATE TABLE IF NOT EXISTS availability_reports (
    player_id TEXT NOT NULL REFERENCES players(player_id),
    game_id TEXT NOT NULL REFERENCES games(game_id),
    status TEXT NOT NULL CHECK (status IN
        ('available', 'questionable', 'doubtful', 'out', 'unknown')),
    reason TEXT CHECK (reason IS NULL OR length(reason) <= 200),  -- untrusted provider text
    fetch_id INTEGER NOT NULL REFERENCES fetches(fetch_id),
    PRIMARY KEY (player_id, game_id, fetch_id)
);
CREATE TRIGGER IF NOT EXISTS availability_immutable_u BEFORE UPDATE ON availability_reports
BEGIN SELECT RAISE(ABORT, 'availability_reports are append-only'); END;
CREATE TRIGGER IF NOT EXISTS availability_immutable_d BEFORE DELETE ON availability_reports
BEGIN SELECT RAISE(ABORT, 'availability_reports are append-only'); END;
-- Keep checked players for audit. No-item discovery is not evidence without
-- an explicit review note from a trusted caller. All stored text is untrusted.
CREATE TABLE IF NOT EXISTS news_checks (
    player_id TEXT NOT NULL REFERENCES players(player_id),
    fetch_id INTEGER NOT NULL REFERENCES fetches(fetch_id),
    empty_review_note TEXT,
    reviewed_at TEXT,
    PRIMARY KEY (player_id, fetch_id)
);
CREATE TABLE IF NOT EXISTS news_items (
    item_id INTEGER PRIMARY KEY,
    player_id TEXT NOT NULL REFERENCES players(player_id),
    headline TEXT NOT NULL CHECK (length(headline) BETWEEN 1 AND 300),
    url TEXT NOT NULL CHECK (url LIKE 'https://%' AND length(url) <= 2000),
    published_at TEXT NOT NULL,
    fetch_id INTEGER NOT NULL REFERENCES fetches(fetch_id)
);
CREATE INDEX IF NOT EXISTS news_items_by_check ON news_items(player_id, fetch_id);
CREATE TRIGGER IF NOT EXISTS news_checks_immutable_u BEFORE UPDATE ON news_checks
BEGIN SELECT RAISE(ABORT, 'news_checks are append-only'); END;
CREATE TRIGGER IF NOT EXISTS news_checks_immutable_d BEFORE DELETE ON news_checks
BEGIN SELECT RAISE(ABORT, 'news_checks are append-only'); END;
CREATE TRIGGER IF NOT EXISTS news_items_immutable_u BEFORE UPDATE ON news_items
BEGIN SELECT RAISE(ABORT, 'news_items are append-only'); END;
CREATE TRIGGER IF NOT EXISTS news_items_immutable_d BEFORE DELETE ON news_items
BEGIN SELECT RAISE(ABORT, 'news_items are append-only'); END;
CREATE TABLE IF NOT EXISTS watches (
    watch_id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL CHECK (tenant_id <> ''),
    player_id TEXT NOT NULL REFERENCES players(player_id),
    game_id TEXT NOT NULL REFERENCES games(game_id),
    metric TEXT NOT NULL CHECK (metric <> ''),
    direction TEXT NOT NULL CHECK (direction IN ('over', 'under')),
    created_at TEXT NOT NULL,
    removed_at TEXT CHECK (removed_at IS NULL OR removed_at >= created_at)
);
-- Watches are never deleted; the only allowed change is setting removed_at once.
CREATE TRIGGER IF NOT EXISTS watches_no_delete BEFORE DELETE ON watches
BEGIN SELECT RAISE(ABORT, 'watches are never deleted'); END;
CREATE TRIGGER IF NOT EXISTS watches_remove_once BEFORE UPDATE ON watches
WHEN OLD.removed_at IS NOT NULL OR NEW.removed_at IS NULL
  OR NEW.watch_id IS NOT OLD.watch_id OR NEW.tenant_id IS NOT OLD.tenant_id
  OR NEW.player_id IS NOT OLD.player_id OR NEW.game_id IS NOT OLD.game_id
  OR NEW.metric IS NOT OLD.metric OR NEW.direction IS NOT OLD.direction
  OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'a watch can only be removed, once'); END;
CREATE TABLE IF NOT EXISTS pitching_roles (
    player_id TEXT NOT NULL REFERENCES players(player_id),
    game_id TEXT NOT NULL REFERENCES games(game_id),
    role TEXT NOT NULL CHECK (role IN ('start', 'relief')),
    fetch_id INTEGER NOT NULL REFERENCES fetches(fetch_id),
    PRIMARY KEY (player_id, game_id, fetch_id)
);
CREATE TRIGGER IF NOT EXISTS pitching_roles_immutable_u BEFORE UPDATE ON pitching_roles
BEGIN SELECT RAISE(ABORT, 'pitching_roles are append-only'); END;
CREATE TRIGGER IF NOT EXISTS pitching_roles_immutable_d BEFORE DELETE ON pitching_roles
BEGIN SELECT RAISE(ABORT, 'pitching_roles are append-only'); END;
CREATE TABLE IF NOT EXISTS participations (
    player_id TEXT NOT NULL REFERENCES players(player_id),
    game_id TEXT NOT NULL REFERENCES games(game_id),
    team_id TEXT NOT NULL REFERENCES teams(team_id),  -- the player's team in that game
    fetch_id INTEGER NOT NULL REFERENCES fetches(fetch_id),
    PRIMARY KEY (player_id, game_id, fetch_id)
);
CREATE TRIGGER IF NOT EXISTS participations_immutable_u BEFORE UPDATE ON participations
BEGIN SELECT RAISE(ABORT, 'participations are append-only'); END;
CREATE TRIGGER IF NOT EXISTS participations_immutable_d BEFORE DELETE ON participations
BEGIN SELECT RAISE(ABORT, 'participations are append-only'); END;
CREATE TABLE IF NOT EXISTS line_snapshots (
    player_id TEXT NOT NULL REFERENCES players(player_id),
    game_id TEXT NOT NULL REFERENCES games(game_id),
    metric TEXT NOT NULL CHECK (metric <> ''),
    line TEXT NOT NULL,  -- exact decimal text
    fetch_id INTEGER NOT NULL REFERENCES fetches(fetch_id),
    observed_at TEXT,  -- provider time, distinct from when we acquired the line
    PRIMARY KEY (player_id, game_id, metric, fetch_id)
);
CREATE TABLE IF NOT EXISTS evaluations (
    evaluation_id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL CHECK (run_id <> ''),
    player_id TEXT NOT NULL REFERENCES players(player_id),
    game_id TEXT NOT NULL REFERENCES games(game_id),
    metric TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('over', 'under')),
    cutoff TEXT NOT NULL,
    evaluated_at TEXT NOT NULL,
    line TEXT,
    line_fetch_id INTEGER REFERENCES fetches(fetch_id),
    passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
    tier TEXT,
    hits INTEGER,
    reasons TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('hit', 'miss', 'push', 'void', 'pending', 'no_line')),
    actual TEXT,
    result_fetch_id INTEGER REFERENCES fetches(fetch_id),
    context_checks TEXT NOT NULL,  -- replayed / partial:<names> / not_replayed
    trend_flags TEXT NOT NULL,     -- comma-separated trends.py flags; '' when none
    coverage TEXT NOT NULL         -- not_checked | verified | unverified: <reasons>
);
CREATE TRIGGER IF NOT EXISTS line_snapshots_immutable_u BEFORE UPDATE ON line_snapshots
BEGIN SELECT RAISE(ABORT, 'line_snapshots are append-only'); END;
CREATE TRIGGER IF NOT EXISTS line_snapshots_immutable_d BEFORE DELETE ON line_snapshots
BEGIN SELECT RAISE(ABORT, 'line_snapshots are append-only'); END;
CREATE TRIGGER IF NOT EXISTS evaluations_immutable_u BEFORE UPDATE ON evaluations
BEGIN SELECT RAISE(ABORT, 'evaluations are append-only'); END;
CREATE TRIGGER IF NOT EXISTS evaluations_immutable_d BEFORE DELETE ON evaluations
BEGIN SELECT RAISE(ABORT, 'evaluations are append-only'); END;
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


def _valid_news_article(headline: object, url: object) -> bool:
    return (isinstance(headline, str) and bool(headline.strip())
            and len(headline) <= 300 and "\n" not in headline
            and isinstance(url, str) and url.startswith("https://")
            and len(url) <= 2000 and not any(c.isspace() for c in url))


def _valid_empty_news_note(note: object) -> bool:
    return isinstance(note, str) and 1 <= len(note) <= 300 and bool(note.strip()) and note.isprintable()


def _valid_availability_reason(reason: object) -> bool:
    return reason is None or (
        isinstance(reason, str) and len(reason) <= 200
        and "\n" not in reason and "\r" not in reason
    )


def _selected_statistic(value: object, retrieved: object, as_of: datetime) -> Decimal | None:
    if not isinstance(retrieved, str):
        raise ValueError("invalid stored statistic timestamp")
    known = datetime.fromisoformat(retrieved)
    # The query ranks UTC text before decoding. Refuse noncanonical selected
    # rows rather than letting offsets or excess precision reorder observations.
    if known.utcoffset() is None or known > as_of or retrieved != _ts(known):
        raise ValueError("invalid stored statistic timestamp")
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("invalid stored statistic value")
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        raise ValueError("invalid stored statistic value") from None
    if not parsed.is_finite():
        raise ValueError("invalid stored statistic value")
    return parsed


class Store:
    # Writable stores migrate before reading. Read-only replay instances may
    # carry an older schema; missing columns must not be taken as evidence.
    _line_observation_time = True
    _empty_news_review = True
    _news_review_time = True

    def __init__(self, path: str = ":memory:"):
        # Autocommit mode; transactions are explicit below.
        self.db = sqlite3.connect(path, isolation_level=None, timeout=10)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        # Upgrade in place without rewriting append-only rows. Serialize the
        # column check and addition across concurrent opens.
        with self._tx():
            if not any(col[1] == "observed_at"
                       for col in self.db.execute("PRAGMA table_info(line_snapshots)")):
                self.db.execute("ALTER TABLE line_snapshots ADD COLUMN observed_at TEXT")
            if not any(col[1] == "empty_review_note"
                       for col in self.db.execute("PRAGMA table_info(news_checks)")):
                self.db.execute("ALTER TABLE news_checks ADD COLUMN empty_review_note TEXT")
            if not any(col[1] == "reviewed_at"
                       for col in self.db.execute("PRAGMA table_info(news_checks)")):
                self.db.execute("ALTER TABLE news_checks ADD COLUMN reviewed_at TEXT")

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def _tx(self):
        """One write transaction; nested use becomes a savepoint inside it.

        A failure inside a nested block rolls back only that block and still
        propagates, so the outer block decides the final outcome.
        """
        if self.db.in_transaction:
            self.db.execute("SAVEPOINT nested_tx")
            try:
                yield
            except BaseException:
                self.db.execute("ROLLBACK TO nested_tx")
                self.db.execute("RELEASE nested_tx")
                raise
            self.db.execute("RELEASE nested_tx")
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # Quota scopes --------------------------------------------------------
    def configure_quota(self, provider_id: str, quota_subject: str, enabled: bool,
                        free_access_verified: bool, monthly_limit: int | None) -> None:
        if not provider_id or not quota_subject:
            raise ValueError("provider_id and canonical quota_subject required")
        if monthly_limit is not None and (type(monthly_limit) is not int or monthly_limit < 0):
            raise ValueError("monthly_limit must be a non-negative int or None")
        self.db.execute(
            "INSERT INTO quota_scopes VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(provider_id, quota_subject) DO UPDATE SET "
            "enabled=excluded.enabled, free_access_verified=excluded.free_access_verified, "
            "monthly_limit=excluded.monthly_limit",
            (provider_id, quota_subject, int(enabled), int(free_access_verified), monthly_limit))

    def reserve(self, provider_id: str, quota_subject: str, period: str, units: int = 1) -> bool:
        """Atomically reserve units on one billing scope before dispatch. Fails closed.

        Reserved units count as used whether or not the request succeeds;
        there is no refund, so a quota can never be over-spent. A refusal
        never falls back to another scope or account.
        """
        if type(units) is not int or units <= 0 or not period:
            return False
        with self._tx():
            self.db.execute(
                "INSERT OR IGNORE INTO quota_usage (provider_id, quota_subject, period, used) "
                "SELECT provider_id, quota_subject, ?, 0 FROM quota_scopes "
                "WHERE provider_id = ? AND quota_subject = ?", (period, provider_id, quota_subject))
            cur = self.db.execute(
                "UPDATE quota_usage SET used = used + ? "
                "WHERE provider_id = ? AND quota_subject = ? AND period = ? "
                "AND EXISTS (SELECT 1 FROM quota_scopes q WHERE q.provider_id = quota_usage.provider_id "
                "AND q.quota_subject = quota_usage.quota_subject "
                "AND q.enabled = 1 AND q.free_access_verified = 1 AND q.monthly_limit IS NOT NULL "
                "AND quota_usage.used + ? <= q.monthly_limit)",
                (units, provider_id, quota_subject, period, units))
            return cur.rowcount == 1

    def budget(self, provider_id: str, quota_subject: str, period: str) -> ProviderBudget:
        """Snapshot for advisory preflight; reserve() remains the authority."""
        row = self.db.execute(
            "SELECT enabled, free_access_verified, monthly_limit FROM quota_scopes "
            "WHERE provider_id = ? AND quota_subject = ?", (provider_id, quota_subject)).fetchone()
        if row is None:
            return ProviderBudget()
        return ProviderBudget(bool(row[0]), bool(row[1]), row[2],
                              self.used(provider_id, quota_subject, period))

    def used(self, provider_id: str, quota_subject: str, period: str) -> int:
        row = self.db.execute(
            "SELECT used FROM quota_usage WHERE provider_id = ? AND quota_subject = ? AND period = ?",
            (provider_id, quota_subject, period)).fetchone()
        return row[0] if row else 0

    def log_dispatch(self, request_id: str, session_id: str, profile_id: str, provider_id: str,
                     quota_subject: str, period: str, units: int, url: str, logged_at: datetime,
                     outcome: str, detail: str, fetch_id: int | None = None) -> None:
        self.db.execute("INSERT INTO dispatch_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (request_id, session_id, profile_id, provider_id, quota_subject, period,
                         units, url, _ts(logged_at), outcome, detail, fetch_id))

    # Sessions and profiles -------------------------------------------------
    # Trusted server-side administration only. Changes apply to the next
    # dispatch: disabling a session or profile, or removing a grant, revokes.
    def save_profile(self, profile: Profile) -> None:
        if any("\n" in op or not op for op in profile.operations):
            raise ValueError("operations must be non-empty single-line names")
        with self._tx():
            row = self.db.execute("SELECT tenant_id FROM profiles WHERE profile_id = ?",
                                  (profile.profile_id,)).fetchone()
            if row and row[0] != profile.tenant_id:
                raise ValueError("profile cannot move between tenants")
            self.db.execute(
                "INSERT INTO profiles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(profile_id) DO UPDATE SET provider_id=excluded.provider_id, "
                "connection_type=excluded.connection_type, tier=excluded.tier, "
                "credential_ref=excluded.credential_ref, quota_subject=excluded.quota_subject, "
                "enabled=excluded.enabled, terms_verified=excluded.terms_verified, "
                "operations=excluded.operations",
                (profile.profile_id, profile.tenant_id, profile.provider_id,
                 ConnectionType(profile.connection_type).value, AccessTier(profile.tier).value,
                 profile.credential_ref, profile.quota_subject, int(profile.enabled is True),
                 int(profile.terms_verified is True), "\n".join(sorted(profile.operations))))

    def load_profile(self, profile_id: str) -> Profile | None:
        row = self.db.execute("SELECT * FROM profiles WHERE profile_id = ?", (profile_id,)).fetchone()
        if row is None:
            return None
        pid, tenant, provider, ctype, tier, cref, subject, enabled, terms, ops = row
        return Profile(pid, tenant, provider, ConnectionType(ctype), AccessTier(tier), cref, subject,
                       bool(enabled), bool(terms), frozenset(o for o in ops.split("\n") if o))

    def save_session(self, session: Session) -> None:
        """Upsert a session and replace its grants with ``session.profile_ids``."""
        with self._tx():
            row = self.db.execute("SELECT tenant_id FROM sessions WHERE session_id = ?",
                                  (session.session_id,)).fetchone()
            if row and row[0] != session.tenant_id:
                raise ValueError("session cannot move between tenants")
            for pid in session.profile_ids:
                prow = self.db.execute("SELECT tenant_id FROM profiles WHERE profile_id = ?",
                                       (pid,)).fetchone()
                if prow is None or prow[0] != session.tenant_id:
                    raise ValueError(f"profile {pid} missing or belongs to another tenant")
            self.db.execute(
                "INSERT INTO sessions VALUES (?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET "
                "enabled=excluded.enabled",
                (session.session_id, session.tenant_id, int(session.enabled is True)))
            self.db.execute("DELETE FROM session_profiles WHERE session_id = ?", (session.session_id,))
            self.db.executemany("INSERT INTO session_profiles VALUES (?, ?)",
                                [(session.session_id, pid) for pid in session.profile_ids])

    def load_session(self, session_id: str) -> Session | None:
        row = self.db.execute("SELECT tenant_id, enabled FROM sessions WHERE session_id = ?",
                              (session_id,)).fetchone()
        if row is None:
            return None
        grants = frozenset(r[0] for r in self.db.execute(
            "SELECT profile_id FROM session_profiles WHERE session_id = ?", (session_id,)))
        return Session(session_id, row[0], grants, bool(row[1]))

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
    def _record(self, table: str, provider_id: str, source_ref: str, retrieved_at: datetime,
                rows: list, allow_none: bool, line_times: dict | None = None) -> int:
        if not source_ref:
            raise ValueError("source_ref required for provenance")
        for _, _, metric, value in rows:
            if not metric or (value is None and not allow_none) or (
                    value is not None and (not isinstance(value, Decimal) or not value.is_finite())):
                raise ValueError("metric and finite Decimal value required")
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
                values = (player_id, game_id, metric, None if value is None else str(value), fetch_id)
                if table == "line_snapshots":
                    key = (player_id, game_id, metric)
                    self.db.execute("INSERT INTO line_snapshots "
                                    "(player_id, game_id, metric, line, fetch_id, observed_at) "
                                    "VALUES (?, ?, ?, ?, ?, ?)",
                                    (*values, line_times[key] if line_times is not None else None))
                else:
                    self.db.execute(f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?)", values)
            return fetch_id

    def record_fetch(self, provider_id: str, source_ref: str, retrieved_at: datetime,
                     rows: list[tuple[str, str, str, Decimal | None]]) -> int:
        """Record one provider response and its (player, game, metric, value) rows atomically."""
        return self._record("observations", provider_id, source_ref, retrieved_at, rows, True)

    def record_lines(self, provider_id: str, source_ref: str, retrieved_at: datetime,
                     rows: list[tuple[str, str, str, Decimal]], *,
                     observed_at: dict[tuple[str, str, str], datetime] | None = None) -> int:
        """Record lines atomically; optional provider timestamps are keyed by player/game/metric.

        Adapters with explicit market timestamps must supply them. Other
        adapters retain retrieval time as their observation time.
        """
        if observed_at is None and provider_id == ODDS_API_PROVIDER_ID and rows:
            raise ValueError("provider observation time required for each Odds API line")
        times = None
        if observed_at is not None:
            if observed_at.keys() != {row[:3] for row in rows}:
                raise ValueError("provider observation times must match line rows")
            retrieved = _ts(retrieved_at)
            times = {key: _ts(at) for key, at in observed_at.items()}
            if any(at > retrieved for at in times.values()):
                raise ValueError("line observed after retrieval")
        return self._record("line_snapshots", provider_id, source_ref, retrieved_at, rows, False, times)

    def _latest(self, table: str, column: str, player_id: str, game_id: str, metric: str,
                as_of: datetime):
        return self.db.execute(
            f"SELECT t.{column}, f.retrieved_at, t.fetch_id FROM {table} t "
            "JOIN fetches f ON f.fetch_id = t.fetch_id "
            "WHERE t.player_id = ? AND t.game_id = ? AND t.metric = ? AND f.retrieved_at <= ? "
            "ORDER BY f.retrieved_at DESC, t.fetch_id DESC LIMIT 1",
            (player_id, game_id, metric, _ts(as_of))).fetchone()

    def latest_line(self, player_id: str, game_id: str, metric: str,
                    as_of: datetime) -> tuple[Decimal, datetime, int] | None:
        """Most recent line known at ``as_of``: (line, observed_at, fetch_id)."""
        observation = "l.observed_at" if self._line_observation_time else "NULL"
        row = self.db.execute(
            f"SELECT l.line, {observation}, f.retrieved_at, l.fetch_id, f.provider_id "
            "FROM line_snapshots l JOIN fetches f USING (fetch_id) "
            "WHERE l.player_id = ? AND l.game_id = ? AND l.metric = ? AND f.retrieved_at <= ? "
            "ORDER BY f.retrieved_at DESC, l.fetch_id DESC LIMIT 1",
            (player_id, game_id, metric, _ts(as_of))).fetchone()
        if row is None:
            return None
        line, observed, retrieved, fetch_id, provider_id = row
        # Legacy Odds API captures dropped market time. Do not revive an
        # earlier offer or invent freshness for the most recent capture.
        if observed is None and provider_id == ODDS_API_PROVIDER_ID:
            return None
        known_at = datetime.fromisoformat(retrieved)
        observed_at = known_at if observed is None else datetime.fromisoformat(observed)
        # Legacy sources without a market timestamp also used whole-second
        # UTC text. Preserve that read-only fallback, never offsets or rounded times.
        canonical_retrieval = (known_at.utcoffset() is not None
                               and (retrieved == _ts(known_at)
                                    or (observed is None and retrieved == known_at.astimezone(timezone.utc).isoformat())))
        # SQLite ranks retrieval times before parsing, so a malformed selected
        # row cannot be silently normalized or replaced by an older capture.
        if (known_at.utcoffset() is None or observed_at.utcoffset() is None
                or not observed_at <= known_at <= as_of
                or not canonical_retrieval
                or (observed is not None and observed != _ts(observed_at))):
            raise ValueError("invalid stored line chronology")
        return Decimal(line), observed_at, fetch_id

    def latest_value(self, player_id: str, game_id: str, metric: str,
                     as_of: datetime) -> tuple[Decimal | None, int] | None:
        """Most recent recorded result known at ``as_of``: (value or None, fetch_id).

        None overall means no result recorded; a None value means the game was
        recorded with no value (for example, did not play).
        """
        row = self._latest("observations", "value", player_id, game_id, metric, as_of)
        return None if row is None else (_selected_statistic(row[0], row[1], as_of), row[2])

    def record_participations(self, provider_id: str, source_ref: str, retrieved_at: datetime,
                              rows: list[tuple[str, str, str]]) -> int:
        """Record which team each player was on for a game: (player, game, team) rows.

        The team must be that game's home or away team, and the player, game
        and team must share a sport. All rows are recorded atomically.
        """
        if not source_ref:
            raise ValueError("source_ref required for provenance")
        with self._tx():
            cur = self.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                (provider_id, source_ref, _ts(retrieved_at)))
            fetch_id = cur.lastrowid
            for player_id, game_id, team_id in rows:
                ok = self.db.execute(
                    "SELECT 1 FROM players p JOIN games g ON g.sport = p.sport "
                    "WHERE p.player_id = ? AND g.game_id = ? AND ? IN (g.home_team_id, g.away_team_id)",
                    (player_id, game_id, team_id)).fetchone()
                if not ok:
                    raise ValueError(f"invalid participation {player_id}/{game_id}/{team_id}")
                self.db.execute("INSERT INTO participations VALUES (?, ?, ?, ?)",
                                (player_id, game_id, team_id, fetch_id))
            return fetch_id

    def game_context(self, player_id: str, game_ids: list[str],
                     as_of: datetime) -> dict[str, tuple[str, str, bool]]:
        """Per game, as known at ``as_of``: (team_id, opponent_team_id, is_home).

        Games with no participation known by ``as_of`` are omitted, not guessed.
        """
        out = {}
        for game_id in dict.fromkeys(game_ids):
            row = self._matchup_evidence(player_id, game_id, as_of)
            if row is not None:
                team, home, away, _, _ = row
                out[game_id] = (team, away if team == home else home, team == home)
        return out

    def record_pitching_roles(self, provider_id: str, source_ref: str, retrieved_at: datetime,
                              rows: list[tuple[str, str, str]]) -> int:
        """Record MLB pitching appearances as (player, game, 'start' | 'relief').

        MLB players and games only; the whole batch is rejected on any bad row.
        """
        if not source_ref:
            raise ValueError("source_ref required for provenance")
        with self._tx():
            cur = self.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                (provider_id, source_ref, _ts(retrieved_at)))
            fetch_id = cur.lastrowid
            for player_id, game_id, role in rows:
                ok = self.db.execute(
                    "SELECT 1 FROM players p JOIN games g ON g.sport = p.sport "
                    "WHERE p.player_id = ? AND g.game_id = ? AND g.sport = 'MLB'",
                    (player_id, game_id)).fetchone()
                if not ok or role not in ("start", "relief"):
                    raise ValueError(f"invalid pitching role {player_id}/{game_id}/{role}")
                self.db.execute("INSERT INTO pitching_roles VALUES (?, ?, ?, ?)",
                                (player_id, game_id, role, fetch_id))
            return fetch_id

    def observations_by_role(self, player_id: str, metric: str, season: str, as_of: datetime,
                             role: str) -> tuple[list[tuple[Observation, int]], list[str]]:
        """Observations from games where the pitching role known at ``as_of`` is ``role``.

        Also returns the game IDs (newest first) whose role is unknown at the
        cutoff. Those games are neither included nor silently dropped: callers
        must treat a non-empty list as an incomplete sample (for example by not
        running the 15-game rule) until the role is recorded.
        """
        if role not in ("start", "relief"):
            raise ValueError("role must be 'start' or 'relief'")
        cutoff = _ts(as_of)
        roles = {}
        for gid, r in self.db.execute(
                "SELECT pr.game_id, pr.role FROM pitching_roles pr "
                "JOIN fetches f ON f.fetch_id = pr.fetch_id "
                "WHERE pr.player_id = ? AND f.retrieved_at <= ? "
                "ORDER BY f.retrieved_at, pr.fetch_id", (player_id, cutoff)):
            roles[gid] = r  # later fetches overwrite earlier ones
        rows = self.observations(player_id, metric, season, as_of)
        matched = [(o, fid) for o, fid in rows if roles.get(o.game_id) == role]
        unknown = [o.game_id for o, _ in sorted(rows, key=lambda x: (x[0].played_at, x[0].game_id),
                                                 reverse=True) if o.game_id not in roles]
        return matched, unknown

    def pitching_role(self, player_id: str, game_id: str, as_of: datetime) -> str | None:
        """Latest recorded pitching role for one game known at ``as_of``."""
        row = self.db.execute(
            "SELECT pr.role FROM pitching_roles pr JOIN fetches f ON f.fetch_id = pr.fetch_id "
            "WHERE pr.player_id = ? AND pr.game_id = ? AND f.retrieved_at <= ? "
            "ORDER BY f.retrieved_at DESC, pr.fetch_id DESC LIMIT 1",
            (player_id, game_id, _ts(as_of))).fetchone()
        return row[0] if row else None

    AVAILABILITY_STATUSES = ("available", "questionable", "doubtful", "out", "unknown")

    def record_availability(self, provider_id: str, source_ref: str, retrieved_at: datetime,
                            rows: list[tuple[str, str, str, str | None]]) -> int:
        """Record (player, game, status, reason) availability reports atomically.

        ``reason`` is optional untrusted provider text (at most 200 characters,
        single line); it is stored for display, never interpreted.
        """
        if not source_ref:
            raise ValueError("source_ref required for provenance")
        with self._tx():
            cur = self.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                (provider_id, source_ref, _ts(retrieved_at)))
            fetch_id = cur.lastrowid
            for player_id, game_id, status, reason in rows:
                ok = self.db.execute("SELECT 1 FROM players p JOIN games g ON g.sport = p.sport "
                                     "WHERE p.player_id = ? AND g.game_id = ?",
                                     (player_id, game_id)).fetchone()
                if not ok or status not in self.AVAILABILITY_STATUSES or not _valid_availability_reason(reason):
                    raise ValueError(f"invalid availability report {player_id}/{game_id}")
                self.db.execute("INSERT INTO availability_reports VALUES (?, ?, ?, ?, ?)",
                                (player_id, game_id, status, reason, fetch_id))
            return fetch_id

    def latest_availability(self, player_id: str, game_id: str, as_of: datetime
                            ) -> tuple[str, str | None, datetime, int] | None:
        """Latest report known at ``as_of``: (status, reason, retrieved_at, fetch_id)."""
        row = self.db.execute(
            "SELECT a.status, a.reason, f.retrieved_at, a.fetch_id FROM availability_reports a "
            "JOIN fetches f ON f.fetch_id = a.fetch_id "
            "WHERE a.player_id = ? AND a.game_id = ? AND f.retrieved_at <= ? "
            "ORDER BY f.retrieved_at DESC, a.fetch_id DESC LIMIT 1",
            (player_id, game_id, _ts(as_of))).fetchone()
        if row is None:
            return None
        status, reason, retrieved, fetch_id = row
        if not isinstance(retrieved, str):
            raise ValueError("invalid stored availability evidence")
        known = datetime.fromisoformat(retrieved)
        # Validate after selection. A malformed correction must not revive an
        # older availability report that happens to qualify.
        if (status not in self.AVAILABILITY_STATUSES or not _valid_availability_reason(reason)
                or known.utcoffset() is None or known > as_of or retrieved != _ts(known)):
            raise ValueError("invalid stored availability evidence")
        return status, reason, known, fetch_id

    def record_news(self, provider_id: str, source_ref: str, retrieved_at: datetime,
                    checked_players: list[str],
                    items: list[tuple[str, str, str, datetime]], *,
                    reviewed_empty: dict[str, str] | None = None,
                    reviewed_at: datetime | None = None) -> int:
        """Record checked players and (player, headline, HTTPS URL, publication time) evidence.

        This is a trusted ingestion boundary, not a way to approve raw search
        results. Only trusted callers completing independent review may supply
        reviewed_empty, with a per-player audit note. Empty results without
        that note remain audit-only and cannot satisfy qualification.
        For late publication of an independent review, retrieved_at is when
        the evidence becomes known to the service and reviewed_at sets its
        freshness. Synchronous and legacy records use retrieval time for both.
        An item cannot postdate the review that considered it.
        """
        if not source_ref or not checked_players or len(set(checked_players)) != len(checked_players):
            raise ValueError("source_ref and distinct checked players required")
        if provider_id == OPERATOR_REVIEWED_NEWS and reviewed_at is None:
            raise ValueError("operator-reviewed news requires its review time")
        if reviewed_empty is not None and not isinstance(reviewed_empty, dict):
            raise ValueError("reviewed_empty must map player IDs to review notes")
        notes = {} if reviewed_empty is None else reviewed_empty
        if provider_id == OPERATOR_REVIEWED_NEWS and (items or set(notes) != set(checked_players)):
            raise ValueError("operator-reviewed news requires a no-material-news note for every player")
        # A discovery run may be recorded as an empty audit marker, never as review evidence.
        if provider_id == GDELT_DISCOVERY_NEWS and (items or notes or reviewed_at is not None):
            raise ValueError("discovery-only news cannot record review evidence")
        review_time = retrieved_at if reviewed_at is None else reviewed_at
        if (not isinstance(review_time, datetime) or review_time.utcoffset() is None
                or not isinstance(retrieved_at, datetime) or retrieved_at.utcoffset() is None):
            raise ValueError("invalid news review chronology")
        # Datetimes with the same ZoneInfo compare by wall time, ignoring fold.
        # Compare canonical UTC instants, including during the repeated DST hour.
        review_utc, retrieved_utc = _ts(review_time), _ts(retrieved_at)
        if review_utc > retrieved_utc:
            raise ValueError("invalid news review chronology")
        review_timestamp = None if reviewed_at is None else review_utc
        with_items = {player for player, _, _, _ in items}
        for player, note in notes.items():
            if (player not in checked_players or player in with_items
                    or not _valid_empty_news_note(note)):
                raise ValueError("invalid no-material-news review")
        with self._tx():
            cur = self.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                (provider_id, source_ref, retrieved_utc))
            fetch_id = cur.lastrowid
            for player_id in checked_players:
                if not self.db.execute("SELECT 1 FROM players WHERE player_id = ?", (player_id,)).fetchone():
                    raise ValueError(f"unknown player {player_id}")
                self.db.execute(
                    "INSERT INTO news_checks (player_id, fetch_id, empty_review_note, reviewed_at) VALUES (?, ?, ?, ?)",
                    (player_id, fetch_id, notes.get(player_id), review_timestamp))
            for player_id, headline, url, published_at in items:
                if (player_id not in checked_players or not _valid_news_article(headline, url)
                        or not isinstance(published_at, datetime) or published_at.utcoffset() is None):
                    raise ValueError(f"invalid news item for {player_id}")
                published_utc = _ts(published_at)
                if published_utc > review_utc:
                    raise ValueError(f"invalid news item for {player_id}")
                self.db.execute("INSERT INTO news_items (player_id, headline, url, published_at, "
                                "fetch_id) VALUES (?, ?, ?, ?, ?)",
                                (player_id, headline, url, published_utc, fetch_id))
            return fetch_id

    def latest_news_check(self, player_id: str, as_of: datetime) -> datetime | None:
        row = self.latest_news_evidence(player_id, as_of)
        return None if row is None else row[0]

    def latest_news_evidence(self, player_id: str, as_of: datetime) -> tuple[datetime, int] | None:
        """(review time, fetch_id) of the newest qualifying review known at the cutoff."""
        review = self.latest_news_review(player_id, as_of)
        return None if review is None else review[:2]

    def latest_news_review(self, player_id: str, as_of: datetime) -> tuple[datetime, int, datetime] | None:
        """(review time, fetch_id, known time) from the same selected row."""
        reviewed = "n.empty_review_note IS NOT NULL OR " if self._empty_news_review else ""
        explicit_review = "n.reviewed_at" if self._news_review_time else "NULL"
        effective = f"COALESCE({explicit_review}, f.retrieved_at)"
        note_column = "n.empty_review_note" if self._empty_news_review else "NULL"
        row = self.db.execute(
            f"SELECT {effective} AS reviewed, f.fetch_id, f.retrieved_at, {note_column}, "
            f"f.provider_id, {explicit_review} FROM news_checks n "
            "JOIN fetches f ON f.fetch_id = n.fetch_id "
            "WHERE n.player_id = ? AND f.retrieved_at <= ? "
            f"AND ({reviewed}EXISTS (SELECT 1 FROM news_items i "
            "WHERE i.player_id = n.player_id AND i.fetch_id = n.fetch_id)) "
            "ORDER BY reviewed DESC, f.fetch_id DESC LIMIT 1",
            (player_id, _ts(as_of))).fetchone()
        if row is None:
            return None
        # A later publication is never a substitute for the time of an
        # independently approved review. Older synchronous sources still use
        # their retrieval time; the operator-reviewed source is never one.
        if row[4] == GDELT_DISCOVERY_NEWS:
            raise ValueError("stored discovery-only news cannot qualify as review evidence")
        if row[4] == OPERATOR_REVIEWED_NEWS and row[5] is None:
            raise ValueError("stored operator-reviewed news requires its review time")
        reviewed_at, known_at = datetime.fromisoformat(row[0]), datetime.fromisoformat(row[2])
        # Read-only replay can consume imported snapshots that never passed ingestion.
        # An impossible selected review cannot fall back to older qualifying evidence.
        # SQLite ranks UTC text lexically. A parseable offset or another
        # representation must not qualify after sorting as a different instant.
        if (reviewed_at.utcoffset() is None or known_at.utcoffset() is None
                or not reviewed_at <= known_at <= as_of
                or row[0] != _ts(reviewed_at) or row[2] != _ts(known_at)):
            raise ValueError("invalid stored news review chronology")
        empty_note = row[3]
        if row[4] == OPERATOR_REVIEWED_NEWS and empty_note is None:
            raise ValueError("stored operator-reviewed news requires a no-material-news note")
        if empty_note is not None and not _valid_empty_news_note(empty_note):
            raise ValueError("invalid stored no-material-news review")
        # Validate only the items belonging to this player and selected review.
        # Imported snapshots must meet the same article shape and time checks as writes.
        for headline, url, published in self.db.execute(
            "SELECT headline, url, published_at FROM news_items WHERE player_id = ? AND fetch_id = ?",
            (player_id, row[1]),
        ):
            if empty_note is not None:
                raise ValueError("stored no-material-news review contains an article")
            if not _valid_news_article(headline, url):
                raise ValueError("invalid stored news article")
            if not isinstance(published, str):
                raise ValueError("invalid stored news item chronology")
            published_at = datetime.fromisoformat(published)
            # The store writes fixed UTC microseconds. Parsing alone may round
            # excess timestamp precision down onto the review cutoff.
            if (published_at.utcoffset() is None or published_at > reviewed_at
                    or published != _ts(published_at)):
                raise ValueError("invalid stored news item chronology")
        return reviewed_at, row[1], known_at

    def news_items(self, player_id: str, as_of: datetime, retrieved_after: datetime | None = None
                   ) -> list[tuple[str, str, datetime, int]]:
        """Items known at ``as_of`` (optionally only those retrieved after a time),
        newest published first: (headline, url, published_at, fetch_id)."""
        sql = ("SELECT i.headline, i.url, i.published_at, i.fetch_id FROM news_items i "
               "JOIN fetches f ON f.fetch_id = i.fetch_id WHERE i.player_id = ? AND f.retrieved_at <= ?")
        args = [player_id, _ts(as_of)]
        if retrieved_after is not None:
            sql += " AND f.retrieved_at > ?"
            args.append(_ts(retrieved_after))
        sql += " ORDER BY i.published_at DESC, i.item_id DESC"
        return [(h, u, datetime.fromisoformat(p), fid) for h, u, p, fid in self.db.execute(sql, args)]

    def latest_participation(self, player_id: str, game_id: str, as_of: datetime
                             ) -> tuple[str, datetime] | None:
        """(team_id, retrieved_at) of the latest participation known at ``as_of``."""
        evidence = self.latest_participation_evidence(player_id, game_id, as_of)
        return None if evidence is None else evidence[:2]

    def latest_participation_evidence(self, player_id: str, game_id: str, as_of: datetime
                                      ) -> tuple[str, datetime, int] | None:
        """(team_id, retrieved_at, fetch_id) from the same point-in-time row."""
        row = self._matchup_evidence(player_id, game_id, as_of)
        return None if row is None else (row[0], row[3], row[4])

    def _matchup_evidence(self, player_id: str, game_id: str, as_of: datetime
                          ) -> tuple[str, str, str, datetime, int] | None:
        row = self.db.execute(
            "SELECT pa.team_id, g.home_team_id, g.away_team_id, f.retrieved_at, pa.fetch_id, "
            "p.sport, g.sport, t.sport FROM participations pa "
            "JOIN fetches f ON f.fetch_id = pa.fetch_id "
            "LEFT JOIN games g ON g.game_id = pa.game_id "
            "LEFT JOIN players p ON p.player_id = pa.player_id "
            "LEFT JOIN teams t ON t.team_id = pa.team_id "
            "WHERE pa.player_id = ? AND pa.game_id = ? AND f.retrieved_at <= ? "
            "ORDER BY f.retrieved_at DESC, pa.fetch_id DESC LIMIT 1",
            (player_id, game_id, _ts(as_of))).fetchone()
        if row is None:
            return None
        team, home, away, retrieved, fetch_id, player_sport, game_sport, team_sport = row
        if not isinstance(retrieved, str):
            raise ValueError("invalid stored matchup evidence")
        known = datetime.fromisoformat(retrieved)
        # Validate the selected row after ranking it. Filtering malformed rows in
        # SQL would silently revive older matchup evidence.
        if (not isinstance(team, str) or not isinstance(home, str) or not isinstance(away, str)
                or game_sport is None or player_sport != game_sport or team_sport != game_sport
                or team not in (home, away) or known.utcoffset() is None or known > as_of
                or retrieved != _ts(known)):
            raise ValueError("invalid stored matchup evidence")
        return team, home, away, known, fetch_id

    # Watchlists ------------------------------------------------------------
    def add_watch(self, tenant_id: str, player_id: str, game_id: str, metric: str,
                  direction: str, created_at: datetime) -> int:
        with self._tx():
            ok = self.db.execute("SELECT 1 FROM players p JOIN games g ON g.sport = p.sport "
                                 "WHERE p.player_id = ? AND g.game_id = ?",
                                 (player_id, game_id)).fetchone()
            if not ok:
                raise ValueError("unknown or cross-sport player/game")
            cur = self.db.execute(
                "INSERT INTO watches (tenant_id, player_id, game_id, metric, direction, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (tenant_id, player_id, game_id, metric, direction, _ts(created_at)))
            return cur.lastrowid

    def remove_watch(self, watch_id: int, tenant_id: str, removed_at: datetime) -> None:
        """Remove a watch belonging to ``tenant_id``; removal is permanent."""
        cur = self.db.execute(
            "UPDATE watches SET removed_at = ? WHERE watch_id = ? AND tenant_id = ? "
            "AND removed_at IS NULL", (_ts(removed_at), watch_id, tenant_id))
        if cur.rowcount != 1:
            raise ValueError("no active watch with that ID for this tenant")

    def watch(self, watch_id: int, tenant_id: str) -> dict | None:
        cur = self.db.execute("SELECT * FROM watches WHERE watch_id = ? AND tenant_id = ?",
                              (watch_id, tenant_id))
        row = cur.fetchone()
        if row is None:
            return None
        rec = dict(zip([d[0] for d in cur.description], row))
        rec["created_at"] = datetime.fromisoformat(rec["created_at"])
        if rec["removed_at"] is not None:
            rec["removed_at"] = datetime.fromisoformat(rec["removed_at"])
        return rec

    def active_watches(self, tenant_id: str, as_of: datetime) -> list[int]:
        t = _ts(as_of)
        return [r[0] for r in self.db.execute(
            "SELECT watch_id FROM watches WHERE tenant_id = ? AND created_at <= ? "
            "AND (removed_at IS NULL OR removed_at > ?) ORDER BY watch_id", (tenant_id, t, t))]

    def game(self, game_id: str) -> tuple[Sport, str, datetime] | None:
        """(sport, season, scheduled_at) or None."""
        row = self.db.execute("SELECT sport, season, scheduled_at FROM games WHERE game_id = ?",
                              (game_id,)).fetchone()
        return None if row is None else (Sport(row[0]), row[1], datetime.fromisoformat(row[2]))

    def add_evaluation(self, record: dict) -> int:
        """Append one evaluation record (see backtest.py). Records are immutable."""
        cols = ("run_id", "player_id", "game_id", "metric", "direction", "cutoff", "evaluated_at",
                "line", "line_fetch_id", "passed", "tier", "hits", "reasons", "result", "actual",
                "result_fetch_id", "context_checks", "trend_flags", "coverage")
        if set(record) != set(cols):
            raise ValueError("evaluation record fields mismatch")
        values = [_ts(record[c]) if c in ("cutoff", "evaluated_at") else record[c] for c in cols]
        cur = self.db.execute(f"INSERT INTO evaluations ({', '.join(cols)}) "
                              f"VALUES ({', '.join('?' * len(cols))})", values)
        return cur.lastrowid

    def line_universe(self, sport: Sport, metric: str, start: datetime,
                      end: datetime) -> list[tuple[str, str, datetime, datetime]]:
        """Every (player, game) with a ``metric`` line, for ``sport`` games in [start, end).

        Returns (player_id, game_id, scheduled_at, first_seen_at) ordered by
        scheduled_at, game_id, player_id. ``first_seen_at`` is the earliest
        retrieval time of any snapshot, so callers can apply their own cutoff.
        """
        if start.utcoffset() is None or end.utcoffset() is None or end <= start:
            raise ValueError("timezone-aware start < end required")
        rows = self.db.execute(
            """
            SELECT l.player_id, l.game_id, g.scheduled_at, MIN(f.retrieved_at)
            FROM line_snapshots l
            JOIN games g ON g.game_id = l.game_id
            JOIN fetches f ON f.fetch_id = l.fetch_id
            WHERE g.sport = ? AND l.metric = ? AND g.scheduled_at >= ? AND g.scheduled_at < ?
            GROUP BY l.player_id, l.game_id, g.scheduled_at
            ORDER BY g.scheduled_at, l.game_id, l.player_id
            """, (Sport(sport).value, metric, _ts(start), _ts(end))).fetchall()
        return [(p, g, datetime.fromisoformat(s), datetime.fromisoformat(r)) for p, g, s, r in rows]

    def evaluations(self, run_id: str) -> list[dict]:
        cur = self.db.execute("SELECT * FROM evaluations WHERE run_id = ? ORDER BY evaluation_id",
                              (run_id,))
        names = [d[0] for d in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]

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
            SELECT g.game_id, g.scheduled_at, o.value, o.fetch_id, f.retrieved_at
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
        return [(Observation(gid, datetime.fromisoformat(at), _selected_statistic(v, retrieved, as_of)), fid)
                for gid, at, v, fid, retrieved in rows]
