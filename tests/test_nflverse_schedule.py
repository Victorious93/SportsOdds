import hashlib
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from sportsodds import nflverse_schedule as ns
from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.history import Sport
from sportsodds.nflverse_schedule import (PURPOSE, SOURCE_ID, ScheduleRejected, import_schedule,
                                          parse_schedule, reschedules, store_schedule, team_id)
from sportsodds.session_policy import Session
from sportsodds.store import Store

HEADER = ("game_id,season,game_type,week,gameday,weekday,gametime,away_team,away_score,"
          "home_team,home_score,location,ftn")
ROWS = ["2026_01_DAL_PHI,2026,REG,1,2026-09-10,Thursday,20:20,DAL,20,PHI,24,Home,1",
        "2026_01_KC_LAC,2026,REG,1,2026-09-11,Friday,20:00,KC,21,LAC,27,Neutral,",
        "2026_18_TB_NO,2026,REG,18,2027-01-10,Sunday,13:00,TB,,NO,,Home,",
        "1999_01_MIN_ATL,1999,REG,1,1999-09-12,Sunday,,MIN,17,ATL,14,Home,"]
NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


def csv_bytes(rows=ROWS, header=HEADER):
    return ("\n".join([header, *rows]) + "\n").encode()


class ParseTests(unittest.TestCase):
    def test_parses_documented_fields(self):
        g = {x.game_id: x for x in parse_schedule(csv_bytes())}
        dal = g["2026_01_DAL_PHI"]
        self.assertEqual((dal.season, dal.week, dal.game_type, dal.away_team, dal.home_team,
                          dal.away_score, dal.home_score, dal.completed, dal.neutral_site),
                         (2026, 1, "REG", "DAL", "PHI", 20, 24, True, False))
        # 20:20 Eastern (EDT, UTC-4) on 10 Sep -> 00:20 UTC next day
        self.assertEqual(dal.kickoff, datetime(2026, 9, 11, 0, 20, tzinfo=timezone.utc))
        # 13:00 Eastern (EST, UTC-5) in January
        self.assertEqual(g["2026_18_TB_NO"].kickoff, datetime(2027, 1, 10, 18, tzinfo=timezone.utc))
        self.assertFalse(g["2026_18_TB_NO"].completed)
        self.assertIsNone(g["2026_18_TB_NO"].home_score)
        self.assertTrue(g["2026_01_KC_LAC"].neutral_site)
        old = g["1999_01_MIN_ATL"]
        self.assertEqual((old.kickoff, old.gameday, old.completed), (None, date(1999, 9, 12), True))

    def test_bom_and_column_order_tolerated(self):
        cols = HEADER.split(",")
        rows = [",".join(reversed(r.split(","))) for r in ROWS]
        g = parse_schedule(b"\xef\xbb\xbf" + csv_bytes(rows, ",".join(reversed(cols))))
        self.assertEqual(len(g), 4)

    def test_rejects_whole_file(self):
        good = ROWS[0]
        bad = {
            "game_id": good.replace("2026_01_DAL_PHI", "2026_1_DAL_PHI"),
            "type": good.replace(",REG,", ",PRE,"),
            "team": good.replace(",DAL,20,", ",dal,20,").replace("_DAL_", "_dal_"),
            "same team": "2026_01_PHI_PHI,2026,REG,1,2026-09-10,Thursday,20:20,PHI,20,PHI,24,Home,",
            "one score": good.replace(",DAL,20,", ",DAL,,"),
            "neg score": good.replace(",DAL,20,", ",DAL,-1,"),
            "float score": good.replace(",DAL,20,", ",DAL,20.0,"),
            "time": good.replace(",20:20,", ",8:20pm,"),
            "short time": good.replace(",20:20,", ",8:20,"),
            "dst gap": "2026_09_DAL_PHI,2026,REG,9,2027-03-14,Sunday,02:30,DAL,,PHI,,Home,",
            "day": good.replace("2026-09-10", "2026-9-10"),
            "season day": good.replace("2026-09-10", "2028-09-10"),
            "location": good.replace(",Home,", ",Away,"),
            "fields": good + ",extra",
            "week": good.replace(",REG,1,", ",REG,0,"),
        }
        for name, row in bad.items():
            with self.subTest(name), self.assertRaises(ScheduleRejected):
                parse_schedule(csv_bytes([ROWS[1], row]))
        with self.assertRaises(ScheduleRejected):
            parse_schedule(csv_bytes([ROWS[0], ROWS[0]]))  # duplicate game_id
        for body in (b"", "x".encode("utf-16"), csv_bytes([]), csv_bytes(header=HEADER.replace("gametime,", "")),
                     csv_bytes(header=HEADER + ",season"), b"\x00" * (ns.MAX_BYTES + 1), "x"):
            with self.subTest(body=body[:20]), self.assertRaises(ScheduleRejected):
                parse_schedule(body)


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        self.addCleanup(self.s.close)
        self.s.save_session(Session("s", "t", frozenset(), True))
        self.s.save_session(Session("s2", "t2", frozenset(), True))
        self.a = ArtifactAdmission(self.s, clock=lambda: NOW)
        self.body = csv_bytes()
        self.grant = ArtifactGrant(
            "g1", "t", "s", SOURCE_ID, "rev-2026-12-05", "games.csv", PURPOSE,
            hashlib.sha256(self.body).hexdigest(), 1 << 20, "owner-reviewed licence", "review-1",
            "reviewer", NOW - timedelta(hours=2), datetime(1999, 9, 1, tzinfo=timezone.utc),
            NOW - timedelta(hours=2), NOW + timedelta(days=1), True)

    def run_import(self, body=None, tenant="t", session="s", at=NOW):
        return import_schedule(self.a, tenant, session, "g1", self.body if body is None else body,
                               as_of=at)

    def test_admitted_import(self):
        self.a.approve(self.grant)
        r = self.run_import()
        self.assertEqual((r.tenant_id, r.grant_id, r.revision, r.known_at, len(r.games)),
                         ("t", "g1", "rev-2026-12-05", NOW, 4))
        self.assertEqual(r.license_id, "owner-reviewed licence")
        self.assertIsInstance(r.audit_id, int)

    def test_refusals_never_parse(self):
        with patch.object(ns, "parse_schedule") as parser:
            with self.assertRaises(ScheduleRejected):
                self.run_import()  # not approved
            self.a.approve(self.grant)
            for kw in ({"body": self.body + b"\n"}, {"tenant": "t2", "session": "s2"},
                       {"at": NOW + timedelta(seconds=1)}):
                with self.subTest(kw), self.assertRaises(ScheduleRejected):
                    self.run_import(**kw)
            self.a.revoke("t", "g1")
            with self.assertRaises(ScheduleRejected):
                self.run_import()
            parser.assert_not_called()

    def test_wrong_source(self):
        self.a.approve(replace(self.grant, source_id="other"))
        with self.assertRaises(ScheduleRejected):
            self.run_import()

    def test_result_after_acquisition_rejected(self):
        for row in ("2026_14_DAL_PHI,2026,REG,14,2026-12-06,Sunday,13:00,DAL,1,PHI,2,Home,",
                    "2026_14_DAL_PHI,2026,REG,14,2026-12-06,Sunday,,DAL,1,PHI,2,Home,"):
            with self.subTest(row):
                s = Store()
                self.addCleanup(s.close)
                s.save_session(Session("s", "t", frozenset(), True))
                a = ArtifactAdmission(s, clock=lambda: NOW)
                body = csv_bytes([row])
                a.approve(replace(self.grant, sha256=hashlib.sha256(body).hexdigest()))
                with self.assertRaises(ScheduleRejected):
                    import_schedule(a, "t", "s", "g1", body, as_of=NOW)


