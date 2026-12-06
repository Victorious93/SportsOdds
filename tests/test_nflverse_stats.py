import hashlib
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds import nflverse_schedule as ns
from sportsodds import nflverse_stats as st
from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.history import Sport
from sportsodds.nflverse_stats import METRICS, StatsRejected, import_player_stats, parse_player_stats
from sportsodds.session_policy import Session
from sportsodds.store import Store

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
SCHEDULE = ("game_id,season,game_type,week,gameday,weekday,gametime,away_team,away_score,"
            "home_team,home_score,location\n"
            "2026_01_DAL_PHI,2026,REG,1,2026-09-10,Thursday,20:20,DAL,20,PHI,24,Home\n"
            "2026_02_PHI_KC,2026,REG,2,2026-09-20,Sunday,16:25,PHI,17,KC,20,Home\n"
            "2026_18_TB_NO,2026,REG,18,2027-01-10,Sunday,13:00,TB,,NO,,Home\n").encode()
HEADER = ["player_id", "player_name", "player_display_name", "season", "week", "season_type",
          "game_id", "team", "opponent_team", *METRICS, "fantasy_points"]


def row(pid="00-0000001", game="2026_01_DAL_PHI", team="PHI", opp="DAL", season="2026", week="1",
        name="Test QB", **vals):
    base = {m: "0" for m in METRICS} | {"passing_yards": "250"} | vals
    cells = {"player_id": pid, "player_name": name, "player_display_name": name, "season": season,
             "week": week, "season_type": "REG", "game_id": game, "team": team,
             "opponent_team": opp, "fantasy_points": "12.3", **base}
    return ",".join(cells[h] for h in HEADER)


def body(rows, header=HEADER):
    return ("\n".join([",".join(header), *rows]) + "\n").encode()


class ParseTests(unittest.TestCase):
    def test_parses_and_quarantines_unattributed(self):
        p = parse_player_stats(body([row(), row(pid=""), row(pid="X1"),
                                     row("00-0000002", "2026_02_PHI_KC", "KC", "PHI", week="2",
                                         rushing_yards="-3")]))
        self.assertEqual([(r.player_id, r.game_id, r.team) for r in p.rows],
                         [("00-0000001", "2026_01_DAL_PHI", "PHI"), ("00-0000002", "2026_02_PHI_KC", "KC")])
        self.assertEqual(dict(p.rows[1].values)["rushing_yards"], D(-3))
        self.assertEqual(p.quarantined, ((3, "no player id"), (4, "unrecognised player id")))

    def test_rejects_whole_file(self):
        bad = {
            "float": row(passing_yards="250.5"), "NA": row(receptions="NA"), "empty": row(targets=""),
            "team": row(team="NYG"), "season": row(season="2025"), "week": row(week="2"),
            "game id": row(game="2026_1_DAL_PHI"), "name": row(name=" "),
        }
        for label, r in bad.items():
            with self.subTest(label), self.assertRaises(StatsRejected):
                parse_player_stats(body([row("00-0000009"), r]))
        for b in (body([row(), row()]), body([row(pid="")]),
                  body([row()], [h for h in HEADER if h != "targets"]), b"", "x"):
            with self.assertRaises(StatsRejected):
                parse_player_stats(b)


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
            1 << 20, "CC-BY-4.0", "decision #82/#84", "reviewer", NOW - timedelta(hours=2),
            datetime(2026, 9, 1, tzinfo=timezone.utc), NOW - timedelta(hours=2),
            NOW + timedelta(days=1), True))

    def run_import(self, rows, gid="stats"):
        data = body(rows)
        self.approve(gid, st.SOURCE_ID, st.PURPOSE, data)
        return import_player_stats(self.a, self.s, "t", "s", gid, data, as_of=NOW)

    def test_records_stats_participation_and_provenance(self):
        r = self.run_import([row(), row(pid=""),
                             row("00-0000001", "2026_02_PHI_KC", "PHI", "KC", week="2",
                                 passing_yards="301")])
        self.assertEqual((r.players_added, r.rows, r.quarantined), (1, 2, ((3, "no player id"),)))
        pid = "nflverse:nfl:player:00-0000001"
        obs = self.s.observations(pid, "passing_yards", "2026", NOW)
        self.assertEqual(sorted((o.game_id, o.value) for o, _ in obs),
                         [("nflverse:nfl:game:2026_01_DAL_PHI", D(250)),
                          ("nflverse:nfl:game:2026_02_PHI_KC", D(301))])
        self.assertEqual({f for _, f in obs}, {r.stats_fetch_id})
        self.assertEqual(self.s.observations(pid, "passing_yards", "2026", NOW - timedelta(hours=3)), [])
        ctx = self.s.game_context(pid, ["nflverse:nfl:game:2026_01_DAL_PHI",
                                        "nflverse:nfl:game:2026_02_PHI_KC"], NOW)
        self.assertEqual(ctx["nflverse:nfl:game:2026_01_DAL_PHI"][0], "nflverse:nfl:team:PHI")
        self.assertEqual(ctx["nflverse:nfl:game:2026_02_PHI_KC"][2], False)  # away at KC
        self.assertEqual(self.s.game("nflverse:nfl:game:2026_01_DAL_PHI")[0], Sport.NFL)

    def test_refusals_record_nothing(self):
        before = self.s.db.execute("SELECT count(*) FROM fetches").fetchone()
        cases = {
            "unknown game": [row(game="2026_03_DAL_NYG", team="NYG", opp="DAL", week="3")],
            "unplayed": [row(game="2026_18_TB_NO", team="NO", opp="TB", week="18")],
        }
        for i, (label, rows) in enumerate(cases.items()):
            with self.subTest(label), self.assertRaises(StatsRejected):
                self.run_import([row(), *rows], f"g{i}")
        with self.assertRaises(StatsRejected):  # admission refused: wrong digest
            data = body([row()])
            self.approve("gx", st.SOURCE_ID, st.PURPOSE, data)
            import_player_stats(self.a, self.s, "t", "s", "gx", data + b"\n", as_of=NOW)
        with self.assertRaises(StatsRejected):  # wrong source on the grant
            data = body([row(name="Other")])
            self.approve("gy", ns.SOURCE_ID, st.PURPOSE, data)
            import_player_stats(self.a, self.s, "t", "s", "gy", data, as_of=NOW)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM fetches").fetchone(), before)
        self.assertIsNone(self.s.db.execute("SELECT 1 FROM players").fetchone())

    def test_snapshot_imported_once(self):
        self.run_import([row()])
        data = body([row()])
        with self.assertRaises(StatsRejected):
            import_player_stats(self.a, self.s, "t", "s", "stats", data, as_of=NOW)


if __name__ == "__main__":
    unittest.main()
