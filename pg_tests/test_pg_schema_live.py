"""Live checks of the PostgreSQL schema through psql. No Python database driver.

Connection settings come from the standard libpq variables (PGHOST, PGPORT,
PGUSER, PGPASSWORD). Without PGHOST the tests skip, unless
SPORTSODDS_REQUIRE_PG=1 is set (as in CI), in which case they fail: a skipped
database check is not a passing one.
"""
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import unittest

from sportsodds.pg_schema import (APPEND_ONLY, MODULE_IMMUTABLE, MODULE_TABLES,
                                  SCHEMA_VERSION, postgres_schema)
from sportsodds.store import Store

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_pg_schema import sqlite_store_with_module_tables  # noqa: E402

REQUIRED = os.environ.get("SPORTSODDS_REQUIRE_PG") == "1"
AVAILABLE = bool(os.environ.get("PGHOST")) and shutil.which("psql") is not None

SEED = """
INSERT INTO teams VALUES ('H', 'NBA', 'Home'), ('A', 'NBA', 'Away');
INSERT INTO players VALUES ('p1', 'NBA', 'Player');
INSERT INTO games VALUES ('g1', 'NBA', '2026', '2026-03-08T00:00:00.000000+00:00', 'H', 'A');
INSERT INTO fetches (provider_id, source_ref, retrieved_at)
    VALUES ('balldontlie', 'ref', '2026-03-07T00:00:00.000000+00:00');
INSERT INTO observations VALUES ('p1', 'g1', 'points', '21', 1);
INSERT INTO availability_reports VALUES ('p1', 'g1', 'available', NULL, 1);
INSERT INTO news_checks VALUES ('p1', 1, NULL, NULL);
INSERT INTO news_items (player_id, headline, url, published_at, fetch_id)
    VALUES ('p1', 'Headline', 'https://example.org/a', '2026-03-06T00:00:00.000000+00:00', 1);
INSERT INTO pitching_roles VALUES ('p1', 'g1', 'start', 1);
INSERT INTO participations VALUES ('p1', 'g1', 'H', 1);
INSERT INTO line_snapshots VALUES ('p1', 'g1', 'points', '20.5', 1, NULL);
INSERT INTO evaluations (run_id, player_id, game_id, metric, direction, cutoff, evaluated_at,
    passed, reasons, result, context_checks, trend_flags, coverage)
    VALUES ('r', 'p1', 'g1', 'points', 'over', 'c', 'e', 0, '', 'pending', 'not_replayed', '',
            'not_checked');
INSERT INTO dispatch_log VALUES ('req', 's', 'p', 'balldontlie', 'q', '2026-03', 1,
    'https://api.example.org/x', '2026-03-07T00:00:00.000000+00:00', 'ok', '', 1);
INSERT INTO watches (tenant_id, player_id, game_id, metric, direction, created_at)
    VALUES ('t', 'p1', 'g1', 'points', 'over', '2026-03-07T00:00:00.000000+00:00');
"""


def psql(database: str, sql: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["psql", "-X", "-q", "-tA", "--set", "ON_ERROR_STOP=1", "-d", database, "-1", "-f", "-"],
        input=sql, capture_output=True, text=True, timeout=60)


