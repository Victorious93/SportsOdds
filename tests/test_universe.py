import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from unittest import mock

from sportsodds import backtest
from sportsodds.backtest import run_universe, summarize_run
from sportsodds.history import Sport
from sportsodds.store import Store

D0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
H = timedelta(hours=1)
LEAD = H


class UniverseTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("LAL", Sport.NBA, "LAL")
        s.add_team("BOS", Sport.NBA, "BOS")
        for p in ("P1", "P2"):
            s.add_player(p, Sport.NBA, p)
        for i in range(15):
            s.add_game(f"h{i}", Sport.NBA, "2026-27", D0 - timedelta(days=i + 1), "LAL", "BOS")
        s.record_fetch("prov", "box", D0 - 12 * H,
                       [(p, f"h{i}", "pts", D(20)) for p in ("P1", "P2") for i in range(15)])
        # games in range: g1 (day 1), g2 (day 2); out of range: g9 (day 9)
        for gid, day in (("g1", 1), ("g2", 2), ("g9", 9)):
            s.add_game(gid, Sport.NBA, "2026-27", D0 + timedelta(days=day), "LAL", "BOS")
        g1, g2 = D0 + timedelta(days=1), D0 + timedelta(days=2)
        s.record_lines("prov", "l", g1 - 2 * H + timedelta(minutes=40),
                       [("P1", "g1", "pts", D("10.5")), ("P2", "g1", "pts", D("30.5")),
                        ("P1", "g1", "reb", D("5.5"))])
        s.record_lines("prov", "l", g2 - timedelta(minutes=20), [("P1", "g2", "pts", D("10.5"))])  # after cutoff
        s.record_lines("prov", "l", D0 + timedelta(days=9) - 2 * H, [("P1", "g9", "pts", D("10.5"))])
        self.end = D0 + timedelta(days=3)
        self.done = D0 + timedelta(days=4)

    def test_line_universe(self):
        rows = self.s.line_universe(Sport.NBA, "pts", D0, self.end)
        self.assertEqual([(p, g) for p, g, _, _ in rows], [("P1", "g1"), ("P2", "g1"), ("P1", "g2")])
        for bad in ((D0, D0), (D0.replace(tzinfo=None), self.end)):
            with self.assertRaises(ValueError):
                self.s.line_universe(Sport.NBA, "pts", *bad)

    def test_every_known_line_both_directions(self):
        r = run_universe(self.s, "u1", Sport.NBA, "pts", D0, self.end, LEAD, self.done)
        self.assertEqual((r.evaluated, r.excluded_late_line), (4, 1))
        recs = self.s.evaluations("u1")
        self.assertEqual([(x["player_id"], x["game_id"], x["direction"], x["passed"]) for x in recs],
                         [("P1", "g1", "over", 1), ("P1", "g1", "under", 0),
                          ("P2", "g1", "over", 0), ("P2", "g1", "under", 1)])
        self.assertTrue(all(x["cutoff"] == recs[0]["cutoff"] for x in recs))
        self.assertEqual(summarize_run(self.s, "u1").results_all, {"pending": 4})

    def test_run_id_cannot_be_topped_up(self):
        run_universe(self.s, "u1", Sport.NBA, "pts", D0, self.end, LEAD, self.done)
        with self.assertRaises(ValueError):
            run_universe(self.s, "u1", Sport.NBA, "pts", D0, self.end, LEAD, self.done)
        self.assertEqual(len(self.s.evaluations("u1")), 4)

    def test_all_or_nothing(self):
        real = backtest.evaluate
        calls = []

        def flaky(*a, **k):
            calls.append(1)
            if len(calls) == 3:
                raise RuntimeError("boom")
            return real(*a, **k)
        with mock.patch.object(backtest, "evaluate", flaky):
            with self.assertRaises(RuntimeError):
                run_universe(self.s, "u2", Sport.NBA, "pts", D0, self.end, LEAD, self.done)
        self.assertEqual(self.s.evaluations("u2"), [])
        run_universe(self.s, "u2", Sport.NBA, "pts", D0, self.end, LEAD, self.done)  # store still usable
        self.assertEqual(len(self.s.evaluations("u2")), 4)

    def test_validation(self):
        for kw in ({"run_id": ""}, {"lead": timedelta(0)}, {"evaluated_at": D0},
                   {"evaluated_at": self.done.replace(tzinfo=None)}):
            args = dict(run_id="u3", lead=LEAD, evaluated_at=self.done) | kw
            with self.assertRaises(ValueError, msg=kw):
                run_universe(self.s, args["run_id"], Sport.NBA, "pts", D0, self.end,
                             args["lead"], args["evaluated_at"])
        self.assertEqual(self.s.evaluations("u3"), [])


if __name__ == "__main__":
    unittest.main()
