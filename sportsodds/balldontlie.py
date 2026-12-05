"""Documented BALLDONTLIE request builders and offline stats normalization.

No network calls or entitlement decisions. Call only through trusted server
adapters with verified rights, account quota, credentials and rate limits.
"""
import json
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from urllib.parse import urlencode

from .history import Sport
from .transport import Request

HOST = "api.balldontlie.io"
class Resource(str, Enum):
    TEAMS = "teams"
    PLAYERS = "players"
    GAMES = "games"
    STATS = "stats"

METRICS = {
    Sport.NBA: frozenset(("pts","reb","ast","stl","blk","turnover","fgm","fga",
                          "fg3m","fg3a","ftm","fta","oreb","dreb","pf")),
    Sport.NFL: frozenset(("passing_completions","passing_attempts","passing_yards",
        "passing_touchdowns","passing_interceptions","rushing_attempts","rushing_yards",
        "rushing_touchdowns","long_rushing","receptions","receiving_yards",
        "receiving_touchdowns","long_reception","receiving_targets","fumbles")),
    Sport.MLB: frozenset(("at_bats","runs","hits","rbi","hr","bb","k","doubles","triples",
        "stolen_bases","plate_appearances","total_bases","p_hits","p_runs","er","p_bb",
        "p_k","p_hr","pitch_count","pitching_outs","games_started")),
}

def _positive(value: int) -> int:
    if type(value) is not int or not 0 < value <= 2**63-1:
        raise ValueError("invalid positive identifier")
    return value

def _ids(values: tuple[int, ...], limit: int) -> tuple[int, ...]:
    if not isinstance(values, tuple) or not 1 <= len(values) <= limit:
        raise ValueError("invalid identifier batch")
    for value in values:
        _positive(value)
    if len(set(values)) != len(values):
        raise ValueError("duplicate identifiers")
    return values

def _request(sport: Sport, resource: Resource, query: list[tuple[str, int]]) -> Request:
    if not isinstance(sport, Sport) or not isinstance(resource, Resource):
        raise ValueError("unsupported sport/resource")
    prefix = "/v1" if sport is Sport.NBA else f"/{sport.value.lower()}/v1"
    url = f"https://{HOST}{prefix}/{resource.value}"
    if query:
        url += "?" + urlencode(query)
    return Request(url, frozenset({HOST}))

def reference_request(sport: Sport, resource: Resource, *, season: int | None = None,
                      cursor: int | None = None) -> Request:
    """Basic teams/players/games endpoints; free-tier eligible per docs."""
    if resource not in (Resource.TEAMS, Resource.PLAYERS, Resource.GAMES):
        raise ValueError("not a reference resource")
    if resource is Resource.TEAMS:
        if season is not None or cursor is not None:
            raise ValueError("teams request has no filters in this adapter")
        return _request(sport, resource, [])
    query = [("per_page", 100)]
    if resource is Resource.GAMES:
        if type(season) is not int or not 1900 <= season <= 2100:
            raise ValueError("explicit season required")
        query.append(("seasons[]", season))
    elif season is not None:
        raise ValueError("season applies only to games")
    if cursor is not None:
        query.append(("cursor", _positive(cursor)))
    return _request(sport, resource, query)

def stats_request(sport: Sport, player_id: int, game_ids: tuple[int, ...], season: int,
                  *, cursor: int | None = None) -> Request:
    """Paid-tier endpoint; one player, at most 15 explicitly verified games."""
    if type(season) is not int or not 1900 <= season <= 2100:
        raise ValueError("explicit season required")
    query = [("per_page", 100), ("player_ids[]", _positive(player_id)), ("seasons[]", season)]
    query.extend(("game_ids[]", gid) for gid in _ids(game_ids, 15))
    if cursor is not None:
        query.append(("cursor", _positive(cursor)))
    return _request(sport, Resource.STATS, query)

@dataclass(frozen=True)
class Page:
    rows: tuple[dict, ...]
    next_cursor: int | None

def parse_page(body: bytes) -> Page:
    def reject_constant(_):
        raise ValueError("nonfinite JSON number")
    def unique(pairs):
        result = {}
        for k,v in pairs:
            if k in result:
                raise ValueError("duplicate JSON key")
            result[k] = v
        return result
    obj = json.loads(body, parse_float=Decimal, parse_constant=reject_constant,
                     object_pairs_hook=unique)
    if not isinstance(obj, dict) or not isinstance(obj.get("data"), list):
        raise ValueError("invalid response envelope")
    rows = obj["data"]
    meta = obj.get("meta")
    if len(rows) > 100 or any(not isinstance(r, dict) for r in rows) or not isinstance(meta, dict):
        raise ValueError("invalid page")
    cursor = meta.get("next_cursor")
    if cursor is not None:
        _positive(cursor)
    return Page(tuple(rows), cursor)

def scoped_id(sport: Sport, raw_id: int) -> str:
    if not isinstance(sport, Sport):
        raise ValueError("unsupported sport")
    return f"bdl:{sport.value.lower()}:{_positive(raw_id)}"

def normalize_stats(body: bytes, sport: Sport, player_id: int,
                    completed_game_ids: tuple[int, ...], metric: str, season: int):
    """Return (store-compatible rows, cursor).

    Completed eligible games and season must be independently established
    from the schedule/participation evidence. MLB stats carry game_id only;
    never infer game completion from a stats response. No coverage claim.
    """
    if not isinstance(sport, Sport) or metric not in METRICS[sport]:
        raise ValueError("unsupported metric")
    if type(season) is not int or not 1900 <= season <= 2100:
        raise ValueError("explicit season required")
    allowed = set(_ids(completed_game_ids, 15))
    pid = _positive(player_id)
    page = parse_page(body)
    seen = set()
    out = []
    for row in page.rows:
        player = row.get("player")
        if not isinstance(player, dict) or _positive(player.get("id")) != pid:
            raise ValueError("unexpected player")
        if sport is Sport.MLB:
            gid = _positive(row.get("game_id"))
        else:
            game = row.get("game")
            if (not isinstance(game, dict) or game.get("status_state") != "final"
                    or game.get("season") != season):
                raise ValueError("nonfinal or wrong-season game")
            gid = _positive(game.get("id"))
        if gid not in allowed or gid in seen:
            raise ValueError("unexpected or duplicate game")
        seen.add(gid)
        raw = row.get(metric)
        if raw is None:
            value = None
        elif type(raw) is int or isinstance(raw, Decimal):
            value = Decimal(raw)
            if not value.is_finite():
                raise ValueError("nonfinite statistic")
        else:
            raise ValueError("invalid statistic type")
        out.append((scoped_id(sport,pid), scoped_id(sport,gid), metric, value))
    return out, page.next_cursor
