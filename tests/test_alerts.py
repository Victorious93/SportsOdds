import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.alerts import Change, material_changes
from sportsodds.history import Sport
from sportsodds.store import Store

START = datetime(2026, 9, 1, 23, tzinfo=timezone.utc)
T0 = START - timedelta(hours=6)
H = timedelta(hours=1)


class WatchStoreTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("NYY", Sport.MLB, "NYY")
        s.add_team("BOS", Sport.MLB, "BOS")
        s.add_team("LAL", Sport.NBA, "LAL")
        s.add_player("SP", Sport.MLB, "Pitcher")
        s.add_player("PG", Sport.NBA, "Guard")
        s.add_game("gT", Sport.MLB, "2026", START, "NYY", "BOS")

    def test_add_remove_active_and_tenant_scope(self):
        w = self.s.add_watch("t1", "SP", "gT", "p_k", "over", T0)
        self.assertEqual(self.s.active_watches("t1", T0), [w])
        self.assertEqual(self.s.active_watches("t2", T0), [])
        self.assertEqual(self.s.active_watches("t1", T0 - H), [])
        self.assertIsNone(self.s.watch(w, "t2"))
        with self.assertRaises(ValueError):
            self.s.remove_watch(w, "t2", T0 + H)     # other tenant
        self.s.remove_watch(w, "t1", T0 + H)
        self.assertEqual(self.s.active_watches("t1", T0 + H), [])
        self.assertEqual(self.s.active_watches("t1", T0), [w])  # history kept
        with self.assertRaises(ValueError):
            self.s.remove_watch(w, "t1", T0 + 2 * H)  # already removed

    def test_validation_and_immutability(self):
        for args in (("t1", "PG", "gT", "pts", "over"), ("t1", "SP", "nope", "p_k", "over")):
            with self.assertRaises(ValueError):
                self.s.add_watch(*args, T0)
        for args in (("", "SP", "gT", "p_k", "over"), ("t1", "SP", "gT", "p_k", "sideways"),
                     ("t1", "SP", "gT", "", "over")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.add_watch(*args, T0)
        w = self.s.add_watch("t1", "SP", "gT", "p_k", "over", T0)
        for sql in ("DELETE FROM watches", "UPDATE watches SET metric = 'x'",
                    f"UPDATE watches SET removed_at = '{(T0 - H).isoformat()}'"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.db.execute(sql)
        self.s.remove_watch(w, "t1", T0)
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.db.execute("UPDATE watches SET removed_at = NULL")


class MaterialChangeTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("NYY", Sport.MLB, "NYY")
        s.add_team("BOS", Sport.MLB, "BOS")
        s.add_player("SP", Sport.MLB, "Pitcher")
        for i in range(15):
            s.add_game(f"h{i}", Sport.MLB, "2026", START - timedelta(days=i + 1), "NYY", "BOS")
        s.add_game("gT", Sport.MLB, "2026", START, "NYY", "BOS")
        # 13 of 15 history values are 7 strikeouts, 2 are 3.
        s.record_fetch("prov", "box", T0 - 24 * H,
                       [("SP", f"h{i}", "p_k", D(3) if i in (0, 1) else D(7)) for i in range(15)])
        self.w = s.add_watch("t1", "SP", "gT", "p_k", "over", T0)

    def line(self, value, at):
        self.s.record_lines("prov", "lines", at, [("SP", "gT", "p_k", D(value))])

    def changes(self, since=T0, until=START + 6 * H, **kw):
        return material_changes(self.s, self.w, "t1", since, until, **kw)

    def test_line_first_seen_then_moved(self):
        self.line("5.5", T0 + H)
        self.assertEqual(self.changes(until=T0 + 2 * H)[:1], [Change("line_first_seen", None, "5.5")])
        self.line("5.5", T0 + 2 * H)
        self.line("6", T0 + 3 * H)   # +0.5 counts at the default threshold
        self.assertIn(Change("line_moved", "5.5", "6"), self.changes(T0 + 2 * H, T0 + 4 * H))
        self.assertNotIn("line_moved",
                         [c.kind for c in self.changes(T0 + 2 * H, T0 + 4 * H, line_move=D(1))])

    def test_rule_flip_from_line_move(self):
        self.line("5.5", T0 + H)        # 13/15 over 5.5: pass
        self.line("7.5", T0 + 2 * H)    # 0/15 over 7.5: fail
        kinds = {c.kind: c for c in self.changes(T0 + H, T0 + 3 * H)}
        self.assertEqual(kinds["rule_changed"], Change("rule_changed", "pass", "fail"))

    def test_rule_flip_from_stat_correction(self):
        self.line("5.5", T0 + H)
        self.s.record_fetch("prov", "fix", T0 + 2 * H, [("SP", "h5", "p_k", D(2))])  # now 12/15
        self.assertIn(Change("rule_changed", "pass", "fail"), self.changes(T0 + H, T0 + 3 * H))

    def test_post_start_lines_ignored(self):
        self.line("5.5", T0 + H)
        self.line("9.5", START + H)     # in-game line must not count
        kinds = [c.kind for c in self.changes(T0 + 2 * H, START + 2 * H)]
        self.assertNotIn("line_moved", kinds)
        self.assertNotIn("rule_changed", kinds)

    def test_result_role_and_team(self):
        self.s.record_pitching_roles("prov", "roles", T0 + H, [("SP", "gT", "start")])
        self.s.record_participations("prov", "roster", T0 + H, [("SP", "gT", "NYY")])
        self.s.record_fetch("prov", "box", START + 4 * H, [("SP", "gT", "p_k", D(8))])
        got = self.changes()
        self.assertIn(Change("result_recorded", None, "8"), got)
        self.assertIn(Change("role_recorded", None, "start"), got)
        self.assertIn(Change("team_recorded", None, "NYY"), got)
        self.s.record_fetch("prov", "fix", START + 5 * H, [("SP", "gT", "p_k", D(9))])
        self.s.record_pitching_roles("prov", "fix", START + 5 * H, [("SP", "gT", "relief")])
        got = self.changes(START + 4 * H, START + 6 * H)
        self.assertEqual(got, [Change("result_corrected", "8", "9"),
                               Change("role_changed", "start", "relief")])

    def test_no_changes_and_inactive_watch(self):
        self.assertEqual(self.changes(T0, T0 + H), [])
        self.s.remove_watch(self.w, "t1", T0 + 2 * H)
        self.line("5.5", T0 + 3 * H)
        self.assertEqual(self.changes(T0, T0 + 4 * H), [])

    def test_validation(self):
        for kw in (dict(since=T0, until=T0), dict(until=(T0 + H).replace(tzinfo=None)),
                   dict(line_move=D(0)), dict(line_move=D("NaN"))):
            with self.assertRaises(ValueError, msg=kw):
                self.changes(**kw)
        with self.assertRaises(ValueError):
            material_changes(self.s, self.w, "t2", T0, T0 + H)  # other tenant


if __name__ == "__main__":
    unittest.main()
