"""Strict stored-evidence qualification using a trusted coverage manifest.

Not a public API or a provider discovery service. A trusted producer must
independently verify the eligible-game universe and its evidence references.
"""
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from .context import ContextEvidence, context_checks
from .eligibility import CoverageManifest, CoveredWindow, MetricEvidence, Scope, assemble_window
from .history import Observation, Sport, WindowSummary, summarize
from .precision import (Candidate, Direction, MAX_LINE_AGE, Qualification,
                        evidence_age_status, qualify)
from .store import Store
from .trends import trend_flags

@dataclass(frozen=True)
class CoveredResearch:
    player_id: str
    game_id: str
    metric: str
    direction: Direction
    as_of: datetime
    scope: Scope
    coverage: CoveredWindow
    line: Decimal | None
    windows: dict[int, WindowSummary] | None
    qualification: Qualification | None
    context: ContextEvidence
    source_fetch_ids: tuple[int, ...]
    reasons: tuple[str, ...]
    manifest_fingerprint: str  # Internal identity of the evaluated eligibility evidence.
    line_evidence: tuple[datetime, int] | None = None  # freshness timestamp, fetch ID
    matchup: tuple[str, str, bool] | None = None  # team, opponent, is_home (internal only)

def _manifest_fingerprint(manifest: CoverageManifest) -> str:
    """Hash the validated manifest, not merely its selected games and source set."""
    def encode(value):
        if isinstance(value, datetime):
            return value.astimezone(timezone.utc).isoformat()
        raise TypeError("unexpected coverage manifest field")

    payload = asdict(manifest)
    payload["events"] = sorted(payload["events"], key=lambda event: event["game_id"])
    canonical = json.dumps(payload, default=encode, sort_keys=True,
                           separators=(",", ":"), ensure_ascii=True)
    return sha256(canonical.encode("ascii")).hexdigest()

def _utc_instant(value: datetime) -> datetime | None:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        return None
    return value.astimezone(timezone.utc)


def covered_research(store: Store, player_id: str, game_id: str, metric: str,
                     direction: Direction, as_of: datetime, manifest: CoverageManifest,
                     *, scope: Scope = Scope.ALL) -> CoveredResearch:
    """Read one consistent local snapshot and apply the existing strict rule.

    A supplied manifest is trusted configuration, never a client attestation.
    Qualification is withheld unless the independently established newest
    eligible window has full metric coverage. No network or fallback.
    """
    if (not isinstance(as_of,datetime) or as_of.utcoffset() is None
            or not isinstance(direction,Direction) or not isinstance(scope,Scope)
            or not isinstance(manifest,CoverageManifest)):
        raise ValueError("invalid research request")
    cutoff_utc = as_of.astimezone(timezone.utc)
    with store._tx():
        game=store.game(game_id)
        if game is None:
            raise ValueError("unknown target game")
        sport,season,start=game
        start_utc = _utc_instant(start)
        if start_utc is None or cutoff_utc >= start_utc:
            raise ValueError("research cutoff must precede target game")
        if (manifest.player_id!=player_id or manifest.sport is not sport
                or manifest.season!=season or _utc_instant(manifest.cutoff) != cutoff_utc
                or manifest.scope is not scope
                or (scope is not Scope.ALL and sport is not Sport.MLB)):
            raise ValueError("manifest does not match research request")
        player=store.db.execute("SELECT sport FROM players WHERE player_id=?",
                                (player_id,)).fetchone()
        if player is None or player[0]!=sport.value:
            raise ValueError("unknown or cross-sport player")
        for e in manifest.events:
            stored = store.game(e.game_id)
            event_utc = _utc_instant(e.scheduled_at)
            if (stored is None or stored[:2] != (sport, season) or event_utc is None
                    or _utc_instant(stored[2]) != event_utc):
                raise ValueError("manifest event does not match stored game")
        values=[]
        refs={}
        for obs,fid in store.observations(player_id,metric,season,as_of):
            row=store.db.execute("SELECT retrieved_at FROM fetches WHERE fetch_id=?",
                                 (fid,)).fetchone()
            if row is None:
                raise ValueError("missing fetch provenance")
            known=datetime.fromisoformat(row[0])
            values.append(MetricEvidence(player_id,sport,season,metric,obs,
                                         f"fetch:{fid}",known))
            refs[obs.game_id]=fid
        coverage=assemble_window(manifest,metric,tuple(values))
        fetch_ids={refs[gid] for gid in coverage.expected_game_ids if gid in refs}
        context=context_checks(store,player_id,game_id,as_of)
        matchup=store.game_context(player_id,[game_id],as_of).get(game_id)
        line_row=store.latest_line(player_id,game_id,metric,as_of)
        reasons=list(coverage.reasons)
        windows=None
        q=None
        line=None
        if line_row is None:
            reasons.append("no line known")
        else:
            candidate_line,observed_at,line_fetch=line_row
            fetch_ids.add(line_fetch)
            if evidence_age_status(observed_at, as_of, MAX_LINE_AGE) != "within_window":
                reasons.append("stale or future line")
                if coverage.complete:
                    q=Qualification(f"{player_id}:{game_id}:{metric}:{direction.value}",
                                    False,None,{},("stale or future line",))
            else:
                line=candidate_line
            if line is not None and coverage.complete:
                windows=coverage.summaries(sport,line,as_of)
                cand=Candidate(f"{player_id}:{game_id}:{metric}:{direction.value}",sport,
                               game_id,player_id,direction,windows,observed_at,
                               context.checks_verified_at,context.availability_status,
                               trend_flags(sport,list(coverage.observations),line,direction,
                                           as_of).flags)
                q=qualify(cand,as_of)
                reasons.extend(q.reasons)
        return CoveredResearch(player_id,game_id,metric,direction,as_of,scope,
                               coverage,line,windows,q,context,
                               tuple(sorted(fetch_ids)),tuple(reasons),
                               _manifest_fingerprint(manifest),
                               None if line_row is None else (line_row[1], line_row[2]),
                               matchup)
