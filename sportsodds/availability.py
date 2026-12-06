"""Injury and availability lookups for research checks. No forecasts.

A stored report answers "what did the source say, and when did we fetch
it". It covers the Precision Engine's ``injury`` and ``availability``
checks only; ``matchup`` and ``news`` still need their own verification.
"""
from dataclasses import dataclass
from datetime import datetime

from .store import Store

from .precision import UNAVAILABLE_STATUSES

# Statuses that rule a candidate out of qualification (owner decision #73
# added "questionable").
UNAVAILABLE = frozenset(UNAVAILABLE_STATUSES)
COVERED_CHECKS = ("injury", "availability")


@dataclass(frozen=True)
class AvailabilityCheck:
    status: str
    reason: str | None  # untrusted provider text, display only
    reported_at: datetime
    fetch_id: int

    @property
    def unavailable(self) -> bool:
        return self.status in UNAVAILABLE

    def check_times(self) -> dict[str, datetime]:
        """Timestamps for Candidate.checks_verified_at (injury, availability)."""
        return {name: self.reported_at for name in COVERED_CHECKS}


def availability_check(store: Store, player_id: str, game_id: str,
                       as_of: datetime) -> AvailabilityCheck | None:
    """Latest report known at ``as_of``; None if nothing has been recorded."""
    row = store.latest_availability(player_id, game_id, as_of)
    return None if row is None else AvailabilityCheck(*row)
