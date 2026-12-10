from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from unittest import TestCase

from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.eligibility import CoverageManifest, Eligibility, Event, Scope
from sportsodds.history import Sport
from sportsodds.manifest_store import ManifestArchive
from sportsodds.session_policy import Session
from sportsodds import stat_import
from sportsodds.stat_batch_plan import plan_bdl_batch
from sportsodds.store import Store, _ts

CUTOFF = datetime(2026, 1, 20, tzinfo=timezone.utc)
DAY = timedelta(days=1)
NOW = CUTOFF + DAY


class ApprovedStatBatchTests(TestCase):
    def setup_batch(self, sport, scope=Scope.ALL):
        self.archive = ManifestArchive()
        self.store = Store()
        self.addCleanup(self.archive.close)
        self.addCleanup(self.store.close)
        self.store.save_session(Session("session", "tenant", frozenset(), True))
        self.admission = ArtifactAdmission(self.store, clock=lambda: NOW)
        self.sport, self.scope = sport, scope
        self.metric = "pts" if sport is Sport.NBA else "p_k"
        prefix = f"bdl:{sport.value.lower()}:"
        self.store.add_player(prefix + "7", sport, "Synthetic player")
        self.store.add_team(prefix + "1", sport, "Home")
        self.store.add_team(prefix + "2", sport, "Away")
        events, self.rows = [], []
        for i in range(1, 16):
            date = CUTOFF - (16 - i) * DAY
            self.store.add_game(prefix + str(i), sport, "2025", date, prefix + "1", prefix + "2")
            events.append(Event(prefix + str(i), sport, "2025", date, Eligibility.ELIGIBLE,
                                "Played", "independent-fixture", date + DAY / 2))
            row = {"player": {"id": 7}, "team": {"id": 1}, self.metric: 0}
            if sport is Sport.NBA:
                row["game"] = {"id": i, "season": 2025, "status_state": "final"}
            else:
                row.update(game_id=i, games_started=1, pitch_count=50)
            self.rows.append(row)
        manifest = CoverageManifest(prefix + "7", sport, "2025", scope, CUTOFF,
                                    tuple(events), "fixture", CUTOFF - DAY / 4, True)
        self.archive.record_trusted(manifest, known_at=CUTOFF, source_ref="fixture")
        self.plan = plan_bdl_batch(self.archive, sport, 7, 2025, CUTOFF, scope=scope)

    def approved(self, *, asset=None, start=CUTOFF - 15 * DAY):
        body = json.dumps({"data": self.rows, "meta": {"next_cursor": None}}).encode()
        grant = ArtifactGrant("grant", "tenant", "session", "balldontlie", "fixture",
                              asset or stat_import.batch_asset_id(self.plan, self.metric),
                              stat_import.BATCH_PURPOSE, sha256(body).hexdigest(), len(body),
                              "synthetic", "reviewed fixture", "operator",
                              CUTOFF, start, CUTOFF, NOW + DAY, True)
        self.admission.approve(grant)
        return body

    def publish(self, body, *, metric=None, session="session"):
        return stat_import.import_approved_batch(
            self.admission, self.archive, "tenant", session, "grant", body,
            self.sport, 7, 2025, CUTOFF, metric or self.metric, scope=self.scope)

    def assert_no_fetch(self):
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM fetches").fetchone(), (0,))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM observations").fetchone(), (0,))

    def test_exact_approved_nba_batch_publishes_without_backdating(self):
        self.setup_batch(Sport.NBA)
        body = self.approved()
        fid, count = self.publish(body)
        self.assertEqual(count, 15)
        self.assertEqual(self.store.db.execute(
            "SELECT retrieved_at FROM fetches WHERE fetch_id=?", (fid,)).fetchone(), (_ts(NOW),))
        with self.assertRaisesRegex(ValueError, "already imported"):
            self.publish(body)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM fetches").fetchone(), (1,))

    def test_batch_is_visible_only_from_its_publication_clock(self):
        self.setup_batch(Sport.NBA)
        body = self.approved()
        admitted_at = NOW + timedelta(minutes=1)
        written_at = NOW + timedelta(minutes=2)
        samples = iter((NOW, admitted_at, written_at))
        self.admission.clock = lambda: next(samples)
        fetch_id, count = self.publish(body)
        self.assertEqual(count, 15)
        self.assertIsNone(self.store.latest_value("bdl:nba:7", "bdl:nba:1", "pts", admitted_at))
        self.assertEqual(self.store.latest_value("bdl:nba:7", "bdl:nba:1", "pts", written_at),
                         (0, fetch_id))
        self.assertEqual(self.store.db.execute(
            "SELECT retrieved_at FROM fetches WHERE fetch_id=?", (fetch_id,)).fetchone(), (_ts(written_at),))

    def assert_invalid_publication_time(self, invalid_write):
        self.setup_batch(Sport.NBA)
        body = self.approved()
        samples = iter((NOW, NOW + timedelta(minutes=1), invalid_write))
        self.admission.clock = lambda: next(samples)
        with self.assertRaisesRegex(ValueError, "publication time"):
            self.publish(body)
        self.assert_no_fetch()

    def test_expiry_before_publication_blocks_all_writes(self):
        self.assert_invalid_publication_time(NOW + DAY)

    def test_clock_rollback_before_publication_blocks_all_writes(self):
        self.assert_invalid_publication_time(NOW + timedelta(seconds=30))

    def test_digest_access_and_exact_plan_are_required(self):
        self.setup_batch(Sport.NBA)
        body = self.approved()
        for data, kwargs in ((body + b" ", {}), (body, {"session": "other"}),
                             (body, {"metric": "reb"})):
            with self.assertRaises(ValueError):
                self.publish(data, **kwargs)
        self.assert_no_fetch()

    def test_complete_saved_rows_cannot_exceed_grant_coverage(self):
        self.setup_batch(Sport.NBA)
        with self.assertRaisesRegex(ValueError, "coverage"):
            self.publish(self.approved(start=CUTOFF - 14 * DAY))
        self.assert_no_fetch()

    def test_mlb_role_contradiction_rejects_entire_batch(self):
        self.setup_batch(Sport.MLB, Scope.STARTS)
        self.rows[-1]["games_started"] = 0
        with self.assertRaisesRegex(ValueError, "role"):
            self.publish(self.approved())
        self.assert_no_fetch()

    def test_approval_for_another_revision_is_not_reusable(self):
        self.setup_batch(Sport.MLB, Scope.STARTS)
        asset = stat_import.batch_asset_id(replace(self.plan, coverage_revision_id=42), self.metric)
        with self.assertRaisesRegex(ValueError, "exact batch"):
            self.publish(self.approved(asset=asset))
        self.assert_no_fetch()

    def test_exact_mlb_start_batch_records_zero_as_real_value(self):
        self.setup_batch(Sport.MLB, Scope.STARTS)
        fid, count = self.publish(self.approved())
        self.assertEqual(count, 15)
        self.assertEqual(self.store.db.execute(
            "SELECT DISTINCT value FROM observations WHERE fetch_id=?", (fid,)).fetchall(), [("0",)])

    def test_approved_partial_response_is_not_complete(self):
        self.setup_batch(Sport.NBA)
        self.rows.pop()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.publish(self.approved())
        self.assert_no_fetch()

    def test_revoked_grant_cannot_publish(self):
        self.setup_batch(Sport.NBA)
        body = self.approved()
        self.assertTrue(self.admission.revoke("tenant", "grant"))
        with self.assertRaisesRegex(ValueError, "revoked"):
            self.publish(body)
        self.assert_no_fetch()

    def assert_consent_loss_between_admission_and_publication(self, change):
        self.setup_batch(Sport.NBA)
        body = self.approved()
        admit = self.admission.admit

        def admit_then_change(*args, **kwargs):
            accepted = admit(*args, **kwargs)
            self.assertTrue(accepted.allowed)
            change(self)
            return accepted

        self.admission.admit = admit_then_change
        with self.assertRaisesRegex(ValueError, "approval no longer current"):
            self.publish(body)
        self.assert_no_fetch()
        self.assertEqual(self.store.db.execute(
            "SELECT outcome FROM artifact_admission_audit").fetchall(), [("allowed",)])

    def test_grant_revoked_after_admission_blocks_publication(self):
        self.assert_consent_loss_between_admission_and_publication(
            lambda case: case.admission.revoke("tenant", "grant"))

    def test_session_disabled_after_admission_blocks_publication(self):
        self.assert_consent_loss_between_admission_and_publication(
            lambda case: case.store.save_session(Session("session", "tenant", frozenset(), False)))
