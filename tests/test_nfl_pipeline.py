"""End-to-end NFL pipeline on synthetic data.

nflverse schedule import -> nflverse weekly stats import -> admitted coverage
manifest (ChatGPT's publisher/archive) -> strict ``run_universe`` replay.
Checks that the pieces agree on scoped IDs, seasons and timing.
"""
import hashlib
import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds import nflverse_schedule as ns
from sportsodds import nflverse_stats as st
from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.backtest import COVERAGE_VERIFIED, run_universe
from sportsodds.history import Sport
from sportsodds.manifest_import import PURPOSE as COVERAGE_PURPOSE, ManifestPublisher
from sportsodds.manifest_store import ManifestArchive
from sportsodds.session_policy import Session
from sportsodds.store import Store

OPP = ["DEN", "LV", "LAC", "BUF", "CIN", "BAL", "PIT", "CLE"]
SEASON = "2025"  # a past season: the archive refuses knowledge times after the real clock
WEEK1 = datetime(2025, 9, 14, 17, tzinfo=timezone.utc)      # 13:00 EDT
TARGET = datetime(2026, 1, 4, 18, tzinfo=timezone.utc)      # week 17, 13:00 EST
CUTOFF = TARGET - timedelta(hours=1)
PLAYER = "00-0000042"
H = timedelta(hours=1)


def games():
    """(source game_id, week, kickoff UTC, away, home) for weeks 1..17 of KC."""
    out = []
    for week in range(1, 18):
        kick = TARGET if week == 17 else WEEK1 + timedelta(weeks=week - 1)
        opp = OPP[week % len(OPP)]
        away, home = ("KC", opp) if week % 2 else (opp, "KC")
        out.append((f"{SEASON}_{week:02d}_{away}_{home}", week, kick, away, home))
    return out


def schedule_csv(played_through):
    rows = ["game_id,season,game_type,week,gameday,weekday,gametime,away_team,away_score,"
            "home_team,home_score,location"]
    for gid, week, kick, away, home in games():
        local = kick.astimezone(ns.EASTERN)
        score = "20,{h},24" if week <= played_through else ",{h},"
        rows.append(f"{gid},{SEASON},REG,{week},{local:%Y-%m-%d},{local:%A},{local:%H:%M},{away},"
                    + score.format(h=home) + ",Home")
    return ("\n".join(rows) + "\n").encode()


def stats_csv(weeks, yards):
    header = ["player_id", "player_display_name", "season", "week", "season_type", "game_id",
              "team", "opponent_team", *st.METRICS]
    rows = [",".join(header)]
    for gid, week, _, away, home in games():
        if week in weeks:
            vals = {m: "0" for m in st.METRICS} | {"receiving_yards": str(yards(week))}
            opp = home if away == "KC" else away
            rows.append(",".join([PLAYER, "Test WR", SEASON, str(week), "REG", gid, "KC", opp,
                                  *(vals[m] for m in st.METRICS)]))
    return ("\n".join(rows) + "\n").encode()


class NflPipelineTests(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        self.addCleanup(self.s.close)
        self.archive = ManifestArchive()
        self.addCleanup(self.archive.close)
        self.s.save_session(Session("s", "t", frozenset(), True))
        self.now = None
        self.a = ArtifactAdmission(self.s, clock=lambda: self.now)

    def admit(self, gid, source, purpose, body, acquired, start, end):
        self.a.approve(ArtifactGrant(gid, "t", "s", source, "rev", f"{gid}.bin", purpose,
                                     hashlib.sha256(body).hexdigest(), 1 << 20, "CC-BY-4.0",
                                     "decision #82/#84", "operator", acquired, start, end,
                                     acquired + timedelta(days=30), True))

    def at(self, t):
        self.now = t
        return t

    def test_schedule_stats_manifest_replay(self):
        played = games()[:16]
        # 1. schedule snapshot after week 16, before week 17
        acquired = played[-1][2] + 6 * H
        self.at(acquired + timedelta(minutes=5))
        body = schedule_csv(16)
        self.admit("sched", ns.SOURCE_ID, ns.PURPOSE, body, acquired, WEEK1, acquired)
        stored = ns.store_schedule(self.s, ns.import_schedule(self.a, "t", "s", "sched", body,
                                                              as_of=self.now))
        self.assertEqual(len(stored.added), 17)

        # 2. weekly stats for weeks 1..16 (all 80+ receiving yards)
        body = stats_csv(range(1, 17), lambda w: 80 + w % 3)
        self.admit("wk16", st.SOURCE_ID, st.PURPOSE, body, acquired, WEEK1, acquired)
        st.import_player_stats(self.a, self.s, "t", "s", "wk16", body, as_of=self.now)

        # 3. independently verified coverage published before the cutoff
        pid = st.player_id(PLAYER)
        events = [{"game_id": ns.game_id(gid), "scheduled_at": kick.isoformat(),
                   "status": "eligible", "reason": "fixture: active and recorded",
                   "source_ref": f"fixture:participation:{gid}",
                   "known_at": (kick + 4 * H).isoformat()} for gid, _, kick, _, _ in played]
        manifest = json.dumps({
            "version": 1, "player_id": pid, "sport": "NFL", "season": SEASON, "scope": "all",
            "cutoff": CUTOFF.isoformat(), "verified_at": acquired.isoformat(),
            "universe_source": "fixture:complete-participation", "universe_complete": True,
            "events": events}).encode()
        self.admit("cov", "fixture-coverage", COVERAGE_PURPOSE, manifest, acquired, WEEK1,
                   acquired)
        ManifestPublisher(self.a, self.archive, tenant_id="t",
                          trusted_source_ids=frozenset({"fixture-coverage"})).publish(
            "s", "cov", manifest)

        # 4. a line known shortly before the cutoff; result recorded after the game
        target = ns.game_id(games()[16][0])
        self.s.record_lines("fixture", "line", CUTOFF - timedelta(minutes=10),
                            [(pid, target, "receiving_yards", D("59.5"))])
        late = self.at(TARGET + 8 * H)
        body = schedule_csv(17)
        self.admit("sched2", ns.SOURCE_ID, ns.PURPOSE, body, TARGET + 6 * H, WEEK1, TARGET + 6 * H)
        again = ns.store_schedule(self.s, ns.import_schedule(self.a, "t", "s", "sched2", body,
                                                             as_of=late))
        self.assertEqual((len(again.added), len(again.unchanged)), (0, 17))
        body = stats_csv({17}, lambda w: 95)
        self.admit("wk17", st.SOURCE_ID, st.PURPOSE, body, TARGET + 6 * H, TARGET, TARGET + 6 * H)
        st.import_player_stats(self.a, self.s, "t", "s", "wk17", body, as_of=late)

        # 5. strict replay at the cutoff sees only what was known then
        with self.archive.replay_snapshot() as manifest_at:
            run = run_universe(self.s, "nfl", Sport.NFL, "receiving_yards", TARGET - H,
                               TARGET + H, H, late, manifest_at=manifest_at)
        self.assertEqual(run.evaluated, 2)
        recs = {r["direction"]: r for r in self.s.evaluations("nfl")}
        over = recs["over"]
        self.assertEqual((over["passed"], over["tier"], over["hits"], over["result"],
                          over["coverage"], over["trend_flags"]),
                         (1, "preferred", 15, "hit", COVERAGE_VERIFIED, ""))
        self.assertEqual((recs["under"]["passed"], recs["under"]["result"]), (0, "miss"))


if __name__ == "__main__":
    unittest.main()
