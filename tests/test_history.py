import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from sportsodds.history import Sport, Observation, summarize
from sportsodds.policy import ProviderBudget

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)

def rows(n):
    return [Observation(str(i), NOW-timedelta(days=i+1), Decimal(i % 3)) for i in range(n)]

class HistoryTests(unittest.TestCase):
    def test_windows(self):
        for sport in (Sport.NBA, Sport.NFL):
            self.assertEqual(list(summarize(sport, rows(35), Decimal("1"), NOW)), [5,10,15])
        self.assertEqual(list(summarize(Sport.MLB, rows(35), Decimal("1"), NOW)), [5,10,15,20,25,30,35])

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
