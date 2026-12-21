"""Operator command for the free-plan Odds API pilot (#101).

The live fetch helpers in ``odds_api_nfl`` refuse to run until a trusted
operator provisions a profile, session, credential binding, quota scope and
pacing scope. This module is that provisioning, done once and the same way
every time, plus a small command line:

    python -m sportsodds.odds_live check  [--db PATH]
    python -m sportsodds.odds_live events --db PATH --pacing-db PATH
    python -m sportsodds.odds_live props  --db PATH --pacing-db PATH --event ID [--event ID ...] --yes
    python -m sportsodds.odds_live window --db PATH --pacing-db PATH [--minutes 30] --yes

``check`` makes no network call. ``events`` calls the events list, which the
provider documents as using no quota (one local unit is still reserved).
``props`` spends free-plan credits (six markets x one region per event), so it
also needs ``--yes``. ``window`` is for a timer: it looks at stored kickoffs
first and makes no call at all unless a game starts within ``--minutes`` and
has no player-prop snapshot recorded in that window yet. The key is read only from the
``SPORTSODDS_SECRET_ODDS_API_KEY`` environment variable of the machine that
runs the command and is never printed, logged or stored.

Free tier only. There is no paid profile, overage or fallback account.
"""
import argparse
import os
import sys
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone

from . import odds_api_nfl as oa
from . import transport
from .credentials import Binding, EnvironmentCredentials
from .ingest import Outcome, _utcnow
from .pacing import RequestPacer
from .session_policy import AccessTier, ConnectionType, Profile, Session
from .history import Sport
from .store import Store, _ts

ENV_NAME = "SPORTSODDS_SECRET_ODDS_API_KEY"
TENANT_ID = "owner"
PROFILE_ID = "odds-api-free"
SESSION_ID = "odds-api-pilot"
CREDENTIAL_REF = "odds-api-key"
QUOTA_SUBJECT = "odds-api-owner"
HEADER = "x-api-key"

# Owner decision 2026-12-15 (docs/ODDS_API_NFL.md): six markets fit the
# 500-credit Starter plan with headroom.
PILOT_MARKETS = ("player_pass_yds", "player_pass_completions", "player_rush_yds",
                 "player_reception_yds", "player_receptions", "player_rush_attempts")
FREE_MONTHLY_LIMIT = 500
MAX_PER_MINUTE = 10  # our own conservative pace; not a provider-published limit


def period(now: datetime) -> str:
    """The local quota period: the UTC calendar month."""
    if now.utcoffset() is None:
        raise ValueError("aware clock required")
    return now.astimezone(timezone.utc).strftime("%Y-%m")


def key_present(environment: Mapping[str, str]) -> bool:
    secret = environment.get(ENV_NAME)
    return bool(secret) and isinstance(secret, str) and len(secret) <= 8192 and all(
        33 <= ord(ch) <= 126 for ch in secret)


def credentials(environment: Mapping[str, str] | None = None) -> EnvironmentCredentials:
    """Bindings for exactly the two pilot operations, host and paths."""
    return EnvironmentCredentials(
        [Binding(TENANT_ID, PROFILE_ID, oa.PROVIDER_ID, CREDENTIAL_REF, op, oa.HOST, path,
                 HEADER, ENV_NAME)
         for op, path in ((oa.EVENTS_OPERATION, oa.EVENTS_PATH),
                          (oa.PROPS_OPERATION, oa.PROPS_PATH))],
        environment)


def provision(store: Store, pacer: RequestPacer, *,
              monthly_limit: int = FREE_MONTHLY_LIMIT,
              max_per_minute: int = MAX_PER_MINUTE) -> None:
    """Idempotently provision the free-tier pilot. Usage already reserved this
    period is kept, so re-running never refills the quota."""
    if type(monthly_limit) is not int or not 0 <= monthly_limit <= FREE_MONTHLY_LIMIT:
        raise ValueError(f"monthly limit must be 0..{FREE_MONTHLY_LIMIT} (free plan only)")
    # terms_verified records the review in docs/ODDS_API_NFL.md (2026-12-07):
    # storing, display, research and derived values are permitted.
    store.save_profile(Profile(PROFILE_ID, TENANT_ID, oa.PROVIDER_ID, ConnectionType.API,
                               AccessTier.FREE, CREDENTIAL_REF, QUOTA_SUBJECT, True, True,
                               frozenset({oa.EVENTS_OPERATION, oa.PROPS_OPERATION})))
    store.save_session(Session(SESSION_ID, TENANT_ID, frozenset({PROFILE_ID}), True))
    store.configure_quota(oa.PROVIDER_ID, QUOTA_SUBJECT, True, True, monthly_limit)
    pacer.configure(oa.PROVIDER_ID, QUOTA_SUBJECT, max_per_minute)


