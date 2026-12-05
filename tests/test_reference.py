import json
import sqlite3
import unittest
from datetime import datetime, timezone
from sportsodds.balldontlie import Resource
from sportsodds.history import Sport
from sportsodds.reference import import_page
from sportsodds.store import Store

NOW=datetime(2026,12,5,tzinfo=timezone.utc)
class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.s=Store()
        self.addCleanup(self.s.close)

    def team(self,sport,i):
        return {"id":i,("display_name" if sport is Sport.MLB else "full_name"):f"Team {i}"}

    def game(self,sport,i=10,season=2026):
        return {"id":i,"season":season,"status_state":"final",
            ("datetime" if sport is Sport.NBA else "date"):"2026-06-01T12:00:00Z",
            "home_team":self.team(sport,1),
            ("away_team" if sport is Sport.MLB else "visitor_team"):self.team(sport,2)}

    def page(self,sport,resource,rows,meta=None,**kw):
        obj={"data":rows}
        if resource is not Resource.TEAMS or meta is not None:
            obj["meta"]=meta or {}
        return import_page(self.s,sport,resource,json.dumps(obj).encode(),NOW,**kw)

    def test_all_leagues(self):
        for sport in Sport:
            prefix=f"bdl:{sport.value.lower()}:"
            self.page(sport,Resource.TEAMS,[self.team(sport,1)])
            self.page(sport,Resource.PLAYERS,[{"id":7,"first_name":"First","last_name":"Last"}])
            r=self.page(sport,Resource.GAMES,[self.game(sport)],season=2026)
            self.assertEqual(r.count,1)
            self.assertEqual(self.s.game(prefix+"10")[:2],(sport,"2026"))
            self.assertEqual(self.s.db.execute("SELECT status_state FROM bdl_reference_records WHERE fetch_id=? AND resource='games'",(r.fetch_id,)).fetchone(),("final",))
            self.assertEqual(self.s.db.execute("SELECT provider_id FROM fetches WHERE fetch_id=?",(r.fetch_id,)).fetchone(),("balldontlie",))

    def test_reimport_and_lifecycle_evidence(self):
        g=self.game(Sport.NBA)
        r=self.page(Sport.NBA,Resource.GAMES,[dict(g,status_state="scheduled")],season=2026)
        r2=self.page(Sport.NBA,Resource.GAMES,[g],season=2026)
        self.assertNotEqual(r.fetch_id,r2.fetch_id)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM games").fetchone()[0],1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.db.execute("DELETE FROM bdl_reference_records")

    def test_atomic_conflict(self):
        self.page(Sport.NFL,Resource.TEAMS,[self.team(Sport.NFL,1)])
        with self.assertRaises(ValueError):
            self.page(Sport.NFL,Resource.TEAMS,[self.team(Sport.NFL,3),{"id":1,"full_name":"Different"}])
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM teams").fetchone()[0],1)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM fetches").fetchone()[0],1)

    def test_invalid_game(self):
        g=self.game(Sport.MLB)
        for row in (dict(g,season=2025),dict(g,date="2026-06-01"),
                    dict(g,away_team=g["home_team"])):
            with self.assertRaises(ValueError):
                self.page(Sport.MLB,Resource.GAMES,[row],season=2026)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM games").fetchone()[0],0)

    def test_page_cursor(self):
        p={"id":7,"first_name":"First","last_name":"Last"}
        r=self.page(Sport.NBA,Resource.PLAYERS,[p],{"next_cursor":42})
        self.assertEqual(r.next_cursor,42)
        with self.assertRaises(ValueError):
            self.page(Sport.NBA,Resource.PLAYERS,[p],{"next_cursor":42},cursor=42)
        with self.assertRaises(ValueError):
            self.page(Sport.NBA,Resource.PLAYERS,[p,p])

    def test_teams_envelope(self):
        with self.assertRaises(ValueError):
            import_page(self.s,Sport.NBA,Resource.TEAMS,b'{"data":[],"data":[]}',NOW)
        with self.assertRaises(ValueError):
            self.page(Sport.NBA,Resource.TEAMS,[],{"next_cursor":2})
