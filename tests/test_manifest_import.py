import contextlib
import io
from pathlib import Path
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import sqlite3
import unittest
from unittest.mock import patch

from sportsodds import manifest_import as checker
from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.backtest import run_universe
from sportsodds.history import Sport
from sportsodds.manifest_import import ManifestPublisher, PublicationDenied, PURPOSE
from sportsodds.manifest_store import ManifestArchive
from sportsodds.session_policy import Session
from sportsodds.store import Store

CUTOFF = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
ACQUIRED = CUTOFF - timedelta(minutes=20)
SOURCE = "fixture-independent-coverage"


class ManifestImportTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)
        self.archive = ManifestArchive()
        self.addCleanup(self.archive.close)
        self.store.save_session(Session("authorized", "tenant", frozenset(), True))
        self.store.save_session(Session("other", "tenant", frozenset(), True))
        self.store.save_session(Session("outside", "another", frozenset(), True))
        self.now = CUTOFF - timedelta(minutes=10)
        self.admission = ArtifactAdmission(self.store, clock=lambda: self.now)
        self.publisher = ManifestPublisher(self.admission, self.archive, tenant_id="tenant",
                                           trusted_source_ids=frozenset({SOURCE}))
        self.events = []
        for i in range(1, 16):
            start = CUTOFF - timedelta(days=i)
            self.events.append({
                "game_id": f"history-{i}", "scheduled_at": start.isoformat(),
                "status": "eligible", "reason": "synthetic independent fixture",
                "source_ref": f"fixture:participation:{i}",
                "known_at": (start + timedelta(hours=4)).isoformat(),
            })
        self.payload = {
            "version": 1, "player_id": "player", "sport": "NFL", "season": "2026",
            "scope": "all", "cutoff": CUTOFF.isoformat(), "verified_at": ACQUIRED.isoformat(),
            "universe_source": "fixture:complete-participation", "universe_complete": True,
            "events": self.events,
        }

    def approve(self, payload=None, *, body=None, **overrides):
        if body is None:
            body = json.dumps(self.payload if payload is None else payload).encode()
        defaults = dict(
            grant_id="grant", tenant_id="tenant", session_id="authorized", source_id=SOURCE,
            revision="revision", asset_id="fixture.json", purpose=PURPOSE,
            sha256=sha256(body).hexdigest(), max_bytes=2 ** 20, license_id="fixture",
            review_ref="fixture-review", reviewer_id="operator", acquired_at=ACQUIRED,
            coverage_start=CUTOFF - timedelta(days=16), coverage_end=CUTOFF - timedelta(hours=3),
            expires_at=CUTOFF + timedelta(days=1), rights_verified=True,
        )
        g = ArtifactGrant(**(defaults | overrides))
        self.admission.approve(g)
        return body

    def test_manifest_cannot_be_published_before_its_byte_admission_audit(self):
        body = self.approve()
        attempted = self.now + timedelta(seconds=2)
        before_audit = self.now + timedelta(seconds=1)
        with patch.object(self.admission, "clock", side_effect=[self.now, attempted, before_audit]):
            with self.assertRaises(PublicationDenied):
                self.publisher.publish("authorized", "grant", body)
        self.assertIsNone(self.archive.manifest_at("player", "2026", CUTOFF))
        self.assertEqual(self.store.db.execute(
            "SELECT attempted_at, outcome FROM artifact_admission_audit",
        ).fetchall(), [(attempted.isoformat(timespec="microseconds"), "allowed")])
        self.now = attempted
        receipt = self.publisher.publish("authorized", "grant", body)
        self.assertEqual(receipt.known_at, attempted)

    def _approve_repeat_hour_manifest(self):
        self.now = datetime(2026, 11, 1, 4, 30, tzinfo=timezone.utc)
        cutoff = self.now + timedelta(hours=3)
        start = self.now - timedelta(days=1)
        event = self.events[0] | {
            "scheduled_at": start.isoformat(),
            "known_at": (start + timedelta(hours=4)).isoformat(),
        }
        payload = self.payload | {"cutoff": cutoff.isoformat(),
                                  "verified_at": self.now.isoformat(), "events": [event]}
        body = self.approve(payload, acquired_at=self.now,
                            coverage_start=start - timedelta(hours=1),
                            coverage_end=start + timedelta(hours=1),
                            expires_at=cutoff + timedelta(hours=1))
        return body, cutoff

    def test_manifest_publication_allows_forward_utc_in_the_repeated_hour(self):
        from zoneinfo import ZoneInfo

        body, cutoff = self._approve_repeat_hour_manifest()
        ny = ZoneInfo("America/New_York")
        requested = datetime(2026, 11, 1, 1, 50, tzinfo=ny, fold=0)
        published = datetime(2026, 11, 1, 1, 5, tzinfo=ny, fold=1)
        with patch.object(self.admission, "clock", side_effect=[requested, requested, published]):
            receipt = self.publisher.publish("authorized", "grant", body)
        self.assertIsNone(self.archive.read_revision("player", "2026", cutoff, known_by=requested))
        view = self.archive.read_revision("player", "2026", cutoff, known_by=published)
        self.assertEqual(view.revision_id, receipt.revision_id)

    def test_manifest_publication_rejects_backdating_across_the_repeated_hour(self):
        from zoneinfo import ZoneInfo

        body, cutoff = self._approve_repeat_hour_manifest()
        ny = ZoneInfo("America/New_York")
        requested = datetime(2026, 11, 1, 1, 10, tzinfo=ny, fold=1)
        earlier = datetime(2026, 11, 1, 1, 20, tzinfo=ny, fold=0)
        with patch.object(self.admission, "clock", side_effect=[requested, requested, earlier]):
            with self.assertRaises(PublicationDenied):
                self.publisher.publish("authorized", "grant", body)
        self.assertIsNone(self.archive.manifest_at("player", "2026", cutoff))

    def test_preview_fingerprints_exact_bytes_without_verifying_eligibility(self):
        body = json.dumps(self.payload).encode()
        value = checker.preview_coverage_manifest(body)
        self.assertEqual(value, {
            "status": "shape_valid_not_approved", "sha256": sha256(body).hexdigest(),
            "event_count": 15,
        })
        self.assertNotEqual(checker.preview_coverage_manifest(body + b" ")["sha256"], value["sha256"])

    def test_optional_window_reports_only_redacted_manifest_claims(self):
        def window(payload):
            result = checker.preview_coverage_manifest(json.dumps(payload).encode(), include_window=True)
            self.assertEqual(result["status"], "shape_valid_not_approved")
            return result["claimed_window"]

        self.assertEqual(window(self.payload),
                         {"status": "unambiguous_from_claims", "selected_candidate_count": 15,
                          "eligibility_reasons": []})
        self.assertEqual(window(self.payload | {"events": self.events[:-1]}),
                         {"status": "withheld", "selected_candidate_count": 14,
                          "eligibility_reasons": ["fewer than 15 eligible games"]})
        self.assertEqual(window(self.payload | {"universe_complete": False})["eligibility_reasons"],
                         ["event universe not independently verified"])
        newest = self.events[0] | {"game_id": "unknown-new", "status": "unknown"}
        self.assertEqual(window(self.payload | {"events": self.events + [newest]})["eligibility_reasons"],
                         ["unknown eligibility or role in potential window"])
        older = CUTOFF - timedelta(days=16)
        old = newest | {"game_id": "unknown-old", "scheduled_at": older.isoformat(),
                        "known_at": (older + timedelta(hours=4)).isoformat()}
        self.assertEqual(window(self.payload | {"events": self.events + [old]})["status"],
                         "unambiguous_from_claims")
        tied = self.events[-1] | {"game_id": "tied-game"}
        self.assertEqual(window(self.payload | {"events": self.events + [tied]}),
                         {"status": "withheld", "selected_candidate_count": 14,
                          "eligibility_reasons": ["ambiguous event order at 15-game boundary"]})

    def test_preview_cli_only_outputs_fixed_reasons_for_withheld_window(self):
        private_event = self.events[0] | {"status": "unknown", "reason": "opaque-private-note"}
        payload = self.payload | {"universe_complete": False, "events": [private_event]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.json"
            path.write_text(json.dumps(payload))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(checker.main(["--window", str(path)]), 0)
        preview = json.loads(out.getvalue())
        self.assertEqual(preview["status"], "shape_valid_not_approved")
        self.assertEqual(preview["claimed_window"], {
            "status": "withheld", "selected_candidate_count": 0, "eligibility_reasons": [
                "event universe not independently verified",
                "fewer than 15 eligible games",
                "unknown eligibility or role in potential window",
            ],
        })
        for private in ("opaque-private-note", "fixture:", "history-"):
            self.assertNotIn(private, out.getvalue())
        self.assertIsNone(self.archive.manifest_at("player", "2026", CUTOFF))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM artifact_admission_audit").fetchone(), (0,))

    def test_post_acquisition_timestamp_must_not_round_into_the_grant(self):
        falsely_rounded = ACQUIRED.isoformat().replace("+00:00", ".0000009+00:00")
        invalid = self.payload | {"verified_at": falsely_rounded}
        body = self.approve(invalid, grant_id="lossy-time")
        with self.assertRaises(PublicationDenied):
            self.publisher.publish("authorized", "lossy-time", body)
        self.assertIsNone(self.archive.manifest_at("player", "2026", CUTOFF))

        valid = self.approve(grant_id="exact-time", revision="corrected-revision")
        receipt = self.publisher.publish("authorized", "exact-time", valid)
        view = self.archive.read_revision("player", "2026", CUTOFF, known_by=CUTOFF)
        self.assertEqual(view.revision_id, receipt.revision_id)
        self.assertEqual(view.manifest.verified_at, ACQUIRED)

    def test_preview_rejects_lossy_event_and_cutoff_timestamp_encodings(self):
        bad_cutoff = self.payload["cutoff"].replace("T", " ")
        bad_schedule = self.events[0]["scheduled_at"].replace("+00:00", ".0000009Z")
        bad_known = self.events[0]["known_at"].replace("+00:00", "+00:00:00")
        variants = (
            self.payload | {"cutoff": bad_cutoff},
            self.payload | {"events": [self.events[0] | {"scheduled_at": bad_schedule}]},
            self.payload | {"events": [self.events[0] | {"known_at": bad_known}]},
        )
        for variant in variants:
            with self.subTest(variant=variant), self.assertRaisesRegex(
                    PublicationDenied, "^Invalid offline coverage manifest$"):
                checker.preview_coverage_manifest(json.dumps(variant).encode())

    def test_preview_rejects_invalid_structure_and_archive_rules(self):
        for variant in (self.payload | {"scope": "starts"},
                        self.payload | {"events": self.events + self.events[:1]},
                        self.payload | {"events": [self.events[0] | {"value": 1}]}):
            with self.subTest(), self.assertRaisesRegex(
                    PublicationDenied, "^Invalid offline coverage manifest$"):
                checker.preview_coverage_manifest(json.dumps(variant).encode())
        with self.assertRaises(PublicationDenied):
            checker.preview_coverage_manifest(b"x" * (checker.MAX_BYTES + 1))

    def test_preview_cli_does_not_echo_content_or_write_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private-file.json"
            path.write_text(json.dumps(self.payload))
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(checker.main(["--window", str(path)]), 0)
                self.assertEqual(checker.main([str(path.with_name("missing"))]), 1)
            self.assertEqual(json.loads(out.getvalue())["status"], "shape_valid_not_approved")
            self.assertEqual(json.loads(out.getvalue())["claimed_window"]["selected_candidate_count"], 15)
            self.assertNotIn("history-", out.getvalue())
            self.assertNotIn("fixture:", out.getvalue())
            self.assertEqual(err.getvalue().strip(), "Offline coverage manifest unavailable")
            self.assertEqual(list(Path(directory).iterdir()), [path])
        self.assertIsNone(self.archive.manifest_at("player", "2026", CUTOFF))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM artifact_admission_audit").fetchone(), (0,))

    def test_admitted_manifest_powers_existing_strict_replay(self):
        body = self.approve()
        receipt = self.publisher.publish("authorized", "grant", body)
        rev = self.archive.read_revision("player", "2026", CUTOFF, known_by=CUTOFF)
        self.assertEqual(receipt.revision_id, rev.revision_id)
        self.assertIn(f"#sha256:{sha256(body).hexdigest()}", rev.source_ref)
        self.assertEqual(rev.known_at, self.now)
        self.assertEqual(self.store.db.execute(
            "SELECT outcome FROM artifact_admission_audit WHERE audit_id=?",
            (receipt.admission_audit_id,)).fetchone(), ("allowed",))

        for team in ("home", "away"):
            self.store.add_team(team, Sport.NFL, team)
        self.store.add_player("player", Sport.NFL, "P")
        for event in self.events:
            gid = event["game_id"]
            start = datetime.fromisoformat(event["scheduled_at"])
            self.store.add_game(gid, Sport.NFL, "2026", start, "home", "away")
            self.store.record_fetch("fixture", "fixture:stats",
                                    datetime.fromisoformat(event["known_at"]),
                                    [("player", gid, "yards", Decimal(30))])
        target = CUTOFF + timedelta(hours=1)
        self.store.add_game("target", Sport.NFL, "2026", target, "home", "away")
        self.store.record_lines("fixture", "fixture:lines", self.now,
                               [("player", "target", "yards", Decimal(15))])
        with self.archive.replay_snapshot() as lookup:
            run_universe(self.store, "replay", Sport.NFL, "yards", target,
                         target + timedelta(seconds=1), timedelta(hours=1),
                         target + timedelta(hours=5), manifest_at=lookup)
        records = self.store.evaluations("replay")
        self.assertEqual(len(records), 2)
        self.assertEqual({r["coverage"] for r in records}, {"verified"})
        self.assertEqual(next(r["hits"] for r in records if r["direction"] == "over"), 15)

    def test_same_source_evidence_cannot_publish_at_a_new_time(self):
        body = self.approve()
        first = self.publisher.publish("authorized", "grant", body)
        instant_retry = self.publisher.publish("authorized", "grant", body)
        self.assertEqual(instant_retry.revision_id, first.revision_id)
        self.now += timedelta(minutes=2)
        self.approve(body=body, grant_id="second-grant")
        with self.assertRaises(PublicationDenied):
            self.publisher.publish("authorized", "second-grant", body)
        latest = self.archive.read_revision("player", "2026", CUTOFF, known_by=CUTOFF)
        self.assertEqual((latest.revision_id, latest.known_at), (first.revision_id, first.known_at))

    def test_earlier_source_evidence_cannot_replace_a_distinct_correction(self):
        original = self.approve()
        self.publisher.publish("authorized", "grant", original)
        self.now += timedelta(minutes=2)
        corrected = self.approve(self.payload | {"universe_complete": False},
                                 grant_id="corrected", revision="corrected-revision")
        latest = self.publisher.publish("authorized", "corrected", corrected)
        self.now += timedelta(minutes=2)
        with self.assertRaises(PublicationDenied):
            self.publisher.publish("authorized", "grant", original)
        selected = self.archive.read_revision("player", "2026", CUTOFF, known_by=CUTOFF)
        self.assertEqual(selected.revision_id, latest.revision_id)
        self.assertFalse(selected.manifest.universe_complete)

    def test_never_backdates_a_late_admission(self):
        body = self.approve()
        self.now = CUTOFF + timedelta(minutes=5)
        result = self.publisher.publish("authorized", "grant", body)
        self.assertEqual(result.known_at, self.now)
        self.assertIsNone(self.archive.manifest_at("player", "2026", CUTOFF))
        self.assertIsNotNone(self.archive.read_revision("player", "2026", CUTOFF,
                                                        known_by=self.now))

    def test_scope_digest_and_revocation_fail_closed(self):
        body = self.approve()
        for session, payload in (("other", body), ("outside", body),
                                 ("authorized", body + b" ")):
            with self.subTest(session=session), self.assertRaises(PublicationDenied):
                self.publisher.publish(session, "grant", payload)
        self.admission.revoke("tenant", "grant")
        with self.assertRaises(PublicationDenied):
            self.publisher.publish("authorized", "grant", body)
        self.assertIsNone(self.archive.manifest_at("player", "2026", CUTOFF))


    def test_publish_refuses_consent_withdrawn_after_byte_admission(self):
        for revoke in (True, False):
            with self.subTest(revoke=revoke):
                grant_id = "grant-revoked" if revoke else "session-disabled"
                body = self.approve(grant_id=grant_id)
                admit = self.admission.admit

                def admit_then_withdraw(*args, **kwargs):
                    result = admit(*args, **kwargs)
                    self.assertTrue(result.allowed)
                    if revoke:
                        self.assertTrue(self.admission.revoke("tenant", grant_id))
                    else:
                        self.store.save_session(Session("authorized", "tenant", frozenset(), False))
                    return result

                with patch.object(self.admission, "admit", side_effect=admit_then_withdraw):
                    with self.assertRaises(PublicationDenied):
                        self.publisher.publish("authorized", grant_id, body)
                self.assertIsNone(self.archive.manifest_at("player", "2026", CUTOFF))

    def test_publication_holds_the_consent_writer_for_combined_and_separate_files(self):
        for combined in (True, False):
            with self.subTest(combined=combined), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "store.sqlite"
                archive_path = path if combined else Path(directory) / "archive.sqlite"
                with contextlib.closing(Store(path)) as store, ManifestArchive(archive_path) as archive:
                    store.save_session(Session("authorized", "tenant", frozenset(), True))
                    self.admission = ArtifactAdmission(store, clock=lambda: self.now)
                    publisher = ManifestPublisher(self.admission, archive, tenant_id="tenant",
                                                  trusted_source_ids=frozenset({SOURCE}))
                    body = self.approve()
                    original_record = archive.record_admitted

                    def checked_record(*args, **kwargs):
                        self.assertTrue(store.db.in_transaction)
                        with contextlib.closing(sqlite3.connect(path, timeout=0)) as other:
                            with self.assertRaises(sqlite3.OperationalError):
                                other.execute("BEGIN IMMEDIATE")
                        return original_record(*args, **kwargs)

                    with patch.object(archive, "record_admitted", side_effect=checked_record):
                        receipt = publisher.publish("authorized", "grant", body)
                    self.assertEqual(archive.read_revision("player", "2026", CUTOFF,
                                                           known_by=CUTOFF).revision_id, receipt.revision_id)

    def test_archive_writer_wait_cannot_backdate_or_extend_approval(self):
        for expired in (False, True):
            with self.subTest(expired=expired), ManifestArchive() as archive:
                self.now = CUTOFF - timedelta(minutes=10)
                expires = CUTOFF + timedelta(minutes=2)
                acquired_writer_at = expires if expired else CUTOFF + timedelta(minutes=1)
                grant_id = f"lock-wait-{expired}"
                body = self.approve(grant_id=grant_id, expires_at=expires)
                publisher = ManifestPublisher(self.admission, archive, tenant_id="tenant",
                                              trusted_source_ids=frozenset({SOURCE}))
                write = archive._write

                @contextlib.contextmanager
                def after_writer_wait(consent_db):
                    with write(consent_db) as db:
                        self.now = acquired_writer_at
                        yield db

                with patch.object(archive, "_write", side_effect=after_writer_wait):
                    if expired:
                        with self.assertRaises(PublicationDenied):
                            publisher.publish("authorized", grant_id, body)
                    else:
                        receipt = publisher.publish("authorized", grant_id, body)
                        self.assertEqual(receipt.known_at, acquired_writer_at)
                self.assertIsNone(archive.manifest_at("player", "2026", CUTOFF))
                revision = archive.read_revision("player", "2026", CUTOFF, known_by=expires)
                if expired:
                    self.assertIsNone(revision)
                else:
                    self.assertEqual((revision.revision_id, revision.known_at),
                                     (receipt.revision_id, acquired_writer_at))

    def test_nested_publication_cannot_use_uncommitted_consent(self):
        body = self.approve()
        with self.store._tx():
            with self.assertRaises(PublicationDenied):
                self.publisher.publish("authorized", "grant", body)
        self.assertIsNone(self.archive.manifest_at("player", "2026", CUTOFF))

    def test_distinct_source_and_purpose_cannot_publish_coverage(self):
        wrong_source = self.approve(source_id="stats-only")
        wrong_purpose = self.approve(grant_id="other-purpose", purpose="nfl-weekly-stats")
        for grant, body in (("grant", wrong_source), ("other-purpose", wrong_purpose)):
            with self.assertRaises(PublicationDenied):
                self.publisher.publish("authorized", grant, body)
        self.assertIsNone(self.archive.manifest_at("player", "2026", CUTOFF))

    def test_fields_and_attestations_are_strict(self):
        variants = (
            self.payload | {"events": [self.events[0] | {"value": 20}]},
            self.payload | {"events": [self.events[0], self.events[0]]},
            self.payload | {"verified_at": CUTOFF.isoformat()},
            self.payload | {"known_at": ACQUIRED.isoformat()},
            self.payload | {"universe_complete": "true"},
            self.payload | {"events": [self.events[0] | {"scheduled_at": (
                CUTOFF - timedelta(days=17)).isoformat()}]},
        )
        for i, variant in enumerate(variants):
            grant = f"grant-{i}"
            body = self.approve(variant, grant_id=grant, revision=grant)
            with self.subTest(i=i), self.assertRaisesRegex(PublicationDenied, "not publishable"):
                self.publisher.publish("authorized", grant, body)
        self.assertIsNone(self.archive.manifest_at("player", "2026", CUTOFF))

    def test_duplicate_member_and_unbounded_input_refused(self):
        body = self.approve(body=b'{"version":1,"version":1}')
        for payload in (body, b"x" * ((2 ** 20) + 1), bytearray(body)):
            with self.assertRaises(PublicationDenied):
                self.publisher.publish("authorized", "grant", payload)

    def test_deny_expiry_and_disabled_session_at_admission(self):
        body = self.approve()
        self.store.save_session(Session("authorized", "tenant", frozenset(), False))
        with self.assertRaises(PublicationDenied):
            self.publisher.publish("authorized", "grant", body)
        self.store.save_session(Session("authorized", "tenant", frozenset(), True))
        self.now = CUTOFF + timedelta(days=1)
        with self.assertRaises(PublicationDenied):
            self.publisher.publish("authorized", "grant", body)
