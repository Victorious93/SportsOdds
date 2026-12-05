import json
import unittest
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from sportsodds.credentials import Binding,EnvironmentCredentials
from sportsodds.history import Sport
from sportsodds.ingest import Outcome
from sportsodds.operations import Entitlement,StatsTask,OperationDispatcher,operation_id
from sportsodds.pacing import RequestPacer
from sportsodds.session_policy import AccessTier,ConnectionType,Profile,Session
from sportsodds.store import Store
from sportsodds.transport import Response

NOW = datetime(2026,12,5,tzinfo=timezone.utc)
class OperationTests(unittest.TestCase):
    def setUp(self):
        self.s=Store()
        self.addCleanup(self.s.close)
        self.pacer=RequestPacer(clock=lambda:NOW)
        self.addCleanup(self.pacer.close)
        self.op=operation_id(Sport.NBA)
        self.profile=Profile("p","t","balldontlie",ConnectionType.API,AccessTier.FREE,
            "ref","account",True,True,frozenset({self.op}))
        self.s.save_profile(self.profile)
        self.s.save_session(Session("s","t",frozenset({"p"}),True))
        self.s.configure_quota("balldontlie","account",True,True,10)
        self.pacer.configure("balldontlie","account",5)
        self.creds=EnvironmentCredentials([Binding("t","p","balldontlie","ref",self.op,
            "api.balldontlie.io","/v1/stats","Authorization","SPORTSODDS_SECRET_TEST")],
            {"SPORTSODDS_SECRET_TEST":"fixture"})
        self.e=Entitlement("t","p","account",self.op,"2026-12",2,NOW+timedelta(days=1),True,True)
        self.task=StatsTask(Sport.NBA,7,(10,),2026,"pts")
        self.s.add_team("a",Sport.NBA,"A")
        self.s.add_team("b",Sport.NBA,"B")
        self.s.add_player("bdl:nba:7",Sport.NBA,"Player")
        self.s.add_game("bdl:nba:10",Sport.NBA,"2026",NOW-timedelta(days=1),"a","b")
        self.calls=[]
        self.body={"data":[{"player":{"id":7},"game":{"id":10,"season":2026,"status_state":"final"},"pts":12}],"meta":{}}

    def run_task(self,entitlements=None,tenant="t",task=None):
        def get(req):
            self.calls.append(req)
            return Response(req.request_id,req.url,200,json.dumps(self.body).encode())
        d=OperationDispatcher(self.s,self.creds,self.pacer,
            [self.e] if entitlements is None else entitlements,clock=lambda:NOW,get=get)
        return d.stats(tenant,"s","p",task or self.task)

    def used(self):
        return self.s.used("balldontlie","account","2026-12")

    def test_server_owned_request_and_cost(self):
        r=self.run_task()
        self.assertEqual(r.outcome,Outcome.RECORDED)
        self.assertEqual(self.used(),2)
        self.assertEqual(self.calls[0].credential,"fixture")
        self.assertTrue(self.calls[0].url.startswith("https://api.balldontlie.io/v1/stats?"))

    def test_denials(self):
        for ents in ([],[replace(self.e,verified=False)],
            [replace(self.e,no_incremental_charge=False)],[replace(self.e,expires_at=NOW)],
            [replace(self.e,quota_subject="different")],[replace(self.e,tenant_id="other")]):
            self.assertEqual(self.run_task(ents).outcome,Outcome.ACCESS_DENIED)
        self.assertEqual(self.run_task(tenant="other").outcome,Outcome.ACCESS_DENIED)
        self.s.save_profile(replace(self.profile,tier=AccessTier.PAID))
        self.assertEqual(self.run_task().outcome,Outcome.ACCESS_DENIED)
        self.assertEqual((self.calls,self.used()),([],0))

    def test_revoked_session(self):
        self.s.save_session(Session("s","t",frozenset(),True))
        self.assertEqual(self.run_task().outcome,Outcome.ACCESS_DENIED)
        self.assertEqual(self.used(),0)

    def test_invalid_metric(self):
        with self.assertRaises(ValueError):
            self.run_task(task=replace(self.task,metric="unknown"))
        self.assertEqual(self.used(),0)

    def test_partial_page(self):
        self.body["meta"]["next_cursor"]=5
        self.assertEqual(self.run_task().outcome,Outcome.PARSE_ERROR)
        self.assertEqual(self.used(),2)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0],0)

    def test_missing_game(self):
        self.body["data"]=[]
        self.assertEqual(self.run_task().outcome,Outcome.PARSE_ERROR)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0],0)
