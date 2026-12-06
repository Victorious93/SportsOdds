import json
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
from sportsodds.balldontlie import Resource
from sportsodds.checkpoints import Checkpoint,CheckpointBusy
from sportsodds.credentials import Binding,EnvironmentCredentials
from sportsodds.history import Sport
from sportsodds.operations import Entitlement,OperationDispatcher,ReferenceTask,reference_operation_id
from sportsodds.pacing import RequestPacer
from sportsodds.reference import import_page
from sportsodds.session_policy import AccessTier,ConnectionType,Profile,Session
from sportsodds.store import Store
from sportsodds.transport import Response

NOW=datetime(2026,12,5,tzinfo=timezone.utc)

class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=str(Path(self.tmp.name)/"store.db")
        self.s=Store(self.path)
        self.addCleanup(lambda:self.s.close())
        self.pacer=RequestPacer(clock=lambda:NOW)
        self.addCleanup(self.pacer.close)
        self.op=reference_operation_id(Sport.NBA,Resource.PLAYERS)
        self.profile=Profile("p","t","balldontlie",ConnectionType.API,AccessTier.FREE,
            "ref","acct",True,True,frozenset({self.op}))
        self.s.save_profile(self.profile)
        self.s.save_session(Session("s","t",frozenset({"p"}),True))
        self.s.configure_quota("balldontlie","acct",True,True,10)
        self.pacer.configure("balldontlie","acct",10)
        self.creds=EnvironmentCredentials([Binding("t","p","balldontlie","ref",self.op,
            "api.balldontlie.io","/v1/players","Authorization","SPORTSODDS_SECRET_TEST")],
            {"SPORTSODDS_SECRET_TEST":"fixture"})
        self.ent=Entitlement("t","p","acct",self.op,"2026-12",1,NOW+timedelta(days=1),True,True)
        self.task=ReferenceTask(Sport.NBA,Resource.PLAYERS)
        self.calls=[]
        self.pages={None:42,42:None}

    def run_task(self,max_pages=1,tenant="t",checkpoint="run1"):
        def get(req):
            cursor=parse_qs(urlsplit(req.url).query).get("cursor")
            cursor=int(cursor[0]) if cursor else None
            self.calls.append(cursor)
            data={"data":[{"id":cursor or 1,"first_name":"Test","last_name":str(cursor or 1)}],
                  "meta":{"next_cursor":self.pages[cursor]}}
            return Response(req.request_id,req.url,200,json.dumps(data).encode())
        d=OperationDispatcher(self.s,self.creds,self.pacer,[self.ent],clock=lambda:NOW,get=get)
        return d.references(tenant,"s","p",self.task,max_pages=max_pages,checkpoint_id=checkpoint)

    def test_restart_resume_and_complete_idempotency(self):
        first=self.run_task()
        self.assertEqual((first.rows,first.next_cursor,first.cursor_chain_complete),(1,42,False))
        self.s.close()
        self.s=Store(self.path)
        second=self.run_task()
        self.assertTrue(second.cursor_chain_complete)
        self.assertEqual((second.rows,len(second.fetch_ids)),(2,2))
        self.assertEqual(second.fetch_ids[0],first.fetch_ids[0])
        again=self.run_task()
        self.assertEqual(again.fetch_ids,second.fetch_ids)
        self.assertEqual(self.calls,[None,42])
        self.assertEqual(self.s.used("balldontlie","acct","2026-12"),2)

    def test_quota_stop_and_resume(self):
        self.s.configure_quota("balldontlie","acct",True,True,1)
        first=self.run_task(max_pages=2)
        self.assertEqual((first.stop_reason,first.rows,first.next_cursor),("preflight_denied",1,42))
        self.s.configure_quota("balldontlie","acct",True,True,2)
        second=self.run_task(max_pages=2)
        self.assertTrue(second.cursor_chain_complete)
        self.assertEqual(self.calls,[None,42])

    def test_revoke_and_wrong_tenant(self):
        self.run_task()
        self.assertEqual(self.run_task(tenant="other").fetch_ids,())
        self.s.save_session(Session("s","t",frozenset(),True))
        self.assertEqual(self.run_task().stop_reason,"access_denied")
        self.assertEqual(self.calls,[None])

    def test_cycle_across_runs(self):
        self.pages={None:42,42:43,43:42}
        self.run_task()
        self.run_task()
        r=self.run_task()
        self.assertEqual(r.stop_reason,"cursor_loop")
        self.assertFalse(r.cursor_chain_complete)
        self.assertEqual(self.run_task().stop_reason,"cursor_loop")
        self.assertEqual(self.calls,[None,42,43])

    def test_exclusive_claim_and_binding(self):
        with Checkpoint(self.s,"claim",["a"]):
            other=Store(self.path)
            try:
                with self.assertRaises(CheckpointBusy):
                    with Checkpoint(other,"claim",["a"]):
                        pass
            finally:
                other.close()
        with self.assertRaises(ValueError):
            with Checkpoint(self.s,"claim",["b"]):
                pass

    def test_atomic_callback_rollback(self):
        body=json.dumps({"data":[{"id":1,"first_name":"A","last_name":"B"}],"meta":{"next_cursor":42}}).encode()
        with Checkpoint(self.s,"rollback",["a"]) as cp:
            def fail(page):
                cp.record(None,page)
                raise ValueError("abort")
            with self.assertRaises(ValueError):
                import_page(self.s,Sport.NBA,Resource.PLAYERS,body,NOW,on_commit=fail)
            self.assertEqual(cp.progress().fetch_ids,())
            self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM players").fetchone()[0],0)
            self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM fetches").fetchone()[0],0)
