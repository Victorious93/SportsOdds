"""PostgreSQL versions of the worker job queue and the request pacer.

``PgJobQueue`` and ``PgRequestPacer`` keep every method of ``JobQueue`` and
``RequestPacer`` and change only where the rows live. They run on the same
pg8000 adapter as ``PostgresStore``. Each write transaction takes a
transaction-scoped advisory lock, so two workers cannot claim the same job and
two callers cannot both take the last request slot, as SQLite's write lock
already guarantees. Connection settings work as in ``PostgresStore``.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import sqlite3

from .jobs import JobQueue, _now
from .pacing import RequestPacer
from .pg_store import open_connection

# Arbitrary constants, one per kind of store, for the write locks.
_JOBS_LOCK = 0x4A_4F_42_53
_PACING_LOCK = 0x50_41_43_45

_JOBS_DDL = """
CREATE TABLE IF NOT EXISTS worker_jobs (
 job_id TEXT COLLATE "C" PRIMARY KEY, tenant_id TEXT COLLATE "C" NOT NULL,
 idem_key TEXT COLLATE "C" NOT NULL, session_id TEXT COLLATE "C" NOT NULL,
 profile_id TEXT COLLATE "C" NOT NULL, operation TEXT COLLATE "C" NOT NULL,
 task_ref TEXT COLLATE "C" NOT NULL, state TEXT COLLATE "C" NOT NULL
 CHECK(state IN ('queued','running','succeeded','failed','cancelled')),
 attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL,
 created_us BIGINT NOT NULL, lease_until_us BIGINT, lease_digest TEXT COLLATE "C",
 worker_id TEXT COLLATE "C", result_ref TEXT COLLATE "C", UNIQUE(tenant_id, idem_key)
);
CREATE INDEX IF NOT EXISTS worker_jobs_claim ON worker_jobs(tenant_id,state,created_us,job_id);
"""

_PACING_DDL = """
CREATE TABLE IF NOT EXISTS pacing_scopes (
    provider TEXT COLLATE "C" NOT NULL, subject TEXT COLLATE "C" NOT NULL,
    max_per_minute INTEGER NOT NULL, last_us BIGINT, PRIMARY KEY(provider, subject)
);
CREATE TABLE IF NOT EXISTS pacing_attempts (
    provider TEXT COLLATE "C" NOT NULL, subject TEXT COLLATE "C" NOT NULL,
    reserved_us BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS pacing_attempts_idx ON pacing_attempts(provider, subject, reserved_us);
"""


class PgJobQueue(JobQueue):
    """``JobQueue`` on PostgreSQL. Use one instance per thread, as with SQLite."""

    def __init__(self, *, schema: str | None = None,
                 clock: Callable[[], datetime] = _now, **connect_kwargs):
        self.db = open_connection(_JOBS_DDL, schema=schema, write_lock=_JOBS_LOCK,
                                  **connect_kwargs)
        self.db.row_factory = sqlite3.Row
        self.clock = clock


class PgRequestPacer(RequestPacer):
    """``RequestPacer`` on PostgreSQL. Use one instance per thread, as with SQLite."""

    def __init__(self, *, schema: str | None = None,
                 clock: Callable[[], datetime] = _now, **connect_kwargs):
        self.db = open_connection(_PACING_DDL, schema=schema, write_lock=_PACING_LOCK,
                                  **connect_kwargs)
        self.clock = clock
