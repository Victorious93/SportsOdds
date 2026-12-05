import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sportsodds.history import Sport
from sportsodds.pacing import RequestPacer
from sportsodds.credentials import Binding, EnvironmentCredentials
from sportsodds.ingest import Outcome, ingest
from sportsodds.providers import Decision, Kind
from sportsodds.session_policy import AccessTier, ConnectionType, Profile, Result as Access, Session
from sportsodds.store import Store
from sportsodds.transport import Request, Response, TransportError

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
HOSTS = frozenset({"api.example.test"})
URL = "https://api.example.test/v1/stats"


def parse(body):
    # Test-only parser; real provider parsers await documentation review.
    return [(r["player"], r["game"], r["metric"], None if r["value"] is None else Decimal(r["value"]))
            for r in json.loads(body)]


class IngestTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.configure_quota("balldontlie", "acct", True, True, 3)
        s.save_profile(self.profile())
        s.save_session(Session("s1", "t1", frozenset({"prof"}), True))
        s.add_team("T1", Sport.NBA, "One")
        s.add_team("T2", Sport.NBA, "Two")
        s.add_player("P1", Sport.NBA, "Player One")
        s.add_game("g0", Sport.NBA, "2026-27", NOW - timedelta(days=1), "T1", "T2")
        self.calls = []
        self.pacer = RequestPacer(clock=lambda: NOW)
        self.addCleanup(self.pacer.close)
        self.pacer.configure("balldontlie", "acct", 60)
        self.credentials = EnvironmentCredentials([
            Binding("t1", "prof", "balldontlie", "vault://t1/bdl", "player_stats",
                    "api.example.test", "/v1/stats", "Authorization", "SPORTSODDS_SECRET_TEST"),
            Binding("t2", "prof2", "balldontlie", "vault://t2/bdl", "player_stats",
                    "api.example.test", "/v1/stats", "Authorization", "SPORTSODDS_SECRET_TEST2"),
        ], {"SPORTSODDS_SECRET_TEST": "fixture-secret", "SPORTSODDS_SECRET_TEST2": "fixture-secret-2"})

    def profile(self, **kw):
        args = dict(provider_id="balldontlie", connection_type=ConnectionType.API,
                    tier=AccessTier.FREE, credential_ref="vault://t1/bdl", quota_subject="acct",
                    enabled=True, terms_verified=True, operations=frozenset({"player_stats"})) | kw
        return Profile("prof", "t1", **args)

    def fake_get(self, body=b"[]", status=200, exc=None):
        def get(req):
            self.calls.append(req)
            if exc:
                raise exc
            return Response(req.request_id, req.url, status, body)
        return get

    def run_ingest(self, get, units=1, kind=Kind.SPORTS, req=None, session="s1", prof="prof",
                   op="player_stats"):
        return ingest(self.s, session, prof, op, kind, "2026-12", units, req or Request(URL, HOSTS),
                      parse, credentials=self.credentials, pacer=self.pacer, get=get, clock=lambda: NOW)

    def used(self):
        return self.s.used("balldontlie", "acct", "2026-12")

    def log(self):
        return self.s.db.execute("SELECT outcome, detail, units, fetch_id FROM dispatch_log").fetchall()

    def assert_nothing_dispatched(self):
        self.assertEqual((self.calls, self.log(), self.used()), ([], [], 0))

    def test_recorded_with_provenance(self):
        body = json.dumps([{"player": "P1", "game": "g0", "metric": "pts", "value": "21"}]).encode()
        r = self.run_ingest(self.fake_get(body))
        self.assertEqual((r.outcome, r.access, r.decision),
                         (Outcome.RECORDED, Access.PREFLIGHT_OK, Decision.PREFLIGHT_OK))
        (o, fid), = self.s.observations("P1", "pts", "2026-27", NOW + timedelta(seconds=1))
        self.assertEqual((o.value, fid), (Decimal("21"), r.fetch_id))
        ref = self.s.db.execute("SELECT source_ref FROM fetches").fetchone()[0]
        self.assertEqual(ref, f"{URL}#{r.request_id}")
        self.assertEqual(self.log(), [("recorded", "1 rows", 1, r.fetch_id)])
        self.assertEqual(self.used(), 1)
        row = self.s.db.execute("SELECT session_id, profile_id, provider_id, quota_subject "
                                "FROM dispatch_log").fetchone()
        self.assertEqual(row, ("s1", "prof", "balldontlie", "acct"))

    def test_preflight_denials_dispatch_nothing(self):
        for kw in (dict(units=0), dict(kind=Kind.AI), dict(units=4)):
            r = self.run_ingest(self.fake_get(), **kw)
            self.assertEqual(r.outcome, Outcome.PREFLIGHT_DENIED, kw)
        self.s.configure_quota("balldontlie", "acct", True, False, 3)
        r = self.run_ingest(self.fake_get())
        self.assertEqual(r.decision, Decision.BUDGET_DENIED)
        self.assert_nothing_dispatched()

    def test_access_gate_dispatches_nothing(self):
        cases = [(dict(session="missing"), Access.DENIED), (dict(prof="missing"), Access.DENIED),
                 (dict(op="other_op"), Access.OPERATION_DENIED)]
        for kw, expected in cases:
            r = self.run_ingest(self.fake_get(), **kw)
            self.assertEqual((r.outcome, r.access), (Outcome.ACCESS_DENIED, expected), kw)
        for kw, expected in ((dict(terms_verified=False), Access.TERMS_UNVERIFIED),
                             (dict(tier=AccessTier.PAID), Access.SPENDING_DISABLED),
                             (dict(enabled=False), Access.DENIED),
                             (dict(provider_id="fake"), Access.DENIED),
                             (dict(connection_type=ConnectionType.MCP), Access.DENIED)):
            self.s.save_profile(self.profile(**kw))
            r = self.run_ingest(self.fake_get())
            self.assertEqual((r.outcome, r.access), (Outcome.ACCESS_DENIED, expected), kw)
        self.assert_nothing_dispatched()

    def test_revocation_blocks_next_dispatch(self):
        self.assertEqual(self.run_ingest(self.fake_get()).outcome, Outcome.RECORDED)
        self.s.save_session(Session("s1", "t1", frozenset(), True))  # grant removed
        self.assertEqual(self.run_ingest(self.fake_get()).outcome, Outcome.ACCESS_DENIED)
        self.s.save_session(Session("s1", "t1", frozenset({"prof"}), False))  # session disabled
        self.assertEqual(self.run_ingest(self.fake_get()).outcome, Outcome.ACCESS_DENIED)
        self.assertEqual(len(self.calls), 1)

    def test_shared_billing_scope_across_sessions(self):
        # Two tenants' profiles on the same account share one quota; no failover.
        self.s.save_profile(Profile("prof2", "t2", "balldontlie", ConnectionType.API, AccessTier.FREE,
                                    "vault://t2/bdl", "acct", True, True, frozenset({"player_stats"})))
        self.s.save_session(Session("s2", "t2", frozenset({"prof2"}), True))
        self.assertEqual(self.run_ingest(self.fake_get(), units=2).outcome, Outcome.RECORDED)
        r = self.run_ingest(self.fake_get(), units=2, session="s2", prof="prof2")
        self.assertEqual((r.outcome, r.decision), (Outcome.PREFLIGHT_DENIED, Decision.BUDGET_DENIED))
        r = self.run_ingest(self.fake_get(), session="s2", prof="prof")  # not granted to s2
        self.assertEqual(r.outcome, Outcome.ACCESS_DENIED)
        self.assertEqual(self.used(), 2)

    def test_invalid_request_refused_before_reservation(self):
        r = self.run_ingest(self.fake_get(), req=Request("https://evil.test/x", HOSTS))
        self.assertEqual(r.outcome, Outcome.CREDENTIAL_ERROR)
        self.assertEqual((self.calls, self.used()), ([], 0))

    def test_credentials_resolved_and_not_logged(self):
        r = self.run_ingest(self.fake_get())
        self.assertEqual(r.outcome, Outcome.RECORDED)
        self.assertEqual(self.calls[0].credential, "fixture-secret")
        self.assertNotIn("fixture-secret", repr(self.log()))
        self.assertNotIn("fixture-secret", repr(r))

    def test_missing_binding_and_caller_secret_blocked(self):
        r = self.run_ingest(self.fake_get(), req=Request(URL, HOSTS, "Authorization", "override"))
        self.assertEqual(r.outcome, Outcome.CREDENTIAL_ERROR)
        self.credentials = EnvironmentCredentials([], {})
        r = self.run_ingest(self.fake_get())
        self.assertEqual(r.outcome, Outcome.CREDENTIAL_ERROR)
        self.assert_nothing_dispatched()

    def test_pacing_denial_does_not_consume_credits(self):
        self.pacer.configure("balldontlie", "acct", 1)
        self.assertEqual(self.run_ingest(self.fake_get()).outcome, Outcome.RECORDED)
        self.assertEqual(self.run_ingest(self.fake_get()).outcome, Outcome.PACING_DENIED)
        self.assertEqual(self.used(), 1)
        self.assertEqual(len(self.calls), 1)

    def test_failures_consume_quota_and_log(self):
        r1 = self.run_ingest(self.fake_get(exc=TransportError("transport failure: TimeoutError")))
        r2 = self.run_ingest(self.fake_get(status=429))
        r3 = self.run_ingest(self.fake_get(b"not json"))
        self.assertEqual([r.outcome for r in (r1, r2, r3)],
                         [Outcome.TRANSPORT_ERROR, Outcome.HTTP_STATUS, Outcome.PARSE_ERROR])
        self.assertEqual(self.used(), 3)
        self.assertEqual([row[0] for row in self.log()], ["transport_error", "http_status", "parse_error"])
        # Quota exhausted: preflight now refuses without dispatch.
        r4 = self.run_ingest(self.fake_get())
        self.assertEqual((r4.outcome, r4.decision), (Outcome.PREFLIGHT_DENIED, Decision.BUDGET_DENIED))
        self.assertEqual(len(self.calls), 3)

    def test_bad_rows_persist_nothing(self):
        body = json.dumps([{"player": "P1", "game": "g0", "metric": "pts", "value": "1"},
                           {"player": "P1", "game": "missing", "metric": "pts", "value": "1"}]).encode()
        r = self.run_ingest(self.fake_get(body))
        self.assertEqual((r.outcome, r.detail), (Outcome.PARSE_ERROR, "ValueError"))
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)

    def test_reservation_race_is_logged(self):
        # Preflight snapshot passes, but another worker takes the quota first.
        original = self.s.reserve
        self.s.reserve = lambda *a: original("balldontlie", "acct", "2026-12", 3) and False
        r = self.run_ingest(self.fake_get())
        self.assertEqual(r.outcome, Outcome.RESERVATION_DENIED)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.log()[0][0], "reservation_denied")

    def test_dispatch_log_append_only(self):
        self.run_ingest(self.fake_get())
        for sql in ("UPDATE dispatch_log SET outcome = 'x'", "DELETE FROM dispatch_log"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.db.execute(sql)


if __name__ == "__main__":
    unittest.main()
