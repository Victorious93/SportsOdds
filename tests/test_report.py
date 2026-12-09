import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.history import Sport
from sportsodds.precision import Direction, Tier
from sportsodds.report import NOTE, candidate_report
from sportsodds.store import Store

START = datetime(2026, 12, 2, 0, tzinfo=timezone.utc)
AS_OF = START - timedelta(hours=1)
H = timedelta(hours=1)


class NbaReportTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("LAL", Sport.NBA, "LAL")
        s.add_team("BOS", Sport.NBA, "BOS")
        s.add_player("P1", Sport.NBA, "P1")
        for i in range(16):
            s.add_game(f"h{i}", Sport.NBA, "2026-27", START - timedelta(days=i + 1), "LAL", "BOS")
        s.add_game("gT", Sport.NBA, "2026-27", START, "LAL", "BOS")
        values = [20, 21, 19, 22, 20, 21, 19, 20, 21, 19, 20, 21, 19, 5, 6, 30]  # newest first
        self.box = s.record_fetch("prov", "box", AS_OF - 48 * H,
                                  [("P1", f"h{i}", "pts", D(v)) for i, v in enumerate(values)])
        s.record_participations("prov", "roster", AS_OF - 48 * H,
                                [("P1", f"h{i}", "LAL") for i in range(16)])

    def evidence(self):
        self.s.record_availability("prov", "inj", AS_OF - H, [("P1", "gT", "available", None)])
        self.s.record_participations("prov", "roster", AS_OF - H, [("P1", "gT", "LAL")])
        self.s.record_news("fixture", "news", AS_OF - H, ["P1"], [],
                           reviewed_empty={"P1": "Synthetic review."})
        return self.s.record_lines("prov", "lines", AS_OF - timedelta(minutes=5),
                                   [("P1", "gT", "pts", D("10.5"))])

    def test_full_report_qualifies_with_provenance(self):
        lines = self.evidence()
        r = candidate_report(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF)
        self.assertTrue(r.qualification.qualified)
        self.assertEqual((r.qualification.tier, r.reasons), (Tier.MINIMUM, ()))
        self.assertEqual((r.line, r.windows[15].above), (D("10.5"), 13))
        self.assertEqual(r.context.covered(AS_OF, 2 * H),
                         ("injury", "availability", "matchup", "news"))
        self.assertEqual((r.trends.outliers, r.trends.flags), (("h13", "h14"), ()))  # outliers are misses
        self.assertEqual(r.margins.observed, 15)
        self.assertEqual(dict(r.sensitivity.lines)[D("10.5")], 13)
        self.assertEqual([(g.key, g.games) for g in r.splits.venue], [("home", 15)])
        self.assertEqual((r.season.games, r.season.maximum), (16, D(30)))
        self.assertIn(self.box, r.source_fetch_ids)
        self.assertIn(lines, r.source_fetch_ids)
        self.assertEqual(r.note, NOTE)

    def test_trend_flag_fails_report(self):  # owner decision #73
        self.evidence()
        self.s.record_fetch("prov", "fix", AS_OF - 2 * H, [("P1", "h3", "pts", D(40))])  # outlier hit
        r = candidate_report(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF)
        self.assertEqual(r.trends.flags, ("outlier_dependent",))
        self.assertEqual((r.qualification.qualified, r.reasons),
                         (False, ("trend flag: outlier_dependent",)))

    def test_missing_context_and_stale_line_are_reasons(self):
        self.s.record_lines("prov", "lines", AS_OF - 2 * H, [("P1", "gT", "pts", D("10.5"))])
        r = candidate_report(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF)
        self.assertFalse(r.qualification.qualified)
        self.assertIn("stale or future line", r.reasons)
        self.assertIn("news check missing or stale", r.reasons)
        self.assertIsNotNone(r.trends)  # descriptive parts are still produced

    def test_out_player_and_point_in_time(self):
        self.evidence()
        self.s.record_availability("prov", "inj", AS_OF + timedelta(minutes=10),
                                   [("P1", "gT", "out", None)])
        self.assertTrue(candidate_report(self.s, "P1", "gT", "pts", Direction.OVER,
                                         AS_OF).qualification.qualified)
        later = candidate_report(self.s, "P1", "gT", "pts", Direction.OVER,
                                 AS_OF + timedelta(minutes=20))
        self.assertIn("player reported out", later.reasons)

    def test_no_line(self):
        r = candidate_report(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF)
        self.assertEqual((r.qualification, r.reasons, r.windows, r.trends), (None, ("no line known",), None, None))
        self.assertEqual((r.season.observed, r.source_fetch_ids), (16, (self.box,)))

    def test_validation(self):
        with self.assertRaises(ValueError):
            candidate_report(self.s, "P1", "gT", "pts", Direction.OVER, START)  # not pre-game
        with self.assertRaises(ValueError):
            candidate_report(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            candidate_report(self.s, "P1", "nope", "pts", Direction.OVER, AS_OF)
        with self.assertRaises(ValueError):
            candidate_report(self.s, "P1", "gT", "pts", "over", AS_OF)
        with self.assertRaises(ValueError):
            candidate_report(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF, role="start")


class MlbRoleReportTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("NYY", Sport.MLB, "NYY")
        s.add_team("BOS", Sport.MLB, "BOS")
        s.add_player("SP", Sport.MLB, "SP")
        for i in range(17):
            s.add_game(f"m{i}", Sport.MLB, "2026", START - timedelta(days=i + 1), "NYY", "BOS")
        s.add_game("mT", Sport.MLB, "2026", START, "NYY", "BOS")
        s.record_fetch("prov", "box", AS_OF - 48 * H, [("SP", f"m{i}", "p_k", D(7)) for i in range(17)])
        s.record_lines("prov", "lines", AS_OF - timedelta(minutes=5), [("SP", "mT", "p_k", D("5.5"))])

    def test_role_filter_and_unknown_roles_block(self):
        self.s.record_pitching_roles("prov", "roles", AS_OF - 2 * H,
                                     [("SP", f"m{i}", "start") for i in range(16)])  # m16 unknown
        r = candidate_report(self.s, "SP", "mT", "p_k", Direction.OVER, AS_OF, role="start")
        self.assertEqual((r.unknown_role_games, r.windows[15].above), (("m16",), 15))
        self.assertFalse(r.qualification.qualified)
        self.assertIn("pitching role unknown for 1 game(s)", r.reasons)
        self.s.record_pitching_roles("prov", "roles", AS_OF - H, [("SP", "m16", "relief")])
        r = candidate_report(self.s, "SP", "mT", "p_k", Direction.OVER, AS_OF, role="start")
        self.assertEqual(r.unknown_role_games, ())
        self.assertNotIn("pitching role unknown for 1 game(s)", r.reasons)
        self.assertEqual(r.season.games, 16)


if __name__ == "__main__":
    unittest.main()
