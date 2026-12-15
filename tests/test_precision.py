import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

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
         player=None, line_age=timedelta(minutes=5), checks=None, status=None, flags=()):
    checks = {c: NOW - timedelta(minutes=10) for c in REQUIRED_CHECKS} if checks is None else checks
    return Candidate(cid, sport, game, player or cid, direction,
                     summarize(sport, obs(values), LINE, NOW), NOW - line_age, checks,
                     status, flags)


class QualifyTests(unittest.TestCase):
    def test_owner_decision_73_questionable_and_trend_flags_fail(self):
        self.assertTrue(qualify(cand("a", hits_pattern(15)), NOW).qualified)
        self.assertEqual(qualify(cand("a", hits_pattern(15), status="questionable"), NOW).reasons,
                         ("player reported questionable",))
        self.assertEqual(qualify(cand("a", hits_pattern(15), flags=None), NOW).reasons,
                         ("trend flags not checked",))
        q = qualify(cand("a", hits_pattern(15), flags=("recent_misses", "thin_margin")), NOW)
        self.assertEqual((q.qualified, q.tier, q.reasons),
                         (False, None, ("trend flag: thin_margin", "trend flag: recent_misses")))
        self.assertTrue(qualify(cand("a", hits_pattern(15), flags=("incomplete",)), NOW).qualified)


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

    def test_future_news_in_second_repeated_hour_cannot_qualify(self):
        zone = ZoneInfo("America/New_York")
        cutoff = datetime(2026, 11, 1, 1, 50, tzinfo=zone, fold=0)
        news = datetime(2026, 11, 1, 1, 45, tzinfo=zone, fold=1)
        candidate = replace(cand("a", hits_pattern(15)), line_observed_at=cutoff,
                            checks_verified_at={c: news if c == "news" else cutoff
                                                for c in REQUIRED_CHECKS})
        self.assertEqual(qualify(candidate, cutoff).reasons, ("news check missing or stale",))

    def test_stale_news_in_first_repeated_hour_uses_elapsed_time(self):
        zone = ZoneInfo("America/New_York")
        cutoff = datetime(2026, 11, 1, 1, 45, tzinfo=zone, fold=1)
        news = datetime(2026, 11, 1, 0, 30, tzinfo=zone)
        candidate = replace(cand("a", hits_pattern(15)), line_observed_at=cutoff,
                            checks_verified_at={c: news if c == "news" else cutoff
                                                for c in REQUIRED_CHECKS})
        self.assertEqual(qualify(candidate, cutoff).reasons, ("news check missing or stale",))

    def test_fresh_line_stays_fresh_when_wall_clock_moves_backward(self):
        zone = ZoneInfo("America/New_York")
        cutoff = datetime(2026, 11, 1, 1, 10, tzinfo=zone, fold=1)
        line = datetime(2026, 11, 1, 1, 50, tzinfo=zone, fold=0)
        candidate = replace(cand("a", hits_pattern(15)), line_observed_at=line,
                            checks_verified_at={c: cutoff for c in REQUIRED_CHECKS})
        self.assertTrue(qualify(candidate, cutoff).qualified)

    def test_naive_cutoff_rejected(self):
        with self.assertRaises(ValueError):
            qualify(cand("a", hits_pattern(15)), NOW.replace(tzinfo=None))

    def test_all_sports_use_only_15_games(self):
        # Misses in games 16-35 never matter, for any sport.
        for sport in Sport:
            q = qualify(cand("a", hits_pattern(35, {1, 2, 20, 21, 22, 23, 24, 25}), sport=sport), NOW)
            self.assertEqual((q.qualified, q.tier, q.hits), (True, Tier.MINIMUM, {15: 13}), sport)
            q = qualify(cand("a", hits_pattern(15, {1, 2, 3}), sport=sport), NOW)
            self.assertEqual(q.reasons, ("15-game hits 12 below 13",), sport)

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
