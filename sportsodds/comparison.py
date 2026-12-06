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
"""
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations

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


def compare(store: Store, reports: list[CandidateReport], correlation_reviewed: bool,
            size: int = 2) -> ComparisonResult:
    """Form a comparison from candidate reports made at the same ``as_of``.

    Returns no comparison, with reasons, unless every report has a line and
    qualifies, the items are from distinct games and players, and the caller
    attests ``correlation_reviewed`` after considering ``evidence``.
    """
    if size not in (2, 3):
        raise ValueError("comparison size must be 2 or 3")
    if len(reports) != size:
        raise ValueError(f"{size} reports required")
    if len({r.as_of for r in reports}) != 1:
        raise ValueError("reports must share one as_of")
    as_of = reports[0].as_of
    evidence = dependence_evidence(store, [(r.player_id, r.game_id) for r in reports], as_of)
    reasons = []
    for r in reports:
        label = f"{r.player_id}/{r.game_id}/{r.metric}"
        if r.qualification is None:
            reasons.append(f"{label}: no line known")
        elif not r.qualification.qualified:
            reasons.append(f"{label}: does not qualify")
    if any({"same_player", "same_game"} & set(p.links) for p in evidence):
        reasons.append("items share a player or game")
    if not correlation_reviewed:
        reasons.append("correlation review not attested")
    if reasons:
        return ComparisonResult(None, evidence, tuple(reasons))
    candidates = [Candidate(r.qualification.candidate_id, store.game(r.game_id)[0], r.game_id,
                            r.player_id, r.direction, r.windows, r.line_observed_at,
                            r.context.checks_verified_at, r.context.availability_status)
                  for r in reports]
    comparison = build_comparison(candidates, [r.qualification for r in reports], True, size)
    return ComparisonResult(comparison, evidence,
                            () if comparison else ("comparison rule refused the items",))
