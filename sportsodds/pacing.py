"""Persistent, conservative rolling-minute request reservations.

Trusted operator config only. One central local SQLite file, never one per
worker. Not an external rate-limit discovery service.
"""
import sqlite3
from datetime import datetime, timezone
from collections.abc import Callable
from contextlib import contextmanager

WINDOW_US = 60_000_000

def _now():
    return datetime.now(timezone.utc)

def _key(provider, subject):
    if any(not isinstance(x, str) or not x or len(x) > 256 for x in (provider, subject)):
        raise ValueError("invalid provider or quota subject")
    return provider, subject

class RequestPacer:
    def __init__(self, path: str = ":memory:", *, clock: Callable[[], datetime] = _now):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=5)
        self.clock = clock
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS pacing_scopes (
            provider TEXT NOT NULL, subject TEXT NOT NULL, max_per_minute INTEGER NOT NULL,
            last_us INTEGER, PRIMARY KEY(provider, subject)
        );
        CREATE TABLE IF NOT EXISTS pacing_attempts (
            provider TEXT NOT NULL, subject TEXT NOT NULL, reserved_us INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS pacing_attempts_idx
            ON pacing_attempts(provider, subject, reserved_us);
        """)

    def close(self):
        self.db.close()

    @contextmanager
    def _tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def configure(self, provider: str, subject: str, max_per_minute: int):
        """Trusted, verified limit; zero disables. Reconfiguration retains history."""
        key = _key(provider, subject)
        if type(max_per_minute) is not int or not 0 <= max_per_minute <= 100_000:
            raise ValueError("invalid pacing limit")
        with self._tx():
            self.db.execute("""INSERT INTO pacing_scopes(provider,subject,max_per_minute)
                VALUES (?,?,?) ON CONFLICT(provider,subject) DO UPDATE SET
                max_per_minute=excluded.max_per_minute""", (*key,max_per_minute))

    def reserve(self, provider: str, subject: str) -> bool:
        """Reserve one request, regardless of its eventual outcome. Unknown scope denies."""
        key = _key(provider, subject)
        with self._tx():
            current = self.clock()
            if current.utcoffset() is None:
                raise ValueError("aware server clock required")
            delta = current - datetime(1970,1,1,tzinfo=timezone.utc)
            now = (delta.days*86400 + delta.seconds)*1_000_000 + delta.microseconds
            row = self.db.execute("""SELECT max_per_minute,last_us FROM pacing_scopes
                WHERE provider=? AND subject=?""",key).fetchone()
            if row is None or (row[1] is not None and now < row[1]):
                return False
            limit = row[0]
            self.db.execute("UPDATE pacing_scopes SET last_us=? WHERE provider=? AND subject=?",
                            (now,*key))
            self.db.execute("""DELETE FROM pacing_attempts WHERE provider=? AND subject=?
                AND reserved_us<=?""",(*key,now-WINDOW_US))
            count = self.db.execute("""SELECT COUNT(*) FROM pacing_attempts
                WHERE provider=? AND subject=?""",key).fetchone()[0]
            if count >= limit:
                return False
            self.db.execute("INSERT INTO pacing_attempts VALUES (?,?,?)",(*key,now))
            return True
