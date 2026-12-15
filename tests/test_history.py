import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from sportsodds.history import Sport, Observation, summarize
from sportsodds.policy import ProviderBudget

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)

def rows(n):
    return [Observation(str(i), NOW-timedelta(days=i+1), Decimal(i % 3)) for i in range(n)]

class HistoryTests(unittest.TestCase):
    def test_windows(self):
        for sport in Sport:
            self.assertEqual(list(summarize(sport, rows(35), Decimal("1"), NOW)), [5,10,15])

    def test_ties(self):
        s = summarize(Sport.NBA, rows(15), Decimal("1"), NOW)[15]
        self.assertEqual((s.above, s.below, s.equal, s.missing), (5,5,5,0))
        self.assertTrue(s.complete)
        self.assertEqual(s.median_margin, Decimal("0"))

    def test_missing(self):
        r = rows(14)
        r[0] = Observation(r[0].game_id,r[0].played_at,None)
        s = summarize(Sport.NFL,r,Decimal("1"),NOW)[15]
        self.assertEqual(s.missing,2)
        self.assertFalse(s.complete)

    def test_future_duplicate_and_nonfinite(self):
        for r in (rows(1)*2,[Observation("x",NOW,Decimal(1))],
                  [Observation("x",NOW-timedelta(days=1),Decimal("NaN"))]):
            with self.assertRaises(ValueError):
                summarize(Sport.MLB,r,Decimal("1"),NOW)

    def test_repeated_local_hour_accepts_earlier_instant(self):
        eastern = ZoneInfo("America/New_York")
        prior = datetime(2026, 11, 1, 1, 50, tzinfo=eastern, fold=0)
        cutoff = datetime(2026, 11, 1, 1, 10, tzinfo=eastern, fold=1)
        result = summarize(Sport.NBA, [Observation("prior", prior, Decimal(2))],
                           Decimal(1), cutoff)
        self.assertEqual(result[5].above, 1)

    def test_repeated_local_hour_rejects_a_future_instant(self):
        eastern = ZoneInfo("America/New_York")
        future = datetime(2026, 11, 1, 1, 10, tzinfo=eastern, fold=1)
        cutoff = datetime(2026, 11, 1, 1, 50, tzinfo=eastern, fold=0)
        with self.assertRaisesRegex(ValueError, "future observation"):
            summarize(Sport.NFL, [Observation("future", future, Decimal(2))],
                      Decimal(1), cutoff)

    def test_repeated_local_hour_orders_window_by_actual_time(self):
        eastern = ZoneInfo("America/New_York")
        morning = datetime(2026, 11, 1, 1, 0, tzinfo=eastern)
        early = [Observation(f"early{i}", morning.replace(minute=50+i), Decimal(0))
                 for i in range(5)]
        late = Observation("late", morning.replace(minute=5, fold=1), Decimal(2))
        cutoff = morning.replace(hour=2)
        actual = summarize(Sport.MLB, [late, *early], Decimal(1), cutoff)[5]
        self.assertEqual((actual.above, actual.below), (1, 4))

    def test_order(self):
        self.assertEqual(summarize(Sport.MLB,rows(40),Decimal("1"),NOW),
                         summarize(Sport.MLB,list(reversed(rows(40))),Decimal("1"),NOW))

class BudgetTests(unittest.TestCase):
    def test_default_denies(self):
        self.assertFalse(ProviderBudget().allows())
        self.assertFalse(ProviderBudget(True,True,None).allows())

    def test_verified_quota(self):
        b=ProviderBudget(True,True,5,4)
        self.assertTrue(b.allows(1))
        self.assertFalse(b.allows(2))
        self.assertFalse(b.allows(-1))
        self.assertFalse(b.allows(True))
        self.assertFalse(ProviderBudget(True,False,5,0).allows())
        self.assertFalse(ProviderBudget(True,True,5,-1).allows())

if __name__ == "__main__":
    unittest.main()
