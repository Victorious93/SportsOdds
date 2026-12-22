"""Single-owner FastAPI entry point for the read-only stored evidence."""
from datetime import date, datetime, timezone
import hmac
import json
import os
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, FastAPI, HTTPException, Path as RoutePath, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from .history import Sport
from .mobile_lines import LinesNotFound, LinesStarted, LinesUnavailable, read_lines
from .mobile_research import GAME_ID, ResearchNotFound, ResearchUnavailable, list_registered_research, read_research
from .mobile_schedule import ScheduleUnavailable, read_schedule
from .research_chat import MAX_QUESTION_CHARS, ChatSources, ResearchChat, ToolCall, ToolGateway

_TOKEN = re.compile(r"[a-zA-Z0-9_-]{43,128}")
_ZONE = re.compile(r"[a-zA-Z0-9_+/-]{1,80}")
_SCHEDULE_FILTERS = frozenset(("day", "zone", "sport", "limit"))
_HIT_RATE_FILTERS = frozenset(("game_id", "player_id", "metric", "direction"))
# Refusals from the stored_hit_rates tool, as HTTP status and a fixed message.
_HIT_RATE_ERRORS = {
    "invalid_request": (400, "Invalid hit-rate query"),
    "not_found": (404, "No stored game"),
    "started": (409, "Hit rates are pre-game only"),
}
_CHAT_BODY_BYTES = 4096