DEFAULT_WINDOW_MINUTES = 30   # the qualification gate wants a line under 30 minutes old


def games_starting(store: Store, now: datetime, minutes: int) -> list[tuple[str, datetime]]:
    """Stored NFL games with a kickoff in (now, now + minutes], by kickoff."""
    rows = store.db.execute(
        "SELECT game_id, scheduled_at FROM games WHERE sport = ? AND scheduled_at > ? "
        "AND scheduled_at <= ? ORDER BY scheduled_at, game_id",
        (Sport.NFL.value, _ts(now), _ts(now + timedelta(minutes=minutes)))).fetchall()
    return [(gid, datetime.fromisoformat(at)) for gid, at in rows]


def props_recorded_since(store: Store, since: datetime) -> set[str]:
    """Event IDs with a recorded player-prop dispatch for this pilot since ``since``."""
    prefix = f"https://{oa.HOST}/v4/sports/{oa.SPORT_KEY}/events/"
    rows = store.db.execute(
        "SELECT url FROM dispatch_log WHERE profile_id = ? AND outcome = ? AND logged_at >= ? "
        "AND substr(url, 1, ?) = ?",
        (PROFILE_ID, Outcome.RECORDED.value, _ts(since), len(prefix), prefix)).fetchall()
    return {url[len(prefix):].split("/", 1)[0] for (url,) in rows if "/odds?" in url}


def _usage(store: Store, when: str, limit: int) -> str:
    used = store.used(oa.PROVIDER_ID, QUOTA_SUBJECT, when)
    return f"local quota {when}: {used} used, {max(0, limit - used)} left of {limit}"


def _window(store, pacer, creds, now, when, minutes, get, clock, say) -> bool:
    """One timer tick. Returns True when a provider call failed."""
    games = games_starting(store, now, minutes)
    since = now - timedelta(minutes=minutes)
    done = props_recorded_since(store, since)
    if not games:
        say(f"window: no stored NFL kickoff in the next {minutes} minutes; nothing called")
        return False
    if len(done) >= len(games):
        say(f"window: {len(games)} game(s) starting soon already have lines; nothing called")
        return False
    result, match = oa.fetch_events(store, SESSION_ID, PROFILE_ID, when,
                                    credentials=creds, pacer=pacer, get=get, clock=clock)
    say(f"events: {result.outcome.value} {result.detail}".rstrip())
    if result.outcome is not Outcome.RECORDED or match is None:
        return True
    wanted = {gid for gid, _ in games}
    todo = [(eid, gid) for eid, gid, _ in match.matched if gid in wanted and eid not in done]
    missing = wanted - {gid for _, gid, _ in match.matched}
    if missing:
        say(f"window: {len(missing)} game(s) starting soon have no Odds API event yet")
    failed = False
    for event_id, game_id in todo:
        result, imp = oa.fetch_props(store, SESSION_ID, PROFILE_ID, when, event_id,
                                     PILOT_MARKETS, credentials=creds, pacer=pacer,
                                     get=get, clock=clock)
        line = f"{game_id}: {result.outcome.value} {result.detail}".rstrip()
        if imp is not None:
            line += (f"; lines {imp.recorded}, no consensus {len(imp.no_consensus)}, "
                     f"unmatched players {len(imp.unmatched_players)}")
        say(line)
        failed |= result.outcome is not Outcome.RECORDED
    if not todo:
        say("window: nothing new to fetch")
    return failed


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m sportsodds.odds_live", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="no network: key present? free-plan budget")
    check.add_argument("--db", help="research SQLite file, to show local quota used")
    check.add_argument("--games", type=int, default=71, help="games to budget (default 71)")
    for name, help_text in (("events", "zero-cost events list, mapped to stored games"),
                            ("props", "player props for chosen events (spends credits)"),
                            ("window", "for a timer: props for games starting soon")):
        c = sub.add_parser(name, help=help_text)
        c.add_argument("--db", required=True, help="research SQLite file (SPORTSODDS_MOBILE_DB)")
        c.add_argument("--pacing-db", required=True, help="central pacing SQLite file")
        c.add_argument("--monthly-limit", type=int, default=FREE_MONTHLY_LIMIT)
        if name == "props":
            c.add_argument("--event", action="append", required=True, dest="events",
                           help="Odds API event ID from the events command; repeatable")
        if name == "window":
            c.add_argument("--minutes", type=int, default=DEFAULT_WINDOW_MINUTES,
                           help="look this far ahead for kickoffs (1-120, default 30)")
        if name in ("props", "window"):
            c.add_argument("--yes", action="store_true",
                           help="confirm spending up to 6 free credits per event")
    return p


