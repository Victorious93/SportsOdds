import json
import unittest
from datetime import datetime,timedelta,timezone
from sportsodds.history import Sport
from sportsodds.stat_import import import_stats
from sportsodds.store import Store

NOW=datetime(2026,12,5,tzinfo=timezone.utc)

class StatImportTests(unittest.TestCase):
    def setUp(self):
        self.s=Store()
        self.addCleanup(self.s.close)
        for sport in Sport:
            p=f"bdl:{sport.value.lower()}:"
            self.s.add_team(p+"1",sport,"Home")
            self.s.add_team(p+"2",sport,"Away")
            self.s.add_team(p+"3",sport,"Other")
            self.s.add_player(p+"7",sport,"Player")
            for g in (10,11):
                self.s.add_game(p+str(g),sport,"2026",NOW-timedelta(days=1),"".join((p,"1")),p+"2")

    def row(self,sport,g=10,team=1):
        r={"player":{"id":7,"team_id":3},"team":{"id":team}}
        if sport is Sport.MLB:
            r.update(game_id=g,p_k=4,games_started=1,pitch_count=50,pitching_outs=12)
        else:
            r.update(game={"id":g,"season":2026,"status_state":"final"})
            r["pts" if sport is Sport.NBA else "passing_yards"]=20
        return r

    def run_import(self,sport,rows,games=(10,),cursor=None,season=2026):
        body=json.dumps({"data":rows,"meta":{"next_cursor":cursor}}).encode()
        return import_stats(self.s,body,sport,7,games,
            {Sport.NBA:"pts",Sport.NFL:"passing_yards",Sport.MLB:"p_k"}[sport],
            season,NOW,"https://api.balldontlie.io/test#fixture")

    def test_game_side_team_not_roster(self):
        for sport in Sport:
            fid,n=self.run_import(sport,[self.row(sport,team=2)])
            self.assertEqual(n,1)
            team=self.s.db.execute("SELECT team_id FROM participations WHERE fetch_id=?",(fid,)).fetchone()[0]
            self.assertEqual(team,f"bdl:{sport.value.lower()}:2")
            self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM observations WHERE fetch_id=?",(fid,)).fetchone()[0],1)

    def test_start_and_relief(self):
        r1=self.row(Sport.MLB)
        r2=self.row(Sport.MLB,g=11)
        r2.update(games_started=0,pitch_count=6,pitching_outs=0)
        fid,_=self.run_import(Sport.MLB,[r1,r2],(10,11))
        self.assertEqual(self.s.db.execute("SELECT role FROM pitching_roles WHERE fetch_id=? ORDER BY game_id",(fid,)).fetchall(),[("start",),("relief",)])

    def test_missing_context_does_not_invent_roles(self):
        row=self.row(Sport.MLB)
        row.pop("team")
        row.update(games_started=0,pitch_count=0,pitching_outs=0,p_k=None)
        fid,_=self.run_import(Sport.MLB,[row])
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM pitching_roles").fetchone()[0],0)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM participations").fetchone()[0],0)
        self.assertEqual(self.s.db.execute("SELECT value FROM observations WHERE fetch_id=?",(fid,)).fetchone(),(None,))

    def test_atomic_invalid_team(self):
        with self.assertRaises(ValueError):
            self.run_import(Sport.NBA,[self.row(Sport.NBA),self.row(Sport.NBA,g=11,team=3)],(10,11))
        for table in ("fetches","observations","participations","pitching_roles"):
            self.assertEqual(self.s.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],0)

    def test_bad_pitching_indicator(self):
        for invalid in (True,2,-1):
            row=self.row(Sport.MLB)
            row["games_started"]=invalid
            with self.assertRaises(ValueError):
                self.run_import(Sport.MLB,[row])
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM fetches").fetchone()[0],0)

    def test_partial_and_wrong_season(self):
        with self.assertRaises(ValueError):
            self.run_import(Sport.MLB,[self.row(Sport.MLB)],(10,11))
        with self.assertRaises(ValueError):
            self.run_import(Sport.MLB,[self.row(Sport.MLB)],cursor=42)
        with self.assertRaises(ValueError):
            self.run_import(Sport.MLB,[self.row(Sport.MLB)],season=2025)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM fetches").fetchone()[0],0)
