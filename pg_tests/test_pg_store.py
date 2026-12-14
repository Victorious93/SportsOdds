"""Run the existing store test suites against PostgresStore, plus PostgreSQL-only checks.

Each listed module from tests/ is imported and its ``Store`` is replaced by a
factory that opens a PostgresStore in a fresh schema of a throwaway database,
so the same assertions run on both backends. File-backed SQLite stores are
skipped by the factory. Settings come from libpq variables (PGHOST, PGPORT,
PGUSER, PGPASSWORD); see test_pg_schema_live for the skip and
SPORTSODDS_REQUIRE_PG rules.
"""
import atexit
import hashlib
from datetime import datetime, timezone
import importlib
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import unittest

REQUIRED = os.environ.get("SPORTSODDS_REQUIRE_PG") == "1"
try:
    import pg8000  # noqa: F401
    HAVE_DRIVER = True
except ImportError:
    HAVE_DRIVER = False
AVAILABLE = bool(os.environ.get("PGHOST")) and shutil.which("psql") is not None and HAVE_DRIVER

# Suites that run on the store and its module tables. Not listed yet (see
# docs/POSTGRES.md): suites that also need manifest_store's own SQLite archive
# or the SQLite backup API (test_manifest_import, test_nfl_pipeline,
# test_nba_mlb_pipeline, test_comparison), and test_mobile_schedule, whose
# module opens its own SQLite file.
SHARED_SUITES = (
    "test_store", "test_alerts", "test_availability", "test_backtest", "test_calibration",
    "test_context", "test_covered_research", "test_ingest", "test_manifest_store",
    "test_operations", "test_participation", "test_report", "test_research_chat", "test_roles",
    "test_stat_import", "test_strict_replay", "test_universe",
    "test_approved_stat_batch", "test_artifacts", "test_chadwick_import", "test_checkpoints",
    "test_news_review_import", "test_nflverse_injuries",
    "test_nflverse_rosters", "test_nflverse_schedule", "test_nflverse_stats",
    "test_odds_api_nfl", "test_reference", "test_reference_dispatch",
)

# Tests in the shared suites that check SQLite itself, skipped here by name.
SQLITE_ONLY = {
    "test_odds_api_nfl.ImportTests.test_legacy_odds_snapshot_is_not_assumed_fresh":
        "upgrades a SQLite file written by an older schema",
    "test_context.NewsStoreTests.test_legacy_empty_checks_do_not_qualify_after_upgrade":
        "upgrades a SQLite file written by an older schema",
    "test_research_chat.StoredSnapshotIntegrationTests.test_cli_answers_from_stored_schedule":
        "the chat CLI reads its schedule through mobile_schedule, which opens SQLite",
}

DATABASE = "sportsodds_store_" + secrets.token_hex(6)
_opened = []


