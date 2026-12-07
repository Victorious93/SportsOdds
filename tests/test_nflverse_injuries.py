import hashlib
import unittest
from datetime import datetime, timedelta, timezone

from sportsodds import nflverse_injuries as ni
from sportsodds import nflverse_schedule as ns
from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.availability import availability_check
from sportsodds.nflverse_injuries import InjuriesRejected, import_injuries, parse_injuries
from sportsodds.session_policy import Session
from sportsodds.store import Store

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
SCHEDULE = ("game_id,season,game_type,week,gameday,weekday,gametime,away_team,away_score,"
            "home_team,home_score,location\n"
            "2026_13_DAL_PHI,2026,REG,13,2026-12-03,Thursday,20:15,DAL,20,PHI,24,Home\n"
            "2026_14_PHI_KC,2026,REG,14,2026-12-13,Sunday,16:25,PHI,,KC,,Home\n"
            "2026_14_DAL_NYG,2026,REG,14,2026-12-13,Sunday,13:00,DAL,,NYG,,Home\n").encode()
HEADER = "season,season_type,game_type,team,week,gsis_id,position,full_name,report_primary_injury,report_status,practice_status"


def row(pid="00-0000001", team="PHI", week="14", status="Out", injury="Knee", name="Test RB"):
    return f"2026,REG,REG,{team},{week},{pid},RB,{name},{injury},{status},Limited"


def body(rows, header=HEADER):
    return ("\n".join([header, *rows]) + "\n").encode()


class ParseTests(unittest.TestCase):
    def test_statuses_and_skips(self):
        p = parse_injuries(body([row(), row("00-0000002", status="Questionable", injury=""),
                                 row("00-0000003", status=""), row("bad", status="Doubtful")]))
        self.assertEqual([(r.gsis_id, r.status, r.reason) for r in p.rows],
                         [("00-0000001", "out", "Knee"), ("00-0000002", "questionable", None)])
        self.assertEqual((p.no_game_status, p.quarantined), (1, ((5, "unrecognised player id"),)))

    def test_rejects_whole_file(self):
        for label, r in {"status": row(status="Probable"), "week": row(week="0"),
                         "team": row(team="phi"), "name": row(name=" ")}.items():
            with self.subTest(label), self.assertRaises(InjuriesRejected):
                parse_injuries(body([row("00-0000009"), r]))
        for b in (body([row(), row()]), body([], HEADER.replace("report_status,", "")),
                  body([]), b"", "x"):
            with self.assertRaises(InjuriesRejected):
                parse_injuries(b)


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        self.addCleanup(self.s.close)
        self.s.save_session(Session("s", "t", frozenset(), True))
        self.a = ArtifactAdmission(self.s, clock=lambda: NOW)
        self.approve("sched", ns.SOURCE_ID, ns.PURPOSE, SCHEDULE)
        ns.store_schedule(self.s, ns.import_schedule(self.a, "t", "s", "sched", SCHEDULE, as_of=NOW))

    def approve(self, gid, source, purpose, data):
        self.a.approve(ArtifactGrant(
            gid, "t", "s", source, "rev1", f"{gid}.csv", purpose, hashlib.sha256(data).hexdigest(),
            1 << 20, "CC-BY-4.0", "decision #89", "reviewer", NOW - timedelta(hours=2),
            datetime(2026, 9, 1, tzinfo=timezone.utc), NOW - timedelta(hours=2),
            NOW + timedelta(days=1), True))

    def run_import(self, rows, gid="inj"):
        data = body(rows)
        self.approve(gid, ni.SOURCE_ID, ni.PURPOSE, data)
        return import_injuries(self.a, self.s, "t", "s", gid, data, as_of=NOW)

    def test_pre_game_reports_recorded_point_in_time(self):
        r = self.run_import([row(), row("00-0000002", team="DAL", status="Doubtful"),
                             row("00-0000003", team="DAL", week="13"),  # already played
                             row("00-0000004", status="")])
        self.assertEqual((r.recorded, r.players_added, r.after_kickoff, r.no_game_status),
                         (2, 2, 1, 1))
        pid, game = "nflverse:nfl:player:00-0000001", "nflverse:nfl:game:2026_14_PHI_KC"
        a = availability_check(self.s, pid, game, NOW)
        self.assertEqual((a.status, a.reason, a.unavailable, a.reported_at),
                         ("out", "Knee", True, NOW - timedelta(hours=2)))
        self.assertEqual(availability_check(self.s, "nflverse:nfl:player:00-0000002",
                                            "nflverse:nfl:game:2026_14_DAL_NYG", NOW).status, "doubtful")
        self.assertIsNone(availability_check(self.s, pid, game, NOW - timedelta(hours=3)))
        self.assertIsNone(self.s.db.execute(
            "SELECT 1 FROM players WHERE player_id = 'nflverse:nfl:player:00-0000003'").fetchone())

    def test_refusals_record_nothing(self):
        before = self.s.db.execute("SELECT count(*) FROM fetches").fetchone()
        for i, rows in enumerate(([row(), row("00-0000002", team="BUF")],      # no game
                                  [row(), row("00-0000002", week="15")])):     # no game that week
            with self.assertRaises(InjuriesRejected):
                self.run_import(rows, f"g{i}")
        data = body([row()])
        self.approve("gx", ns.SOURCE_ID, ni.PURPOSE, data)
        with self.assertRaises(InjuriesRejected):  # wrong source
            import_injuries(self.a, self.s, "t", "s", "gx", data, as_of=NOW)
        with self.assertRaises(InjuriesRejected):  # admission refused: digest mismatch
            import_injuries(self.a, self.s, "t", "s", "gx", data + b"\n", as_of=NOW)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM fetches").fetchone(), before)
        self.assertIsNone(self.s.db.execute("SELECT 1 FROM players").fetchone())

    def test_snapshot_imported_once(self):
        self.run_import([row()])
        with self.assertRaises(InjuriesRejected):
            import_injuries(self.a, self.s, "t", "s", "inj", body([row()]), as_of=NOW)


