import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.alerts import Change, material_changes
from sportsodds.availability import availability_check
from sportsodds.backtest import CONTEXT_NOT_REPLAYED, CONTEXT_PARTIAL, evaluate, summarize_run
from sportsodds.history import Sport, summarize
from sportsodds.precision import REQUIRED_CHECKS, Candidate, Direction, qualify
from sportsodds.store import Store

START = datetime(2026, 12, 2, 0, tzinfo=timezone.utc)
CUTOFF = START - timedelta(hours=1)
H = timedelta(hours=1)


class AvailabilityTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("LAL", Sport.NBA, "LAL")
        s.add_team("BOS", Sport.NBA, "BOS")
        s.add_player("P1", Sport.NBA, "P1")
        s.add_player("B1", Sport.MLB, "B1")
        for i in range(15):
            s.add_game(f"h{i}", Sport.NBA, "2026-27", START - timedelta(days=i + 1), "LAL", "BOS")
        s.add_game("gT", Sport.NBA, "2026-27", START, "LAL", "BOS")
        s.add_game("gU", Sport.NBA, "2026-27", START, "BOS", "LAL")
        s.record_fetch("prov", "box", CUTOFF - 48 * H, [("P1", f"h{i}", "pts", D(20)) for i in range(15)])

    def report(self, status, at, reason=None, game="gT"):
        return self.s.record_availability("prov", "injuries", at, [("P1", game, status, reason)])

    def test_store_and_point_in_time(self):
        f1 = self.report("questionable", CUTOFF - 3 * H, "ankle")
        f2 = self.report("out", CUTOFF - H, "ankle")
        self.assertIsNone(availability_check(self.s, "P1", "gT", CUTOFF - 4 * H))
        c = availability_check(self.s, "P1", "gT", CUTOFF - 2 * H)
        self.assertEqual((c.status, c.reason, c.fetch_id, c.unavailable), ("questionable", "ankle", f1, True))
        c = availability_check(self.s, "P1", "gT", CUTOFF)
        self.assertEqual((c.status, c.fetch_id, c.unavailable), ("out", f2, True))
        self.assertEqual(c.check_times(), {"injury": CUTOFF - H, "availability": CUTOFF - H})

    def test_validation_and_immutability(self):
        for rows in ([("P1", "gT", "maybe", None)], [("B1", "gT", "out", None)],
                     [("P1", "gT", "out", "x" * 201)], [("P1", "gT", "out", "two\nlines")],
                     [("P1", "gT", "out", None), ("P1", "nope", "out", None)]):
            with self.assertRaises(ValueError):
                self.s.record_availability("prov", "r", CUTOFF, rows)
        with self.assertRaises(ValueError):
            self.s.record_availability("prov", "", CUTOFF, [])
        self.assertIsNone(availability_check(self.s, "P1", "gT", CUTOFF))
        self.report("available", CUTOFF)
        for sql in ("UPDATE availability_reports SET status = 'out'", "DELETE FROM availability_reports"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.db.execute(sql)

    def test_qualify_fails_out_doubtful_and_questionable(self):
        obs = [o for o, _ in self.s.observations("P1", "pts", "2026-27", CUTOFF)]
        windows = summarize(Sport.NBA, obs, D("10.5"), CUTOFF)
        self.report("doubtful", CUTOFF - H)
        check = availability_check(self.s, "P1", "gT", CUTOFF)
        times = {c: CUTOFF - H for c in REQUIRED_CHECKS} | check.check_times()

        def cand(status):
            return Candidate("c", Sport.NBA, "gT", "P1", Direction.OVER, windows,
                             CUTOFF - timedelta(minutes=5), times, status, ())
        self.assertEqual(qualify(cand("doubtful"), CUTOFF).reasons, ("player reported doubtful",))
        self.assertFalse(qualify(cand("out"), CUTOFF).qualified)
        # owner decision #73: questionable now fails too
        self.assertEqual(qualify(cand("questionable"), CUTOFF).reasons, ("player reported questionable",))
        for ok in ("available", "unknown", None):
            self.assertTrue(qualify(cand(ok), CUTOFF).qualified, ok)

    def test_alerts(self):
        w = self.s.add_watch("t1", "P1", "gT", "pts", "over", CUTOFF - 10 * H)
        self.report("questionable", CUTOFF - 5 * H)
        self.report("out", CUTOFF - 2 * H)
        got = material_changes(self.s, w, "t1", CUTOFF - 6 * H, CUTOFF - 4 * H)
        self.assertEqual(got, [Change("availability_recorded", None, "questionable")])
        got = material_changes(self.s, w, "t1", CUTOFF - 4 * H, CUTOFF)
        self.assertEqual(got, [Change("availability_changed", "questionable", "out")])

    def test_backtest_replays_availability(self):
        for g in ("gT", "gU"):
            self.s.record_lines("prov", "lines", CUTOFF - timedelta(minutes=10), [("P1", g, "pts", D("10.5"))])
        self.s.record_fetch("prov", "box", START + 3 * H, [("P1", "gT", "pts", D(25)), ("P1", "gU", "pts", D(5))])
        self.report("out", CUTOFF - H)                     # gT: out at cutoff
        self.report("available", CUTOFF + 10 * H, game="gU")  # gU: report only after cutoff
        e = evaluate(self.s, "r", "P1", "gT", "pts", Direction.OVER, CUTOFF, START + 6 * H)
        self.assertEqual((e.passed, e.reasons, e.result), (False, ("player reported out",), "hit"))
        e2 = evaluate(self.s, "r", "P1", "gU", "pts", Direction.OVER, CUTOFF, START + 12 * H)
        self.assertTrue(e2.passed)
        recs = self.s.evaluations("r")
        self.assertEqual([r["context_checks"] for r in recs], [CONTEXT_PARTIAL, CONTEXT_NOT_REPLAYED])
        self.assertEqual(summarize_run(self.s, "r").context_checks, "mixed")


if __name__ == "__main__":
    unittest.main()
