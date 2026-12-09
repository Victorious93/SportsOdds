"""End-to-end NFL pipeline on synthetic data.

nflverse schedule import -> nflverse weekly stats import -> admitted coverage
manifest (ChatGPT's publisher/archive) -> strict ``run_universe`` replay.
Checks that the pieces agree on scoped IDs, seasons and timing. The second
tests add pre-game roster, injury report and saved Odds API lines. The strict
qualification cases then exercise the independent news review admission.
"""
import hashlib
import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds import nflverse_injuries as ni
from sportsodds import nflverse_rosters as nr
from sportsodds import nflverse_schedule as ns
from sportsodds import nflverse_stats as st
from sportsodds import odds_api_nfl as oa
from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.backtest import COVERAGE_VERIFIED, run_universe
from sportsodds.context import context_checks
from sportsodds.covered_research import covered_research
from sportsodds.precision import Direction
from sportsodds.report import candidate_report
from sportsodds.history import Sport
from sportsodds.manifest_import import PURPOSE as COVERAGE_PURPOSE, ManifestPublisher
from sportsodds.manifest_store import ManifestArchive
from sportsodds.news_review_import import PURPOSE as NEWS_PURPOSE, SOURCE_ID as NEWS_SOURCE, NewsReviewPublisher
from sportsodds.session_policy import Session
from sportsodds.store import Store

