import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sportsodds.history import Observation, Sport, summarize
from sportsodds.precision import (Candidate, Direction, Tier, build_comparison,
                                  qualify, REQUIRED_CHECKS)

NOW = datetime(2026, 12, 1, 18, tzinfo=timezone.utc)
LINE = Decimal("10.5")


def obs(values):
    """values newest-first; None means eligible game with missing value."""
    return [Observation(f"g{i}", NOW - timedelta(days=i + 1),
                        None if v is None else Decimal(v)) for i, v in enumerate(values)]


def hits_pattern(n, misses_at=()):
    return [5 if i in misses_at else 15 for i in range(n)]


def cand(cid, values, sport=Sport.NBA, direction=Direction.OVER, game="G1",
         player=None, line_age=timedelta(minutes=5), checks=None):
    checks = {c: NOW - timedelta(minutes=10) for c in REQUIRED_CHECKS} if checks is None else checks
    return Candidate(cid, sport, game, player or cid, direction,
                     summarize(sport, obs(values), LINE, NOW), NOW - line_age, checks)


class QualifyTests(unittest.TestCase):
    def test_preferred_and_minimum_tiers(self):
        self.assertEqual(qualify(cand("a", hits_pattern(15)), NOW).tier, Tier.PREFERRED)
        self.assertEqual(qualify(cand("a", hits_pattern(15, {3})), NOW).tier, Tier.PREFERRED)
        q = qualify(cand("a", hits_pattern(15, {3, 4})), NOW)
        self.assertEqual((q.qualified, q.tier, q.hits[15]), (True, Tier.MINIMUM, 13))
        q = qualify(cand("a", hits_pattern(15, {3, 4, 5})), NOW)
        self.assertFalse(q.qualified)
        self.assertIsNone(q.tier)

    def test_under_direction_and_ties_are_not_hits(self):
        q = qualify(cand("a", [5] * 15, direction=Direction.UNDER), NOW)
        self.assertTrue(q.qualified)
        vals = [5] * 13 + ["10.5"] * 2
        self.assertEqual(qualify(cand("a", vals, direction=Direction.UNDER), NOW).tier, Tier.MINIMUM)
        vals = [5] * 12 + ["10.5"] * 3
        self.assertFalse(qualify(cand("a", vals, direction=Direction.UNDER), NOW).qualified)

    def test_incomplete_sample_rejected(self):
        self.assertFalse(qualify(cand("a", hits_pattern(14)), NOW).qualified)
        vals = hits_pattern(15)
        vals[0] = None
        q = qualify(cand("a", vals), NOW)
        self.assertIn("incomplete 15-game sample", q.reasons)

    def test_stale_line_and_checks(self):
        self.assertFalse(qualify(cand("a", hits_pattern(15), line_age=timedelta(hours=1)), NOW).qualified)
        self.assertFalse(qualify(cand("a", hits_pattern(15), line_age=-timedelta(minutes=1)), NOW).qualified)
        for missing in REQUIRED_CHECKS:
            checks = {c: NOW for c in REQUIRED_CHECKS if c != missing}
            q = qualify(cand("a", hits_pattern(15), checks=checks), NOW)
            self.assertIn(f"{missing} check missing or stale", q.reasons)
        stale = {c: NOW - timedelta(hours=3) for c in REQUIRED_CHECKS}
        self.assertFalse(qualify(cand("a", hits_pattern(15), checks=stale), NOW).qualified)

    def test_naive_cutoff_rejected(self):
        with self.assertRaises(ValueError):
            qualify(cand("a", hits_pattern(15)), NOW.replace(tzinfo=None))

    def test_mlb_supplemental_windows(self):
        # 35 games, misses spread so each window sits exactly at its threshold.
        # Thresholds: 15->13, 20->18, 25->22, 30->26, 35->31 (max misses 2,2,3,4,4).
        q = qualify(cand("a", hits_pattern(35, {0, 1, 20, 25}), sport=Sport.MLB), NOW)
        self.assertTrue(q.qualified, q.reasons)
        self.assertEqual(q.hits, {15: 13, 20: 18, 25: 22, 30: 26, 35: 31})
        self.assertEqual(q.not_evaluated, ())
        # One extra miss in games 31-35 fails only the 35-game window.
        q = qualify(cand("a", hits_pattern(35, {0, 1, 20, 25, 33}), sport=Sport.MLB), NOW)
        self.assertEqual(q.reasons, ("35-game hits 30 below 31",))

    def test_mlb_short_history_not_evaluated_not_cherry_picked(self):
        q = qualify(cand("a", hits_pattern(22), sport=Sport.MLB), NOW)
        self.assertTrue(q.qualified)
        self.assertEqual(q.not_evaluated, (25, 30, 35))
        # A filled window with missing values fails rather than being skipped.
        vals = hits_pattern(22)
        vals[18] = None
        q = qualify(cand("a", vals, sport=Sport.MLB), NOW)
        self.assertIn("incomplete 20-game sample", q.reasons)

    def test_nba_ignores_mlb_windows(self):
        q = qualify(cand("a", hits_pattern(35, {20, 21, 22, 23, 24, 25}), sport=Sport.NBA), NOW)
        self.assertTrue(q.qualified)
        self.assertEqual(list(q.hits), [15])


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.c = [cand("a", hits_pattern(15), game="G1"),
                  cand("b", hits_pattern(15, {1, 2}), game="G2"),
                  cand("c", hits_pattern(15), game="G3")]
        self.q = [qualify(c, NOW) for c in self.c]

    def test_two_and_three(self):
        comp = build_comparison(self.c[:2], self.q[:2], True)
        self.assertEqual(comp.candidate_ids, ("a", "b"))
        self.assertEqual(comp.tiers, (Tier.PREFERRED, Tier.MINIMUM))
        self.assertEqual(build_comparison(self.c, self.q, True, size=3).candidate_ids, ("a", "b", "c"))

    def test_refusals(self):
        self.assertIsNone(build_comparison(self.c[:2], self.q[:2], False))
        self.assertIsNone(build_comparison(self.c, self.q, True, size=2))
        self.assertIsNone(build_comparison(self.c[:1], self.q[:1], True))
        same_game = [self.c[0], cand("d", hits_pattern(15), game="G1")]
        self.assertIsNone(build_comparison(same_game, [qualify(x, NOW) for x in same_game], True))
        same_player = [self.c[0], cand("e", hits_pattern(15), game="G9", player="a")]
        self.assertIsNone(build_comparison(same_player, [qualify(x, NOW) for x in same_player], True))
        failed = cand("f", hits_pattern(15, {1, 2, 3}), game="G4")
        self.assertIsNone(build_comparison([self.c[0], failed], [self.q[0], qualify(failed, NOW)], True))
        self.assertIsNone(build_comparison(self.c[:2], [self.q[0], self.q[2]], True))
        with self.assertRaises(ValueError):
            build_comparison(self.c, self.q, True, size=4)


if __name__ == "__main__":
    unittest.main()
