"""Admission-gated import of NFL player-prop lines from The Odds API (issue #97).

Source: The Odds API v4 event-odds response
(``GET /v4/sports/americanfootball_nfl/events/{eventId}/odds``), saved as one
JSON document and admitted like the nflverse files. Format from the official
v4 docs and market list; the provider's terms permit storing and deriving
values but not redistributing the raw feed.

Owner decision #97 ("the most accurate lines we can access"): no single book
is verifiably most accurate, so the recorded line is the consensus, the point
offered by the most bookmakers in the snapshot. A tie between points is not
recorded. Within one bookmaker, a player's market counts only when it has
exactly one Over and one Under at the same point.

Mapping is exact, never fuzzy: the event's team names must be in ``TEAMS``
(nflverse ``teams_colors_logos.csv`` names for the current codes) and match
one stored nflverse game with the same home and away teams whose kickoff is
within ``KICKOFF_TOLERANCE`` of ``commence_time`` (the docs say it can differ
from the official start). Each outcome's ``description`` must equal, after
NFKC, casefold and whitespace collapsing, the name of exactly one player on
that game's pre-game nflverse roster known at acquisition; anything else is
quarantined. Lines are pre-game evidence recorded at the acquisition time.
"""
import json
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal

from . import transport
from .artifacts import ArtifactAdmission
from .ingest import Outcome, Result, _dispatch, _utcnow
from .providers import Kind
from .session_policy import AccessTier, Result as Access
from .history import Sport
from .nflverse_schedule import team_id as scoped_team_id
from .nflverse_stats import PROVIDER_ID as NFLVERSE_PROVIDER
from .store import ODDS_API_PROVIDER_ID, _ts

SOURCE_ID = "the-odds-api-event-odds"
PURPOSE = "nfl-player-prop-lines"
PROVIDER_ID = ODDS_API_PROVIDER_ID
SPORT_KEY = "americanfootball_nfl"
MAX_BYTES = 4 * 1024 * 1024
KICKOFF_TOLERANCE = timedelta(hours=12)
ROSTER_SOURCE_PREFIX = "nflverse-weekly-rosters:"

# The Odds API market key -> nflverse_stats metric. ``targets`` has no market.
MARKETS = {
    "player_pass_attempts": "attempts",
    "player_pass_completions": "completions",
    "player_pass_interceptions": "passing_interceptions",
    "player_pass_tds": "passing_tds",
    "player_pass_yds": "passing_yards",
    "player_receptions": "receptions",
    "player_reception_tds": "receiving_tds",
    "player_reception_yds": "receiving_yards",
    "player_rush_attempts": "carries",
    "player_rush_tds": "rushing_tds",
    "player_rush_yds": "rushing_yards",
}

# Full names from nflverse teams_colors_logos.csv for the 32 codes used by
# the 2025-2026 nflverse schedules.
TEAMS = {
    "Arizona Cardinals": "ARI", "Atlanta Falcons": "ATL", "Baltimore Ravens": "BAL",
    "Buffalo Bills": "BUF", "Carolina Panthers": "CAR", "Chicago Bears": "CHI",
    "Cincinnati Bengals": "CIN", "Cleveland Browns": "CLE", "Dallas Cowboys": "DAL",
    "Denver Broncos": "DEN", "Detroit Lions": "DET", "Green Bay Packers": "GB",
    "Houston Texans": "HOU", "Indianapolis Colts": "IND", "Jacksonville Jaguars": "JAX",
    "Kansas City Chiefs": "KC", "Los Angeles Rams": "LA", "Los Angeles Chargers": "LAC",
    "Las Vegas Raiders": "LV", "Miami Dolphins": "MIA", "Minnesota Vikings": "MIN",
    "New England Patriots": "NE", "New Orleans Saints": "NO", "New York Giants": "NYG",
    "New York Jets": "NYJ", "Philadelphia Eagles": "PHI", "Pittsburgh Steelers": "PIT",
    "Seattle Seahawks": "SEA", "San Francisco 49ers": "SF", "Tampa Bay Buccaneers": "TB",
    "Tennessee Titans": "TEN", "Washington Commanders": "WAS",
}

