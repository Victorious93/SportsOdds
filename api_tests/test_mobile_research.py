import contextlib
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import io
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from fastapi.testclient import TestClient

from sportsodds.artifacts import ArtifactAdmission, ArtifactGrant
from sportsodds.history import Sport
from sportsodds.manifest_import import ManifestPublisher, PURPOSE
from sportsodds.manifest_store import ManifestArchive
from sportsodds.mobile_api import create_app
from sportsodds.news_review_import import (
    NewsReviewDenied, NewsReviewPublisher, PURPOSE as NEWS_PURPOSE, SOURCE_ID as NEWS_SOURCE_ID,
)
from sportsodds.session_policy import Session
from sportsodds.stored_research_preflight import main as preflight
from sportsodds.store import Store


class MobileResearchTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "fixture.sqlite"
        self.catalog = Path(tmp.name) / "trusted-example.json"
        self.archive = Path(tmp.name) / "coverage.sqlite"
        self.cutoff = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
        self.now = lambda: self.cutoff + timedelta(minutes=1)
        self.headers = {"Authorization": "Bearer " + "a" * 43}
        self.url = "/v1/research/target"
        self.events = []
        self.seed()
        self.report = {
            "cutoff": self.cutoff.isoformat(), "verified_at": self.cutoff.isoformat(),
            "sport": "NBA", "season": "2026", "scope": "all", "player_id": "p",
            "metric": "metric", "direction": "over", "universe_source": "fixture:universe",
            "universe_complete": True, "events": self.events,
        }
        self.publish()
        self.client = self.app()

    def app(self, *, catalog=True, archive=False):
        return TestClient(create_app(self.db, "a" * 43, clock=self.now,
                                      research_catalog=self.catalog if catalog else None,
                                      research_archive=self.archive if archive else None))

    def publish(self):
        self.catalog.write_text(json.dumps({"version": 1, "reports": {"target": self.report}}))

    def seed(self, *, include_news=True):
        store = Store(self.db)
        try:
            sport, cutoff = Sport.NBA, self.cutoff
            store.add_team("a", sport, "A")
            store.add_team("b", sport, "B")
            store.add_player("p", sport, "P")
            store.add_game("target", sport, "2026", cutoff + timedelta(hours=1), "a", "b")
            for i in range(1, 18):
                gid, at = f"g{i:02}", cutoff - timedelta(days=i)
                store.add_game(gid, sport, "2026", at, "a", "b")
                self.events.append({"game_id": gid, "scheduled_at": at.isoformat(),
                                    "status": "eligible", "reason": "synthetic fixture",
                                    "source_ref": f"fixture:appearance:{i}",
                                    "known_at": (at + timedelta(hours=3)).isoformat()})
                store.record_fetch("fixture", f"fixture:stat:{i}", at + timedelta(hours=4),
                                   [("p", gid, "metric", Decimal(0 if i in (14, 15) else 10))])  # oldest misses: no recent_misses (#73)
            at = cutoff - timedelta(minutes=10)
            store.record_availability("fixture", "fixture:injury", at,
                                      [("p", "target", "available", None)])
            store.record_participations("fixture", "fixture:matchup", at, [("p", "target", "a")])
            if include_news:
                store.record_news("fixture", "fixture:news", at, ["p"], [],
                                  reviewed_empty={"p": "Synthetic review."})
            store.record_lines("fixture", "fixture:line", at,
                               [("p", "target", "metric", Decimal("5.0"))])
        finally:
            store.close()

    def response(self):
        return self.client.get(self.url, headers=self.headers)

    def test_exact_threshold_and_read_only(self):
        before = self.db.read_bytes()
        r = self.response()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        d = r.json()
        self.assertEqual(d["qualification"], {"hits": 13, "window": 15, "tier": "minimum"})
        self.assertEqual(d["status"], "qualified_at_cutoff")
        self.assertFalse(d["live_verified"])
        self.assertEqual(d["evidence_summary"],
                         "Met the research rule at the stored cutoff: 13 hits in 15 eligible games. "
                         "This is not a live result or a forecast.")
        self.assertEqual(d["line"], "5.0")
        self.assertEqual(len(d["provenance"]["line_and_stat_fetch_ids"]), 16)
        self.assertIn(d["provenance"]["line_fetch_id"], d["provenance"]["line_and_stat_fetch_ids"])
        self.assertEqual(len(d["provenance"]["context_checked_at"]), 4)
        self.assertEqual(d["evidence_freshness"], {
            name: "within_window" for name in ("line", "injury", "availability", "matchup", "news")
        })
        self.assertNotIn("fixture:", r.text)
        self.assertEqual(self.db.read_bytes(), before)

    def test_line_value_is_hidden_immediately_after_freshness_window(self):
        boundary = self.cutoff + timedelta(minutes=20)  # fixture line recorded 10 minutes before original cutoff
        self.now = lambda: boundary + timedelta(minutes=1)
        self.client = self.app()
        for delta, line, timing in (
            (timedelta(), "5.0", "within_window"),
            (timedelta(microseconds=1), None, "outside_window"),
        ):
            with self.subTest(delta=delta):
                stamp = (boundary + delta).isoformat()
                self.report.update(cutoff=stamp, verified_at=stamp)
                self.publish()
                reply = self.response()
                self.assertEqual(reply.status_code, 200, reply.text)
                report = reply.json()
                self.assertEqual(report["line"], line)
                self.assertEqual(report["evidence_freshness"]["line"], timing)
                self.assertIn(report["provenance"]["line_fetch_id"],
                              report["provenance"]["line_and_stat_fetch_ids"])
                self.assertEqual(report["qualification"]["hits"], 13 if line is not None else None)

    def test_noncanonical_game_times_cannot_pass_strict_snapshot(self):
        self.publish_through_admission()
        self.select_archive()
        valid = self.response()
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(valid.json()["qualification"]["hits"], 13)
        for game_id, transform in (
            ("target", lambda stamp: stamp.replace("+00:00", "1+00:00")),
            ("g01", lambda stamp: stamp.replace("+00:00", "Z")),
        ):
            with self.subTest(game_id=game_id):
                with contextlib.closing(Store(self.db)) as store, store._tx():
                    original, = store.db.execute(
                        "SELECT scheduled_at FROM games WHERE game_id = ?", (game_id,)
                    ).fetchone()
                    store.db.execute(
                        "UPDATE games SET scheduled_at = ? WHERE game_id = ?",
                        (transform(original), game_id),
                    )
                before = self.db.read_bytes()
                result = self.response()
                with contextlib.closing(Store(self.db)) as store, store._tx():
                    unchanged = self.db.read_bytes() == before
                    store.db.execute(
                        "UPDATE games SET scheduled_at = ? WHERE game_id = ?",
                        (original, game_id),
                    )
                self.assertEqual(result.status_code, 503, result.text)
                self.assertEqual(result.json(), {"detail": "Stored research unavailable"})
                self.assertTrue(unchanged)

    def test_report_revision_ignores_evidence_not_known_at_cutoff(self):
        before = self.response().json()
        revision = before["report_revision"]
        self.assertRegex(revision, "^v1:[0-9a-f]{64}$")
        store = Store(self.db)
        try:
            store.record_lines("fixture", "fixture:late", self.cutoff + timedelta(minutes=1),
                               [("p", "target", "metric", Decimal("6.0"))])
        finally:
            store.close()
        self.assertEqual(self.response().json(), before)

    def test_report_revision_changes_with_exact_provenance_even_at_same_line_value(self):
        before = self.response().json()
        store = Store(self.db)
        try:
            store.record_lines("fixture", "fixture:correction", self.cutoff,
                               [("p", "target", "metric", Decimal("5.0"))])
        finally:
            store.close()
        after = self.response().json()
        self.assertEqual(before["as_of"], after["as_of"])
        self.assertEqual(before["line"], after["line"])
        self.assertNotEqual(before["provenance"]["line_fetch_id"], after["provenance"]["line_fetch_id"])
        self.assertNotEqual(before["report_revision"], after["report_revision"])

    def test_report_revision_tracks_exact_context_without_exposing_provider_text(self):
        before = self.response().json()
        at = self.cutoff - timedelta(minutes=10)
        store = Store(self.db)
        try:
            available = store.record_availability("fixture", "fixture:replacement", at,
                                                  [("p", "target", "available", "synthetic private note")])
            matchup = store.record_participations("fixture", "fixture:replacement", at,
                                                  [("p", "target", "a")])
            store.record_availability("fixture", "fixture:later", self.cutoff + timedelta(minutes=1),
                                      [("p", "target", "out", None)])
        finally:
            store.close()
        reply = self.response()
        after = reply.json()
        self.assertEqual(before["qualification"], after["qualification"])
        self.assertEqual(before["provenance"]["context_checked_at"], after["provenance"]["context_checked_at"])
        self.assertEqual(after["provenance"].get("availability_check_fetch_id"), available)
        self.assertEqual(after["provenance"].get("matchup_check_fetch_id"), matchup)
        self.assertNotEqual(before["report_revision"], after["report_revision"])
        self.assertNotIn("synthetic private note", reply.text)
        self.assertNotIn("fixture:replacement", reply.text)

    def test_guided_questions_are_grounded_in_the_same_stored_report(self):
        report = self.response().json()
        answers = report["guided_answers"]
        self.assertEqual(set(answers), {"decision", "coverage", "line", "timing"})
        self.assertEqual(answers["decision"], report["evidence_summary"])
        self.assertIn("15 eligible games", answers["coverage"])
        self.assertIn("5.0", answers["line"])
        self.assertIn(f"#{report['provenance']['line_fetch_id']}", answers["line"])
        self.assertIn(report["provenance"]["line_freshness_at"], answers["line"])
        self.assertIn("not a live line", answers["line"])
        self.assertIn("within their allowed windows", answers["timing"])
        self.assertIn("Timing alone does not establish qualification", answers["timing"])

    def test_guided_answers_do_not_invent_missing_coverage_or_line(self):
        self.report["metric"] = "unrecorded_metric"
        self.publish()
        report = self.response().json()
        answers = report["guided_answers"]
        self.assertIn("No verified hit count", answers["decision"])
        self.assertIn("incomplete", answers["coverage"])
        self.assertNotIn("g01", answers["coverage"])
        self.assertEqual(answers["line"], "No usable stored line was found at this cutoff.")

    def test_timing_answer_separates_missing_from_outside_the_window(self):
        self.report["player_id"] = "other"
        self.publish()
        store = Store(self.db)
        try:
            store.add_player("other", Sport.NBA, "Other fixture player")
            key = ("other", "target", "metric")
            store.record_lines("fixture", "fixture:outside", self.cutoff, [(*key, Decimal("5.0"))],
                               observed_at={key: self.cutoff - timedelta(hours=3)})
            store.record_news("fixture", "fixture:late", self.cutoff + timedelta(minutes=1),
                              ["other"], [], reviewed_empty={"other": "Synthetic late review."})
        finally:
            store.close()
        report = self.response().json()
        self.assertEqual(report["status"], "withheld")
        self.assertEqual(report["evidence_freshness"]["news"], "missing")
        self.assertEqual(report["evidence_freshness"]["line"], "outside_window")
        answer = report["guided_answers"]["timing"]
        self.assertIn("No verified timestamp: injury, availability, matchup, news.", answer)
        self.assertIn("Outside the allowed window: line.", answer)
        self.assertIn("Not a live check.", answer)
        self.assertNotIn("Synthetic late review", answer)

    def test_news_audit_references_the_exact_player_review_used_at_cutoff(self):
        store = Store(self.db)
        try:
            at = self.cutoff - timedelta(minutes=5)
            store.add_player("other", Sport.NBA, "Other")
            store.record_news("fixture", "fixture:first", at, ["p"], [],
                              reviewed_empty={"p": "First private review"})
            winner = store.record_news("fixture", "fixture:tie", self.cutoff, ["p"], [],
                                       reviewed_at=at, reviewed_empty={"p": "Private review note"})
            store.record_news("fixture", "fixture:discovery", self.cutoff, ["p", "other"],
                              [("other", "Other player's headline", "https://example.test/other", at)])
            store.record_news("fixture", "fixture:future", self.cutoff + timedelta(minutes=1),
                              ["p"], [], reviewed_empty={"p": "Future review"})
        finally:
            store.close()
        response = self.response()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["status"], "qualified_at_cutoff")
        provenance = data["provenance"]
        self.assertEqual(provenance.get("news_check_fetch_id"), winner)
        self.assertEqual(datetime.fromisoformat(provenance["news_check_known_at"]), self.cutoff)
        self.assertEqual(provenance["context_checked_at"]["news"], at.isoformat())
        self.assertNotIn(winner, provenance["line_and_stat_fetch_ids"])
        for private in ("fixture:", "Private review note", "Other player's headline", "example.test"):
            self.assertNotIn(private, response.text)


    def test_chat_cites_the_exact_saved_news_review_only(self):
        self.publish_through_admission()
        self.select_archive()
        store = Store(self.db)
        try:
            reviewed = self.cutoff - timedelta(minutes=5)
            exact = store.record_news("fixture", "fixture:exact-review", self.cutoff, ["p"], [],
                                      reviewed_at=reviewed, reviewed_empty={"p": "Private review note"})
            future = store.record_news("fixture", "fixture:future-review", self.cutoff + timedelta(minutes=1),
                                       ["p"], [], reviewed_empty={"p": "Future review note"})
        finally:
            store.close()
        app = create_app(self.db, "a" * 43, clock=self.now, research_catalog=self.catalog,
                         research_archive=self.archive, research_chat_enabled=True)
        with TestClient(app) as client:
            report = client.get(self.url, headers=self.headers)
            self.assertEqual(report.status_code, 200, report.text)
            provenance = report.json()["provenance"]
            self.assertEqual(provenance["news_check_fetch_id"], exact)
            before = self.db.read_bytes()
            chat = client.post("/v1/research-chat", headers=self.headers, json={"question": "report for target1"})
            self.assertFalse(chat.json()["grounded"])
            # The fixture report ID has no digits. Ask by its explicit game ID.
            chat = client.post("/v1/research-chat", headers=self.headers, json={"question": "report for target"})
            self.assertEqual(chat.status_code, 200)
            body = chat.json()
            self.assertTrue(body["grounded"])
            self.assertIn("13 hits in 15 eligible games", body["text"])
            citation, = body["citations"]
            self.assertEqual(citation["game_id"], "target")
            self.assertEqual(citation["as_of"], report.json()["as_of"])
            self.assertEqual(citation["fetch_ids"], provenance["line_and_stat_fetch_ids"] + [exact])
            self.assertNotIn(future, citation["fetch_ids"])
            for private in ("fixture:", "Private review note", "Future review note"):
                self.assertNotIn(private, chat.text)
            self.assertEqual(self.db.read_bytes(), before)

    def test_impossible_saved_news_chronology_cannot_qualify_or_fall_back(self):
        self.publish_through_admission()
        self.select_archive()
        store = Store(self.db)
        try:
            # A malformed snapshot says a newer review occurred after it became known.
            known = (self.cutoff - timedelta(minutes=5)).isoformat(timespec="microseconds")
            reviewed = (self.cutoff - timedelta(minutes=2)).isoformat(timespec="microseconds")
            with store._tx():
                newer = store.db.execute(
                    "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                    ("fixture", "fixture:corrupt-review", known),
                ).lastrowid
                store.db.execute(
                    "INSERT INTO news_checks (player_id, fetch_id, empty_review_note, reviewed_at) "
                    "VALUES (?, ?, ?, ?)", ("p", newer, "Synthetic review.", reviewed),
                )
        finally:
            store.close()
        before = self.db.read_bytes()
        response = self.response()
        self.assertEqual(response.status_code, 503, response.text)
        self.assertNotIn("fixture:corrupt-review", response.text)
        self.assertNotIn("qualified_at_cutoff", response.text)
        self.assertEqual(self.db.read_bytes(), before)

    def test_imported_article_under_no_news_grant_cannot_qualify_or_be_cited(self):
        self.publish_through_admission()
        self.select_archive()
        self.assertEqual(self.response().json()["status"], "qualified_at_cutoff")
        stamp = (self.cutoff - timedelta(minutes=1)).isoformat(timespec="microseconds")
        headline = "Synthetic article outside the no-news scope"
        url = "https://example.test/unapproved-article"
        with contextlib.closing(Store(self.db)) as store, store._tx():
            fetch_id = store.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                (NEWS_SOURCE_ID, "fixture:unapproved-article", stamp),
            ).lastrowid
            store.db.execute(
                "INSERT INTO news_checks (player_id, fetch_id, reviewed_at) VALUES (?, ?, ?)",
                ("p", fetch_id, stamp),
            )
            store.db.execute(
                "INSERT INTO news_items (player_id, headline, url, published_at, fetch_id) "
                "VALUES (?, ?, ?, ?, ?)", ("p", headline, url, stamp, fetch_id),
            )
        before = self.db.read_bytes()
        app = create_app(self.db, "a" * 43, clock=self.now, research_catalog=self.catalog,
                         research_archive=self.archive, research_chat_enabled=True)
        with TestClient(app) as client:
            detail = client.get(self.url, headers=self.headers)
            chat = client.post("/v1/research-chat", headers=self.headers,
                               json={"question": "report for target"})
        with self.subTest(surface="detail"):
            self.assertEqual(detail.status_code, 503, detail.text)
            self.assertEqual(detail.headers["Cache-Control"], "no-store")
            self.assertNotIn("qualified_at_cutoff", detail.text)
        with self.subTest(surface="chat"):
            self.assertEqual(chat.status_code, 200, chat.text)
            self.assertEqual(chat.headers["Cache-Control"], "no-store")
            self.assertFalse(chat.json()["grounded"])
            self.assertEqual(chat.json()["citations"], [])
        for response in (detail, chat):
            self.assertNotIn(headline, response.text)
            self.assertNotIn(url, response.text)
        self.assertEqual(self.db.read_bytes(), before)

    def test_imported_gdelt_discovery_cannot_be_read_as_verified_news(self):
        self.publish_through_admission()
        self.select_archive()
        self.assertEqual(self.response().json()["status"], "qualified_at_cutoff")
        stamp = (self.cutoff - timedelta(minutes=1)).isoformat(timespec="microseconds")
        # Emulate an older imported database which misclassified discovery.
        with contextlib.closing(Store(self.db)) as store, store._tx():
            fetch_id = store.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                ("gdelt-discovery", "fixture:misclassified-discovery", stamp),
            ).lastrowid
            store.db.execute(
                "INSERT INTO news_checks (player_id, fetch_id, empty_review_note, reviewed_at) "
                "VALUES (?, ?, ?, ?)", ("p", fetch_id, "Synthetic archived discovery note.", stamp),
            )
        before = self.db.read_bytes()
        response = self.response()
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("misclassified-discovery", response.text)
        self.assertNotIn("qualified_at_cutoff", response.text)
        self.assertEqual(self.db.read_bytes(), before)

    def test_article_published_after_saved_review_cannot_qualify_or_fall_back(self):
        self.publish_through_admission()
        self.select_archive()
        current = self.response()
        self.assertEqual(current.status_code, 200, current.text)
        self.assertEqual(current.json()["status"], "qualified_at_cutoff")
        reviewed = self.cutoff - timedelta(minutes=5)
        known = self.cutoff - timedelta(minutes=2)
        with contextlib.closing(Store(self.db)) as store, store._tx():
            fetch_id = store.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                ("fixture", "fixture:late-article", known.isoformat(timespec="microseconds")),
            ).lastrowid
            store.db.execute(
                "INSERT INTO news_checks (player_id, fetch_id, reviewed_at) VALUES (?, ?, ?)",
                ("p", fetch_id, reviewed.isoformat(timespec="microseconds")),
            )
            store.db.execute(
                "INSERT INTO news_items (player_id, headline, url, published_at, fetch_id) "
                "VALUES (?, ?, ?, ?, ?)",
                ("p", "Synthetic late headline", "https://example.test/late",
                 (reviewed + timedelta(microseconds=1)).isoformat(timespec="microseconds"), fetch_id),
            )
        before = self.db.read_bytes()
        response = self.response()
        self.assertEqual(response.status_code, 503, response.text)
        self.assertNotIn("Synthetic late headline", response.text)
        self.assertNotIn("qualified_at_cutoff", response.text)
        self.assertEqual(self.db.read_bytes(), before)

    def test_malformed_saved_article_cannot_qualify_or_fall_back(self):
        self.publish_through_admission()
        self.select_archive()
        at = self.cutoff - timedelta(minutes=2)
        with contextlib.closing(Store(self.db)) as store:
            fetch_id = store.record_news(
                "fixture", "fixture:article-review", at, ["p"],
                [("p", "Synthetic headline", "https://example.test/review", at)],
            )
        valid = self.response()
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(valid.json()["status"], "qualified_at_cutoff")
        self.assertEqual(valid.json()["provenance"]["news_check_fetch_id"], fetch_id)
        for index, (headline, url) in enumerate((
            ("  ", "https://example.test/review"),
            ("Synthetic headline", "https://example.test/malformed article"),
        )):
            with self.subTest(headline=headline, url=url):
                with contextlib.closing(Store(self.db)) as store, store._tx():
                    stamp = (at + timedelta(seconds=index + 1)).isoformat(timespec="microseconds")
                    newer = store.db.execute(
                        "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                        ("fixture", "fixture:malformed-article", stamp),
                    ).lastrowid
                    store.db.execute(
                        "INSERT INTO news_checks (player_id, fetch_id, reviewed_at) VALUES (?, ?, ?)",
                        ("p", newer, stamp),
                    )
                    store.db.execute(
                        "INSERT INTO news_items (player_id, headline, url, published_at, fetch_id) "
                        "VALUES (?, ?, ?, ?, ?)", ("p", headline, url, stamp, newer),
                    )
                before = self.db.read_bytes()
                response = self.response()
                self.assertEqual(response.status_code, 503, response.text)
                self.assertNotIn("example.test", response.text)
                self.assertNotIn("qualified_at_cutoff", response.text)
                self.assertEqual(self.db.read_bytes(), before)

    def test_saved_article_timestamp_must_match_store_format(self):
        self.publish_through_admission()
        self.select_archive()
        reviewed = self.cutoff - timedelta(minutes=2)
        with contextlib.closing(Store(self.db)) as store:
            exact = store.record_news("fixture", "fixture:article-stamp", reviewed, ["p"],
                                      [("p", "Synthetic timestamp article", "https://example.test/stamp", reviewed)])
        valid = self.response()
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(valid.json()["status"], "qualified_at_cutoff")
        self.assertEqual(valid.json()["provenance"]["news_check_fetch_id"], exact)
        canonical = reviewed.isoformat(timespec="microseconds")
        stamps = (
            canonical.replace("+00:00", "Z"),
            canonical.replace("T", " "),
            canonical.replace("+00:00", "9+00:00"),
            b"invalid binary timestamp",
        )
        for stamp in stamps:
            with self.subTest(stamp=stamp), contextlib.closing(Store(self.db)) as store:
                with store._tx():
                    # An imported snapshot may have appended a malformed replacement.
                    newer = store.db.execute(
                        "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                        ("fixture", "fixture:corrupt-article-stamp", canonical),
                    ).lastrowid
                    store.db.execute(
                        "INSERT INTO news_checks (player_id, fetch_id, reviewed_at) VALUES (?, ?, ?)",
                        ("p", newer, canonical),
                    )
                    store.db.execute(
                        "INSERT INTO news_items (player_id, headline, url, published_at, fetch_id) VALUES (?, ?, ?, ?, ?)",
                        ("p", "Synthetic timestamp article", "https://example.test/stamp", stamp, newer),
                    )
                before = self.db.read_bytes()
                response = self.response()
                self.assertEqual(response.status_code, 503, response.text)
                self.assertNotIn("example.test", response.text)
                self.assertNotIn("qualified_at_cutoff", response.text)
                self.assertEqual(self.db.read_bytes(), before)

    def test_unusable_saved_empty_news_attestation_cannot_qualify(self):
        self.publish_through_admission()
        self.select_archive()
        self.assertEqual(self.response().json()["status"], "qualified_at_cutoff")
        samples = (
            ("  ", False),
            (b"malformed synthetic attestation", False),
            ("Synthetic no-news attestation conflicts with item.", True),
        )
        for index, (note, includes_article) in enumerate(samples):
            with self.subTest(index=index):
                stamp = (self.cutoff - timedelta(minutes=4-index)).isoformat(timespec="microseconds")
                with contextlib.closing(Store(self.db)) as store, store._tx():
                    fetch_id = store.db.execute(
                        "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                        ("fixture", "fixture:malformed-attestation", stamp),
                    ).lastrowid
                    store.db.execute(
                        "INSERT INTO news_checks (player_id, fetch_id, empty_review_note, reviewed_at) "
                        "VALUES (?, ?, ?, ?)", ("p", fetch_id, note, stamp),
                    )
                    if includes_article:
                        store.db.execute(
                            "INSERT INTO news_items (player_id, headline, url, published_at, fetch_id) "
                            "VALUES (?, ?, ?, ?, ?)", ("p", "Synthetic headline", "https://example.test",
                                                       stamp, fetch_id),
                        )
                before = self.db.read_bytes()
                response = self.response()
                self.assertEqual(response.status_code, 503, response.text)
                self.assertNotIn("fixture:malformed-attestation", response.text)
                self.assertEqual(self.db.read_bytes(), before)

    def test_line_audit_uses_market_time_and_exact_cutoff_fetch(self):
        key = ("p", "target", "metric")
        market_time = self.cutoff - timedelta(minutes=31)
        store = Store(self.db)
        try:
            at = self.cutoff - timedelta(minutes=1)
            winner = store.record_lines("the_odds_api", "fixture:stale-capture", at,
                                        [(*key, Decimal("5.0"))], observed_at={key: market_time})
            future = self.cutoff + timedelta(minutes=1)
            store.record_lines("the_odds_api", "fixture:future-capture", future,
                               [(*key, Decimal("7.0"))], observed_at={key: future})
        finally:
            store.close()
        response = self.response()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        provenance = data["provenance"]
        self.assertEqual(provenance.get("line_fetch_id"), winner)
        self.assertEqual(provenance.get("line_freshness_at"), market_time.isoformat())
        self.assertIn(winner, provenance["line_and_stat_fetch_ids"])
        self.assertIn("stale or future line", data["reasons"])
        self.assertIsNone(data["line"])
        self.assertEqual(data["qualification"], {"hits": None, "window": 15, "tier": None})
        self.assertIn("outside the freshness window", data["guided_answers"]["line"])
        self.assertNotIn("5.0", data["guided_answers"]["line"])
        self.assertNotIn("fixture:", response.text)

    def test_impossible_line_observation_cannot_qualify_or_fall_back(self):
        self.publish_through_admission()
        self.select_archive()
        current = self.response()
        self.assertEqual(current.status_code, 200, current.text)
        self.assertEqual(current.json()["status"], "qualified_at_cutoff")
        for index, observed in enumerate((
            (self.cutoff - timedelta(minutes=1)).isoformat(timespec="microseconds"),
            "",
        )):
            with self.subTest(observed=observed):
                retrieved = (self.cutoff - timedelta(minutes=4-index)).isoformat(timespec="microseconds")
                with contextlib.closing(Store(self.db)) as store, store._tx():
                    fetch_id = store.db.execute(
                        "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                        ("fixture", "fixture:invalid-line-chronology", retrieved),
                    ).lastrowid
                    store.db.execute(
                        "INSERT INTO line_snapshots "
                        "(player_id, game_id, metric, line, fetch_id, observed_at) VALUES (?, ?, ?, ?, ?, ?)",
                        ("p", "target", "metric", "5.0", fetch_id, observed),
                    )
                before = self.db.read_bytes()
                result = self.response()
                self.assertEqual(result.status_code, 503, result.text)
                self.assertEqual(result.json(), {"detail": "Stored research unavailable"})
                self.assertEqual(self.db.read_bytes(), before)

    def test_invalid_selected_line_value_is_redacted_without_fallback(self):
        self.publish_through_admission()
        self.select_archive()
        valid = self.response()
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(valid.json()["qualification"]["hits"], 13)

        # Only the already-selected saved value is corrupt. Do not reuse the
        # older valid snapshot or expose a raw Decimal error to the client.
        app = create_app(self.db, "a" * 43, clock=self.now, research_catalog=self.catalog,
                         research_archive=self.archive, research_chat_enabled=True)
        for index, line in enumerate(("not a number", "NaN", "Infinity")):
            with self.subTest(line=line):
                at = (self.cutoff - timedelta(seconds=3-index)).isoformat(timespec="microseconds")
                with contextlib.closing(Store(self.db)) as store, store._tx():
                    fetch_id = store.db.execute(
                        "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                        ("fixture", "fixture:malformed-line", at),
                    ).lastrowid
                    store.db.execute(
                        "INSERT INTO line_snapshots "
                        "(player_id, game_id, metric, line, fetch_id, observed_at) VALUES (?, ?, ?, ?, ?, ?)",
                        ("p", "target", "metric", line, fetch_id, at),
                    )
                before = self.db.read_bytes()
                with TestClient(app) as client:
                    response = client.get(self.url, headers=self.headers)
                    chat = client.post("/v1/research-chat", headers=self.headers,
                                       json={"question": "report for target"})
                self.assertEqual(response.status_code, 503, response.text)
                self.assertEqual(response.json(), {"detail": "Stored research unavailable"})
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(chat.status_code, 200, chat.text)
                self.assertEqual(chat.headers["Cache-Control"], "no-store")
                self.assertFalse(chat.json()["grounded"])
                self.assertEqual(chat.json()["citations"], [])
                self.assertNotIn("fixture:malformed-line", chat.text)
                self.assertEqual(self.db.read_bytes(), before)

    def test_wrong_team_matchup_evidence_cannot_qualify_or_fall_back(self):
        self.publish_through_admission()
        self.select_archive()
        valid = self.response()
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(valid.json()["status"], "qualified_at_cutoff")

        at = self.cutoff - timedelta(minutes=2)
        with contextlib.closing(Store(self.db)) as store:
            store.add_team("unrelated", Sport.NBA, "Synthetic unrelated team")
            with self.assertRaises(ValueError):
                store.record_participations("fixture", "fixture:other-team", at,
                                            [("p", "target", "unrelated")])
            with store._tx():
                fetch_id = store.db.execute(
                    "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                    ("fixture", "fixture:other-team", at.isoformat(timespec="microseconds")),
                ).lastrowid
                store.db.execute("INSERT INTO participations VALUES (?, ?, ?, ?)",
                                 ("p", "target", "unrelated", fetch_id))

        before = self.db.read_bytes()
        result = self.response()
        self.assertEqual(result.status_code, 503, result.text)
        self.assertEqual(result.json(), {"detail": "Stored research unavailable"})
        self.assertEqual(self.db.read_bytes(), before)

    def test_selected_matchup_time_cannot_be_normalized_after_ranking(self):
        self.publish_through_admission()
        self.select_archive()
        valid = self.response()
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(valid.json()["status"], "qualified_at_cutoff")

        for stamp in ("2026-12-05T11:59:00.000000+00:01", "2026-12-05T11:59:00.0000009+00:00"):
            with self.subTest(stamp=stamp), contextlib.closing(Store(self.db)) as store:
                with store._tx():
                    fetch_id = store.db.execute(
                        "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                        ("fixture", "fixture:malformed-matchup-time", stamp),
                    ).lastrowid
                    store.db.execute("INSERT INTO participations VALUES (?, ?, ?, ?)",
                                     ("p", "target", "a", fetch_id))
                before = self.db.read_bytes()
                result = self.response()
                self.assertEqual(result.status_code, 503, result.text)
                self.assertEqual(result.json(), {"detail": "Stored research unavailable"})
                self.assertEqual(self.db.read_bytes(), before)

    def test_selected_availability_time_cannot_be_rounded_after_ranking(self):
        self.assert_bad_saved_availability_refused("2026-12-05T11:59:00.0000009+00:00", None)

    def test_malformed_exact_availability_reason_cannot_qualify_or_fall_back(self):
        retrieved = (self.cutoff - timedelta(minutes=1)).isoformat(timespec="microseconds")
        self.assert_bad_saved_availability_refused(retrieved, "synthetic\nsecond line")

    def test_late_exact_availability_cannot_qualify_or_fall_back(self):
        # The serialized clock sorts before the cutoff, but the instant is later.
        self.assert_bad_saved_availability_refused("2026-12-05T11:59:00.000000-01:00", None)

    def assert_bad_saved_availability_refused(self, retrieved, reason):
        self.publish_through_admission()
        self.select_archive()
        valid = self.response()
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(valid.json()["status"], "qualified_at_cutoff")
        with contextlib.closing(Store(self.db)) as store:
            with store._tx():
                fetch_id = store.db.execute(
                    "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                    ("fixture", "fixture:malformed-availability", retrieved),
                ).lastrowid
                store.db.execute("INSERT INTO availability_reports VALUES (?, ?, ?, ?, ?)",
                                 ("p", "target", "available", reason, fetch_id))
        before = self.db.read_bytes()
        result = self.response()
        self.assertEqual(result.status_code, 503, result.text)
        self.assertEqual(result.json(), {"detail": "Stored research unavailable"})
        self.assertEqual(self.db.read_bytes(), before)

    def test_future_instant_in_selected_statistic_is_refused(self):
        # A non-UTC legacy timestamp sorts before cutoff but represents a later instant.
        self.assert_invalid_saved_statistic_refused("2026-12-05T11:59:00.000000-01:00", "10")

    def test_nonfinite_selected_statistic_is_refused(self):
        retrieved = (self.cutoff - timedelta(minutes=1)).isoformat(timespec="microseconds")
        self.assert_invalid_saved_statistic_refused(retrieved, "Infinity")

    def assert_invalid_saved_statistic_refused(self, retrieved, value):
        self.publish_through_admission()
        self.select_archive()
        valid = self.response()
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(valid.json()["status"], "qualified_at_cutoff")
        with contextlib.closing(Store(self.db)) as store:
            with store._tx():
                fetch_id = store.db.execute(
                    "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                    ("fixture", "fixture:invalid-statistic", retrieved),
                ).lastrowid
                store.db.execute("INSERT INTO observations VALUES (?, ?, ?, ?, ?)",
                                 ("p", "g01", "metric", value, fetch_id))
        before = self.db.read_bytes()
        result = self.response()
        self.assertEqual(result.status_code, 503, result.text)
        self.assertEqual(result.json(), {"detail": "Stored research unavailable"})
        self.assertEqual(self.db.read_bytes(), before)

    def drop_recent_snapshot_columns(self):
        # Model an operator-owned replay created before the two migrations.
        db = sqlite3.connect(self.db)
        try:
            db.execute("ALTER TABLE line_snapshots DROP COLUMN observed_at")
            db.execute("ALTER TABLE news_checks DROP COLUMN empty_review_note")
            db.execute("ALTER TABLE news_checks DROP COLUMN reviewed_at")
        finally:
            db.close()

    def test_legacy_snapshot_remains_readable_but_empty_news_does_not_qualify(self):
        self.drop_recent_snapshot_columns()
        before = self.db.read_bytes()
        response = self.response()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["line"], "5.0")  # ordinary legacy lines keep retrieval time
        self.assertEqual(data["status"], "not_qualified_at_cutoff")
        self.assertIn("news check missing or stale", data["reasons"])
        self.assertNotIn("news", data["provenance"]["context_checked_at"])
        self.assertNotIn("news_check_fetch_id", data["provenance"])
        self.assertNotIn("news_check_known_at", data["provenance"])
        self.assertEqual(self.db.read_bytes(), before)

    def test_legacy_snapshot_does_not_assume_odds_api_timestamp(self):
        store = Store(self.db)
        try:
            checked = self.cutoff - timedelta(minutes=1)
            store.record_lines("the_odds_api", "fixture:odds", checked,
                               [("p", "target", "metric", Decimal("4.0"))],
                               observed_at={("p", "target", "metric"): checked})
            news_id = store.record_news("fixture", "fixture:reviewed-item", checked, ["p"],
                              [("p", "Synthetic headline", "https://example.test/item", checked)])
        finally:
            store.close()
        self.drop_recent_snapshot_columns()
        response = self.response()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertIsNone(data["line"])
        self.assertNotIn("line_fetch_id", data["provenance"])
        self.assertNotIn("line_freshness_at", data["provenance"])
        self.assertEqual(data["status"], "withheld")
        self.assertIn("news", data["provenance"]["context_checked_at"])
        self.assertEqual(data["provenance"].get("news_check_fetch_id"), news_id)
        self.assertEqual(data["provenance"]["news_check_known_at"],
                         data["provenance"]["context_checked_at"]["news"])

    def test_corrected_value_and_stale_line_disqualify(self):
        store = Store(self.db)
        try:
            store.record_fetch("fixture", "fixture:correction", self.cutoff,
                               [("p", "g03", "metric", Decimal(0))])
            store.record_lines("fixture", "fixture:stale", self.cutoff - timedelta(hours=1),
                               [("p", "target", "other", Decimal(1))])
            for i in range(1, 18):
                at = self.cutoff - timedelta(days=i) + timedelta(hours=8)
                store.record_fetch("fixture", "fixture:other", at,
                                   [("p", f"g{i:02}", "other", Decimal(10))])
        finally:
            store.close()
        q = self.response().json()
        self.assertEqual(q["qualification"]["hits"], 12)
        self.assertEqual(q["status"], "not_qualified_at_cutoff")
        self.assertEqual(q["evidence_summary"],
                         "Did not meet the research rule at the stored cutoff: 12 hits in 15 eligible games. "
                         "This is not a live result or a forecast.")
        self.report["metric"] = "other"
        self.publish()
        stale = self.response().json()
        self.assertEqual(stale["status"], "not_qualified_at_cutoff")
        self.assertIn("stale or future line", stale["reasons"])
        self.assertEqual(stale["evidence_freshness"]["line"], "outside_window")
        self.assertIsNone(stale["line"])
        self.assertEqual(stale["qualification"], {"hits": None, "window": 15, "tier": None})
        self.assertIn("No verified hit count", stale["evidence_summary"])
        self.assertNotIn("15-game hits", " ".join(stale["reasons"]))

    def test_incomplete_coverage_does_not_backfill_or_emit_hit_count(self):
        store = Store(self.db)
        try:
            store.record_fetch("fixture", "fixture:missing", self.cutoff,
                               [("p", "g01", "metric", None)])
        finally:
            store.close()
        result = self.response().json()
        self.assertEqual(result["status"], "withheld")
        self.assertIsNone(result["qualification"])
        self.assertEqual(result["evidence_summary"],
                         "Qualification was withheld at the stored cutoff. "
                         "No verified hit count is available. This is not a live result or a forecast.")
        self.assertTrue(result["coverage"]["eligibility_complete"])
        self.assertFalse(result["coverage"]["complete"])
        self.assertIn("eligible games were established", result["guided_answers"]["coverage"])
        self.assertIn("metric values are missing", result["guided_answers"]["coverage"])
        self.assertEqual(result["coverage"]["missing_game_ids"], ["g01"])
        self.assertNotIn("g16", result["coverage"]["expected_game_ids"])

    def test_freshness_check_stays_visible_when_qualification_is_withheld(self):
        self.report["metric"] = "unrecorded_metric"
        self.publish()
        report = self.response().json()
        self.assertEqual(report["status"], "withheld")
        self.assertIsNone(report["qualification"])
        self.assertEqual(report["evidence_freshness"]["line"], "missing")
        self.assertEqual(report["evidence_freshness"]["injury"], "within_window")

    def test_untrusted_client_data_cannot_create_coverage(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.assertEqual(self.client.get(self.url + "?universe_complete=1",
                                         headers=self.headers).status_code, 400)
        self.assertEqual(self.client.post(self.url, json=self.report,
                                          headers=self.headers).status_code, 405)
        r = self.app(catalog=False).request("GET", self.url, json=self.report, headers=self.headers)
        self.assertEqual(r.status_code, 503)

    def test_missing_report_and_malformed_config(self):
        self.assertEqual(self.client.get("/v1/research/unregistered",
                                         headers=self.headers).status_code, 404)
        self.catalog.write_text('{"version":1,"version":1,"reports":{}}')
        r = self.response()
        self.assertEqual(r.status_code, 503)
        self.assertNotIn(self.catalog.name, r.text)
        self.report["cutoff"] = (self.now() + timedelta(minutes=1)).isoformat()
        self.publish()
        self.assertEqual(self.response().status_code, 503)

    def test_unverified_and_conflicting_manifest_fail_closed(self):
        self.report["universe_complete"] = False
        self.publish()
        result = self.response().json()
        self.assertEqual(result["status"], "withheld")
        self.assertFalse(result["coverage"]["eligibility_complete"])
        self.assertIn("eligible games could not be established", result["guided_answers"]["coverage"])
        self.assertNotIn("metric values are missing", result["guided_answers"]["coverage"])
        self.report["season"] = "2025"
        self.publish()
        self.assertEqual(self.response().status_code, 503)

    def select_archive(self, **changes):
        fields = ("cutoff", "sport", "scope", "season", "player_id", "metric", "direction")
        selector = {k: self.report[k] for k in fields} | changes
        self.catalog.write_text(json.dumps({"version": 2, "reports": {"target": selector}}))
        self.client = self.app(archive=True)

    def publish_through_admission(self, *, late=False):
        known = self.cutoff + timedelta(seconds=1) if late else self.cutoff - timedelta(minutes=1)
        reviewed = self.cutoff - timedelta(minutes=2)
        body = json.dumps({k: v for k, v in self.report.items() if k not in ("metric", "direction")} |
                          {"version": 1, "verified_at": reviewed.isoformat()}).encode()
        store = Store(self.db)
        try:
            store.save_session(Session("fixture", "owner", frozenset(), True))
            admission = ArtifactAdmission(store, clock=lambda: known)
            admission.approve(ArtifactGrant(
                "grant", "owner", "fixture", "synthetic", "rev", "evidence", PURPOSE,
                sha256(body).hexdigest(), 100_000, "synthetic", "review", "owner", reviewed,
                self.cutoff - timedelta(days=18), self.cutoff - timedelta(days=1),
                self.cutoff + timedelta(days=1), True,
            ))
            with ManifestArchive(self.archive) as archive:
                publisher = ManifestPublisher(admission, archive, tenant_id="owner",
                                               trusted_source_ids=frozenset({"synthetic"}))
                return publisher.publish("fixture", "grant", body)
        finally:
            store.close()

    def test_admitted_artifact_to_authenticated_archive_report(self):
        receipt = self.publish_through_admission()
        before = (self.db.read_bytes(), self.archive.read_bytes())
        self.select_archive()
        r = self.response()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        d = r.json()
        self.assertEqual(d["status"], "qualified_at_cutoff")
        self.assertEqual(d["qualification"]["hits"], 13)
        self.assertFalse(d["live_verified"])
        self.assertEqual(d["provenance"]["coverage_revision_id"], receipt.revision_id)
        self.assertEqual(d["provenance"]["coverage_known_at"], receipt.known_at.isoformat())
        provenance = d["provenance"]
        self.assertIs(type(provenance["coverage_revision_id"]), int)
        self.assertIs(type(provenance["news_check_fetch_id"]), int)
        verified = datetime.fromisoformat(provenance["coverage_verified_at"])
        published = datetime.fromisoformat(provenance["coverage_known_at"])
        reviewed = datetime.fromisoformat(provenance["context_checked_at"]["news"])
        self.assertLessEqual(verified, published)
        self.assertLessEqual(published, self.cutoff)
        self.assertLessEqual(reviewed, self.cutoff)
        self.assertNotIn("fixture:", r.text)
        self.assertNotIn("synthetic", r.text)
        self.assertEqual((self.db.read_bytes(), self.archive.read_bytes()), before)
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_mobile_report_uses_only_admitted_news_known_by_the_registered_cutoff(self):
        # Use a clean database with no pre-seeded reviewed news. The shared
        # fixture otherwise already qualifies, masking a fail-open admission.
        self.db = self.db.with_name("no-reviewed-news.sqlite")
        self.events.clear()
        self.seed(include_news=False)
        self.publish_through_admission()
        self.select_archive()
        original = self.response()
        self.assertEqual(original.status_code, 200, original.text)
        original_report = original.json()
        self.assertEqual(original_report["status"], "not_qualified_at_cutoff")
        self.assertIsNone(original_report["qualification"]["tier"])
        self.assertEqual(original_report["evidence_freshness"]["news"], "missing")

        note = "Private operator observation, never an API citation."
        reviewed = self.cutoff - timedelta(minutes=2)

        def publish_review(store, name, known, *, approve=True):
            body = json.dumps({
                "version": 1, "reviewed_at": reviewed.isoformat(),
                "players": {"p": f"{note} {name}"},
            }).encode()
            admission = ArtifactAdmission(store, clock=lambda: known)
            grant = ArtifactGrant(
                name, "owner", "fixture", NEWS_SOURCE_ID, "r1", name, NEWS_PURPOSE,
                sha256(body).hexdigest(), len(body), "synthetic", "private-review-ref",
                "fixture-reviewer", reviewed, reviewed, reviewed,
                self.cutoff + timedelta(days=1), True,
            )
            if approve:
                admission.approve(grant)
            return NewsReviewPublisher(admission, tenant_id="owner").publish("fixture", name, body)

        store = Store(self.db)
        try:
            # A completed search without an independent review is not evidence.
            store.record_news("gdelt-discovery", "fixture:discovery", self.cutoff, ["p"], [])
        finally:
            store.close()
        self.assertEqual(self.response().json(), original_report)

        store = Store(self.db)
        try:
            with self.assertRaises(NewsReviewDenied):
                publish_review(store, "timely-review", self.cutoff, approve=False)
        finally:
            store.close()
        self.assertEqual(self.response().json(), original_report)

        store = Store(self.db)
        try:
            timely = publish_review(store, "timely-review", self.cutoff)
        finally:
            store.close()

        before = (self.db.read_bytes(), self.archive.read_bytes())
        reply = self.response()
        self.assertEqual(reply.status_code, 200, reply.text)
        report = reply.json()
        evidence = report["provenance"]
        self.assertEqual(report["evidence_freshness"]["news"], "within_window")
        self.assertEqual(evidence["news_check_fetch_id"], timely.fetch_id)
        self.assertEqual(evidence["news_check_known_at"], self.cutoff.isoformat())
        self.assertEqual(evidence["context_checked_at"]["news"], reviewed.isoformat())
        self.assertEqual(report["status"], "qualified_at_cutoff")
        self.assertEqual(report["qualification"], {"hits": 13, "window": 15, "tier": "minimum"})
        self.assertNotEqual(report["report_revision"], original_report["report_revision"])
        self.assertFalse(report["live_verified"])
        for private in (note, "private-review-ref", "timely-review", "late-review"):
            self.assertNotIn(private, reply.text)
        self.assertEqual((self.db.read_bytes(), self.archive.read_bytes()), before)

        store = Store(self.db)
        try:
            late = publish_review(store, "late-review", self.cutoff + timedelta(microseconds=1))
        finally:
            store.close()
        self.assertGreater(late.fetch_id, timely.fetch_id)
        self.assertEqual(self.response().json(), report)

    def call_preflight(self, game="target"):
        output = io.StringIO()
        with redirect_stdout(output):
            code = preflight(["--db", str(self.db), "--catalog", str(self.catalog),
                              "--archive", str(self.archive), game], clock=self.now)
        return code, json.loads(output.getvalue())

    def test_preflight_syntax_errors_never_echo_private_arguments(self):
        def unavailable_clock():
            raise AssertionError("invalid arguments must not look up a snapshot")

        sentinel = "--synthetic-private-game"
        valid = ["--db", str(self.db), "--catalog", str(self.catalog),
                 "--archive", str(self.archive), "target"]
        cases = (
            [*valid, sentinel],
            ["--db", str(self.db), "--catalog", sentinel, "--archive", str(self.archive), "target"],
            ["--not-a-preflight-option", "synthetic-private-game", *valid],
        )
        for index, arguments in enumerate(cases):
            with self.subTest(case=index):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as exit_status:
                        preflight(arguments, clock=unavailable_clock)
                self.assertEqual(exit_status.exception.code, 2)
                self.assertEqual(out.getvalue(), "")
                self.assertIn("usage:", err.getvalue())
                for private in ("synthetic-private-game", "target", str(self.db), str(self.catalog)):
                    self.assertNotIn(private, err.getvalue())

    def test_preflight_checks_exact_admitted_snapshot_without_disclosing_or_writing(self):
        self.publish_through_admission()
        self.select_archive()
        files = self.db, self.catalog, self.archive
        before = [path.read_bytes() for path in files]
        code, result = self.call_preflight()
        self.assertEqual(code, 0)
        self.assertEqual(result, {
            "mode": "stored_research_preflight", "live_verified": False,
            "state": "evaluated", "coverage": "complete",
            "evidence_freshness": {key: "within_window" for key in
                                ("line", "injury", "availability", "matchup", "news")},
        })
        self.assertEqual([path.read_bytes() for path in files], before)


    def test_batch_preflight_reports_anonymous_slots_in_order_and_never_guesses(self):
        self.publish_through_admission()
        self.select_archive()
        files = (self.db, self.catalog, self.archive)
        before = [path.read_bytes() for path in files]
        out = io.StringIO()
        calls = []
        def clock():
            calls.append(1)
            return self.now()
        with redirect_stdout(out):
            code = preflight(["--db", str(self.db), "--catalog", str(self.catalog),
                              "--archive", str(self.archive), "--batch", "unregistered", "target"], clock=clock)
        self.assertEqual(code, 1)
        self.assertEqual(calls, [1])
        raw = out.getvalue()
        result = json.loads(raw)
        self.assertEqual(result["mode"], "stored_research_batch_preflight")
        self.assertFalse(result["live_verified"])
        self.assertEqual(result["state"], "unavailable")
        self.assertEqual([slot["state"] for slot in result["slots"]], ["unavailable", "evaluated"])
        self.assertEqual(result["slots"][1]["coverage"], "complete")
        for private in ("unregistered", "target", "fixture:", "hits", "qualified", str(self.db)):
            self.assertNotIn(private, raw)
        self.assertEqual([path.read_bytes() for path in files], before)

    def test_batch_preflight_refuses_duplicate_or_invalid_slot_requests_without_reading(self):
        def unavailable_clock():
            raise AssertionError("invalid batch must not look up any snapshot")
        for ids in (["target"], ["target", "target"], ["target", "../secret"], ["target"] * 13):
            with self.subTest(count=len(ids)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = preflight(["--db", str(self.db), "--catalog", str(self.catalog),
                                      "--archive", str(self.archive), "--batch", *ids], clock=unavailable_clock)
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(out.getvalue()), {"mode": "stored_research_batch_preflight",
                    "live_verified": False, "state": "unavailable", "slots": []})

    def test_preflight_distinguishes_withheld_from_unavailable_and_never_falls_back(self):
        self.publish_through_admission()
        self.select_archive(metric="not-stored")
        code, result = self.call_preflight()
        self.assertEqual(code, 3)
        self.assertEqual(result["state"], "withheld")
        self.assertEqual(result["coverage"], "metrics_missing")
        self.assertEqual(result["evidence_freshness"]["line"], "missing")
        self.assertNotIn("not-stored", json.dumps(result))
        self.assertEqual(self.call_preflight("unregistered")[0], 1)
        self.publish()  # version 1 has complete inline data, but cannot stand in for the archive.
        self.assertEqual(self.call_preflight(), (1, {
            "mode": "stored_research_preflight", "live_verified": False, "state": "unavailable",
        }))

    def test_late_publication_and_cutoff_substitution_never_used(self):
        self.publish_through_admission(late=True)
        self.select_archive()
        self.assertEqual(self.response().status_code, 503)
        self.select_archive(cutoff=(self.cutoff + timedelta(seconds=15)).isoformat())
        self.assertEqual(self.response().status_code, 503)

    def test_archive_mode_refuses_inline_fallback_and_missing_config(self):
        self.client = self.app(archive=True)  # legacy v1 JSON must not override archive
        self.assertEqual(self.response().status_code, 503)
        self.select_archive()
        self.assertEqual(self.response().status_code, 503)
        self.assertFalse(self.archive.exists())
        self.client = self.app()  # v2 is invalid without archive mode configured
        self.assertEqual(self.response().status_code, 503)
        self.select_archive(events=self.events)  # extra, inline evidence is never accepted
        self.assertEqual(self.response().status_code, 503)

    def test_later_correction_and_corrupted_exact_revision_fail_closed(self):
        first = self.publish_through_admission()
        self.select_archive()
        with ManifestArchive(self.archive) as archive:
            m = archive.manifest_at("p", "2026", self.cutoff)
            archive.record_trusted(replace(m, universe_complete=False),
                                   known_at=self.cutoff + timedelta(seconds=1), source_ref="fixture:late")
        self.assertEqual(self.response().json()["provenance"]["coverage_revision_id"], first.revision_id)
        with ManifestArchive(self.archive) as archive:
            archive._db.execute("DROP TRIGGER coverage_manifest_no_update")
            archive._db.execute("UPDATE coverage_manifest_revisions SET body='{}' WHERE revision_id=?",
                                (first.revision_id,))
        r = self.response()
        self.assertEqual(r.status_code, 503)
        self.assertNotIn(self.archive.name, r.text)

    def test_owner_can_list_only_registered_historical_report_metadata(self):
        self.select_archive(player_id="private-selector-player")
        catalog = json.loads(self.catalog.read_text())
        selector = catalog["reports"]["target"]
        catalog["reports"]["older"] = selector | {
            "cutoff": (self.cutoff - timedelta(days=1)).isoformat(), "sport": "MLB"}
        catalog["reports"]["future"] = selector | {
            "cutoff": (self.cutoff + timedelta(days=1)).isoformat()}
        self.catalog.write_text(json.dumps(catalog))
        self.assertEqual(self.client.get("/v1/research").status_code, 401)
        response = self.client.get("/v1/research", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json(), {
            "mode": "registered_stored_snapshots", "live_verified": False,
            "reports": [
                {"game_id": "target", "sport": "NBA", "cutoff": self.cutoff.isoformat()},
                {"game_id": "older", "sport": "MLB",
                 "cutoff": (self.cutoff - timedelta(days=1)).isoformat()},
            ],
        })
        self.assertNotIn("private-selector-player", response.text)
        self.assertEqual(self.response().status_code, 503)  # listing is not detail verification
        self.assertFalse(self.archive.exists())
        self.assertEqual(self.client.get("/v1/research?player_id=p", headers=self.headers).status_code, 400)

    def test_index_refuses_inline_invalid_or_unconfigured_catalogs(self):
        self.assertEqual(self.client.get("/v1/research", headers=self.headers).status_code, 503)
        self.client = self.app(archive=True)
        self.assertEqual(self.client.get("/v1/research", headers=self.headers).status_code, 503)
        self.select_archive(events=self.events)
        self.assertEqual(self.client.get("/v1/research", headers=self.headers).status_code, 503)
        self.catalog.write_text(json.dumps({"version": 2, "reports": {}}))
        empty = self.client.get("/v1/research", headers=self.headers)
        self.assertEqual(empty.status_code, 200, empty.text)
        self.assertEqual(empty.json()["reports"], [])
