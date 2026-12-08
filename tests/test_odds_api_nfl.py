import hashlib
from dataclasses import replace
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sportsodds import nflverse_rosters as nr
from sportsodds import nflverse_schedule as ns
from sportsodds import odds_api_nfl as oa
from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.odds_api_nfl import OddsRejected, consensus, import_event_odds, parse_event_odds
from sportsodds.session_policy import Session
from sportsodds.store import SCHEMA, Store
from sportsodds.precision import Direction
from sportsodds.report import candidate_report
from sportsodds.credentials import Binding, EnvironmentCredentials
from sportsodds.ingest import Outcome
from sportsodds.pacing import RequestPacer
from sportsodds.session_policy import AccessTier, ConnectionType, Profile
from sportsodds.transport import Response

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
ACQ = NOW - timedelta(hours=1)
SCHEDULE = ("game_id,season,game_type,week,gameday,weekday,gametime,away_team,away_score,"
            "home_team,home_score,location\n"
            "2026_13_DAL_PHI,2026,REG,13,2026-12-03,Thursday,20:15,DAL,20,PHI,24,Home\n"
            "2026_14_PHI_KC,2026,REG,14,2026-12-13,Sunday,16:25,PHI,,KC,,Home\n").encode()
ROSTER = ("season,team,position,status,full_name,gsis_id,week,game_type\n"
          "2026,PHI,QB,ACT,Test Passer,00-0000001,14,REG\n"
          "2026,KC,WR,ACT,José Catcher,00-0000002,14,REG\n"
          "2026,KC,RB,ACT,Same Name,00-0000003,14,REG\n"
          "2026,PHI,RB,ACT,Same Name,00-0000004,14,REG\n").encode()
GAME = "nflverse:nfl:game:2026_14_PHI_KC"


def ou(player, point, over=-110, under=-110):
    return [{"name": "Over", "description": player, "price": over, "point": point},
            {"name": "Under", "description": player, "price": under, "point": point}]


def market(key, outcomes, updated="2026-12-06T10:30:00Z"):
    return {"key": key, "last_update": updated, "outcomes": outcomes}


def event(books, home="Kansas City Chiefs", away="Philadelphia Eagles",
          commence="2026-12-13T21:30:00Z"):
    return json.dumps({"id": "e1", "sport_key": "americanfootball_nfl", "sport_title": "NFL",
                       "commence_time": commence, "home_team": home, "away_team": away,
                       "bookmakers": [{"key": k, "title": k, "markets": m} for k, m in books]}
                      ).encode()


