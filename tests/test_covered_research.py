import unittest
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from sportsodds.covered_research import covered_research
from sportsodds.eligibility import CoverageManifest,Event,Eligibility,Scope
from sportsodds.history import Sport
from sportsodds.precision import Direction,Tier
from sportsodds.store import Store

NOW=datetime(2026,12,5,tzinfo=timezone.utc)

class CoveredResearchTests(unittest.TestCase):
    def setup_case(self,sport=Sport.NBA,missing=None,low=(),scope=Scope.ALL):
        self.s=Store()
        self.addCleanup(self.s.close)
        s=self.s
        s.add_team("a",sport,"A")
        s.add_team("b",sport,"B")
        s.add_player("p",sport,"P")
        s.add_game("target",sport,"2026",NOW+timedelta(hours=1),"a","b")
        events=[]
        for i in range(1,18):
            at=NOW-timedelta(days=i)
            gid=f"g{i:02}"
            s.add_game(gid,sport,"2026",at,"a","b")
            events.append(Event(gid,sport,"2026",at,Eligibility.ELIGIBLE,
                "fixture verified appearance",f"event:{i}",at+timedelta(hours=3)))
            if i!=missing:
                s.record_fetch("fixture",f"stat:{i}",at+timedelta(hours=4),
                    [("p",gid,"metric",Decimal(0 if i in low else 10))])
        s.record_availability("fixture","availability",NOW-timedelta(minutes=10),
                              [("p","target","available",None)])
        s.record_participations("fixture","matchup",NOW-timedelta(minutes=10),
                                [("p","target","a")])
        s.record_news("fixture", "news", NOW-timedelta(minutes=10), ["p"], [],
                      reviewed_empty={"p": "Synthetic review."})
        s.record_lines("fixture","line",NOW-timedelta(minutes=5),
                       [("p","target","metric",Decimal(5))])
        return CoverageManifest("p",sport,"2026",scope,NOW,tuple(events),
                                "fixture:universe",NOW,True)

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
