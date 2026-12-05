"""Offline catalog and conservative operation preflight.

Catalog entries are proposed integration targets, NOT assertions of current
provider capabilities or free entitlements. No network transport lives here.
A successful preflight is advisory; dispatch requires atomic quota reservation
and verified provider-specific operation terms/cost at the server.
"""
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType

from .policy import ProviderBudget

class Kind(str, Enum):
    SPORTS = "sports"
    PROJECTIONS = "projections"
    NEWS = "news"
    WEATHER = "weather"
    AI = "ai"
    NOTIFICATIONS = "notifications"
    FLEET = "fleet"

@dataclass(frozen=True)
class Provider:
    name: str
    kinds: frozenset[Kind]
    local_candidate: bool = False

def _p(name, *kinds, local=False):
    return Provider(name, frozenset(kinds), local)

CATALOG = MappingProxyType({
    # Candidate only; application integration requires explicit licensing review.
    "statmuse": _p("StatMuse", Kind.SPORTS, Kind.NEWS),
    "balldontlie": _p("BALLDONTLIE", Kind.SPORTS),
    "the_odds_api": _p("The Odds API", Kind.PROJECTIONS),
    "opticodds": _p("OpticOdds", Kind.PROJECTIONS),
    "sportsdataio": _p("SportsDataIO", Kind.SPORTS, Kind.PROJECTIONS, Kind.NEWS),
    "sportradar": _p("Sportradar", Kind.SPORTS, Kind.PROJECTIONS),
    "preciseapi": _p("PreciseAPI", Kind.PROJECTIONS),
    "rotowire": _p("RotoWire", Kind.NEWS, Kind.SPORTS),
    "balldontlie_lab": _p("BALLDONTLIE Lab", Kind.SPORTS),
    "brave_search": _p("Brave Search", Kind.NEWS),
    "openweather": _p("OpenWeather", Kind.WEATHER),
    "open_meteo": _p("Open-Meteo", Kind.WEATHER),
    "official_leagues": _p("Official league sources", Kind.SPORTS, Kind.NEWS),
    "openai": _p("OpenAI", Kind.AI),
    "anthropic": _p("Anthropic", Kind.AI),
    "gemini": _p("Google Gemini", Kind.AI),
    "xai": _p("xAI", Kind.AI),
    "deepseek": _p("DeepSeek", Kind.AI),
    "mistral": _p("Mistral", Kind.AI),
    "openrouter": _p("OpenRouter", Kind.AI),
    "openai_compatible": _p("Custom OpenAI-compatible", Kind.AI),
    "ollama": _p("Ollama", Kind.AI, local=True),
    "llama_cpp": _p("llama.cpp", Kind.AI, local=True),
    "victorlinux": _p("VictorLinux", Kind.AI, Kind.FLEET, local=True),
    "droidcommand": _p("Droidcommand-AI", Kind.FLEET),
    "victorbots": _p("VictorBots", Kind.FLEET),
    "firebase": _p("Firebase", Kind.NOTIFICATIONS),
})

class Decision(str, Enum):
    UNKNOWN_PROVIDER = "unknown_provider"
    WRONG_KIND = "wrong_kind"
    UNVERIFIED_OPERATION = "unverified_operation"
    UNKNOWN_COST = "unknown_cost"
    BUDGET_DENIED = "budget_denied"
    PREFLIGHT_OK = "preflight_ok"

def preflight(provider_id: str, kind: Kind, budget: ProviderBudget,
              *, operation_terms_verified: bool = False,
              units: int | None = None) -> Decision:
    """Fail closed, even for local candidates; do not dispatch any request."""
    provider = CATALOG.get(provider_id)
    if provider is None:
        return Decision.UNKNOWN_PROVIDER
    if not isinstance(kind, Kind) or kind not in provider.kinds:
        return Decision.WRONG_KIND
    if operation_terms_verified is not True:
        return Decision.UNVERIFIED_OPERATION
    if type(units) is not int or units <= 0:
        return Decision.UNKNOWN_COST
    if not budget.allows(units):
        return Decision.BUDGET_DENIED
    return Decision.PREFLIGHT_OK
