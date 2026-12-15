"""Offline tests for the evidence-only research chat gateway. No network, no models."""
from datetime import date, datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout

from sportsodds.history import Sport
from sportsodds.mobile_research import ResearchNotFound, ResearchUnavailable
from sportsodds.mobile_schedule import ScheduleDay, ScheduledGame, ScheduleUnavailable
from sportsodds.research_chat import (
    MAX_QUESTION_CHARS, MAX_TOOL_RESULT_BYTES, SCOPE_REMINDER, TOOLS, WAGERING_REFUSAL,
    ChatSources, ModelProfile, ModelTurn, ResearchChat, ToolCall, ToolGateway, main)
from sportsodds.store import Store

NOW = datetime(2026, 3, 8, 17, 0, tzinfo=timezone.utc)

REPORT = {
    "mode": "stored_pre_game_snapshot", "live_verified": False,
    "as_of": "2026-03-08T16:00:00+00:00", "game_id": "nba-2026-0308-1",
    "player_id": "p1", "sport": "NBA", "season": "2026", "metric": "points",
    "direction": "over", "scope": "all", "line": "21.5", "status": "qualified_at_cutoff",
    "guided_answers": {"decision": "Met the research rule at the stored cutoff: 14 hits in 15 eligible games.",
                       "coverage": "The stored metric covers the newest 15 eligible games at this cutoff.",
                       "line": "Stored line: over 21.5, evidence #7.",
                       "timing": "At the saved cutoff: All recorded checks were within their allowed windows."},
    "reasons": [],
    "provenance": {"line_and_stat_fetch_ids": [7, 9]},
}
INDEX = {"mode": "registered_stored_snapshots", "live_verified": False,
         "reports": [{"game_id": "nba-2026-0308-1", "sport": "NBA",
                      "cutoff": "2026-03-08T16:00:00+00:00"}]}


class FakeReaders:
    def __init__(self):
        self.schedule_calls = []
        self.report_calls = []
        self.schedule_error = None
        self.report_error = None
        self.report = REPORT

    def schedule(self, db, day, zone, *, sport=None, limit=100):
        self.schedule_calls.append((day, zone, sport, limit))
        if self.schedule_error:
            raise self.schedule_error
        games = (ScheduledGame("nba-2026-0308-1", Sport.NBA, "2026",
                               datetime(2026, 3, 9, 0, 30, tzinfo=timezone.utc), "Home", "Away"),)
        if sport not in (None, Sport.NBA):
            games = ()
        return ScheduleDay(day, zone, games, False)

    def index(self, catalog, now, *, archive_path=None):
        return INDEX

    def report_reader(self, db, catalog, game_id, now, *, archive_path=None):
        self.report_calls.append(game_id)
        if self.report_error:
            raise self.report_error
        if game_id != REPORT["game_id"]:
            raise ResearchNotFound(game_id)
        return self.report


def gateway(readers, zone="America/New_York"):
    sources = ChatSources("db.sqlite", "catalog.json", "archive.sqlite", zone, clock=lambda: NOW)
    return ToolGateway(sources, schedule_reader=readers.schedule, index_reader=readers.index,
                       report_reader=readers.report_reader)


