"""Atomic BALLDONTLIE stat and game context import.

The game-side team is distinct from a player's current roster. No role
is guessed from batting stats, a roster, or a missing pitching field.
"""
from datetime import datetime
from hashlib import sha256
import json
from . import balldontlie as bdl
from .artifacts import ArtifactAdmission
from .eligibility import Scope
from .history import Sport
from .manifest_store import ManifestArchive
from .stat_batch_plan import StatBatchPlan, plan_bdl_batch
from .store import Store, _ts

def _role(row):
    started = row.get("games_started")
    if started is not None and (type(started) is not int or started not in (0,1)):
        raise ValueError("invalid per-game start indicator")
    pitched = False
    for field in ("pitch_count","batters_faced","pitching_outs"):
        value = row.get(field)
        if value is None:
            continue
        if type(value) is not int or value < 0:
            raise ValueError("invalid pitching count")
        pitched |= value > 0
    if started is None or not pitched:
        return None
    return "start" if started == 1 else "relief"

def import_stats(store: Store, body: bytes, sport: Sport, player_id: int,
                 game_ids: tuple[int,...], metric: str, season: int,
                 retrieved_at: datetime, source_ref: str, *,
                 expected_role: str | None = None) -> tuple[int,int]:
    """Import one complete requested page with one shared fetch ID.

    Caller must independently establish eligible completed games and authorize
    the request. This function is internal, not an access-control boundary.
    Context is optional; missing evidence does not create a new context row.
    """
    rows,cursor = bdl.normalize_stats(body,sport,player_id,game_ids,metric,season)
    if cursor is not None or {r[1] for r in rows} != {bdl.scoped_id(sport,g) for g in game_ids}:
        raise ValueError("incomplete game coverage")
    if not source_ref:
        raise ValueError("source reference required")
    contexts = []
    for raw, (pid,gid,_,_) in zip(bdl.parse_page(body).rows,rows,strict=True):
        team = raw.get("team")
        if team is None:
            team_id = None
        elif isinstance(team,dict):
            team_id = bdl.scoped_id(sport,team.get("id"))
        else:
            raise ValueError("invalid game-side team")
        role = _role(raw) if sport is Sport.MLB else None
        if expected_role is not None and role is not None and role != expected_role:
            raise ValueError("reported pitching role conflicts with approved scope")
        contexts.append((pid,gid,team_id,role))
    at = _ts(retrieved_at)
    with store._tx():
        db = store.db
        fid = db.execute("INSERT INTO fetches(provider_id,source_ref,retrieved_at) VALUES (?,?,?)",
                         ("balldontlie",source_ref,at)).lastrowid
        for (pid,gid,metric,value), (_,_,team,role) in zip(rows,contexts,strict=True):
            game = db.execute("""SELECT g.home_team_id,g.away_team_id FROM games g
                JOIN players p ON p.sport=g.sport WHERE p.player_id=? AND g.game_id=?
                AND g.sport=? AND g.season=? AND g.scheduled_at<?""",
                (pid,gid,sport.value,str(season),at)).fetchone()
            if game is None:
                raise ValueError("unknown or wrong-season player/game")
            if team is not None and team not in game:
                raise ValueError("team not part of game")
            db.execute("INSERT INTO observations VALUES (?,?,?,?,?)",
                       (pid,gid,metric,None if value is None else str(value),fid))
            if team is not None:
                db.execute("INSERT INTO participations VALUES (?,?,?,?)",(pid,gid,team,fid))
            if role is not None:
                db.execute("INSERT INTO pitching_roles VALUES (?,?,?,?)",(pid,gid,role,fid))
    return fid,len(rows)


BATCH_PURPOSE = "balldontlie-archived-stat-batch"


def batch_asset_id(plan: StatBatchPlan, metric: str) -> str:
    """Stable grant asset identifier for one exact internal plan and metric."""
    if metric not in bdl.METRICS[plan.sport]:
        raise ValueError("unsupported metric")
    identity = (plan.sport.value, plan.player_id, plan.season, _ts(plan.cutoff),
                plan.scope.value, plan.coverage_revision_id, plan.game_ids, metric)
    digest = sha256(json.dumps(identity, separators=(",", ":")).encode("ascii")).hexdigest()
    return f"bdl-plan-v1:{digest}"


def import_approved_batch(admission: ArtifactAdmission, archive: ManifestArchive,
                          tenant_id: str, session_id: str, grant_id: str, body: bytes,
                          sport: Sport, player_id: int, season: int, cutoff: datetime,
                          metric: str, *, scope: Scope = Scope.ALL) -> tuple[int, int]:
    """Publish approved offline stats without trusting caller-supplied game IDs.

    The private archive and store must be selected by the authenticated server.
    A qualifying manifest does not approve any bytes or prove source rights.
    Store publication time, not acquisition or the historical plan cutoff,
    so a batch admitted later does not become visible to earlier replay.
    """
    plan = plan_bdl_batch(archive, sport, player_id, season, cutoff, scope=scope)
    asset = batch_asset_id(plan, metric)
    requested_at = admission.clock()
    if _ts(cutoff) > _ts(requested_at):
        raise ValueError("cannot import a future batch")
    accepted = admission.admit(tenant_id, session_id, grant_id, BATCH_PURPOSE,
                              body, as_of=requested_at)
    grant = accepted.grant
    if not accepted.allowed or grant is None or accepted.body is None:
        raise ValueError(f"admission refused: {accepted.reason}")
    if grant.source_id != "balldontlie" or grant.asset_id != asset:
        raise ValueError("grant does not match the exact batch")

    store = admission.store
    source_ref = f"approved:{asset}:{grant.grant_id}"
    start, end = _ts(grant.coverage_start), _ts(grant.coverage_end)
    role = {Scope.STARTS: "start", Scope.RELIEF: "relief"}.get(scope)
    with store._tx():
        if store.db.execute(
            "SELECT 1 FROM fetches WHERE provider_id=? AND source_ref=?",
            ("balldontlie", source_ref),
        ).fetchone():
            raise ValueError("approved batch already imported")
        for game_id in plan.game_ids:
            row = store.db.execute("SELECT scheduled_at FROM games WHERE game_id=?",
                                   (bdl.scoped_id(sport, game_id),)).fetchone()
            if row is None or not start <= row[0] <= end:
                raise ValueError("approved coverage does not include every stored game")
        admitted = store.db.execute(
            "SELECT attempted_at FROM artifact_admission_audit WHERE audit_id=? AND outcome='allowed'",
            (accepted.audit_id,),
        ).fetchone()
        published_at = admission.clock()
        if admitted is None or not admitted[0] <= _ts(published_at) < _ts(grant.expires_at):
            raise ValueError("publication time outside the current approval window")
        # An allowed audit permits inspecting bytes, not publishing after consent ends.
        if store.db.execute("""
            SELECT 1 FROM artifact_grants AS grant
            JOIN sessions AS session ON session.session_id = grant.session_id
                AND session.tenant_id = grant.tenant_id
            WHERE grant.grant_id = ? AND grant.tenant_id = ?
              AND grant.session_id = ? AND grant.purpose = ?
              AND grant.source_id = ? AND grant.asset_id = ? AND grant.digest = ?
              AND grant.revoked_at IS NULL AND session.enabled = 1
        """, (grant.grant_id, tenant_id, session_id, BATCH_PURPOSE,
              grant.source_id, asset, grant.sha256)).fetchone() is None:
            raise ValueError("stat batch approval no longer current")
        return import_stats(store, accepted.body, sport, player_id, plan.game_ids,
                            metric, season, published_at, source_ref, expected_role=role)
