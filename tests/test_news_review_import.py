import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo

from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.history import Sport
from sportsodds.news_review_import import NewsReviewDenied, NewsReviewPublisher, PURPOSE, SOURCE_ID
from sportsodds.session_policy import Session
from sportsodds.store import Store

NOW = datetime(2026, 12, 9, 7, 30, tzinfo=timezone.utc)
REVIEWED = NOW - timedelta(minutes=12)


class ReviewedNewsImportTest(TestCase):
    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)
        self.store.save_session(Session("operator", "tenant", frozenset(), True))
        self.store.save_session(Session("other", "tenant", frozenset(), True))
        self.store.add_player("p1", Sport.NFL, "Synthetic P1")
        self.store.add_player("p2", Sport.NFL, "Synthetic P2")
        self.now = NOW
        self.admission = ArtifactAdmission(self.store, clock=lambda: self.now)
        self.publisher = NewsReviewPublisher(self.admission, tenant_id="tenant")

    def body(self, players=None, reviewed=REVIEWED):
        return json.dumps({"version": 1, "reviewed_at": reviewed.isoformat(),
                           "players": {"p1": "Private synthetic review"} if players is None else players}).encode()

    def approve(self, body, grant_id="grant", source_id=SOURCE_ID, purpose=PURPOSE, *,
                anchor=NOW, lifetime=timedelta(hours=1)):
        grant = ArtifactGrant(
            grant_id, "tenant", "operator", source_id, "r1", grant_id, purpose,
            sha256(body).hexdigest(), 65536, "fixture-license", "independent-fixture-review",
            "reviewer", anchor - timedelta(minutes=2), anchor - timedelta(hours=2),
            anchor - timedelta(minutes=3), anchor + lifetime, True,
        )
        self.admission.approve(grant)

    def test_independent_review_is_player_scoped_visible_only_at_publication_and_not_replayed(self):
        body = self.body()
        self.approve(body)
        receipt = self.publisher.publish("operator", "grant", body)
        self.assertEqual(receipt.known_at, NOW)
        self.assertIsNone(self.store.latest_news_evidence("p1", NOW - timedelta(microseconds=1)))
        self.assertEqual(self.store.latest_news_evidence("p1", NOW), (REVIEWED, receipt.fetch_id))
        self.assertIsNone(self.store.latest_news_evidence("p2", NOW))
        self.assertEqual(self.store.news_items("p1", NOW), [])
        source_ref = self.store.db.execute("SELECT source_ref FROM fetches").fetchone()[0]
        self.assertEqual(source_ref, "admitted:sha256:" + sha256(body).hexdigest())
        self.assertEqual(self.store.db.execute(
            "SELECT outcome FROM artifact_admission_audit WHERE audit_id=?", (receipt.admission_audit_id,),
        ).fetchone(), ("allowed",))
        self.now += timedelta(minutes=5)
        self.approve(body, "grant2")
        with self.assertRaises(NewsReviewDenied):
            self.publisher.publish("operator", "grant2", body)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM news_checks").fetchone(), (1,))

    def test_selected_noncanonical_timestamp_cannot_outrank_a_newer_review(self):
        latest = self.store.record_news(
            SOURCE_ID, "newer", NOW, ["p1"], [],
            reviewed_empty={"p1": "Synthetic newer review"}, reviewed_at=REVIEWED,
        )
        self.assertEqual(self.store.latest_news_evidence("p1", NOW), (REVIEWED, latest))

        # An imported non-UTC string for 07:10 UTC sorts ahead of the real
        # newest review at 07:18 UTC, despite representing an earlier instant.
        with self.store._tx():
            imported = self.store.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                (SOURCE_ID, "legacy-import", NOW.isoformat(timespec="microseconds")),
            ).lastrowid
            self.store.db.execute(
                "INSERT INTO news_checks (player_id, fetch_id, empty_review_note, reviewed_at) VALUES (?, ?, ?, ?)",
                ("p1", imported, "Synthetic older review", "2026-12-09T08:10:00.000000+01:00"),
            )
        with self.assertRaisesRegex(ValueError, "invalid stored news review chronology"):
            self.store.latest_news_evidence("p1", NOW)

    def test_admitted_review_without_explicit_review_time_cannot_become_fresh(self):
        body = self.body()
        self.approve(body)
        receipt = self.publisher.publish("operator", "grant", body)
        self.assertEqual(self.store.latest_news_evidence("p1", NOW), (REVIEWED, receipt.fetch_id))

        # A restored snapshot may contain an incomplete imported row.
        # The write-once triggers stay in place during this fixture setup.
        later = NOW + timedelta(hours=3)
        with self.store._tx():
            imported = self.store.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                (SOURCE_ID, "synthetic-import", later.isoformat(timespec="microseconds")),
            ).lastrowid
            self.store.db.execute(
                "INSERT INTO news_checks (player_id, fetch_id, empty_review_note) VALUES (?, ?, ?)",
                ("p1", imported, "Synthetic imported review has no review time"),
            )
        self.assertEqual(self.store.latest_news_evidence("p1", later - timedelta(microseconds=1)),
                         (REVIEWED, receipt.fetch_id))
        with self.assertRaisesRegex(ValueError, "stored operator-reviewed news requires its review time"):
            self.store.latest_news_evidence("p1", later)

    def test_admitted_source_cannot_write_review_without_explicit_review_time(self):
        with self.assertRaisesRegex(ValueError, "operator-reviewed news requires its review time"):
            self.store.record_news(SOURCE_ID, "synthetic", NOW, ["p1"], [],
                                   reviewed_empty={"p1": "Independent review"})
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM fetches").fetchone(), (0,))

    def test_record_news_refuses_review_after_retrieval_during_repeated_hour(self):
        ny = ZoneInfo("America/New_York")
        retrieved = datetime(2026, 11, 1, 1, 45, tzinfo=ny, fold=0)
        reviewed = datetime(2026, 11, 1, 1, 15, tzinfo=ny, fold=1)
        self.assertGreater(reviewed.astimezone(timezone.utc), retrieved.astimezone(timezone.utc))
        with self.assertRaisesRegex(ValueError, "invalid news review chronology"):
            self.store.record_news(SOURCE_ID, "synthetic", retrieved, ["p1"], [],
                                   reviewed_empty={"p1": "Independent review"}, reviewed_at=reviewed)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM fetches").fetchone(), (0,))

    def test_record_news_refuses_article_after_review_during_repeated_hour(self):
        ny = ZoneInfo("America/New_York")
        reviewed = datetime(2026, 11, 1, 1, 45, tzinfo=ny, fold=0)
        published = datetime(2026, 11, 1, 1, 15, tzinfo=ny, fold=1)
        self.assertGreater(published.astimezone(timezone.utc), reviewed.astimezone(timezone.utc))
        with self.assertRaisesRegex(ValueError, "invalid news item"):
            self.store.record_news("trusted-fixture", "synthetic", reviewed, ["p1"],
                                   [("p1", "Synthetic update", "https://example.test/article", published)])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM fetches").fetchone(), (0,))

    def test_record_news_accepts_utc_order_when_local_time_moves_backward(self):
        ny = ZoneInfo("America/New_York")
        article = datetime(2026, 11, 1, 1, 45, tzinfo=ny, fold=0)
        reviewed = datetime(2026, 11, 1, 1, 15, tzinfo=ny, fold=1)
        retrieved = reviewed + timedelta(hours=1)
        fetch_id = self.store.record_news(
            "trusted-fixture", "synthetic", retrieved, ["p1"],
            [("p1", "Synthetic update", "https://example.test/article", article)], reviewed_at=reviewed,
        )
        cutoff_utc = retrieved.astimezone(timezone.utc)
        self.assertEqual(self.store.latest_news_evidence("p1", cutoff_utc),
                         (reviewed.astimezone(timezone.utc), fetch_id))

    def test_discovery_source_can_be_audited_but_cannot_write_review_evidence(self):
        self.store.record_news("gdelt-discovery", "synthetic-discovery-audit", NOW, ["p1"], [])
        self.assertIsNone(self.store.latest_news_evidence("p1", NOW))
        for items, kwargs in (
            ([], {"reviewed_empty": {"p1": "Search was empty."}}),
            ([], {"reviewed_at": REVIEWED}),
            ([("p1", "Synthetic lead", "https://example.test/article", REVIEWED)], {}),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "discovery"):
                self.store.record_news("gdelt-discovery", "synthetic-review-attempt", NOW, ["p1"], items, **kwargs)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM fetches").fetchone(), (1,))

    def test_operator_review_cannot_record_articles_or_omit_player_notes(self):
        for items, notes, checked in (
            ([("p1", "Synthetic update", "https://example.test/article", REVIEWED)], {}, ["p1"]),
            ([], {"p1": "Synthetic note"}, ["p1", "p2"]),
        ):
            with self.subTest(checked=checked), self.assertRaisesRegex(ValueError, "no-material-news"):
                self.store.record_news(SOURCE_ID, "synthetic-review", NOW, checked, items,
                                       reviewed_empty=notes, reviewed_at=REVIEWED)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM fetches").fetchone(), (0,))

    def test_imported_operator_review_cannot_qualify_through_an_article(self):
        self.store.record_news(SOURCE_ID, "older", NOW, ["p1"], [],
                               reviewed_empty={"p1": "Independent review"}, reviewed_at=REVIEWED)
        with self.store._tx():
            imported = self.store.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                (SOURCE_ID, "fixture-restore", NOW.isoformat(timespec="microseconds")),
            ).lastrowid
            self.store.db.execute(
                "INSERT INTO news_checks (player_id, fetch_id, reviewed_at) VALUES (?, ?, ?)",
                ("p1", imported, REVIEWED.isoformat(timespec="microseconds")),
            )
            self.store.db.execute(
                "INSERT INTO news_items (player_id, headline, url, published_at, fetch_id) VALUES (?, ?, ?, ?, ?)",
                ("p1", "Synthetic restored article", "https://example.test/article",
                 REVIEWED.isoformat(timespec="microseconds"), imported),
            )
        with self.assertRaisesRegex(ValueError, "no-material-news"):
            self.store.latest_news_evidence("p1", NOW)

    def test_synchronous_legacy_source_still_uses_known_time(self):
        fetch_id = self.store.record_news("trusted-fixture", "synthetic", NOW, ["p1"], [],
                                          reviewed_empty={"p1": "Independent review"})
        self.assertEqual(self.store.latest_news_evidence("p1", NOW), (NOW, fetch_id))

    def test_publication_refuses_backdating_during_repeated_local_hour(self):
        ny = ZoneInfo("America/New_York")
        requested = datetime(2026, 11, 1, 1, 10, tzinfo=ny, fold=1)
        before_request = datetime(2026, 11, 1, 1, 20, tzinfo=ny, fold=0)
        self.now = datetime(2026, 11, 1, 5, 0, tzinfo=timezone.utc)
        body = self.body(reviewed=self.now - timedelta(minutes=12))
        self.approve(body, anchor=self.now, lifetime=timedelta(hours=3))
        with patch.object(self.admission, "clock", side_effect=[requested, requested, before_request]):
            with self.assertRaises(NewsReviewDenied):
                self.publisher.publish("operator", "grant", body)
        self.assertIsNone(self.store.latest_news_evidence("p1", requested))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM fetches").fetchone(), (0,))

    def test_publication_accepts_forward_utc_time_when_wall_clock_goes_back(self):
        ny = ZoneInfo("America/New_York")
        requested = datetime(2026, 11, 1, 1, 50, tzinfo=ny, fold=0)
        known_at = datetime(2026, 11, 1, 1, 5, tzinfo=ny, fold=1)
        self.now = datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)
        reviewed = self.now - timedelta(minutes=12)
        body = self.body(reviewed=reviewed)
        self.approve(body, anchor=self.now)
        with patch.object(self.admission, "clock", side_effect=[requested, requested, known_at]):
            receipt = self.publisher.publish("operator", "grant", body)
        self.assertIsNone(self.store.latest_news_evidence("p1", requested))
        self.assertEqual(self.store.latest_news_evidence("p1", known_at), (reviewed, receipt.fetch_id))

    def test_publication_cannot_precede_the_admission_audit(self):
        body = self.body()
        self.approve(body)
        attempted = NOW + timedelta(seconds=2)
        before_audit = NOW + timedelta(seconds=1)
        with patch.object(self.admission, "clock", side_effect=[NOW, attempted, before_audit]):
            with self.assertRaises(NewsReviewDenied):
                self.publisher.publish("operator", "grant", body)
        self.assertIsNone(self.store.latest_news_evidence("p1", before_audit))
        self.assertEqual(self.store.db.execute(
            "SELECT attempted_at, outcome FROM artifact_admission_audit",
        ).fetchall(), [(attempted.isoformat(timespec="microseconds"), "allowed")])
        # The denied publication did not consume the digest; it can be published now.
        self.now = attempted
        receipt = self.publisher.publish("operator", "grant", body)
        self.assertEqual(self.store.latest_news_evidence("p1", attempted), (REVIEWED, receipt.fetch_id))

    def test_publication_denies_grant_expiring_between_admission_and_write(self):
        body = self.body()
        expiry = NOW + timedelta(seconds=1)
        self.approve(body, lifetime=expiry - NOW)
        with patch.object(self.admission, "clock", side_effect=[NOW, NOW, expiry]):
            with self.assertRaises(NewsReviewDenied):
                self.publisher.publish("operator", "grant", body)

        self.assertEqual(self.store.db.execute("SELECT outcome FROM artifact_admission_audit").fetchall(),
                         [("allowed",)])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM fetches").fetchone(), (0,))
        self.assertIsNone(self.store.latest_news_evidence("p1", expiry))

        # Refusal did not consume the digest; a new, valid independent grant can publish.
        self.now = expiry + timedelta(seconds=1)
        self.approve(body, "renewed", anchor=self.now)
        receipt = self.publisher.publish("operator", "renewed", body)
        self.assertEqual(self.store.latest_news_evidence("p1", self.now), (REVIEWED, receipt.fetch_id))

    def test_publication_accepts_last_microsecond_before_expiry_without_backdating(self):
        body = self.body()
        expiry = NOW + timedelta(seconds=1)
        last_valid = expiry - timedelta(microseconds=1)
        self.approve(body, lifetime=expiry - NOW)
        with patch.object(self.admission, "clock", side_effect=[NOW, NOW, last_valid]):
            receipt = self.publisher.publish("operator", "grant", body)

        self.assertEqual(receipt.known_at, last_valid)
        self.assertIsNone(self.store.latest_news_evidence("p1", last_valid - timedelta(microseconds=1)))
        self.assertEqual(self.store.latest_news_evidence("p1", last_valid), (REVIEWED, receipt.fetch_id))

    def test_publication_requires_committed_grant_and_its_own_transaction(self):
        body = self.body()
        with self.store._tx():
            self.approve(body)
            with self.assertRaises(NewsReviewDenied):
                self.publisher.publish("operator", "grant", body)
            self.assertIsNone(self.store.latest_news_evidence("p1", NOW))
            self.assertEqual(self.store.db.execute(
                "SELECT COUNT(*) FROM artifact_admission_audit").fetchone(), (0,))

        # The same evidence succeeds once the independent approval is committed.
        receipt = self.publisher.publish("operator", "grant", body)
        self.assertEqual(self.store.latest_news_evidence("p1", NOW), (REVIEWED, receipt.fetch_id))

    def test_no_grant_wrong_session_digest_purpose_source_or_revoked_are_denied(self):
        body = self.body()
        with self.assertRaises(NewsReviewDenied):
            self.publisher.publish("operator", "grant", body)
        self.approve(body)
        self.approve(body, "discovery", source_id="gdelt-discovery")
        self.approve(body, "coverage", purpose="coverage-manifest")
        for session, grant, payload in (
            ("other", "grant", body), ("operator", "grant", body + b" "),
            ("operator", "discovery", body), ("operator", "coverage", body),
        ):
            with self.subTest(grant=grant, session=session), self.assertRaises(NewsReviewDenied):
                self.publisher.publish(session, grant, payload)
        self.admission.revoke("tenant", "grant")
        with self.assertRaises(NewsReviewDenied):
            self.publisher.publish("operator", "grant", body)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM fetches").fetchone(), (0,))

    def assert_late_consent_denial(self, change):
        body = self.body()
        self.approve(body)
        admit = self.admission.admit

        def admit_then_change(*args, **kwargs):
            receipt = admit(*args, **kwargs)
            self.assertTrue(receipt.allowed)
            change()
            return receipt

        with patch.object(self.admission, "admit", side_effect=admit_then_change):
            with self.assertRaises(NewsReviewDenied):
                self.publisher.publish("operator", "grant", body)
        self.assertIsNone(self.store.latest_news_evidence("p1", NOW))
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM fetches").fetchone(), (0,))
        audit = self.store.db.execute("SELECT outcome FROM artifact_admission_audit").fetchone()
        self.assertEqual(audit, ("allowed",))

    def test_publication_refuses_grant_revoked_after_admission(self):
        self.assert_late_consent_denial(
            lambda: self.assertTrue(self.admission.revoke("tenant", "grant"))
        )

    def test_publication_refuses_session_disabled_after_admission(self):
        self.assert_late_consent_denial(
            lambda: self.store.save_session(Session("operator", "tenant", frozenset(), False))
        )

    def test_review_just_after_approved_coverage_must_not_round_down(self):
        boundary = NOW - timedelta(minutes=3)
        stamp = boundary.isoformat().encode()
        valid_body = self.body(reviewed=boundary)
        too_precise = valid_body.replace(stamp, stamp.replace(b"+00:00", b".0000009+00:00"))
        self.approve(too_precise, "lossy")
        with self.assertRaises(NewsReviewDenied):
            self.publisher.publish("operator", "lossy", too_precise)
        self.assertIsNone(self.store.latest_news_evidence("p1", NOW))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM fetches").fetchone(), (0,))

        self.approve(valid_body, "at-boundary")
        receipt = self.publisher.publish("operator", "at-boundary", valid_body)
        self.assertEqual(self.store.latest_news_evidence("p1", NOW), (boundary, receipt.fetch_id))

    def test_no_discovery_payload_duplicates_invalid_review_time_or_partial_write(self):
        for ix, body in enumerate((
            b'{"items":[]}',
            b'{"version":1,"reviewed_at":"2026-12-09T07:18:00+00:00","players":{"p1":"x","p1":"y"}}',
            self.body(players={}),
            self.body(players={"p1": "Valid", "missing": "Must roll back both"}),
            self.body(players={"p1": " "}),
            self.body(reviewed=NOW),
            self.body(reviewed=REVIEWED.replace(tzinfo=None)),
        )):
            grant = f"invalid-{ix}"
            self.approve(body, grant)
            with self.subTest(grant=grant), self.assertRaises(NewsReviewDenied) as caught:
                self.publisher.publish("operator", grant, body)
            self.assertNotIn("missing", str(caught.exception))
            self.assertEqual(self.store.db.execute("SELECT count(*) FROM fetches").fetchone(), (0,))
