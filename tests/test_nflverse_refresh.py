import gzip
import io
import os
import tempfile
import unittest
import urllib.error
from datetime import timedelta
from email.message import Message
from unittest import mock

from sportsodds import nflverse_refresh as nf
from sportsodds import transport
from sportsodds.store import Store

from test_odds_api_nfl import GAME, NOW, ROSTER, SCHEDULE

RENAMED = SCHEDULE.replace(b"2026-12-13,Sunday,16:25", b"2026-12-13,Sunday,20:20")


class RefreshTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = os.path.join(tmp.name, "research.sqlite")
        self.assets = {"games.csv.gz": gzip.compress(SCHEDULE),
                       "roster_weekly_2026.csv.gz": gzip.compress(ROSTER)}
        self.asked = []

    def download(self, tag, asset):
        self.asked.append((tag, asset))
        return self.assets[asset]

    def run_cli(self, *argv, clock=lambda: NOW):
        out = io.StringIO()
        code = nf.main(["--db", self.db, *argv], download=self.download, clock=clock, out=out)
        return code, out.getvalue()

    def test_imports_schedule_and_rosters(self):
        code, text = self.run_cli()
        self.assertEqual(code, 0, text)
        self.assertEqual(self.asked, [("schedules", "games.csv.gz"),
                                      ("weekly_rosters", "roster_weekly_2026.csv.gz")])
        self.assertIn("schedule: ok; 2 added", text)
        self.assertIn("rosters 2026: ok; 4 pre-game rows, 4 new players", text)
        self.assertIn("CC BY 4.0", text)
        s = Store(self.db)
        try:
            self.assertIsNotNone(s.game(GAME))
            teams = s.db.execute("SELECT COUNT(*) FROM participations WHERE game_id = ?",
                                 (GAME,)).fetchone()[0]
        finally:
            s.close()
        self.assertEqual(teams, 4)

    def test_rerun_is_a_new_snapshot(self):
        self.assertEqual(self.run_cli()[0], 0)
        code, text = self.run_cli(clock=lambda: NOW + timedelta(hours=1))
        self.assertEqual(code, 0, text)
        self.assertIn("0 added, 2 unchanged", text)
        self.assertIn("4 pre-game rows, 0 new players", text)

    def test_flexed_kickoff_is_applied(self):
        self.assertEqual(self.run_cli()[0], 0)
        self.assets["games.csv.gz"] = gzip.compress(RENAMED)
        code, text = self.run_cli(clock=lambda: NOW + timedelta(hours=1))
        self.assertEqual(code, 0, text)
        self.assertIn("0 added, 1 unchanged, 1 kickoffs moved", text)
        self.assertIn("rosters 2026: ok; 4 pre-game rows", text)

    def test_conflicting_schedule_refused_but_keeps_rosters(self):
        self.assertEqual(self.run_cli()[0], 0)
        # The played game moving its kickoff is still a conflict.
        played = SCHEDULE.replace(b"2026-12-03,Thursday,20:15", b"2026-12-03,Thursday,21:15")
        self.assets["games.csv.gz"] = gzip.compress(played)
        code, text = self.run_cli(clock=lambda: NOW + timedelta(hours=1))
        self.assertEqual(code, 1)
        self.assertIn("schedule: refused", text)
        self.assertIn("rosters 2026: ok; 4 pre-game rows", text)

    def test_bad_assets_refused(self):
        self.assets["games.csv.gz"] = b"not gzip"
        code, text = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("invalid gzip", text)
        with self.assertRaises(ValueError):
            nf.gunzip(gzip.compress(b"x" * 11), 10)
        with self.assertRaises(ValueError):
            nf.roster_asset(1998)

    def test_season_defaults_follow_the_nfl_year(self):
        self.run_cli(clock=lambda: NOW.replace(year=2027, month=1, day=5))
        self.assertEqual(self.asked[-1], ("weekly_rosters", "roster_weekly_2026.csv.gz"))


def _redirect(location):
    headers = Message()
    if location is not None:
        headers["Location"] = location
    return urllib.error.HTTPError("https://github.com/x", 302, "Found", headers, None)


class DownloadTests(unittest.TestCase):
    def opener_raising(self, exc):
        opener = mock.Mock()
        opener.open.side_effect = exc
        return mock.patch.object(nf.urllib.request, "build_opener", return_value=opener)

    def test_follows_one_redirect_to_github_asset_host(self):
        target = "https://release-assets.githubusercontent.com/a/b?sig=s"
        with self.opener_raising(_redirect(target)), \
                mock.patch.object(nf.transport, "get") as get:
            get.return_value = transport.Response("r", target, 200, b"data")
            self.assertEqual(nf.download("schedules", "games.csv.gz"), b"data")
        req = get.call_args.args[0]
        self.assertEqual((req.url, req.allowed_hosts, req.credential),
                         (target, frozenset({"release-assets.githubusercontent.com"}), None))

    def test_refuses_other_targets_and_names(self):
        for location in ("https://evil.example/a", "http://release-assets.githubusercontent.com/a",
                         None):
            with self.opener_raising(_redirect(location)), \
                    mock.patch.object(nf.transport, "get") as get:
                with self.assertRaises(transport.TransportError):
                    nf.download("schedules", "games.csv.gz")
                get.assert_not_called()
        with self.opener_raising(urllib.error.HTTPError("u", 404, "x", Message(), None)):
            with self.assertRaises(transport.TransportError):
                nf.download("schedules", "games.csv.gz")
        for tag, asset in (("../x", "games.csv.gz"), ("schedules", "games.csv"),
                           ("schedules", "a/b.csv.gz")):
            with self.assertRaises(ValueError):
                nf.download(tag, asset)


if __name__ == "__main__":
    unittest.main()
