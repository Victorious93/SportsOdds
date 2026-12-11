"""Dependence evidence and end-to-end 2/3-item research comparisons.

``precision.build_comparison`` requires the caller to attest a correlation
review. This module supplies the stored, point-in-time links that review
should consider. It never replaces the attestation and never estimates a
correlation coefficient or probability. Links come from recorded
participation; when a player's team for a game is not recorded by
``as_of`` the pair is marked ``team_unknown`` rather than guessed.

Pair links:
- ``same_player`` / ``same_game``: refused by the comparison rule.
- ``same_date``: games on the same UTC calendar date.
- ``same_team``: both players recorded on the same team.
- ``faces_other_team``: one player's team is the other player's opponent.
- ``same_opponent``: both players face the same team.
- ``team_unknown``: team links could not be checked for this pair.

``compare`` takes ``report.candidate_report`` results (not coverage-verified).
``strict_compare`` takes ``covered_research.covered_research`` results and
also requires complete eligible-game coverage for every item.
"""
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from itertools import combinations
import json

from .context import context_checks
from .covered_research import CoveredResearch
from .precision import Candidate, Comparison, build_comparison
from .report import CandidateReport
from .store import Store


@dataclass(frozen=True)
class PairEvidence:
    a: tuple[str, str]  # (player_id, game_id)
    b: tuple[str, str]
    links: tuple[str, ...]


@dataclass(frozen=True)
class ComparisonResult:
    comparison: Comparison | None
    evidence: tuple[PairEvidence, ...]
    reasons: tuple[str, ...]  # why no comparison was formed; () when one was


def dependence_evidence(store: Store, items: list[tuple[str, str]],
                        as_of: datetime) -> tuple[PairEvidence, ...]:
    if as_of.utcoffset() is None:
        raise ValueError("timezone-aware as_of required")
    if not 2 <= len(items) <= 3:
        raise ValueError("2 or 3 items required")
    info = {}
    for player_id, game_id in items:
        game = store.game(game_id)
        if game is None:
            raise ValueError(f"unknown game {game_id}")
        ctx = store.game_context(player_id, [game_id], as_of).get(game_id)
        info[(player_id, game_id)] = (game[2].date(), ctx)
    out = []
    for a, b in combinations(items, 2):
        (date_a, ctx_a), (date_b, ctx_b) = info[a], info[b]
        links = []
        if a[0] == b[0]:
            links.append("same_player")
        if a[1] == b[1]:
            links.append("same_game")
        if date_a == date_b:
            links.append("same_date")
        if ctx_a is None or ctx_b is None:
            links.append("team_unknown")
        else:
            (team_a, opp_a, _), (team_b, opp_b, _) = ctx_a, ctx_b
            if team_a == team_b:
                links.append("same_team")
            if team_a == opp_b or team_b == opp_a:
                links.append("faces_other_team")
            if opp_a == opp_b:
                links.append("same_opponent")
        out.append(PairEvidence(a, b, tuple(links)))
    return tuple(out)


def _strict_evidence_changed(store: Store, report: CoveredResearch, line_row) -> str | None:
    if line_row is None or line_row[0] != report.line or line_row[1:] != report.line_evidence:
        return "line"
    matchup = store.game_context(report.player_id, [report.game_id], report.as_of).get(report.game_id)
    if matchup != report.matchup:
        return "matchup"
    if context_checks(store, report.player_id, report.game_id, report.as_of) != report.context:
        return "context"
    current_fetch_ids = {line_row[2]}
    for observation in report.coverage.observations:
        selected = store.latest_value(report.player_id, observation.game_id, report.metric, report.as_of)
        if selected is None or selected[0] != observation.value:
            return "statistics"
        current_fetch_ids.add(selected[1])
    if current_fetch_ids != set(report.source_fetch_ids):
        return "statistics"
    return None


def _form(store: Store, results, correlation_reviewed: bool, size: int,
          extra_reasons) -> ComparisonResult:
    """Shared path: evidence, refusal reasons, then ``build_comparison``."""
    if size not in (2, 3):
        raise ValueError("comparison size must be 2 or 3")
    if len(results) != size:
        raise ValueError(f"{size} results required")
    if len({r.as_of for r in results}) != 1:
        raise ValueError("results must share one as_of")
    as_of = results[0].as_of
    evidence = dependence_evidence(store, [(r.player_id, r.game_id) for r in results], as_of)
    reasons = list(extra_reasons)
    for r in results:
        label = f"{r.player_id}/{r.game_id}/{r.metric}"
        if any(x.startswith(label + ":") for x in extra_reasons):
            continue  # a more specific reason is already given
        if r.line is None:
            reasons.append(f"{label}: no line known")
        elif r.qualification is None or not r.qualification.qualified:
            reasons.append(f"{label}: does not qualify")
    if any({"same_player", "same_game"} & set(p.links) for p in evidence):
        reasons.append("items share a player or game")
    if not correlation_reviewed:
        reasons.append("correlation review not attested")
    if reasons:
        return ComparisonResult(None, evidence, tuple(reasons))
    candidates = []
    for r in results:
        line_row = store.latest_line(r.player_id, r.game_id, r.metric, as_of)
        if isinstance(r, CoveredResearch):
            label = f"{r.player_id}/{r.game_id}/{r.metric}"
            changed = _strict_evidence_changed(store, r, line_row)
            if changed:
                return ComparisonResult(None, evidence, (f"{label}: stored {changed} changed; rerun strict report",))
        if line_row is None or line_row[0] != r.line:
            raise ValueError("result line does not match the store at as_of")
        candidates.append(Candidate(r.qualification.candidate_id, store.game(r.game_id)[0],
                                    r.game_id, r.player_id, r.direction, r.windows, line_row[1],
                                    r.context.checks_verified_at,
                                    r.context.availability_status))
    comparison = build_comparison(candidates, [r.qualification for r in results], True, size)
    return ComparisonResult(comparison, evidence,
                            () if comparison else ("comparison rule refused the items",))


