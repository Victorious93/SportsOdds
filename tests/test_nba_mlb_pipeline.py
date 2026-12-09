"""Synthetic NBA and MLB archive -> stats import -> strict stored report."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest import TestCase

from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.covered_research import covered_research
from sportsodds.eligibility import Scope
from sportsodds.history import Sport
from sportsodds.manifest_import import ManifestPublisher, PURPOSE as COVERAGE
from sportsodds.manifest_store import ManifestArchive
from sportsodds.news_review_import import NewsReviewPublisher, PURPOSE as NEWS, SOURCE_ID as NEWS_SOURCE
from sportsodds.precision import Direction
from sportsodds.session_policy import Session
from sportsodds.stat_batch_plan import plan_bdl_batch
from sportsodds.stat_import import BATCH_PURPOSE, batch_asset_id, import_approved_batch
from sportsodds.store import Store

D = timedelta(days=1)
M = timedelta(minutes=1)
CASES = (
    (Sport.NBA, Scope.ALL, "pts", datetime(2025, 2, 14, 20, tzinfo=timezone.utc)),
    (Sport.MLB, Scope.STARTS, "p_k", datetime(2025, 8, 14, 20, tzinfo=timezone.utc)),
)


class OfflineNbaMlbPipelineTests(TestCase):
    def fixture(self, sport, scope, metric, cutoff, *, late_stats=False, stale_market=False):
        store, archive = Store(), ManifestArchive()
        self.addCleanup(store.close)
        self.addCleanup(archive.close)
        store.save_session(Session("session", "tenant", frozenset(), True))
        now = cutoff - 40 * M
        admission = ArtifactAdmission(store, clock=lambda: now)

        def approve(grant_id, source, asset, purpose, payload, acquired, start, end):
            data = json.dumps(payload).encode()
            admission.approve(ArtifactGrant(
                grant_id, "tenant", "session", source, "fixture-v1", asset, purpose,
                hashlib.sha256(data).hexdigest(), len(data), "synthetic-fixtures",
                "Reviewed test fixture", "operator", acquired, start, end, cutoff + D, True))
            return data

        namespace = f"bdl:{sport.value.lower()}:"
        player, home, away, target = (namespace + str(n) for n in (50, 51, 52, 99))
        store.add_team(home, sport, "Synthetic home")
        store.add_team(away, sport, "Synthetic away")
        store.add_player(player, sport, "Synthetic player")
        store.add_game(target, sport, "2025", cutoff + 60 * M, home, away)
        events, saved_rows = [], []
        for i in range(1, 16):
            scheduled = cutoff - (16 - i) * D
            game = namespace + str(i)
            store.add_game(game, sport, "2025", scheduled, home, away)
            events.append({"game_id": game, "scheduled_at": scheduled.isoformat(),
                           "status": "eligible", "reason": "Independent synthetic appearance",
                           "source_ref": f"fixture:eligibility:{i}",
                           "known_at": (scheduled + 180 * M).isoformat()})
            row = {"player": {"id": 50}, "team": {"id": 51}}
            if sport is Sport.NBA:
                row.update(pts=20, game={"id": i, "season": 2025, "status_state": "final"})
            else:
                row.update(game_id=i, p_k=8, games_started=1, pitch_count=70)
            saved_rows.append(row)
        evidence = approve("coverage", "coverage-fixture", "manifest", COVERAGE, {
            "version": 1, "player_id": player, "sport": sport.value, "season": "2025",
            "scope": scope.value, "cutoff": cutoff.isoformat(), "universe_complete": True,
            "universe_source": "fixture:independent-participation",
            "verified_at": (cutoff - 50 * M).isoformat(), "events": events},
            cutoff - 45 * M, cutoff - 15 * D, cutoff - 45 * M)
        ManifestPublisher(admission, archive, tenant_id="tenant",
                          trusted_source_ids=frozenset({"coverage-fixture"})).publish(
                              "session", "coverage", evidence)
        plan = plan_bdl_batch(archive, sport, 50, 2025, cutoff, scope=scope)

        now = cutoff
        stats = approve("stats", "balldontlie", batch_asset_id(plan, metric), BATCH_PURPOSE,
                        {"data": saved_rows, "meta": {"next_cursor": None}},
                        cutoff - 35 * M, cutoff - 15 * D, cutoff - 35 * M)
        def publish_stats():
            stat_id, count = import_approved_batch(
                admission, archive, "tenant", "session", "stats", stats,
                sport, 50, 2025, cutoff, metric, scope=scope)
            self.assertEqual(count, 15)
            return stat_id

        if not late_stats:
            stat_id = publish_stats()
        store.record_availability("fixture", "injury", cutoff - 55 * M,
                                  [(player, target, "available", None)])
        store.record_participations("fixture", "matchup", cutoff - 40 * M, [(player, target, home)])
        quoted_line = Decimal("11.5" if sport is Sport.NBA else "4.5")
        line = (player, target, metric)
        line_id = store.record_lines("fixture", "market", cutoff - 10 * M, [(*line, quoted_line)],
                                     observed_at={line: cutoff - (31 if stale_market else 12) * M})
        store.record_news("fixture-discovery", "empty", cutoff - 10 * M, [player], [])
        rev = archive.read_revision(player, "2025", cutoff, known_by=cutoff, scope=scope)
        self.assertEqual(rev.revision_id, plan.coverage_revision_id)

        def report():
            return covered_research(store, player, target, metric, Direction.OVER, cutoff,
                                    rev.manifest, scope=scope)

        before_review = report()
        self.assertIsNone(before_review.context.news_check_fetch_id)
        reviewed = cutoff - 27 * M
        review = approve("review", NEWS_SOURCE, "review", NEWS, {
            "version": 1, "reviewed_at": reviewed.isoformat(),
            "players": {player: "Independent review of synthetic input."}},
            cutoff - 18 * M, reviewed, reviewed)
        published = NewsReviewPublisher(admission, tenant_id="tenant").publish("session", "review", review)
        if late_stats:
            now = cutoff + M
            stat_id = publish_stats()
        return before_review, report(), stat_id, line_id, published.fetch_id

    def test_admitted_stats_and_news_qualify_both_synthetic_sports(self):
        for case in CASES:
            with self.subTest(sport=case[0]):
                before, after, stat, line, news = self.fixture(*case)
                self.assertEqual(before.reasons, ("news check missing or stale",))
                self.assertTrue(after.qualification.qualified, after.reasons)
                self.assertEqual(after.qualification.hits[15], 15)
                self.assertEqual(after.context.news_check_fetch_id, news)
                self.assertEqual(set(after.source_fetch_ids), {stat, line})

    def test_late_stats_do_not_appear_in_earlier_offline_research(self):
        for case in CASES:
            with self.subTest(sport=case[0]):
                _, report, stat, line, news = self.fixture(*case, late_stats=True)
                self.assertEqual(report.context.news_check_fetch_id, news)
                self.assertFalse(report.coverage.complete)
                self.assertIsNone(report.qualification)
                self.assertNotIn(stat, report.source_fetch_ids)
                self.assertIn(line, report.source_fetch_ids)

    def test_stale_market_timestamp_blocks_freshly_downloaded_lines(self):
        for case in CASES:
            with self.subTest(sport=case[0]):
                _, report, _, _, _ = self.fixture(*case, stale_market=True)
                self.assertTrue(report.coverage.complete)
                self.assertFalse(report.qualification.qualified)
                self.assertEqual(report.reasons, ("stale or future line",))
