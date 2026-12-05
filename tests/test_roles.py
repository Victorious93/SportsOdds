import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.history import Sport, summarize
from sportsodds.precision import Direction, history_rule
from sportsodds.store import Store

NOW = datetime(2026, 9, 1, tzinfo=timezone.utc)
SEASON = "2026"


class PitchingRoleTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("NYY", Sport.MLB, "NYY")
        s.add_team("BOS", Sport.MLB, "BOS")
        s.add_team("LAL", Sport.NBA, "LAL")
        s.add_team("BKN", Sport.NBA, "BKN")
        s.add_player("SP", Sport.MLB, "Pitcher")
        s.add_player("PG", Sport.NBA, "Guard")
        s.add_game("nba", Sport.NBA, "2026-27", NOW - timedelta(days=1), "LAL", "BKN")
        # 20 appearances, newest first: every 4th (i % 4 == 3) is relief.
        self.roles = {f"g{i}": "relief" if i % 4 == 3 else "start" for i in range(20)}
        for i in range(20):
            s.add_game(f"g{i}", Sport.MLB, SEASON, NOW - timedelta(days=i + 1), "NYY", "BOS")
        # Strikeouts: starts 7, relief appearances 1.
        s.record_fetch("prov", "box", NOW - timedelta(days=1, hours=-6),
                       [("SP", g, "p_k", D(7) if r == "start" else D(1)) for g, r in self.roles.items()])

    def record(self, roles=None, at=NOW - timedelta(hours=1)):
        roles = self.roles if roles is None else roles
        return self.s.record_pitching_roles("prov", "roles", at, [("SP", g, r) for g, r in roles.items()])

    def rule(self, rows):
        windows = summarize(Sport.MLB, [o for o, _ in rows], D("5.5"), NOW)
        return history_rule(windows, Direction.OVER)

    def test_starts_only_window(self):
        self.record()
        mixed = self.s.observations("SP", "p_k", SEASON, NOW)
        self.assertFalse(self.rule(mixed).passed)   # relief outings drag the 15-game count down
        starts, unknown = self.s.observations_by_role("SP", "p_k", SEASON, NOW, "start")
        self.assertEqual((len(starts), unknown), (15, []))
        self.assertTrue(self.rule(starts).passed)
        relief, _ = self.s.observations_by_role("SP", "p_k", SEASON, NOW, "relief")
        self.assertEqual({o.value for o, _ in relief}, {D(1)})
        self.assertEqual(len(relief), 5)

    def test_unknown_roles_reported_not_dropped(self):
        known = {g: r for g, r in self.roles.items() if g not in ("g0", "g5")}
        self.record(known)
        starts, unknown = self.s.observations_by_role("SP", "p_k", SEASON, NOW, "start")
        self.assertEqual(unknown, ["g0", "g5"])
        self.assertNotIn("g0", [o.game_id for o, _ in starts])
        # Nothing known before roles were recorded: every game is unknown.
        _, unknown = self.s.observations_by_role("SP", "p_k", SEASON, NOW - timedelta(hours=2), "start")
        self.assertEqual(len(unknown), 20)

    def test_later_correction_wins_point_in_time(self):
        self.record()
        self.s.record_pitching_roles("prov", "fix", NOW - timedelta(minutes=30), [("SP", "g0", "relief")])
        starts, _ = self.s.observations_by_role("SP", "p_k", SEASON, NOW, "start")
        self.assertNotIn("g0", [o.game_id for o, _ in starts])
        before, _ = self.s.observations_by_role("SP", "p_k", SEASON, NOW - timedelta(minutes=45), "start")
        self.assertIn("g0", [o.game_id for o, _ in before])

    def test_validation(self):
        for rows in ([("SP", "g0", "closer")], [("PG", "nba", "start")], [("SP", "nba", "start")],
                     [("SP", "g0", "start"), ("SP", "missing", "start")]):
            with self.assertRaises(ValueError):
                self.s.record_pitching_roles("prov", "r", NOW, rows)
        with self.assertRaises(ValueError):
            self.s.record_pitching_roles("prov", "", NOW, [])
        with self.assertRaises(ValueError):
            self.s.observations_by_role("SP", "p_k", SEASON, NOW, "closer")
        _, unknown = self.s.observations_by_role("SP", "p_k", SEASON, NOW, "start")
        self.assertEqual(len(unknown), 20)  # failed batches recorded nothing
        self.record()
        for sql in ("UPDATE pitching_roles SET role = 'start'", "DELETE FROM pitching_roles"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.db.execute(sql)


if __name__ == "__main__":
    unittest.main()
