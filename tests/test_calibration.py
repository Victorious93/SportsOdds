import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.backtest import evaluate
from sportsodds.calibration import FLAGS, RESULTS, SMALL_SAMPLE, breakdown
from sportsodds.history import Sport
from sportsodds.precision import Direction
from sportsodds.store import Store

DEC = datetime(2026, 12, 2, 0, tzinfo=timezone.utc)
NOV = datetime(2026, 11, 2, 0, tzinfo=timezone.utc)
MIN = timedelta(minutes=10)


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("LAL", Sport.NBA, "LAL")
        s.add_team("BOS", Sport.NBA, "BOS")
        s.add_player("P1", Sport.NBA, "P1")
        s.add_game("gD", Sport.NBA, "2026-27", DEC, "LAL", "BOS")
        s.add_game("gN", Sport.NBA, "2026-27", NOV, "LAL", "BOS")
        early, late = [], []
        day = DEC - timedelta(days=1)
        while day > NOV - timedelta(days=20):
            if day.date() != NOV.date():
                gid = f"h{day:%m%d}"
                s.add_game(gid, Sport.NBA, "2026-27", day, "LAL", "BOS")
                reb = 0 if day.month == 11 and day.day in (20, 25) else 20
                blk = 0 if day.month == 12 or day.day == 30 else 20  # two most recent: misses
                (early if day < NOV else late).extend(
                    [("P1", gid, "pts", D(20)), ("P1", gid, "reb", D(reb)), ("P1", gid, "ast", D(0)),
                     ("P1", gid, "blk", D(blk))])
            day -= timedelta(days=1)
        s.record_fetch("prov", "box", NOV - timedelta(hours=2), early)
        s.record_fetch("prov", "box", DEC - timedelta(hours=2), late)
        s.record_lines("prov", "l", NOV - timedelta(hours=1) - MIN, [("P1", "gN", "pts", D("10.5"))])
        s.record_lines("prov", "l", DEC - timedelta(hours=1) - MIN,
                       [("P1", "gD", m, D("10.5")) for m in ("pts", "reb", "ast", "blk")])
        s.record_fetch("prov", "box", DEC + timedelta(hours=3),
                       [("P1", "gN", "pts", D(15)), ("P1", "gD", "pts", D(25)),
                        ("P1", "gD", "reb", D(5)), ("P1", "gD", "ast", D(3)),
                        ("P1", "gD", "blk", D(0))])
        done = DEC + timedelta(hours=6)
        for game, start, metric in (("gD", DEC, "pts"), ("gD", DEC, "reb"), ("gD", DEC, "ast"),
                                    ("gD", DEC, "stl"), ("gN", NOV, "pts")):
            evaluate(s, "run", "P1", game, metric, Direction.OVER, start - timedelta(hours=1), done)

    def test_by_tier(self):
        b = {x.key: x for x in breakdown(self.s, "run", "tier")}
        self.assertEqual(list(b), ["preferred", "minimum", "failed"])
        p, m, f = b["preferred"], b["minimum"], b["failed"]
        self.assertEqual((p.records, p.graded, p.outcome_hits, p.window_hits, p.window_games),
                         (2, 2, 2, 30, 30))
        self.assertEqual((m.records, m.results["miss"], m.window_hits, m.window_games), (1, 1, 13, 15))
        # failed: ast (0/15, miss) and stl (no line, not counted in window totals)
        self.assertEqual((f.records, f.results["miss"], f.results["no_line"], f.window_hits,
                          f.window_games), (2, 1, 1, 0, 15))
        self.assertEqual(set(p.results), set(RESULTS))
        self.assertTrue(all(x.small_sample for x in b.values()))

    def test_by_month_passed_only(self):
        b = breakdown(self.s, "run", "month")
        self.assertEqual([(x.key, x.records, x.outcome_hits) for x in b],
                         [("2026-11", 1, 1), ("2026-12", 2, 1)])

    def test_flags_recorded_and_by_flag(self):
        done = DEC + timedelta(hours=6)
        cut = DEC - timedelta(hours=1)
        for metric in ("pts", "blk", "stl"):
            evaluate(self.s, "run2", "P1", "gD", metric, Direction.OVER, cut, done)
        recs = {r["metric"]: r for r in self.s.evaluations("run2")}
        # owner decision #73: a failing trend flag fails the record; history rule still passed
        self.assertEqual((recs["blk"]["passed"], recs["blk"]["tier"], recs["blk"]["trend_flags"]),
                         (0, "minimum", "recent_misses"))
        self.assertIn("trend flag: recent_misses", recs["blk"]["reasons"].split("\n"))
        self.assertEqual((recs["pts"]["trend_flags"], recs["stl"]["trend_flags"]), ("", ""))
        # failed records keep their flags (ast: 0/15); by="flag" counts history-rule passes only
        self.assertEqual([r["trend_flags"] for r in self.s.evaluations("run")],
                         ["", "", "recent_misses", "", ""])
        b = {x.key: x for x in breakdown(self.s, "run2", "flag")}
        self.assertEqual(list(b), [*FLAGS, "none"])
        self.assertEqual((b["recent_misses"].records, b["recent_misses"].results["miss"]), (1, 1))
        self.assertEqual((b["none"].records, b["none"].outcome_hits), (1, 1))  # failed stl excluded
        self.assertEqual(b["thin_margin"].records, 0)

    def test_empty_and_invalid(self):
        self.assertEqual([x.records for x in breakdown(self.s, "nope", "tier")], [0, 0, 0])
        self.assertEqual(breakdown(self.s, "nope", "month"), ())
        for args in (("", "tier"), ("run", "week")):
            with self.assertRaises(ValueError):
                breakdown(self.s, *args)
        self.assertEqual(SMALL_SAMPLE, 30)


if __name__ == "__main__":
    unittest.main()
