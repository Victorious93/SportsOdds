"""Append-only, cutoff-exact coverage snapshots for verified research replay.

Only a trusted publisher with independently verified participation evidence
may write here. Shape, chronology and integrity checks are not authorization
or a guarantee that the upstream evidence is correct.
"""
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .eligibility import CoverageManifest, Eligibility, Event, Scope, assemble_window
from .history import Sport

_MAX_BYTES = 4_000_000
_SCHEMA = """
CREATE TABLE IF NOT EXISTS coverage_manifest_revisions (
    revision_id INTEGER PRIMARY KEY,
    player_id TEXT NOT NULL,
    sport TEXT NOT NULL,
    season TEXT NOT NULL,
    scope TEXT NOT NULL,
    cutoff TEXT NOT NULL,
    known_at TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    body TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    UNIQUE(player_id, season, scope, cutoff, known_at)
);
CREATE TRIGGER IF NOT EXISTS coverage_manifest_no_update
BEFORE UPDATE ON coverage_manifest_revisions
BEGIN SELECT RAISE(ABORT, 'coverage manifest revisions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS coverage_manifest_no_delete
BEFORE DELETE ON coverage_manifest_revisions
BEGIN SELECT RAISE(ABORT, 'coverage manifest revisions are immutable'); END;
"""


def _time(t: datetime) -> str:
    if not isinstance(t, datetime) or t.utcoffset() is None:
        raise ValueError("timezone-aware timestamp required")
    return t.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _text(v: str) -> bool:
    return isinstance(v, str) and bool(v.strip()) and len(v) <= 1024 and all(ord(c) >= 32 for c in v)


def _identity(player_id: str, season: str, scope: Scope) -> None:
    if not _text(player_id) or not _text(season) or not isinstance(scope, Scope):
        raise ValueError("invalid manifest identity")


def _body(manifest: CoverageManifest) -> str:
    if not isinstance(manifest, CoverageManifest):
        raise ValueError("coverage manifest required")
    # Validate the shared eligibility contract without providing any statistics.
    # The resulting incomplete window is not saved or used here.
    assemble_window(manifest, "_archive_validation", ())
    def encode(value):
        if isinstance(value, datetime):
            return _time(value)
        raise TypeError("unexpected manifest field")
    body = json.dumps(asdict(manifest), default=encode, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=True)
    if len(body) > _MAX_BYTES:
        raise ValueError("manifest is too large")
    return body


def validate_archive_manifest(manifest: CoverageManifest) -> None:
    """Check the archive's content and serialization rules without opening a database."""
    _body(manifest)


def _digest(body: str, known_at: str, source_ref: str) -> str:
    envelope = json.dumps([known_at, source_ref], ensure_ascii=True, separators=(",", ":"))
    return sha256((envelope + "\n" + body).encode("ascii")).hexdigest()


def _decode(body: str) -> CoverageManifest:
    data = json.loads(body)
    data["sport"] = Sport(data["sport"])
    data["scope"] = Scope(data["scope"])
    data["cutoff"] = datetime.fromisoformat(data["cutoff"])
    data["verified_at"] = datetime.fromisoformat(data["verified_at"])
    events = []
    for e in data["events"]:
        e["sport"] = Sport(e["sport"])
        e["status"] = Eligibility(e["status"])
        e["scheduled_at"] = datetime.fromisoformat(e["scheduled_at"])
        e["known_at"] = datetime.fromisoformat(e["known_at"])
        events.append(Event(**e))
    data["events"] = tuple(events)
    return CoverageManifest(**data)


@dataclass(frozen=True)
class ManifestRevision:
    revision_id: int
    manifest: CoverageManifest
    known_at: datetime
    source_ref: str
    sha256: str


class ManifestIntegrityError(RuntimeError):
    """The selected stored revision could not be verified."""


