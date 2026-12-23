"""Operator command: refresh the stored NFL schedule and weekly rosters.

Live Odds API events and player names match only games and players already
in the research store (docs/ODDS_API_NFL.md), so this downloads the two
owner-approved nflverse release assets (decision #82, CC BY 4.0), approves
each snapshot by its SHA-256 as the operator, admits it through the normal
``ArtifactAdmission`` gate and imports it with the existing importers:

    python -m sportsodds.nflverse_refresh --db PATH [--season YEAR]

No key is needed and nothing is paid. Each run is a new snapshot at a new
acquisition time, so rosters become known only from the time they were
downloaded. A moved kickoff for a game not yet played (NFL flex scheduling)
updates the stored game and is recorded in ``nflverse_reschedules``. Any other
disagreement with stored games is refused as a whole by ``store_schedule``;
the command reports that and still imports rosters against the stored games.
"""
import argparse
import gzip
import hashlib
import io
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from . import nflverse_rosters as nr
from . import nflverse_schedule as ns
from . import transport
from .artifacts import ArtifactAdmission, ArtifactGrant
from .session_policy import Session
from .store import Store

RELEASE_HOST = "github.com"
RELEASE_PATH = "/nflverse/nflverse-data/releases/download"
# GitHub serves release downloads by one redirect to a signed asset URL.
ASSET_HOSTS = frozenset({"release-assets.githubusercontent.com", "objects.githubusercontent.com"})
SCHEDULE = ("schedules", "games.csv.gz")
TENANT_ID = "owner"
SESSION_ID = "nflverse-refresh"
REVIEWER = "nflverse-refresh"
LICENSE = "CC-BY-4.0"
REVIEW_REF = "owner decision #82: nflverse-data release assets, CC BY 4.0"
_NAME = re.compile(r"[a-z0-9_]{1,64}(?:\.csv\.gz)?")

Download = Callable[[str, str], bytes]   # (tag, asset) -> compressed bytes


def roster_asset(season: int) -> tuple[str, str]:
    if type(season) is not int or not 1999 <= season <= 2100:
        raise ValueError("invalid season")
    return "weekly_rosters", f"roster_weekly_{season}.csv.gz"


class _KeepRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None   # surface the 3xx so its Location can be checked, never followed


def download(tag: str, asset: str, *, timeout_s: float = 30.0) -> bytes:
    """GET one public nflverse-data release asset. No credentials are sent.

    The release URL must answer with a single redirect to an https GitHub
    asset host; that URL is then fetched with the bounded, no-redirect
    transport. Anything else is refused.
    """
    if not _NAME.fullmatch(tag) or not _NAME.fullmatch(asset):
        raise ValueError("invalid release tag or asset")
    url = f"https://{RELEASE_HOST}{RELEASE_PATH}/{tag}/{asset}"
    opener = urllib.request.build_opener(_KeepRedirect())
    req = urllib.request.Request(url, headers={"User-Agent": "SportsOddsAIPlus-research/0"})
    location = None
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            raise transport.TransportError(f"expected a redirect, got HTTP {resp.status}")
    except urllib.error.HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise transport.TransportError(f"HTTP {exc.code}") from None
        location = exc.headers.get("Location")
    except transport.TransportError:
        raise
    except Exception as exc:
        raise transport.TransportError(f"transport failure: {type(exc).__name__}") from None
    parts = urlsplit(location or "")
    if parts.scheme != "https" or parts.hostname not in ASSET_HOSTS or parts.username:
        raise transport.TransportError("unexpected release redirect target")
    # The signed asset URL carries GitHub's own short-lived signature, not ours.
    response = transport.get(transport.Request(location, frozenset({parts.hostname}),
                                               timeout_s=timeout_s,
                                               max_bytes=transport.MAX_BYTES_LIMIT))
    if response.status != 200:
        raise transport.TransportError(f"HTTP {response.status}")
    return response.body


