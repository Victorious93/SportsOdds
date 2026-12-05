"""Offline import of trusted BALLDONTLIE reference responses.

No fetching, account authorization or claim of full coverage. One response
page is atomic. Identity and schedule conflicts require explicit review.
"""
import json
from dataclasses import dataclass
from datetime import datetime
from .balldontlie import Resource, parse_page, reference_request, scoped_id
from .history import Sport
from .store import Store, _ts

@dataclass(frozen=True)
class ReferencePage:
    fetch_id: int
    count: int
    next_cursor: int | None

def _name(value):
    if (not isinstance(value,str) or not value.strip() or len(value)>256
            or any(ord(c)<32 or ord(c)==127 for c in value)):
        raise ValueError("invalid entity name")
    return value.strip()

def _teams_page(body):
    # Teams endpoints return an unpaginated data array without meta.
    def unique(pairs):
        out={}
        for k,v in pairs:
            if k in out:
                raise ValueError("duplicate JSON key")
            out[k]=v
        return out
    def bad(_):
        raise ValueError("nonfinite JSON")
    obj=json.loads(body,object_pairs_hook=unique,parse_constant=bad)
    if not isinstance(obj,dict) or not isinstance(obj.get("data"),list):
        raise ValueError("invalid team response")
    rows=obj["data"]
    if len(rows)>100 or any(not isinstance(row,dict) for row in rows):
        raise ValueError("invalid team page")
    if "meta" in obj:
        if not isinstance(obj["meta"],dict) or obj["meta"].get("next_cursor") is not None:
            raise ValueError("unexpected team pagination")
    return rows

def _team(sport,row):
    if not isinstance(row,dict):
        raise ValueError("missing team")
    return (scoped_id(sport,row.get("id")),sport.value,
            _name(row.get("display_name" if sport is Sport.MLB else "full_name")))

def _player(sport,row):
    return (scoped_id(sport,row.get("id")),sport.value,
            _name(_name(row.get("first_name"))+" "+_name(row.get("last_name"))))

def _game(sport,row,season):
    if type(row.get("season")) is not int or row["season"]!=season:
        raise ValueError("unexpected season")
    raw=row.get("datetime" if sport is Sport.NBA else "date")
    if not isinstance(raw,str):
        raise ValueError("missing scheduled timestamp")
    at=_ts(datetime.fromisoformat(raw.replace("Z","+00:00")))
    home=_team(sport,row.get("home_team"))
    away=_team(sport,row.get("away_team" if sport is Sport.MLB else "visitor_team"))
    if home[0]==away[0]:
        raise ValueError("identical game teams")
    status=row.get("status_state")
    if not isinstance(status,str) or not status or len(status)>80 or any(ord(c)<32 for c in status):
        raise ValueError("missing game lifecycle status")
    game=(scoped_id(sport,row.get("id")),sport.value,str(season),at,home[0],away[0])
    return game,home,away,status

def _insert_unchanged(db, table, key, values):
    # Table and column identifiers are internal constants, not client input.
    existing=db.execute(f"SELECT * FROM {table} WHERE {key}=?",(values[0],)).fetchone()
    if existing is None:
        db.execute(f"INSERT INTO {table} VALUES ({','.join('?' for _ in values)})",values)
    elif existing!=values:
        raise ValueError("reference conflict requires review")

def import_page(store: Store, sport: Sport, resource: Resource, body: bytes,
                retrieved_at: datetime, *, season: int | None=None,
                cursor: int | None=None, on_commit=None) -> ReferencePage:
    """Import one page received by a trusted, authorized upstream fetcher.

    Source URL is derived from the typed request. A page is not a complete
    season or verified participation log. Lifecycle status is retained with
    its fetch; it is not an eligibility decision.
    """
    req=reference_request(sport,resource,season=season,cursor=cursor)
    if not isinstance(body,bytes) or len(body)>8*1024*1024:
        raise ValueError("invalid response size")
    if resource is Resource.TEAMS:
        raw,next_cursor=_teams_page(body),None
    else:
        page=parse_page(body)
        raw,next_cursor=page.rows,page.next_cursor
    if next_cursor is not None and (next_cursor==cursor or not raw):
        raise ValueError("nonprogressing page")
    at=_ts(retrieved_at)
    records=[]
    seen=set()
    for row in raw:
        if resource is Resource.TEAMS:
            entity,extras,status=_team(sport,row),(),None
        elif resource is Resource.PLAYERS:
            entity,extras,status=_player(sport,row),(),None
        else:
            entity,home,away,status=_game(sport,row,season)
            extras=(home,away)
        if entity[0] in seen:
            raise ValueError("duplicate reference ID")
        seen.add(entity[0])
        records.append((entity,extras,status))

    table,key={Resource.TEAMS:("teams","team_id"),Resource.PLAYERS:("players","player_id"),
               Resource.GAMES:("games","game_id")}[resource]
    db=store.db
    with store._tx():
        db.execute("""CREATE TABLE IF NOT EXISTS bdl_reference_records (
            fetch_id INTEGER NOT NULL REFERENCES fetches(fetch_id),
            resource TEXT NOT NULL, entity_id TEXT NOT NULL, status_state TEXT,
            PRIMARY KEY(fetch_id,resource,entity_id))""")
        for action in ("UPDATE","DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS bdl_reference_no_{action.lower()}
                BEFORE {action} ON bdl_reference_records BEGIN
                SELECT RAISE(ABORT,'reference evidence is immutable'); END""")
        fid=db.execute("INSERT INTO fetches(provider_id,source_ref,retrieved_at) VALUES (?,?,?)",
                       ("balldontlie",req.url,at)).lastrowid
        for entity,extras,status in records:
            for team in extras:
                _insert_unchanged(db,"teams","team_id",team)
                db.execute("INSERT OR IGNORE INTO bdl_reference_records VALUES (?,?,?,?)",
                           (fid,Resource.TEAMS.value,team[0],None))
            _insert_unchanged(db,table,key,entity)
            db.execute("INSERT INTO bdl_reference_records VALUES (?,?,?,?)",
                       (fid,resource.value,entity[0],status))
        result = ReferencePage(fid,len(records),next_cursor)
        if on_commit is not None:
            on_commit(result)
    return result
