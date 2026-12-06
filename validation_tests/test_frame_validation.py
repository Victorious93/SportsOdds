import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pandas as pd

from sportsodds.frame_validation import validate_stat_frame
from sportsodds.history import Sport
from sportsodds.store import Store

R = datetime(2026, 12, 5, tzinfo=timezone.utc)
OK_AT = "2026-12-02T00:00:00+00:00"


def row(game, value="10", played_at=OK_AT, player="p", metric="pts"):
    return {"player_id": player, "game_id": game, "metric": metric, "value": value,
            "played_at": played_at}


class FrameValidationTests(unittest.TestCase):
    def test_accepts_exact_decimals_and_keeps_missing_as_none(self):
        r = validate_stat_frame(pd.DataFrame([row("g1", "20.5"), row("g2", None), row("g3", "")]), R)
        self.assertEqual(r.accepted, (("p", "g1", "pts", D("20.5")), ("p", "g2", "pts", None),
                                      ("p", "g3", "pts", None)))
        self.assertEqual(r.quarantined, ())

    def test_quarantines_bad_rows_with_reasons(self):
        rows = [row("g1"),
                row("g2", "NaN"), row("g3", "Infinity"), row("g4", 12.5), row("g5", "x" * 41),
                row("g6", played_at="2026-12-02T00:00:00"),       # naive
                row("g7", played_at="2026-12-06T00:00:00+00:00"),  # after retrieval
                row("g8", player=""), row("g9", player=" p"), row("g10", metric="a\nb")]
        r = validate_stat_frame(pd.DataFrame(rows), R)
        self.assertEqual([a[1] for a in r.accepted], ["g1"])
        got = dict(r.quarantined)
        self.assertEqual(sorted(got), list(range(1, 10)))
        self.assertEqual(got[3], ("value not exact finite decimal text",))  # float refused
        self.assertEqual(got[5], ("played_at not a timezone-aware ISO timestamp",))
        self.assertEqual(got[6], ("played_at not before retrieval",))
        self.assertEqual(got[7], ("invalid identifier",))

    def test_conflicting_duplicates_all_quarantined(self):
        r = validate_stat_frame(pd.DataFrame([row("g1", "7"), row("g1", "8"), row("g2")]), R)
        self.assertEqual([a[1] for a in r.accepted], ["g2"])
        self.assertEqual(r.quarantined, ((0, ("duplicate or conflicting (player, game, metric)",)),
                                         (1, ("duplicate or conflicting (player, game, metric)",))))

    def test_schema_drift_rejects_frame(self):
        df = pd.DataFrame([row("g1")])
        for bad in (df.drop(columns=["value"]), df.assign(extra=1)):
            with self.assertRaises(ValueError):
                validate_stat_frame(bad, R)
        with self.assertRaises(ValueError):
            validate_stat_frame(df, R.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            validate_stat_frame([row("g1")], R)

    def test_accepted_rows_feed_store(self):
        s = Store()
        self.addCleanup(s.close)
        s.add_team("a", Sport.NBA, "A")
        s.add_team("b", Sport.NBA, "B")
        s.add_player("p", Sport.NBA, "P")
        s.add_game("g1", Sport.NBA, "2026-27", R - timedelta(days=3), "a", "b")
        r = validate_stat_frame(pd.DataFrame([row("g1", "21")]), R)
        s.record_fetch("offline", "fixture:frame", R, list(r.accepted))
        obs = s.observations("p", "pts", "2026-27", R + timedelta(seconds=1))
        self.assertEqual([(o.game_id, o.value) for o, _ in obs], [("g1", D("21"))])


if __name__ == "__main__":
    unittest.main()
