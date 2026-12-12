"""Derive the Precision Engine's context checks from stored evidence.

Check timestamps follow supporting evidence known at the cutoff:

- injury, availability: latest availability report for the player and game
- matchup: latest recorded team for the player in that game (opponent and
  venue follow from the game record)
- news: latest independent review time for the player, or retrieval time for
  synchronous/legacy reviews; unreviewed empty results do not count

Missing evidence stays missing; nothing is filled in. Freshness limits are
applied by the caller (``precision.qualify`` uses ``max_check_age``).
"""
from dataclasses import dataclass
from datetime import datetime

from .precision import REQUIRED_CHECKS, evidence_age_status
from .store import Store


@dataclass(frozen=True)
class ContextEvidence:
    checks_verified_at: dict[str, datetime]  # only checks with evidence
    availability_status: str | None
    news_check_fetch_id: int | None = None
    availability_check_fetch_id: int | None = None
    matchup_check_fetch_id: int | None = None
    news_check_known_at: datetime | None = None

    def covered(self, as_of: datetime, max_age) -> tuple[str, ...]:
        """Checks at or before the cutoff and within the age limit, in rule order."""
        return tuple(c for c in REQUIRED_CHECKS
                     if evidence_age_status(self.checks_verified_at.get(c), as_of, max_age)
                     == "within_window")


def context_checks(store: Store, player_id: str, game_id: str, as_of: datetime) -> ContextEvidence:
    if as_of.utcoffset() is None:
        raise ValueError("timezone-aware cutoff required")
    times: dict[str, datetime] = {}
    avail = store.latest_availability(player_id, game_id, as_of)
    if avail is not None:
        times["injury"] = times["availability"] = avail[2]
    part = store.latest_participation_evidence(player_id, game_id, as_of)
    if part is not None:
        times["matchup"] = part[1]
    news = store.latest_news_review(player_id, as_of)
    if news is not None:
        times["news"] = news[0]
    return ContextEvidence(times, None if avail is None else avail[0],
                           news_check_fetch_id=None if news is None else news[1],
                           availability_check_fetch_id=None if avail is None else avail[3],
                           matchup_check_fetch_id=None if part is None else part[2],
                           news_check_known_at=None if news is None else news[2])
