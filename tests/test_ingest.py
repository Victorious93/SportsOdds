import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sportsodds.history import Sport
from sportsodds.ingest import Outcome, ingest
from sportsodds.providers import Decision, Kind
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
        s.configure_provider("balldontlie", True, True, 3)
        s.add_team("T1", Sport.NBA, "One")
        s.add_team("T2", Sport.NBA, "Two")
        s.add_player("P1", Sport.NBA, "Player One")
        s.add_game("g0", Sport.NBA, "2026-27", NOW - timedelta(days=1), "T1", "T2")
        self.calls = []

    def fake_get(self, body=b"[]", status=200, exc=None):
        def get(req):
            self.calls.append(req)
            if exc:
                raise exc
            return Response(req.request_id, req.url, status, body)
        return get

    def run_ingest(self, get, units=1, verified=True, kind=Kind.SPORTS, req=None, provider="balldontlie"):
        return ingest(self.s, provider, kind, "2026-12", units, req or Request(URL, HOSTS), parse,
                      operation_terms_verified=verified, get=get, clock=lambda: NOW)

    def log(self):
        return self.s.db.execute("SELECT outcome, detail, units, fetch_id FROM dispatch_log").fetchall()

    def test_recorded_with_provenance(self):
        body = json.dumps([{"player": "P1", "game": "g0", "metric": "pts", "value": "21"}]).encode()
        r = self.run_ingest(self.fake_get(body))
        self.assertEqual((r.outcome, r.decision), (Outcome.RECORDED, Decision.PREFLIGHT_OK))
        (o, fid), = self.s.observations("P1", "pts", "2026-27", NOW + timedelta(seconds=1))
        self.assertEqual((o.value, fid), (Decimal("21"), r.fetch_id))
        ref = self.s.db.execute("SELECT source_ref FROM fetches").fetchone()[0]
        self.assertEqual(ref, f"{URL}#{r.request_id}")
        self.assertEqual(self.log(), [("recorded", "1 rows", 1, r.fetch_id)])
        self.assertEqual(self.s.used("balldontlie", "2026-12"), 1)

    def test_preflight_denials_dispatch_nothing(self):
        cases = [dict(verified=False), dict(units=0), dict(kind=Kind.AI), dict(provider="fake"), dict(units=4)]
        for kw in cases:
            r = self.run_ingest(self.fake_get(), **kw)
            self.assertEqual(r.outcome, Outcome.PREFLIGHT_DENIED, kw)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.log(), [])
        self.assertEqual(self.s.used("balldontlie", "2026-12"), 0)

    def test_invalid_request_refused_before_reservation(self):
        r = self.run_ingest(self.fake_get(), req=Request("https://evil.test/x", HOSTS))
        self.assertEqual(r.outcome, Outcome.TRANSPORT_ERROR)
        self.assertEqual((self.calls, self.s.used("balldontlie", "2026-12")), ([], 0))

    def test_failures_consume_quota_and_log(self):
        r1 = self.run_ingest(self.fake_get(exc=TransportError("transport failure: TimeoutError")))
        r2 = self.run_ingest(self.fake_get(status=429))
        r3 = self.run_ingest(self.fake_get(b"not json"))
        self.assertEqual([r.outcome for r in (r1, r2, r3)],
                         [Outcome.TRANSPORT_ERROR, Outcome.HTTP_STATUS, Outcome.PARSE_ERROR])
        self.assertEqual(self.s.used("balldontlie", "2026-12"), 3)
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
        self.s.reserve = lambda *a: original("balldontlie", "2026-12", 3) and False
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
