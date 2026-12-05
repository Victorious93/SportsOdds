"""Conservative free-first policy for provider request authorization."""
from dataclasses import dataclass

@dataclass(frozen=True)
class ProviderBudget:
    enabled: bool = False
    free_access_verified: bool = False
    monthly_limit: int | None = None
    used: int = 0

    def allows(self, units: int = 1) -> bool:
        # Caller must reserve units atomically before dispatch. This pure policy
        # check is not itself a persistent or distributed quota manager.
        return (self.enabled and self.free_access_verified
                and type(units) is int and units > 0
                and type(self.monthly_limit) is int
                and type(self.used) is int
                and self.monthly_limit >= 0 and self.used >= 0
                and self.used + units <= self.monthly_limit)