class DerivedAvailabilityTests(unittest.TestCase):  # owner decision #94
    def setUp(self):
        self.s = Store()
        self.addCleanup(self.s.close)
        self.s.save_session(Session("s", "t", frozenset(), True))
        self.now = NOW
        self.a = ArtifactAdmission(self.s, clock=lambda: self.now)
        self.grant("sched", ns.SOURCE_ID, ns.PURPOSE, SCHEDULE, NOW - timedelta(hours=2))
        ns.store_schedule(self.s, ns.import_schedule(self.a, "t", "s", "sched", SCHEDULE, as_of=NOW))

    def grant(self, gid, source, purpose, data, acquired):
        self.a.approve(ArtifactGrant(
            gid, "t", "s", source, "rev1", f"{gid}.csv", purpose, hashlib.sha256(data).hexdigest(),
            1 << 20, "CC-BY-4.0", "decision #94", "reviewer", acquired,
            datetime(2026, 9, 1, tzinfo=timezone.utc), acquired, NOW + timedelta(days=1), True))

    def rosters(self, rows, gid="ros", acquired=NOW - timedelta(hours=3)):
        from sportsodds import nflverse_rosters as nr
        data = ("season,team,full_name,gsis_id,week,game_type,status\n" + "\n".join(
            f"2026,{team},P{pid},00-000000{pid},14,REG,{status}" for pid, team, status in rows)
            + "\n").encode()
        self.grant(gid, nr.SOURCE_ID, nr.PURPOSE, data, acquired)
        return nr.import_rosters(self.a, self.s, "t", "s", gid, data, as_of=NOW)

    def injuries(self, rows, gid="inj", acquired=NOW - timedelta(hours=2)):
        data = body(rows)
        self.grant(gid, ni.SOURCE_ID, ni.PURPOSE, data, acquired)
        return import_injuries(self.a, self.s, "t", "s", gid, data, as_of=NOW)

    def status(self, n, at=NOW, game="nflverse:nfl:game:2026_14_PHI_KC"):
        a = availability_check(self.s, f"nflverse:nfl:player:00-000000{n}", game, at)
        return None if a is None else a.status

    def test_active_unlisted_players_become_available(self):
        self.rosters([(1, "PHI", "ACT"), (2, "PHI", "ACT"), (3, "PHI", "ACT"),
                      (4, "PHI", "RES"), (5, "KC", "ACT"), (6, "DAL", "ACT")])
        r = self.injuries([row("00-0000002", status="Questionable"),
                           row("00-0000003", status=""),            # practice report only
                           row("00-0000009", team="DAL", status="Out")])
        # PHI captured; KC not captured (no rows); DAL captured
        self.assertEqual((r.recorded, r.derived_available), (2, 3))
        self.assertEqual([self.status(n) for n in (1, 2, 3, 4, 5)],
                         ["available", "questionable", "available", None, None])
        self.assertEqual(self.status(6, game="nflverse:nfl:game:2026_14_DAL_NYG"), "available")
        a = availability_check(self.s, "nflverse:nfl:player:00-0000001",
                               "nflverse:nfl:game:2026_14_PHI_KC", NOW)
        self.assertEqual((a.reason, a.reported_at), (ni.DERIVED_REASON, NOW - timedelta(hours=2)))
        self.assertIsNone(self.status(1, at=NOW - timedelta(hours=2, seconds=1)))

    def test_fail_closed_cases(self):
        # roster acquired after the injury snapshot is not used
        self.rosters([(1, "PHI", "ACT")], acquired=NOW - timedelta(hours=1))
        r = self.injuries([row("00-0000002", status="")])
        self.assertEqual((r.derived_available, self.status(1)), (0, None))
        # a status row without a usable id blocks derivation for that team-week
        self.rosters([(3, "PHI", "ACT")], gid="ros2", acquired=NOW - timedelta(hours=3))
        r = self.injuries([row("", status="Out")], gid="inj2")
        self.assertEqual((r.derived_available, self.status(3)), (0, None))

    def test_later_listing_replaces_derived_status(self):
        self.rosters([(1, "PHI", "ACT")])
        self.injuries([row("00-0000002", status="")], acquired=NOW - timedelta(hours=2))
        self.injuries([row("00-0000001", status="Out")], gid="inj2", acquired=NOW - timedelta(hours=1))
        self.assertEqual((self.status(1, at=NOW - timedelta(minutes=90)), self.status(1)),
                         ("available", "out"))


if __name__ == "__main__":
    unittest.main()
