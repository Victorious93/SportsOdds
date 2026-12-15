import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from zoneinfo import ZoneInfo

from sportsodds.history import Observation, Sport
from sportsodds.precision import Direction
from sportsodds.research import line_sensitivity, margin_profile, season_aggregate

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def obs(values):
    """values newest-first; None = eligible game with no value."""
    return [Observation(f"g{i}", NOW - timedelta(days=i + 1), None if v is None else D(v))
            for i, v in enumerate(values)]


class MarginTests(unittest.TestCase):
    def test_margin_window_matches_utc_history_at_repeated_hour(self):
        eastern = ZoneInfo("America/New_York")
        first_hour = datetime(2026, 11, 1, 1, 0, tzinfo=eastern)
        old = [Observation(f"early{i}", first_hour.replace(minute=30+i), D("5"))
               for i in range(15)]
        later = [Observation(f"late{i}", first_hour.replace(minute=i, fold=1), D("0"))
                 for i in range(2)]
        cutoff = first_hour.replace(hour=2)
        result = margin_profile(Sport.NBA, old + later, D("1"), cutoff)
        self.assertTrue(result.complete)
        self.assertEqual(result.min_margin, D("-1"))

    def test_profile_uses_only_latest_15(self):
        rows = obs([12] * 10 + [10] * 5 + [100] * 5)  # games 16-20 must be ignored
        p = margin_profile(Sport.NBA, rows, D("10.5"), NOW)
        self.assertEqual((p.observed, p.missing, p.complete), (15, 0, True))
        self.assertEqual((p.min_margin, p.max_margin, p.median_margin), (D("-0.5"), D("1.5"), D("1.5")))
        self.assertEqual(p.mean_margin, D("0.8333333333333333333333333333"))
        self.assertEqual(p.near_line, 5)  # |margin| <= 1
        self.assertAlmostEqual(float(p.stdev), 0.9759000729, places=8)

    def test_missing_not_zero_and_empty(self):
        p = margin_profile(Sport.MLB, obs([None, 2, 3]), D("1.5"), NOW)
        self.assertEqual((p.observed, p.missing, p.complete), (2, 13, False))
        self.assertEqual(p.min_margin, D("0.5"))
        e = margin_profile(Sport.NFL, obs([None]), D("1"), NOW)
        self.assertEqual((e.mean_margin, e.stdev, e.near_line), (None, None, 0))
        self.assertIsNone(margin_profile(Sport.NFL, obs([3]), D("1"), NOW).stdev)

    def test_validation(self):
        with self.assertRaises(ValueError):
            margin_profile(Sport.NBA, obs([1]), D("1"), NOW, band=D(-1))
        with self.assertRaises(ValueError):
            margin_profile(Sport.NBA, obs([1]) * 2, D("1"), NOW)  # duplicate game IDs
        with self.assertRaises(ValueError):
            margin_profile(Sport.NBA, [Observation("x", NOW, D(1))], D("1"), NOW)  # not before as_of


class SensitivityTests(unittest.TestCase):
    def test_fragile_over(self):
        # 13 results at 11, 2 at 9: over 10.5 is 13/15; at 11.0 the 11s become ties.
        rows = obs([11] * 13 + [9] * 2)
        s = line_sensitivity(Sport.NBA, rows, D("10.5"), Direction.OVER, NOW)
        self.assertEqual(s.lines, ((D("9.5"), 13), (D("10.0"), 13), (D("10.5"), 13),
                                   (D("11.0"), 0), (D("11.5"), 0)))
        self.assertTrue(s.complete)
        self.assertTrue(s.fragile)

    def test_robust_under(self):
        rows = obs([5] * 15)
        s = line_sensitivity(Sport.MLB, rows, D("10.5"), Direction.UNDER, NOW, step=D(1), steps=1)
        self.assertEqual(s.lines, ((D("9.5"), 15), (D("10.5"), 15), (D("11.5"), 15)))
        self.assertFalse(s.fragile)

    def test_incomplete_has_no_fragility_verdict(self):
        s = line_sensitivity(Sport.NFL, obs([20] * 14), D("10.5"), Direction.OVER, NOW)
        self.assertFalse(s.complete)
        self.assertIsNone(s.fragile)

    def test_validation(self):
        for kw in (dict(step=D(0)), dict(step=D("NaN")), dict(steps=0), dict(steps=11),
                   dict(steps=True), dict(direction="over")):
            args = dict(direction=Direction.OVER) | kw
            with self.assertRaises(ValueError, msg=kw):
                line_sensitivity(Sport.NBA, obs([1] * 15), D("1"), as_of=NOW, **args)


class SeasonTests(unittest.TestCase):
    def test_full_season_separate_from_window(self):
        rows = obs([10] * 15 + [20] * 10 + [None] * 3)
        a = season_aggregate(Sport.NBA, rows, NOW)
        self.assertEqual((a.games, a.observed, a.missing), (28, 25, 3))
        self.assertEqual((a.total, a.mean, a.median, a.minimum, a.maximum),
                         (D(350), D(14), D(10), D(10), D(20)))
        e = season_aggregate(Sport.MLB, [], NOW)
        self.assertEqual((e.games, e.total, e.mean), (0, None, None))


if __name__ == "__main__":
    unittest.main()
