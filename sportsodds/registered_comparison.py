"""Offline comparison review of operator-registered historical reports only.

The caller must already be trusted local operator code. A review key binds
evidence; it is not authentication, authorization, or a review record.
"""
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime
from decimal import DecimalException
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .comparison import (ComparisonResult, StrictReviewPreview, finish_strict_review,
                         prepare_strict_review)
from .covered_research import covered_research
from .eligibility import Scope
from .history import Sport
from .manifest_store import ManifestArchive, ManifestIntegrityError
from .mobile_research import (GAME_ID, ReadSnapshot, ResearchUnavailable,
                              _SELECTOR_FIELDS, _reports, _text, _time)
from .precision import Direction


@contextmanager
def _load_selection(db: str | Path, catalog: Path, archive_path: Path,
                    game_ids: tuple[str, ...], now: datetime):
    try:
        if (type(game_ids) is not tuple or len(game_ids) not in (2, 3)
                or any(type(g) is not str or not GAME_ID.fullmatch(g) for g in game_ids)
                or len(set(game_ids)) != len(game_ids)
                or not isinstance(now, datetime) or now.utcoffset() is None):
            raise ValueError("invalid comparison selection")
        entries = _reports(catalog, 2)
        reports, revisions = [], []
        with (ManifestArchive(archive_path, read_only=True) as archive,
              archive.revision_snapshot() as read,
              closing(ReadSnapshot(db)) as snapshot, snapshot._tx()):
            for game_id in game_ids:
                raw = entries[game_id]
                if type(raw) is not dict or set(raw) != _SELECTOR_FIELDS:
                    raise ValueError("invalid archive selector")
                cutoff = _time(raw["cutoff"])
                if cutoff > now or (reports and reports[0].as_of != cutoff):
                    raise ValueError("comparison requires a common saved cutoff")
                sport, scope = Sport(raw["sport"]), Scope(raw["scope"])
                player, season = _text(raw, "player_id"), _text(raw, "season")
                revision = read(player, season, cutoff, known_by=cutoff, scope=scope)
                if revision is None or revision.manifest.sport is not sport:
                    raise ValueError("missing exact coverage")
                reports.append(covered_research(snapshot, player, game_id, _text(raw, "metric"),
                                                Direction(raw["direction"]), cutoff,
                                                revision.manifest, scope=scope))
                revisions.append(revision.sha256)
            yield snapshot, reports, revisions
    except (OSError, sqlite3.Error, KeyError, ValueError, TypeError, AttributeError,
            OverflowError, RecursionError, DecimalException, ManifestIntegrityError):
        raise ResearchUnavailable("Registered comparison evidence unavailable") from None


def _archive_key(core_key: str, revisions: list[str]) -> str:
    payload = json.dumps(["registered-review-v1", core_key, revisions], separators=(",", ":"))
    return "registered-v1:" + sha256(payload.encode("ascii")).hexdigest()


def prepare_registered_review(db: str | Path, catalog: Path, archive_path: Path,
                              game_ids: tuple[str, ...], now: datetime) -> StrictReviewPreview:
    """Build a dependency preview using only the configured selector catalog and archive."""
    with _load_selection(db, catalog, archive_path, game_ids, now) as (store, reports, revisions):
        preview = prepare_strict_review(store, reports, size=len(reports))
        if preview.key is None:
            return preview
        return replace(preview, key=_archive_key(preview.key, revisions))


def finish_registered_review(db: str | Path, catalog: Path, archive_path: Path,
                             game_ids: tuple[str, ...], now: datetime, *,
                             reviewed_key: str | None) -> ComparisonResult:
    """Re-evaluate and refuse stale evidence after a separate trusted operator review."""
    with _load_selection(db, catalog, archive_path, game_ids, now) as (store, reports, revisions):
        preview = prepare_strict_review(store, reports, size=len(reports))
        if preview.key is None:
            return ComparisonResult(None, preview.evidence, preview.reasons)
        if type(reviewed_key) is not str:
            return ComparisonResult(None, preview.evidence, ("correlation review not attested",))
        if reviewed_key != _archive_key(preview.key, revisions):
            return ComparisonResult(None, preview.evidence,
                                    ("reviewed evidence changed; prepare a new registered review",))
        return finish_strict_review(store, reports, preview.key, size=len(reports))