OPP = ["DEN", "LV", "LAC", "BUF", "CIN", "BAL", "PIT", "CLE"]
SEASON = "2025"  # a past season: the archive refuses knowledge times after the real clock
WEEK1 = datetime(2025, 9, 14, 17, tzinfo=timezone.utc)      # 13:00 EDT
TARGET = datetime(2026, 1, 4, 18, tzinfo=timezone.utc)      # week 17, 13:00 EST
CUTOFF = TARGET - timedelta(hours=1)
PLAYER = "00-0000042"
H = timedelta(hours=1)
M = timedelta(minutes=1)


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

    def history_and_coverage(self):
        """Steps 1-3: schedule, weeks 1..16 stats and a published coverage manifest."""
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

        return pid, ns.game_id(games()[16][0])

    def results_and_replay(self):
        """Week 17 result after the game, then a strict replay at the cutoff."""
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

    def test_schedule_stats_manifest_replay(self):
        pid, target = self.history_and_coverage()

        # 4. a line known shortly before the cutoff; result recorded after the game
        self.s.record_lines("fixture", "line", CUTOFF - timedelta(minutes=10),
                            [(pid, target, "receiving_yards", D("59.5"))])
        self.results_and_replay()
        recs = {r["direction"]: r for r in self.s.evaluations("nfl")}
        over = recs["over"]
        self.assertEqual((over["passed"], over["tier"], over["hits"], over["result"],
                          over["coverage"], over["trend_flags"]),
                         (1, "preferred", 15, "hit", COVERAGE_VERIFIED, ""))
        self.assertEqual((recs["under"]["passed"], recs["under"]["result"]), (0, "miss"))

    def pregame_feeds(self, *, market_age=12 * M):
        pid, target = self.history_and_coverage()
        week17 = games()[16]
        self.assertEqual((week17[3], week17[4]), ("KC", "LV"))
        # Pre-game roster, injury report (another KC player listed) and odds.
        roster = ("season,team,position,status,full_name,gsis_id,week,game_type\n"
                  f"{SEASON},KC,WR,ACT,Test WR,{PLAYER},17,REG\n"
                  f"{SEASON},KC,RB,ACT,Other RB,00-0000043,17,REG\n").encode()
        injuries = ("season,season_type,game_type,team,week,gsis_id,position,full_name,"
                    "report_primary_injury,report_status,practice_status\n"
                    f"{SEASON},REG,REG,KC,17,00-0000043,RB,Other RB,Knee,Out,DNP\n").encode()

        def ou(name, point):
            return [{"name": side, "description": name, "price": -110, "point": point}
                    for side in ("Over", "Under")]
        odds = json.dumps({
            "id": "ev17", "sport_key": "americanfootball_nfl", "sport_title": "NFL",
            "commence_time": TARGET.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "home_team": "Las Vegas Raiders", "away_team": "Kansas City Chiefs",
            "bookmakers": [{"key": k, "title": k, "markets": [{
                "key": "player_reception_yds",
                "last_update": (CUTOFF - market_age).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "outcomes": ou("Test WR", point)}]}
                for k, point in (("dk", 59.5), ("fd", 59.5), ("mgm", 60.5))]}).encode()
        self.at(CUTOFF)
        for gid, source, purpose, body, when in (
                ("ros17", nr.SOURCE_ID, nr.PURPOSE, roster, CUTOFF - 90 * M),
                ("inj17", ni.SOURCE_ID, ni.PURPOSE, injuries, CUTOFF - 60 * M),
                ("odds17", oa.SOURCE_ID, oa.PURPOSE, odds, CUTOFF - 10 * M)):
            self.admit(gid, source, purpose, body, when, WEEK1, when)
        nr.import_rosters(self.a, self.s, "t", "s", "ros17", roster, as_of=CUTOFF)
        inj = ni.import_injuries(self.a, self.s, "t", "s", "inj17", injuries, as_of=CUTOFF)
        self.assertEqual((inj.recorded, inj.derived_available), (1, 1))
        lines = oa.import_event_odds(self.a, self.s, "t", "s", "odds17", odds, as_of=CUTOFF)
        self.assertEqual((lines.game_id, lines.recorded), (target, 1))

        return pid, target, lines

    def test_all_sources_leave_only_news_missing(self):
        pid, target, lines = self.pregame_feeds()
        ev = context_checks(self.s, pid, target, CUTOFF)
        self.assertEqual(set(ev.checks_verified_at), {"injury", "availability", "matchup"})
        self.assertEqual(ev.availability_status, "available")
        live = candidate_report(self.s, pid, target, "receiving_yards", Direction.OVER, CUTOFF)
        self.assertEqual((live.line, live.reasons), (D("59.5"), ("news check missing or stale",)))

        self.results_and_replay()
        recs = {r["direction"]: r for r in self.s.evaluations("nfl")}
        over = recs["over"]
        self.assertEqual((over["line"], over["line_fetch_id"], over["passed"], over["result"]),
                         ("59.5", lines.fetch_id, 1, "hit"))
        self.assertEqual(set(over["context_checks"].removeprefix("partial:").split(",")),
                         {"injury", "availability", "matchup"})  # news is the gap

    def strict_report(self, player_id, game_id):
        revision = self.archive.read_revision(player_id, SEASON, CUTOFF, known_by=CUTOFF)
        self.assertIsNotNone(revision)
        return covered_research(self.s, player_id, game_id, "receiving_yards", Direction.OVER,
                                CUTOFF, revision.manifest)

    def publish_news_review(self, player_id, *, known_at):
        reviewed = CUTOFF - 30 * M
        acquired = CUTOFF - 20 * M
        self.at(known_at)
        body = json.dumps({"version": 1, "reviewed_at": reviewed.isoformat(),
                           "players": {player_id: "Independent review of synthetic fixture."}}).encode()
        self.admit("fixture-review", NEWS_SOURCE, NEWS_PURPOSE, body, acquired, reviewed, reviewed)
        return NewsReviewPublisher(self.a, tenant_id="t").publish("s", "fixture-review", body)

    def test_admitted_review_closes_last_strict_qualification_gap_in_offline_nfl_fixture(self):
        player, target, lines = self.pregame_feeds()
        before = self.strict_report(player, target)
        self.assertTrue(before.coverage.complete)
        self.assertFalse(before.qualification.qualified)
        self.assertEqual(before.reasons, ("news check missing or stale",))
        self.s.record_news("fixture-discovery", "empty-discovery", CUTOFF, [player], [])
        self.assertFalse(self.strict_report(player, target).qualification.qualified)

        review = self.publish_news_review(player, known_at=CUTOFF)
        report = self.strict_report(player, target)
        self.assertTrue(report.qualification.qualified, report.reasons)
        self.assertEqual(report.qualification.hits[15], 15)
        self.assertEqual(report.context.news_check_fetch_id, review.fetch_id)
        self.assertEqual(report.context.checks_verified_at["news"], CUTOFF - 30 * M)
        stat_fetches = {fetch for _, fetch in self.s.observations(player, "receiving_yards", SEASON, CUTOFF)}
        self.assertEqual(len(stat_fetches), 1)  # One admitted stats file covered all 15 games.
        self.assertEqual(set(report.source_fetch_ids), stat_fetches | {lines.fetch_id})
        self.assertNotIn(review.fetch_id, report.source_fetch_ids)

    def test_late_approved_news_review_does_not_change_earlier_qualification(self):
        player, target, _ = self.pregame_feeds()
        self.publish_news_review(player, known_at=CUTOFF + M)
        result = self.strict_report(player, target)
        self.assertFalse(result.qualification.qualified)
        self.assertEqual(result.reasons, ("news check missing or stale",))
        self.assertIsNone(result.context.news_check_fetch_id)

    def test_new_download_cannot_make_the_synthetic_nfl_market_fresh(self):
        player, target, _ = self.pregame_feeds(market_age=31 * M)
        review = self.publish_news_review(player, known_at=CUTOFF)
        result = self.strict_report(player, target)
        self.assertEqual(result.context.news_check_fetch_id, review.fetch_id)
        self.assertFalse(result.qualification.qualified)
        self.assertEqual(result.reasons, ("stale or future line",))


if __name__ == "__main__":
    unittest.main()
