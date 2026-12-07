import hashlib
import unittest
from datetime import datetime, timedelta, timezone

from sportsodds import nflverse_rosters as nr
from sportsodds import nflverse_schedule as ns
from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.context import context_checks
from sportsodds.nflverse_rosters import RostersRejected, import_rosters, parse_rosters
from sportsodds.session_policy import Session
from sportsodds.store import Store

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
SCHEDULE = ("game_id,season,game_type,week,gameday,weekday,gametime,away_team,away_score,"
            "home_team,home_score,location\n"
            "2026_13_DAL_PHI,2026,REG,13,2026-12-03,Thursday,20:15,DAL,20,PHI,24,Home\n"
            "2026_14_PHI_KC,2026,REG,14,2026-12-13,Sunday,16:25,PHI,,KC,,Home\n").encode()
HEADER = "season,team,position,status,full_name,gsis_id,week,game_type,status_description_abbr"


def row(pid="00-0000001", team="PHI", week="14", status="ACT", name="Test WR"):
    return f"2026,{team},WR,{status},{name},{pid},{week},REG,A01"


def body(rows, header=HEADER):
    return ("\n".join([header, *rows]) + "\n").encode()


class ParseTests(unittest.TestCase):
    def test_active_only_and_conflicts(self):
        p = parse_rosters(body([row(), row("00-0000002", status="RES"),
                                row("00-0000003", status="INA"), row(""),
                                row("00-0000004"), row("00-0000004", team="KC")]))
        self.assertEqual([r.gsis_id for r in p.active], ["00-0000001"])
        self.assertEqual(p.skipped_status, (("INA", 1), ("RES", 1)))
        self.assertEqual(p.quarantined, ((5, "unrecognised player id"),
                                         (6, "conflicting roster rows for player and week"),
                                         (7, "conflicting roster rows for player and week")))

    def test_rejects_whole_file(self):
        for label, r in {"status": row(status="Active"), "week": row(week="x"),
                         "team": row(team="phi"), "name": row(name=" ")}.items():
            with self.subTest(label), self.assertRaises(RostersRejected):
                parse_rosters(body([row("00-0000009"), r]))
        for b in (body([], HEADER.replace("status,", "")), body([]), b"", "x"):
            with self.assertRaises(RostersRejected):
                parse_rosters(b)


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
            1 << 20, "CC-BY-4.0", "decision #91", "reviewer", NOW - timedelta(hours=2),
            datetime(2026, 9, 1, tzinfo=timezone.utc), NOW - timedelta(hours=2),
            NOW + timedelta(days=1), True))

    def run_import(self, rows, gid="ros"):
        data = body(rows)
        self.approve(gid, nr.SOURCE_ID, nr.PURPOSE, data)
        return import_rosters(self.a, self.s, "t", "s", gid, data, as_of=NOW)

    def test_matchup_check_from_pre_game_roster(self):
        r = self.run_import([row(), row("00-0000002", team="KC"),
                             row("00-0000003", week="13"),           # already played
                             row("00-0000004", status="RES")])
        self.assertEqual((r.recorded, r.players_added, r.after_kickoff, r.skipped_status),
                         (2, 2, 1, (("RES", 1),)))
        pid, game = "nflverse:nfl:player:00-0000001", "nflverse:nfl:game:2026_14_PHI_KC"
        ev = context_checks(self.s, pid, game, NOW)
        self.assertEqual(ev.checks_verified_at, {"matchup": NOW - timedelta(hours=2)})
        self.assertIsNone(ev.availability_status)  # roster status is not availability
        self.assertEqual(self.s.game_context(pid, [game], NOW)[game],
                         ("nflverse:nfl:team:PHI", "nflverse:nfl:team:KC", False))
        self.assertEqual(context_checks(self.s, pid, game, NOW - timedelta(hours=3)).checks_verified_at, {})

    def test_refusals_record_nothing(self):
        before = self.s.db.execute("SELECT count(*) FROM fetches").fetchone()
        with self.assertRaises(RostersRejected):  # no game for BUF that week
            self.run_import([row(), row("00-0000002", team="BUF")])
        data = body([row()])
        self.approve("gx", ns.SOURCE_ID, nr.PURPOSE, data)
        with self.assertRaises(RostersRejected):  # wrong source
            import_rosters(self.a, self.s, "t", "s", "gx", data, as_of=NOW)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM fetches").fetchone(), before)
        self.assertIsNone(self.s.db.execute("SELECT 1 FROM players").fetchone())

    def test_snapshot_imported_once(self):
        self.run_import([row()])
        with self.assertRaises(RostersRejected):
            import_rosters(self.a, self.s, "t", "s", "ros", body([row()]), as_of=NOW)


if __name__ == "__main__":
    unittest.main()
