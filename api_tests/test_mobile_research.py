from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from fastapi.testclient import TestClient

from sportsodds.history import Sport
from sportsodds.mobile_api import create_app
from sportsodds.store import Store


class MobileResearchTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "fixture.sqlite"
        self.catalog = Path(tmp.name) / "trusted-example.json"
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

    def app(self, *, catalog=True):
        return TestClient(create_app(self.db, "a" * 43, clock=self.now,
                                      research_catalog=self.catalog if catalog else None))

    def publish(self):
        self.catalog.write_text(json.dumps({"version": 1, "reports": {"target": self.report}}))

    def seed(self):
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
            store.record_news("fixture", "fixture:news", at, ["p"], [])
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
        self.assertEqual(d["line"], "5.0")
        self.assertEqual(len(d["provenance"]["line_and_stat_fetch_ids"]), 16)
        self.assertEqual(len(d["provenance"]["context_checked_at"]), 4)
        self.assertNotIn("fixture:", r.text)
        self.assertEqual(self.db.read_bytes(), before)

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
        self.report["metric"] = "other"
        self.publish()
        stale = self.response().json()
        self.assertEqual(stale["status"], "not_qualified_at_cutoff")
        self.assertIn("stale or future line", stale["reasons"])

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
        self.assertEqual(result["coverage"]["missing_game_ids"], ["g01"])
        self.assertNotIn("g16", result["coverage"]["expected_game_ids"])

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
        self.assertEqual(self.response().json()["status"], "withheld")
        self.report["season"] = "2025"
        self.publish()
        self.assertEqual(self.response().status_code, 503)