class ManifestArchive:
    """A canonical-player SQLite archive; use one connection per worker.

    Keep the archive under the publisher's control. Replay can open it in
    read-only mode. A separate file from Store is recommended so replay can
    consume it without sharing the evaluation transaction or writer lock.
    """

    def __init__(self, path: str | Path = ":memory:", *, read_only: bool = False):
        if read_only:
            uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
            self._db = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5)
        else:
            self._db = sqlite3.connect(path, isolation_level=None, timeout=5)
        try:
            if not read_only:
                self._db.execute("PRAGMA recursive_triggers = ON")
                self._db.executescript(_SCHEMA)
            else:
                self._db.execute("PRAGMA query_only = ON")
        except BaseException:
            self._db.close()
            raise
        self._read_only = read_only

    def close(self) -> None:
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def record_trusted(self, manifest: CoverageManifest, *, known_at: datetime,
                       source_ref: str) -> int:
        """Append independently attested evidence; never infer it from stats.

        Corrections must have later knowledge timestamps for the same cutoff.
        Exact replays of a previous insert are idempotent; conflicting
        content at the same timestamp is refused.
        """
        revision, _ = self._record(manifest, publication_time=lambda: known_at,
                                   source_ref=source_ref, single_publication=False)
        return revision

    def record_admitted(self, manifest: CoverageManifest, *,
                        publication_time: Callable[[], datetime], source_ref: str,
                        consent_db: sqlite3.Connection) -> tuple[int, datetime]:
        """Sample the authorized publication time only after acquiring the archive writer."""
        if not consent_db.in_transaction:
            raise ValueError("active consent transaction required")
        return self._record(manifest, publication_time=publication_time, source_ref=source_ref,
                            single_publication=True, consent_db=consent_db)

    @contextmanager
    def _write(self, consent_db: sqlite3.Connection | None):
        if consent_db is not None:
            archive_path = self._db.execute("PRAGMA database_list").fetchone()[2]
            consent_path = consent_db.execute("PRAGMA database_list").fetchone()[2]
            # Separate :memory: connections are distinct. A shared disk database
            # must use the existing writer rather than lock itself on another connection.
            if (consent_db is self._db or
                    (archive_path and consent_path and Path(archive_path).samefile(consent_path))):
                yield consent_db
                return
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield self._db
            self._db.execute("COMMIT")
        except BaseException:
            self._db.rollback()
            raise

    def _record(self, manifest: CoverageManifest, *, publication_time: Callable[[], datetime],
                source_ref: str, single_publication: bool,
                consent_db: sqlite3.Connection | None = None) -> tuple[int, datetime]:
        if self._read_only:
            raise ValueError("manifest archive is read-only")
        body = _body(manifest)
        if not _text(source_ref):
            raise ValueError("trusted source reference required")
        cutoff = _time(manifest.cutoff)
        key = (manifest.player_id, manifest.season, manifest.scope.value, cutoff)
        with self._write(consent_db) as db:
            known_at = publication_time()
            stamp = _time(known_at)
            if stamp < _time(manifest.verified_at) or known_at > datetime.now(timezone.utc):
                raise ValueError("invalid manifest knowledge timestamp")
            digest = _digest(body, stamp, source_ref)
            prior_sport = db.execute(
                "SELECT sport FROM coverage_manifest_revisions WHERE player_id=? LIMIT 1",
                (manifest.player_id,),
            ).fetchone()
            if prior_sport and prior_sport[0] != manifest.sport.value:
                raise ValueError("canonical player cannot change sport")
            prior = db.execute("""
                SELECT revision_id, sha256, body, source_ref FROM coverage_manifest_revisions
                WHERE player_id=? AND season=? AND scope=? AND cutoff=? AND known_at=?
            """, (*key, stamp)).fetchone()
            if prior:
                if prior[1:] != (digest, body, source_ref):
                    raise ValueError("conflicting revision at the same knowledge timestamp")
                revision_id = prior[0]
            else:
                if single_publication and db.execute("""
                    SELECT 1 FROM coverage_manifest_revisions
                    WHERE player_id=? AND season=? AND scope=? AND cutoff=? AND source_ref=?
                    LIMIT 1
                """, (*key, source_ref)).fetchone() is not None:
                    raise ValueError("coverage artifact already published")
                latest = db.execute("""
                    SELECT MAX(known_at) FROM coverage_manifest_revisions
                    WHERE player_id=? AND season=? AND scope=? AND cutoff=?
                """, key).fetchone()[0]
                if latest is not None and stamp <= latest:
                    raise ValueError("correction must have a later knowledge timestamp")
                revision_id = db.execute("""
                    INSERT INTO coverage_manifest_revisions
                    (player_id,sport,season,scope,cutoff,known_at,source_ref,body,sha256)
                    VALUES (?,?,?,?,?,?,?,?,?)
                """, (manifest.player_id, manifest.sport.value, manifest.season,
                       manifest.scope.value, cutoff, stamp, source_ref, body, digest)).lastrowid
        return revision_id, known_at

    def read_revision(self, player_id: str, season: str, cutoff: datetime, *,
                      known_by: datetime, scope: Scope = Scope.ALL) -> ManifestRevision | None:
        """Read the latest revision of an exact snapshot, known by an audit time."""
        _identity(player_id, season, scope)
        key = (player_id, season, scope.value, _time(cutoff))
        row = self._db.execute("""
            SELECT revision_id,sport,known_at,source_ref,body,sha256
            FROM coverage_manifest_revisions
            WHERE player_id=? AND season=? AND scope=? AND cutoff=? AND known_at<=?
            ORDER BY known_at DESC LIMIT 1
        """, (*key, _time(known_by))).fetchone()
        if row is None:
            return None
        revision, sport, stamp, ref, body, digest = row
        try:
            if len(body) > _MAX_BYTES or _digest(body, stamp, ref) != digest:
                raise ValueError("digest mismatch")
            known = datetime.fromisoformat(stamp)
            # The SQL ordering is only chronological for the exact UTC storage form.
            if stamp != _time(known) or known > known_by:
                raise ValueError("revision knowledge time mismatch")
            manifest = _decode(body)
            if ((manifest.player_id, manifest.season, manifest.scope.value, _time(manifest.cutoff)) != key
                    or manifest.sport.value != sport or _time(manifest.verified_at) > stamp
                    or not _text(ref) or _body(manifest) != body):
                raise ValueError("revision metadata mismatch")
            return ManifestRevision(revision, manifest, known, ref, digest)
        except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
            raise ManifestIntegrityError("stored coverage manifest is invalid") from None

    def manifest_at(self, player_id: str, season: str, cutoff: datetime, *,
                    scope: Scope = Scope.ALL) -> CoverageManifest | None:
        """Replay callback: exact cutoff, no later or older snapshot substitution."""
        revision = self.read_revision(player_id, season, cutoff, known_by=cutoff, scope=scope)
        return revision.manifest if revision else None

    @contextmanager
    def revision_snapshot(self):
        """Pin the archive view for a bounded batch of exact revision reads."""
        if self._db.in_transaction:
            raise ValueError("archive already has an open transaction")
        self._db.execute("BEGIN")
        active = True
        try:
            self._db.execute("SELECT revision_id FROM coverage_manifest_revisions LIMIT 1").fetchone()

            def read(player_id, season, cutoff, *, known_by, scope=Scope.ALL):
                if not active or not self._db.in_transaction:
                    raise RuntimeError("replay snapshot is closed")
                return self.read_revision(player_id, season, cutoff, known_by=known_by, scope=scope)

            yield read
        finally:
            active = False
            self._db.rollback()

    @contextmanager
    def replay_snapshot(self, *, scope: Scope = Scope.ALL):
        """Pin one archive view for all candidates in a single replay run."""
        if not isinstance(scope, Scope):
            raise ValueError("invalid manifest scope")
        with self.revision_snapshot() as read:
            def manifest_at(player_id, season, cutoff):
                revision = read(player_id, season, cutoff, known_by=cutoff, scope=scope)
                return revision.manifest if revision else None

            yield manifest_at
