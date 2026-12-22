from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from sportsodds.history import Sport
from sportsodds.mobile_api import create_app
from sportsodds.store import ODDS_API_PROVIDER_ID, Store

START = datetime(2026, 12, 13, 21, 25, tzinfo=timezone.utc)
AS_OF = START - timedelta(minutes=20)
ROUTE = "/v1/lines"


class MobileLinesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "private.sqlite"
        self.token = "c" * 43
        self.headers = {"Authorization": f"Bearer {self.token}"}
        s = Store(self.path)

        def lines(ref, at, row, observed):
            s.record_lines(ODDS_API_PROVIDER_ID, ref, at, [row], observed_at={row[:3]: observed})
        try:
            for team in ("KC", "PHI"):
                s.add_team(team, Sport.NFL, team)
            s.add_player("P1", Sport.NFL, "Test Passer")
            s.add_player("P2", Sport.NFL, "Test Catcher")
            s.add_game("g1", Sport.NFL, "2026", START, "KC", "PHI")
            # An older and a newer capture for P1 passing yards; the newer one wins.
            lines("odds#1", AS_OF - timedelta(hours=3), ("P1", "g1", "passing_yards", D("240.5")), AS_OF - timedelta(hours=3))
            lines("odds#2", AS_OF - timedelta(minutes=5), ("P1", "g1", "passing_yards", D("245.5")), AS_OF - timedelta(minutes=10))
            lines("odds#3", AS_OF - timedelta(hours=2), ("P2", "g1", "receptions", D("5.5")), AS_OF - timedelta(hours=2))
            # Known only after as_of: never shown.
            lines("odds#4", AS_OF + timedelta(minutes=1), ("P2", "g1", "receptions", D("6.5")), AS_OF + timedelta(minutes=1))
        finally:
            s.close()

    def client(self, now=AS_OF):
        return TestClient(create_app(self.path, self.token, clock=lambda: now))

    def test_route(self):
        with self.client() as client:
            r = client.get(ROUTE, headers=self.headers, params={"game_id": "g1"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        body = r.json()
        self.assertEqual(body["game_id"], "g1")
        self.assertEqual([l["line"] for l in body["lines"]], ["5.5", "245.5"])

    def test_refusals(self):
        with self.client() as client:
            self.assertEqual(client.get(ROUTE, params={"game_id": "g1"}).status_code, 401)
            for params in ({}, {"game_id": "g1", "x": "1"}, {"game_id": "../g1"}):
                self.assertEqual(client.get(ROUTE, headers=self.headers,
                                            params=params).status_code, 400)
            self.assertEqual(client.get(ROUTE, headers=self.headers,
                                        params={"game_id": "nope"}).status_code, 404)
        with self.client(now=START) as client:
            self.assertEqual(client.get(ROUTE, headers=self.headers,
                                        params={"game_id": "g1"}).status_code, 409)


if __name__ == "__main__":
    unittest.main()