def compare(store: Store, reports: list[CandidateReport], correlation_reviewed: bool,
            size: int = 2) -> ComparisonResult:
    """Form a comparison from candidate reports made at the same ``as_of``.

    Not coverage-verified: report windows come from stored observations only.
    Use ``strict_compare`` with ``covered_research`` results for that.
    Returns no comparison, with reasons, unless every report has a line and
    qualifies, the items are from distinct games and players, and the caller
    attests ``correlation_reviewed`` after considering ``evidence``.
    """
    if any(not isinstance(r, CandidateReport) for r in reports):
        raise ValueError("compare() takes candidate_report results")
    return _form(store, reports, correlation_reviewed, size, ())


def strict_compare(store: Store, results: list[CoveredResearch], correlation_reviewed: bool,
                   size: int = 2) -> ComparisonResult:
    """Coverage-verified comparison over ``covered_research`` results.

    Adds one requirement to ``compare``: every result's eligible-game coverage
    must be complete. Coverage reasons are passed through when it is not.
    The line freshness time and fetch ID must still match the exact report,
    even when a different capture has the same numerical line. Selected
    historical values, their fetches, context and matchup identity are rechecked
    without extending the report's cutoff or asserting correlation review.
    """
    with store._tx():
        return _strict_in_snapshot(store, results, correlation_reviewed, size)


def _strict_in_snapshot(store: Store, results: list[CoveredResearch],
                        correlation_reviewed: bool, size: int) -> ComparisonResult:
    if any(not isinstance(r, CoveredResearch) for r in results):
        raise ValueError("strict_compare() takes covered_research results")
    extra = [f"{r.player_id}/{r.game_id}/{r.metric}: coverage incomplete ({'; '.join(r.coverage.reasons)})"
             for r in results if not r.coverage.complete]
    return _form(store, results, correlation_reviewed, size, extra)


@dataclass(frozen=True)
class StrictReviewPreview:
    key: str | None
    evidence: tuple[PairEvidence, ...]
    reasons: tuple[str, ...]


def _review_key(store: Store, reports: list[CoveredResearch],
                evidence: tuple[PairEvidence, ...]) -> str:
    def encode(value):
        if isinstance(value, datetime):
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, Decimal):
            return str(value)
        raise TypeError("unsupported comparison evidence value")

    payload = {
        "kind": "strict-comparison-review-v2",
        "reports": [asdict(report) for report in reports],
        "targets": [store.game(report.game_id) for report in reports],
        "dependence": [asdict(pair) for pair in evidence],
    }
    serial = json.dumps(payload, default=encode, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "v2:" + sha256(serial.encode("ascii")).hexdigest()


def prepare_strict_review(store: Store, reports: list[CoveredResearch],
                          size: int = 2) -> StrictReviewPreview:
    """Preview dependence evidence and strict refusals without returning a comparison.

    Trusted offline code only. The key describes the evidence to review; it is
    not an approval, an identity credential, or a signature.
    """
    with store._tx():
        candidate = _strict_in_snapshot(store, reports, True, size)
        key = None if candidate.comparison is None else _review_key(store, reports, candidate.evidence)
        return StrictReviewPreview(key, candidate.evidence, candidate.reasons)


def finish_strict_review(store: Store, reports: list[CoveredResearch],
                         reviewed_key: str | None, size: int = 2) -> ComparisonResult:
    """Recheck a review authenticated separately by a trusted operator flow.

    Refuse a changed report, dependency, order, or cutoff. Do not expose this
    directly to a client as a way to self-attest correlation review.
    """
    with store._tx():
        candidate = _strict_in_snapshot(store, reports, type(reviewed_key) is str, size)
        if candidate.comparison is None:
            return candidate
        if reviewed_key != _review_key(store, reports, candidate.evidence):
            return ComparisonResult(None, candidate.evidence,
                                    ("reviewed evidence changed; prepare a new comparison review",))
        return candidate
