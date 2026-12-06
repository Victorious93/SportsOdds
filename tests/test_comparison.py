import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.comparison import compare, dependence_evidence
from sportsodds.history import Sport
from sportsodds.precision import Direction, Tier
from sportsodds.report import candidate_report
from sportsodds.store import Store

DAY = datetime(2026, 12, 2, 0, tzinfo=timezone.utc)
AS_OF = DAY - timedelta(hours=1)
H = timedelta(hours=1)
# player -> (team, target game); gA LAL-BOS and gB NYK-MIA on DAY, gC MIA-BOS on DAY+1
PLAYERS = {"P1": ("LAL", "gA"), "P2": ("NYK", "gB"), "P3": ("MIA", "gC"), "P4": ("BOS", "gA")}


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        for t in ("LAL", "BOS", "NYK", "MIA", "XXX"):
            s.add_team(t, Sport.NBA, t)
        s.add_game("gA", Sport.NBA, "2026-27", DAY, "LAL", "BOS")
        s.add_game("gB", Sport.NBA, "2026-27", DAY + timedelta(hours=2), "NYK", "MIA")
        s.add_game("gC", Sport.NBA, "2026-27", DAY + timedelta(days=1), "MIA", "BOS")
        for p, (team, game) in PLAYERS.items():
            s.add_player(p, Sport.NBA, p)
            for i in range(15):
                s.add_game(f"{p}h{i}", Sport.NBA, "2026-27", DAY - timedelta(days=i + 1), team, "XXX")
            s.record_fetch("prov", "box", AS_OF - 48 * H, [(p, f"{p}h{i}", "pts", D(20)) for i in range(15)])
            s.record_participations("prov", "roster", AS_OF - H, [(p, game, team)])
            s.record_availability("prov", "inj", AS_OF - H, [(p, game, "available", None)])
            s.record_news("brave", "news", AS_OF - H, [p], [])
            s.record_lines("prov", "lines", AS_OF - timedelta(minutes=5), [(p, game, "pts", D("10.5"))])

    def report(self, p, metric="pts", direction=Direction.OVER, as_of=AS_OF):
        return candidate_report(self.s, p, PLAYERS[p][1], metric, direction, as_of)

    def test_links(self):
        ev = dependence_evidence(self.s, [("P1", "gA"), ("P2", "gB"), ("P3", "gC")], AS_OF)
        self.assertEqual([(e.a[0], e.b[0], e.links) for e in ev],
                         [("P1", "P2", ("same_date",)),
                          ("P1", "P3", ("same_opponent",)),
                          ("P2", "P3", ("faces_other_team",))])
        ev = dependence_evidence(self.s, [("P1", "gA"), ("P4", "gA")], AS_OF)
        self.assertEqual(ev[0].links, ("same_game", "same_date", "faces_other_team"))
        # before participation was recorded, team links are unknown, not guessed
        ev = dependence_evidence(self.s, [("P1", "gA"), ("P3", "gC")], AS_OF - 2 * H)
        self.assertEqual(ev[0].links, ("team_unknown",))

    def test_compare_forms_comparison_with_evidence(self):
        res = compare(self.s, [self.report("P1"), self.report("P3")], correlation_reviewed=True)
        self.assertEqual(res.reasons, ())
        self.assertEqual(res.comparison.tiers, (Tier.PREFERRED, Tier.PREFERRED))
        self.assertEqual(res.evidence[0].links, ("same_opponent",))
        res3 = compare(self.s, [self.report(p) for p in ("P1", "P2", "P3")], True, size=3)
        self.assertEqual(len(res3.comparison.candidate_ids), 3)

    def test_refusals_with_reasons(self):
        res = compare(self.s, [self.report("P1"), self.report("P3")], correlation_reviewed=False)
        self.assertEqual((res.comparison, res.reasons), (None, ("correlation review not attested",)))
        self.assertEqual(len(res.evidence), 1)  # evidence still returned for the reviewer
        res = compare(self.s, [self.report("P1"), self.report("P4")], True)
        self.assertEqual(res.reasons, ("items share a player or game",))
        res = compare(self.s, [self.report("P1"), self.report("P3", direction=Direction.UNDER)], True)
        self.assertEqual(res.reasons, ("P3/gC/pts: does not qualify",))
        res = compare(self.s, [self.report("P1"), self.report("P3", metric="reb")], True)
        self.assertEqual(res.reasons, ("P3/gC/reb: no line known",))

    def test_validation(self):
        with self.assertRaises(ValueError):
            compare(self.s, [self.report("P1"), self.report("P3", as_of=AS_OF - timedelta(minutes=1))], True)
        with self.assertRaises(ValueError):
            compare(self.s, [self.report("P1")], True)
        with self.assertRaises(ValueError):
            compare(self.s, [self.report("P1"), self.report("P3")], True, size=4)
        with self.assertRaises(ValueError):
            dependence_evidence(self.s, [("P1", "gA")], AS_OF)
        with self.assertRaises(ValueError):
            dependence_evidence(self.s, [("P1", "nope"), ("P3", "gC")], AS_OF)
        with self.assertRaises(ValueError):
            dependence_evidence(self.s, [("P1", "gA"), ("P3", "gC")], AS_OF.replace(tzinfo=None))


if __name__ == "__main__":
    unittest.main()