_KEY = re.compile(r"[a-z0-9_]{1,64}")


class OddsRejected(ValueError):
    """The whole response or import was refused."""


def normalize_name(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def _time(value, field: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z") or len(value) > 30:
        raise OddsRejected(f"{field}: expected an ISO 8601 UTC time")
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        raise OddsRejected(f"{field}: expected an ISO 8601 UTC time") from None
    return t


def _text(value, field: str, limit: int = 128) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(
            ord(c) < 32 for c in value):
        raise OddsRejected(f"invalid {field}")
    return value


@dataclass(frozen=True)
class ParsedOdds:
    event_id: str
    commence_time: datetime
    home_team: str                                   # nflverse code
    away_team: str
    # (market key, player name as given) -> {bookmaker key: point}
    offers: dict
    offer_times: dict                                # (market, player) -> bookmaker -> provider time
    last_update: datetime | None                     # latest market last_update
    skipped_markets: tuple[tuple[str, int], ...]     # unmapped market keys, sorted
    quarantined: tuple[tuple[str, str, str], ...]    # (bookmaker, market, reason)


def parse_event_odds(body: bytes) -> ParsedOdds:
    if type(body) is not bytes or not 1 <= len(body) <= MAX_BYTES:
        raise OddsRejected("body must be 1 byte to 4 MiB")
    try:
        doc = json.loads(body.decode("utf-8"), parse_float=Decimal, parse_int=Decimal)
    except (UnicodeDecodeError, ValueError):
        raise OddsRejected("not UTF-8 JSON") from None
    if not isinstance(doc, dict):
        raise OddsRejected("expected one event object")
    if doc.get("sport_key") != SPORT_KEY:
        raise OddsRejected("not an NFL event")
    event_id = doc.get("id")
    if not isinstance(event_id, str) or not _KEY.fullmatch(event_id):
        raise OddsRejected("invalid event id")
    commence = _time(doc.get("commence_time"), "commence_time")
    teams = []
    for side in ("home_team", "away_team"):
        name = doc.get(side)
        if name not in TEAMS:
            raise OddsRejected(f"{side}: unknown team name")
        teams.append(TEAMS[name])
    if teams[0] == teams[1]:
        raise OddsRejected("home and away teams are the same")
    books = doc.get("bookmakers")
    if not isinstance(books, list):
        raise OddsRejected("bookmakers must be a list")
    offers, offer_times = defaultdict(dict), defaultdict(dict)
    skipped, quarantined, latest, seen_books = Counter(), [], None, set()
    for book in books:
        if not isinstance(book, dict) or not isinstance(book.get("key"), str) or not _KEY.fullmatch(book["key"]):
            raise OddsRejected("invalid bookmaker")
        bkey = book["key"]
        if bkey in seen_books:
            raise OddsRejected(f"duplicate bookmaker {bkey}")
        seen_books.add(bkey)
        markets = book.get("markets")
        if not isinstance(markets, list):
            raise OddsRejected(f"{bkey}: markets must be a list")
        seen_markets = set()
        for market in markets:
            if not isinstance(market, dict) or not isinstance(market.get("key"), str) \
                    or not _KEY.fullmatch(market["key"]):
                raise OddsRejected(f"{bkey}: invalid market")
            mkey = market["key"]
            if mkey in seen_markets:
                raise OddsRejected(f"{bkey}: duplicate market {mkey}")
            seen_markets.add(mkey)
            updated = _time(market.get("last_update"), f"{bkey} {mkey} last_update")
            latest = updated if latest is None or updated > latest else latest
            if mkey not in MARKETS:
                skipped[mkey] += 1
                continue
            outcomes = market.get("outcomes")
            if not isinstance(outcomes, list):
                raise OddsRejected(f"{bkey} {mkey}: outcomes must be a list")
            sides = defaultdict(list)   # player -> [(side, point)]
            for o in outcomes:
                if not isinstance(o, dict) or o.get("name") not in ("Over", "Under"):
                    raise OddsRejected(f"{bkey} {mkey}: outcome is not Over/Under")
                player = _text(o.get("description"), "player description")
                point = o.get("point")
                if not isinstance(point, Decimal) or not point.is_finite() or point < 0:
                    raise OddsRejected(f"{bkey} {mkey}: invalid point")
                if not isinstance(o.get("price"), Decimal):
                    raise OddsRejected(f"{bkey} {mkey}: invalid price")
                sides[player].append((o["name"], point))
            for player, got in sides.items():
                if len(got) != 2 or {s for s, _ in got} != {"Over", "Under"} \
                        or got[0][1] != got[1][1]:
                    quarantined.append((bkey, mkey, f"{player}: not one Over/Under pair at one point"))
                    continue
                offers[(mkey, player)][bkey] = got[0][1]
                offer_times[(mkey, player)][bkey] = updated
    return ParsedOdds(event_id, commence, teams[0], teams[1], dict(offers), dict(offer_times), latest,
                      tuple(sorted(skipped.items())), tuple(quarantined))


def consensus(points: dict) -> Decimal | None:
    """The point offered by the most bookmakers; None on a tie."""
    ranked = Counter(points.values()).most_common()
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None
    return ranked[0][0]


@dataclass(frozen=True)
class OddsImport:
    grant_id: str
    audit_id: int
    game_id: str
    fetch_id: int | None          # None when no line was recordable
    recorded: int                 # (player, metric) lines recorded
    no_consensus: tuple[tuple[str, str], ...]        # (player name, market), sorted
    unmatched_players: tuple[str, ...]               # names not exactly one roster player
    skipped_markets: tuple[tuple[str, int], ...]
    quarantined: tuple[tuple[str, str, str], ...]


def _match_game(db, home: str, away: str, commence: datetime):
    """(game_id, kickoff) of the one stored nflverse game with these home and
    away codes and a kickoff within KICKOFF_TOLERANCE of ``commence``; else None."""
    lo, hi = commence - KICKOFF_TOLERANCE, commence + KICKOFF_TOLERANCE
    games = [(gid, datetime.fromisoformat(at)) for gid, at in db.execute(
        "SELECT game_id, scheduled_at FROM games WHERE sport = ? AND home_team_id = ? "
        "AND away_team_id = ?", (Sport.NFL.value, scoped_team_id(home), scoped_team_id(away)))]
    games = [g for g in games if lo <= g[1] <= hi]
    return games[0] if len(games) == 1 else None


def _roster_names(db, game_id: str, known_by: str) -> dict:
    """normalized name -> [player_id] for the game's latest nflverse roster known by then."""
    rows = db.execute(
        "SELECT p.player_id, p.team_id FROM participations p JOIN fetches f USING (fetch_id) "
        "WHERE p.game_id = ? AND f.provider_id = ? AND substr(f.source_ref, 1, ?) = ? "
        "AND f.retrieved_at <= ? ORDER BY f.retrieved_at, f.fetch_id",
        (game_id, NFLVERSE_PROVIDER, len(ROSTER_SOURCE_PREFIX), ROSTER_SOURCE_PREFIX,
         known_by)).fetchall()
    latest = {}
    for pid, team in rows:
        latest[pid] = team
    names = defaultdict(list)
    for pid in latest:
        (name,) = db.execute("SELECT name FROM players WHERE player_id = ?", (pid,)).fetchone()
        names[normalize_name(name)].append(pid)
    return names


def record_event_odds(store, body: bytes, acquired_at: datetime, source_ref: str) -> OddsImport:
    """Parse one event-odds response known at ``acquired_at`` and record its
    consensus lines under ``source_ref``. All or nothing; shared by the
    admitted-file path and live fetch. ``grant_id`` and
    ``audit_id`` in the result are left empty and 0."""
    if acquired_at.utcoffset() is None or not source_ref:
        raise OddsRejected("aware acquisition time and source_ref required")
    parsed = parse_event_odds(body)
    if parsed.last_update is not None and parsed.last_update > acquired_at:
        raise OddsRejected("market updated after acquisition")
    with store._tx():
        db = store.db
        if db.execute("SELECT 1 FROM fetches WHERE provider_id = ? AND source_ref = ?",
                      (PROVIDER_ID, source_ref)).fetchone():
            raise OddsRejected("snapshot already imported")
        game = _match_game(db, parsed.home_team, parsed.away_team, parsed.commence_time)
        if game is None:
            raise OddsRejected("no unique stored game for the event")
        game_id, kickoff = game
        if kickoff <= acquired_at or parsed.commence_time <= acquired_at:
            raise OddsRejected("game had started by acquisition; lines are pre-game only")
        roster = _roster_names(db, game_id, _ts(acquired_at))
        lines, names, tied, unmatched = {}, defaultdict(set), [], set()
        for (mkey, name), points in sorted(parsed.offers.items()):
            ids = roster.get(normalize_name(name), [])
            if len(ids) != 1:
                unmatched.add(name)
                continue
            names[ids[0]].add(name)
            line = consensus(points)
            if line is None:
                tied.append((name, mkey))
                continue
            # All votes affect the consensus, even those at a losing point.
            # A new response or unrelated market must not refresh an old vote.
            observed = min(parsed.offer_times[(mkey, name)].values())
            lines[(ids[0], MARKETS[mkey])] = (line, observed)
        for pid, given in names.items():
            if len(given) > 1:   # two spellings resolved to one player: refuse both
                unmatched.update(given)
                lines = {k: v for k, v in lines.items() if k[0] != pid}
        rows = [(pid, game_id, metric, line)
                for (pid, metric), (line, _) in sorted(lines.items())]
        observed_at = {(pid, game_id, metric): observed
                       for (pid, metric), (_, observed) in lines.items()}
        fetch_id = store.record_lines(PROVIDER_ID, source_ref, acquired_at, rows,
                                      observed_at=observed_at) if rows else None
    return OddsImport("", 0, game_id, fetch_id, len(rows), tuple(tied),
                      tuple(sorted(unmatched)), parsed.skipped_markets, parsed.quarantined)


def import_event_odds(admission: ArtifactAdmission, store, tenant_id: str, session_id: str,
                      grant_id: str, body: bytes, *, as_of: datetime) -> OddsImport:
    """Admit a saved response, then record it at the grant's acquisition time."""
    result = admission.admit(tenant_id, session_id, grant_id, PURPOSE, body, as_of=as_of)
    if not result.allowed or result.grant is None or result.body is None:
        raise OddsRejected(f"admission refused: {result.reason}")
    g = result.grant
    if g.source_id != SOURCE_ID:
        raise OddsRejected("unexpected source")
    source_ref = f"{g.source_id}:{g.revision}:{g.asset_id}:{g.grant_id}"
    r = record_event_odds(store, result.body, g.acquired_at, source_ref)
    return replace(r, grant_id=g.grant_id, audit_id=result.audit_id)


@dataclass(frozen=True)
class EventRef:
    event_id: str
    commence_time: datetime
    home_team: str            # nflverse code
    away_team: str


@dataclass(frozen=True)
class EventMatch:
    matched: tuple[tuple[str, str, datetime], ...]   # (event_id, game_id, kickoff), by kickoff
    unmatched: tuple[str, ...]                        # event IDs with no unique stored game
    quarantined: tuple[tuple[str, str], ...]          # (event_id, reason) from parsing


def parse_events(body: bytes) -> tuple[tuple[EventRef, ...], tuple[tuple[str, str], ...]]:
    """Parse ``GET /v4/sports/americanfootball_nfl/events`` (documented as using
    no quota). Malformed structure rejects the whole response; an event whose
    team names are not in ``TEAMS`` is quarantined, not guessed."""
    if type(body) is not bytes or not 1 <= len(body) <= MAX_BYTES:
        raise OddsRejected("body must be 1 byte to 4 MiB")
    try:
        doc = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise OddsRejected("not UTF-8 JSON") from None
    if not isinstance(doc, list):
        raise OddsRejected("expected a list of events")
    events, quarantined, seen = [], [], set()
    for item in doc:
        if not isinstance(item, dict) or item.get("sport_key") != SPORT_KEY:
            raise OddsRejected("not an NFL event")
        event_id = item.get("id")
        if not isinstance(event_id, str) or not _KEY.fullmatch(event_id) or event_id in seen:
            raise OddsRejected("invalid or duplicate event id")
        seen.add(event_id)
        commence = _time(item.get("commence_time"), "commence_time")
        home, away = item.get("home_team"), item.get("away_team")
        if home not in TEAMS or away not in TEAMS or home == away:
            quarantined.append((event_id, "unknown or identical team names"))
            continue
        events.append(EventRef(event_id, commence, TEAMS[home], TEAMS[away]))
    return tuple(events), tuple(quarantined)


def match_events(store, body: bytes) -> EventMatch:
    """Map an events list to stored nflverse games (read-only). Used to pick
    which event IDs an event-odds fetch should request."""
    events, quarantined = parse_events(body)
    matched, unmatched = [], []
    for e in events:
        game = _match_game(store.db, e.home_team, e.away_team, e.commence_time)
        if game is None:
            unmatched.append(e.event_id)
        else:
            matched.append((e.event_id, *game))
    ids = [m[1] for m in matched]
    if len(set(ids)) != len(ids):
        raise OddsRejected("two events map to one stored game")
    return EventMatch(tuple(sorted(matched, key=lambda m: (m[2], m[0]))), tuple(unmatched),
                      quarantined)


# --- Live fetch (issue #101) ------------------------------------------------
# Requests are built here from typed inputs only; the shared dispatch gate
# (session/profile access, provider preflight, credentials bound to the exact
# host and path, pacing, atomic quota reservation) decides whether one runs.
HOST = "api.the-odds-api.com"
EVENTS_OPERATION = "odds.nfl.events"
PROPS_OPERATION = "odds.nfl.player_props"
EVENTS_PATH = f"/v4/sports/{SPORT_KEY}/events"
PROPS_PATH = f"/v4/sports/{SPORT_KEY}/events/{{id}}/odds"   # credential binding path
REGIONS = ("us",)
EVENTS_RESERVATION_UNITS = 1  # local reservation, even though the provider does not charge
_EVENT_ID = re.compile(r"[a-z0-9]{1,64}")


def events_request() -> transport.Request:
    """No-cost events list (per the docs); reserved as 1 unit, conservatively."""
    return transport.Request(f"https://{HOST}{EVENTS_PATH}?dateFormat=iso",
                             frozenset({HOST}), max_bytes=MAX_BYTES)


def _validate_markets(markets: tuple[str, ...]) -> None:
    if (not isinstance(markets, tuple) or not markets
            or any(not isinstance(m, str) or m not in MARKETS for m in markets)
            or len(set(markets)) != len(markets)):
        raise ValueError("markets must be distinct mapped market keys")


def props_request(event_id: str, markets: tuple[str, ...]) -> transport.Request:
    if not isinstance(event_id, str) or not _EVENT_ID.fullmatch(event_id):
        raise ValueError("invalid event id")
    _validate_markets(markets)
    query = (f"regions={','.join(REGIONS)}&markets={','.join(markets)}"
             "&oddsFormat=american&dateFormat=iso")
    return transport.Request(f"https://{HOST}/v4/sports/{SPORT_KEY}/events/{event_id}/odds?{query}",
                             frozenset({HOST}), max_bytes=MAX_BYTES)


def props_units(markets: tuple[str, ...]) -> int:
    """Documented cost: unique markets returned x regions. Reserved as the
    upper bound (every requested market returned)."""
    return len(markets) * len(REGIONS)


@dataclass(frozen=True)
class FreePilotBudget:
    units_per_snapshot: int
    discovery_units: int
    retry_units: int
    scheduled_units: int
    headroom_units: int
    max_games: int

    @property
    def fits(self) -> bool:
        return self.headroom_units >= 0


def plan_free_pilot(markets: tuple[str, ...], *, games: int, discovery_calls: int,
                    retry_attempts: int, remaining_units: int,
                    holdback_units: int = 0) -> FreePilotBudget:
    """Calculate a local reservation bound, without fetching or reserving.

    Budget one snapshot per requested game and each additional retry at the
    full requested-market rate. The caller supplies remaining quota for
    the same account and period, using the lower remaining balance if
    local and provider quotas differ. Holdback is unavailable to the pilot.
    """
    _validate_markets(markets)
    for n in (games, discovery_calls, retry_attempts, remaining_units, holdback_units):
        if type(n) is not int or n < 0:
            raise ValueError("budget inputs must be non-negative integers")
    rate = props_units(markets)
    discovery = discovery_calls * EVENTS_RESERVATION_UNITS
    retries = retry_attempts * rate
    scheduled = games * rate + discovery + retries
    available = remaining_units - holdback_units
    return FreePilotBudget(rate, discovery, retries, scheduled, available - scheduled,
                           max(0, available - discovery - retries) // rate)


def _checked_profile(store, profile_id):
    profile = store.load_profile(profile_id)
    if profile is None or profile.provider_id != PROVIDER_ID or profile.tier is not AccessTier.FREE:
        return None
    return profile


def fetch_events(store, session_id: str, profile_id: str, period: str, *, credentials, pacer,
                 get=transport.get, clock=_utcnow):
    """Fetch the events list and map it to stored games. Returns
    (dispatch Result, EventMatch or None). Free-tier profiles only."""
    profile = _checked_profile(store, profile_id)
    if profile is None:
        return Result(Outcome.ACCESS_DENIED, Access.DENIED), None
    found = {}

    def persist(body, retrieved_at, source_ref, provider_id):
        if provider_id != PROVIDER_ID:
            raise ValueError("provider mismatch")
        found["match"] = match_events(store, body)
        return None, len(found["match"].matched)

    result = _dispatch(store, session_id, profile_id, EVENTS_OPERATION, Kind.PROJECTIONS, period,
                       EVENTS_RESERVATION_UNITS, events_request(), persist,
                       credentials=credentials, pacer=pacer,
                       expected_profile=profile, get=get, clock=clock)
    return result, found.get("match")


def fetch_props(store, session_id: str, profile_id: str, period: str, event_id: str,
                markets: tuple[str, ...], *, credentials, pacer, get=transport.get, clock=_utcnow):
    """Fetch one event's player props and record consensus lines at the
    retrieval time. Returns (dispatch Result, OddsImport or None)."""
    profile = _checked_profile(store, profile_id)
    if profile is None:
        return Result(Outcome.ACCESS_DENIED, Access.DENIED), None
    request = props_request(event_id, markets)
    found = {}

    def persist(body, retrieved_at, source_ref, provider_id):
        if provider_id != PROVIDER_ID:
            raise ValueError("provider mismatch")
        parsed = parse_event_odds(body)
        if parsed.event_id != event_id:
            raise ValueError("response is for another event")
        found["import"] = record_event_odds(store, body, retrieved_at, source_ref)
        return found["import"].fetch_id, found["import"].recorded

    result = _dispatch(store, session_id, profile_id, PROPS_OPERATION, Kind.PROJECTIONS, period,
                       props_units(markets), request, persist, credentials=credentials,
                       pacer=pacer, expected_profile=profile, get=get, clock=clock)
    return result, found.get("import")
