"""Offline tests for local model adapters. Only loopback sockets, no real models."""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest

from sportsodds.model_adapters import (MAX_RESPONSE_BYTES, LocalModelAdapter, ModelUnavailable,
                                       http_post, json_schema, validate_endpoint)
from sportsodds.history import Sport
from sportsodds.mobile_schedule import ScheduleDay, ScheduledGame
from sportsodds.research_chat import (TOOLS, ChatSources, Message, ModelProfile, ResearchChat,
                                      ToolGateway)

OLLAMA = ModelProfile("ollama", "llama3.1:8b", enabled=True)
LLAMA_CPP = ModelProfile("llama_cpp", "qwen2.5-7b-instruct", enabled=True)
NOW = datetime(2026, 3, 8, 17, 0, tzinfo=timezone.utc)


class RecordingPoster:
    def __init__(self, *replies):
        self.replies = [json.dumps(r).encode() if not isinstance(r, bytes) else r
                        for r in replies]
        self.requests = []

    def __call__(self, url, body, timeout):
        self.requests.append((url, json.loads(body), timeout))
        return self.replies.pop(0)


REPORT = {"game_id": "nba-2026-0308-1", "as_of": "2026-03-08T16:00:00+00:00",
          "player_id": "p1", "sport": "NBA", "direction": "over", "line": "21.5", "metric": "points",
          "guided_answers": {"decision": "Met the research rule at the stored cutoff: 14 hits in 15 eligible games."},
          "provenance": {"line_and_stat_fetch_ids": [7]}}


def _schedule(db, day, zone, *, sport=None, limit=100):
    game = ScheduledGame("nba-2026-0308-1", Sport.NBA, "2026",
                         datetime(2026, 3, 8, 23, 0, tzinfo=timezone.utc), "Home", "Away")
    return ScheduleDay(day, zone, (game,), False)


def _index(catalog, now, *, archive_path=None):
    return {"reports": [{"game_id": REPORT["game_id"], "sport": "NBA", "cutoff": REPORT["as_of"]}]}


def _report(db, catalog, game_id, now, *, archive_path=None):
    return REPORT


def gateway():
    return ToolGateway(ChatSources("db", "cat", "arc", "UTC", clock=lambda: NOW),
                       schedule_reader=_schedule, index_reader=_index, report_reader=_report)


class EndpointTests(unittest.TestCase):
    def test_accepted_origins(self):
        self.assertEqual(validate_endpoint("http://127.0.0.1:11434"), "http://127.0.0.1:11434")
        self.assertEqual(validate_endpoint("http://localhost:8080/"), "http://localhost:8080")
        self.assertEqual(validate_endpoint("http://[::1]:8080"), "http://[::1]:8080")
        self.assertEqual(validate_endpoint("https://victorlinux.lan:8443"),
                         "https://victorlinux.lan:8443")

    def test_refused_origins(self):
        for bad in ("http://192.168.1.20:11434", "http://example.com", "ftp://127.0.0.1",
                    "http://user:pw@127.0.0.1:11434", "http://127.0.0.1:11434/api/chat",
                    "http://127.0.0.1:11434?x=1", "http://127.0.0.1:99999", "127.0.0.1:11434",
                    "", None, "https://" + "a" * 250):
            with self.assertRaises(ValueError, msg=bad):
                validate_endpoint(bad)

    def test_only_local_enabled_profiles(self):
        poster = RecordingPoster()
        for profile in (ModelProfile("ollama", "m"),  # disabled
                        ModelProfile("openai", "gpt", enabled=True, cloud_allowed=True),
                        ModelProfile("anthropic", "m", enabled=True, cloud_allowed=True)):
            with self.assertRaises(ValueError, msg=profile):
                LocalModelAdapter(profile, "http://127.0.0.1:11434", post=poster)
        for timeout in (0, -1, 301, True, "30"):
            with self.assertRaises(ValueError):
                LocalModelAdapter(OLLAMA, "http://127.0.0.1:11434", timeout=timeout, post=poster)

    def test_tool_schema_matches_contract(self):
        schemas = {s["function"]["name"]: s["function"]["parameters"] for s in json_schema(TOOLS)}
        self.assertEqual(set(schemas), set(TOOLS))
        self.assertEqual(schemas["stored_report"]["required"], ["game_id"])
        self.assertEqual(schemas["stored_schedule"]["properties"]["sport"]["enum"],
                         ["NBA", "NFL", "MLB"])
        self.assertFalse(schemas["stored_report_index"]["additionalProperties"])


