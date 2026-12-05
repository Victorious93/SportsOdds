import json
import unittest
from decimal import Decimal
from urllib.parse import urlsplit, parse_qs

from sportsodds.balldontlie import Resource, reference_request, stats_request, parse_page, normalize_stats
from sportsodds.history import Sport

class BDLTests(unittest.TestCase):
    def test_reference_paths(self):
        for sport,prefix in ((Sport.NBA,"/v1"),(Sport.NFL,"/nfl/v1"),(Sport.MLB,"/mlb/v1")):
            self.assertEqual(urlsplit(reference_request(sport,Resource.TEAMS).url).path,prefix+"/teams")
            req=reference_request(sport,Resource.GAMES,season=2026)
            self.assertEqual(urlsplit(req.url).path,prefix+"/games")
            self.assertEqual(parse_qs(urlsplit(req.url).query)["seasons[]"],["2026"])
            self.assertIsNone(req.credential)
        with self.assertRaises(ValueError):
            reference_request(Sport.NBA,Resource.STATS)

    def test_stats_filters(self):
        req=stats_request(Sport.MLB,7,(10,11),2026,cursor=88)
        self.assertEqual(urlsplit(req.url).path,"/mlb/v1/stats")
        self.assertEqual(parse_qs(urlsplit(req.url).query),
            {"per_page":["100"],"player_ids[]":["7"],"seasons[]":["2026"],
             "game_ids[]":["10","11"],"cursor":["88"]})
        for games in ((),tuple(range(1,17)),(1,1),(True,)):
            with self.assertRaises(ValueError):
                stats_request(Sport.NBA,7,games,2026)

    def fixture(self, sport, value, metric):
        row={"player":{"id":7},metric:value}
        if sport is Sport.MLB:
            row["game_id"]=10
        else:
            row["game"]={"id":10,"season":2026,"status_state":"final"}
        return row

    def encode(self, rows, meta=None):
        return json.dumps({"data":rows,"meta":{} if meta is None else meta}).encode()

    def test_normalization_all_sports(self):
        for sport,metric in ((Sport.NBA,"pts"),(Sport.NFL,"passing_yards"),(Sport.MLB,"p_k")):
            row=self.fixture(sport,4,metric)
            rows,cursor=normalize_stats(self.encode([row],{"next_cursor":22}),sport,7,(10,),metric,2026)
            self.assertEqual(rows,[(f"bdl:{sport.value.lower()}:7",f"bdl:{sport.value.lower()}:10",metric,Decimal(4))])
            self.assertEqual(cursor,22)

    def test_null_not_zero(self):
        for value in (None,0):
            row=self.fixture(Sport.MLB,value,"p_k")
            rows,_=normalize_stats(self.encode([row]),Sport.MLB,7,(10,),"p_k",2026)
            self.assertEqual(rows[0][-1],None if value is None else Decimal(0))

    def test_invalid_or_duplicate_rows(self):
        row=self.fixture(Sport.NBA,5,"pts")
        for rows in ([row,row],[dict(row,player={"id":99})],
                     [dict(row,game={"id":10,"season":2026,"status_state":"in_progress"})],
                     [dict(row,game={"id":10,"season":2025,"status_state":"final"})],
                     [dict(row,pts=True)],[dict(row,pts="5")]):
            with self.assertRaises(ValueError):
                normalize_stats(self.encode(rows),Sport.NBA,7,(10,),"pts",2026)
        with self.assertRaises(ValueError):
            normalize_stats(self.encode([row]),Sport.NBA,7,(11,),"pts",2026)

    def test_page_validation(self):
        for body in (b'{"data":[]}',b'{"data":[],"meta":{"next_cursor":true}}',
                     b'{"data":[],"data":[],"meta":{}}',b'{"data":[NaN],"meta":{}}'):
            with self.assertRaises(ValueError):
                parse_page(body)
        self.assertIsNone(parse_page(b'{"data":[],"meta":{}}').next_cursor)
