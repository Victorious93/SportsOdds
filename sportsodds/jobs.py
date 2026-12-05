"""Durable local worker queue; scheduling only, not an authentication boundary."""
import hashlib
import re
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from collections.abc import Callable

_SCHEMA = """
CREATE TABLE IF NOT EXISTS worker_jobs (
 job_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, idem_key TEXT NOT NULL,
 session_id TEXT NOT NULL, profile_id TEXT NOT NULL, operation TEXT NOT NULL,
 task_ref TEXT NOT NULL, state TEXT NOT NULL
 CHECK(state IN ('queued','running','succeeded','failed','cancelled')),
 attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL,
 created_us INTEGER NOT NULL, lease_until_us INTEGER, lease_digest TEXT,
 worker_id TEXT, result_ref TEXT, UNIQUE(tenant_id, idem_key)
);
CREATE INDEX IF NOT EXISTS worker_jobs_claim ON worker_jobs(tenant_id,state,created_us,job_id);
"""
def _id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
        raise ValueError("invalid opaque identifier")
    return value

def _now() -> datetime:
    return datetime.now(timezone.utc)

def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()

@dataclass(frozen=True)
class Job:
    job_id: str
    tenant_id: str
    session_id: str
    profile_id: str
    operation: str
    task_ref: str
    state: str
    attempts: int
    max_attempts: int
    result_ref: str | None

@dataclass(frozen=True)
class Lease:
    job: Job
    worker_id: str
    expires_us: int
    token: str = field(repr=False)

class JobQueue:
    """Each process/thread uses its own instance; trusted caller authenticates tenant."""
    def __init__(self, path: str = ":memory:", *, clock: Callable[[], datetime] = _now):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)
        self.clock = clock

    def close(self):
        self.db.close()

    def _time(self) -> int:
        now = self.clock()
        if now.utcoffset() is None:
            raise ValueError("aware clock required")
        delta = now - datetime(1970, 1, 1, tzinfo=timezone.utc)
        return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds

    @contextmanager
    def _tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    @staticmethod
    def _job(row) -> Job:
        return Job(*(row[k] for k in Job.__dataclass_fields__))

    def get(self, tenant_id: str, job_id: str) -> Job | None:
        row = self.db.execute("SELECT * FROM worker_jobs WHERE tenant_id=? AND job_id=?",
                              (_id(tenant_id), _id(job_id))).fetchone()
        return self._job(row) if row else None

    def submit(self, tenant_id: str, idem_key: str, session_id: str, profile_id: str,
               operation: str, task_ref: str, *, max_attempts: int = 1) -> Job:
        fields = tuple(map(_id, (tenant_id, idem_key, session_id, profile_id, operation, task_ref)))
        if type(max_attempts) is not int or not 1 <= max_attempts <= 5:
            raise ValueError("max_attempts must be 1..5")
        with self._tx():
            row = self.db.execute("SELECT * FROM worker_jobs WHERE tenant_id=? AND idem_key=?",
                                  fields[:2]).fetchone()
            if row:
                existing = tuple(row[k] for k in ("session_id","profile_id","operation","task_ref","max_attempts"))
                if existing != (*fields[2:], max_attempts):
                    raise ValueError("idempotency key conflict")
                return self._job(row)
            jid = uuid.uuid4().hex
            self.db.execute("""INSERT INTO worker_jobs
              (job_id,tenant_id,idem_key,session_id,profile_id,operation,task_ref,state,max_attempts,created_us)
              VALUES (?,?,?,?,?,?,?,'queued',?,?)""", (jid,*fields,max_attempts,self._time()))
            return self.get(tenant_id,jid)

    def claim(self, tenant_id: str, worker_id: str, *, lease_seconds: int = 60) -> Lease | None:
        tenant_id, worker_id = _id(tenant_id), _id(worker_id)
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be 1..300")
        with self._tx():
            now = self._time()
            self.db.execute("""UPDATE worker_jobs SET state=CASE WHEN attempts>=max_attempts
                 THEN 'failed' ELSE 'queued' END, lease_digest=NULL, lease_until_us=NULL, worker_id=NULL
                 WHERE tenant_id=? AND state='running' AND lease_until_us<=?""", (tenant_id,now))
            row = self.db.execute("""SELECT job_id FROM worker_jobs WHERE tenant_id=? AND state='queued'
                     AND attempts<max_attempts ORDER BY created_us,job_id LIMIT 1""",(tenant_id,)).fetchone()
            if row is None:
                return None
            jid = row["job_id"]
            token = secrets.token_urlsafe(32)
            until = now + lease_seconds * 1000000
            self.db.execute("""UPDATE worker_jobs SET state='running', attempts=attempts+1,
                   worker_id=?,lease_until_us=?,lease_digest=? WHERE job_id=?""",
                   (worker_id,until,_digest(token),jid))
            return Lease(self.get(tenant_id,jid),worker_id,until,token)

    def finish(self, tenant_id: str, job_id: str, worker_id: str, token: str,
               *, success: bool, result_ref: str | None = None) -> bool:
        tenant_id, job_id, worker_id = map(_id,(tenant_id,job_id,worker_id))
        if type(success) is not bool or (result_ref is not None and not success):
            raise ValueError("invalid completion")
        if result_ref is not None:
            _id(result_ref)
        if not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",token):
            return False
        with self._tx():
            cur = self.db.execute("""UPDATE worker_jobs SET
                  state=CASE WHEN ? THEN 'succeeded' WHEN attempts<max_attempts THEN 'queued' ELSE 'failed' END,
                  result_ref=?,lease_digest=NULL,lease_until_us=NULL,worker_id=NULL
                  WHERE tenant_id=? AND job_id=? AND worker_id=? AND lease_digest=?
                  AND state='running' AND lease_until_us>?""",
                  (success,result_ref,tenant_id,job_id,worker_id,_digest(token),self._time()))
            return cur.rowcount == 1

    def cancel(self, tenant_id: str, job_id: str) -> bool:
        with self._tx():
            cur = self.db.execute("""UPDATE worker_jobs SET state='cancelled',lease_digest=NULL,
                lease_until_us=NULL,worker_id=NULL WHERE tenant_id=? AND job_id=?
                AND state IN ('queued','running')""", (_id(tenant_id),_id(job_id)))
            return cur.rowcount == 1
