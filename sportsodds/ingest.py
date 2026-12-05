"""One provider dispatch: preflight -> atomic reservation -> bounded GET -> parse -> record.

Every step fails closed. Reserved units stay consumed whatever happens after
reservation. Each attempt that reaches reservation leaves an append-only
dispatch_log entry; preflight refusals dispatch nothing and log nothing.
The parser is provider-specific and supplied by the caller; none ships here
until a provider's documentation and terms are reviewed. Parser input is
untrusted and its rows are validated again by Store.record_fetch.
"""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum

from . import transport
from .providers import Decision, Kind, preflight
from .store import Store

Row = tuple[str, str, str, Decimal | None]  # player_id, game_id, metric, value
Parser = Callable[[bytes], list[Row]]


class Outcome(str, Enum):
    PREFLIGHT_DENIED = "preflight_denied"
    RESERVATION_DENIED = "reservation_denied"
    TRANSPORT_ERROR = "transport_error"
    HTTP_STATUS = "http_status"
    PARSE_ERROR = "parse_error"
    RECORDED = "recorded"


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    decision: Decision
    request_id: str | None = None
    fetch_id: int | None = None
    detail: str = ""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ingest(store: Store, provider_id: str, kind: Kind, period: str, units: int,
           request: transport.Request, parse: Parser, *,
           operation_terms_verified: bool = False,
           get: Callable[[transport.Request], transport.Response] = transport.get,
           clock: Callable[[], datetime] = _utcnow) -> Result:
    decision = preflight(provider_id, kind, store.budget(provider_id, period),
                         operation_terms_verified=operation_terms_verified, units=units)
    if decision is not Decision.PREFLIGHT_OK:
        return Result(Outcome.PREFLIGHT_DENIED, decision)
    try:
        transport.validate(request)  # refuse before spending quota
    except transport.TransportError as exc:
        return Result(Outcome.TRANSPORT_ERROR, decision, request.request_id, detail=str(exc))
    rid = request.request_id

    def log(outcome: Outcome, detail: str, fetch_id: int | None = None) -> Result:
        store.log_dispatch(rid, provider_id, period, units, request.url, clock(),
                           outcome.value, detail, fetch_id)
        return Result(outcome, decision, rid, fetch_id, detail)

    if not store.reserve(provider_id, period, units):
        return log(Outcome.RESERVATION_DENIED, "quota reservation refused")
    try:
        response = get(request)
    except transport.TransportError as exc:
        return log(Outcome.TRANSPORT_ERROR, str(exc))
    if response.status != 200:
        return log(Outcome.HTTP_STATUS, f"HTTP {response.status}")
    retrieved_at = clock()
    try:
        rows = list(parse(response.body))
        fetch_id = store.record_fetch(provider_id, f"{request.url}#{rid}", retrieved_at, rows)
    except Exception as exc:  # untrusted payload: record type only, nothing persisted
        return log(Outcome.PARSE_ERROR, f"{type(exc).__name__}")
    return log(Outcome.RECORDED, f"{len(rows)} rows", fetch_id)
