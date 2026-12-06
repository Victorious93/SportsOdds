"""Point-in-time research report for one candidate, from stored evidence only.

Composes existing pieces without adding rules: line, live qualification
(``precision.qualify`` with context checks from ``context.py``), the 15-game
windows, trend flags, margins, line sensitivity, matchup splits and the
full-season aggregate. Everything is read as known at ``as_of``, which must be
before the game starts. Every value used is attributable through
``source_fetch_ids``. Outputs are counts and recorded values, never
probabilities.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from .context import ContextEvidence, context_checks
from .history import Sport, WindowSummary, summarize
from .precision import Candidate, Direction, Qualification, qualify
from .research import (MarginProfile, MatchupSplits, SeasonAggregate, Sensitivity,
                       line_sensitivity, margin_profile, matchup_splits, season_aggregate)
from .store import Store
from .trends import TrendReport, trend_flags

NOTE = "Historical counts only; not a calibrated probability."


@dataclass(frozen=True)
class CandidateReport:
    player_id: str
    game_id: str
    metric: str
    direction: Direction
    as_of: datetime
    role: str | None
    line: Decimal | None
    line_observed_at: datetime | None
    qualification: Qualification | None  # None when no line is known
    reasons: tuple[str, ...]              # why it does not qualify; () when it does
    unknown_role_games: tuple[str, ...]   # MLB role reports only
    context: ContextEvidence
    windows: dict[int, WindowSummary] | None
    trends: TrendReport | None
    margins: MarginProfile | None
    sensitivity: Sensitivity | None
    splits: MatchupSplits | None
    season: SeasonAggregate
    source_fetch_ids: tuple[int, ...]
    note: str = NOTE


def candidate_report(store: Store, player_id: str, game_id: str, metric: str,
                     direction: Direction, as_of: datetime, role: str | None = None,
                     max_line_age: timedelta = timedelta(minutes=30),
                     max_check_age: timedelta = timedelta(hours=2)) -> CandidateReport:
    if not isinstance(direction, Direction):
        raise ValueError("direction must be a Direction")
    if as_of.utcoffset() is None:
        raise ValueError("timezone-aware as_of required")
    game = store.game(game_id)
    if game is None:
        raise ValueError(f"unknown game {game_id}")
    sport, season, start = game
    if as_of >= start:
        raise ValueError("report is pre-game only: as_of must be before the game starts")
    if role is not None and sport is not Sport.MLB:
        raise ValueError("role applies to MLB only")

    unknown: list[str] = []
    if role is None:
        pairs = store.observations(player_id, metric, season, as_of)
    else:
        pairs, unknown = store.observations_by_role(player_id, metric, season, as_of, role)
    history = [o for o, _ in pairs]
    fetch_ids = {f for _, f in pairs}
    evidence = context_checks(store, player_id, game_id, as_of)
    season_agg = season_aggregate(sport, history, as_of)

    line_row = store.latest_line(player_id, game_id, metric, as_of)
    if line_row is None:
        return CandidateReport(player_id, game_id, metric, direction, as_of, role, None, None,
                               None, ("no line known",), tuple(unknown), evidence, None, None,
                               None, None, None, season_agg, tuple(sorted(fetch_ids)))
    line, observed_at, line_fetch = line_row
    fetch_ids.add(line_fetch)

    windows = summarize(sport, history, line, as_of)
    trends = trend_flags(sport, history, line, direction, as_of)
    cand = Candidate(f"{player_id}:{game_id}:{metric}:{direction.value}", sport, game_id,
                     player_id, direction, windows, observed_at, evidence.checks_verified_at,
                     evidence.availability_status, trends.flags)
    q = qualify(cand, as_of, max_line_age, max_check_age)
    if unknown:
        q = Qualification(q.candidate_id, False, None, q.hits,
                          q.reasons + (f"pitching role unknown for {len(unknown)} game(s)",))
    ctx = store.game_context(player_id, [o.game_id for o in history], as_of)
    return CandidateReport(
        player_id, game_id, metric, direction, as_of, role, line, observed_at, q, q.reasons,
        tuple(unknown), evidence, windows, trends,
        margin_profile(sport, history, line, as_of),
        line_sensitivity(sport, history, line, direction, as_of),
        matchup_splits(sport, history, line, direction, as_of, ctx),
        season_agg, tuple(sorted(fetch_ids)))
