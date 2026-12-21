import io
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from sportsodds import nflverse_rosters as nr
from sportsodds import nflverse_schedule as ns
from sportsodds import odds_api_nfl as oa
from sportsodds import odds_live as ol
from sportsodds.artifacts import ArtifactAdmission
from sportsodds.pacing import RequestPacer
from sportsodds.session_policy import Session
from sportsodds.store import Store
from sportsodds.transport import Response

import test_odds_api_nfl as fx
from test_odds_api_nfl import NOW, ROSTER, SCHEDULE, GAME, event, events, market, ou

KEY = "fixture-key-not-real"
ENV = {ol.ENV_NAME: KEY}


class OddsLiveTests(unittest.TestCase):
    approve = fx.ImportTests.approve   # fixture helper only

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = os.path.join(tmp.name, "research.sqlite")
        self.pacing = os.path.join(tmp.name, "pacing.sqlite")
        self.s = Store(self.db)
        self.s.save_session(Session("s", "t", frozenset(), True))
        self.a = ArtifactAdmission(self.s, clock=lambda: NOW)
        self.approve("sched", ns.SOURCE_ID, ns.PURPOSE, SCHEDULE, "CC-BY-4.0")
        ns.store_schedule(self.s, ns.import_schedule(self.a, "t", "s", "sched", SCHEDULE, as_of=NOW))
        self.approve("ros", nr.SOURCE_ID, nr.PURPOSE, ROSTER, "CC-BY-4.0", NOW - timedelta(hours=2))
        nr.import_rosters(self.a, self.s, "t", "s", "ros", ROSTER, as_of=NOW)
        self.s.close()
        self.calls, self.reply = [], b""

    def get(self, req):
        self.calls.append(req)
        return Response(req.request_id, req.url, 200, self.reply)

    def run_cli(self, *argv, env=ENV):
        out = io.StringIO()
        code = ol.main(list(argv), environment=env, get=self.get, clock=lambda: NOW, out=out)
        text = out.getvalue()
        self.assertNotIn(KEY, text)
        return code, text

    def used(self):
        s = Store(self.db)
        try:
            return s.used(oa.PROVIDER_ID, ol.QUOTA_SUBJECT, "2026-12")
        finally:
            s.close()

    def test_check_needs_no_network(self):
        code, text = self.run_cli("check", "--db", self.db)
        self.assertEqual((code, self.calls), (0, []))
        self.assertIn(f"{ol.ENV_NAME}: set", text)
        self.assertIn("fits: True", text)
        self.assertIn("0 used, 500 left of 500", text)
        code, text = self.run_cli("check", env={})
        self.assertEqual((code, self.calls), (2, []))
        self.assertIn("not set", text)

    def test_events_then_props_with_provisioned_pilot(self):
        self.reply = events(("e1", "2026-12-13T21:30:00Z", "Kansas City Chiefs",
                             "Philadelphia Eagles"))
        code, text = self.run_cli("events", "--db", self.db, "--pacing-db", self.pacing)
        self.assertEqual(code, 0)
        self.assertIn("events: recorded", text)
        self.assertIn(f"  e1  {GAME}", text)
        req = self.calls[-1]
        self.assertEqual((req.credential_header, req.credential), ("x-api-key", KEY))
        self.assertTrue(req.url.startswith(f"https://{oa.HOST}{oa.EVENTS_PATH}?"))
        self.assertEqual(self.used(), 1)

        self.reply = event([("dk", [market("player_pass_yds", ou("Test Passer", 245.5))]),
                            ("fd", [market("player_pass_yds", ou("Test Passer", 245.5))])])
        code, text = self.run_cli("props", "--db", self.db, "--pacing-db", self.pacing,
                                  "--event", "e1", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("e1: recorded", text)
        self.assertIn("lines 1", text)
        self.assertEqual(self.used(), 1 + len(ol.PILOT_MARKETS))
        self.assertIn(f"markets={','.join(ol.PILOT_MARKETS)}", self.calls[-1].url)
        s = Store(self.db)
        try:
            line = s.latest_line("nflverse:nfl:player:00-0000001", GAME, "passing_yards", NOW)
        finally:
            s.close()
        self.assertEqual(str(line[0]), "245.5")

    def test_reprovisioning_keeps_spent_quota(self):
        self.reply = events()
        for _ in range(2):
            self.assertEqual(self.run_cli("events", "--db", self.db,
                                          "--pacing-db", self.pacing)[0], 0)
        self.assertEqual(self.used(), 2)

    def test_refusals_send_nothing(self):
        code, text = self.run_cli("events", "--db", self.db, "--pacing-db", self.pacing, env={})
        self.assertEqual((code, self.calls), (2, []))
        code, text = self.run_cli("props", "--db", self.db, "--pacing-db", self.pacing,
                                  "--event", "e1")
        self.assertEqual((code, self.calls), (2, []))
        self.assertIn("re-run with --yes", text)
        code, _ = self.run_cli("props", "--db", self.db, "--pacing-db", self.pacing,
                               "--event", "e1", "--yes", "--monthly-limit", "5")
        self.assertEqual((code, self.calls, self.used()), (1, [], 0))   # 6 > 5: refused
        with self.assertRaises(ValueError):
            s, p = Store(), RequestPacer()
            try:
                ol.provision(s, p, monthly_limit=501)
            finally:
                s.close(), p.close()

    def test_provider_error_is_reported_not_raised(self):
        def refuse(req):
            self.calls.append(req)
            return Response(req.request_id, req.url, 401, b"")
        out = io.StringIO()
        code = ol.main(["events", "--db", self.db, "--pacing-db", self.pacing],
                       environment=ENV, get=refuse, clock=lambda: NOW, out=out)
        self.assertEqual(code, 1)
        self.assertIn("http_status HTTP 401", out.getvalue())
        self.assertNotIn(KEY, out.getvalue())


KICKOFF = datetime(2026, 12, 13, 21, 25, tzinfo=timezone.utc)   # 2026_14_PHI_KC, 16:25 ET


class WindowTests(unittest.TestCase):
    """Timer ticks against the stored kickoff of the fixture game."""
    setUp, approve, used = OddsLiveTests.setUp, OddsLiveTests.approve, OddsLiveTests.used

    def tick(self, at, *extra, env=ENV):
        out = io.StringIO()
        code = ol.main(["window", "--db", self.db, "--pacing-db", self.pacing, "--yes", *extra],
                       environment=env, get=self.reply_for, clock=lambda: at, out=out)
        self.assertNotIn(KEY, out.getvalue())
        return code, out.getvalue()

    def reply_for(self, req):
        self.calls.append(req)
        if "/odds?" in req.url:
            body = event([("dk", [market("player_pass_yds", ou("Test Passer", 245.5),
                                         updated="2026-12-13T20:50:00Z")]),
                          ("fd", [market("player_pass_yds", ou("Test Passer", 245.5),
                                         updated="2026-12-13T20:50:00Z")])])
        else:
            body = events(("e1", "2026-12-13T21:30:00Z", "Kansas City Chiefs",
                           "Philadelphia Eagles"))
        return Response(req.request_id, req.url, 200, body)

    def test_no_kickoff_soon_calls_nothing(self):
        code, text = self.tick(KICKOFF - timedelta(hours=2))
        self.assertEqual((code, self.calls, self.used()), (0, [], 0))
        self.assertIn("nothing called", text)

    def test_fetches_once_per_game_in_window(self):
        code, text = self.tick(KICKOFF - timedelta(minutes=25))
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.calls), 2)                     # events, then props
        self.assertIn(f"{GAME}: recorded", text)
        self.assertEqual(self.used(), 1 + len(ol.PILOT_MARKETS))
        code, text = self.tick(KICKOFF - timedelta(minutes=15))  # next timer tick
        self.assertEqual((code, len(self.calls)), (0, 2))
        self.assertIn("already have lines", text)
        self.assertEqual(self.used(), 1 + len(ol.PILOT_MARKETS))

    def test_window_needs_yes_and_valid_minutes(self):
        out = io.StringIO()
        code = ol.main(["window", "--db", self.db, "--pacing-db", self.pacing],
                       environment=ENV, get=self.reply_for,
                       clock=lambda: KICKOFF - timedelta(minutes=20), out=out)
        self.assertEqual((code, self.calls), (2, []))
        code, _ = self.tick(KICKOFF - timedelta(minutes=20), "--minutes", "0")
        self.assertEqual((code, self.calls), (2, []))
        code, _ = self.tick(KICKOFF - timedelta(minutes=20), env={})
        self.assertEqual((code, self.calls), (2, []))


if __name__ == "__main__":
    unittest.main()