class StoreImportTests(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        self.addCleanup(self.s.close)
        self.s.save_session(Session("s", "t", frozenset(), True))
        self.a = ArtifactAdmission(self.s, clock=lambda: NOW)

    def admitted(self, rows, grant="g1"):
        body = csv_bytes(rows)
        self.a.approve(ArtifactGrant(
            grant, "t", "s", SOURCE_ID, f"rev-{grant}", "games.csv", PURPOSE,
            hashlib.sha256(body).hexdigest(), 1 << 20, "CC-BY-4.0", "decision #82", "reviewer",
            NOW - timedelta(hours=2), datetime(1999, 9, 1, tzinfo=timezone.utc),
            NOW - timedelta(hours=2), NOW + timedelta(days=1), True))
        return import_schedule(self.a, "t", "s", grant, body, as_of=NOW)

    def test_scoped_ids_and_skips(self):
        r = store_schedule(self.s, self.admitted(ROWS))
        self.assertEqual(r.added, ("nflverse:nfl:game:2026_01_DAL_PHI", "nflverse:nfl:game:2026_01_KC_LAC",
                                   "nflverse:nfl:game:2026_18_TB_NO"))
        self.assertEqual(r.skipped_unknown_kickoff, ("nflverse:nfl:game:1999_01_MIN_ATL",))
        self.assertEqual(self.s.game("nflverse:nfl:game:2026_01_DAL_PHI"),
                         (Sport.NFL, "2026", datetime(2026, 9, 11, 0, 20, tzinfo=timezone.utc)))
        self.assertIsNone(self.s.game("nflverse:nfl:game:1999_01_MIN_ATL"))
        self.assertEqual(team_id("LV"), "nflverse:nfl:team:LV")
        with self.assertRaises(ValueError):
            team_id("lv")

    def test_reimport_idempotent_and_conflict_refused(self):
        store_schedule(self.s, self.admitted(ROWS[:2]))
        again = store_schedule(self.s, self.admitted(ROWS, "g2"))
        self.assertEqual((len(again.added), len(again.unchanged)), (1, 2))
        moved = ROWS[0].replace(",20:20,", ",21:20,")
        before = self.s.db.execute("SELECT count(*) FROM games").fetchone()
        with self.assertRaises(ScheduleRejected):
            store_schedule(self.s, self.admitted([ROWS[2], moved], "g3"))
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM games").fetchone(), before)
        self.assertEqual(self.s.game("nflverse:nfl:game:2026_01_DAL_PHI")[2],
                         datetime(2026, 9, 11, 0, 20, tzinfo=timezone.utc))

    def test_future_kickoff_move_is_applied_and_recorded(self):
        store_schedule(self.s, self.admitted(ROWS[:3]))
        gid = "nflverse:nfl:game:2026_18_TB_NO"
        flexed = ROWS[2].replace(",13:00,", ",20:20,")
        r = store_schedule(self.s, self.admitted([ROWS[0], ROWS[1], flexed], "g2"))
        self.assertEqual((r.rescheduled, len(r.unchanged), r.added), ((gid,), 2, ()))
        new = datetime(2027, 1, 11, 1, 20, tzinfo=timezone.utc)
        self.assertEqual(self.s.game(gid)[2], new)
        self.assertEqual(reschedules(self.s, gid),
                         [(datetime(2027, 1, 10, 18, 0, tzinfo=timezone.utc), new,
                           NOW - timedelta(hours=2))])
        again = store_schedule(self.s, self.admitted([flexed], "g3"))
        self.assertEqual((again.unchanged, again.rescheduled), ((gid,), ()))
        with self.assertRaises(Exception):   # history is append-only
            self.s.db.execute("DELETE FROM nflverse_reschedules")

    def test_moves_that_stay_refused(self):
        store_schedule(self.s, self.admitted(ROWS[:3]))
        before = self.s.game("nflverse:nfl:game:2026_18_TB_NO")
        # A future game moved to a kickoff before the acquisition time is still a conflict
        # (an already-played game moving is covered by the re-import test above).
        early = ROWS[2].replace("2027-01-10", "2026-12-01")
        admitted = self.admitted([early], "bad")
        with self.assertRaises(ScheduleRejected):
            store_schedule(self.s, admitted)
        self.assertEqual(self.s.game("nflverse:nfl:game:2026_18_TB_NO"), before)
        self.assertEqual(reschedules(self.s, "nflverse:nfl:game:2026_18_TB_NO"), [])

    def test_requires_admitted_schedule(self):
        with self.assertRaises(ValueError):
            store_schedule(self.s, parse_schedule(csv_bytes()))


if __name__ == "__main__":
    unittest.main()
