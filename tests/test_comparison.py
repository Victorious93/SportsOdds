import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.comparison import compare, dependence_evidence, strict_compare
from sportsodds.covered_research import covered_research
from sportsodds.eligibility import CoverageManifest, Eligibility, Event, Scope
from sportsodds.history import Sport
from sportsodds.precision import Direction, Tier
from sportsodds.report import candidate_report
from sportsodds.store import Store

DAY = datetime(2026, 12, 2, 0, tzinfo=timezone.utc)
AS_OF = DAY - timedelta(hours=1)
H = timedelta(hours=1)
# player -> (team, target game); gA LAL-BOS and gB NYK-MIA on DAY, gC MIA-BOS on DAY+1
PLAYERS = {"P1": ("LAL", "gA"), "P2": ("NYK", "gB"), "P3": ("MIA", "gC"), "P4": ("BOS", "gA")}


class Fixture(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        for t in ("LAL", "BOS", "NYK", "MIA", "XXX"):
            s.add_team(t, Sport.NBA, t)
        s.add_game("gA", Sport.NBA, "2026-27", DAY, "LAL", "BOS")
        s.add_game("gB", Sport.NBA, "2026-27", DAY + timedelta(hours=2), "NYK", "MIA")
        s.add_game("gC", Sport.NBA, "2026-27", DAY + timedelta(days=1), "MIA", "BOS")
        for p, (team, game) in PLAYERS.items():
            s.add_player(p, Sport.NBA, p)
            for i in range(15):
                s.add_game(f"{p}h{i}", Sport.NBA, "2026-27", DAY - timedelta(days=i + 1), team, "XXX")
            s.record_fetch("prov", "box", AS_OF - 12 * H,  # after every history game
                           [(p, f"{p}h{i}", "pts", D(20)) for i in range(15)])
            s.record_participations("prov", "roster", AS_OF - H, [(p, game, team)])
            s.record_availability("prov", "inj", AS_OF - H, [(p, game, "available", None)])
            s.record_news("fixture", "news", AS_OF - H, [p], [],
                          reviewed_empty={p: "Synthetic review."})
            s.record_lines("prov", "lines", AS_OF - timedelta(minutes=5), [(p, game, "pts", D("10.5"))])

    def report(self, p, metric="pts", direction=Direction.OVER, as_of=AS_OF):
        return candidate_report(self.s, p, PLAYERS[p][1], metric, direction, as_of)


class ComparisonTests(Fixture):

    def test_links(self):
        ev = dependence_evidence(self.s, [("P1", "gA"), ("P2", "gB"), ("P3", "gC")], AS_OF)
        self.assertEqual([(e.a[0], e.b[0], e.links) for e in ev],
                         [("P1", "P2", ("same_date",)),
                          ("P1", "P3", ("same_opponent",)),
                          ("P2", "P3", ("faces_other_team",))])
        ev = dependence_evidence(self.s, [("P1", "gA"), ("P4", "gA")], AS_OF)
        self.assertEqual(ev[0].links, ("same_game", "same_date", "faces_other_team"))
        # before participation was recorded, team links are unknown, not guessed
        ev = dependence_evidence(self.s, [("P1", "gA"), ("P3", "gC")], AS_OF - 2 * H)
        self.assertEqual(ev[0].links, ("team_unknown",))

    def test_compare_forms_comparison_with_evidence(self):
        res = compare(self.s, [self.report("P1"), self.report("P3")], correlation_reviewed=True)
        self.assertEqual(res.reasons, ())
        self.assertEqual(res.comparison.tiers, (Tier.PREFERRED, Tier.PREFERRED))
        self.assertEqual(res.evidence[0].links, ("same_opponent",))
        res3 = compare(self.s, [self.report(p) for p in ("P1", "P2", "P3")], True, size=3)
        self.assertEqual(len(res3.comparison.candidate_ids), 3)

    def test_refusals_with_reasons(self):
        res = compare(self.s, [self.report("P1"), self.report("P3")], correlation_reviewed=False)
        self.assertEqual((res.comparison, res.reasons), (None, ("correlation review not attested",)))
        self.assertEqual(len(res.evidence), 1)  # evidence still returned for the reviewer
        res = compare(self.s, [self.report("P1"), self.report("P4")], True)
        self.assertEqual(res.reasons, ("items share a player or game",))
        res = compare(self.s, [self.report("P1"), self.report("P3", direction=Direction.UNDER)], True)
        self.assertEqual(res.reasons, ("P3/gC/pts: does not qualify",))
        res = compare(self.s, [self.report("P1"), self.report("P3", metric="reb")], True)
        self.assertEqual(res.reasons, ("P3/gC/reb: no line known",))

    def test_validation(self):
        with self.assertRaises(ValueError):
            compare(self.s, [self.report("P1"), self.report("P3", as_of=AS_OF - timedelta(minutes=1))], True)
        with self.assertRaises(ValueError):
            compare(self.s, [self.report("P1")], True)
        with self.assertRaises(ValueError):
            compare(self.s, [self.report("P1"), self.report("P3")], True, size=4)
        with self.assertRaises(ValueError):
            dependence_evidence(self.s, [("P1", "gA")], AS_OF)
        with self.assertRaises(ValueError):
            dependence_evidence(self.s, [("P1", "nope"), ("P3", "gC")], AS_OF)
        with self.assertRaises(ValueError):
            dependence_evidence(self.s, [("P1", "gA"), ("P3", "gC")], AS_OF.replace(tzinfo=None))


class StrictComparisonTests(Fixture):
    def manifest(self, p, complete=True, exclude=None):
        events = tuple(Event(f"{p}h{i}", Sport.NBA, "2026-27", DAY - timedelta(days=i + 1),
                             Eligibility.EXCLUDED if i == exclude else Eligibility.ELIGIBLE,
                             "verified appearance", f"ev:{p}{i}",
                             DAY - timedelta(days=i + 1) + 3 * H)
                       for i in range(15))
        return CoverageManifest(p, Sport.NBA, "2026-27", Scope.ALL, AS_OF, events,
                                "fixture:universe", AS_OF, complete)

    def covered(self, p, **kw):
        return covered_research(self.s, p, PLAYERS[p][1], "pts", Direction.OVER, AS_OF,
                                self.manifest(p, **kw))

    def test_strict_forms_comparison(self):
        res = strict_compare(self.s, [self.covered("P1"), self.covered("P3")], True)
        self.assertEqual(res.reasons, ())
        self.assertEqual(res.comparison.tiers, (Tier.PREFERRED, Tier.PREFERRED))
        self.assertEqual(res.evidence[0].links, ("same_opponent",))

    def test_strict_refuses_incomplete_coverage(self):
        res = strict_compare(self.s, [self.covered("P1"), self.covered("P3", complete=False)], True)
        self.assertIsNone(res.comparison)
        self.assertEqual(res.reasons,
                         ("P3/gC/pts: coverage incomplete (event universe not independently verified)",))
        res = strict_compare(self.s, [self.covered("P1", exclude=0), self.covered("P3")], False)
        self.assertEqual(res.reasons, ("P1/gA/pts: coverage incomplete (fewer than 15 eligible games)",
                                       "correlation review not attested"))

    def test_same_price_does_not_hide_a_new_stale_line_revision(self):
        pair = [self.covered("P1"), self.covered("P3")]
        self.assertTrue(all(item.qualification.qualified for item in pair))
        key = ("P3", "gC", "pts")
        fresh_download = AS_OF - timedelta(minutes=1)
        self.s.record_lines("prov", "later capture", fresh_download, [(*key, D("10.5"))],
                            observed_at={key: AS_OF - timedelta(minutes=31)})
        self.assertFalse(self.covered("P3").qualification.qualified)
        result = strict_compare(self.s, pair, correlation_reviewed=True)
        self.assertIsNone(result.comparison)
        self.assertEqual(result.reasons, ("P3/gC/pts: stored line changed; rerun strict report",))

    def test_post_cutoff_line_does_not_change_historical_comparison(self):
        pair = [self.covered("P1"), self.covered("P3")]
        self.s.record_lines("prov", "later capture", AS_OF + timedelta(minutes=1),
                            [("P3", "gC", "pts", D("11.5"))])
        self.s.record_fetch("prov", "later correction", AS_OF + timedelta(minutes=1),
                            [("P3", "P3h0", "pts", None)])
        self.s.record_availability("prov", "later injury", AS_OF + timedelta(minutes=1),
                                   [("P3", "gC", "out", None)])
        self.assertIsNotNone(strict_compare(self.s, pair, True).comparison)

    def test_strict_refuses_a_stats_correction_known_at_cutoff(self):
        pair = [self.covered("P1"), self.covered("P3")]
        self.s.record_fetch("prov", "correction", AS_OF, [("P3", "P3h0", "pts", None)])
        result = strict_compare(self.s, pair, True)
        self.assertIsNone(result.comparison)
        self.assertEqual(result.reasons, ("P3/gC/pts: stored statistics changed; rerun strict report",))

    def test_strict_refuses_changed_context_with_the_same_report_timestamp(self):
        pair = [self.covered("P1"), self.covered("P3")]
        self.s.record_availability("prov", "corrected injury", AS_OF - H,
                                   [("P3", "gC", "out", None)])
        result = strict_compare(self.s, pair, True)
        self.assertIsNone(result.comparison)
        self.assertEqual(result.reasons, ("P3/gC/pts: stored context changed; rerun strict report",))

    def test_strict_refuses_a_matchup_correction_at_the_same_timestamp(self):
        pair = [self.covered("P1"), self.covered("P3")]
        self.assertEqual(strict_compare(self.s, pair, True).evidence[0].links, ("same_opponent",))
        self.s.record_participations("prov", "corrected team", AS_OF - H, [("P3", "gC", "BOS")])
        corrected = self.covered("P3").context
        self.assertEqual(corrected.checks_verified_at, pair[1].context.checks_verified_at)
        self.assertNotEqual(corrected.matchup_check_fetch_id, pair[1].context.matchup_check_fetch_id)
        result = strict_compare(self.s, pair, True)
        self.assertIsNone(result.comparison)
        self.assertEqual(result.reasons, ("P3/gC/pts: stored matchup changed; rerun strict report",))

    def test_same_timestamp_context_revisions_require_a_new_report(self):
        for kind in ("availability", "matchup"):
            with self.subTest(kind=kind):
                pair = [self.covered("P1"), self.covered("P3")]
                self.assertIsNotNone(strict_compare(self.s, pair, True).comparison)
                if kind == "availability":
                    self.s.record_availability("prov", "synthetic revision", AS_OF - H,
                                               [("P3", "gC", "available", "replacement note")])
                else:
                    self.s.record_participations("prov", "synthetic revision", AS_OF - H,
                                                 [("P3", "gC", "MIA")])
                result = strict_compare(self.s, pair, True)
                self.assertIsNone(result.comparison)
                self.assertEqual(result.reasons, ("P3/gC/pts: stored context changed; rerun strict report",))

    def test_review_preview_is_bound_to_the_ordered_evidence_and_has_no_comparison(self):
        from sportsodds.comparison import prepare_strict_review, finish_strict_review

        pair = [self.covered("P1"), self.covered("P3")]
        preview = prepare_strict_review(self.s, pair)
        self.assertRegex(preview.key, "^v2:[0-9a-f]{64}$")
        self.assertEqual(preview.evidence[0].links, ("same_opponent",))
        self.assertEqual(preview.reasons, ())
        self.assertIsNone(finish_strict_review(self.s, pair, None).comparison)
        self.assertIsNone(finish_strict_review(self.s, pair, True).comparison)
        self.assertIsNone(finish_strict_review(self.s, pair, "v2:" + "0" * 64).comparison)
        self.assertIsNone(finish_strict_review(self.s, pair[::-1], preview.key).comparison)
        self.assertIsNotNone(finish_strict_review(self.s, pair, preview.key).comparison)

    def test_review_of_replaced_evidence_does_not_carry_to_a_new_report(self):
        from sportsodds.comparison import prepare_strict_review, finish_strict_review

        before = [self.covered("P1"), self.covered("P3")]
        prior = prepare_strict_review(self.s, before)
        self.s.record_availability("prov", "replacement", AS_OF - H,
                                   [("P3", "gC", "available", "new synthetic source")])
        self.assertIsNone(finish_strict_review(self.s, before, prior.key).comparison)
        after = [self.covered("P1"), self.covered("P3")]
        current = prepare_strict_review(self.s, after)
        self.assertNotEqual(current.key, prior.key)
        self.assertIsNone(finish_strict_review(self.s, after, prior.key).comparison)
        self.assertIsNotNone(finish_strict_review(self.s, after, current.key).comparison)

    def test_review_of_revised_manifest_knowledge_requires_a_new_review(self):
        from dataclasses import replace
        from sportsodds.comparison import finish_strict_review, prepare_strict_review

        manifest = self.manifest("P3")
        unchanged = self.covered("P1")
        original = self.covered("P3")
        review = prepare_strict_review(self.s, [unchanged, original])

        changed = replace(manifest, verified_at=AS_OF - timedelta(minutes=1))
        updated = covered_research(self.s, "P3", PLAYERS["P3"][1], "pts", Direction.OVER, AS_OF, changed)
        self.assertEqual(original.coverage, updated.coverage)
        self.assertEqual(original.qualification, updated.qualification)
        self.assertIsNone(finish_strict_review(self.s, [unchanged, updated], review.key).comparison)
        refreshed = prepare_strict_review(self.s, [unchanged, updated])
        self.assertNotEqual(review.key, refreshed.key)
        self.assertIsNotNone(finish_strict_review(self.s, [unchanged, updated], refreshed.key).comparison)

    def test_review_preview_withholds_key_when_a_pick_is_ineligible(self):
        from sportsodds.comparison import prepare_strict_review

        preview = prepare_strict_review(self.s, [self.covered("P1"), self.covered("P4")])
        self.assertIsNone(preview.key)
        self.assertIn("items share a player or game", preview.reasons)
        incomplete = prepare_strict_review(self.s, [self.covered("P1"), self.covered("P3", complete=False)])
        self.assertIsNone(incomplete.key)
        self.assertIn("coverage incomplete", " ".join(incomplete.reasons))
        triple = prepare_strict_review(self.s, [self.covered(p) for p in ("P1", "P2", "P3")], size=3)
        self.assertIsNotNone(triple.key)
        self.assertEqual(len(triple.evidence), 3)

    def test_strict_and_legacy_inputs_do_not_mix(self):
        with self.assertRaises(ValueError):
            strict_compare(self.s, [self.covered("P1"), self.report("P3")], True)
        with self.assertRaises(ValueError):
            compare(self.s, [self.report("P1"), self.covered("P3")], True)


if __name__ == "__main__":
    unittest.main()
