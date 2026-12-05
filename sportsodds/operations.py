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
from .ingest import ingest, Result, Outcome
from .providers import Kind
from .session_policy import AccessTier, ConnectionType, Result as Access, authorize

def operation_id(sport: Sport) -> str:
    if not isinstance(sport, Sport):
        raise ValueError("invalid sport")
    return f"bdl.{sport.value.lower()}.stats"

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
        supported = {operation_id(s) for s in Sport}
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

        def parse(body):
            rows, cursor = balldontlie.normalize_stats(body,task.sport,task.player_id,
                                                       task.game_ids,task.metric,task.season)
            if cursor is not None:
                raise ValueError("incomplete page")
            if {r[1] for r in rows} != {balldontlie.scoped_id(task.sport,g) for g in task.game_ids}:
                raise ValueError("incomplete game coverage")
            return rows

        return ingest(self.store,session_id,profile_id,op,Kind.SPORTS,e.period,e.units,
                      req,parse,credentials=self.credentials,pacer=self.pacer,
                      clock=self.clock,get=self.get)
