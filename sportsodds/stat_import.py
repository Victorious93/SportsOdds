"""Atomic BALLDONTLIE stat and game context import.

The game-side team is distinct from a player's current roster. No role
is guessed from batting stats, a roster, or a missing pitching field.
"""
from datetime import datetime
from . import balldontlie as bdl
from .history import Sport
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
                 retrieved_at: datetime, source_ref: str) -> tuple[int,int]:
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
