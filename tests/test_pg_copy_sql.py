"""Static checks of the SQLite to PostgreSQL copy. No database or driver needed."""
import os
import sqlite3
import tempfile
import unittest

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

    def test_target_only_tables_are_never_copied(self):
        self.assertFalse(pg_copy._known_tables() & pg_copy._TARGET_ONLY)


if __name__ == "__main__":
    unittest.main()
