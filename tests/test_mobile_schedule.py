from contextlib import closing
from datetime import date, datetime
from pathlib import Path
import sqlite3
import tempfile
import unittest

from sportsodds.history import Sport
from sportsodds.mobile_schedule import ScheduleUnavailable, read_schedule
from sportsodds.store import Store


class MobileScheduleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "slate #1.sqlite"
        store = Store(self.path)
        self.addCleanup(store.close)
        for sport in (Sport.NBA, Sport.NFL):
            prefix = sport.value
            store.add_team(prefix + "H", sport, "Home")
            store.add_team(prefix + "A", sport, "Away")
        for game, time, sport in [
            ("prior", "2026-03-08T04:59:59+00:00", Sport.NBA),
            ("first", "2026-03-08T05:00:00+00:00", Sport.NBA),
            ("a-tie", "2026-03-08T07:30:00+00:00", Sport.NBA),
            ("b-tie", "2026-03-08T07:30:00+00:00", Sport.NFL),
            ("last", "2026-03-09T03:59:59+00:00", Sport.NBA),
            ("next", "2026-03-09T04:00:00+00:00", Sport.NBA),
        ]:
            prefix = sport.value
            store.add_game(game, sport, "2026", datetime.fromisoformat(time),
                           prefix + "H", prefix + "A")
        self.day = date(2026, 3, 8)

    def test_dst_boundary_and_order(self):
        result = read_schedule(self.path, self.day, "America/New_York")
        self.assertEqual([g.game_id for g in result.games], ["first", "a-tie", "b-tie", "last"])
        self.assertEqual(result.games[0].home_team, "Home")
        self.assertEqual(result.source, "stored")
        self.assertFalse(result.freshness_verified)
        self.assertFalse(result.truncated)

    def test_filters_and_discloses_truncation(self):
        result = read_schedule(self.path, self.day, "America/New_York", sport=Sport.NBA, limit=2)
        self.assertEqual([g.game_id for g in result.games], ["first", "a-tie"])
        self.assertTrue(result.truncated)
        result = read_schedule(self.path, self.day, "America/New_York", sport=Sport.MLB)
        self.assertEqual(result.games, ())
        self.assertFalse(result.truncated)

    def test_selected_schedule_timestamp_must_match_store_utc_format(self):
        for stamp in ("2026-03-08T07:30:00.0000001+00:00",
                      "2026-03-08T07:30:00.000000-03:00"):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE games SET scheduled_at = ? WHERE game_id = 'a-tie'", (stamp,))
            before = self.path.read_bytes()
            with self.subTest(stamp=stamp), self.assertRaisesRegex(
                ScheduleUnavailable, "^Stored schedule unavailable$",
            ):
                # a-tie is the lookahead: don't report a seemingly clean but
                # truncated page if that next selected row cannot be ordered.
                read_schedule(self.path, self.day, "America/New_York", limit=1)
            self.assertEqual(self.path.read_bytes(), before)

    def test_fall_dst_boundary(self):
        store = Store(self.path)
        try:
            for game, timestamp in [("start-fall", "2026-11-01T04:00:00+00:00"),
                                    ("end-fall", "2026-11-02T04:59:59+00:00"),
                                    ("next-fall", "2026-11-02T05:00:00+00:00")]:
                store.add_game(game, Sport.NBA, "2026", datetime.fromisoformat(timestamp),
                               "NBAH", "NBAA")
        finally:
            store.close()
        result = read_schedule(self.path, date(2026, 11, 1), "America/New_York")
        self.assertEqual([g.game_id for g in result.games], ["start-fall", "end-fall"])

    def test_invalid_inputs(self):
        for zone in ("", "Etc/NotAZone", "../UTC", "/UTC"):
            with self.subTest(zone=zone), self.assertRaises(ValueError):
                read_schedule(self.path, self.day, zone)
        for limit in (True, 0, 201):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                read_schedule(self.path, self.day, "UTC", limit=limit)
        with self.assertRaises(ValueError):
            read_schedule(self.path, self.day, "UTC", sport="NBA")

    def test_missing_and_bad_database_fail_closed(self):
        missing = self.path.with_name("private-name-do-not-return.sqlite")
        with self.assertRaisesRegex(ScheduleUnavailable, "^Stored schedule unavailable$"):
            read_schedule(missing, self.day, "UTC")
        self.assertFalse(missing.exists())
        wrong = self.path.with_name("wrong.sqlite")
        wrong.write_bytes(b"not sqlite")
        with self.assertRaises(ScheduleUnavailable):
            read_schedule(wrong, self.day, "UTC")

    def test_leaves_snapshot_bytes_unchanged(self):
        before = self.path.read_bytes()
        read_schedule(self.path, self.day, "UTC")
        self.assertEqual(self.path.read_bytes(), before)
