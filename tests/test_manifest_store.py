from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from sportsodds.backtest import run_universe
from sportsodds.eligibility import CoverageManifest, Eligibility, Event, Scope
from sportsodds.history import Sport
from sportsodds.manifest_store import ManifestArchive, ManifestIntegrityError, _body, _digest
from sportsodds.store import Store

CUTOFF = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
EARLY = CUTOFF - timedelta(minutes=5)
LATE = CUTOFF + timedelta(minutes=5)


def synthetic_manifest(sport=Sport.MLB, scope=Scope.ALL, cutoff=CUTOFF, n=15):
    events = tuple(
        Event(f"h{i}", sport, "2026", at := cutoff - timedelta(days=i + 1),
              Eligibility.ELIGIBLE, "synthetic fixture appearance",
              f"fixture:appearance:{i}", at + timedelta(hours=3))
        for i in range(n)
    )
    return CoverageManifest("p", sport, "2026", scope, cutoff, events,
                            "fixture:universe", cutoff - timedelta(minutes=10), True)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "manifests #1.sqlite"
        self.a = ManifestArchive(self.path)
        self.addCleanup(self.a.close)

    def test_old_revisions_survive_restart_and_late_correction_cannot_replay(self):
        old = synthetic_manifest()
        self.a.record_trusted(old, known_at=EARLY, source_ref="fixture:v1")
        corrected = replace(old, universe_complete=False)
        self.a.record_trusted(corrected, known_at=LATE, source_ref="fixture:v2")
        with ManifestArchive(self.path, read_only=True) as reader:
            self.assertIsNone(reader.read_revision("p", "2026", CUTOFF,
                                                    known_by=EARLY - timedelta(seconds=1)))
            v1 = reader.read_revision("p", "2026", CUTOFF, known_by=CUTOFF)
            v2 = reader.read_revision("p", "2026", CUTOFF, known_by=LATE)
            self.assertEqual((v1.manifest, v1.source_ref, v1.known_at), (old, "fixture:v1", EARLY))
            self.assertEqual((v2.manifest, v2.source_ref, v2.known_at), (corrected, "fixture:v2", LATE))
            self.assertNotEqual(v1.sha256, v2.sha256)
            self.assertEqual(reader.manifest_at("p", "2026", CUTOFF), old)
            self.assertIsNone(reader.manifest_at("p", "2026", LATE))
            with self.assertRaisesRegex(ValueError, "read-only"):
                reader.record_trusted(old, known_at=EARLY, source_ref="fixture:v1")

    def test_revision_is_idempotent_and_never_overwrites(self):
        m = synthetic_manifest()
        first = self.a.record_trusted(m, known_at=EARLY, source_ref="fixture:v1")
        zone = timezone(timedelta(hours=-5))
        self.assertEqual(first, self.a.record_trusted(m, known_at=EARLY.astimezone(zone),
                                                      source_ref="fixture:v1"))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.a.record_trusted(m, known_at=EARLY, source_ref="fixture:conflict")
        with self.assertRaisesRegex(ValueError, "later"):
            self.a.record_trusted(m, known_at=EARLY - timedelta(seconds=1), source_ref="fixture:late-import")
        for sql in ("UPDATE coverage_manifest_revisions SET body = ''",
                    "DELETE FROM coverage_manifest_revisions",
                    "INSERT OR REPLACE INTO coverage_manifest_revisions "
                    "SELECT * FROM coverage_manifest_revisions"):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                self.a._db.execute(sql)
        r = self.a.read_revision("p", "2026", CUTOFF, known_by=CUTOFF)
        self.assertEqual(r.revision_id, first)

    def test_scope_player_season_and_cutoff_are_isolated(self):
        m = synthetic_manifest(scope=Scope.STARTS)
        self.a.record_trusted(m, known_at=EARLY, source_ref="fixture:role")
        self.assertEqual(self.a.manifest_at("p", "2026", CUTOFF, scope=Scope.STARTS), m)
        self.assertIsNone(self.a.manifest_at("p", "2026", CUTOFF))
        self.assertIsNone(self.a.manifest_at("other", "2026", CUTOFF, scope=Scope.STARTS))
        self.assertIsNone(self.a.manifest_at("p", "2025", CUTOFF, scope=Scope.STARTS))
        self.assertIsNone(self.a.manifest_at("p", "2026", CUTOFF + timedelta(seconds=1),
                                             scope=Scope.STARTS))
        with self.assertRaisesRegex(ValueError, "cannot change sport"):
            self.a.record_trusted(synthetic_manifest(Sport.NFL), known_at=EARLY,
                                  source_ref="fixture:wrong-canonical-id")

    def test_invalid_attestations_are_refused(self):
        m = synthetic_manifest()
        future = m.cutoff + timedelta(seconds=1)
        for invalid in (
            replace(m, verified_at=future), replace(m, verified_at=LATE),
            replace(m, verified_at=m.verified_at.replace(tzinfo=None)),
            replace(m, events=m.events + (m.events[0],)),
            replace(m, events=(replace(m.events[0], known_at=future),) + m.events[1:]),
            replace(m, events=(replace(m.events[0], sport=Sport.NFL),) + m.events[1:]),
            replace(m, universe_complete="true"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.a.record_trusted(invalid, known_at=EARLY, source_ref="fixture:rejected")
        for known, ref in ((EARLY, ""), (EARLY.replace(tzinfo=None), "fixture:naive"),
                           (m.verified_at - timedelta(seconds=1), "fixture:unknown")):
            with self.assertRaises(ValueError):
                self.a.record_trusted(m, known_at=known, source_ref=ref)
        self.assertIsNone(self.a.manifest_at("p", "2026", CUTOFF))

    def test_corrupt_revision_is_not_replaced_with_an_older_one(self):
        m = synthetic_manifest()
        self.a.record_trusted(m, known_at=EARLY, source_ref="fixture:v1")
        current = self.a.record_trusted(m, known_at=CUTOFF, source_ref="fixture:v2")
        # Simulate out-of-band damage; the archive writer itself never permits this.
        self.a._db.execute("DROP TRIGGER coverage_manifest_no_update")
        self.a._db.execute("UPDATE coverage_manifest_revisions SET body='{}' WHERE revision_id=?",
                           (current,))
        with self.assertRaises(ManifestIntegrityError):
            self.a.manifest_at("p", "2026", CUTOFF)

    def test_selected_revision_requires_canonical_utc_knowledge_time(self):
        m = synthetic_manifest()
        old = self.a.record_trusted(m, known_at=EARLY, source_ref="fixture:v1")
        self.assertEqual(self.a.read_revision("p", "2026", CUTOFF, known_by=CUTOFF).revision_id, old)
        body = _body(m)
        ref = "fixture:noncanonical"
        # This saved timestamp sorts before noon, but represents 12:59 UTC.
        stamp = "2026-12-03T11:59:00.000000-01:00"
        digest = _digest(body, stamp, ref)
        self.a._db.execute(
            """INSERT INTO coverage_manifest_revisions
               (player_id,sport,season,scope,cutoff,known_at,source_ref,body,sha256)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            ("p", m.sport.value, m.season, m.scope.value, CUTOFF.isoformat(timespec="microseconds"),
             stamp, ref, body, digest),
        )
        with ManifestArchive(self.path, read_only=True) as reader:
            with self.assertRaisesRegex(ManifestIntegrityError, "^stored coverage manifest is invalid$"):
                reader.read_revision("p", "2026", CUTOFF, known_by=CUTOFF)
            # The original still exists at the earlier audit time; never substitute it at noon.
            self.assertEqual(reader.read_revision("p", "2026", CUTOFF, known_by=EARLY).revision_id, old)

    def test_snapshot_callback_cannot_escape_its_lifetime(self):
        self.a.record_trusted(synthetic_manifest(), known_at=EARLY, source_ref="fixture:one")
        with self.a.replay_snapshot() as lookup:
            self.assertIsNotNone(lookup("p", "2026", CUTOFF))
        with self.assertRaisesRegex(RuntimeError, "closed"):
            lookup("p", "2026", CUTOFF)
        with self.a.replay_snapshot() as new_lookup:
            self.assertIsNotNone(new_lookup("p", "2026", CUTOFF))
            with self.assertRaisesRegex(RuntimeError, "closed"):
                lookup("p", "2026", CUTOFF)

    def test_adapted_replay_uses_only_as_known_coverage(self):
        m = synthetic_manifest()
        self.a.record_trusted(m, known_at=EARLY, source_ref="fixture:trusted")
        self.a.record_trusted(replace(m, universe_complete=False), known_at=LATE,
                              source_ref="fixture:late")
        store = Store()
        try:
            for team in ("home", "away"):
                store.add_team(team, Sport.MLB, team)
            store.add_player("p", Sport.MLB, "P")
            for e in m.events:
                store.add_game(e.game_id, Sport.MLB, "2026", e.scheduled_at, "home", "away")
                store.record_fetch("fixture", "stats", e.known_at,
                                   [("p", e.game_id, "hits", Decimal(5))])
            at = CUTOFF + timedelta(hours=1)
            store.add_game("g", Sport.MLB, "2026", at, "home", "away")
            store.record_lines("fixture", "line", EARLY, [("p", "g", "hits", Decimal(2))])
            with self.a.replay_snapshot() as lookup:
                run_universe(store, "strict", Sport.MLB, "hits", at, at + timedelta(seconds=1),
                             timedelta(hours=1), at + timedelta(hours=8), manifest_at=lookup)
            records = store.evaluations("strict")
            self.assertEqual(len(records), 2)
            self.assertTrue(all(row["coverage"] == "verified" for row in records))
            self.assertEqual(next(r for r in records if r["direction"] == "over")["hits"], 15)
        finally:
            store.close()
