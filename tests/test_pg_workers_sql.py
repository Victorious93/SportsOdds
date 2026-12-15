"""Static checks of the PostgreSQL job queue and pacer. No database or driver needed."""
import sqlite3
import unittest

from sportsodds import jobs, pg_workers
from sportsodds.pacing import RequestPacer
from sportsodds.pg_store import _Connection, _Row


def _columns(db, table):
    return [(r[1], r[3], r[5]) for r in db.execute(f"PRAGMA table_info({table})")]


class SchemaParityTests(unittest.TestCase):
    """The PostgreSQL tables keep the SQLite column names, order, NOT NULL and keys."""

    def check(self, sqlite_db, pg_ddl, tables):
        translated = sqlite3.connect(":memory:")
        translated.executescript(pg_ddl.replace(' COLLATE "C"', "").replace("BIGINT", "INTEGER"))
        for table in tables:
            self.assertEqual(_columns(translated, table), _columns(sqlite_db, table), table)

    def test_jobs(self):
        queue = jobs.JobQueue()
        self.addCleanup(queue.close)
        self.check(queue.db, pg_workers._JOBS_DDL, ["worker_jobs"])

    def test_pacing(self):
        pacer = RequestPacer()
        self.addCleanup(pacer.close)
        self.check(pacer.db, pg_workers._PACING_DDL, ["pacing_scopes", "pacing_attempts"])

    def test_locks_differ(self):
        self.assertNotEqual(pg_workers._JOBS_LOCK, pg_workers._PACING_LOCK)


class RowTests(unittest.TestCase):
    def test_reads_by_index_and_name(self):
        row = _Row(("j1", 2), {"job_id": 0, "attempts": 1})
        self.assertEqual(row[0], "j1")
        self.assertEqual(row["attempts"], 2)
        self.assertEqual(row.keys(), ["job_id", "attempts"])
        self.assertEqual(tuple(row), ("j1", 2))
        with self.assertRaises(IndexError):
            row["missing"]


class _FakeNative:
    def __init__(self):
        self.sql = []
        self.columns = None
        self.row_count = -1

    def run(self, sql, **params):
        self.sql.append(sql)
        return []


class WriteLockTests(unittest.TestCase):
    def test_begin_immediate_takes_the_lock(self):
        native = _FakeNative()
        db = _Connection(native, write_lock=42)
        db.execute("BEGIN IMMEDIATE")
        self.assertEqual(native.sql, ["START TRANSACTION", "SELECT pg_advisory_xact_lock(42)"])
        self.assertTrue(db.in_transaction)

    def test_pinned_reads_begin_a_read_only_snapshot(self):
        native = _FakeNative()
        db = _Connection(native, write_lock=7, pinned_reads=True)
        db.execute("BEGIN")
        db.execute("ROLLBACK")
        db.execute("BEGIN IMMEDIATE")
        self.assertEqual(native.sql, ["BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY", "ROLLBACK",
                                      "START TRANSACTION", "SELECT pg_advisory_xact_lock(7)"])

    def test_no_lock_without_a_key(self):
        native = _FakeNative()
        _Connection(native).execute("BEGIN IMMEDIATE")
        self.assertEqual(native.sql, ["BEGIN"])


if __name__ == "__main__":
    unittest.main()
