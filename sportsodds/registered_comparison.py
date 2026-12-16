"""Offline comparison review of operator-registered historical reports only.

The caller must already be trusted local operator code. A review key binds
evidence; it is not authentication, authorization, or a review record.
"""
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import DecimalException
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from .comparison import (ComparisonResult, StrictReviewPreview, finish_strict_review,
                         prepare_strict_review)
from .covered_research import covered_research
from .eligibility import Scope
from .history import Sport
from .manifest_store import ManifestArchive, ManifestIntegrityError
from .mobile_research import (GAME_ID, ReadSnapshot, ResearchUnavailable,
                              _SELECTOR_FIELDS, _reports, _text, _time, _unique)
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


_APPROVAL_NAME = "comparison-review.json"
_APPROVAL_LIMIT = 512
_APPROVAL_AGE = timedelta(minutes=30)
_APPROVAL_KEY = re.compile(r"registered-v1:[0-9a-f]{64}")


def _local_approval(directory: Path, now: datetime) -> tuple[str, datetime] | None:
    """Read an explicit local decision, not an HTTP credential."""
    try:
        if (os.name != "posix" or not hasattr(os, "O_NOFOLLOW")
                or not directory.is_absolute() or now.utcoffset() is None):
            return None
        flags = os.O_RDONLY | os.O_NOFOLLOW
        directory_fd = os.open(directory, flags | os.O_DIRECTORY)
        try:
            info = os.fstat(directory_fd)
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                return None
            file_fd = os.open(_APPROVAL_NAME, flags | os.O_NONBLOCK, dir_fd=directory_fd)
            try:
                info = os.fstat(file_fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or info.st_mode & 0o077 or info.st_nlink != 1
                        or not 0 < info.st_size <= _APPROVAL_LIMIT):
                    return None
                raw = os.read(file_fd, _APPROVAL_LIMIT + 1)
                if len(raw) != info.st_size:
                    return None
            finally:
                os.close(file_fd)
        finally:
            os.close(directory_fd)
        approval = json.loads(raw, object_pairs_hook=_unique)
        if (type(approval) is not dict or set(approval) != {"version", "reviewed_key", "reviewed_at"}
                or type(approval["version"]) is not int or approval["version"] != 1
                or type(approval["reviewed_key"]) is not str
                or not _APPROVAL_KEY.fullmatch(approval["reviewed_key"])):
            return None
        reviewed_at = _time(approval["reviewed_at"])
        if not timedelta(0) <= now - reviewed_at <= _APPROVAL_AGE:
            return None
        return approval["reviewed_key"], reviewed_at
    except (OSError, TypeError, ValueError, AttributeError, OverflowError, RecursionError):
        return None


def finish_locally_approved_review(db: str | Path, catalog: Path, archive_path: Path,
                                   game_ids: tuple[str, ...], *, approval_dir: Path,
                                   clock=lambda: datetime.now(timezone.utc)) -> ComparisonResult:
    """Use a private, short-lived approval from the dedicated local operator account.

    All paths and the optional clock are trusted operator configuration. Neither
    this function nor the underlying key should be used to authenticate clients.
    The approval is reread just before returning any successful comparison.
    """
    now = clock()
    approval = _local_approval(approval_dir, now)
    denied = ComparisonResult(None, (), ("current local operator approval required",))
    if approval is None:
        return denied
    result = finish_registered_review(db, catalog, archive_path, game_ids, now,
                                      reviewed_key=approval[0])
    if result.comparison is None:
        return result
    release_at = clock()
    # A ZoneInfo clock can repeat the same local hour on a fall-back day.
    if (_local_approval(approval_dir, release_at) != approval
            or release_at.astimezone(timezone.utc) < now.astimezone(timezone.utc)):
        return denied
    return result