class ScriptedModel:
    """Stands in for a model adapter; records what it was shown."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.seen = []

    def turn(self, messages, tools):
        self.seen.append((messages, tools))
        return self.turns.pop(0)


LOCAL = ModelProfile("ollama", "llama3.1:8b", enabled=True)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.readers = FakeReaders()
        self.gateway = gateway(self.readers)

    def test_relative_day_uses_configured_timezone(self):
        result = self.gateway.call(ToolCall("stored_schedule", {"day": "today"}))
        self.assertTrue(result.ok)
        # 17:00 UTC is 12:00 in New York on the same date.
        self.assertEqual(self.readers.schedule_calls[0][:2], (date(2026, 3, 8), "America/New_York"))
        self.assertEqual(result.payload["games"][0]["home_team"], "Home")
        self.assertFalse(result.payload["freshness_verified"])
        self.assertEqual(result.citations[0].day, "2026-03-08")

    def test_tomorrow_and_sport_filter(self):
        self.gateway.call(ToolCall("stored_schedule", {"day": "tomorrow", "sport": "NFL"}))
        self.assertEqual(self.readers.schedule_calls[0][0], date(2026, 3, 9))
        self.assertIs(self.readers.schedule_calls[0][2], Sport.NFL)

    def test_invalid_arguments_are_refused_without_reading(self):
        for call in (ToolCall("stored_schedule", {"day": "next week"}),
                     ToolCall("stored_schedule", {"day": "2026-05-01"}),
                     ToolCall("stored_schedule", {"day": "2026-02-30"}),
                     ToolCall("stored_schedule", {"sport": "NHL"}),
                     ToolCall("stored_schedule", {"day": 3}),
                     ToolCall("stored_schedule", {"path": "/etc/passwd"}),
                     ToolCall("stored_report", {}),
                     ToolCall("stored_report", {"game_id": "../x"}),
                     ToolCall("place_bet", {"amount": "10"}),
                     ToolCall("stored_report_index", {"catalog": "other.json"})):
            result = self.gateway.call(call)
            self.assertFalse(result.ok, call)
            self.assertEqual(result.payload["error"], "invalid_request")
            self.assertEqual(result.citations, ())
        self.assertEqual(self.readers.schedule_calls, [])
        self.assertEqual(self.readers.report_calls, [])

    def test_unavailable_and_missing_data_are_results_without_citations(self):
        self.readers.schedule_error = ScheduleUnavailable("x")
        self.assertEqual(self.gateway.call(ToolCall("stored_schedule")).payload["error"],
                         "unavailable")
        missing = self.gateway.call(ToolCall("stored_report", {"game_id": "other-1"}))
        self.assertEqual(missing.payload["error"], "not_found")
        self.readers.report_error = ResearchUnavailable("x")
        down = self.gateway.call(ToolCall("stored_report", {"game_id": REPORT["game_id"]}))
        self.assertEqual((down.ok, down.payload["error"], down.citations),
                         (False, "unavailable", ()))

    def test_report_citation_carries_cutoff_and_fetch_ids(self):
        result = self.gateway.call(ToolCall("stored_report", {"game_id": REPORT["game_id"]}))
        self.assertTrue(result.ok)
        self.assertEqual(result.citations[0].as_of, REPORT["as_of"])
        self.assertEqual(result.citations[0].fetch_ids, (7, 9))

    def test_oversized_result_is_refused_not_truncated(self):
        self.readers.report = dict(REPORT, reasons=["x" * MAX_TOOL_RESULT_BYTES])
        result = self.gateway.call(ToolCall("stored_report", {"game_id": REPORT["game_id"]}))
        self.assertEqual((result.ok, result.payload["error"]), (False, "result_too_large"))

    def test_tool_contract_offers_reads_only(self):
        self.assertEqual(set(TOOLS), {"stored_schedule", "stored_report_index", "stored_report",
                                      "stored_hit_rates"})

    def test_bad_timezone_is_rejected_at_configuration(self):
        with self.assertRaises(ValueError):
            gateway(self.readers, zone="Not/AZone")


class DeterministicChatTests(unittest.TestCase):
    def setUp(self):
        self.readers = FakeReaders()
        self.chat = ResearchChat(gateway(self.readers))

    def test_schedule_question(self):
        answer = self.chat.ask("What NBA games are on today?")
        self.assertTrue(answer.grounded)
        self.assertFalse(answer.live_verified)
        self.assertEqual(answer.responder, "deterministic")
        self.assertIn("Away at Home (nba-2026-0308-1)", answer.text)
        self.assertIn("20:30", answer.text)  # 00:30 UTC is 20:30 EDT (DST began 2026-03-08)
        self.assertIn("Not a live feed", answer.text)
        self.assertEqual(answer.tool_calls, 1)

    def test_two_league_schedule_question_requires_clarification_without_a_read(self):
        answer = self.chat.ask("Which NBA and NFL games are stored for today?")
        self.assertFalse(answer.grounded)
        self.assertEqual(answer.citations, ())
        self.assertEqual(answer.tool_calls, 0)
        self.assertIn("one league or all leagues", answer.text)
        self.assertEqual(self.readers.schedule_calls, [])

    def test_all_supported_leagues_use_the_unfiltered_stored_schedule(self):
        answer = self.chat.ask("Which NBA, NFL and MLB games are stored for today?")
        self.assertTrue(answer.grounded)
        self.assertEqual(answer.tool_calls, 1)
        self.assertEqual(answer.citations[0].source, "stored_schedule")
        self.assertIsNone(self.readers.schedule_calls[0][2])
        self.assertIn("Not a live feed", answer.text)

    def test_multiple_schedule_dates_ask_for_one_day_before_reading(self):
        for question in ("NBA games yesterday and today", "NBA games today or 2026-03-08",
                         "NBA games 2026-03-08 and 2026-03-09"):
            with self.subTest(question=question):
                answer = self.chat.ask(question)
                self.assertFalse(answer.grounded)
                self.assertEqual(answer.tool_calls, 0)
                self.assertEqual(answer.citations, ())
                self.assertIn("one day", answer.text)
        self.assertEqual(self.readers.schedule_calls, [])

    def test_unsupported_schedule_days_do_not_default_to_today_or_return_a_partial_day(self):
        for question in ("NBA games Friday", "NFL games this weekend", "MLB schedule next week",
                         "NBA games 03/08", "NBA games today through next Friday"):
            with self.subTest(question=question):
                answer = self.chat.ask(question)
                self.assertFalse(answer.grounded)
                self.assertEqual(answer.tool_calls, 0)
                self.assertEqual(answer.citations, ())
                self.assertIn("YYYY-MM-DD", answer.text)
        self.assertEqual(self.readers.schedule_calls, [])

    def test_no_named_day_still_uses_the_default_calendar_day(self):
        answer = self.chat.ask("NBA games")
        self.assertTrue(answer.grounded)
        self.assertEqual(answer.citations[0].day, "2026-03-08")

    def test_repeated_same_schedule_date_is_one_selection(self):
        answer = self.chat.ask("NBA games on 2026-03-08; show the 2026-03-08 slate")
        self.assertTrue(answer.grounded)
        self.assertEqual(answer.tool_calls, 1)
        self.assertEqual(answer.citations[0].day, "2026-03-08")

    def test_empty_day_does_not_claim_no_games(self):
        answer = self.chat.ask("NFL schedule for tomorrow")
        self.assertIn("doesn't mean none are scheduled", answer.text)

    def test_report_index_and_detail(self):
        index = self.chat.ask("Which saved reports are there?")
        self.assertIn("nba-2026-0308-1 (NBA)", index.text)
        self.assertIn("Registered is not verified", index.text)
        detail = self.chat.ask("Show the report for nba-2026-0308-1")
        self.assertIn("14 hits in 15 eligible games", detail.text)
        self.assertEqual(detail.citations[0].fetch_ids, (7, 9))
        self.assertEqual(self.readers.report_calls, ["nba-2026-0308-1"])

    def test_stale_report_does_not_print_a_placeholder_line(self):
        self.readers.report = dict(
            REPORT, line=None, status="not_qualified_at_cutoff",
            guided_answers={
                "line": "The stored line is outside the freshness window at this cutoff.",
                "decision": "No verified hit count is available.",
            },
        )
        answer = self.chat.ask("Show the report for nba-2026-0308-1")
        self.assertTrue(answer.grounded)
        self.assertIn("no usable stored line", answer.text)
        self.assertIn("outside the freshness window", answer.text)
        self.assertNotIn("over None", answer.text)
        self.assertEqual(answer.citations[0].fetch_ids, (7, 9))

    def test_unknown_report_is_said_plainly(self):
        answer = self.chat.ask("report for nba-2099-1")
        self.assertFalse(answer.grounded)
        self.assertEqual(answer.text, "No stored research snapshot for that game ID.")

    def test_wagering_is_refused_without_any_read(self):
        answer = self.chat.ask("Place a $20 bet on today's NBA game")
        self.assertEqual(answer.text, WAGERING_REFUSAL)
        self.assertEqual(answer.tool_calls, 0)
        self.assertEqual(self.readers.schedule_calls, [])

    def test_out_of_scope_gets_reminder(self):
        answer = self.chat.ask("Who will win the championship?")
        self.assertEqual((answer.text, answer.grounded), (SCOPE_REMINDER, False))

    def test_question_bounds(self):
        for bad in ("", "   ", None, 42, "x" * (MAX_QUESTION_CHARS + 1)):
            self.assertEqual(self.chat.ask(bad).refused, "invalid_question")
        self.assertIsNone(self.chat.ask("x" * MAX_QUESTION_CHARS).refused)


class ModelChatTests(unittest.TestCase):
    def setUp(self):
        self.readers = FakeReaders()
        self.gateway = gateway(self.readers)

    def test_profiles_fail_closed(self):
        model = ScriptedModel()
        with self.assertRaises(ValueError):
            ResearchChat(self.gateway, model)  # no profile
        for profile in (ModelProfile("ollama", "m"),  # disabled by default
                        ModelProfile("anthropic", "m", enabled=True),  # cloud not allowed
                        ModelProfile("balldontlie", "m", enabled=True),  # not an AI provider
                        ModelProfile("nope", "m", enabled=True),
                        ModelProfile("ollama", "", enabled=True)):
            with self.assertRaises(ValueError, msg=profile):
                ResearchChat(self.gateway, model, profile=profile)
        ResearchChat(self.gateway, model,
                     profile=ModelProfile("anthropic", "m", enabled=True, cloud_allowed=True))
        with self.assertRaises(ValueError):
            ResearchChat(self.gateway, profile=LOCAL)  # profile without adapter

    def test_model_loop_uses_tools_and_cites(self):
        model = ScriptedModel(
            ModelTurn(tool_calls=(ToolCall("stored_report", {"game_id": REPORT["game_id"]}),)),
            ModelTurn(text="It met the rule at the saved cutoff (14/15)."))
        answer = ResearchChat(self.gateway, model, profile=LOCAL).ask("How did p1 do?")
        self.assertTrue(answer.grounded)
        self.assertEqual(answer.responder, "ollama:llama3.1:8b")
        self.assertEqual(answer.citations[0].game_id, REPORT["game_id"])
        messages, tools = model.seen[1]
        self.assertEqual(messages[0].role, "system")
        self.assertIn("untrusted data", messages[0].content)
        self.assertEqual(messages[-1].role, "tool")
        self.assertEqual(messages[-2].role, "assistant")
        self.assertEqual(messages[-2].tool_calls[0].call_id, messages[-1].call_id)
        self.assertEqual(json.loads(messages[-1].content)["data"]["game_id"], REPORT["game_id"])
        self.assertIs(tools, TOOLS)


    def test_citation_does_not_let_model_invent_news(self):
        model = ScriptedModel(
            ModelTurn(tool_calls=(ToolCall("stored_report", {"game_id": REPORT["game_id"]}),)),
            ModelTurn(text="Breaking news: p1 is injured and ruled out."))
        answer = ResearchChat(self.gateway, model, profile=LOCAL).ask("What does the saved report say?")
        self.assertTrue(answer.grounded)
        self.assertIn("14 hits in 15 eligible games", answer.text)
        self.assertNotIn("ruled out", answer.text)
        self.assertEqual([c.source for c in answer.citations], ["stored_report"])

    def test_last_failed_lookup_does_not_borrow_an_older_citation(self):
        model = ScriptedModel(
            ModelTurn(tool_calls=(ToolCall("stored_report_index"),)),
            ModelTurn(tool_calls=(ToolCall("stored_report", {"game_id": "nba-2099-1"}),)),
            ModelTurn(text="That report has verified news."))
        answer = ResearchChat(self.gateway, model, profile=LOCAL).ask("report for nba-2099-1")
        self.assertEqual(answer.refused, "no_stored_evidence")
        self.assertFalse(answer.grounded)
        self.assertEqual(answer.citations, ())
        self.assertNotIn("verified news", answer.text)

    def test_requested_report_id_cannot_be_replaced_by_another(self):
        model = ScriptedModel(
            ModelTurn(tool_calls=(ToolCall("stored_report", {"game_id": REPORT["game_id"]}),)),
            ModelTurn(text="These numbers apply to the requested game."))
        answer = ResearchChat(self.gateway, model, profile=LOCAL).ask("report for nba-2099-1")
        self.assertEqual(answer.refused, "no_stored_evidence")
        self.assertFalse(answer.grounded)
        self.assertEqual(answer.citations, ())

    def test_model_without_saved_evidence_cannot_return_claims(self):
        model = ScriptedModel(ModelTurn(text="LeBron averages 40 points."))
        answer = ResearchChat(self.gateway, model, profile=LOCAL).ask("Stats?")
        self.assertFalse(answer.grounded)
        self.assertEqual(answer.refused, "no_stored_evidence")
        self.assertNotIn("40 points", answer.text)

    def test_refused_tool_call_is_not_evidence(self):
        model = ScriptedModel(ModelTurn(tool_calls=(ToolCall("place_bet", {}),)),
                              ModelTurn(text="Done."))
        answer = ResearchChat(self.gateway, model, profile=LOCAL).ask("What do the records say?")
        self.assertFalse(answer.grounded)
        self.assertEqual(answer.refused, "no_stored_evidence")
        self.assertEqual(answer.citations, ())
        self.assertNotIn("Done", answer.text)

    def test_wagering_request_stops_before_local_model(self):
        model = ScriptedModel(ModelTurn(text="Unreviewed response."))
        answer = ResearchChat(self.gateway, model, profile=LOCAL).ask("Place a bet for me")
        self.assertEqual(answer.text, WAGERING_REFUSAL)
        self.assertEqual(answer.tool_calls, 0)
        self.assertEqual(model.seen, [])

    def test_tool_call_limit(self):
        many = tuple(ToolCall("stored_report_index") for _ in range(5))
        model = ScriptedModel(ModelTurn(tool_calls=many))
        answer = ResearchChat(self.gateway, model, profile=LOCAL).ask("Everything")
        self.assertEqual((answer.refused, answer.tool_calls), ("tool_limit", 0))

    def test_round_limit(self):
        call = ModelTurn(tool_calls=(ToolCall("stored_report_index"),))
        model = ScriptedModel(call, call)
        answer = ResearchChat(self.gateway, model, profile=LOCAL, max_rounds=2,
                              max_tool_calls=4).ask("Loop")
        self.assertEqual(answer.refused, "no_answer")

    def test_adapter_failure_leaks_nothing(self):
        class Broken:
            def turn(self, messages, tools):
                raise RuntimeError("secret upstream detail")
        answer = ResearchChat(self.gateway, Broken(), profile=LOCAL).ask("hi")
        self.assertEqual(answer.refused, "responder_unavailable")
        self.assertNotIn("secret", answer.text)

    def test_rendered_saved_text_is_cleaned_and_bounded(self):
        self.readers.report = dict(REPORT, guided_answers={"decision": "Stored\x00\x1b decision: " + "y" * 10_000})
        model = ScriptedModel(
            ModelTurn(tool_calls=(ToolCall("stored_report", {"game_id": REPORT["game_id"]}),)),
            ModelTurn(text="Untrusted prose."))
        answer = ResearchChat(self.gateway, model, profile=LOCAL).ask("hi")
        self.assertNotIn("\x00", answer.text)
        self.assertNotIn("\x1b", answer.text)
        self.assertNotIn("Untrusted prose", answer.text)
        self.assertIn("Stored decision:", answer.text)
        self.assertLessEqual(len(answer.text), 4000)


class StoredSnapshotIntegrationTests(unittest.TestCase):
    """End to end against a real stored schedule and an empty catalog."""

    def test_cli_answers_from_stored_schedule(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "slate.sqlite"
            store = Store(db)
            store.add_team("H", Sport.NBA, "Home")
            store.add_team("A", Sport.NBA, "Away")
            store.add_game("g-2099-1", Sport.NBA, "2099",
                           datetime(2099, 1, 2, 0, 0, tzinfo=timezone.utc), "H", "A")
            store.close()
            catalog = Path(folder) / "catalog.json"
            catalog.write_text('{"version": 2, "reports": {}}', encoding="utf-8")
            chat = ResearchChat(ToolGateway(ChatSources(
                db, catalog, Path(folder) / "archive.sqlite", "UTC",
                clock=lambda: datetime(2099, 1, 2, 12, tzinfo=timezone.utc))))
            answer = chat.ask("games today")
            self.assertIn("Away at Home (g-2099-1)", answer.text)
            self.assertIn("No saved research reports", chat.ask("saved reports").text)
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["--db", str(db), "--catalog", str(catalog), "who wins?"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.getvalue())["text"], SCOPE_REMINDER)


if __name__ == "__main__":
    unittest.main()
