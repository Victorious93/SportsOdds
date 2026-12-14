"""Evidence contract for eligible-game windows independent of metric coverage.

A trusted server-side source must supply a complete event universe. This
module validates that attestation's shape and timing, not its truth. It
never infers an eligible game from the presence of a statistic.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from decimal import Decimal
from .history import Observation, Sport, summarize

WINDOW = 15

class Eligibility(str, Enum):
    ELIGIBLE = "eligible"
    EXCLUDED = "excluded"
    UNKNOWN = "unknown"

class Scope(str, Enum):
    ALL = "all"
    STARTS = "starts"
    RELIEF = "relief"

@dataclass(frozen=True)
class Event:
    game_id: str
    sport: Sport
    season: str
    scheduled_at: datetime
    status: Eligibility
    reason: str
    source_ref: str
    known_at: datetime

@dataclass(frozen=True)
class CoverageManifest:
    player_id: str
    sport: Sport
    season: str
    scope: Scope
    cutoff: datetime
    events: tuple[Event, ...]
    universe_source: str
    verified_at: datetime
    universe_complete: bool = False

@dataclass(frozen=True)
class MetricEvidence:
    player_id: str
    sport: Sport
    season: str
    metric: str
    observation: Observation
    source_ref: str
    known_at: datetime

@dataclass(frozen=True)
class CoveredWindow:
    observations: tuple[Observation, ...]
    expected_game_ids: tuple[str, ...]
    excluded_game_ids: tuple[str, ...]
    unknown_game_ids: tuple[str, ...]
    missing_game_ids: tuple[str, ...]
    source_refs: tuple[str, ...]
    complete: bool
    reasons: tuple[str, ...]
    eligibility_complete: bool = False  # Independently known window, even before stats arrive.

    eligibility_reasons: tuple[str, ...] = ()

    def summaries(self, sport: Sport, line: Decimal, cutoff: datetime):
        """Refuse to produce qualification-ready summaries without coverage."""
        if not self.complete:
            raise ValueError("eligible-game coverage not established")
        return summarize(sport,list(self.observations),line,_utc(cutoff))

def _text(v):
    return isinstance(v,str) and bool(v.strip()) and len(v)<=1024 and not any(ord(c)<32 for c in v)

def _aware(v):
    return isinstance(v,datetime) and v.utcoffset() is not None

def _utc(value):
    if not _aware(value):
        raise ValueError("timezone-aware coverage timestamp required")
    try:
        return value.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError("coverage timestamp cannot be represented in UTC") from exc

def _known(at,cutoff):
    # Local wall-clock comparison ignores fold for shared ZoneInfo instances.
    return _aware(at) and _utc(at)<=_utc(cutoff)

def assemble_window(manifest: CoverageManifest, metric: str,
                    values: tuple[MetricEvidence, ...]) -> CoveredWindow:
    """Select newest eligible events; never backfill a missing recent value.

    Unknown events that could enter the window block completeness. Unknown
    older events are reported but do not block an already established newest
    15. If equal timestamps straddle the boundary, opaque IDs cannot establish
    which event belongs. Role-specific manifests need independent role evidence.
    No claim that the provided universe is genuinely complete is made here.
    """
    m=manifest
    if (not isinstance(m.sport,Sport) or not isinstance(m.scope,Scope)
            or (m.scope is not Scope.ALL and m.sport is not Sport.MLB)
            or not all(_text(v) for v in (m.player_id,m.season,m.universe_source,metric))
            or not _aware(m.cutoff) or not _known(m.verified_at,m.cutoff)
            or type(m.universe_complete) is not bool
            or not isinstance(m.events,tuple) or not isinstance(values,tuple)
            or len(m.events)>10000 or len(values)>10000):
        raise ValueError("invalid coverage manifest")
    by_game={}
    for event in m.events:
        if (not isinstance(event,Event) or not _text(event.game_id)
                or event.game_id in by_game or event.sport is not m.sport
                or event.season!=m.season or not isinstance(event.status,Eligibility)
                or not _aware(event.scheduled_at) or _utc(event.scheduled_at)>=_utc(m.cutoff)
                or not _known(event.known_at,m.verified_at)
                or not _text(event.reason) or not _text(event.source_ref)):
            raise ValueError("invalid or duplicate event evidence")
        # A completed eligible event cannot have been observed before it began.
        if event.status is Eligibility.ELIGIBLE and _utc(event.known_at)<=_utc(event.scheduled_at):
            raise ValueError("eligible status predates event")
        by_game[event.game_id]=event
    stats={}
    for ev in values:
        if not isinstance(ev,MetricEvidence):
            raise ValueError("invalid metric evidence")
        row=ev.observation
        if not isinstance(row,Observation):
            raise ValueError("invalid observation")
        event=by_game.get(row.game_id)
        if (ev.player_id!=m.player_id or ev.sport is not m.sport or ev.season!=m.season
                or ev.metric!=metric or event is None or row.game_id in stats
                or not _aware(row.played_at) or _utc(row.played_at)!=_utc(event.scheduled_at)
                or not _known(ev.known_at,m.cutoff) or _utc(ev.known_at)<=_utc(row.played_at)
                or not _text(ev.source_ref)
                or (row.value is not None and
                    (not isinstance(row.value,Decimal) or not row.value.is_finite()))):
            raise ValueError("invalid, unlisted or duplicate metric evidence")
        stats[row.game_id]=ev
    ordered=sorted(m.events,key=lambda e:(_utc(e.scheduled_at),e.game_id),reverse=True)
    eligible=[event for event in ordered if event.status is Eligibility.ELIGIBLE]
    selected=eligible[:WINDOW]
    excluded=[event.game_id for event in ordered if event.status is Eligibility.EXCLUDED]
    unknown_events=[event for event in ordered if event.status is Eligibility.UNKNOWN]
    unknown=[event.game_id for event in unknown_events]
    boundary=_utc(selected[-1].scheduled_at) if len(selected)==WINDOW else None
    blocking_unknown=any(boundary is None or _utc(event.scheduled_at)>=boundary
                         for event in unknown_events)
    ambiguous_boundary=(len(eligible)>WINDOW and _utc(eligible[WINDOW].scheduled_at)==boundary)
    if ambiguous_boundary:
        # Keep only definitely included games in the diagnostic projection.
        selected=[event for event in selected if _utc(event.scheduled_at)!=boundary]
    rows=[]
    missing=[]
    refs={m.universe_source}
    refs.update(e.source_ref for e in ordered)
    for event in selected:
        ev=stats.get(event.game_id)
        value=ev.observation.value if ev else None
        if ev is not None:
            refs.add(ev.source_ref)
        if value is None:
            missing.append(event.game_id)
        rows.append(Observation(event.game_id,_utc(event.scheduled_at),value))
    reasons=[]
    if not m.universe_complete:
        reasons.append("event universe not independently verified")
    if len(eligible)<WINDOW:
        reasons.append("fewer than 15 eligible games")
    if ambiguous_boundary:
        reasons.append("ambiguous event order at 15-game boundary")
    if blocking_unknown:
        reasons.append("unknown eligibility or role in potential window")
    eligibility_reasons = tuple(reasons)
    eligibility_complete = not eligibility_reasons
    if missing:
        reasons.append("missing metric values in newest eligible games")
    return CoveredWindow(tuple(rows),tuple(e.game_id for e in selected),tuple(excluded),
                         tuple(unknown),tuple(missing),tuple(sorted(refs)),not reasons,tuple(reasons),
                         eligibility_complete=eligibility_complete,
                         eligibility_reasons=eligibility_reasons)
