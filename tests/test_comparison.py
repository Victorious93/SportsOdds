from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sportsodds.comparison import compare, dependence_evidence, strict_compare
from sportsodds.covered_research import covered_research
from sportsodds.eligibility import CoverageManifest, Eligibility, Event, Scope
from sportsodds.history import Sport
from sportsodds.manifest_store import ManifestArchive
from sportsodds.mobile_research import ResearchUnavailable
from sportsodds.registered_comparison import finish_registered_review, prepare_registered_review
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


class RegisteredComparisonReviewTests(Fixture):
    def setUp(self):
        super().setUp()

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store_path = Path(tmp.name) / "stats.sqlite"
        self.archive_path = Path(tmp.name) / "coverage.sqlite"
        self.catalog_path = Path(tmp.name) / "selectors.json"
        with closing(sqlite3.connect(self.store_path)) as disk:
            self.s.db.backup(disk)
        self.selectors = {}
        self.manifests = {}
        with ManifestArchive(self.archive_path) as archive:
            for p in ("P1", "P2", "P3"):
                self.manifests[p] = replace(StrictComparisonTests.manifest(self, p),
                                           verified_at=AS_OF - timedelta(minutes=5))
                archive.record_trusted(self.manifests[p], known_at=AS_OF - timedelta(minutes=4),
                                       source_ref="synthetic original")
                self.selectors[PLAYERS[p][1]] = dict(cutoff=AS_OF.isoformat(), sport=Sport.NBA.value,
                    scope="all", season="2026-27", player_id=p, metric="pts", direction="over")
        self.catalog_path.write_text(json.dumps({"version": 2, "reports": self.selectors}))

    def args(self, ids=("gA", "gC")):
        return self.store_path, self.catalog_path, self.archive_path, ids, DAY

    def test_uses_only_pointer_catalog_and_exact_archive_evidence_to_form_review(self):

        snapshots = [p.read_bytes() for p in (self.store_path, self.archive_path)]
        preview = prepare_registered_review(*self.args())
        self.assertIsNotNone(preview.key)
        self.assertEqual(preview.evidence[0].links, ("same_opponent",))
        self.assertIsNone(finish_registered_review(*self.args(), reviewed_key=None).comparison)
        self.assertIsNotNone(finish_registered_review(*self.args(), reviewed_key=preview.key).comparison)
        self.assertIsNone(finish_registered_review(*self.args(("gC", "gA")), reviewed_key=preview.key).comparison)
        triple = prepare_registered_review(*self.args(("gA", "gB", "gC")))
        self.assertEqual(len(triple.evidence), 3)
        self.assertEqual(snapshots, [p.read_bytes() for p in (self.store_path, self.archive_path)])

    def test_refuses_legacy_client_evidence_and_invalid_selection(self):

        for ids in (("gA",), ("gA", "gA"), ("gA", "not-registered")):
            with self.subTest(ids=ids), self.assertRaises(ResearchUnavailable):
                prepare_registered_review(*self.args(ids))
        self.selectors["gC"]["events"] = []
        for version in (1, 2):
            self.catalog_path.write_text(json.dumps({"version": version, "reports": self.selectors}))
            with self.assertRaises(ResearchUnavailable):
                prepare_registered_review(*self.args())

    def test_future_or_mixed_cutoffs_cannot_reuse_the_prior_exact_cover(self):
        for cutoff in (AS_OF - timedelta(minutes=1), DAY + timedelta(minutes=2)):
            with self.subTest(cutoff=cutoff), self.assertRaises(ResearchUnavailable):
                self.selectors["gC"]["cutoff"] = cutoff.isoformat()
                self.catalog_path.write_text(json.dumps({"version": 2, "reports": self.selectors}))
                prepare_registered_review(*self.args())

    def test_late_archive_revision_cannot_change_the_registered_cutoff(self):
        review = prepare_registered_review(*self.args())
        with ManifestArchive(self.archive_path) as archive:
            archive.record_trusted(self.manifests["P3"], known_at=AS_OF + timedelta(minutes=1),
                                   source_ref="synthetic late evidence")
        self.assertEqual(review.key, prepare_registered_review(*self.args()).key)
        self.assertIsNotNone(finish_registered_review(*self.args(), reviewed_key=review.key).comparison)

    def write_approval(self, *, key=None, reviewed_at=DAY):
        path = self.catalog_path.parent / "comparison-review.json"
        if key is None:
            key = prepare_registered_review(*self.args()).key
        path.write_text(json.dumps({"version": 1, "reviewed_key": key,
                                    "reviewed_at": reviewed_at.isoformat()}))
        path.chmod(0o600)
        return path

    @unittest.skipUnless(os.name == "posix", "local approval uses POSIX ownership")
    def test_local_approval_requires_current_private_exact_evidence(self):
        from sportsodds.registered_comparison import finish_locally_approved_review

        def finish(ids=("gA", "gC")):
            return finish_locally_approved_review(
                self.store_path, self.catalog_path, self.archive_path, ids,
                approval_dir=self.catalog_path.parent, clock=lambda: DAY,
            ).comparison

        self.assertIsNone(finish())
        p = self.write_approval()
        self.assertIsNotNone(finish())
        self.assertIsNone(finish(("gC", "gA")))
        p.parent.chmod(0o750)
        self.assertIsNone(finish())
        p.parent.chmod(0o700)
        p.write_text('{"version":1,"version":1}')
        self.assertIsNone(finish())
        p = self.write_approval()
        p.chmod(0o644)
        self.assertIsNone(finish())
        p = self.write_approval(reviewed_at=DAY - timedelta(minutes=31))
        self.assertIsNone(finish())
        p = self.write_approval(reviewed_at=DAY + timedelta(seconds=1))
        self.assertIsNone(finish())
        p = self.write_approval()
        renamed = p.with_name("other-private-file.json")
        p.rename(renamed)
        p.symlink_to(renamed)
        self.assertIsNone(finish())

    @unittest.skipUnless(os.name == "posix", "local approval uses POSIX ownership")
    def test_local_approval_removal_during_evaluation_withholds_completed_result(self):
        from unittest.mock import patch
        from sportsodds import registered_comparison

        path = self.write_approval()

        def revoke_after_read(*args, **kwargs):
            result = finish_registered_review(*args, **kwargs)
            self.assertIsNotNone(result.comparison)
            path.unlink()
            return result

        with patch.object(registered_comparison, "finish_registered_review", side_effect=revoke_after_read):
            result = registered_comparison.finish_locally_approved_review(
                self.store_path, self.catalog_path, self.archive_path, ("gA", "gC"),
                approval_dir=self.catalog_path.parent, clock=lambda: DAY,
            )
        self.assertIsNone(result.comparison)
        self.assertIn("approval", " ".join(result.reasons))

    @unittest.skipUnless(os.name == "posix", "local approval uses POSIX ownership")
    def test_approval_can_expire_before_result_is_returned(self):
        from sportsodds.registered_comparison import finish_locally_approved_review

        self.write_approval(reviewed_at=DAY - timedelta(minutes=30))
        frames = iter([DAY, DAY + timedelta(seconds=1)])
        result = finish_locally_approved_review(
            self.store_path, self.catalog_path, self.archive_path, ("gA", "gC"),
            approval_dir=self.catalog_path.parent, clock=lambda: next(frames),
        )
        self.assertIsNone(result.comparison)
        self.assertIn("approval", " ".join(result.reasons))

    @unittest.skipUnless(os.name == "posix", "local approval uses POSIX ownership")
    def test_local_approval_release_orders_repeated_hour_by_utc_instant(self):
        from zoneinfo import ZoneInfo
        from sportsodds.registered_comparison import finish_locally_approved_review

        zone = ZoneInfo("America/New_York")
        first = datetime(2027, 11, 7, 5, 59, 59, tzinfo=timezone.utc)
        second = first + timedelta(seconds=1)
        self.write_approval(reviewed_at=first - timedelta(minutes=10))
        for before, after, allowed in ((first, second, True), (second, first, False)):
            with self.subTest(allowed=allowed):
                frames = iter(instant.astimezone(zone) for instant in (before, after))
                result = finish_locally_approved_review(
                    self.store_path, self.catalog_path, self.archive_path, ("gA", "gC"),
                    approval_dir=self.catalog_path.parent, clock=lambda: next(frames),
                )
                self.assertEqual(allowed, result.comparison is not None)
                if not allowed:
                    self.assertIn("approval", " ".join(result.reasons))

    def test_operator_preview_cli_is_read_only_and_outputs_no_comparison(self):
        from contextlib import redirect_stderr, redirect_stdout
        import io
        from sportsodds.comparison_preview import main

        args = ["--db", str(self.store_path), "--catalog", str(self.catalog_path),
                "--archive", str(self.archive_path), "gA", "gC"]
        snapshots = [p.read_bytes() for p in (self.store_path, self.archive_path, self.catalog_path)]
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(main(args, clock=lambda: DAY), 0)
        self.assertEqual(stderr.getvalue(), "")
        raw = stdout.getvalue()
        data = json.loads(raw)
        self.assertEqual(data["state"], "ready_for_local_review")
        self.assertFalse(data["live_verified"])
        self.assertFalse(data["approved"])
        self.assertEqual(data["game_ids"], ["gA", "gC"])
        self.assertEqual(data["dependencies"][0]["links"], ["same_opponent"])
        self.assertEqual(data["review_key"], prepare_registered_review(*self.args()).key)
        self.assertNotIn("comparison", data)
        self.assertNotIn("tiers", data)
        self.assertNotIn("synthetic original", raw)
        self.assertNotIn(str(self.store_path), raw)
        self.assertEqual(snapshots, [p.read_bytes() for p in
                                    (self.store_path, self.archive_path, self.catalog_path)])
        self.assertFalse((self.catalog_path.parent / "comparison-review.json").exists())

    def test_operator_preview_cli_distinguishes_withheld_and_unavailable(self):
        from contextlib import redirect_stdout
        import io
        from sportsodds.comparison_preview import main

        args = ["--db", str(self.store_path), "--catalog", str(self.catalog_path),
                "--archive", str(self.archive_path), "gA", "gC"]
        self.selectors["gC"]["direction"] = Direction.UNDER.value
        self.catalog_path.write_text(json.dumps({"version": 2, "reports": self.selectors}))
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(args, clock=lambda: DAY), 3)
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["state"], "withheld")
        self.assertFalse(result["approved"])
        self.assertIsNone(result["review_key"])

        args[-1] = "unregistered"
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(args, clock=lambda: DAY), 1)
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["state"], "unavailable")
        self.assertIsNone(result["review_key"])
        self.assertNotIn("unregistered", stdout.getvalue())

    @unittest.skipUnless(os.name == "posix", "local approval uses POSIX ownership")
    def test_reviewed_result_command_reads_but_does_not_create_decision(self):
        from contextlib import redirect_stdout
        import io
        from sportsodds.comparison_result import main

        args = ["--db", str(self.store_path), "--catalog", str(self.catalog_path),
                "--archive", str(self.archive_path), "--approval-dir", str(self.catalog_path.parent),
                "gA", "gC"]

        def invoke(expected):
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(args, clock=lambda: DAY), expected)
            return json.loads(stdout.getvalue())

        denied = invoke(3)
        self.assertFalse(denied["approved"])
        self.assertIsNone(denied["comparison"])
        self.assertFalse((self.catalog_path.parent / "comparison-review.json").exists())

        decision = self.write_approval()
        snapshots = [f.read_bytes() for f in (self.store_path, self.archive_path, decision)]
        accepted = invoke(0)
        self.assertTrue(accepted["approved"])
        self.assertFalse(accepted["live_verified"])
        self.assertEqual(accepted["comparison"]["game_ids"], ["gA", "gC"])
        self.assertEqual(accepted["comparison"]["historical_tiers"], ["preferred", "preferred"])
        self.assertNotIn("review_key", accepted)
        self.assertEqual(snapshots, [f.read_bytes() for f in
                                    (self.store_path, self.archive_path, decision)])

        decision.unlink()
        self.assertIsNone(invoke(3)["comparison"])

    @unittest.skipUnless(os.name == "posix", "local approval uses POSIX ownership")
    def test_reviewed_result_command_withholds_after_an_exact_archive_revision_changes(self):
        from contextlib import redirect_stdout
        import io
        from sportsodds.comparison_result import main

        self.write_approval()
        with ManifestArchive(self.archive_path) as archive:
            archive.record_trusted(self.manifests["P3"], known_at=AS_OF - timedelta(minutes=3),
                                   source_ref="synthetic archive correction")
        args = ["--db", str(self.store_path), "--catalog", str(self.catalog_path),
                "--archive", str(self.archive_path), "--approval-dir", str(self.catalog_path.parent),
                "gA", "gC"]
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(args, clock=lambda: DAY), 3)
        denied = json.loads(stdout.getvalue())
        self.assertIsNone(denied["comparison"])
        self.assertIn("reviewed evidence changed", " ".join(denied["reasons"]))

    def test_old_key_cannot_review_new_archive_revision_even_if_manifest_is_identical(self):

        preview = prepare_registered_review(*self.args())
        with ManifestArchive(self.archive_path) as archive:
            archive.record_trusted(self.manifests["P3"], known_at=AS_OF - timedelta(minutes=3),
                                   source_ref="synthetic revised archive provenance")
        updated = prepare_registered_review(*self.args())
        self.assertNotEqual(preview.key, updated.key)
        self.assertIsNone(finish_registered_review(*self.args(), reviewed_key=preview.key).comparison)
        self.assertIsNotNone(finish_registered_review(*self.args(), reviewed_key=updated.key).comparison)


if __name__ == "__main__":
    unittest.main()
