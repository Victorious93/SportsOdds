"""Offline safety checks for the operator-owned research catalog."""
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from sportsodds.mobile_research import list_registered_research


class CatalogFileTests(unittest.TestCase):
    def test_regular_catalog_still_lists_registrations(self):
        with tempfile.TemporaryDirectory() as folder:
            catalog = Path(folder) / "catalog.json"
            catalog.write_text('{"version": 2, "reports": {}}', encoding="utf-8")
            result = list_registered_research(catalog, datetime.now(timezone.utc),
                                              archive_path=Path(folder) / "archive.sqlite")
            self.assertEqual(result["reports"], [])

    @unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(os, "O_NONBLOCK"), "POSIX FIFO required")
    def test_nonregular_catalog_is_unavailable_without_waiting_for_a_writer(self):
        # Isolate the blocking regression so a bad read cannot hang the test suite.
        script = """
from datetime import datetime, timezone
from pathlib import Path
import sys

from sportsodds.mobile_research import ResearchUnavailable, list_registered_research, read_research

path = Path(sys.argv[1])
now = datetime.now(timezone.utc)
archive = path.with_name("unused.sqlite")
calls = (
    lambda: list_registered_research(path, now, archive_path=archive),
    lambda: read_research(path.with_name("unused-store.sqlite"), path, "game", now),
)
for call in calls:
    try:
        call()
    except ResearchUnavailable as exc:
        assert str(exc) in ("Stored research unavailable", "Stored research index unavailable")
    else:
        raise AssertionError("nonregular catalog accepted")
"""
        with tempfile.TemporaryDirectory() as folder:
            catalog = Path(folder) / "catalog.json"
            os.mkfifo(catalog, 0o600)
            try:
                result = subprocess.run([sys.executable, "-c", script, str(catalog)],
                                        capture_output=True, text=True, timeout=4)
            except subprocess.TimeoutExpired:
                self.fail("reading a nonregular catalog waited for a writer")
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
