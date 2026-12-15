import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from zoneinfo import ZoneInfo

from sportsodds.history import Observation, Sport
from sportsodds.precision import Direction
from sportsodds.trends import trend_flags

AS_OF = datetime(2026, 12, 2, tzinfo=timezone.utc)
LINE = D("10.5")


def obs(values):
    """values[0] is the most recent game."""
    return [Observation(f"g{i}", AS_OF - timedelta(days=i + 1), None if v is None else D(v))
            for i, v in enumerate(values)]


def flags(values, direction=Direction.OVER, **kw):
    return trend_flags(Sport.NBA, obs(values), LINE, direction, AS_OF, **kw)


STEADY = [15, 16, 14, 15, 16, 14, 15, 16, 14, 15, 16, 14, 15, 9, 8]  # 13/15, misses oldest


class TrendTests(unittest.TestCase):
    def test_repeated_hour_keeps_both_most_recent_misses(self):
        eastern = ZoneInfo("America/New_York")
        first_hour = datetime(2026, 11, 1, 1, 0, tzinfo=eastern)
        old = [Observation(f"early{i}", first_hour.replace(minute=30+i), D("5"))
               for i in range(15)]
        later = [Observation(f"late{i}", first_hour.replace(minute=i, fold=1), D("0"))
                 for i in range(2)]
        cutoff = first_hour.replace(hour=2)
        result = trend_flags(Sport.NBA, old + later, D("1"), Direction.OVER, cutoff)
        self.assertEqual((result.hits, result.recent_non_hits), (13, 2))
        self.assertIn("recent_misses", result.flags)

    def test_clean_pass_has_no_flags(self):
        r = flags(STEADY)
        self.assertEqual((r.observed, r.hits, r.flags), (15, 13, ()))
        self.assertEqual((r.outlier_hits, r.thin_hits, r.recent_non_hits), (0, 0, 0))

    def test_outlier_dependent(self):
        r = flags([40, 15, 16, 14, 15, 16, 14, 15, 16, 14, 15, 16, 41, 5, 4])
        self.assertEqual(r.hits, 13)
        self.assertEqual(r.outliers, ("g0", "g12", "g13", "g14"))
        self.assertEqual(r.outlier_hits, 2)
        self.assertEqual(r.flags, ("outlier_dependent",))
        # a looser threshold finds no outliers
        self.assertEqual(flags([40, 15, 16, 14, 15, 16, 14, 15, 16, 14, 15, 16, 41, 5, 4],
                               outlier_k=D(20)).flags, ())

    def test_zero_mad_flags_no_outliers(self):
        r = flags([20] * 14 + [1])
        self.assertEqual((r.outliers, r.flags), ((), ()))

    def test_thin_margin_and_band(self):
        values = [11, 11, 11] + STEADY[3:]
        r = flags(values)
        self.assertEqual((r.hits, r.thin_hits, r.flags), (13, 3, ("thin_margin",)))
        self.assertEqual(flags(values, band=D("0.4")).flags, ())

    def test_relative_band_owner_decision_79(self):
        self.assertEqual(flags(STEADY).thin_band, D("1.05"))  # 10% of 10.5
        # low-count prop: 2 hits clears a 1.5 line by 0.5, which is not below the 0.5 floor
        low = trend_flags(Sport.MLB, obs([2] * 13 + [0, 1]), D("1.5"), Direction.OVER, AS_OF)
        self.assertEqual((low.hits, low.thin_band, low.thin_hits, low.flags),
                         (13, D("0.5"), 0, ()))
        # a large line scales the band: 27 on 25.5 clears by 1.5 < 2.55
        big = trend_flags(Sport.NBA, obs([27] * 3 + [35] * 10 + [10, 10]), D("25.5"),
                          Direction.OVER, AS_OF)
        self.assertEqual((big.thin_band, big.thin_hits, big.flags), (D("2.55"), 3, ("thin_margin",)))
        # under: 9.5 sits 1.0 below 10.5 (thin); explicit band replaces the default
        under = flags([D("9.5")] * 3 + [5] * 10 + [15, 15], Direction.UNDER)
        self.assertEqual((under.thin_hits, under.flags), (3, ("thin_margin",)))
        self.assertEqual(flags([D("9.5")] * 3 + [5] * 10 + [15, 15], Direction.UNDER,
                               band=D(1)).flags, ())  # clears by exactly the band: not thin

    def test_recent_misses_counts_ties_and_missing(self):
        r = flags([D("10.5"), None] + STEADY[:13])
        self.assertEqual((r.hits, r.recent_non_hits, r.flags), (13, 2, ("incomplete", "recent_misses")))
        self.assertEqual(flags([5] + STEADY[:13] + [16]).flags, ())  # one recent miss
        self.assertEqual(flags([5] + STEADY[:13] + [16], recent_non_hits=1).flags, ("recent_misses",))

    def test_under_direction_and_failing_window(self):
        r = flags([6, 5, 7, 6, 5, 7, 6, 5, 7, 6, 5, 7, 6, 12, 13], Direction.UNDER)
        self.assertEqual((r.hits, r.flags), (13, ()))
        r = flags([11] * 5 + [15] * 7 + [5] * 3)  # 12 hits: already below the rule
        self.assertEqual((r.hits, r.thin_hits, r.flags), (12, 5, ()))  # thin_margin only for a pass

    def test_short_history(self):
        r = flags([15, 16, 14])
        self.assertEqual((r.observed, r.recent_non_hits), (3, 2))
        self.assertEqual(r.flags, ("incomplete", "recent_misses"))

    def test_validation(self):
        with self.assertRaises(ValueError):
            flags(STEADY, direction="over")
        for kw in ({"band": D(-1)}, {"band": D("NaN")}, {"band": 1}, {"outlier_k": D(0)},
                   {"recent_non_hits": 0}, {"recent_non_hits": 6}, {"recent_non_hits": True}):
            with self.assertRaises(ValueError, msg=kw):
                flags(STEADY, **kw)
        with self.assertRaises(ValueError):  # future observation
            trend_flags(Sport.NBA, obs(STEADY), LINE, Direction.OVER, AS_OF - timedelta(days=3))


if __name__ == "__main__":
    unittest.main()