def _admin(sql: str) -> None:
    result = subprocess.run(["psql", "-X", "-q", "-d", os.environ.get("PGDATABASE", "postgres"),
                             "-c", sql], capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise AssertionError(result.stderr)


_created = False
_create_lock = threading.Lock()


def setUpModule():
    if not AVAILABLE:
        if REQUIRED:
            raise AssertionError("SPORTSODDS_REQUIRE_PG=1 but PGHOST, psql or pg8000 is missing")
        raise unittest.SkipTest("set PGHOST and install requirements-postgres.txt")


def _ensure_database() -> None:
    # The shared suites run under their own modules, so this module's
    # setUpModule does not run before them. Create the database on first use
    # and drop it when the test process exits.
    global _created
    with _create_lock:
        if not _created:
            _admin(f"CREATE DATABASE {DATABASE}")
            _created = True
            atexit.register(_drop_database)


def _drop_database() -> None:
    for store in _opened:
        try:
            store.close()
        except Exception:
            pass
    _admin(f"DROP DATABASE IF EXISTS {DATABASE}")


def open_store(schema: str | None = None):
    from sportsodds.pg_store import PostgresStore
    _ensure_database()
    store = PostgresStore(database=DATABASE, schema=schema or "t_" + secrets.token_hex(6))
    _opened.append(store)
    return store


def _schema_for(path) -> str:
    # An in-memory store gets a fresh schema. A file path maps to a fixed
    # schema, so a test that closes and reopens the same file sees its data.
    if path == ":memory:":
        return "t_" + secrets.token_hex(6)
    return "f_" + hashlib.sha256(str(Path(path).resolve()).encode()).hexdigest()[:16]


def _factory(path=":memory:", *args, **kwargs):
    return open_store(_schema_for(path))


def _worker_factory(cls):
    def make(path=":memory:", *, clock=None):
        _ensure_database()
        extra = {} if clock is None else {"clock": clock}
        return cls(database=DATABASE, schema=_schema_for(path), **extra)
    return make


# Suites for the job queue and pacer, with the class each one replaces.
WORKER_SUITES = {
    "test_jobs": ("JobQueue", "PgJobQueue"),
    "test_pacing": ("RequestPacer", "PgRequestPacer"),
}


def load_tests(loader, standard_tests, pattern):
    suite = unittest.TestSuite([standard_tests])
    if not AVAILABLE:
        return suite
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    for name in SHARED_SUITES:
        module = importlib.import_module(name)
        module.Store = _factory
        for test in _flatten(loader.loadTestsFromModule(module)):
            reason = SQLITE_ONLY.get(test.id())
            if reason is not None:
                name = test._testMethodName
                setattr(test, name, unittest.skip(reason)(getattr(test, name)))
            suite.addTest(test)
    from sportsodds import pg_workers
    for name, (attr, replacement) in WORKER_SUITES.items():
        module = importlib.import_module(name)
        setattr(module, attr, _worker_factory(getattr(pg_workers, replacement)))
        suite.addTests(_flatten(loader.loadTestsFromModule(module)))
    return suite


def _flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _flatten(item)
        else:
            yield item


class PostgresOnlyTests(unittest.TestCase):
    def test_concurrent_reservations_never_overspend(self):
        schema = "q_" + secrets.token_hex(6)
        setup = open_store(schema)
        setup.configure_quota("balldontlie", "acct", True, True, 25)
        results, barrier = [], threading.Barrier(8)

        def worker():
            store = open_store(schema)
            barrier.wait()
            for _ in range(10):
                results.append(store.reserve("balldontlie", "acct", "2026-12"))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(len(results), 80)
        self.assertEqual(results.count(True), 25)
        self.assertEqual(setup.used("balldontlie", "acct", "2026-12"), 25)

    def test_append_only_errors_keep_sqlite_classes(self):
        store = open_store()
        store.record_fetch("balldontlie", "ref", datetime(2026, 1, 1, tzinfo=timezone.utc), [])
        with self.assertRaises(sqlite3.IntegrityError):
            store.db.execute("DELETE FROM fetches")
        with self.assertRaises(sqlite3.ProgrammingError):
            store.db.execute("SELECT no_such_column FROM fetches")

    def test_failed_transaction_rolls_back_and_store_stays_usable(self):
        store = open_store()
        with self.assertRaises(ValueError):
            # Unknown player: the fetch row inserted first must not survive.
            store.record_fetch("balldontlie", "ref", datetime(2026, 1, 1, tzinfo=timezone.utc),
                               [("nobody", "nogame", "points", None)])
        self.assertEqual(store.db.execute("SELECT count(*) FROM fetches").fetchone(), (0,))
        self.assertFalse(store.db.in_transaction)

    def test_concurrent_workers_claim_each_job_once(self):
        from sportsodds.pg_workers import PgJobQueue
        _ensure_database()
        schema = "j_" + secrets.token_hex(6)
        setup = PgJobQueue(database=DATABASE, schema=schema)
        self.addCleanup(setup.close)
        jobs = {setup.submit("t", f"k{i}", "s", "p", "research", f"task{i}").job_id
                for i in range(30)}
        claimed, barrier = [], threading.Barrier(8)

        def worker(n):
            queue = PgJobQueue(database=DATABASE, schema=schema)
            try:
                barrier.wait()
                while (lease := queue.claim("t", f"w{n}")) is not None:
                    claimed.append(lease.job.job_id)
            finally:
                queue.close()

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(sorted(claimed), sorted(jobs))

    def test_concurrent_pacing_stops_at_the_limit(self):
        from sportsodds.pg_workers import PgRequestPacer
        _ensure_database()
        schema = "p_" + secrets.token_hex(6)
        now = datetime(2026, 12, 5, tzinfo=timezone.utc)
        setup = PgRequestPacer(database=DATABASE, schema=schema, clock=lambda: now)
        self.addCleanup(setup.close)
        setup.configure("bdl", "account", 25)
        results, barrier = [], threading.Barrier(8)

        def worker():
            pacer = PgRequestPacer(database=DATABASE, schema=schema, clock=lambda: now)
            try:
                barrier.wait()
                for _ in range(10):
                    results.append(pacer.reserve("bdl", "account"))
            finally:
                pacer.close()

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(len(results), 80)
        self.assertEqual(results.count(True), 25)

    def test_reopening_existing_schema_is_safe(self):
        schema = "r_" + secrets.token_hex(6)
        open_store(schema).configure_quota("balldontlie", "acct", True, True, 5)
        self.assertEqual(open_store(schema).budget("balldontlie", "acct", "p").monthly_limit, 5)


if __name__ == "__main__":
    unittest.main()
