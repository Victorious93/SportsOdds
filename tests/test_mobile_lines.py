from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest

from sportsodds.history import Sport
from sportsodds.mobile_lines import LinesNotFound, LinesStarted, LinesUnavailable, read_lines
from sportsodds.store import ODDS_API_PROVIDER_ID, Store

START = datetime(2026, 12, 13, 21, 25, tzinfo=timezone.utc)
AS_OF = START - timedelta(minutes=20)


class MobileLinesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "private.sqlite"
        s = Store(self.path)

        def lines(ref, at, row, observed):
            s.record_lines(ODDS_API_PROVIDER_ID, ref, at, [row], observed_at={row[:3]: observed})
        try:
            for team in ("KC", "PHI"):
                s.add_team(team, Sport.NFL, team)
            s.add_player("P1", Sport.NFL, "Test Passer")
            s.add_player("P2", Sport.NFL, "Test Catcher")
            s.add_game("g1", Sport.NFL, "2026", START, "KC", "PHI")
            # An older and a newer capture for P1 passing yards; the newer one wins.
            lines("odds#1", AS_OF - timedelta(hours=3), ("P1", "g1", "passing_yards", D("240.5")), AS_OF - timedelta(hours=3))
            lines("odds#2", AS_OF - timedelta(minutes=5), ("P1", "g1", "passing_yards", D("245.5")), AS_OF - timedelta(minutes=10))
            lines("odds#3", AS_OF - timedelta(hours=2), ("P2", "g1", "receptions", D("5.5")), AS_OF - timedelta(hours=2))
            # Known only after as_of: never shown.
            lines("odds#4", AS_OF + timedelta(minutes=1), ("P2", "g1", "receptions", D("6.5")), AS_OF + timedelta(minutes=1))
        finally:
            s.close()

    def test_latest_line_per_player_and_metric(self):
        result = read_lines(self.path, "g1", AS_OF)
        rows = [(l.player_name, l.metric, l.line, l.fresh) for l in result.lines]
        self.assertEqual(rows, [("Test Catcher", "receptions", "5.5", False),
                                ("Test Passer", "passing_yards", "245.5", True)])
        self.assertFalse(result.truncated)
        self.assertEqual(result.max_line_age_minutes, 30)

    def test_refusals(self):
        with self.assertRaises(LinesNotFound):
            read_lines(self.path, "nope", AS_OF)
        with self.assertRaises(LinesStarted):
            read_lines(self.path, "g1", START)
        with self.assertRaises(ValueError):
            read_lines(self.path, "../g1", AS_OF)
        with self.assertRaises(LinesUnavailable):
            read_lines(self.path.with_name("missing.sqlite"), "g1", AS_OF)

    def test_read_only(self):
        before = self.path.stat().st_mtime_ns
        read_lines(self.path, "g1", AS_OF)
        self.assertEqual(self.path.stat().st_mtime_ns, before)


if __name__ == "__main__":
    unittest.main()
