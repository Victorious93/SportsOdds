import unittest
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from sportsodds.eligibility import (Eligibility,Scope,Event,CoverageManifest,MetricEvidence,assemble_window)
from sportsodds.history import Observation,Sport
NOW=datetime(2026,12,5,tzinfo=timezone.utc)

class EligibilityTests(unittest.TestCase):
    def fixture(self,sport=Sport.NBA,scope=Scope.ALL):
        events=tuple(Event(f"g{i:02}",sport,"2026",NOW-timedelta(days=i),
            Eligibility.ELIGIBLE,"verified participation",f"event:{i}",
            NOW-timedelta(days=i)+timedelta(hours=3)) for i in range(1,18))
        m=CoverageManifest("player",sport,"2026",scope,NOW,events,"universe:1",NOW,True)
        values=tuple(MetricEvidence("player",sport,"2026","metric",
            Observation(e.game_id,e.scheduled_at,Decimal(0 if i==0 else 10)),f"stat:{i}",e.known_at)
            for i,e in enumerate(events))
        return m,values

    def test_exact_window_all_sports(self):
        for sport in Sport:
            m,v=self.fixture(sport)
            w=assemble_window(m,"metric",tuple(reversed(v)))
            self.assertTrue(w.complete)
            self.assertEqual(w.expected_game_ids,tuple(f"g{i:02}" for i in range(1,16)))
            self.assertEqual(w.observations[0].value,Decimal(0))
            self.assertEqual(w.summaries(sport,Decimal(5),NOW)[15].observed,15)

    def test_event_observed_after_verification_is_refused_during_repeated_hour(self):
        ny = ZoneInfo("America/New_York")
        m, _ = self.fixture()
        verified = datetime(2026, 11, 1, 1, 45, tzinfo=ny, fold=0)
        late = datetime(2026, 11, 1, 1, 15, tzinfo=ny, fold=1)
        event = replace(m.events[0], scheduled_at=datetime(2026, 10, 31, tzinfo=ny), known_at=late)
        with self.assertRaises(ValueError):
            assemble_window(replace(m, verified_at=verified, events=(event,)), "metric", ())

    def test_newest_window_uses_actual_order_in_repeated_hour(self):
        ny = ZoneInfo("America/New_York")
        m, _ = self.fixture()
        first = datetime(2026, 11, 1, 1, 50, tzinfo=ny, fold=0)
        second = datetime(2026, 11, 1, 1, 10, tzinfo=ny, fold=1)
        older = replace(m.events[14], scheduled_at=first, known_at=NOW)
        newer = replace(m.events[15], scheduled_at=second, known_at=NOW)
        result = assemble_window(replace(m, events=m.events[:14] + (older, newer)), "metric", ())
        self.assertTrue(result.eligibility_complete)
        self.assertIn(newer.game_id, result.expected_game_ids)
        self.assertNotIn(older.game_id, result.expected_game_ids)

    def test_metric_timestamp_must_match_actual_event_instant(self):
        ny = ZoneInfo("America/New_York")
        m, v = self.fixture()
        first = datetime(2026, 11, 1, 1, 10, tzinfo=ny, fold=0)
        second = first.replace(fold=1)
        event = replace(m.events[0], scheduled_at=first)
        metric = replace(v[0], observation=replace(v[0].observation, played_at=second))
        with self.assertRaises(ValueError):
            assemble_window(replace(m, events=(event,)), "metric", (metric,))

    def test_missing_recent_does_not_backfill(self):
        m,v=self.fixture()
        w=assemble_window(m,"metric",v[1:])
        self.assertFalse(w.complete)
        self.assertEqual(w.missing_game_ids,("g01",))
        self.assertIsNone(w.observations[0].value)
        self.assertNotIn("g16",w.expected_game_ids)
        with self.assertRaises(ValueError):
            w.summaries(m.sport,Decimal(5),NOW)

    def test_explicit_exclusion_and_unknown(self):
        m,v=self.fixture(Sport.MLB,Scope.STARTS)
        events=list(m.events)
        events[0]=replace(events[0],status=Eligibility.EXCLUDED,reason="relief appearance")
        w=assemble_window(replace(m,events=tuple(events)),"metric",v)
        self.assertTrue(w.complete)
        self.assertEqual(w.expected_game_ids[-1],"g16")
        self.assertEqual(w.excluded_game_ids,("g01",))
        events[0]=replace(events[0],status=Eligibility.UNKNOWN,reason="unknown pitching role")
        w=assemble_window(replace(m,events=tuple(events)),"metric",v)
        self.assertFalse(w.complete)
        self.assertEqual(w.unknown_game_ids,("g01",))

    def test_old_unknown_does_not_affect_latest_window(self):
        m,v=self.fixture()
        events=m.events[:-1]+(replace(m.events[-1],status=Eligibility.UNKNOWN),)
        w=assemble_window(replace(m,events=events),"metric",v)
        self.assertTrue(w.complete)
        self.assertEqual(w.unknown_game_ids,("g17",))

    def test_unverified_or_short_universe(self):
        m,v=self.fixture()
        self.assertFalse(assemble_window(replace(m,universe_complete=False),"metric",v).complete)
        self.assertFalse(assemble_window(replace(m,events=m.events[:14]),"metric",v[:14]).complete)

    def test_reject_future_wrong_identity_and_duplicate_evidence(self):
        m,v=self.fixture()
        for bad in (replace(v[0],known_at=NOW+timedelta(seconds=1)),
                    replace(v[0],player_id="other"),replace(v[0],season="2025"),
                    replace(v[0],observation=replace(v[0].observation,value=Decimal("NaN")))):
            with self.assertRaises(ValueError):
                assemble_window(m,"metric",(bad,)+v[1:])
        with self.assertRaises(ValueError):
            assemble_window(m,"metric",v+(v[0],))
        with self.assertRaises(ValueError):
            assemble_window(replace(m,events=m.events+(m.events[0],)),"metric",v)
        with self.assertRaises(ValueError):
            assemble_window(replace(m,scope=Scope.RELIEF),"metric",v)

    def test_doubleheader_distinct_ids_and_null_value(self):
        m,v=self.fixture(Sport.MLB)
        event=replace(m.events[1],scheduled_at=m.events[0].scheduled_at,
                      known_at=m.events[0].known_at)
        ev=replace(v[1],known_at=event.known_at,
                   observation=replace(v[1].observation,played_at=event.scheduled_at,value=None))
        w=assemble_window(replace(m,events=(m.events[0],event)+m.events[2:]),"metric",(v[0],ev)+v[2:])
        self.assertFalse(w.complete)
        self.assertIn("g01",w.expected_game_ids)
        self.assertIn("g02",w.expected_game_ids)
        self.assertEqual(w.missing_game_ids,("g02",))

    def test_same_start_played_games_cannot_be_split_by_game_id(self):
        m,v=self.fixture(Sport.MLB,Scope.STARTS)
        boundary=m.events[14]
        tied=replace(m.events[15],scheduled_at=boundary.scheduled_at,known_at=boundary.known_at)
        stat=replace(v[15],known_at=tied.known_at,
                     observation=replace(v[15].observation,played_at=tied.scheduled_at))
        for events in (m.events[:15]+(tied,)+m.events[16:],
                       tuple(reversed(m.events[:15]+(tied,)+m.events[16:]))):
            with self.subTest():
                w=assemble_window(replace(m,events=events),"metric",v[:15]+(stat,)+v[16:])
                self.assertFalse(w.eligibility_complete)
                self.assertFalse(w.complete)
                self.assertEqual(w.expected_game_ids,tuple(e.game_id for e in m.events[:14]))
                self.assertIn("ambiguous event order at 15-game boundary",w.reasons)
                with self.assertRaises(ValueError):
                    w.summaries(m.sport,Decimal(5),NOW)

    def test_same_start_unknown_role_at_boundary_blocks_window(self):
        m,v=self.fixture(Sport.MLB,Scope.RELIEF)
        # g00 sorts behind g15 under the old opaque-ID tie breaker.
        boundary=m.events[14]
        tied=replace(m.events[15],game_id="g00",status=Eligibility.UNKNOWN,
                     scheduled_at=boundary.scheduled_at,known_at=boundary.known_at)
        w=assemble_window(replace(m,events=m.events[:15]+(tied,)+m.events[16:]),
                          "metric",v[:15]+v[16:])
        self.assertFalse(w.eligibility_complete)
        self.assertFalse(w.complete)
        self.assertIn("unknown eligibility or role in potential window",w.reasons)

    def test_equal_times_wholly_inside_or_outside_window_are_allowed(self):
        m,v=self.fixture(Sport.MLB)
        for left,right in ((0,1),(15,16)):
            with self.subTest(left=left,right=right):
                tied=replace(m.events[right],scheduled_at=m.events[left].scheduled_at,
                             known_at=m.events[left].known_at)
                stat=replace(v[right],known_at=tied.known_at,
                             observation=replace(v[right].observation,played_at=tied.scheduled_at))
                events=m.events[:right]+(tied,)+m.events[right+1:]
                w=assemble_window(replace(m,events=events),"metric",v[:right]+(stat,)+v[right+1:])
                self.assertTrue(w.complete)
                self.assertEqual(set(w.expected_game_ids),{e.game_id for e in m.events[:15]})

    def test_reject_event_attestation_from_future_or_before_game(self):
        m,v=self.fixture()
        for at in (NOW+timedelta(seconds=1),m.events[0].scheduled_at):
            event=replace(m.events[0],known_at=at)
            with self.assertRaises(ValueError):
                assemble_window(replace(m,events=(event,)+m.events[1:]),"metric",v)