class ParseTests(unittest.TestCase):
    def test_pairs_and_quarantine(self):
        p = parse_event_odds(event([
            ("dk", [market("player_pass_yds", ou("Test Passer", 245.5)),
                    market("player_pass_tds", ou("Test Passer", 1.5)[:1]),          # Over only
                    market("player_anytime_td", [])]),
            ("fd", [market("player_pass_yds", ou("Test Passer", 249.5))])]))
        self.assertEqual((p.home_team, p.away_team), ("KC", "PHI"))
        self.assertEqual(p.offers, {("player_pass_yds", "Test Passer"):
                                    {"dk": Decimal("245.5"), "fd": Decimal("249.5")}})
        self.assertEqual(p.skipped_markets, (("player_anytime_td", 1),))
        self.assertEqual(len(p.quarantined), 1)
        mixed = [ou("A", 1.5)[0], ou("A", 2.5)[1]]
        self.assertEqual(len(parse_event_odds(event([("dk", [market("player_pass_tds", mixed)])]))
                             .quarantined), 1)

    def test_rejects_whole_response(self):
        bad = {
            "team": event([], home="KC Chiefs"),
            "same teams": event([], away="Kansas City Chiefs"),
            "sport": event([]).replace(b"americanfootball_nfl", b"basketball_nba"),
            "time": event([], commence="2026-12-13 21:30"),
            "side": event([("dk", [market("player_pass_yds", [
                {"name": "Yes", "description": "A", "price": 1, "point": 1}])])]),
            "point": event([("dk", [market("player_pass_yds", ou("A", "1.5"))])]),
            "dup book": event([("dk", []), ("dk", [])]),
            "dup market": event([("dk", [market("player_pass_yds", []),
                                         market("player_pass_yds", [])])]),
        }
        for label, b in bad.items():
            with self.subTest(label), self.assertRaises(OddsRejected):
                parse_event_odds(b)
        for b in (b"", b"[]", b"\xff", "x"):
            with self.assertRaises(OddsRejected):
                parse_event_odds(b)

    def test_consensus(self):
        d = Decimal
        self.assertEqual(consensus({"a": d("1.5"), "b": d("1.5"), "c": d("2.5")}), d("1.5"))
        self.assertIsNone(consensus({"a": d("1.5"), "b": d("2.5")}))
        self.assertEqual(consensus({"a": d("0.5")}), d("0.5"))

    def test_team_table_matches_schedule_codes(self):
        self.assertEqual(len(oa.TEAMS), 32)
        self.assertEqual(len(set(oa.TEAMS.values())), 32)


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        self.addCleanup(self.s.close)
        self.s.save_session(Session("s", "t", frozenset(), True))
        self.a = ArtifactAdmission(self.s, clock=lambda: NOW)
        self.approve("sched", ns.SOURCE_ID, ns.PURPOSE, SCHEDULE, "CC-BY-4.0")
        ns.store_schedule(self.s, ns.import_schedule(self.a, "t", "s", "sched", SCHEDULE, as_of=NOW))
        self.approve("ros", nr.SOURCE_ID, nr.PURPOSE, ROSTER, "CC-BY-4.0", NOW - timedelta(hours=2))
        nr.import_rosters(self.a, self.s, "t", "s", "ros", ROSTER, as_of=NOW)

    def approve(self, gid, source, purpose, data, lic="odds-api-terms", acquired=ACQ):
        self.a.approve(ArtifactGrant(
            gid, "t", "s", source, "v4", f"{gid}.json", purpose, hashlib.sha256(data).hexdigest(),
            1 << 20, lic, "decision #97", "reviewer", acquired,
            datetime(2026, 9, 1, tzinfo=timezone.utc), acquired, NOW + timedelta(days=1), True))

    def run_import(self, data, gid="odds", acquired=ACQ):
        self.approve(gid, oa.SOURCE_ID, oa.PURPOSE, data, acquired=acquired)
        return import_event_odds(self.a, self.s, "t", "s", gid, data, as_of=NOW)

    def test_consensus_lines_visible_at_acquisition(self):
        r = self.run_import(event([
            ("dk", [market("player_pass_yds", ou("Test Passer", 245.5) + ou("Same Name", 3.5)),
                    market("player_receptions", ou("JOSÉ  catcher", 5.5) + ou("Nobody", 1.5))]),
            ("fd", [market("player_pass_yds", ou("Test Passer", 245.5)),
                    market("player_receptions", ou("José Catcher", 4.5))]),
            ("mgm", [market("player_pass_yds", ou("Test Passer", 249.5))])]))
        self.assertEqual(r.game_id, GAME)
        self.assertEqual(r.recorded, 1)
        self.assertEqual(r.no_consensus, ())
        # Two spellings of one player are refused; ambiguous and unknown names too.
        self.assertEqual(r.unmatched_players, ("JOSÉ  catcher", "José Catcher", "Nobody", "Same Name"))
        self.assertEqual(self.s.latest_line("nflverse:nfl:player:00-0000001", GAME, "passing_yards", NOW),
                         (Decimal("245.5"), ACQ - timedelta(minutes=30), r.fetch_id))
        self.assertIsNone(self.s.latest_line("nflverse:nfl:player:00-0000001", GAME, "passing_yards",
                                             ACQ - timedelta(seconds=1)))

    def test_latest_download_does_not_make_old_consensus_fresh(self):
        # Two votes at the winning line. A fresh vote and an unrelated fresh
        # receptions market cannot hide the old passing yards input.
        self.run_import(event([
            ("dk", [market("player_pass_yds", ou("Test Passer", 245.5),
                           "2026-12-06T10:00:00Z"),
                    market("player_receptions", ou("José Catcher", 4.5),
                           "2026-12-06T10:59:00Z")]),
            ("fd", [market("player_pass_yds", ou("Test Passer", 245.5),
                           "2026-12-06T10:59:00Z")]),
        ]))
        p = "nflverse:nfl:player:00-0000001"
        self.assertIsNone(self.s.latest_line(p, GAME, "passing_yards", ACQ - timedelta(seconds=1)))
        report = candidate_report(self.s, p, GAME, "passing_yards", Direction.OVER, ACQ)
        self.assertIn("stale or future line", report.reasons)
        self.assertEqual(self.s.latest_line(p, GAME, "passing_yards", ACQ)[1], ACQ - timedelta(hours=1))
        self.assertEqual(self.s.latest_line("nflverse:nfl:player:00-0000002", GAME, "receptions",
                                            ACQ)[1], ACQ - timedelta(minutes=1))

    def test_line_ages_from_provider_time_after_download(self):
        self.run_import(event([("dk", [market("player_pass_yds", ou("Test Passer", 245.5))])]))
        p = "nflverse:nfl:player:00-0000001"
        at_limit = candidate_report(self.s, p, GAME, "passing_yards", Direction.OVER, ACQ)
        after_limit = candidate_report(self.s, p, GAME, "passing_yards", Direction.OVER,
                                       ACQ + timedelta(seconds=1))
        self.assertNotIn("stale or future line", at_limit.reasons)
        self.assertIn("stale or future line", after_limit.reasons)

    def test_legacy_odds_snapshot_is_not_assumed_fresh(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/legacy.sqlite"
            prefix = "    observed_at TEXT,  -- provider time"
            with sqlite3.connect(path) as db:
                db.executescript("\n".join(line for line in SCHEMA.splitlines()
                                            if not line.startswith(prefix)))
                p = "nflverse:nfl:player:00-0000001"
                for table in ("teams", "players", "games"):
                    rows = self.s.db.execute(f"SELECT * FROM {table}").fetchall()
                    db.executemany(f"INSERT INTO {table} VALUES ({','.join('?' for _ in rows[0])})",
                                   rows)
                for ident, provider, metric in ((1, "the_odds_api", "passing_yards"),
                                               (2, "legacy_fixture", "receptions")):
                    db.execute("INSERT INTO fetches (fetch_id, provider_id, source_ref, retrieved_at) "
                               "VALUES (?, ?, 'legacy', ?)", (ident, provider, ACQ.isoformat()))
                    db.execute("INSERT INTO line_snapshots VALUES (?, ?, ?, '4.5', ?)",
                               (p, GAME, metric, ident))
            db.close()
            for _ in range(2):  # reopening the upgraded store is idempotent
                store = Store(path)
                try:
                    self.assertIsNone(store.latest_line(p, GAME, "passing_yards", NOW))
                    self.assertEqual(store.latest_line(p, GAME, "receptions", NOW),
                                     (Decimal("4.5"), ACQ, 2))
                finally:
                    store.close()

    def test_tie_not_recorded(self):
        r = self.run_import(event([("dk", [market("player_receptions", ou("José Catcher", 4.5))]),
                                   ("fd", [market("player_receptions", ou("José Catcher", 5.5))])]))
        self.assertEqual((r.recorded, r.fetch_id, r.no_consensus),
                         (0, None, (("José Catcher", "player_receptions"),)))

    def test_refusals_record_nothing(self):
        before = self.s.db.execute("SELECT count(*) FROM fetches").fetchone()
        ok = [("dk", [market("player_pass_yds", ou("Test Passer", 245.5))])]
        cases = {
            "no stored game": event(ok, home="Buffalo Bills"),
            "home/away swapped": event(ok, home="Philadelphia Eagles", away="Kansas City Chiefs"),
            "kickoff too far": event(ok, commence="2026-12-14T21:30:00Z"),
            "updated after acquisition": event([("dk", [market(
                "player_pass_yds", ou("Test Passer", 245.5), "2026-12-06T11:30:00Z")])]),
        }
        for i, (label, data) in enumerate(cases.items()):
            with self.subTest(label), self.assertRaises(OddsRejected):
                self.run_import(data, f"g{i}")
        with self.assertRaises(OddsRejected):   # game already played at acquisition
            self.run_import(event(ok, home="Philadelphia Eagles", away="Dallas Cowboys",
                                  commence="2026-12-04T01:20:00Z"), "late")
        data = event(ok)
        self.approve("wrong", ns.SOURCE_ID, oa.PURPOSE, data)
        with self.assertRaises(OddsRejected):
            import_event_odds(self.a, self.s, "t", "s", "wrong", data, as_of=NOW)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM fetches").fetchone(), before)

    def test_record_core_for_live_responses(self):
        data = event([("dk", [market("player_pass_yds", ou("Test Passer", 245.5))])])
        r = oa.record_event_odds(self.s, data, ACQ, "https://api.the-odds-api.com/x#rid")
        self.assertEqual((r.grant_id, r.recorded), ("", 1))
        for when, ref in ((ACQ.replace(tzinfo=None), "ref"), (ACQ, "")):
            with self.assertRaises(OddsRejected):
                oa.record_event_odds(self.s, data, when, ref)

    def test_snapshot_imported_once(self):
        data = event([("dk", [market("player_pass_yds", ou("Test Passer", 245.5))])])
        self.run_import(data)
        with self.assertRaises(OddsRejected):
            import_event_odds(self.a, self.s, "t", "s", "odds", data, as_of=NOW)


def events(*items):
    return json.dumps([{"id": i, "sport_key": "americanfootball_nfl", "sport_title": "NFL",
                        "commence_time": t, "home_team": h, "away_team": a}
                       for i, t, h, a in items]).encode()


class EventListTests(unittest.TestCase):
    setUp, approve = ImportTests.setUp, ImportTests.approve   # fixtures only, not tests

    def test_match_events(self):
        m = oa.match_events(self.s, events(
            ("e1", "2026-12-13T21:30:00Z", "Kansas City Chiefs", "Philadelphia Eagles"),
            ("e2", "2026-12-14T01:20:00Z", "Buffalo Bills", "Miami Dolphins"),
            ("e3", "2027-02-07T23:30:00Z", "AFC", "NFC")))
        self.assertEqual(m.matched, (("e1", GAME, datetime(2026, 12, 13, 21, 25, tzinfo=timezone.utc)),))
        self.assertEqual((m.unmatched, m.quarantined),
                         (("e2",), (("e3", "unknown or identical team names"),)))
        self.assertEqual(oa.match_events(self.s, b"[]").matched, ())

    def test_rejects_malformed(self):
        ok = ("e1", "2026-12-13T21:30:00Z", "Kansas City Chiefs", "Philadelphia Eagles")
        for b in (events(ok, ok), b"{}", events(("bad id!", *ok[1:])),
                  events(ok).replace(b"americanfootball_nfl", b"basketball_nba"),
                  events(("e1", "soon", *ok[2:]))):
            with self.assertRaises(OddsRejected):
                oa.match_events(self.s, b)
        twice = events(ok, ("e9", "2026-12-13T21:40:00Z", *ok[2:]))
        with self.assertRaises(OddsRejected):
            oa.match_events(self.s, twice)


class PilotBudgetTests(unittest.TestCase):
    def test_discovery_and_retry_reservations_cannot_disappear(self):
        markets = tuple(oa.MARKETS)[:6]
        individually = oa.plan_free_pilot(markets, games=71, discovery_calls=71,
                                          retry_attempts=1, remaining_units=500)
        self.assertEqual((individually.scheduled_units, individually.headroom_units,
                          individually.max_games, individually.fits), (503, -3, 70, False))
        shared = oa.plan_free_pilot(markets, games=71, discovery_calls=5,
                                    retry_attempts=3, remaining_units=500, holdback_units=25)
        self.assertEqual((shared.units_per_snapshot, shared.discovery_units, shared.retry_units,
                          shared.scheduled_units, shared.headroom_units, shared.max_games,
                          shared.fits), (6, 5, 18, 449, 26, 75, True))

    def test_exact_cap_and_empty_plan_under_holdback(self):
        markets = ("player_pass_yds",)
        args = dict(games=2, discovery_calls=1, retry_attempts=1, remaining_units=4)
        self.assertTrue(oa.plan_free_pilot(markets, **args).fits)
        self.assertFalse(oa.plan_free_pilot(markets, holdback_units=1, **args).fits)
        self.assertFalse(oa.plan_free_pilot(markets, games=0, discovery_calls=0,
                                          retry_attempts=0, remaining_units=0,
                                          holdback_units=1).fits)

    def test_invalid_inputs_refused(self):
        args = dict(games=2, discovery_calls=1, retry_attempts=0, remaining_units=5)
        markets = ("player_pass_yds",)
        for key, value in (("games", True), ("discovery_calls", -1),
                           ("retry_attempts", 0.5), ("remaining_units", "5"),
                           ("holdback_units", -1)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                oa.plan_free_pilot(markets, **(args | {key: value}))
        for bad in ((), ("unknown",), markets * 2, [markets[0]], ([],)):
            with self.subTest(markets=bad), self.assertRaises(ValueError):
                oa.plan_free_pilot(bad, **args)


class LiveFetchTests(unittest.TestCase):
    setUp_fixture, approve = ImportTests.setUp, ImportTests.approve   # fixtures only
    MARKETS = ("player_pass_yds", "player_receptions")

    def setUp(self):
        self.setUp_fixture()
        self.pacer = RequestPacer(clock=lambda: NOW)
        self.addCleanup(self.pacer.close)
        self.profile = Profile("p", "t", "the_odds_api", ConnectionType.API, AccessTier.FREE,
                               "ref", "acct", True, True,
                               frozenset({oa.EVENTS_OPERATION, oa.PROPS_OPERATION}))
        self.s.save_profile(self.profile)
        self.s.save_session(Session("s", "t", frozenset({"p"}), True))
        self.s.configure_quota("the_odds_api", "acct", True, True, 500)
        self.pacer.configure("the_odds_api", "acct", 30)
        self.creds = EnvironmentCredentials(
            [Binding("t", "p", "the_odds_api", "ref", op, oa.HOST, path, "x-api-key",
                     "SPORTSODDS_SECRET_ODDS")
             for op, path in ((oa.EVENTS_OPERATION, oa.EVENTS_PATH),
                              (oa.PROPS_OPERATION, oa.PROPS_PATH))],
            {"SPORTSODDS_SECRET_ODDS": "fixture-key"})
        self.calls, self.reply = [], b""

    def get(self, req):
        self.calls.append(req)
        return Response(req.request_id, req.url, 200, self.reply)

    def used(self):
        return self.s.used("the_odds_api", "acct", "2026-12")

    def props(self, event_id="e1", markets=MARKETS):
        return oa.fetch_props(self.s, "s", "p", "2026-12", event_id, markets,
                              credentials=self.creds, pacer=self.pacer, get=self.get,
                              clock=lambda: NOW)

    def test_events_then_props(self):
        self.reply = events(("e1", "2026-12-13T21:30:00Z", "Kansas City Chiefs",
                             "Philadelphia Eagles"))
        r, m = oa.fetch_events(self.s, "s", "p", "2026-12", credentials=self.creds,
                               pacer=self.pacer, get=self.get, clock=lambda: NOW)
        self.assertEqual((r.outcome, [x[0] for x in m.matched], self.used()),
                         (Outcome.RECORDED, ["e1"], 1))
        self.reply = event([("dk", [market("player_pass_yds", ou("Test Passer", 245.5))]),
                            ("fd", [market("player_pass_yds", ou("Test Passer", 245.5))])])
        r, imp = self.props()
        self.assertEqual((r.outcome, imp.recorded, self.used()), (Outcome.RECORDED, 1, 3))
        req = self.calls[-1]
        self.assertEqual((req.credential_header, req.credential), ("x-api-key", "fixture-key"))
        self.assertEqual(req.url, "https://api.the-odds-api.com/v4/sports/americanfootball_nfl/"
                         "events/e1/odds?regions=us&markets=player_pass_yds,player_receptions"
                         "&oddsFormat=american&dateFormat=iso")
        self.assertEqual(self.s.latest_line("nflverse:nfl:player:00-0000001", GAME,
                                            "passing_yards", NOW)[:2], (Decimal("245.5"), ACQ - timedelta(minutes=30)))

    def test_denials_and_failures(self):
        self.reply = event([("dk", [market("player_pass_yds", ou("Test Passer", 245.5))])])
        r, imp = self.props(event_id="e2")          # response names another event
        self.assertEqual((r.outcome, imp, self.used()), (Outcome.PARSE_ERROR, None, 2))
        self.assertIsNone(self.s.latest_line("nflverse:nfl:player:00-0000001", GAME,
                                             "passing_yards", NOW))
        calls = len(self.calls)
        for profile in (replace(self.profile, tier=AccessTier.PAID),
                        replace(self.profile, operations=frozenset({oa.EVENTS_OPERATION}))):
            self.s.save_profile(profile)
            self.assertEqual(self.props()[0].outcome, Outcome.ACCESS_DENIED)
        self.s.save_profile(self.profile)
        self.s.configure_quota("the_odds_api", "acct", True, True, 3)
        self.assertNotEqual(self.props()[0].outcome, Outcome.RECORDED)   # 2 + 2 > 3
        self.assertEqual(len(self.calls), calls)
        for bad in (("E1", self.MARKETS), ("e1", ()), ("e1", ("player_anytime_td",)),
                    ("e1", ("player_pass_yds", "player_pass_yds"))):
            with self.assertRaises(ValueError):
                oa.props_request(*bad)


if __name__ == "__main__":
    unittest.main()
