"""Pure authorization checks for independently scoped provider sessions.

Not an authentication service, credential vault, scheduler or quota ledger.
Only trusted server-side configuration may construct these records.
"""
from dataclasses import dataclass
from enum import Enum
from .providers import CATALOG, Kind

class ConnectionType(str, Enum):
    API = "api"
    MCP = "mcp"
    FLEET = "fleet"

class AccessTier(str, Enum):
    FREE = "free"
    PAID = "paid"
    LOCAL = "local"

@dataclass(frozen=True)
class Profile:
    profile_id: str
    tenant_id: str
    provider_id: str
    connection_type: ConnectionType
    tier: AccessTier
    credential_ref: str
    quota_subject: str
    enabled: bool = False
    terms_verified: bool = False
    operations: frozenset[str] = frozenset()

@dataclass(frozen=True)
class Session:
    session_id: str
    tenant_id: str
    profile_ids: frozenset[str]
    enabled: bool = False

class Result(str, Enum):
    DENIED = "denied"
    TERMS_UNVERIFIED = "terms_unverified"
    OPERATION_DENIED = "operation_denied"
    SPENDING_DISABLED = "spending_disabled"
    PREFLIGHT_OK = "preflight_ok"

def authorize(session: Session, profile: Profile, operation: str) -> Result:
    """Check access, not quota or endpoint reachability.

    Paid profiles may be registered, but billable execution is not supported
    by this initial policy. A future explicit paid-budget implementation must
    be separately reviewed. Never select another account on quota failure.
    """
    if (session.enabled is not True or profile.enabled is not True
            or not session.session_id or not session.tenant_id
            or session.tenant_id != profile.tenant_id
            or not profile.profile_id or profile.profile_id not in session.profile_ids
            or not profile.credential_ref or not profile.quota_subject
            or not isinstance(profile.connection_type, ConnectionType)
            or not isinstance(profile.tier, AccessTier)):
        return Result.DENIED
    if profile.connection_type is ConnectionType.FLEET:
        provider = CATALOG.get(profile.provider_id)
        if provider is None or Kind.FLEET not in provider.kinds:
            return Result.DENIED
    elif profile.connection_type is ConnectionType.API and profile.provider_id not in CATALOG:
        return Result.DENIED
    elif profile.connection_type is ConnectionType.MCP and not profile.provider_id:
        return Result.DENIED
    if profile.terms_verified is not True:
        return Result.TERMS_UNVERIFIED
    if not operation or operation not in profile.operations:
        return Result.OPERATION_DENIED
    if profile.tier is AccessTier.PAID:
        return Result.SPENDING_DISABLED
    return Result.PREFLIGHT_OK

def quota_key(profile: Profile) -> tuple[str, str]:
    """Same provider billing subject shares a quota across sessions/tenants.

    quota_subject is an opaque canonical billing-scope identifier assigned by
    trusted administrators, never generated per session or supplied by a bot.
    A production ledger must verify mapping and reserve atomically.
    """
    if not profile.provider_id or not profile.quota_subject:
        raise ValueError("provider and canonical quota subject required")
    return profile.provider_id, profile.quota_subject
