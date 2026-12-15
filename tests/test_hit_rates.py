"""Hit-rate views from stored evidence. Offline, synthetic data only."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo

from sportsodds.hit_rates import (H2H_LIMIT, NOTE, HitRate, hit_rates, prior_season,
                                  stored_hit_rates)
from sportsodds.history import Observation, Sport
from sportsodds.precision import Direction, MAX_LINE_AGE
from sportsodds.research_chat import ChatSources, ResearchChat, ToolCall, ToolGateway
from sportsodds.store import Store

START = datetime(2026, 12, 2, 0, tzinfo=timezone.utc)
AS_OF = START - timedelta(hours=1)
H = timedelta(hours=1)


def obs(i, value):
    return Observation(f"g{i}", START - timedelta(days=i + 1),
                       None if value is None else D(value))


class HitRateMathTests(unittest.TestCase):
    def test_windows_count_hits_pushes_and_missing(self):
        values = [12, 10, None, 8, 11, 12, 9, 10, 13, 14, 7, 12, 11, 9, 15, 16]  # newest first
        history = [obs(i, v) for i, v in enumerate(values)]
        rates = {r.label: r for r in hit_rates(Sport.NBA, history, D(10), Direction.OVER, AS_OF)}
        l5 = rates["L5"]
        self.assertEqual((l5.hits, l5.misses, l5.pushes, l5.missing), (2, 1, 1, 1))
        self.assertEqual(l5.game_ids, ("g0", "g1", "g2", "g3", "g4"))
        self.assertFalse(l5.window_filled)
        self.assertEqual(l5.text(), "L5: 2 of 4, 1 push, 1 missing, small sample")
        self.assertEqual((rates["L15"].games, rates["Season"].games), (15, 16))
        self.assertEqual(rates["Season"].requested, None)
        self.assertEqual(list(rates), ["L5", "L10", "L15", "Season"])

    def test_hit_rate_windows_order_repeated_local_hour_by_instant(self):
        zone = ZoneInfo("America/New_York")
        earlier = datetime(2026, 11, 1, 1, 50, tzinfo=zone, fold=0)
        later = datetime(2026, 11, 1, 1, 10, tzinfo=zone, fold=1)
        rows = [Observation("earlier", earlier, D(20)), Observation("later", later, D(0))]
        views = hit_rates(Sport.NBA, rows, D(10), Direction.OVER, AS_OF,
                          h2h=rows, opponent="BOS")
        self.assertEqual(views[0].game_ids, ("later", "earlier"))
        self.assertEqual(views[-1].game_ids, ("later", "earlier"))

    def test_under_reverses_hits(self):
        history = [obs(i, v) for i, v in enumerate([5, 15, 5, 15, 5])]
        over = hit_rates(Sport.NFL, history, D(10), Direction.OVER, AS_OF)[0]
        under = hit_rates(Sport.NFL, history, D(10), Direction.UNDER, AS_OF)[0]
        self.assertEqual((over.hits, over.misses), (2, 3))
        self.assertEqual((under.hits, under.misses), (3, 2))
        self.assertTrue(under.window_filled)
        row = under.to_dict()
        self.assertEqual(row["stored_game_rows"], 5)
        self.assertNotIn("complete", row)
        self.assertEqual(under.text(), "L5: 3 of 5")

    def test_short_history_says_so(self):
        rate = hit_rates(Sport.MLB, [obs(0, 3), obs(1, 1)], D("1.5"), Direction.OVER, AS_OF)[1]
        self.assertEqual(rate.text(), "L10: 1 of 2, only 2 of 10 stored game rows, small sample")
        self.assertFalse(rate.window_filled)

    def test_rejects_future_rows_and_needs_opponent(self):
        future = [Observation("x", AS_OF, D(1))]
        with self.assertRaises(ValueError):
            hit_rates(Sport.NBA, future, D(1), Direction.OVER, AS_OF)
        with self.assertRaises(ValueError):
            hit_rates(Sport.NBA, [obs(0, 1)], D(1), Direction.OVER, AS_OF, h2h=[])
        with self.assertRaises(ValueError):
            hit_rates(Sport.NBA, [obs(0, 1)], D(1), "over", AS_OF)

    def test_head_to_head_is_capped(self):
        meetings = [obs(i, 20) for i in range(H2H_LIMIT + 3)]
        rate = hit_rates(Sport.NBA, [], D(10), Direction.OVER, AS_OF, h2h=meetings,
                         opponent="BOS")[-1]
        self.assertEqual((rate.label, rate.games, rate.hits), ("vs BOS", H2H_LIMIT, H2H_LIMIT))

    def test_empty_rate_text(self):
        self.assertEqual(HitRate("Season", None, 0, 0, 0, 0, 0, ()).text(), "Season: 0 of 0")

    def test_prior_season_labels(self):
        self.assertEqual(prior_season("2026"), "2025")
        self.assertEqual(prior_season("2026-27"), "2025-26")
        self.assertEqual(prior_season("2000-01"), "1999-00")
        self.assertIsNone(prior_season("2026-30"))
        self.assertIsNone(prior_season("regular"))


def build_store(path=":memory:"):
    s = Store(path)
    for team in ("LAL", "BOS", "NYK"):
        s.add_team(team, Sport.NBA, team)
    s.add_player("P1", Sport.NBA, "P1")
    # Current season: six games, BOS in h0, h2 and h4; NYK otherwise.
    for i in range(6):
        s.add_game(f"h{i}", Sport.NBA, "2026-27", START - timedelta(days=i + 1), "LAL",
                   "BOS" if i % 2 == 0 else "NYK")
    # Last season: two games against BOS, one with no participation recorded.
    s.add_game("p0", Sport.NBA, "2025-26", START - timedelta(days=200), "BOS", "LAL")
    s.add_game("p1", Sport.NBA, "2025-26", START - timedelta(days=210), "BOS", "LAL")
    # Two seasons back is outside the default head-to-head range.
    s.add_game("q0", Sport.NBA, "2024-25", START - timedelta(days=500), "LAL", "BOS")
    s.add_game("gT", Sport.NBA, "2026-27", START, "BOS", "LAL")
    values = {"h0": 25, "h1": 18, "h2": 30, "h3": 20, "h4": 15, "h5": 22, "p0": 28, "p1": 10,
              "q0": 40}
    box = s.record_fetch("prov", "box", AS_OF - 48 * H,
                         [("P1", g, "pts", D(v)) for g, v in values.items()])
    s.record_participations("prov", "roster", AS_OF - 48 * H,
                            [("P1", g, "LAL") for g in values if g != "p1"])
    return s, box


class StoredHitRateTests(unittest.TestCase):
    def setUp(self):
        self.s, self.box = build_store()
        self.addCleanup(self.s.close)

    def test_no_line_is_a_reason(self):
        view = stored_hit_rates(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF)
        self.assertEqual((view.rates, view.notes), ((), ("no line known",)))
        self.assertIsNone(view.to_dict()["line"])

    def test_withholds_counts_just_past_line_freshness_cutoff(self):
        observed = AS_OF - 2 * H
        fetch = self.s.record_lines("prov", "lines", observed,
                                    [("P1", "gT", "pts", D("21.5"))])
        at_boundary = observed + MAX_LINE_AGE
        boundary = stored_hit_rates(self.s, "P1", "gT", "pts", Direction.OVER, at_boundary)
        late = stored_hit_rates(self.s, "P1", "gT", "pts", Direction.OVER,
                                at_boundary + timedelta(microseconds=1))
        self.assertTrue(boundary.rates)
        self.assertEqual((late.line, late.rates), (None, ()))
        self.assertEqual(late.line_observed_at, observed)
        self.assertIn(fetch, late.source_fetch_ids)

    def test_fresh_retrieval_does_not_make_an_old_market_line_fresh(self):
        key = ("P1", "gT", "pts")
        old_time = AS_OF - MAX_LINE_AGE - timedelta(microseconds=1)
        fetch = self.s.record_lines("prov", "old-market", AS_OF, [(*key, D("21.5"))],
                                    observed_at={key: old_time})
        view = stored_hit_rates(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF)
        self.assertEqual((view.line, view.rates), (None, ()))
        self.assertEqual(view.line_observed_at, old_time)
        self.assertEqual(view.source_fetch_ids, (fetch,))

    def test_view_with_head_to_head(self):
        self.s.record_participations("prov", "roster", AS_OF - 2 * H, [("P1", "gT", "LAL")])
        line = self.s.record_lines("prov", "lines", AS_OF - timedelta(minutes=15), [("P1", "gT", "pts", D("21.5"))])
        view = stored_hit_rates(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF)
        rates = {r.label: r for r in view.rates}
        self.assertEqual(view.opponent, "BOS")
        self.assertEqual(view.seasons, ("2026-27", "2025-26"))
        self.assertEqual(rates["L5"].text(), "L5: 2 of 5")
        self.assertEqual(rates["Season"].text(), "Season: 3 of 6")
        h2h = rates["vs BOS"]
        self.assertEqual(h2h.game_ids, ("h0", "h2", "h4", "p0"))  # p1 has no known opponent
        self.assertEqual(h2h.text(), "vs BOS: 3 of 4, small sample")
        self.assertIn("1 past game(s) have no known opponent and are left out of head-to-head",
                      view.notes)
        self.assertIn(line, view.source_fetch_ids)
        self.assertIn(self.box, view.source_fetch_ids)
        data = view.to_dict()
        self.assertEqual((data["line"], data["note"]), ("21.5", NOTE))
        self.assertIs(data["participation_coverage_verified"], False)
        self.assertTrue(all("complete" not in row for row in data["rates"]))
        self.assertEqual(data["rates"][-1]["game_ids"], ["h0", "h2", "h4", "p0"])

    def test_more_prior_seasons_reach_further(self):
        self.s.record_participations("prov", "roster", AS_OF - 2 * H, [("P1", "gT", "LAL")])
        self.s.record_lines("prov", "lines", AS_OF - timedelta(minutes=15), [("P1", "gT", "pts", D("21.5"))])
        view = stored_hit_rates(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF, prior_seasons=2)
        self.assertEqual(view.rates[-1].game_ids[-1], "q0")
        with self.assertRaises(ValueError):
            stored_hit_rates(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF, prior_seasons=9)

    def test_unknown_opponent_skips_head_to_head(self):
        self.s.record_lines("prov", "lines", AS_OF - timedelta(minutes=15), [("P1", "gT", "pts", D("21.5"))])
        view = stored_hit_rates(self.s, "P1", "gT", "pts", Direction.UNDER, AS_OF)
        self.assertEqual([r.label for r in view.rates], ["L5", "L10", "L15", "Season"])
        self.assertEqual(view.seasons, ())
        self.assertIn("opponent not known at this cutoff, so no head-to-head view", view.notes)
        self.assertEqual(view.rates[0].text(), "L5: 3 of 5")

    def test_no_look_ahead(self):
        late = self.s.record_lines("prov", "lines", AS_OF + H / 2, [("P1", "gT", "pts", D(5))])
        view = stored_hit_rates(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF)
        self.assertNotIn(late, view.source_fetch_ids)
        self.assertEqual(view.notes, ("no line known",))

    def test_pre_game_only_and_known_game(self):
        with self.assertRaises(ValueError):
            stored_hit_rates(self.s, "P1", "gT", "pts", Direction.OVER, START)
        with self.assertRaises(ValueError):
            stored_hit_rates(self.s, "P1", "nope", "pts", Direction.OVER, AS_OF)
        with self.assertRaises(ValueError):
            stored_hit_rates(self.s, "P1", "gT", "pts", Direction.OVER, AS_OF.replace(tzinfo=None))


class HitRateChatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "evidence.db"
        s, _ = build_store(str(self.db))
        s.record_participations("prov", "roster", AS_OF - 2 * H, [("P1", "gT", "LAL")])
        s.record_lines("prov", "lines", AS_OF - timedelta(minutes=15), [("P1", "gT", "pts", D("21.5"))])
        s.close()

    def gateway(self, now=AS_OF):
        return ToolGateway(ChatSources(self.db, None, None, clock=lambda: now))

    def test_tool_returns_counts_with_citations(self):
        result = self.gateway().call(ToolCall("stored_hit_rates", {
            "game_id": "gT", "player_id": "P1", "metric": "pts", "direction": "over"}))
        self.assertTrue(result.ok)
        self.assertEqual(result.payload["rates"][0]["text"], "L5: 2 of 5")
        self.assertEqual(result.citations[0].source, "stored_hit_rates")
        self.assertTrue(result.citations[0].fetch_ids)

    def test_chat_distinguishes_stale_from_missing_line(self):
        answer = ResearchChat(self.gateway(AS_OF + timedelta(minutes=30))).ask(
            "hit rates for P1 pts over in gT"
        )
        self.assertIn("outside the freshness window", answer.text)
        self.assertNotIn("L5:", answer.text)
        self.assertNotIn("21.5", answer.text)

    def test_tool_refuses_bad_args_started_and_unknown_games(self):
        gateway = self.gateway()
        bad = gateway.call(ToolCall("stored_hit_rates", {
            "game_id": "gT", "player_id": "P1", "metric": "PTS; drop", "direction": "over"}))
        self.assertEqual(bad.payload["error"], "invalid_request")
        enum = gateway.call(ToolCall("stored_hit_rates", {
            "game_id": "gT", "player_id": "P1", "metric": "pts", "direction": "sideways"}))
        self.assertEqual(enum.payload["error"], "invalid_request")
        missing = gateway.call(ToolCall("stored_hit_rates", {
            "game_id": "zz9", "player_id": "P1", "metric": "pts", "direction": "over"}))
        self.assertEqual(missing.payload["error"], "not_found")
        started = self.gateway(START).call(ToolCall("stored_hit_rates", {
            "game_id": "gT", "player_id": "P1", "metric": "pts", "direction": "over"}))
        self.assertEqual(started.payload["error"], "started")

    def test_deterministic_chat_answers_hit_rate_question(self):
        answer = ResearchChat(self.gateway()).ask("hit rates for P1 pts over in gT")
        self.assertFalse(answer.refused)
        self.assertIn("Hit rates for P1, over 21.5 pts in gT (NBA)", answer.text)
        self.assertIn("- vs BOS: 3 of 4, small sample", answer.text)
        self.assertIn("Stored rows only; participation coverage is not verified.", answer.text)
        self.assertIn("Not a forecast or a qualified research result.", answer.text)
        self.assertTrue(answer.citations)

    def test_vague_hit_rate_question_gets_help(self):
        answer = ResearchChat(self.gateway()).ask("what are the hit rates?")
        self.assertIn("for example 'hit rates for P1 pts over in G1'", answer.text)
        self.assertEqual(answer.tool_calls, 0)


if __name__ == "__main__":
    unittest.main()
