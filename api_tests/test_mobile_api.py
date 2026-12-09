from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from sportsodds.history import Sport
from sportsodds.mobile_api import create_app
from sportsodds.store import Store


class MobileApiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "private.sqlite"
        self.token = "a" * 43
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.clock = lambda: datetime(2026, 1, 2, 1, 0, tzinfo=timezone.utc)
        db = Store(self.path)
        try:
            db.add_team("H", Sport.NBA, "Home")
            db.add_team("A", Sport.NBA, "Away")
            db.add_game("g1", Sport.NBA, "2026", self.clock(), "H", "A")
        finally:
            db.close()
        self.client = TestClient(create_app(self.path, self.token, clock=self.clock))

    def test_requires_single_correct_header(self):
        for headers in (None, {"Authorization": "Bearer bad"},
                        list(self.headers.items()) * 2):
            with self.subTest(headers=headers):
                r = self.client.get("/v1/games", headers=headers)
                self.assertEqual(r.status_code, 401)
                self.assertEqual(r.headers["WWW-Authenticate"], "Bearer")

    def test_slate_uses_request_timezone_and_no_store(self):
        r = self.client.get("/v1/games?zone=America/New_York", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        body = r.json()
        self.assertEqual(body["date"], "2026-01-01")
        self.assertEqual(body["games"][0]["game_id"], "g1")
        self.assertFalse(body["freshness_verified"])

    def test_no_hidden_demo_or_path_leak(self):
        r = self.client.get("/v1/games?sport=MLB", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["games"], [])
        self.path.unlink()
        r = self.client.get("/v1/games", headers=self.headers)
        self.assertEqual(r.status_code, 503)
        self.assertNotIn(self.path.name, r.text)

    def test_query_validation_and_no_write_route(self):
        for url, code in [("/v1/games?day=2020-01-01", 400),
                          ("/v1/games?zone=../UTC", 400),
                          ("/v1/games?sport=XXX", 422),
                          ("/openapi.json", 404)]:
            self.assertEqual(self.client.get(url, headers=self.headers).status_code, code)
        self.assertEqual(self.client.post("/v1/games", headers=self.headers).status_code, 405)

    def test_schedule_rejects_unknown_and_repeated_filters(self):
        for query in ("league=MLB", "sport=MLB&sport=NBA", "limit=1&limit=1"):
            with self.subTest(query=query):
                result = self.client.get("/v1/games?" + query, headers=self.headers)
                self.assertEqual(result.status_code, 400)
                self.assertEqual(result.headers["Cache-Control"], "no-store")
                self.assertNotIn("games", result.json())

    def test_fails_startup_without_token(self):
        with self.assertRaises(ValueError):
            create_app(self.path, "")
