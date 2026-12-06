import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sportsodds.backtest import CONTEXT_NOT_REPLAYED, evaluate, summarize_run
from sportsodds.history import Sport
from sportsodds.precision import Direction
from sportsodds.store import Store

GAME_AT = datetime(2026, 12, 1, 0, tzinfo=timezone.utc)
CUTOFF = GAME_AT - timedelta(hours=1)
AFTER = GAME_AT + timedelta(hours=6)
D = Decimal


class BacktestTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("T1", Sport.MLB, "One")
        s.add_team("T2", Sport.MLB, "Two")
        for pid in ("P1", "P2"):
            s.add_player(pid, Sport.MLB, pid)
        for i in range(15):
            s.add_game(f"h{i}", Sport.MLB, "2026", GAME_AT - timedelta(days=i + 1), "T1", "T2")
        for gid in ("gT", "gU"):
            s.add_game(gid, Sport.MLB, "2026", GAME_AT, "T1", "T2")
        # 3 vs a 1.5 line: clears by more than the 1.0 thin-margin band (owner decision #73)
        hist = [(pid, f"h{i}", "hits", D(3)) for i in range(15) for pid in ("P1", "P2")]
        s.record_fetch("prov", "box/history", CUTOFF - timedelta(days=1), hist)

    def lines(self, line="1.5", at=CUTOFF - timedelta(minutes=10), games=("gT",), pid="P1"):
        self.s.record_lines("prov", "lines", at, [(pid, g, "hits", D(line)) for g in games])

    def result(self, value, game="gT", at=GAME_AT + timedelta(hours=4), pid="P1"):
        self.s.record_fetch("prov", "box/result", at, [(pid, game, "hits", value)])

    def run_eval(self, direction=Direction.OVER, game="gT", run="r1", pid="P1", **kw):
        return evaluate(self.s, run, pid, game, "hits", direction, kw.pop("cutoff", CUTOFF),
                        kw.pop("evaluated_at", AFTER), **kw)

    def test_hit_miss_push_void(self):
        self.lines()
        self.result(D(3))
        e = self.run_eval()
        self.assertEqual((e.passed, e.result), (True, "hit"))
        rec = self.s.evaluations("r1")[0]
        self.assertEqual((rec["tier"], rec["hits"], rec["line"], rec["actual"]), ("preferred", 15, "1.5", "3"))
        self.assertEqual(rec["context_checks"], CONTEXT_NOT_REPLAYED)
        self.result(D(1), at=GAME_AT + timedelta(hours=5))  # later correction is used
        self.assertEqual(self.run_eval(run="r2").result, "miss")
        self.lines("2", games=("gU",))
        self.result(D(2), game="gU")
        self.assertEqual(self.run_eval(game="gU").result, "push")
        self.s.record_lines("prov", "lines", CUTOFF - timedelta(minutes=5), [("P2", "gT", "hits", D("1.5"))])
        self.result(None, pid="P2")
        self.assertEqual(self.run_eval(pid="P2").result, "void")

    def test_failed_rule_still_recorded_and_graded(self):
        self.lines()
        self.result(D(0))
        e = self.run_eval(direction=Direction.UNDER)  # history 2 > 1.5 every game: 0 under-hits
        self.assertEqual((e.passed, e.result, e.reasons), (False, "hit", ("15-game hits 0 below 13",)))

    def test_pending_and_no_line(self):
        self.lines()
        self.assertEqual(self.run_eval().result, "pending")
        self.result(D(3))
        self.assertEqual(self.run_eval(evaluated_at=GAME_AT + timedelta(hours=1)).result, "pending")
        e = self.run_eval(game="gU")
        self.assertEqual((e.passed, e.result, e.reasons), (False, "no_line", ("no line known at cutoff",)))

    def test_no_look_ahead(self):
        self.lines(at=CUTOFF + timedelta(minutes=1))  # line only known after cutoff
        self.assertEqual(self.run_eval().result, "no_line")
        self.lines("1.5")
        # History correction retrieved after the cutoff must not be used.
        self.s.record_fetch("prov", "box/fix", CUTOFF + timedelta(minutes=1),
                            [("P1", f"h{i}", "hits", D(0)) for i in range(5)])
        self.result(D(3))
        e = self.run_eval(run="r2")
        self.assertEqual((e.passed, self.s.evaluations("r2")[0]["hits"]), (True, 15))
        # Line moved after cutoff: the record keeps the line known at cutoff.
        self.lines("9.5", at=CUTOFF + timedelta(minutes=2))
        self.assertEqual(self.run_eval(run="r3").result, "hit")
        self.assertEqual(self.s.evaluations("r3")[0]["line"], "1.5")

    def test_stale_line(self):
        self.lines(at=CUTOFF - timedelta(hours=2))
        self.result(D(3))
        e = self.run_eval()
        self.assertEqual((e.passed, e.reasons), (False, ("stale line at cutoff",)))
        self.assertTrue(self.run_eval(run="r2", max_line_age=timedelta(hours=3)).passed)

    def test_argument_validation(self):
        self.lines()
        for kw in (dict(cutoff=GAME_AT), dict(evaluated_at=CUTOFF - timedelta(seconds=1)),
                   dict(cutoff=CUTOFF.replace(tzinfo=None)), dict(game="missing"), dict(run=""),
                   dict(direction="over")):
            with self.assertRaises(ValueError, msg=kw):
                self.run_eval(**kw)
        self.assertEqual(self.s.evaluations("r1"), [])

    def test_summary_and_immutability(self):
        self.lines()
        self.lines(games=("gU",))
        self.result(D(3))
        self.run_eval()                              # passed, hit
        self.run_eval(direction=Direction.UNDER)     # failed, miss
        self.run_eval(game="gU")                     # passed, pending
        summary = summarize_run(self.s, "r1")
        self.assertEqual((summary.evaluated, summary.passed), (3, 2))
        self.assertEqual(summary.results_passed, {"hit": 1, "pending": 1})
        self.assertEqual(summary.results_all, {"hit": 1, "miss": 1, "pending": 1})
        self.assertIn("not a calibrated probability", summary.note)
        for sql in ("UPDATE evaluations SET result = 'hit'", "DELETE FROM evaluations",
                    "UPDATE line_snapshots SET line = '0'", "DELETE FROM line_snapshots"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.db.execute(sql)


class LineStoreTests(unittest.TestCase):
    def test_lines_validated_and_point_in_time(self):
        s = Store()
        self.addCleanup(s.close)
        s.add_team("T1", Sport.NBA, "One")
        s.add_team("T2", Sport.NBA, "Two")
        s.add_player("P1", Sport.NBA, "P1")
        s.add_game("g", Sport.NBA, "2026-27", GAME_AT, "T1", "T2")
        for rows in ([("P1", "g", "pts", None)], [("P1", "g", "pts", D("Inf"))],
                     [("P1", "x", "pts", D(1))], [("P1", "g", "", D(1))]):
            with self.assertRaises(ValueError):
                s.record_lines("prov", "ref", CUTOFF, rows)
        f1 = s.record_lines("prov", "a", CUTOFF - timedelta(hours=1), [("P1", "g", "pts", D("20.5"))])
        f2 = s.record_lines("prov", "b", CUTOFF, [("P1", "g", "pts", D("21.5"))])
        self.assertIsNone(s.latest_line("P1", "g", "pts", CUTOFF - timedelta(hours=2)))
        self.assertEqual(s.latest_line("P1", "g", "pts", CUTOFF - timedelta(minutes=1))[::2], (D("20.5"), f1))
        self.assertEqual(s.latest_line("P1", "g", "pts", CUTOFF)[::2], (D("21.5"), f2))
        self.assertEqual(s.game("g"), (Sport.NBA, "2026-27", GAME_AT))
        self.assertIsNone(s.game("x"))
        with self.assertRaises(ValueError):
            s.add_evaluation({"run_id": "r"})


if __name__ == "__main__":
    unittest.main()
