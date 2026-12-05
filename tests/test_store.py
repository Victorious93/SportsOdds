import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sportsodds.history import Sport, summarize
from sportsodds.store import Store

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


class QuotaTests(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        self.addCleanup(self.s.close)

    def test_fail_closed_defaults(self):
        self.assertFalse(self.s.reserve("unknown", "2026-12"))
        self.s.configure_provider("p", False, True, 10)
        self.assertFalse(self.s.reserve("p", "2026-12"))
        self.s.configure_provider("p", True, False, 10)
        self.assertFalse(self.s.reserve("p", "2026-12"))
        self.s.configure_provider("p", True, True, None)
        self.assertFalse(self.s.reserve("p", "2026-12"))
        self.assertEqual(self.s.used("p", "2026-12"), 0)

    def test_limit_and_periods(self):
        self.s.configure_provider("p", True, True, 3)
        self.assertTrue(self.s.reserve("p", "2026-12", 2))
        self.assertFalse(self.s.reserve("p", "2026-12", 2))
        self.assertTrue(self.s.reserve("p", "2026-12", 1))
        self.assertFalse(self.s.reserve("p", "2026-12", 1))
        self.assertEqual(self.s.used("p", "2026-12"), 3)
        self.assertTrue(self.s.reserve("p", "2027-01", 3))
        for bad in (0, -1, True, 1.0):
            self.assertFalse(self.s.reserve("p", "2027-02", bad))
        with self.assertRaises(ValueError):
            self.s.configure_provider("p", True, True, -1)

    def test_concurrent_reservations_never_exceed_limit(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "q.sqlite")
            setup = Store(path)
            setup.configure_provider("p", True, True, 25)
            setup.close()
            granted = []
            lock = threading.Lock()

            def worker():
                s = Store(path)
                n = sum(s.reserve("p", "2026-12") for _ in range(10))
                s.close()
                with lock:
                    granted.append(n)

            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            check = Store(path)
            self.assertEqual(sum(granted), 25)
            self.assertEqual(check.used("p", "2026-12"), 25)
            check.close()


class IngestionTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.configure_provider("prov", False, False, None)
        s.add_team("T1", Sport.NBA, "One")
        s.add_team("T2", Sport.NBA, "Two")
        s.add_team("M1", Sport.MLB, "Nine")
        s.add_player("P1", Sport.NBA, "Player One")
        s.add_player("B1", Sport.MLB, "Batter One")
        for i in range(16):
            s.add_game(f"g{i}", Sport.NBA, "2026-27", NOW - timedelta(days=i + 1), "T1", "T2")

    def test_reference_validation(self):
        with self.assertRaises(ValueError):
            self.s.add_game("x", Sport.NBA, "2026-27", NOW, "T1", "M1")
        with self.assertRaises(ValueError):
            self.s.add_game("x", Sport.NBA, "2026-27", NOW.replace(tzinfo=None), "T1", "T2")
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.add_game("x", Sport.NBA, "2026-27", NOW, "T1", "T1")

    def test_fetch_rejects_bad_rows_atomically(self):
        for rows in ([("B1", "g0", "pts", Decimal(1))],
                     [("P1", "g0", "pts", Decimal("NaN"))],
                     [("P1", "g0", "pts", 1.5)],
                     [("P1", "g0", "", Decimal(1))],
                     [("P1", "g1", "pts", Decimal(1)), ("P1", "nope", "pts", Decimal(1))]):
            with self.assertRaises(ValueError):
                self.s.record_fetch("prov", "ref", NOW, rows)
        with self.assertRaises(ValueError):
            self.s.record_fetch("prov", "", NOW, [])
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM fetches").fetchone()[0], 0)

    def test_latest_value_point_in_time_and_provenance(self):
        f1 = self.s.record_fetch("prov", "box/1", NOW - timedelta(hours=5),
                                 [("P1", f"g{i}", "pts", Decimal("20")) for i in range(15)])
        f2 = self.s.record_fetch("prov", "box/2-correction", NOW - timedelta(hours=1),
                                 [("P1", "g0", "pts", Decimal("8.5")), ("P1", "g1", "pts", None)])
        latest = {o.game_id: (o.value, fid) for o, fid in self.s.observations("P1", "pts", "2026-27", NOW)}
        self.assertEqual(latest["g0"], (Decimal("8.5"), f2))
        self.assertEqual(latest["g1"], (None, f2))
        self.assertEqual(latest["g2"], (Decimal("20"), f1))
        before = {o.game_id: o.value for o, _ in
                  self.s.observations("P1", "pts", "2026-27", NOW - timedelta(hours=2))}
        self.assertEqual(before["g0"], Decimal("20"))
        # Games on/after the cutoff are excluded (no look-ahead).
        early = self.s.observations("P1", "pts", "2026-27", NOW - timedelta(days=10, hours=-1))
        self.assertTrue(all(o.played_at < NOW - timedelta(days=9) for o, _ in early))
        summary = summarize(Sport.NBA, [o for o, _ in self.s.observations("P1", "pts", "2026-27", NOW)],
                            Decimal("10.5"), NOW)[15]
        self.assertEqual((summary.above, summary.below, summary.missing), (13, 1, 1))

    def test_append_only(self):
        self.s.record_fetch("prov", "ref", NOW, [("P1", "g0", "pts", Decimal(1))])
        for sql in ("UPDATE observations SET value = '2'", "DELETE FROM observations",
                    "UPDATE fetches SET source_ref = 'x'", "DELETE FROM fetches"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.db.execute(sql)

    def test_mixed_offsets_order_correctly(self):
        est = timezone(timedelta(hours=-5))
        self.s.record_fetch("prov", "a", datetime(2026, 11, 30, 20, tzinfo=est),  # 01:00Z Dec 1
                            [("P1", "g0", "pts", Decimal(1))])
        self.s.record_fetch("prov", "b", datetime(2026, 12, 1, 0, 30, tzinfo=timezone.utc),
                            [("P1", "g0", "pts", Decimal(2))])
        (o, _), = self.s.observations("P1", "pts", "2026-27", NOW + timedelta(hours=2))
        self.assertEqual(o.value, Decimal(1))


if __name__ == "__main__":
    unittest.main()
