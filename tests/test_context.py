import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.alerts import Change, material_changes
from sportsodds.backtest import CONTEXT_NOT_REPLAYED, CONTEXT_REPLAYED, evaluate
from sportsodds.context import context_checks
from sportsodds.history import Sport, summarize
from sportsodds.precision import Candidate, Direction, qualify
from sportsodds.store import Store

START = datetime(2026, 12, 2, 0, tzinfo=timezone.utc)
CUTOFF = START - timedelta(hours=1)
H = timedelta(hours=1)


class NewsStoreTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_player("P1", Sport.NBA, "P1")
        s.add_player("P2", Sport.NBA, "P2")

    def test_check_without_items_counts(self):
        self.assertIsNone(self.s.latest_news_check("P1", CUTOFF))
        self.s.record_news("brave", "q=P1", CUTOFF - H, ["P1"], [])
        self.assertEqual(self.s.latest_news_check("P1", CUTOFF), CUTOFF - H)
        self.assertIsNone(self.s.latest_news_check("P1", CUTOFF - 2 * H))
        self.assertIsNone(self.s.latest_news_check("P2", CUTOFF))

    def test_items_point_in_time_and_order(self):
        self.s.record_news("brave", "a", CUTOFF - 3 * H, ["P1", "P2"],
                           [("P1", "Older item", "https://example.test/1", CUTOFF - 5 * H)])
        self.s.record_news("brave", "b", CUTOFF - H, ["P1"],
                           [("P1", "Newer item", "https://example.test/2", CUTOFF - 2 * H)])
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
        self.s.record_news("brave", "news", at, ["P1"], [])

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
        self.s.record_news("brave", "late", CUTOFF + H, ["P1"], [])  # after cutoff: ignored
        evaluate(self.s, "r3", "P1", "gT", "pts", Direction.OVER, CUTOFF, START + 6 * H,
                 max_check_age=timedelta(minutes=30))  # all evidence now too old
        self.assertEqual(self.s.evaluations("r3")[0]["context_checks"], CONTEXT_NOT_REPLAYED)
        self.assertTrue(e.passed)

    def test_partial_label_order(self):
        self.s.record_news("brave", "news", CUTOFF - H, ["P1"], [])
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