def _unique_json_object(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("Duplicate JSON key")
        values[key] = value
    return values


def _owner_file_header(path: Path) -> bytes | None:
    # The service operator controls this path. Never follow its final symlink
    # or block on a non-regular file when a credential is missing.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or not 43 <= info.st_size <= 129):
                return None
            raw = os.read(fd, 130)
            if len(raw) != info.st_size:
                return None
        finally:
            os.close(fd)
        token = raw.removesuffix(b"\n").decode("ascii")
    except (OSError, UnicodeError, ValueError):
        return None
    return b"Bearer " + token.encode("ascii") if _TOKEN.fullmatch(token) else None


def create_app(db: str | Path, token: str | None = None, *,
               token_file: str | Path | None = None, clock=None,
               research_catalog: str | Path | None = None,
               research_archive: str | Path | None = None,
               research_chat_enabled: bool = False) -> FastAPI:
    """Expose only owner-configured stored evidence; do not attach tenant-private routes."""
    if token_file is not None:
        if token is not None:
            raise ValueError("Configure either a static mobile token or a token file")
        if not all(hasattr(os, name) for name in ("O_NOFOLLOW", "O_NONBLOCK", "geteuid")):
            raise ValueError("The mobile token file requires POSIX file protection")
        if not isinstance(token_file, (str, Path)) or not Path(token_file).is_absolute():
            raise ValueError("Configure an absolute private mobile token file path")
        token_file = Path(token_file)
    elif not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise ValueError("Configure a strong URL-safe SportsOdds Mobile bearer token")
    if not isinstance(db, (str, Path)) or str(db) in ("", ".", ":memory:"):
        raise ValueError("Configure an existing schedule database path")
    now = clock or (lambda: datetime.now(timezone.utc))
    catalog = Path(research_catalog) if research_catalog else None
    archive = Path(research_archive) if research_archive else None
    static_header = b"Bearer " + token.encode("ascii") if token is not None else None
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.router.redirect_slashes = False
    no_store = {"Cache-Control": "no-store"}

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        # Keep 422 semantics without reflecting client input or validator internals.
        return JSONResponse({"detail": "Invalid stored-data request"}, status_code=422,
                            headers=no_store)

    def authorize(request: Request):
        headers = [value for key, value in request.scope["headers"] if key.lower() == b"authorization"]
        expected = None
        if len(headers) == 1:
            expected = static_header if token_file is None else _owner_file_header(token_file)
        if expected is None or not hmac.compare_digest(headers[0], expected):
            raise HTTPException(401, "Authentication required",
                                headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})

    # Recheck file-backed consent after a stored-data lookup, including refusals
    # that could otherwise reveal whether a saved result exists. This cannot
    # recall a response already sent.
    @app.get("/v1/games", dependencies=[Depends(authorize)])
    def games(request: Request, response: Response, day: date | None = None,
              zone: str = Query(default="UTC", max_length=80),
              sport: Sport | None = None, limit: int = Query(default=100, ge=1, le=200)):
        pairs = request.query_params.multi_items()
        names = {name for name, _ in pairs}
        if len(pairs) != len(names) or not names <= _SCHEDULE_FILTERS:
            raise HTTPException(400, "Invalid schedule query", headers=no_store)
        # The route takes a calendar date, not an instant Pydantic can coerce to one.
        if day is not None and request.query_params["day"] != day.isoformat():
            raise HTTPException(422, "Invalid stored-data request", headers=no_store)
        if not _ZONE.fullmatch(zone):
            raise HTTPException(400, "Unknown IANA timezone", headers=no_store)
        try:
            local_date = now().astimezone(ZoneInfo(zone)).date()
        except (ValueError, ZoneInfoNotFoundError):
            raise HTTPException(400, "Unknown IANA timezone", headers=no_store) from None
        if day is None:
            day = local_date
        if abs((day - local_date).days) > 31:
            raise HTTPException(400, "Date is outside the schedule window", headers=no_store)
        try:
            result = read_schedule(db, day, zone, sport=sport, limit=limit)
        except ScheduleUnavailable:
            raise HTTPException(503, "Stored schedule unavailable", headers=no_store) from None
        except ValueError:
            raise HTTPException(400, "Invalid schedule query", headers=no_store) from None
        else:
            encoded = jsonable_encoder(result)
        finally:
            if token_file is not None:
                authorize(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return encoded

    @app.get("/v1/research", dependencies=[Depends(authorize)])
    def research_index(request: Request, response: Response):
        if request.url.query:
            raise HTTPException(400, "Invalid research query", headers=no_store)
        try:
            index = list_registered_research(catalog, now(), archive_path=archive)
        except ResearchUnavailable:
            raise HTTPException(503, "Stored research index unavailable", headers=no_store) from None
        finally:
            if token_file is not None:
                authorize(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return index

    @app.get("/v1/research/{game_id}", dependencies=[Depends(authorize)])
    def research(request: Request, response: Response,
                 game_id: str = RoutePath(min_length=1, max_length=128)):
        if request.url.query or not GAME_ID.fullmatch(game_id):
            raise HTTPException(400, "Invalid research query", headers=no_store)
        try:
            report = read_research(db, catalog, game_id, now(), archive_path=archive)
        except ResearchNotFound:
            raise HTTPException(404, "No stored research snapshot", headers=no_store) from None
        except ResearchUnavailable:
            raise HTTPException(503, "Stored research unavailable", headers=no_store) from None
        finally:
            if token_file is not None:
                authorize(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return report

    # Same validation, snapshot and freshness rules as the chat's stored_hit_rates
    # tool: the route only maps the tool's result onto HTTP.
    hit_rate_tool = ToolGateway(ChatSources(db, catalog, archive, clock=now))

    @app.get("/v1/hit-rates", dependencies=[Depends(authorize)])
    def stored_hit_rates(request: Request, response: Response):
        pairs = request.query_params.multi_items()
        args = dict(pairs)
        if len(pairs) != len(args) or set(args) != _HIT_RATE_FILTERS:
            raise HTTPException(400, "Invalid hit-rate query", headers=no_store)
        try:
            result = hit_rate_tool.call(ToolCall("stored_hit_rates", args))
        finally:
            if token_file is not None:
                authorize(request)
        if not result.ok:
            status, detail = _HIT_RATE_ERRORS.get(result.payload.get("error"),
                                                  (503, "Stored hit rates unavailable"))
            raise HTTPException(status, detail, headers=no_store)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return result.payload

    @app.get("/v1/lines", dependencies=[Depends(authorize)])
    def stored_lines(request: Request, response: Response):
        pairs = request.query_params.multi_items()
        if len(pairs) != 1 or pairs[0][0] != "game_id" or not GAME_ID.fullmatch(pairs[0][1]):
            raise HTTPException(400, "Invalid lines query", headers=no_store)
        try:
            encoded = jsonable_encoder(read_lines(db, pairs[0][1], now()))
        except LinesNotFound:
            raise HTTPException(404, "No stored game", headers=no_store) from None
        except LinesStarted:
            raise HTTPException(409, "Lines are pre-game only", headers=no_store) from None
        except (LinesUnavailable, ValueError):
            raise HTTPException(503, "Stored lines unavailable", headers=no_store) from None
        finally:
            if token_file is not None:
                authorize(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return encoded

    if research_chat_enabled is True:
        # No extension point for model or provider calls on this HTTP surface.
        chat = ResearchChat(ToolGateway(ChatSources(db, catalog, archive, clock=now)))

        @app.post("/v1/research-chat", dependencies=[Depends(authorize)])
        async def research_chat(request: Request):
            if request.url.query:
                raise HTTPException(400, "Invalid research chat query", headers=no_store)
            types = request.headers.getlist("content-type")
            if (len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != "application/json"
                    or request.headers.getlist("content-encoding")):
                raise HTTPException(415, "Send an uncompressed JSON question", headers=no_store)
            data = bytearray()
            try:
                async for chunk in request.stream():
                    if len(data) + len(chunk) > _CHAT_BODY_BYTES:
                        raise HTTPException(413, "Research question is too large", headers=no_store)
                    data.extend(chunk)
                payload = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_json_object)
                if not isinstance(payload, dict) or set(payload) != {"question"}:
                    raise ValueError("Question object required")
                question = payload["question"]
                if type(question) is not str or not question.strip() or len(question) > MAX_QUESTION_CHARS:
                    raise ValueError("Invalid question")
                question.encode("utf-8")  # Reject escaped lone surrogates too.
            except (ClientDisconnect, ValueError, RecursionError):
                raise HTTPException(422, "Invalid stored-data request", headers=no_store) from None
            try:
                answer = await run_in_threadpool(chat.ask, question)
                if answer.refused == "invalid_question":
                    raise HTTPException(422, "Invalid stored-data request", headers=no_store)
                return JSONResponse(answer.to_dict(), headers={**no_store, "X-Content-Type-Options": "nosniff"})
            finally:
                if token_file is not None:
                    await run_in_threadpool(authorize, request)

    return app


def create_configured_app() -> FastAPI:
    return create_app(os.environ.get("SPORTSODDS_MOBILE_DB", ""),
                      os.environ.get("SPORTSODDS_MOBILE_TOKEN"),
                      token_file=os.environ.get("SPORTSODDS_MOBILE_TOKEN_FILE"),
                      research_catalog=os.environ.get("SPORTSODDS_RESEARCH_CATALOG"),
                      research_archive=os.environ.get("SPORTSODDS_RESEARCH_ARCHIVE"),
                      research_chat_enabled=os.environ.get("SPORTSODDS_MOBILE_CHAT") == "1")
