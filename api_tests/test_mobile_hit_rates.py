from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sportsodds.history import Sport
from sportsodds.mobile_api import create_app
from sportsodds.precision import MAX_LINE_AGE
from sportsodds.store import Store

START = datetime(2026, 12, 2, 0, tzinfo=timezone.utc)
AS_OF = START - timedelta(hours=1)
H = timedelta(hours=1)
ROUTE = "/v1/hit-rates"
QUERY = {"game_id": "gT", "player_id": "P1", "metric": "pts", "direction": "over"}


class MobileHitRateApiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "private.sqlite"
        self.token = "b" * 43
        self.headers = {"Authorization": f"Bearer {self.token}"}
        s = Store(self.path)
        try:
            for team in ("LAL", "BOS", "NYK"):
                s.add_team(team, Sport.NBA, team)
            s.add_player("P1", Sport.NBA, "P1")
            for i in range(6):
                s.add_game(f"h{i}", Sport.NBA, "2026-27", START - timedelta(days=i + 1), "LAL",
                           "BOS" if i % 2 == 0 else "NYK")
            s.add_game("gT", Sport.NBA, "2026-27", START, "BOS", "LAL")
            values = {"h0": 25, "h1": 18, "h2": 30, "h3": 20, "h4": 15, "h5": 22}
            s.record_fetch("prov", "box", AS_OF - 48 * H,
                           [("P1", g, "pts", D(v)) for g, v in values.items()])
            s.record_participations("prov", "roster", AS_OF - 48 * H,
                                    [("P1", g, "LAL") for g in (*values, "gT")])
            self.line_at = AS_OF - timedelta(minutes=15)
            s.record_lines("prov", "lines", self.line_at, [("P1", "gT", "pts", D("21.5"))])
        finally:
            s.close()

    def client(self, now=AS_OF, **kwargs):
        if "token_file" not in kwargs:
            kwargs["token"] = self.token
        return TestClient(create_app(self.path, clock=lambda: now, **kwargs))

    def assert_private(self, response):
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_returns_descriptive_counts_for_the_owner(self):
        with self.client() as client:
            r = client.get(ROUTE, headers=self.headers, params=QUERY)
        self.assertEqual(r.status_code, 200)
        self.assert_private(r)
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        body = r.json()
        self.assertEqual((body["game_id"], body["player_id"], body["line"]), ("gT", "P1", "21.5"))
        self.assertEqual(body["rates"][0]["text"], "L5: 2 of 5")
        self.assertEqual(body["opponent"], "BOS")
        self.assertFalse(body["participation_coverage_verified"])
        self.assertTrue(body["source_fetch_ids"])

    def test_requires_the_owner_token(self):
        with self.client() as client:
            for headers in (None, {"Authorization": "Bearer " + "c" * 43},
                            list(self.headers.items()) * 2):
                with self.subTest(headers=headers):
                    r = client.get(ROUTE, headers=headers, params=QUERY)
                    self.assertEqual(r.status_code, 401)
                    self.assertNotIn("21.5", r.text)

    def test_refuses_missing_extra_duplicate_and_invalid_parameters(self):
        cases = [
            {k: v for k, v in QUERY.items() if k != "metric"},
            {**QUERY, "as_of": "2026-01-01T00:00:00Z"},
            {**QUERY, "direction": "sideways"},
            {**QUERY, "metric": "Points!"},
            {**QUERY, "game_id": ""},
            {**QUERY, "player_id": "x" * 129},
        ]
        with self.client() as client:
            for params in cases:
                with self.subTest(params=params):
                    r = client.get(ROUTE, headers=self.headers, params=params)
                    self.assertEqual(r.status_code, 400)
                    self.assertEqual(r.json(), {"detail": "Invalid hit-rate query"})
                    self.assert_private(r)
            duplicate = list(QUERY.items()) + [("metric", "reb")]
            r = client.get(ROUTE, headers=self.headers, params=duplicate)
            self.assertEqual(r.status_code, 400)

    def test_unknown_and_started_games_are_refused_without_counts(self):
        with self.client() as client:
            missing = client.get(ROUTE, headers=self.headers, params={**QUERY, "game_id": "gX"})
        with self.client(now=START) as client:
            started = client.get(ROUTE, headers=self.headers, params=QUERY)
        self.assertEqual((missing.status_code, missing.json()["detail"]), (404, "No stored game"))
        self.assertEqual((started.status_code, started.json()["detail"]),
                         (409, "Hit rates are pre-game only"))
        for r in (missing, started):
            self.assert_private(r)
            self.assertNotIn("rates", r.json())

    def test_stale_line_withholds_counts(self):
        with self.client(now=self.line_at + MAX_LINE_AGE + timedelta(microseconds=1)) as client:
            r = client.get(ROUTE, headers=self.headers, params=QUERY)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual((body["line"], body["rates"]), (None, []))
        self.assertIn("stored line outside the freshness window", body["notes"])
        self.assertNotIn("21.5", r.text)

    def test_unreadable_store_is_unavailable(self):
        self.path.write_bytes(b"not a database")
        with self.client() as client:
            r = client.get(ROUTE, headers=self.headers, params=QUERY)
        self.assertEqual((r.status_code, r.json()["detail"]), (503, "Stored hit rates unavailable"))
        self.assert_private(r)

    def test_file_token_revoked_during_lookup_withholds_the_result(self):
        token_file = self.path.with_name("owner-token")
        token_file.touch(mode=0o600)
        token_file.write_text(self.token, encoding="ascii")
        from sportsodds import research_chat
        real_call = research_chat.ToolGateway.call

        def revoke_then_answer(gateway, call):
            token_file.unlink()
            return real_call(gateway, call)

        with self.client(token_file=token_file) as client:
            self.assertEqual(client.get(ROUTE, headers=self.headers, params=QUERY).status_code, 200)
            with patch.object(research_chat.ToolGateway, "call", revoke_then_answer):
                r = client.get(ROUTE, headers=self.headers, params=QUERY)
        self.assertEqual(r.status_code, 401)
        self.assert_private(r)
        self.assertNotIn("21.5", r.text)


if __name__ == "__main__":
    unittest.main()
