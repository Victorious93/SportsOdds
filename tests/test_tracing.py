"""Offline tests for opt-in local research chat tracing. No network, no models."""
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest import mock

from sportsodds import tracing
from sportsodds.research_chat import (ModelTurn, ResearchChat, ToolCall)
from test_research_chat import LOCAL, REPORT, FakeReaders, ScriptedModel, gateway

QUESTION = "What NBA games are on today?"
SECRET_TEXT = "Zanzibar-private-question"
TRACE_VARS = (tracing.ENABLE_ENV, tracing.FILE_ENV, tracing.CONTENT_ENV)


def read_spans(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line]


class TracingTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.trace_path = Path(self.tmp.name) / "traces.jsonl"
        self.env = mock.patch.dict(os.environ)
        self.env.start()
        self.addCleanup(self.env.stop)
        for name in TRACE_VARS:
            os.environ.pop(name, None)
        self.cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.cwd)
        tracing.reset()
        self.addCleanup(tracing.reset)
        self.readers = FakeReaders()

    def chat(self, *turns):
        if turns:
            return ResearchChat(gateway(self.readers), ScriptedModel(*turns), profile=LOCAL)
        return ResearchChat(gateway(self.readers))

    def enable(self, content=False):
        os.environ[tracing.ENABLE_ENV] = "1"
        os.environ[tracing.FILE_ENV] = str(self.trace_path)
        if content:
            os.environ[tracing.CONTENT_ENV] = "1"
        tracing.reset()


class DisabledByDefaultTests(TracingTestCase):
    def test_disabled_by_default_and_only_exact_1_enables(self):
        self.assertFalse(tracing.enabled())
        for value in ("", "0", "true", "yes", "TRUE", "on"):
            os.environ[tracing.ENABLE_ENV] = value
            self.assertFalse(tracing.enabled(), value)
        os.environ[tracing.ENABLE_ENV] = "1"
        self.assertTrue(tracing.enabled())

    def test_chat_writes_no_trace_file_by_default(self):
        answer = self.chat().ask(QUESTION)
        self.assertTrue(answer.grounded)
        self.assertEqual(tracing.configured_exporters(), ())
        self.assertIsNone(tracing.backend())
        self.assertFalse(self.trace_path.exists())
        self.assertFalse(Path(tracing.DEFAULT_TRACE_FILE).exists())
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

    def test_answers_are_identical_with_tracing_off_and_on(self):
        off = self.chat().ask(QUESTION).to_dict()
        self.enable()
        on = self.chat().ask(QUESTION).to_dict()
        self.assertEqual(off, on)


class LocalOnlyExporterTests(TracingTestCase):
    def test_no_exporter_configured_while_disabled(self):
        self.chat().ask(QUESTION)
        self.assertEqual(tracing.configured_exporters(), ())

    def test_enabled_tracing_configures_only_the_local_file_exporter(self):
        self.enable()
        self.chat().ask(QUESTION)
        self.assertEqual(tracing.configured_exporters(), ("_LocalFileExporter",))
        self.assertTrue(self.trace_path.exists())

    def test_enabled_tracing_opens_no_network_connection(self):
        os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = "https://api.futureagi.com"
        os.environ["OTEL_TRACES_EXPORTER"] = "otlp"
        os.environ["FI_BASE_URL"] = "https://api.futureagi.com"
        self.enable()

        def refuse(*args, **kwargs):
            raise AssertionError("tracing tried to use the network")

        with mock.patch.object(socket.socket, "connect", refuse), \
                mock.patch.object(socket.socket, "connect_ex", refuse), \
                mock.patch.object(socket, "create_connection", refuse), \
                mock.patch.object(socket, "getaddrinfo", refuse):
            answer = self.chat().ask(QUESTION)
        self.assertTrue(answer.grounded)
        self.assertTrue(read_spans(self.trace_path))

    def test_module_has_no_network_client(self):
        source = Path(tracing.__file__).read_text()
        for needle in ("otlp", "requests", "urllib", "http.client", "socket", "futureagi.com"):
            imports = [line for line in source.splitlines()
                       if line.startswith(("import ", "from ")) and needle in line.lower()]
            self.assertEqual(imports, [], needle)


