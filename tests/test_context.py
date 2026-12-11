import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.alerts import Change, material_changes
from sportsodds.backtest import CONTEXT_NOT_REPLAYED, CONTEXT_REPLAYED, evaluate
from sportsodds.context import ContextEvidence, context_checks
from sportsodds.history import Sport, summarize
from sportsodds.precision import Candidate, Direction, qualify
from sportsodds.store import SCHEMA, Store

START = datetime(2026, 12, 2, 0, tzinfo=timezone.utc)
CUTOFF = START - timedelta(hours=1)
H = timedelta(hours=1)


class NewsStoreTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_player("P1", Sport.NBA, "P1")
        s.add_player("P2", Sport.NBA, "P2")

    def test_empty_discovery_does_not_refresh_news(self):
        self.s.record_news("fixture", "empty query", CUTOFF - H, ["P1"], [])
        self.assertIsNone(self.s.latest_news_check("P1", CUTOFF))

    def test_reviewed_empty_result_is_player_scoped_and_point_in_time(self):
        self.s.record_news("fixture", "review:001", CUTOFF - H, ["P1", "P2"], [],
                           reviewed_empty={"P1": "Synthetic review completed under fixture policy."})
        self.assertEqual(self.s.latest_news_check("P1", CUTOFF), CUTOFF - H)
        self.assertIsNone(self.s.latest_news_check("P1", CUTOFF - 2 * H))
        self.assertIsNone(self.s.latest_news_check("P2", CUTOFF))
        # A later empty query is audit-only and does not refresh the review.
        self.s.record_news("fixture", "empty query", CUTOFF, ["P1"], [])
        self.assertEqual(self.s.latest_news_check("P1", CUTOFF), CUTOFF - H)

    def test_late_news_review_is_hidden_until_known_and_does_not_become_fresh(self):
        known = CUTOFF
        reviewed = CUTOFF - 3 * H
        news = self.s.record_news("fixture", "review:late", known, ["P1"], [],
                                  reviewed_at=reviewed, reviewed_empty={"P1": "Reviewed earlier."})
        self.assertIsNone(self.s.latest_news_evidence("P1", known - timedelta(seconds=1)))
        self.assertEqual(self.s.latest_news_evidence("P1", known), (reviewed, news))
        evidence = context_checks(self.s, "P1", "game", known)
        self.assertEqual(evidence.news_check_fetch_id, news)
        self.assertNotIn("news", evidence.covered(known, 2 * H))

        fresher = self.s.record_news("fixture", "review:fresh", known - H, ["P1"], [],
                                     reviewed_empty={"P1": "Reviewed and known earlier."})
        self.assertEqual(self.s.latest_news_evidence("P1", known), (known - H, fresher))

    def test_news_review_chronology_refuses_impossible_review_or_item_times(self):
        for reviewed in (CUTOFF + H, CUTOFF.replace(tzinfo=None)):
            with self.subTest(reviewed=reviewed), self.assertRaises(ValueError):
                self.s.record_news("fixture", "review:bad", CUTOFF, ["P1"], [],
                                   reviewed_at=reviewed, reviewed_empty={"P1": "Invalid."})
        with self.assertRaises(ValueError):
            self.s.record_news("fixture", "item:after-review", CUTOFF, ["P1"],
                               [("P1", "Synthetic item", "https://example.test/x", CUTOFF)],
                               reviewed_at=CUTOFF - H)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM fetches").fetchone(), (0,))

    def test_legacy_empty_checks_do_not_qualify_after_upgrade(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/legacy.sqlite"
            db = sqlite3.connect(path)
            try:
                db.executescript(SCHEMA.replace("    empty_review_note TEXT,\n", "")
                                 .replace("    reviewed_at TEXT,\n", ""))
                db.execute("INSERT INTO players VALUES ('P1', 'NBA', 'Fixture')")
                db.execute("INSERT INTO fetches VALUES (1, 'fixture', 'legacy', ?)",
                           ((CUTOFF - H).isoformat(),))
                db.execute("INSERT INTO news_checks VALUES ('P1', 1)")
                db.commit()
            finally:
                db.close()
            store = Store(path)
            try:
                self.assertIsNone(store.latest_news_check("P1", CUTOFF))
                self.assertEqual(store.db.execute("SELECT count(*) FROM news_checks").fetchone(),
                                 (1,))
            finally:
                store.close()

    def test_invalid_or_conflicting_review_notes_are_refused(self):
        s = self.s
        for note in ({"P2": "wrong player"}, {"P1": " "}, {"P1": "line\nbreak"},
                     {"P1": "a" * 301}):
            with self.subTest(note=note), self.assertRaises(ValueError):
                s.record_news("fixture", "r", CUTOFF, ["P1"], [], reviewed_empty=note)
        with self.assertRaises(ValueError):
            s.record_news("fixture", "r", CUTOFF, ["P1"],
                          [("P1", "Synthetic item", "https://example.test/x", CUTOFF)],
                          reviewed_empty={"P1": "Synthetic review."})
        self.assertEqual(s.db.execute("SELECT count(*) FROM news_checks").fetchone(), (0,))

    def test_items_point_in_time_and_order(self):
        self.s.record_news("brave", "a", CUTOFF - 3 * H, ["P1", "P2"],
                           [("P1", "Older item", "https://example.test/1", CUTOFF - 5 * H)])
        self.s.record_news("brave", "b", CUTOFF - H, ["P1"],
                           [("P1", "Newer item", "https://example.test/2", CUTOFF - 2 * H)])
        self.assertIsNone(self.s.latest_news_check("P2", CUTOFF))
        self.assertEqual(self.s.latest_news_check("P1", CUTOFF), CUTOFF - H)
        self.assertEqual([i[0] for i in self.s.news_items("P1", CUTOFF)], ["Newer item", "Older item"])
        self.assertEqual([i[0] for i in self.s.news_items("P1", CUTOFF - 2 * H)], ["Older item"])
        self.assertEqual([i[0] for i in self.s.news_items("P1", CUTOFF, CUTOFF - 2 * H)], ["Newer item"])

    def test_validation_and_immutability(self):
        bad_items = [("P2", "not checked", "https://x.test", CUTOFF - H),
                     ("P1", "", "https://x.test", CUTOFF - H),
                     ("P1", "x" * 301, "https://x.test", CUTOFF - H),
                     ("P1", "two\nlines", "https://x.test", CUTOFF - H),
                     ("P1", "plain http", "http://x.test", CUTOFF - H),
                     ("P1", "space", "https://x.test/a b", CUTOFF - H),
                     ("P1", "future", "https://x.test", CUTOFF + H),
                     ("P1", "naive", "https://x.test", (CUTOFF - H).replace(tzinfo=None))]
        for item in bad_items:
            with self.assertRaises((ValueError, TypeError), msg=item[1]):
                self.s.record_news("brave", "r", CUTOFF, ["P1"], [item])
        for players in ([], ["P1", "P1"], ["nobody"]):
            with self.assertRaises(ValueError):
                self.s.record_news("brave", "r", CUTOFF, players, [])
        with self.assertRaises(ValueError):
            self.s.record_news("brave", "", CUTOFF, ["P1"], [])
        self.assertIsNone(self.s.latest_news_check("P1", CUTOFF))  # nothing partial recorded
        self.s.record_news("brave", "r", CUTOFF, ["P1"], [("P1", "ok", "https://x.test", CUTOFF)])
        for sql in ("UPDATE news_items SET headline = 'x'", "DELETE FROM news_items",
                    "UPDATE news_checks SET player_id = 'P2'", "DELETE FROM news_checks"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.db.execute(sql)


class ContextTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("LAL", Sport.NBA, "LAL")
        s.add_team("BOS", Sport.NBA, "BOS")
        s.add_player("P1", Sport.NBA, "P1")
        for i in range(15):
            s.add_game(f"h{i}", Sport.NBA, "2026-27", START - timedelta(days=i + 1), "LAL", "BOS")
        s.add_game("gT", Sport.NBA, "2026-27", START, "LAL", "BOS")
        s.record_fetch("prov", "box", CUTOFF - 48 * H, [("P1", f"h{i}", "pts", D(20)) for i in range(15)])
        s.record_lines("prov", "lines", CUTOFF - timedelta(minutes=10), [("P1", "gT", "pts", D("10.5"))])

    def all_evidence(self, at=CUTOFF - H):
        self.s.record_availability("prov", "inj", at, [("P1", "gT", "available", None)])
        self.s.record_participations("prov", "roster", at, [("P1", "gT", "LAL")])
        self.s.record_news("fixture", "news", at, ["P1"], [],
                           reviewed_empty={"P1": "Synthetic review."})

    def test_all_four_checks_drive_live_qualification(self):
        self.assertEqual(context_checks(self.s, "P1", "gT", CUTOFF).checks_verified_at, {})
        self.all_evidence()
        ev = context_checks(self.s, "P1", "gT", CUTOFF)
        self.assertEqual(set(ev.checks_verified_at), {"injury", "availability", "matchup", "news"})
        self.assertEqual(ev.availability_status, "available")
        obs = [o for o, _ in self.s.observations("P1", "pts", "2026-27", CUTOFF)]
        cand = Candidate("c", Sport.NBA, "gT", "P1", Direction.OVER,
                         summarize(Sport.NBA, obs, D("10.5"), CUTOFF), CUTOFF - timedelta(minutes=10),
                         ev.checks_verified_at, ev.availability_status, ())
        self.assertTrue(qualify(cand, CUTOFF).qualified)
        self.assertEqual(ev.covered(CUTOFF + 2 * H, 2 * H), ())  # stale three hours later

    def test_replay_coverage_requires_evidence_within_both_cutoff_bounds(self):
        evidence = ContextEvidence({
            "injury": CUTOFF + timedelta(microseconds=1),
            "availability": CUTOFF,
            "matchup": CUTOFF - 2 * H,
            "news": CUTOFF - 2 * H - timedelta(microseconds=1),
        }, "available")
        self.assertEqual(evidence.covered(CUTOFF, 2 * H), ("availability", "matchup"))

    def test_missing_evidence_stays_missing(self):
        self.s.record_participations("prov", "roster", CUTOFF - H, [("P1", "gT", "LAL")])
        ev = context_checks(self.s, "P1", "gT", CUTOFF)
        self.assertEqual(set(ev.checks_verified_at), {"matchup"})
        self.assertIsNone(ev.availability_status)
        with self.assertRaises(ValueError):
            context_checks(self.s, "P1", "gT", CUTOFF.replace(tzinfo=None))

    def test_backtest_labels(self):
        self.s.record_fetch("prov", "box", START + 3 * H, [("P1", "gT", "pts", D(25))])
        e = evaluate(self.s, "r1", "P1", "gT", "pts", Direction.OVER, CUTOFF, START + 6 * H)
        self.assertEqual(self.s.evaluations("r1")[0]["context_checks"], CONTEXT_NOT_REPLAYED)
        self.all_evidence()
        evaluate(self.s, "r2", "P1", "gT", "pts", Direction.OVER, CUTOFF, START + 6 * H)
        self.assertEqual(self.s.evaluations("r2")[0]["context_checks"], CONTEXT_REPLAYED)
        self.s.record_news("fixture", "late", CUTOFF + H, ["P1"], [],
                           reviewed_empty={"P1": "Synthetic review."})  # after cutoff: ignored
        evaluate(self.s, "r3", "P1", "gT", "pts", Direction.OVER, CUTOFF, START + 6 * H,
                 max_check_age=timedelta(minutes=30))  # all evidence now too old
        self.assertEqual(self.s.evaluations("r3")[0]["context_checks"], CONTEXT_NOT_REPLAYED)
        self.assertTrue(e.passed)

    def test_partial_label_order(self):
        self.s.record_news("fixture", "news", CUTOFF - H, ["P1"], [],
                           reviewed_empty={"P1": "Synthetic review."})
        self.s.record_availability("prov", "inj", CUTOFF - H, [("P1", "gT", "questionable", None)])
        evaluate(self.s, "r", "P1", "gT", "pts", Direction.OVER, CUTOFF, CUTOFF)
        self.assertEqual(self.s.evaluations("r")[0]["context_checks"], "partial:injury,availability,news")

    def test_news_alert(self):
        w = self.s.add_watch("t1", "P1", "gT", "pts", "over", CUTOFF - 10 * H)
        self.s.record_news("brave", "a", CUTOFF - 5 * H, ["P1"],
                           [("P1", "Old", "https://example.test/old", CUTOFF - 6 * H)])
        self.s.record_news("brave", "b", CUTOFF - 2 * H, ["P1"],
                           [("P1", "First", "https://example.test/1", CUTOFF - 3 * H),
                            ("P1", "Second", "https://example.test/2", CUTOFF - 2 * H)])
        got = [c for c in material_changes(self.s, w, "t1", CUTOFF - 4 * H, CUTOFF)
               if c.kind == "news_item_added"]
        self.assertEqual(got, [Change("news_item_added", None, "First | https://example.test/1"),
                               Change("news_item_added", None, "Second | https://example.test/2")])


if __name__ == "__main__":
    unittest.main()