class OllamaTests(unittest.TestCase):
    def test_full_loop_with_tool_call(self):
        poster = RecordingPoster(
            {"message": {"role": "assistant", "content": "",
                         "tool_calls": [{"function": {"name": "stored_report",
                                                      "arguments": {"game_id": REPORT["game_id"]}}}]}},
            {"message": {"role": "assistant", "content": "It met the rule: 14 of 15."}})
        adapter = LocalModelAdapter(OLLAMA, "http://127.0.0.1:11434", post=poster)
        answer = ResearchChat(gateway(), adapter, profile=OLLAMA).ask("How did p1 do?")
        self.assertIn("14 hits in 15 eligible games", answer.text)
        self.assertNotIn("It met the rule: 14 of 15.", answer.text)
        self.assertTrue(answer.grounded)
        url, first, timeout = poster.requests[0]
        self.assertEqual(url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual((first["model"], first["stream"], first["options"]["temperature"]),
                         ("llama3.1:8b", False, 0))
        self.assertEqual(timeout, 120.0)
        second = poster.requests[1][1]["messages"]
        self.assertEqual([m["role"] for m in second], ["system", "user", "assistant", "tool"])
        self.assertEqual(second[2]["tool_calls"][0]["function"]["arguments"],
                         {"game_id": REPORT["game_id"]})
        self.assertEqual(second[3]["tool_name"], "stored_report")

    def test_malformed_replies_fail_closed(self):
        for reply in (b"not json", [], {"message": "hi"}, {"message": {"content": 3}},
                      {"message": {"tool_calls": "x"}},
                      {"message": {"tool_calls": [{"function": {"name": 1}}]}},
                      {"message": {"tool_calls": [{"function": {"name": "stored_report",
                                                                "arguments": ["x"]}}]}},
                      {"message": {"tool_calls": [{"function": {"name": "stored_report_index"}}] * 9}}):
            adapter = LocalModelAdapter(OLLAMA, "http://127.0.0.1:11434",
                                        post=RecordingPoster(reply))
            with self.assertRaises(ModelUnavailable, msg=reply):
                adapter.turn((Message("user", "hi"),), TOOLS)

    def test_chat_reports_unavailable_without_detail(self):
        adapter = LocalModelAdapter(OLLAMA, "http://127.0.0.1:11434",
                                    post=RecordingPoster(b"<html>"))
        answer = ResearchChat(gateway(), adapter, profile=OLLAMA).ask("hi")
        self.assertEqual(answer.refused, "responder_unavailable")


class OpenAICompatibleTests(unittest.TestCase):
    def test_call_ids_and_string_arguments(self):
        poster = RecordingPoster(
            {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "x1", "type": "function",
                 "function": {"name": "stored_schedule", "arguments": '{"day": "today"}'}}]}}]},
            {"choices": [{"message": {"role": "assistant", "content": "One stored game."}}]})
        adapter = LocalModelAdapter(LLAMA_CPP, "http://localhost:8080", post=poster)
        answer = ResearchChat(gateway(), adapter, profile=LLAMA_CPP).ask("Games today?")
        self.assertIn("Away at Home (nba-2026-0308-1)", answer.text)
        self.assertNotIn("One stored game.", answer.text)
        self.assertTrue(answer.grounded)
        self.assertEqual(poster.requests[0][0], "http://localhost:8080/v1/chat/completions")
        self.assertEqual(poster.requests[0][1]["temperature"], 0)
        history = poster.requests[1][1]["messages"]
        assistant, tool = history[2], history[3]
        self.assertEqual(assistant["tool_calls"][0]["id"], "call_1")
        self.assertEqual(json.loads(assistant["tool_calls"][0]["function"]["arguments"]),
                         {"day": "today"})
        self.assertEqual(tool["tool_call_id"], "call_1")

    def test_bad_argument_string_fails_closed(self):
        reply = {"choices": [{"message": {"tool_calls": [
            {"function": {"name": "stored_report", "arguments": "{not json"}}]}}]}
        adapter = LocalModelAdapter(LLAMA_CPP, "http://localhost:8080", post=RecordingPoster(reply))
        with self.assertRaises(ModelUnavailable):
            adapter.turn((Message("user", "hi"),), TOOLS)
        for reply in ({"choices": []}, {"choices": "x"}, {}):
            adapter = LocalModelAdapter(LLAMA_CPP, "http://localhost:8080",
                                        post=RecordingPoster(reply))
            with self.assertRaises(ModelUnavailable):
                adapter.turn((Message("user", "hi"),), TOOLS)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.end_headers()
            return
        if self.path == "/error":
            self.send_response(500)
            self.end_headers()
            return
        body = b"x" * (MAX_RESPONSE_BYTES + 1) if self.path == "/huge" else b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LoopbackTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_posts_and_reads(self):
        self.assertEqual(json.loads(http_post(self.base + "/ok", b"{}", 5)), {"ok": True})

    def test_redirect_error_and_oversize_are_refused(self):
        for path in ("/redirect", "/error", "/huge"):
            with self.assertRaises(ModelUnavailable, msg=path):
                http_post(self.base + path, b"{}", 5)

    def test_closed_port_is_unavailable(self):
        with self.assertRaises(ModelUnavailable):
            http_post("http://127.0.0.1:1/api/chat", b"{}", 2)


if __name__ == "__main__":
    unittest.main()