def gunzip(body: bytes, max_bytes: int) -> bytes:
    """Decompress one gzip asset, refusing output larger than ``max_bytes``."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as f:
            data = f.read(max_bytes + 1)
    except (OSError, EOFError) as exc:
        raise ValueError(f"invalid gzip asset: {type(exc).__name__}") from None
    if len(data) > max_bytes:
        raise ValueError("decompressed asset too large")
    return data


@dataclass(frozen=True)
class RefreshResult:
    schedule_added: int
    schedule_unchanged: int
    schedule_rescheduled: int
    schedule_error: str | None
    rosters_recorded: int
    rosters_players_added: int
    rosters_after_kickoff: int
    rosters_error: str | None


def _approve(admission: ArtifactAdmission, source_id: str, purpose: str, asset: str,
             body: bytes, now: datetime, max_bytes: int) -> str:
    digest = hashlib.sha256(body).hexdigest()
    grant_id = f"{source_id}-{now.strftime('%Y%m%dT%H%M%S%f')}-{digest[:12]}"
    admission.approve(ArtifactGrant(
        grant_id, TENANT_ID, SESSION_ID, source_id, digest[:16], asset, purpose, digest,
        max_bytes, LICENSE, REVIEW_REF, REVIEWER, now,
        datetime(1999, 1, 1, tzinfo=timezone.utc), now, now + timedelta(hours=1), True))
    return grant_id


def refresh(store: Store, season: int, *, download: Download = download,
            clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> RefreshResult:
    tag, asset = roster_asset(season)
    schedule_body = gunzip(download(*SCHEDULE), ns.MAX_BYTES)
    roster_body = gunzip(download(tag, asset), nr.MAX_BYTES)
    now = clock()
    if now.utcoffset() is None:
        raise ValueError("aware clock required")
    store.save_session(Session(SESSION_ID, TENANT_ID, frozenset(), True))
    admission = ArtifactAdmission(store, clock=lambda: now)

    added = unchanged = moved = 0
    schedule_error = None
    try:
        grant = _approve(admission, ns.SOURCE_ID, ns.PURPOSE, SCHEDULE[1], schedule_body, now,
                         ns.MAX_BYTES)
        imported = ns.store_schedule(store, ns.import_schedule(
            admission, TENANT_ID, SESSION_ID, grant, schedule_body, as_of=now))
        added, unchanged = len(imported.added), len(imported.unchanged)
        moved = len(imported.rescheduled)
    except ValueError as exc:   # ScheduleRejected and grant refusals
        schedule_error = str(exc)

    recorded = players = late = 0
    rosters_error = None
    try:
        grant = _approve(admission, nr.SOURCE_ID, nr.PURPOSE, asset, roster_body, now,
                         nr.MAX_BYTES)
        imp = nr.import_rosters(admission, store, TENANT_ID, SESSION_ID, grant, roster_body,
                                as_of=now)
        recorded, players, late = imp.recorded, imp.players_added, imp.after_kickoff
    except ValueError as exc:   # RostersRejected and grant refusals
        rosters_error = str(exc)
    return RefreshResult(added, unchanged, moved, schedule_error, recorded, players, late,
                         rosters_error)


def main(argv: list[str] | None = None, *, download: Download = download,
         clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), out=None) -> int:
    out = out or sys.stdout
    p = argparse.ArgumentParser(prog="python -m sportsodds.nflverse_refresh",
                                description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", required=True, help="research SQLite file (SPORTSODDS_MOBILE_DB)")
    p.add_argument("--season", type=int, help="NFL season year (default: current season)")
    args = p.parse_args(argv)
    now = clock()
    # The NFL season named for year Y runs September Y to February Y+1.
    season = args.season or (now.year if now.month >= 3 else now.year - 1)
    store = Store(args.db)
    try:
        r = refresh(store, season, download=download, clock=lambda: now)
    except (transport.TransportError, ValueError) as exc:
        print(f"download failed: {exc}", file=out)
        return 1
    finally:
        store.close()
    print(f"schedule: {r.schedule_error and 'refused: ' + r.schedule_error or 'ok'}; "
          f"{r.schedule_added} added, {r.schedule_unchanged} unchanged, "
          f"{r.schedule_rescheduled} kickoffs moved", file=out)
    print(f"rosters {season}: {r.rosters_error and 'refused: ' + r.rosters_error or 'ok'}; "
          f"{r.rosters_recorded} pre-game rows, {r.rosters_players_added} new players, "
          f"{r.rosters_after_kickoff} for games already started", file=out)
    print("data: nflverse (CC BY 4.0)", file=out)
    return 1 if r.schedule_error or r.rosters_error else 0


if __name__ == "__main__":
    sys.exit(main())
