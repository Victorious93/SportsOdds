import sqlite3
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.backtest import COVERAGE_NOT_CHECKED, COVERAGE_VERIFIED, evaluate, run_universe
from sportsodds.calibration import breakdown
from sportsodds.eligibility import CoverageManifest, Eligibility, Event, Scope
from sportsodds.history import Sport
from sportsodds.precision import Direction
from sportsodds.store import Store

DAY = datetime(2026, 12, 2, tzinfo=timezone.utc)
CUTOFF = DAY - timedelta(hours=1)
H = timedelta(hours=1)


def manifest(player, cutoff, complete=True):
    events = tuple(Event(f"{player}h{i}", Sport.NBA, "2026-27", DAY - timedelta(days=i + 1),
                         Eligibility.ELIGIBLE, "verified appearance", f"ev:{player}{i}",
                         DAY - timedelta(days=i + 1) + 3 * H) for i in range(15))
    return CoverageManifest(player, Sport.NBA, "2026-27", Scope.ALL, cutoff, events,
                            "fixture:universe", cutoff, complete)


class StrictReplayTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("LAL", Sport.NBA, "LAL")
        s.add_team("BOS", Sport.NBA, "BOS")
        s.add_game("gT", Sport.NBA, "2026-27", DAY, "LAL", "BOS")
        for p in ("P1", "P2"):
            s.add_player(p, Sport.NBA, p)
            for i in range(15):
                s.add_game(f"{p}h{i}", Sport.NBA, "2026-27", DAY - timedelta(days=i + 1), "LAL", "BOS")
            s.record_fetch("prov", "box", CUTOFF - 12 * H, [(p, f"{p}h{i}", "pts", D(20)) for i in range(15)])
        s.record_lines("prov", "l", CUTOFF - timedelta(minutes=10),
                       [("P1", "gT", "pts", D("10.5")), ("P2", "gT", "pts", D("10.5"))])
        s.record_fetch("prov", "box", DAY + 3 * H, [("P1", "gT", "pts", D(25)), ("P2", "gT", "pts", D(25))])
        self.done = DAY + 6 * H

    def test_verified_and_unverified(self):
        e = evaluate(self.s, "r", "P1", "gT", "pts", Direction.OVER, CUTOFF, self.done,
                     manifest=manifest("P1", CUTOFF))
        self.assertEqual((e.passed, e.result), (True, "hit"))
        e = evaluate(self.s, "r", "P1", "gT", "pts", Direction.OVER, CUTOFF, self.done,
                     manifest=manifest("P1", CUTOFF, complete=False))
        self.assertFalse(e.passed)
        self.assertIn("event universe not independently verified", e.reasons)
        evaluate(self.s, "r", "P1", "gT", "pts", Direction.OVER, CUTOFF, self.done)
        self.assertEqual([r["coverage"] for r in self.s.evaluations("r")],
                         [COVERAGE_VERIFIED, "unverified: event universe not independently verified",
                          COVERAGE_NOT_CHECKED])

    def test_manifest_must_match_cutoff(self):
        with self.assertRaises(ValueError):  # a manifest for another time is refused
            evaluate(self.s, "r", "P1", "gT", "pts", Direction.OVER, CUTOFF, self.done,
                     manifest=manifest("P1", CUTOFF - H))
        self.assertEqual(self.s.evaluations("r"), [])

    def test_universe_with_manifest_at(self):
        seen = []

        def manifest_at(player_id, season, cutoff):
            seen.append((player_id, season, cutoff))
            return manifest(player_id, cutoff) if player_id == "P1" else None
        r = run_universe(self.s, "u", Sport.NBA, "pts", DAY - H, DAY + H, H, self.done,
                         manifest_at=manifest_at)
        self.assertEqual(r.evaluated, 4)
        self.assertEqual(seen, [("P1", "2026-27", CUTOFF), ("P2", "2026-27", CUTOFF)])
        recs = self.s.evaluations("u")
        self.assertEqual([(x["player_id"], x["direction"], x["passed"], x["coverage"]) for x in recs],
                         [("P1", "over", 1, COVERAGE_VERIFIED), ("P1", "under", 0, COVERAGE_VERIFIED),
                          ("P2", "over", 0, "unverified: no coverage manifest known at cutoff"),
                          ("P2", "under", 0, "unverified: no coverage manifest known at cutoff")])
        b = {x.key: x.records for x in breakdown(self.s, "u", "coverage")}
        self.assertEqual(b, {"verified": 2, "unverified": 2, "not_checked": 0})

    def test_universe_strict_failure_is_all_or_nothing(self):
        def bad(player_id, season, cutoff):
            return replace(manifest(player_id, cutoff), player_id="other") if player_id == "P2" \
                else manifest(player_id, cutoff)
        with self.assertRaises(ValueError):
            run_universe(self.s, "u", Sport.NBA, "pts", DAY - H, DAY + H, H, self.done, manifest_at=bad)
        self.assertEqual(self.s.evaluations("u"), [])


class NestedTransactionTests(unittest.TestCase):
    def test_inner_failure_rolls_back_inner_only(self):
        s = Store()
        self.addCleanup(s.close)
        with s._tx():
            s.add_team("A", Sport.NBA, "A")
            with self.assertRaises(sqlite3.IntegrityError):
                with s._tx():
                    s.add_team("B", Sport.NBA, "B")
                    s.add_team("A", Sport.NBA, "dup")  # primary key conflict
        teams = [r[0] for r in s.db.execute("SELECT team_id FROM teams ORDER BY team_id")]
        self.assertEqual(teams, ["A"])
        self.assertFalse(s.db.in_transaction)


if __name__ == "__main__":
    unittest.main()
