"""The SQLite-to-PostgreSQL copy (step 5), on files written by the existing test suites.

Several store suites are run once on SQLite with every in-memory store,
archive, job queue and pacer redirected to its own file. Each file that ends
up with rows is then copied into a fresh PostgreSQL schema and compared row
by row, independently of the copy's own digest check. Settings and skip rules
are those of test_pg_store.
"""
from datetime import datetime, timezone
from hashlib import sha256
import importlib
import io
import itertools
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pg_store as harness  # noqa: E402

# Suites whose databases are copied, and the classes they open in memory.
SOURCE_SUITES = ("test_store", "test_ingest", "test_context", "test_artifacts", "test_reference",
                 "test_checkpoints", "test_manifest_import", "test_nfl_pipeline",
                 "test_nba_mlb_pipeline", "test_jobs", "test_pacing")
CLASSES = {"Store": "sportsodds.store", "ManifestArchive": "sportsodds.manifest_store",
           "JobQueue": "sportsodds.jobs", "RequestPacer": "sportsodds.pacing"}

_files: list[Path] = []
_tmp = None


def setUpModule():
    harness.setUpModule()
    global _tmp
    _tmp = tempfile.TemporaryDirectory()
    counter = itertools.count()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

    def on_file(cls):
        def make(path=":memory:", *args, **kwargs):
            if str(path) == ":memory:":
                path = Path(_tmp.name) / f"db{next(counter)}.sqlite"
                _files.append(path)
            return cls(path, *args, **kwargs)
        return make

    loader, suite, saved = unittest.TestLoader(), unittest.TestSuite(), []
    for name in SOURCE_SUITES:
        module = importlib.import_module(name)
        for attr, home in CLASSES.items():
            if hasattr(module, attr):
                saved.append((module, attr, getattr(module, attr)))
                setattr(module, attr, on_file(getattr(importlib.import_module(home), attr)))
        suite.addTests(loader.loadTestsFromModule(module))
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = unittest.TextTestRunner(stream=io.StringIO()).run(suite)
    finally:
        for module, attr, value in saved:
            setattr(module, attr, value)
    if not result.wasSuccessful():
        raise AssertionError("source suites failed on SQLite files")


def tearDownModule():
    if _tmp is not None:
        _tmp.cleanup()


def _rows(conn, table, columns):
    cols = ", ".join(f'"{c}"' for c in columns)
    order = ", ".join(f'"{c}" NULLS FIRST' for c in columns)
    rows = conn.execute(f'SELECT {cols} FROM "{table}" ORDER BY {order}').fetchall()
    return [tuple(r) for r in rows]


def _copy(path, schema=None, **kwargs):
    from sportsodds.pg_copy import copy_sqlite_to_postgres
    harness._ensure_database()
    return copy_sqlite_to_postgres(path, database=harness.DATABASE,
                                   schema=schema or "k_" + secrets.token_hex(6), **kwargs)


def _target(schema):
    from sportsodds.pg_store import open_connection
    db = open_connection(None, database=harness.DATABASE, schema=schema)
    harness._opened.append(db)
    return db


def _with_rows(path):
    with sqlite3.connect(path) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return any(conn.execute(f'SELECT 1 FROM "{t}" LIMIT 1').fetchone() for t in tables)


