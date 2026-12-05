import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sportsodds.jobs import JobQueue

class QueueTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,5,tzinfo=timezone.utc)
        self.q = JobQueue(clock=lambda: self.now)
        self.addCleanup(self.q.close)

    def submit(self, tenant="tenant1", key="key", ref="task1", attempts=1):
        return self.q.submit(tenant,key,"session1","profile1","research",ref,max_attempts=attempts)

    def test_idempotency_and_conflict(self):
        a = self.submit()
        self.assertEqual(a,self.submit())
        with self.assertRaises(ValueError):
            self.submit(ref="other")
        self.assertNotEqual(a.job_id,self.submit(tenant="tenant2").job_id)

    def test_claim_isolation_and_token(self):
        j=self.submit()
        self.assertIsNone(self.q.get("tenant2",j.job_id))
        self.assertIsNone(self.q.claim("tenant2","worker"))
        l=self.q.claim("tenant1","worker")
        self.assertEqual(l.job.state,"running")
        self.assertNotIn(l.token,repr(l))
        self.assertIsNone(self.q.claim("tenant1","other"))
        self.assertFalse(self.q.finish("tenant2",j.job_id,"worker",l.token,success=True))
        self.assertFalse(self.q.finish("tenant1",j.job_id,"other",l.token,success=True))
        self.assertFalse(self.q.finish("tenant1",j.job_id,"worker","x"*43,success=True))
        self.assertTrue(self.q.finish("tenant1",j.job_id,"worker",l.token,success=True,result_ref="r1"))
        self.assertFalse(self.q.finish("tenant1",j.job_id,"worker",l.token,success=True))
        self.assertEqual(self.q.get("tenant1",j.job_id).result_ref,"r1")

    def test_expiry_and_retry(self):
        j=self.submit(attempts=2)
        l=self.q.claim("tenant1","worker",lease_seconds=5)
        self.now+=timedelta(seconds=5)
        self.assertFalse(self.q.finish("tenant1",j.job_id,"worker",l.token,success=True))
        l2=self.q.claim("tenant1","worker",lease_seconds=5)
        self.assertEqual(l2.job.attempts,2)
        self.assertFalse(self.q.finish("tenant1",j.job_id,"worker",l.token,success=True))
        self.now+=timedelta(seconds=5)
        self.assertIsNone(self.q.claim("tenant1","worker"))
        self.assertEqual(self.q.get("tenant1",j.job_id).state,"failed")

    def test_explicit_failure(self):
        j=self.submit(attempts=2)
        l=self.q.claim("tenant1","worker")
        self.assertTrue(self.q.finish("tenant1",j.job_id,"worker",l.token,success=False))
        self.assertEqual(self.q.get("tenant1",j.job_id).state,"queued")
        l2=self.q.claim("tenant1","worker")
        self.assertTrue(self.q.finish("tenant1",j.job_id,"worker",l2.token,success=False))
        self.assertEqual(self.q.get("tenant1",j.job_id).state,"failed")

    def test_cancel(self):
        j=self.submit()
        l=self.q.claim("tenant1","worker")
        self.assertFalse(self.q.cancel("tenant2",j.job_id))
        self.assertTrue(self.q.cancel("tenant1",j.job_id))
        self.assertFalse(self.q.finish("tenant1",j.job_id,"worker",l.token,success=True))
        self.assertFalse(self.q.cancel("tenant1",j.job_id))
        self.assertIsNone(self.q.claim("tenant1","worker"))

    def test_invalid_inputs(self):
        for n in (0,6,True):
            with self.assertRaises(ValueError):
                self.submit(attempts=n)
        with self.assertRaises(ValueError):
            self.submit(ref="https://example.test/?key=secret")
        with self.assertRaises(ValueError):
            self.q.claim("tenant1","worker",lease_seconds=301)

    def test_persistence_and_concurrent_claim(self):
        with tempfile.TemporaryDirectory() as d:
            path=str(Path(d)/"jobs.db")
            q=JobQueue(path)
            j=q.submit("t","k","s","p","research","task")
            q.close()
            def claim(i):
                worker=JobQueue(path)
                try:
                    return worker.claim("t",f"w{i}")
                finally:
                    worker.close()
            with ThreadPoolExecutor(max_workers=4) as pool:
                leases=list(pool.map(claim,range(4)))
            self.assertEqual(sum(l is not None for l in leases),1)
            q=JobQueue(path)
            try:
                self.assertEqual(q.get("t",j.job_id).state,"running")
            finally:
                q.close()
