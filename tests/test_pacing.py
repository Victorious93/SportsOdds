import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
from pathlib import Path
from sportsodds.pacing import RequestPacer

class PacingTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,5,tzinfo=timezone.utc)
        self.p = RequestPacer(clock=lambda:self.now)
        self.addCleanup(self.p.close)

    def test_default_denies(self):
        self.assertFalse(self.p.reserve("bdl","account"))
        self.p.configure("bdl","account",0)
        self.assertFalse(self.p.reserve("bdl","account"))

    def test_rolling_minute(self):
        self.p.configure("bdl","account",2)
        self.assertTrue(self.p.reserve("bdl","account"))
        self.now+=timedelta(seconds=10)
        self.assertTrue(self.p.reserve("bdl","account"))
        self.assertFalse(self.p.reserve("bdl","account"))
        self.now+=timedelta(seconds=49)
        self.assertFalse(self.p.reserve("bdl","account"))
        self.now+=timedelta(seconds=1)
        self.assertTrue(self.p.reserve("bdl","account"))
        self.assertFalse(self.p.reserve("bdl","account"))

    def test_scope_isolation_and_reconfigure(self):
        self.p.configure("bdl","one",1)
        self.p.configure("bdl","two",1)
        self.assertTrue(self.p.reserve("bdl","one"))
        self.assertTrue(self.p.reserve("bdl","two"))
        self.p.configure("bdl","one",0)
        self.p.configure("bdl","one",1)
        self.assertFalse(self.p.reserve("bdl","one"))
        self.assertFalse(self.p.reserve("other","one"))

    def test_clock_rollback(self):
        self.p.configure("bdl","account",3)
        self.assertTrue(self.p.reserve("bdl","account"))
        self.now-=timedelta(seconds=1)
        self.assertFalse(self.p.reserve("bdl","account"))

    def test_invalid_config(self):
        for limit in (-1,True,1.5):
            with self.assertRaises(ValueError):
                self.p.configure("bdl","account",limit)

    def test_shared_database_concurrency(self):
        with tempfile.TemporaryDirectory() as d:
            path=str(Path(d)/"pacing.db")
            p=RequestPacer(path,clock=lambda:self.now)
            p.configure("bdl","account",3)
            p.close()
            def reserve(_):
                q=RequestPacer(path,clock=lambda:self.now)
                try:
                    return q.reserve("bdl","account")
                finally:
                    q.close()
            with ThreadPoolExecutor(max_workers=5) as pool:
                self.assertEqual(sum(pool.map(reserve,range(12))),3)
            p=RequestPacer(path,clock=lambda:self.now)
            try:
                self.assertFalse(p.reserve("bdl","account"))
            finally:
                p.close()
