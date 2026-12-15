"""Static checks of the SQLite to PostgreSQL copy. No database or driver needed."""
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from sportsodds import pg_copy
from sportsodds.jobs import JobQueue
from sportsodds.manifest_store import ManifestArchive
from sportsodds.pacing import RequestPacer
from sportsodds.pg_schema import MODULE_TABLES
from sportsodds.store import Store


class KnownTablesTests(unittest.TestCase):
    def test_copy_knows_every_table_a_sqlite_file_can_hold(self):
        # A table the copy does not know is refused, so a new SQLite table must be added
        # to the PostgreSQL side before files that hold it can be copied.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "all.sqlite")
            for cls in (Store, ManifestArchive, JobQueue, RequestPacer):
                obj = cls(path)
                close = getattr(obj, "close", None)
                if close:
                    close()
            db = sqlite3.connect(path)
            try:
                names = {row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name NOT LIKE 'sqlite_%'")}
            finally:
                db.close()
        self.assertEqual(pg_copy._known_tables(), names | set(MODULE_TABLES))

    def test_copy_requires_explicit_dedicated_schema_before_connecting(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "empty.sqlite")
            sqlite3.connect(path).close()
            with patch.object(pg_copy, "open_connection",
                              side_effect=AssertionError("PostgreSQL must not be contacted")) as connect:
                for schema in (None, "", "public", "pg_catalog", "pg_temp", "information_schema",
                               "research-prod", "x" * 64):
                    with self.subTest(schema=schema), self.assertRaisesRegex(
                            pg_copy.CopyRefused, "explicit dedicated PostgreSQL schema"):
                        pg_copy.copy_sqlite_to_postgres(path, schema=schema)
                connect.assert_not_called()

    def test_copy_passes_explicit_dedicated_schema_to_the_connector(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "empty.sqlite")
            sqlite3.connect(path).close()
            marker = RuntimeError("test connector")
            with patch.object(pg_copy, "open_connection", side_effect=marker) as connect:
                with self.assertRaisesRegex(RuntimeError, "test connector"):
                    pg_copy.copy_sqlite_to_postgres(path, schema="research_migration")
            self.assertEqual(connect.call_args.kwargs["schema"], "research_migration")

    def test_target_only_tables_are_never_copied(self):
        self.assertFalse(pg_copy._known_tables() & pg_copy._TARGET_ONLY)


if __name__ == "__main__":
    unittest.main()
