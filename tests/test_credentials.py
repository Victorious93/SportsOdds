import unittest
from dataclasses import replace
from sportsodds.credentials import Binding, CredentialError, EnvironmentCredentials
from sportsodds.session_policy import AccessTier, ConnectionType, Profile
from sportsodds.transport import Request

class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.p = Profile("p","t","balldontlie",ConnectionType.API,AccessTier.FREE,"ref","scope")
        self.b = Binding("t","p","balldontlie","ref","stats","api.example.test",
                         "/v1/stats","Authorization","SPORTSODDS_SECRET_TEST",True)
        self.env = {"SPORTSODDS_SECRET_TEST":"synthetic-secret"}
        self.v = EnvironmentCredentials([self.b],self.env)
        self.r = Request("https://api.example.test/v1/stats",frozenset({"evil.test"}))

    def test_bound_secret(self):
        r = self.v.prepare(self.p,"stats",self.r)
        self.assertEqual(r.allowed_hosts,frozenset({"api.example.test"}))
        self.assertEqual(r.credential,"Bearer synthetic-secret")
        self.assertNotIn("synthetic-secret",repr(r))
        self.assertIsNone(self.r.credential)

    def test_wrong_profile_or_operation(self):
        for p in (replace(self.p,tenant_id="other"),replace(self.p,profile_id="other"),
                  replace(self.p,provider_id="other"),replace(self.p,credential_ref="other")):
            with self.assertRaises(CredentialError):
                self.v.prepare(p,"stats",self.r)
        with self.assertRaises(CredentialError):
            self.v.prepare(self.p,"other",self.r)

    def test_wrong_origin_or_path(self):
        for url in ("http://api.example.test/v1/stats","https://evil.test/v1/stats",
                    "https://api.example.test:444/v1/stats","https://api.example.test/v1/other",
                    "https://api.example.test/v1/stats#fragment","https://user@api.example.test/v1/stats"):
            with self.assertRaises(CredentialError):
                self.v.prepare(self.p,"stats",replace(self.r,url=url))

    def test_no_caller_override(self):
        with self.assertRaises(CredentialError):
            self.v.prepare(self.p,"stats",replace(self.r,credential="override"))

    def test_missing_and_invalid(self):
        for value in ("","bad\r\nheader","not ascii ☃"):
            self.env["SPORTSODDS_SECRET_TEST"]=value
            with self.assertRaises(CredentialError):
                self.v.prepare(self.p,"stats",self.r)
        self.env.clear()
        with self.assertRaises(CredentialError):
            self.v.prepare(self.p,"stats",self.r)

    def test_invalid_binding(self):
        for b in (replace(self.b,environment_name="PATH"),replace(self.b,header="Host"),
                  replace(self.b,path="/../x")):
            with self.assertRaises(CredentialError):
                EnvironmentCredentials([b],self.env)
        with self.assertRaises(CredentialError):
            EnvironmentCredentials([self.b,self.b],self.env)

    def test_id_segment_binding(self):
        b = replace(self.b, path="/v4/sports/americanfootball_nfl/events/{id}/odds",
                    header="x-api-key", bearer=False)
        v = EnvironmentCredentials([b], self.env)
        base = "https://api.example.test/v4/sports/americanfootball_nfl/events/"
        r = v.prepare(self.p, "stats", replace(self.r, url=base + "a512a48a58c4/odds?regions=us"))
        self.assertEqual((r.credential_header, r.credential), ("x-api-key", "synthetic-secret"))
        for tail in ("/odds", "A512/odds", "a5/b6/odds", "a512/odds/x", "a512/oddsx",
                     "../odds", "a512%2Fx/odds", "x" * 65 + "/odds"):
            with self.subTest(tail), self.assertRaises(CredentialError):
                v.prepare(self.p, "stats", replace(self.r, url=base + tail))
        for path in ("/v4/{id}x", "/v4/{ID}", "/v4/{id/x"):
            with self.assertRaises(CredentialError):
                EnvironmentCredentials([replace(b, path=path)], self.env)