class CopyTests(unittest.TestCase):
    def test_every_suite_database_copies_exactly(self):
        files = [f for f in _files if f.exists() and _with_rows(f)]
        self.assertGreater(len(files), 20)
        tables_seen, rows_copied = set(), 0
        for path in files:
            with self.subTest(file=path.name):
                before = sha256(path.read_bytes()).hexdigest()
                schema = "k_" + secrets.token_hex(6)
                report = _copy(path, schema)
                self.assertEqual(sha256(path.read_bytes()).hexdigest(), before)
                target = _target(schema)
                with sqlite3.connect(path) as src:
                    for entry in report:
                        columns = [r[1] for r in src.execute(f'PRAGMA table_info("{entry.table}")')]
                        expected = _rows(src, entry.table, columns)
                        self.assertEqual(_rows(target, entry.table, columns), expected, entry.table)
                        self.assertEqual(entry.rows, len(expected))
                        tables_seen.add(entry.table)
                        rows_copied += entry.rows
                target.close()
        # The copied files cover the main kinds of data, not just a corner.
        for table in ("fetches", "observations", "line_snapshots", "quota_usage", "sessions",
                      "artifact_admission_audit", "coverage_manifest_revisions",
                      "worker_jobs", "pacing_attempts", "bdl_reference_records"):
            self.assertIn(table, tables_seen)
        self.assertGreater(rows_copied, 500)

    def test_ids_continue_after_the_copy(self):
        source = Path(_tmp.name) / f"ids_{secrets.token_hex(4)}.sqlite"
        from sportsodds.store import Store
        with closing(Store(source)) as store:
            store.record_fetch("balldontlie", "ref", datetime(2026, 1, 1, tzinfo=timezone.utc), [])
            first = store.record_fetch("balldontlie", "ref2",
                                       datetime(2026, 1, 2, tzinfo=timezone.utc), [])
        schema = "i_" + secrets.token_hex(6)
        _copy(source, schema)
        copied = harness.open_store(schema)
        later = copied.record_fetch("balldontlie", "ref3", datetime(2026, 1, 3, tzinfo=timezone.utc), [])
        self.assertEqual(later, first + 1)

    def test_failed_copy_leaves_target_rows_and_next_id_unchanged(self):
        from sportsodds import pg_copy
        from sportsodds.store import Store
        source, schema = self._small_file(), "r_" + secrets.token_hex(6)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with closing(Store(source)) as store:
            store.record_fetch("balldontlie", "ref1", now, [])
            store.record_fetch("balldontlie", "ref2", now, [])
        copy_table = pg_copy._copy_table

        def fail_after_fetches(src, db, table, columns):
            report = copy_table(src, db, table, columns)
            if table == "fetches":
                raise pg_copy.CopyRefused("synthetic late failure")
            return report

        with unittest.mock.patch.object(pg_copy, "_copy_table", side_effect=fail_after_fetches):
            with self.assertRaisesRegex(pg_copy.CopyRefused, "synthetic late failure"):
                _copy(source, schema)
        target = _target(schema)
        self.assertEqual(target.execute("SELECT count(*) FROM fetches").fetchone()[0], 0)
        copied = harness.open_store(schema)
        self.assertEqual(copied.record_fetch("balldontlie", "fresh", now, []), 1)

    def _small_file(self):
        path = Path(_tmp.name) / f"small_{secrets.token_hex(4)}.sqlite"
        from sportsodds.store import Store
        with closing(Store(path)) as store:
            store.configure_quota("balldontlie", "acct", True, True, 5)
        return path

    def test_target_with_rows_is_refused_and_left_alone(self):
        from sportsodds.pg_copy import CopyRefused
        path, schema = self._small_file(), "e_" + secrets.token_hex(6)
        _copy(path, schema)
        with self.assertRaisesRegex(CopyRefused, "already has rows"):
            _copy(path, schema)
        self.assertEqual(len(_rows(_target(schema), "quota_scopes", ["provider_id"])), 1)

    def test_unknown_table_and_changed_columns_are_refused_before_writing(self):
        from sportsodds.pg_copy import CopyRefused
        for change, message in (("CREATE TABLE extra (x INTEGER)", "does not know: extra"),
                                ("ALTER TABLE quota_scopes ADD COLUMN note TEXT", "columns differ")):
            with self.subTest(change=change):
                path = self._small_file()
                with sqlite3.connect(path) as conn:
                    conn.execute(change)
                schema = "u_" + secrets.token_hex(6)
                with self.assertRaisesRegex(CopyRefused, message):
                    _copy(path, schema)
                db = _target(schema)
                if db.execute("SELECT to_regclass('quota_scopes')").fetchone()[0]:
                    self.assertEqual(db.execute("SELECT count(*) FROM quota_scopes").fetchone()[0], 0)

    def test_cli_reports_counts_and_never_the_password(self):
        from sportsodds import pg_copy
        path, out, err = self._small_file(), io.StringIO(), io.StringIO()
        harness._ensure_database()
        # Keep the test server’s authentication; a made-up password prevents the CLI from connecting.
        password = os.environ.get("PGPASSWORD")
        env = {"PGDATABASE": harness.DATABASE}
        with unittest.mock.patch.dict(os.environ, env), redirect_stdout(out), redirect_stderr(err):
            code = pg_copy.main([str(path), "--schema", "x_" + secrets.token_hex(6)])
            refused = pg_copy.main([str(Path(_tmp.name) / "missing.sqlite")])
        self.assertEqual((code, refused), (0, 1))
        self.assertIn('"rows": 1', out.getvalue())
        if password:
            self.assertFalse(password in out.getvalue() + err.getvalue(), "CLI exposed its database password")


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
