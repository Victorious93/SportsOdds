"""Single-owner FastAPI entry point for the read-only stored evidence."""
from datetime import date, datetime, timezone
import hmac
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, FastAPI, HTTPException, Path as RoutePath, Query, Request, Response
from fastapi.encoders import jsonable_encoder

from .history import Sport
from .mobile_research import GAME_ID, ResearchNotFound, ResearchUnavailable, list_registered_research, read_research
from .mobile_schedule import ScheduleUnavailable, read_schedule

_TOKEN = re.compile(r"[a-zA-Z0-9_-]{43,128}")
_ZONE = re.compile(r"[a-zA-Z0-9_+/-]{1,80}")
_SCHEDULE_FILTERS = frozenset(("day", "zone", "sport", "limit"))


def create_app(db: str | Path, token: str, *, clock=None,
               research_catalog: str | Path | None = None,
               research_archive: str | Path | None = None) -> FastAPI:
    """Expose only owner-configured stored evidence; do not attach tenant-private routes."""
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise ValueError("Configure a strong URL-safe SportsOdds Mobile bearer token")
    if not isinstance(db, (str, Path)) or str(db) in ("", ".", ":memory:"):
        raise ValueError("Configure an existing schedule database path")
    now = clock or (lambda: datetime.now(timezone.utc))
    catalog = Path(research_catalog) if research_catalog else None
    archive = Path(research_archive) if research_archive else None
    expected = b"Bearer " + token.encode("ascii")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.router.redirect_slashes = False

    def authorize(request: Request):
        headers = [value for key, value in request.scope["headers"] if key.lower() == b"authorization"]
        if len(headers) != 1 or not hmac.compare_digest(headers[0], expected):
            raise HTTPException(401, "Authentication required",
                                headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})

    @app.get("/v1/games", dependencies=[Depends(authorize)])
    def games(request: Request, response: Response, day: date | None = None,
              zone: str = Query(default="UTC", max_length=80),
              sport: Sport | None = None, limit: int = Query(default=100, ge=1, le=200)):
        pairs = request.query_params.multi_items()
        names = {name for name, _ in pairs}
        if len(pairs) != len(names) or not names <= _SCHEDULE_FILTERS:
            raise HTTPException(400, "Invalid schedule query",
                                headers={"Cache-Control": "no-store"})
        if not _ZONE.fullmatch(zone):
            raise HTTPException(400, "Unknown IANA timezone")
        try:
            local_date = now().astimezone(ZoneInfo(zone)).date()
        except (ValueError, ZoneInfoNotFoundError):
            raise HTTPException(400, "Unknown IANA timezone") from None
        if day is None:
            day = local_date
        if abs((day - local_date).days) > 31:
            raise HTTPException(400, "Date is outside the schedule window")
        try:
            result = read_schedule(db, day, zone, sport=sport, limit=limit)
        except ScheduleUnavailable:
            raise HTTPException(503, "Stored schedule unavailable",
                                headers={"Cache-Control": "no-store"}) from None
        except ValueError:
            raise HTTPException(400, "Invalid schedule query") from None
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return jsonable_encoder(result)

    @app.get("/v1/research", dependencies=[Depends(authorize)])
    def research_index(request: Request, response: Response):
        no_store = {"Cache-Control": "no-store"}
        if request.url.query:
            raise HTTPException(400, "Invalid research query", headers=no_store)
        try:
            index = list_registered_research(catalog, now(), archive_path=archive)
        except ResearchUnavailable:
            raise HTTPException(503, "Stored research index unavailable", headers=no_store) from None
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return index

    @app.get("/v1/research/{game_id}", dependencies=[Depends(authorize)])
    def research(request: Request, response: Response,
                 game_id: str = RoutePath(min_length=1, max_length=128)):
        no_store = {"Cache-Control": "no-store"}
        if request.url.query or not GAME_ID.fullmatch(game_id):
            raise HTTPException(400, "Invalid research query", headers=no_store)
        try:
            report = read_research(db, catalog, game_id, now(), archive_path=archive)
        except ResearchNotFound:
            raise HTTPException(404, "No stored research snapshot", headers=no_store) from None
        except ResearchUnavailable:
            raise HTTPException(503, "Stored research unavailable", headers=no_store) from None
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return report

    return app


def create_configured_app() -> FastAPI:
    return create_app(os.environ.get("SPORTSODDS_MOBILE_DB", ""),
                      os.environ.get("SPORTSODDS_MOBILE_TOKEN", ""),
                      research_catalog=os.environ.get("SPORTSODDS_RESEARCH_CATALOG"),
                      research_archive=os.environ.get("SPORTSODDS_RESEARCH_ARCHIVE"))
