from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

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

    def test_explicit_slate_day_stays_pinned_when_server_crosses_local_midnight(self):
        with TestClient(create_app(
            self.path, self.token,
            clock=lambda: datetime(2026, 1, 2, 5, 0, tzinfo=timezone.utc),
        )) as after_midnight:
            zone = {"zone": "America/New_York"}
            default = after_midnight.get("/v1/games", headers=self.headers, params=zone)
            pinned = after_midnight.get(
                "/v1/games", headers=self.headers, params={**zone, "day": "2026-01-01"},
            )
        self.assertEqual(default.status_code, 200)
        self.assertEqual(default.json()["date"], "2026-01-02")
        self.assertEqual(default.json()["games"], [])
        self.assertEqual(pinned.status_code, 200)
        self.assertEqual(pinned.json()["date"], "2026-01-01")
        self.assertEqual(pinned.json()["timezone"], "America/New_York")
        self.assertEqual([game["game_id"] for game in pinned.json()["games"]], ["g1"])

    def test_malformed_selected_schedule_timestamp_does_not_return_a_slate(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE games SET scheduled_at = ? WHERE game_id = 'g1'",
                       ("2026-01-02T01:00:00.0000001+00:00",))
        before = self.path.read_bytes()
        slate = self.client.get("/v1/games", headers=self.headers)
        self.assertEqual(slate.status_code, 503)
        self.assertEqual(slate.headers["Cache-Control"], "no-store")
        self.assertNotIn("scheduled_at", slate.text)
        self.assertNotIn("0000001", slate.text)
        self.assertEqual(self.path.read_bytes(), before)

    def test_invalid_selected_schedule_labels_fail_closed(self):
        for table, column, key, entry, value in (
            ("teams", "name", "team_id", "A", b"\xff"),
            ("teams", "name", "team_id", "A", " "),
            ("teams", "name", "team_id", "A", "fixture\nlabel"),
            ("teams", "name", "team_id", "A", "x" * 201),
            ("games", "season", "game_id", "g1", " "),
        ):
            with self.subTest(table=table, value=value):
                with closing(sqlite3.connect(self.path)) as db, db:
                    original, = db.execute(
                        f"SELECT {column} FROM {table} WHERE {key} = ?", (entry,)
                    ).fetchone()
                    db.execute(f"UPDATE {table} SET {column} = ? WHERE {key} = ?", (value, entry))
                before = self.path.read_bytes()
                try:
                    response = self.client.get("/v1/games", headers=self.headers)
                    self.assertEqual(response.status_code, 503, response.text)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertEqual(response.json(), {"detail": "Stored schedule unavailable"})
                    self.assertEqual(self.path.read_bytes(), before)
                finally:
                    with closing(sqlite3.connect(self.path)) as db, db:
                        db.execute(f"UPDATE {table} SET {column} = ? WHERE {key} = ?",
                                   (original, entry))

    def test_schedule_preserves_printable_international_team_name(self):
        name = "São Paulo 東京"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE teams SET name = ? WHERE team_id = ?", (name, "A"))
        response = self.client.get("/v1/games", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["games"][0]["away_team"], name)

    def test_schedule_wire_types_and_unicode_label_at_character_limit(self):
        # Printable supplementary characters count once even though Android
        # represents each of them as a pair of UTF-16 code units.
        team = "𠀀" * 200
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE teams SET name = ? WHERE team_id = 'A'", (team,))
        response = self.client.get("/v1/games", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertIs(result["truncated"], False)
        game = result["games"][0]
        for key in ("game_id", "sport", "starts_at", "home_team", "away_team"):
            self.assertIsInstance(game[key], str)
        self.assertEqual(game["away_team"], team)

    def test_no_hidden_demo_or_path_leak(self):
        r = self.client.get("/v1/games?sport=MLB", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["games"], [])
        self.path.unlink()
        r = self.client.get("/v1/games", headers=self.headers)
        self.assertEqual(r.status_code, 503)
        self.assertNotIn(self.path.name, r.text)

    def test_missing_team_does_not_turn_a_stored_game_into_an_empty_slate(self):
        with closing(sqlite3.connect(self.path)) as legacy, legacy:
            legacy.execute("PRAGMA foreign_keys = OFF")
            legacy.execute("DELETE FROM teams WHERE team_id = ?", ("A",))
        before = self.path.read_bytes()
        result = self.client.get("/v1/games?sport=NBA", headers=self.headers)
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.headers.get("Cache-Control"), "no-store")
        self.assertEqual(result.json(), {"detail": "Stored schedule unavailable"})
        empty = self.client.get("/v1/games?sport=MLB", headers=self.headers)
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.json()["games"], [])
        self.assertEqual(self.path.read_bytes(), before)

    def test_missing_team_in_lookahead_does_not_hide_a_truncated_schedule(self):
        db = Store(self.path)
        try:
            db.add_team("B", Sport.NBA, "Other Team")
            db.add_game("g0", Sport.NBA, "2026", self.clock(), "H", "B")
        finally:
            db.close()
        with closing(sqlite3.connect(self.path)) as legacy, legacy:
            legacy.execute("PRAGMA foreign_keys = OFF")
            legacy.execute("DELETE FROM teams WHERE team_id = ?", ("A",))
        result = self.client.get("/v1/games?limit=1", headers=self.headers)
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json(), {"detail": "Stored schedule unavailable"})

    def test_query_validation_and_no_write_route(self):
        for url, code in [("/v1/games?day=2020-01-01", 400),
                          ("/v1/games?zone=../UTC", 400),
                          ("/v1/games?sport=XXX", 422),
                          ("/openapi.json", 404)]:
            self.assertEqual(self.client.get(url, headers=self.headers).status_code, code)
        self.assertEqual(self.client.post("/v1/games", headers=self.headers).status_code, 405)

    def test_schedule_errors_do_not_echo_invalid_filters_or_allow_caching(self):
        for query, status in (("sport=ExampleLeague", 422), ("day=2020-01-01", 400),
                              ("zone=UnknownZone", 400), ("limit=tooMany", 422)):
            with self.subTest(query=query):
                result = self.client.get("/v1/games?" + query, headers=self.headers)
                self.assertEqual(result.status_code, status)
                self.assertEqual(result.headers.get("Cache-Control"), "no-store")
                self.assertNotIn(query.split("=")[1], result.text)
                self.assertNotIn("games", result.json())

    def test_explicit_schedule_date_requires_calendar_date_not_timestamp(self):
        zone = "America/New_York"
        good_day = "2026-01-01"
        response = self.client.get("/v1/games", headers=self.headers,
                                   params={"zone": zone, "day": good_day})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["date"], good_day)
        midnight_epoch = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
        for wrong in (str(midnight_epoch), f"{good_day}T00:00:00Z"):
            with self.subTest(value=wrong):
                response = self.client.get("/v1/games", headers=self.headers,
                                           params={"zone": zone, "day": wrong})
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.headers.get("Cache-Control"), "no-store")
                self.assertEqual(response.json(), {"detail": "Invalid stored-data request"})

    def test_schedule_rejects_unknown_and_repeated_filters(self):
        for query in ("league=MLB", "sport=MLB&sport=NBA", "limit=1&limit=1"):
            with self.subTest(query=query):
                result = self.client.get("/v1/games?" + query, headers=self.headers)
                self.assertEqual(result.status_code, 400)
                self.assertEqual(result.headers["Cache-Control"], "no-store")
                self.assertNotIn("games", result.json())


    def test_chat_is_opt_in_and_remains_owner_only(self):
        route = "/v1/research-chat"
        question = {"question": "NBA games today"}
        self.assertEqual(self.client.post(route, headers=self.headers, json=question).status_code, 404)
        with TestClient(create_app(self.path, self.token, clock=self.clock, research_chat_enabled=True)) as client:
            self.assertEqual(client.post(route, content=b"x" * 5000).status_code, 401)
            self.assertEqual(client.post(route, headers=list(self.headers.items()) * 2, json=question).status_code, 401)
            self.assertEqual(client.get(route, headers=self.headers).status_code, 405)
            before = self.path.read_bytes()
            answer = client.post(route, headers=self.headers, json=question)
            self.assertEqual(answer.status_code, 200)
            self.assertEqual(answer.headers["Cache-Control"], "no-store")
            body = answer.json()
            self.assertEqual(body["mode"], "stored_evidence")
            self.assertEqual(body["responder"], "deterministic")
            self.assertFalse(body["live_verified"])
            self.assertTrue(body["grounded"])
            self.assertIn("Away at Home (g1)", body["text"])
            self.assertEqual(body["citations"], [{"source": "stored_schedule", "day": "2026-01-02"}])
            self.assertEqual(self.path.read_bytes(), before)

    def test_chat_does_not_return_a_partial_league_answer(self):
        with TestClient(create_app(self.path, self.token, clock=self.clock, research_chat_enabled=True)) as client:
            before = self.path.read_bytes()
            result = client.post("/v1/research-chat", headers=self.headers,
                                 json={"question": "NBA and NFL games today"})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.headers["Cache-Control"], "no-store")
            answer = result.json()
            self.assertFalse(answer["grounded"])
            self.assertEqual(answer["tool_calls"], 0)
            self.assertEqual(answer["citations"], [])
            self.assertIn("one league or all leagues", answer["text"])
            self.assertEqual(self.path.read_bytes(), before)

    def test_chat_clarifies_multiple_dates_without_showing_a_partial_slate(self):
        with TestClient(create_app(self.path, self.token, clock=self.clock, research_chat_enabled=True)) as client:
            result = client.post("/v1/research-chat", headers=self.headers,
                                 json={"question": "NBA games today and tomorrow"})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.headers["Cache-Control"], "no-store")
            answer = result.json()
            self.assertFalse(answer["grounded"])
            self.assertEqual(answer["tool_calls"], 0)
            self.assertEqual(answer["citations"], [])
            self.assertIn("one day", answer["text"])
            self.assertNotIn("g1", answer["text"])

    def test_chat_asks_for_an_exact_date_instead_of_answering_for_today(self):
        with TestClient(create_app(self.path, self.token, clock=self.clock, research_chat_enabled=True)) as client:
            reply = client.post("/v1/research-chat", headers=self.headers, json={"question": "NBA games next Friday"})
        self.assertEqual(reply.status_code, 200)
        answer = reply.json()
        self.assertEqual(answer["tool_calls"], 0)
        self.assertEqual(answer["citations"], [])
        self.assertIn("YYYY-MM-DD", answer["text"])

    def test_chat_validation_refuses_unknown_duplicate_and_oversized_requests(self):
        secret = "SENTINEL-QUESTION-DO-NOT-REFLECT"
        packets = (
            ("", "application/json", ('{"question":"%s","scope":"another-owner"}' % secret).encode(), 422),
            ("", "application/json", ('{"question":"%s","question":"NBA games today"}' % secret).encode(), 422),
            ("", "application/json", b'{"question":42}', 422),
            ("", "application/json", b'{"question":"\\ud800"}', 422),
            ("", "application/json", b"[" * 1100 + b"0" + b"]" * 1100, 422),
            ("", "application/json", b'{"question":"  "}', 422),
            ("", "application/json", b'{"question":"' + b'x' * 501 + b'"}', 422),
            ("", "application/json", secret.encode() * 250, 413),
            ("", "text/plain", secret.encode(), 415),
            ("?question=" + secret, "application/json", b'{"question":"NBA games today"}', 400),
        )
        with TestClient(create_app(self.path, self.token, clock=self.clock, research_chat_enabled=True)) as client:
            for query, media_type, body, status in packets:
                with self.subTest(status=status, size=len(body)):
                    result = client.post("/v1/research-chat" + query, content=body,
                                         headers={**self.headers, "Content-Type": media_type})
                    self.assertEqual(result.status_code, status)
                    self.assertEqual(result.headers["Cache-Control"], "no-store")
                    self.assertNotIn(secret, result.text)

    def test_chat_honors_live_owner_revocation_and_never_actuates_a_wager(self):
        self.set_file_token(self.token)
        with TestClient(create_app(self.path, token_file=self.token_file(), clock=self.clock,
                                   research_chat_enabled=True)) as client:
            route = "/v1/research-chat"
            refused = client.post(route, headers=self.headers, json={"question": "Place a bet for me"})
            self.assertEqual(refused.status_code, 200)
            self.assertEqual(refused.headers["Cache-Control"], "no-store")
            self.assertEqual(refused.json()["refused"], "out_of_scope")
            self.assertEqual(refused.json()["tool_calls"], 0)
            self.token_file().unlink()
            revoked = client.post(route, headers=self.headers, json={"question": "games today"})
            self.assertEqual(revoked.status_code, 401)
            self.assertEqual(revoked.headers["Cache-Control"], "no-store")

    def test_fails_startup_without_token(self):
        with self.assertRaises(ValueError):
            create_app(self.path, "")

    def token_file(self):
        return self.path.with_name("owner-token")

    def set_file_token(self, token, *, mode=0o600):
        replacement = self.path.with_name("replacement")
        replacement.touch(mode=mode)
        replacement.write_text(token, encoding="ascii")
        replacement.chmod(mode)
        replacement.replace(self.token_file())

    def test_token_file_rotation_and_removal_take_effect_on_next_request(self):
        self.set_file_token(self.token + "\n")
        client = TestClient(create_app(self.path, token_file=self.token_file(), clock=self.clock))
        self.assertEqual(client.get("/v1/games", headers=self.headers).status_code, 200)
        new_token = "b" * 64
        new_headers = {"Authorization": f"Bearer {new_token}"}
        self.set_file_token(new_token)
        self.assertEqual(client.get("/v1/games", headers=self.headers).status_code, 401)
        self.assertEqual(client.get("/v1/games", headers=new_headers).status_code, 200)
        self.token_file().unlink()
        for url in ("/v1/games", "/v1/research", "/v1/research/g1"):
            response = client.get(url, headers=new_headers)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertNotIn(self.token_file().name, response.text)

    def test_inflight_lookup_errors_are_withheld_after_file_token_revocation(self):
        from sportsodds.mobile_research import ResearchNotFound, ResearchUnavailable
        from sportsodds.mobile_schedule import ScheduleUnavailable

        cases = (
            ("/v1/games", "read_schedule", ScheduleUnavailable, 503),
            ("/v1/research", "list_registered_research", ResearchUnavailable, 503),
            ("/v1/research/g1", "read_research", ResearchNotFound, 404),
            ("/v1/research/g1", "read_research", ResearchUnavailable, 503),
        )
        with TestClient(create_app(self.path, token_file=self.token_file(), clock=self.clock)) as client:
            for route, target, error, status in cases:
                with self.subTest(route=route, status=status):
                    self.set_file_token(self.token)
                    with patch("sportsodds.mobile_api." + target, side_effect=error):
                        self.assertEqual(client.get(route, headers=self.headers).status_code, status)

                    def revoke_then_refuse(*_args, **_kwargs):
                        self.token_file().unlink()
                        raise error("private synthetic lookup detail")

                    with patch("sportsodds.mobile_api." + target, side_effect=revoke_then_refuse) as lookup:
                        response = client.get(route, headers=self.headers)
                    lookup.assert_called_once()
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")
                    self.assertEqual(response.json(), {"detail": "Authentication required"})

    def test_inflight_success_is_withheld_if_file_token_is_rotated_or_removed(self):
        sentinel = "PRIVATE-SYNTHETIC-RESULT"
        replacement = "b" * 64

        class Answer:
            refused = None

            def to_dict(self):
                return {"text": sentinel}

        cases = (
            ("GET", "/v1/games", "read_schedule", {"data": sentinel}),
            ("GET", "/v1/research", "list_registered_research", {"data": sentinel}),
            ("GET", "/v1/research/g1", "read_research", {"data": sentinel}),
            ("POST", "/v1/research-chat", "ResearchChat.ask", Answer()),
        )
        with TestClient(create_app(self.path, token_file=self.token_file(), clock=self.clock,
                                   research_chat_enabled=True)) as client:
            for method, route, target, result in cases:
                for rotate in (False, True):
                    with self.subTest(route=route, rotate=rotate):
                        self.set_file_token(self.token)
                        payload = {"json": {"question": "games today"}} if method == "POST" else {}

                        def change_token(*_args, **_kwargs):
                            if rotate:
                                self.set_file_token(replacement)
                            else:
                                self.token_file().unlink()
                            return result

                        with patch("sportsodds.mobile_api." + target, side_effect=change_token) as read:
                            denied = client.request(method, route, headers=self.headers, **payload)
                        read.assert_called_once()
                        self.assertEqual(denied.status_code, 401)
                        self.assertEqual(denied.headers["Cache-Control"], "no-store")
                        self.assertEqual(denied.headers["WWW-Authenticate"], "Bearer")
                        self.assertNotIn(sentinel, denied.text)

                        self.set_file_token(replacement)
                        with patch("sportsodds.mobile_api." + target, return_value=result):
                            allowed = client.request(method, route, **payload,
                                                     headers={"Authorization": f"Bearer {replacement}"})
                        self.assertEqual(allowed.status_code, 200)
                        self.assertIn(sentinel, allowed.text)

    def test_token_file_invalid_or_unprivate_state_is_not_accepted(self):
        client = TestClient(create_app(self.path, token_file=self.token_file(), clock=self.clock))
        for value, mode in ((self.token, 0o644), (self.token + "\n\n", 0o600), ("a" * 1024, 0o600)):
            with self.subTest(mode=mode, length=len(value)):
                self.set_file_token(value, mode=mode)
                self.assertEqual(client.get("/v1/games", headers=self.headers).status_code, 401)
        actual = self.path.with_name("other-token")
        self.set_file_token(self.token)
        self.token_file().replace(actual)
        self.token_file().symlink_to(actual)
        self.assertEqual(client.get("/v1/games", headers=self.headers).status_code, 401)

    def test_token_file_cannot_fall_back_to_static_token(self):
        with self.assertRaisesRegex(ValueError, "either"):
            create_app(self.path, self.token, token_file=self.token_file())
