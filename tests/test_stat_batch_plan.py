from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from sportsodds.eligibility import CoverageManifest, Eligibility, Event, Scope
from sportsodds.history import Sport
from sportsodds.manifest_store import ManifestArchive
from sportsodds.stat_batch_plan import plan_bdl_batch

CUTOFF = datetime(2026, 1, 18, 18, tzinfo=timezone.utc)
H = timedelta(hours=1)


class StatBatchPlanTest(TestCase):
    def setUp(self):
        self.archive = ManifestArchive()
        self.addCleanup(self.archive.close)

    def manifest(self, sport=Sport.NBA, scope=Scope.ALL):
        prefix = f"bdl:{sport.value.lower()}:"
        events = []
        for i in range(1, 18):
            at = CUTOFF - timedelta(days=18 - i)
            # Two MLB appearances on the same date; separately identify their games.
            if sport is Sport.MLB and i in (15, 16):
                at = CUTOFF - timedelta(days=3) + (4 * H if i == 16 else 0 * H)
            events.append(Event(prefix + str(i), sport, "2025", at,
                                Eligibility.EXCLUDED if i == 17 else Eligibility.ELIGIBLE,
                                "Fixture nonappearance" if i == 17 else "Fixture played",
                                f"qualified-fixture:{i}", at + H))
        return CoverageManifest(prefix + "99", sport, "2025", scope, CUTOFF, tuple(events),
                                "fixture:independent", CUTOFF - 2 * H, True)

    def publish(self, m, known_at=CUTOFF - H):
        return self.archive.record_trusted(m, known_at=known_at, source_ref="synthetic approval")

    def plan(self, m, cutoff=CUTOFF):
        return plan_bdl_batch(self.archive, m.sport, 99, 2025, cutoff, scope=m.scope)

    def test_plans_exact_last_15_archive_events_without_any_stats(self):
        for sport, scope in ((Sport.NBA, Scope.ALL), (Sport.MLB, Scope.STARTS), (Sport.MLB, Scope.RELIEF)):
            with self.subTest(sport=sport, scope=scope):
                m = self.manifest(sport, scope)
                revision = self.publish(m)
                plan = self.plan(m)
                self.assertEqual(plan.coverage_revision_id, revision)
                self.assertEqual(plan.scope, scope)
                self.assertEqual(plan.player_id, 99)
                self.assertEqual(plan.game_ids, tuple(range(16, 1, -1)))

    def test_refuses_missing_late_and_earlier_revisions(self):
        m = self.manifest()
        self.publish(m, CUTOFF + H)
        with self.assertRaises(ValueError):
            self.plan(m)
        self.publish(replace(m, cutoff=CUTOFF - H), CUTOFF - H)
        with self.assertRaises(ValueError):
            self.plan(m)

    def test_refuses_unknown_recent_eligibility_and_foreign_provider_ids(self):
        for event, complete in (
            (replace(self.manifest().events[-1], status=Eligibility.UNKNOWN), True),
            (replace(self.manifest().events[-2], game_id="different:nba:16"), True),
            (self.manifest().events[-2], False),
        ):
            with self.subTest(event=event, complete=complete), ManifestArchive() as archive:
                m = self.manifest()
                events = (m.events[:-1] + (event,) if event.game_id.endswith(":17")
                          else m.events[:-2] + (event, m.events[-1]))
                archive.record_trusted(replace(m, events=events, universe_complete=complete),
                                       known_at=CUTOFF - H, source_ref="synthetic approval")
                with self.assertRaises(ValueError):
                    plan_bdl_batch(archive, Sport.NBA, 99, 2025, CUTOFF)

    def test_fewer_than_15_games_cannot_be_planned(self):
        m = self.manifest()
        self.publish(replace(m, events=m.events[:14]))
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.plan(m)

    def test_older_unknown_game_does_not_block_known_window(self):
        m = self.manifest()
        self.publish(replace(m, events=(replace(m.events[0], status=Eligibility.UNKNOWN),) + m.events[1:]))
        self.assertEqual(self.plan(m).game_ids, tuple(range(16, 1, -1)))
