"""One provider dispatch for a stored session and profile.

Order: session/profile gate (session_policy.authorize) -> provider preflight
-> request validation -> rolling-minute pacing -> atomic reservation on the profile's billing scope
-> bounded GET -> parse -> record.

Every step fails closed. Reserved units stay consumed whatever happens after
reservation. Each attempt that reaches reservation leaves an append-only
dispatch_log entry; gate and preflight refusals dispatch and log nothing.
There is no fallback to another profile, account or quota scope.
Credentials are resolved from trusted server-side bindings, never from a
caller request. Persistent encrypted vault and UI are not implemented.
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
from .credentials import CredentialError, EnvironmentCredentials
from .providers import Decision, Kind, preflight
from .pacing import RequestPacer
from .session_policy import ConnectionType, Profile, Result as Access, authorize, quota_key
from .store import Store

Row = tuple[str, str, str, Decimal | None]  # player_id, game_id, metric, value
Parser = Callable[[bytes], list[Row]]


class Outcome(str, Enum):
    ACCESS_DENIED = "access_denied"
    PREFLIGHT_DENIED = "preflight_denied"
    PACING_DENIED = "pacing_denied"
    RESERVATION_DENIED = "reservation_denied"
    CREDENTIAL_ERROR = "credential_error"
    TRANSPORT_ERROR = "transport_error"
    HTTP_STATUS = "http_status"
    PARSE_ERROR = "parse_error"
    RECORDED = "recorded"


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    access: Access
    decision: Decision | None = None
    request_id: str | None = None
    fetch_id: int | None = None
    detail: str = ""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dispatch(store: Store, session_id: str, profile_id: str, operation: str, kind: Kind,
           period: str, units: int, request: transport.Request, persist: Callable, *,
           credentials: EnvironmentCredentials,
           pacer: RequestPacer,
           expected_profile: Profile | None = None,
           get: Callable[[transport.Request], transport.Response] = transport.get,
           clock: Callable[[], datetime] = _utcnow) -> Result:
    session = store.load_session(session_id)
    profile = store.load_profile(profile_id)
    if session is None or profile is None:
        return Result(Outcome.ACCESS_DENIED, Access.DENIED)
    if expected_profile is not None and profile != expected_profile:
        return Result(Outcome.ACCESS_DENIED, Access.DENIED)
    access = authorize(session, profile, operation)
    if access is not Access.PREFLIGHT_OK:
        return Result(Outcome.ACCESS_DENIED, access)
    if profile.connection_type is not ConnectionType.API:
        return Result(Outcome.ACCESS_DENIED, Access.DENIED, detail="HTTP transport is API-only")
    provider_id, subject = quota_key(profile)
    decision = preflight(provider_id, kind, store.budget(provider_id, subject, period),
                         operation_terms_verified=profile.terms_verified, units=units)
    if decision is not Decision.PREFLIGHT_OK:
        return Result(Outcome.PREFLIGHT_DENIED, access, decision)
    try:
        request = credentials.prepare(profile, operation, request)
    except CredentialError:
        return Result(Outcome.CREDENTIAL_ERROR, access, decision, request.request_id,
                      detail="credential resolution refused")
    try:
        transport.validate(request)  # refuse before spending quota
    except transport.TransportError as exc:
        return Result(Outcome.TRANSPORT_ERROR, access, decision, request.request_id, detail=str(exc))
    rid = request.request_id

    def log(outcome: Outcome, detail: str, fetch_id: int | None = None) -> Result:
        store.log_dispatch(rid, session_id, profile_id, provider_id, subject, period, units,
                           request.url, clock(), outcome.value, detail, fetch_id)
        return Result(outcome, access, decision, rid, fetch_id, detail)

    if not pacer.reserve(provider_id, subject):
        return log(Outcome.PACING_DENIED, "request pacing reservation refused")
    if not store.reserve(provider_id, subject, period, units):
        return log(Outcome.RESERVATION_DENIED, "quota reservation refused")
    try:
        response = get(request)
    except transport.TransportError as exc:
        return log(Outcome.TRANSPORT_ERROR, str(exc))
    if response.status != 200:
        return log(Outcome.HTTP_STATUS, f"HTTP {response.status}")
    retrieved_at = clock()
    try:
        if response.request_id != rid or response.url != request.url:
            raise ValueError("response identity mismatch")
        fetch_id, count = persist(response.body, retrieved_at, f"{request.url}#{rid}", provider_id)
    except Exception as exc:  # untrusted payload: record type only, nothing persisted
        return log(Outcome.PARSE_ERROR, f"{type(exc).__name__}")
    return log(Outcome.RECORDED, f"{count} rows", fetch_id)


def ingest(store: Store, session_id: str, profile_id: str, operation: str, kind: Kind,
           period: str, units: int, request: transport.Request, parse: Parser, *,
           credentials: EnvironmentCredentials, pacer: RequestPacer,
           expected_profile: Profile | None = None,
           get: Callable[[transport.Request], transport.Response] = transport.get,
           clock: Callable[[], datetime] = _utcnow) -> Result:
    """Internal observation ingestion; shared dispatch also supports reference pages."""
    def persist(body, retrieved_at, source_ref, provider_id):
        rows = list(parse(body))
        return store.record_fetch(provider_id, source_ref, retrieved_at, rows), len(rows)
    return _dispatch(store,session_id,profile_id,operation,kind,period,units,request,persist,
                     credentials=credentials,pacer=pacer,expected_profile=expected_profile,
                     get=get,clock=clock)