def main(argv: list[str] | None = None, *, environment: Mapping[str, str] | None = None,
         get: Callable[[transport.Request], transport.Response] = transport.get,
         clock: Callable[[], datetime] = _utcnow, out=None) -> int:
    env = os.environ if environment is None else environment
    out = out or sys.stdout
    args = _parser().parse_args(argv)
    say = lambda line: print(line, file=out)  # noqa: E731
    present = key_present(env)
    say(f"{ENV_NAME}: {'set' if present else 'not set'}")
    now = clock()
    when = period(now)

    if args.command == "check":
        plan = oa.plan_free_pilot(PILOT_MARKETS, games=args.games, discovery_calls=args.games,
                                  retry_attempts=0, remaining_units=FREE_MONTHLY_LIMIT)
        say(f"pilot markets: {', '.join(PILOT_MARKETS)}")
        say(f"{args.games} games: up to {plan.scheduled_units} units "
            f"({plan.units_per_snapshot} per game + 1 per events call); fits: {plan.fits}")
        if args.db:
            store = Store(args.db)
            try:
                say(_usage(store, when, FREE_MONTHLY_LIMIT))
            finally:
                store.close()
        return 0 if present else 2

    if not present:
        say("refused: add the key to this environment first (see docs/ODDS_API_NFL.md)")
        return 2
    if args.command == "props":
        units = oa.props_units(PILOT_MARKETS) * len(args.events)
        if not args.yes:
            say(f"refused: this would reserve up to {units} free credits; re-run with --yes")
            return 2
    if args.command == "window":
        if not 1 <= args.minutes <= 120:
            say("refused: --minutes must be 1-120")
            return 2
        if not args.yes:
            say("refused: this may reserve up to 6 free credits per game; re-run with --yes")
            return 2

    store, pacer = Store(args.db), RequestPacer(args.pacing_db)
    try:
        provision(store, pacer, monthly_limit=args.monthly_limit)
        creds = credentials(env)
        failed = False
        if args.command == "events":
            result, match = oa.fetch_events(store, SESSION_ID, PROFILE_ID, when,
                                            credentials=creds, pacer=pacer, get=get, clock=clock)
            say(f"events: {result.outcome.value} {result.detail}".rstrip())
            failed = result.outcome is not Outcome.RECORDED
            if match is not None:
                say(f"matched {len(match.matched)}, unmatched {len(match.unmatched)}, "
                    f"quarantined {len(match.quarantined)}")
                for event_id, game_id, kickoff in match.matched:
                    say(f"  {event_id}  {game_id}  {kickoff.isoformat()}")
        elif args.command == "window":
            failed = _window(store, pacer, creds, now, when, args.minutes, get, clock, say)
        else:
            for event_id in args.events:
                result, imp = oa.fetch_props(store, SESSION_ID, PROFILE_ID, when, event_id,
                                             PILOT_MARKETS, credentials=creds, pacer=pacer,
                                             get=get, clock=clock)
                line = f"{event_id}: {result.outcome.value} {result.detail}".rstrip()
                if imp is not None:
                    line += (f"; lines {imp.recorded}, no consensus {len(imp.no_consensus)}, "
                             f"unmatched players {len(imp.unmatched_players)}")
                say(line)
                failed |= result.outcome is not Outcome.RECORDED
        say(_usage(store, when, args.monthly_limit))
        return 1 if failed else 0
    finally:
        pacer.close()
        store.close()


if __name__ == "__main__":
    sys.exit(main())
