import json
import unittest
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from urllib.parse import urlsplit,parse_qs
from sportsodds.balldontlie import Resource
from sportsodds.credentials import Binding,EnvironmentCredentials
from sportsodds.history import Sport
from sportsodds.operations import Entitlement,OperationDispatcher,ReferenceTask,reference_operation_id
from sportsodds.pacing import RequestPacer
from sportsodds.session_policy import AccessTier,ConnectionType,Profile,Session
from sportsodds.store import Store
from sportsodds.transport import Response

NOW=datetime(2026,12,5,tzinfo=timezone.utc)

class ReferenceDispatchTests(unittest.TestCase):
    def setUp(self):
        self.s=Store()
        self.addCleanup(self.s.close)
        self.pacer=RequestPacer(clock=lambda:NOW)
        self.addCleanup(self.pacer.close)
        self.op=reference_operation_id(Sport.NBA,Resource.PLAYERS)
        self.profile=Profile("p","t","balldontlie",ConnectionType.API,AccessTier.FREE,
            "ref","acct",True,True,frozenset({self.op}))
        self.s.save_profile(self.profile)
        self.s.save_session(Session("s","t",frozenset({"p"}),True))
        self.s.configure_quota("balldontlie","acct",True,True,5)
        self.pacer.configure("balldontlie","acct",5)
        self.creds=EnvironmentCredentials([Binding("t","p","balldontlie","ref",self.op,
            "api.balldontlie.io","/v1/players","Authorization","SPORTSODDS_SECRET_TEST")],
            {"SPORTSODDS_SECRET_TEST":"fixture"})
        self.e=Entitlement("t","p","acct",self.op,"2026-12",1,NOW+timedelta(days=1),True,True)
        self.task=ReferenceTask(Sport.NBA,Resource.PLAYERS)
        self.calls=[]
        self.cursors=[42,None]

    def run_task(self,max_pages=3,tenant="t",entitlements=None,revoke=False):
        def get(req):
            i=len(self.calls)
            self.calls.append(req)
            if revoke:
                self.s.save_session(Session("s","t",frozenset(),True))
            meta={"next_cursor":self.cursors[i]}
            body={"data":[{"id":i+1,"first_name":"Test","last_name":str(i+1)}],"meta":meta}
            return Response(req.request_id,req.url,200,json.dumps(body).encode())
        d=OperationDispatcher(self.s,self.creds,self.pacer,
            [self.e] if entitlements is None else entitlements,clock=lambda:NOW,get=get)
        return d.references(tenant,"s","p",self.task,max_pages=max_pages)

    def used(self):
        return self.s.used("balldontlie","acct","2026-12")

    def test_complete_two_pages(self):
        r=self.run_task()
        self.assertTrue(r.cursor_chain_complete)
        self.assertEqual((r.rows,len(r.fetch_ids),self.used()),(2,2,2))
        self.assertEqual(parse_qs(urlsplit(self.calls[1].url).query)["cursor"],["42"])
        self.assertEqual(self.calls[0].credential,"fixture")
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM players").fetchone()[0],2)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM dispatch_log").fetchone()[0],2)

    def test_limit(self):
        r=self.run_task(max_pages=1)
        self.assertEqual((r.cursor_chain_complete,r.next_cursor,r.stop_reason,self.used()),
                         (False,42,"page_limit",1))

    def test_budget_stops_next_page(self):
        self.s.configure_quota("balldontlie","acct",True,True,1)
        r=self.run_task()
        self.assertEqual((r.cursor_chain_complete,r.rows,r.stop_reason,self.used()),
                         (False,1,"preflight_denied",1))

    def test_revoked_session(self):
        r=self.run_task(revoke=True)
        self.assertEqual((r.cursor_chain_complete,r.rows,r.stop_reason,self.used()),
                         (False,1,"access_denied",1))

    def test_entitlement_denials(self):
        for e in ([],[replace(self.e,verified=False)],[replace(self.e,expires_at=NOW)]):
            self.assertEqual(self.run_task(entitlements=e).stop_reason,"access_denied")
        self.assertEqual(self.run_task(tenant="other").stop_reason,"access_denied")
        self.assertEqual((self.calls,self.used()),([],0))

    def test_cursor_cycle(self):
        self.cursors=[42,43,42]
        r=self.run_task()
        self.assertFalse(r.cursor_chain_complete)
        self.assertEqual((r.stop_reason,r.next_cursor,self.used()),("cursor_loop",42,3))

    def test_bad_limits(self):
        for n in (0,21,True):
            with self.assertRaises(ValueError):
                self.run_task(max_pages=n)
        self.assertEqual(self.used(),0)
