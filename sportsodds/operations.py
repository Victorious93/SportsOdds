"""Trusted server-side operation dispatch. Not an externally exposed API.

Caller input is typed identifiers only. Operator-provisioned entitlement
records are bound to tenant, profile, canonical billing subject and operation.
The existing ingest gates remain mandatory. No account fallback.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType

from . import balldontlie, transport
from .history import Sport
from .balldontlie import Resource
from .ingest import _dispatch, Result, Outcome
from .stat_import import import_stats
from .reference import import_page
from .checkpoints import Checkpoint
from .providers import Kind
from .session_policy import AccessTier, ConnectionType, Result as Access, authorize

def operation_id(sport: Sport) -> str:
    if not isinstance(sport, Sport):
        raise ValueError("invalid sport")
    return f"bdl.{sport.value.lower()}.stats"

def reference_operation_id(sport: Sport, resource: Resource) -> str:
    if not isinstance(sport, Sport) or not isinstance(resource, Resource) or resource not in (Resource.TEAMS, Resource.PLAYERS, Resource.GAMES):
        raise ValueError("unsupported reference operation")
    return f"bdl.{sport.value.lower()}.{resource.value}"

@dataclass(frozen=True)
class ReferenceTask:
    sport: Sport
    resource: Resource
    season: int | None = None

@dataclass(frozen=True)
class ReferenceRun:
    fetch_ids: tuple[int, ...]
    rows: int
    cursor_chain_complete: bool
    next_cursor: int | None
    stop_reason: str
    last_result: Result | None

@dataclass(frozen=True)
class Entitlement:
    tenant_id: str
    profile_id: str
    quota_subject: str
    operation: str
    period: str
    units: int
    expires_at: datetime
    verified: bool = False
    no_incremental_charge: bool = False

@dataclass(frozen=True)
class StatsTask:
    sport: Sport
    player_id: int
    game_ids: tuple[int, ...]
    season: int
    metric: str

class OperationDispatcher:
    def __init__(self, store, credentials, pacer, entitlements: list[Entitlement],
                 *, clock=lambda: datetime.now(timezone.utc), get=transport.get):
        by_key = {}
        supported = {operation_id(s) for s in Sport} | {
            reference_operation_id(s, r) for s in Sport for r in
            (Resource.TEAMS, Resource.PLAYERS, Resource.GAMES)}
        for e in entitlements:
            k = (e.tenant_id,e.profile_id,e.quota_subject,e.operation)
            if (k in by_key or not all(k) or e.operation not in supported
                    or type(e.units) is not int or e.units <= 0
                    or not isinstance(e.period,str) or not e.period
                    or e.expires_at.utcoffset() is None):
                raise ValueError("invalid operation entitlement")
            by_key[k] = e
        self._entitlements = MappingProxyType(by_key)
        self.store, self.credentials, self.pacer = store, credentials, pacer
        self.clock, self.get = clock, get

    def stats(self, tenant_id: str, session_id: str, profile_id: str, task: StatsTask) -> Result:
        """Dispatch a single complete page; partial data must not be recorded.

        Trusted task producer must establish completed eligible game IDs,
        correct player/season and metric coverage independently. This method
        never claims sample completeness or eligibility for research.
        """
        op = operation_id(task.sport)
        session = self.store.load_session(session_id)
        profile = self.store.load_profile(profile_id)
        denied = Result(Outcome.ACCESS_DENIED, Access.DENIED)
        if (session is None or profile is None or not tenant_id
                or session.tenant_id != tenant_id or profile.tenant_id != tenant_id
                or profile.provider_id != "balldontlie"
                or profile.connection_type is not ConnectionType.API):
            return denied
        access = authorize(session,profile,op)
        if access is not Access.PREFLIGHT_OK:
            return Result(Outcome.ACCESS_DENIED,access)
        e = self._entitlements.get((tenant_id,profile_id,profile.quota_subject,op))
        now = self.clock()
        if (now.utcoffset() is None or e is None or e.verified is not True
                or e.no_incremental_charge is not True or profile.tier is not AccessTier.FREE
                or now >= e.expires_at):
            return denied
        if task.metric not in balldontlie.METRICS[task.sport]:
            raise ValueError("unsupported metric")
        req = balldontlie.stats_request(task.sport,task.player_id,task.game_ids,task.season)

        def persist(body, retrieved_at, source_ref, provider_id):
            if provider_id != "balldontlie":
                raise ValueError("provider mismatch")
            return import_stats(self.store,body,task.sport,task.player_id,task.game_ids,
                                task.metric,task.season,retrieved_at,source_ref)

        return _dispatch(self.store,session_id,profile_id,op,Kind.SPORTS,e.period,e.units,
                         req,persist,credentials=self.credentials,pacer=self.pacer,
                         clock=self.clock,get=self.get,expected_profile=profile)

    def references(self, tenant_id: str, session_id: str, profile_id: str,
                   task: ReferenceTask, *, max_pages: int = 1,
                   checkpoint_id: str | None = None) -> ReferenceRun:
        """Run or resume a trusted reference task; no automatic account fallback."""
        if type(max_pages) is not int or not 1 <= max_pages <= 20:
            raise ValueError("max_pages must be 1..20")
        if checkpoint_id is None:
            return self._references(tenant_id,session_id,profile_id,task,max_pages)
        op = reference_operation_id(task.sport,task.resource)
        session = self.store.load_session(session_id)
        profile = self.store.load_profile(profile_id)
        if (session is None or profile is None or not tenant_id
                or session.tenant_id != tenant_id or profile.tenant_id != tenant_id
                or profile.provider_id != "balldontlie"
                or profile.connection_type is not ConnectionType.API
                or profile.tier is not AccessTier.FREE):
            return ReferenceRun((),0,False,None,"access_denied",
                                Result(Outcome.ACCESS_DENIED,Access.DENIED))
        access = authorize(session,profile,op)
        e = self._entitlements.get((tenant_id,profile_id,profile.quota_subject,op))
        now = self.clock()
        if (access is not Access.PREFLIGHT_OK or now.utcoffset() is None
                or e is None or e.verified is not True or e.no_incremental_charge is not True
                or now >= e.expires_at):
            return ReferenceRun((),0,False,None,"access_denied",
                                Result(Outcome.ACCESS_DENIED,Access.DENIED))
        # Validate the task before creating a checkpoint. No client-supplied cursor.
        balldontlie.reference_request(task.sport,task.resource,season=task.season)
        binding = [tenant_id,session_id,profile_id,profile.provider_id,
                   profile.quota_subject,profile.credential_ref,op,task.season]
        with Checkpoint(self.store,checkpoint_id,binding) as checkpoint:
            return self._references(tenant_id,session_id,profile_id,task,max_pages,
                                    checkpoint,profile)

    def _references(self, tenant_id, session_id, profile_id, task, max_pages,
                    checkpoint=None, checkpoint_profile=None) -> ReferenceRun:
        """Bounded synchronous cursor walk. Partial pages remain attributable.

        Each page rechecks session and entitlement; no retry or fallback.
        Reaching a terminal cursor is not proof of complete season coverage.
        max_pages is set by the trusted service, not an external client.
        """
        if type(max_pages) is not int or not 1 <= max_pages <= 20:
            raise ValueError("max_pages must be 1..20")
        op = reference_operation_id(task.sport, task.resource)
        cursor = None
        seen = {None}
        fetch_ids = []
        rows = 0
        last = None
        if checkpoint is not None:
            progress = checkpoint.progress()
            cursor = progress.next_cursor
            seen = set(progress.seen) | {cursor}
            fetch_ids = list(progress.fetch_ids)
            rows = progress.rows
            if progress.state != "active":
                complete = progress.state == "complete"
                return ReferenceRun(tuple(fetch_ids),rows,complete,cursor,
                                    "terminal_cursor" if complete else progress.state,None)
        for _ in range(max_pages):
            session = self.store.load_session(session_id)
            profile = self.store.load_profile(profile_id)
            if (session is None or profile is None or not tenant_id
                    or (checkpoint_profile is not None and profile != checkpoint_profile)
                    or session.tenant_id != tenant_id or profile.tenant_id != tenant_id
                    or profile.provider_id != "balldontlie"
                    or profile.connection_type is not ConnectionType.API
                    or profile.tier is not AccessTier.FREE):
                last = Result(Outcome.ACCESS_DENIED, Access.DENIED)
                break
            access = authorize(session, profile, op)
            e = self._entitlements.get((tenant_id, profile_id, profile.quota_subject, op))
            now = self.clock()
            if (access is not Access.PREFLIGHT_OK or now.utcoffset() is None
                    or e is None or e.verified is not True or e.no_incremental_charge is not True
                    or now >= e.expires_at):
                last = Result(Outcome.ACCESS_DENIED,
                              access if access is not Access.PREFLIGHT_OK else Access.DENIED)
                break
            req = balldontlie.reference_request(task.sport, task.resource,
                                               season=task.season,cursor=cursor)
            page = None
            def persist(body, retrieved_at, source_ref, provider_id):
                nonlocal page
                if provider_id != "balldontlie":
                    raise ValueError("provider mismatch")
                page = import_page(self.store,task.sport,task.resource,body,retrieved_at,
                                   season=task.season,cursor=cursor,
                                   on_commit=(lambda p: checkpoint.record(cursor,p))
                                   if checkpoint is not None else None)
                return page.fetch_id,page.count
            last = _dispatch(self.store,session_id,profile_id,op,Kind.SPORTS,e.period,e.units,
                             req,persist,credentials=self.credentials,pacer=self.pacer,
                             expected_profile=profile,clock=self.clock,get=self.get)
            if last.outcome is not Outcome.RECORDED:
                break
            fetch_ids.append(page.fetch_id)
            rows += page.count
            cursor = page.next_cursor
            if checkpoint is not None and checkpoint.progress().state == "total_limit":
                return ReferenceRun(tuple(fetch_ids),rows,False,cursor,"total_limit",last)
            if cursor is None:
                return ReferenceRun(tuple(fetch_ids),rows,True,None,"terminal_cursor",last)
            if cursor in seen:
                return ReferenceRun(tuple(fetch_ids),rows,False,cursor,"cursor_loop",last)
            seen.add(cursor)
        reason = last.outcome.value if last and last.outcome is not Outcome.RECORDED else "page_limit"
        return ReferenceRun(tuple(fetch_ids),rows,False,cursor,reason,last)