@unittest.skipUnless(AVAILABLE or REQUIRED, "set PGHOST to run live PostgreSQL schema checks")
class LivePostgresSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not AVAILABLE:
            raise AssertionError("SPORTSODDS_REQUIRE_PG=1 but PGHOST or psql is missing")
        cls.db = "sportsodds_schema_" + secrets.token_hex(6)
        admin = os.environ.get("PGDATABASE", "postgres")
        # CREATE DATABASE cannot run inside the single transaction psql -1 opens.
        created = subprocess.run(["psql", "-X", "-q", "-d", admin, "-c",
                                  f"CREATE DATABASE {cls.db}"],
                                 capture_output=True, text=True, timeout=60)
        assert created.returncode == 0, created.stderr
        applied = psql(cls.db, postgres_schema())
        assert applied.returncode == 0, applied.stderr
        seeded = psql(cls.db, SEED)
        assert seeded.returncode == 0, seeded.stderr

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["psql", "-X", "-q", "-d", os.environ.get("PGDATABASE", "postgres"),
                        "-c", f"DROP DATABASE IF EXISTS {cls.db}"],
                       capture_output=True, text=True, timeout=60)

    def query(self, sql: str) -> str:
        result = psql(self.db, sql)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def refused(self, sql: str, message: str):
        result = psql(self.db, sql)
        self.assertNotEqual(result.returncode, 0, sql)
        self.assertIn(message, result.stderr, sql)

    def test_applying_twice_is_safe(self):
        self.assertEqual(psql(self.db, postgres_schema()).returncode, 0)
        self.assertEqual(self.query("SELECT version FROM schema_meta"), str(SCHEMA_VERSION))

    def test_columns_match_sqlite(self):
        store = sqlite_store_with_module_tables()
        try:
            for table in self.query(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name <> 'schema_meta' "
                    "ORDER BY table_name").splitlines():
                expected = [r[1] for r in store.db.execute(f"PRAGMA table_info({table})")]
                actual = self.query(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = "
                    f"'public' AND table_name = '{table}' ORDER BY ordinal_position").splitlines()
                self.assertEqual(actual, expected, table)
        finally:
            store.close()

    def test_every_text_column_collates_by_byte(self):
        self.assertEqual(self.query(
            "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' "
            "AND data_type = 'text' AND collation_name IS DISTINCT FROM 'C'"), "0")

    def test_append_only_tables_refuse_change(self):
        for table in APPEND_ONLY:
            column = self.query(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = "
                f"'public' AND table_name = '{table}' AND ordinal_position = 2")
            # A no-op assignment still fires a row trigger.
            self.refused(f"UPDATE {table} SET {column} = {column};", f"{table} is append-only")
            self.refused(f"DELETE FROM {table};", f"{table} is append-only")
            self.refused(f"TRUNCATE {table} CASCADE;", "is append-only")

    def test_watch_can_be_removed_once_only(self):
        self.refused("DELETE FROM watches;", "watches are never deleted")
        self.refused("TRUNCATE watches;", "watches are never deleted")
        self.refused("UPDATE watches SET metric = 'rebounds';", "can only be removed, once")
        self.refused("UPDATE watches SET removed_at = '2026-03-06T00:00:00.000000+00:00';",
                     "violates check constraint")
        # Removal inside a rolled-back transaction proves the first removal is allowed.
        self.assertEqual(self.query(
            "UPDATE watches SET removed_at = '2026-03-08T00:00:00.000000+00:00' RETURNING 1;"
            "ROLLBACK;"), "1")

    def test_constraints_carry_over(self):
        self.refused("INSERT INTO teams VALUES ('X', 'NHL', 'Nope');", "check constraint")
        self.refused("INSERT INTO games VALUES ('g2', 'NBA', '2026', 't', 'H', 'H');",
                     "check constraint")
        self.refused("INSERT INTO news_items (player_id, headline, url, published_at, fetch_id) "
                     "VALUES ('p1', 'h', 'http://insecure', 't', 1);", "check constraint")
        self.refused("INSERT INTO observations VALUES ('p1', 'g1', 'points', '1', 999);",
                     "foreign key")

    def test_newer_database_is_refused(self):
        newer = psql(self.db, f"UPDATE schema_meta SET version = {SCHEMA_VERSION + 1};"
                     + postgres_schema())
        self.assertNotEqual(newer.returncode, 0)
        self.assertIn("newer than version", newer.stderr)
        # The single transaction rolled back, so the recorded version is unchanged.
        self.assertEqual(self.query("SELECT version FROM schema_meta"), str(SCHEMA_VERSION))

    def test_module_tables_keep_their_sqlite_rules(self):
        self.query("""INSERT INTO fetches (fetch_id, provider_id, source_ref, retrieved_at)
            VALUES (900, 'balldontlie', 'ref', 't');
            INSERT INTO bdl_reference_records VALUES (900, 'teams', 'T1', NULL);
            INSERT INTO artifact_admission_audit (grant_id, tenant_id, session_id, purpose,
                attempted_at, outcome, reason) VALUES ('g', 't', 's', 'p', 'a', 'allowed', '');
            INSERT INTO nflverse_reschedules VALUES ('g1', 'a', 'b', 'c', 'g');""")
        updates = {"bdl_reference_records": "status_state = 'x'",
                   "artifact_admission_audit": "tenant_id = tenant_id",
                   "nflverse_reschedules": "grant_id = grant_id"}
        self.assertEqual(set(updates), set(MODULE_IMMUTABLE))
        for table, message in MODULE_IMMUTABLE.items():
            self.refused(f"UPDATE {table} SET {updates[table]};", message)
            self.refused(f"DELETE FROM {table};", message)
            self.refused(f"TRUNCATE {table};", message)
        self.refused("INSERT INTO reference_checkpoints VALUES ('r', 'b', NULL, NULL, 'paused');",
                     "check constraint")

    def test_version_1_database_is_upgraded(self):
        db = "sportsodds_upgrade_" + secrets.token_hex(6)
        admin = os.environ.get("PGDATABASE", "postgres")
        subprocess.run(["psql", "-X", "-q", "-d", admin, "-c", f"CREATE DATABASE {db}"],
                       check=True, capture_output=True, timeout=60)
        try:
            first = psql(db, postgres_schema())
            self.assertEqual(first.returncode, 0, first.stderr)
            # Make it look like version 1: no module tables, version 1 recorded.
            drop = "".join(f"DROP TABLE {t} CASCADE;" for t in reversed(MODULE_TABLES))
            downgraded = psql(db, drop + "UPDATE schema_meta SET version = 1;")
            self.assertEqual(downgraded.returncode, 0, downgraded.stderr)
            upgraded = psql(db, postgres_schema())
            self.assertEqual(upgraded.returncode, 0, upgraded.stderr)
            result = psql(db, "SELECT version FROM schema_meta; SELECT count(*) FROM "
                          "information_schema.tables WHERE table_schema = 'public' AND "
                          f"table_name IN ({', '.join(repr(t) for t in MODULE_TABLES)});")
            self.assertEqual(result.stdout.split(), [str(SCHEMA_VERSION), str(len(MODULE_TABLES))])
        finally:
            subprocess.run(["psql", "-X", "-q", "-d", admin, "-c", f"DROP DATABASE IF EXISTS {db}"],
                           capture_output=True, timeout=60)


if __name__ == "__main__":
    unittest.main()
