import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.history import Sport
from sportsodds.precision import Direction
from sportsodds.research import matchup_splits
from sportsodds.store import Store

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
SEASON = "2026-27"


class ParticipationTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        for t in ("LAL", "BOS", "NYK"):
            s.add_team(t, Sport.NBA, t)
        s.add_team("NYY", Sport.MLB, "NYY")
        s.add_player("P1", Sport.NBA, "Player One")
        s.add_player("B1", Sport.MLB, "Batter")
        # 16 games: even i at home vs BOS, odd i away at NYK; g15 is outside the window.
        for i in range(16):
            home, away = ("LAL", "BOS") if i % 2 == 0 else ("NYK", "LAL")
            s.add_game(f"g{i}", Sport.NBA, SEASON, NOW - timedelta(days=i + 1), home, away)
        values = [D(20) if i % 2 == 0 else D(8) for i in range(16)]
        values[2] = None  # eligible game with no value
        s.record_fetch("prov", "box", NOW - timedelta(hours=5),
                       [("P1", f"g{i}", "pts", values[i]) for i in range(16)])

    def record_all(self, at=NOW - timedelta(hours=4), skip=()):
        return self.s.record_participations(
            "prov", "rosters", at, [("P1", f"g{i}", "LAL") for i in range(16) if i not in skip])

    def splits(self, direction=Direction.OVER, as_of=NOW):
        obs = [o for o, _ in self.s.observations("P1", "pts", SEASON, as_of)]
        ctx = self.s.game_context("P1", [o.game_id for o in obs], as_of)
        return matchup_splits(Sport.NBA, obs, D("10.5"), direction, as_of, ctx)

    def test_game_context(self):
        self.record_all()
        ctx = self.s.game_context("P1", ["g0", "g1", "g0", "missing"], NOW)
        self.assertEqual(ctx, {"g0": ("LAL", "BOS", True), "g1": ("LAL", "NYK", False)})
        # Not known before it was recorded (no look-ahead).
        self.assertEqual(self.s.game_context("P1", ["g0"], NOW - timedelta(hours=5)), {})

    def test_validation_and_atomicity(self):
        for rows in ([("P1", "g0", "NYK")],   # team not in that game
                     [("P1", "g0", "NYY")],   # other sport
                     [("B1", "g0", "LAL")],   # player from other sport
                     [("P1", "g0", "LAL"), ("P1", "nope", "LAL")]):
            with self.assertRaises(ValueError):
                self.s.record_participations("prov", "r", NOW, rows)
        with self.assertRaises(ValueError):
            self.s.record_participations("prov", "", NOW, [])
        self.assertEqual(self.s.game_context("P1", ["g0"], NOW), {})
        self.record_all()
        for sql in ("UPDATE participations SET team_id = 'BOS'", "DELETE FROM participations"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.db.execute(sql)

    def test_venue_and_opponent_splits(self):
        self.record_all()
        sp = self.splits()
        home, away = sp.venue
        # Window = g0..g14: home g0,g2..g14 (8 games, g2 missing), away g1..g13 (7 games).
        self.assertEqual((home.key, home.games, home.observed, home.missing, home.hits),
                         ("home", 8, 7, 1, 7))
        self.assertEqual((away.key, away.games, away.observed, away.hits, away.median_margin),
                         ("away", 7, 7, 0, D("-2.5")))
        self.assertEqual([g.key for g in sp.opponent], ["BOS", "NYK"])
        self.assertEqual(sp.unknown_context, 0)
        self.assertFalse(home.small_sample)
        under = self.splits(Direction.UNDER)
        self.assertEqual([g.hits for g in under.venue], [0, 7])

    def test_unknown_context_never_guessed(self):
        self.record_all(skip={0, 1, 3})
        sp = self.splits()
        self.assertEqual([g.key for g in sp.venue], ["home", "away", "unknown"])
        self.assertEqual(sp.venue[2].games, 3)
        self.assertEqual(sp.opponent[-1].key, "unknown")
        self.assertEqual(sp.unknown_context, 3)
        self.assertTrue(sp.venue[2].small_sample)

    def test_direction_validated(self):
        with self.assertRaises(ValueError):
            self.splits(direction="over")


if __name__ == "__main__":
    unittest.main()
