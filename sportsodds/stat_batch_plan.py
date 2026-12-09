"""Plan one offline BALLDONTLIE metric batch from independently archived eligibility."""
from dataclasses import dataclass
from datetime import datetime
import re

from .balldontlie import scoped_id
from .eligibility import Scope, assemble_window
from .history import Sport
from .manifest_store import ManifestArchive


@dataclass(frozen=True)
class StatBatchPlan:
    sport: Sport
    player_id: int
    season: int
    cutoff: datetime
    scope: Scope
    coverage_revision_id: int
    game_ids: tuple[int, ...]


def _provider_game_id(sport: Sport, value: str) -> int:
    prefix = f"bdl:{sport.value.lower()}:"
    key = value.removeprefix(prefix)
    if not value.startswith(prefix) or not re.fullmatch(r"[1-9][0-9]{0,18}", key):
        raise ValueError("eligible game does not map exactly to a BALLDONTLIE ID")
    raw = int(key)
    if scoped_id(sport, raw) != value:
        raise ValueError("invalid eligible game ID")
    return raw


def plan_bdl_batch(archive: ManifestArchive, sport: Sport, player_id: int, season: int,
                   cutoff: datetime, *, scope: Scope = Scope.ALL) -> StatBatchPlan:
    """Return the newest 15 known eligible IDs; never load a stat or call a provider.

    Archive and producer authorization remain the caller's responsibility.
    The result is a plan, not a credential, entitlement or proof of metric
    coverage. Missing or late evidence never falls back to an older revision.
    """
    if (sport not in (Sport.NBA, Sport.MLB) or not isinstance(sport, Sport)
            or type(season) is not int or not 1900 <= season <= 2100
            or not isinstance(scope, Scope) or (sport is Sport.NBA and scope is not Scope.ALL)
            or not isinstance(cutoff, datetime) or cutoff.utcoffset() is None):
        raise ValueError("invalid NBA or MLB stat batch request")
    pid = scoped_id(sport, player_id)
    revision = archive.read_revision(pid, str(season), cutoff, known_by=cutoff, scope=scope)
    if revision is None or revision.manifest.sport is not sport:
        raise ValueError("no exact approved coverage revision at cutoff")
    window = assemble_window(revision.manifest, "eligibility-only", ())
    if not window.eligibility_complete:
        raise ValueError("eligible game window is incomplete or uncertain")
    ids = tuple(_provider_game_id(sport, game) for game in window.expected_game_ids)
    return StatBatchPlan(sport, player_id, season, cutoff, scope, revision.revision_id, ids)