class SpanTests(TracingTestCase):
    def test_question_responder_and_tool_spans_are_nested(self):
        self.enable()
        model_turns = (
            ModelTurn(tool_calls=(ToolCall("stored_report", {"game_id": REPORT["game_id"]}),)),
            ModelTurn(text="done"))
        answer = self.chat(*model_turns).ask("How did p1 do in the saved report?")
        self.assertTrue(answer.grounded)
        spans = read_spans(self.trace_path)
        roots = [s for s in spans if s["name"] == "research_chat.ask"]
        self.assertEqual(len(roots), 1)
        root = roots[0]
        self.assertIsNone(root["parent_span_id"])
        self.assertEqual(root["attributes"]["gen_ai.span.kind"], "AGENT")
        self.assertEqual(root["attributes"]["sportsodds.responder"], "ollama:llama3.1:8b")
        children = [s for s in spans if s is not root]
        self.assertTrue(children)
        for child in children:
            self.assertEqual(child["parent_span_id"], root["span_id"])
            self.assertEqual(child["trace_id"], root["trace_id"])
        kinds = sorted(s["attributes"]["gen_ai.span.kind"] for s in children)
        self.assertEqual(kinds, ["LLM", "LLM", "TOOL"])
        tool = next(s for s in children if s["attributes"]["gen_ai.span.kind"] == "TOOL")
        self.assertEqual(tool["attributes"]["tool.name"], "stored_report")
        self.assertTrue(tool["attributes"]["sportsodds.tool_ok"])

    def test_unknown_tool_names_are_not_recorded(self):
        self.enable(content=True)
        gateway(self.readers).call(ToolCall("evil-" + SECRET_TEXT, {"x": 1}))
        text = self.trace_path.read_text()
        self.assertNotIn(SECRET_TEXT, text)
        self.assertEqual(read_spans(self.trace_path)[0]["attributes"]["tool.name"], "unknown")

    def test_trace_file_is_private(self):
        self.enable()
        self.chat().ask(QUESTION)
        self.assertEqual(self.trace_path.stat().st_mode & 0o777, 0o600)

    def test_unwritable_trace_file_does_not_break_the_chat(self):
        os.environ[tracing.ENABLE_ENV] = "1"
        os.environ[tracing.FILE_ENV] = str(Path(self.tmp.name) / "missing" / "t.jsonl")
        tracing.reset()
        with mock.patch("sys.stderr"):
            answer = self.chat().ask(QUESTION)
        self.assertTrue(answer.grounded)


class RedactionTests(TracingTestCase):
    def test_content_is_redacted_by_default(self):
        self.enable()
        self.chat().ask(QUESTION)
        gateway(self.readers).call(ToolCall("stored_report", {"game_id": REPORT["game_id"]}))
        text = self.trace_path.read_text()
        for secret in ("NBA games", "today", REPORT["game_id"], "Away at Home"):
            self.assertNotIn(secret, text)
        spans = read_spans(self.trace_path)
        values = [v for s in spans for k, v in s["attributes"].items()
                  if k in ("input.value", "output.value")]
        self.assertTrue(values)
        self.assertEqual(set(values), {tracing.REDACTED})

    def test_content_opt_in_records_content(self):
        self.enable(content=True)
        answer = self.chat().ask(QUESTION)
        spans = read_spans(self.trace_path)
        root = next(s for s in spans if s["name"] == "research_chat.ask")
        self.assertEqual(root["attributes"]["input.value"], QUESTION)
        self.assertEqual(root["attributes"]["output.value"], answer.text)

    def test_content_opt_in_requires_exact_1(self):
        os.environ[tracing.CONTENT_ENV] = "true"
        self.assertEqual(tracing.content("hello"), tracing.REDACTED)


if __name__ == "__main__":
    unittest.main()
