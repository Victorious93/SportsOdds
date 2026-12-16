import unittest
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from sportsodds.covered_research import covered_research
from sportsodds.eligibility import CoverageManifest,Event,Eligibility,Scope
from sportsodds.history import Sport
from sportsodds.precision import Direction,MAX_LINE_AGE,Tier
from sportsodds.store import Store

NOW=datetime(2026,12,5,tzinfo=timezone.utc)

class CoveredResearchTests(unittest.TestCase):
    def setup_case(self,sport=Sport.NBA,missing=None,low=(),scope=Scope.ALL,now=NOW):
        self.s=Store()
        self.addCleanup(self.s.close)
        s=self.s
        s.add_team("a",sport,"A")
        s.add_team("b",sport,"B")
        s.add_player("p",sport,"P")
        s.add_game("target",sport,"2026",now+timedelta(hours=1),"a","b")
        events=[]
        for i in range(1,18):
            at=now-timedelta(days=i)
            gid=f"g{i:02}"
            s.add_game(gid,sport,"2026",at,"a","b")
            events.append(Event(gid,sport,"2026",at,Eligibility.ELIGIBLE,
                "fixture verified appearance",f"event:{i}",at+timedelta(hours=3)))
            if i!=missing:
                s.record_fetch("fixture",f"stat:{i}",at+timedelta(hours=4),
                    [("p",gid,"metric",Decimal(0 if i in low else 10))])
        s.record_availability("fixture","availability",now-timedelta(minutes=10),
                              [("p","target","available",None)])
        s.record_participations("fixture","matchup",now-timedelta(minutes=10),
                                [("p","target","a")])
        s.record_news("fixture", "news", now-timedelta(minutes=10), ["p"], [],
                      reviewed_empty={"p": "Synthetic review."})
        s.record_lines("fixture","line",now-timedelta(minutes=5),
                       [("p","target","metric",Decimal(5))])
        return CoverageManifest("p",sport,"2026",scope,now,tuple(events),
                                "fixture:universe",now,True)

    def run_case(self,m,scope=Scope.ALL):
        return covered_research(self.s,"p","target","metric",Direction.OVER,NOW,m,scope=scope)

    def test_all_sports_preserve_rule(self):
        for sport in Sport:
            m=self.setup_case(sport,low=(14,15))  # oldest in window: no recent_misses (#73)
            r=self.run_case(m)
            self.assertTrue(r.qualification.qualified)
            self.assertEqual(r.qualification.tier,Tier.MINIMUM)
            self.assertEqual(r.windows[15].above,13)
            self.assertEqual(len(r.source_fetch_ids),16)

    def test_stale_market_line_preserves_provenance_but_is_never_scored(self):
        m=self.setup_case()
        key=("p","target","metric")
        boundary=NOW-MAX_LINE_AGE
        self.s.record_lines("fixture","market-at-boundary",NOW,
                            [(*key,Decimal(5))],observed_at={key:boundary})
        self.assertTrue(self.run_case(m).qualification.qualified)
        stale=boundary-timedelta(microseconds=1)
        fetch=self.s.record_lines("fixture","stale-market",NOW,
                                  [(*key,Decimal(1))],observed_at={key:stale})
        r=self.run_case(m)
        self.assertTrue(r.coverage.complete)
        self.assertEqual((r.line,r.windows),(None,None))
        self.assertFalse(r.qualification.qualified)
        self.assertIsNone(r.qualification.tier)
        self.assertEqual(r.qualification.hits,{})
        self.assertIn("stale or future line",r.reasons)
        self.assertEqual(r.line_evidence,(stale,fetch))
        self.assertIn(fetch,r.source_fetch_ids)

    def test_missing_latest_blocks_without_backfill(self):
        m=self.setup_case(missing=1)
        r=self.run_case(m)
        self.assertFalse(r.coverage.complete)
        self.assertEqual(r.coverage.missing_game_ids,("g01",))
        self.assertIsNone(r.qualification)
        self.assertIsNone(r.windows)
        self.assertNotIn("g16",r.coverage.expected_game_ids)

    def test_unverified_universe_blocks(self):
        m=self.setup_case()
        r=self.run_case(replace(m,universe_complete=False))
        self.assertIsNone(r.qualification)

    def test_12_hits_not_qualified(self):
        m=self.setup_case(low=(1,2,3))
        self.assertFalse(self.run_case(m).qualification.qualified)

    def test_bound_identity_and_cutoff(self):
        m=self.setup_case()
        for bad in (replace(m,player_id="other"),replace(m,season="2025"),
                    replace(m,cutoff=NOW+timedelta(seconds=1)),
                    replace(m,scope=Scope.STARTS)):
            with self.assertRaises(ValueError):
                self.run_case(bad)

    def test_repeated_wall_time_cannot_match_a_different_manifest_cutoff(self):
        zone = ZoneInfo("America/New_York")
        earlier = datetime(2026, 11, 1, 1, 20, tzinfo=zone, fold=0)
        later = earlier.replace(fold=1)
        m = self.setup_case(now=earlier.astimezone(timezone.utc))
        with self.assertRaisesRegex(ValueError, "manifest does not match"):
            covered_research(self.s, "p", "target", "metric", Direction.OVER, earlier,
                             replace(m, cutoff=later))

    def test_same_cutoff_in_utc_and_repeated_local_hour_is_accepted(self):
        at = datetime(2026, 11, 1, 1, 20, tzinfo=ZoneInfo("America/New_York"), fold=1)
        m = self.setup_case(now=at.astimezone(timezone.utc))
        result = covered_research(self.s, "p", "target", "metric", Direction.OVER, at, m)
        self.assertTrue(result.coverage.complete)
        self.assertTrue(result.qualification.qualified)

    def test_manifest_event_matches_stored_game_by_utc_instant(self):
        at = datetime(2026, 11, 1, 1, 20, tzinfo=ZoneInfo("America/New_York"), fold=1)
        cutoff = at.astimezone(timezone.utc) + timedelta(days=1)
        m = self.setup_case(now=cutoff)
        for actual, matches in ((at, True), (at.replace(fold=0), False)):
            with self.subTest(fold=actual.fold):
                candidate = replace(m, events=(replace(m.events[0], scheduled_at=actual), *m.events[1:]))
                if matches:
                    result = covered_research(self.s, "p", "target", "metric", Direction.OVER, cutoff, candidate)
                    self.assertTrue(result.coverage.complete)
                else:
                    with self.assertRaisesRegex(ValueError, "manifest event does not match"):
                        covered_research(self.s, "p", "target", "metric", Direction.OVER, cutoff, candidate)

    def test_unlisted_stored_observation_is_conflict(self):
        m=self.setup_case()
        with self.assertRaises(ValueError):
            self.run_case(replace(m,events=m.events[:-1]))

    def test_future_correction_not_visible(self):
        m=self.setup_case(low=(1,2))
        self.s.record_fetch("fixture","future",NOW+timedelta(minutes=1),
                            [("p","g03","metric",Decimal(0))])
        self.assertEqual(self.run_case(m).windows[15].above,13)

    def test_context_still_blocks(self):
        m=self.setup_case()
        self.s.record_availability("fixture","out",NOW,[("p","target","out",None)])
        r=self.run_case(m)
        self.assertFalse(r.qualification.qualified)
        self.assertIn("player reported out",r.reasons)

    def test_mlb_role_scope_unknown_blocks(self):
        m=self.setup_case(Sport.MLB,scope=Scope.STARTS)
        events=(replace(m.events[0],status=Eligibility.UNKNOWN,
                        reason="unknown role"),)+m.events[1:]
        self.assertIsNone(self.run_case(replace(m,events=events),Scope.STARTS).qualification)

    def test_mlb_uses_only_the_selected_pitching_role_for_the_fifteen_game_window(self):
        for scope, excluded_role in ((Scope.STARTS, "relief"), (Scope.RELIEF, "starter")):
            with self.subTest(scope=scope):
                manifest = self.setup_case(Sport.MLB, low=(16, 17), scope=scope)
                # These two appearances have usable metric values, but not in this role.
                events = tuple(
                    replace(event, status=Eligibility.EXCLUDED,
                            reason=f"confirmed {excluded_role} appearance in independent fixture")
                    if event.game_id in {"g01", "g02"} else event
                    for event in manifest.events
                )
                report = self.run_case(replace(manifest, events=events), scope)
                self.assertEqual(report.coverage.expected_game_ids,
                                 tuple(f"g{i:02}" for i in range(3, 18)))
                self.assertTrue(report.qualification.qualified)
                self.assertEqual(report.windows[15].above, 13)

    def test_mlb_missing_recent_role_metric_is_not_filled_by_other_role(self):
        manifest = self.setup_case(Sport.MLB, missing=3, scope=Scope.RELIEF)
        events = tuple(
            replace(event, status=Eligibility.EXCLUDED, reason="confirmed starter in independent fixture")
            if event.game_id in {"g01", "g02"} else event
            for event in manifest.events
        )
        report = self.run_case(replace(manifest, events=events), Scope.RELIEF)
        self.assertEqual(report.coverage.missing_game_ids, ("g03",))
        self.assertFalse(report.coverage.complete)
        self.assertNotIn("g01", report.coverage.expected_game_ids)
        self.assertNotIn("g02", report.coverage.expected_game_ids)
        self.assertIsNone(report.qualification)
        self.assertIsNone(report.windows)
