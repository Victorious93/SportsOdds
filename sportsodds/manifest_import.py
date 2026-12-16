"""Offline format preview and server-only publication of coverage evidence."""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
import sqlite3
import stat
import sys

from .artifacts import ArtifactAdmission
from .eligibility import CoverageManifest, Eligibility, Event, Scope, assemble_window
from .evidence_time import parse_evidence_time as _timestamp
from .history import Sport
from .manifest_store import ManifestArchive, validate_archive_manifest

PURPOSE = "coverage-manifest"
MAX_BYTES = 1024 * 1024
MAX_EVENTS = 512
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_FIELDS = frozenset(("version", "player_id", "sport", "season", "scope", "cutoff",
                     "verified_at", "universe_source", "universe_complete", "events"))
_EVENT = frozenset(("game_id", "scheduled_at", "status", "reason", "source_ref", "known_at"))


class PublicationDenied(ValueError):
    """Redacted refusal to publish a new immutable coverage revision."""


def _pairs(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate JSON name")
        result[k] = v
    return result


def _fields(value, allowed):
    if type(value) is not dict or set(value) != allowed:
        raise ValueError("unexpected schema")


def _id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("invalid opaque identifier")
    return value


def _text(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 1024
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("invalid source text")
    return value


def _parse(body: bytes) -> CoverageManifest:
    data = json.loads(body.decode("utf-8"), object_pairs_hook=_pairs)
    _fields(data, _FIELDS)
    if (type(data["version"]) is not int or data["version"] != 1
            or type(data["universe_complete"]) is not bool
            or type(data["events"]) is not list or len(data["events"]) > MAX_EVENTS):
        raise ValueError("invalid manifest version or limits")
    sport, season = Sport(data["sport"]), _id(data["season"])
    events = []
    for row in data["events"]:
        _fields(row, _EVENT)
        events.append(Event(_id(row["game_id"]), sport, season, _timestamp(row["scheduled_at"]),
                            Eligibility(row["status"]), _text(row["reason"]),
                            _text(row["source_ref"]), _timestamp(row["known_at"])))
    return CoverageManifest(_id(data["player_id"]), sport, season, Scope(data["scope"]),
                            _timestamp(data["cutoff"]), tuple(events), _text(data["universe_source"]),
                            _timestamp(data["verified_at"]), data["universe_complete"])


def preview_coverage_manifest(body: bytes, *, include_window: bool = False) -> dict:
    """Validate archive shape and fingerprint bytes, without approval or publication."""
    try:
        if type(body) is not bytes or not 1 <= len(body) <= MAX_BYTES:
            raise ValueError("invalid size or type")
        manifest = _parse(body)
        validate_archive_manifest(manifest)
        window = assemble_window(manifest, "_manifest_preview", ()) if include_window else None
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise PublicationDenied("Invalid offline coverage manifest") from None
    result = {
        "status": "shape_valid_not_approved",
        "sha256": sha256(body).hexdigest(),
        "event_count": len(manifest.events),
    }
    if window is not None:
        result["claimed_window"] = {
            "status": "unambiguous_from_claims" if window.eligibility_complete else "withheld",
            "selected_candidate_count": len(window.expected_game_ids),
            "eligibility_reasons": list(window.eligibility_reasons),
        }
    return result


@dataclass(frozen=True)
class PublishedManifest:
    revision_id: int
    admission_audit_id: int
    known_at: datetime


class ManifestPublisher:
    """Bind one tenant's private archive and a server-only producer allowlist.

    The authenticated operator selects a dedicated tenant archive and derives
    session_id from server auth. No files or HTTP clients are accepted. Do not
    bind two tenants to the same archive: its keys are intentionally tenant-local.
    """

    def __init__(self, admission: ArtifactAdmission, archive: ManifestArchive, *,
                 tenant_id: str, trusted_source_ids: frozenset[str]):
        if type(trusted_source_ids) is not frozenset or not trusted_source_ids:
            raise ValueError("explicit independent coverage producers required")
        self._tenant = _id(tenant_id)
        self._sources = frozenset(_id(source) for source in trusted_source_ids)
        self._admission = admission
        self._archive = archive

    def publish(self, session_id: str, grant_id: str, body: bytes) -> PublishedManifest:
        """Accept one digest-matched purpose grant and publish at actual server time.

        No caller timestamp can make a late admission visible to an earlier replay.
        An admission audit entry describes the check, not a successful publication.
        """
        if type(body) is not bytes or not 1 <= len(body) <= MAX_BYTES:
            raise PublicationDenied("invalid coverage artifact size or type")
        store = self._admission.store
        if store.db.in_transaction:
            raise PublicationDenied("coverage publication requires its own authorization transaction")
        try:
            requested_at = self._admission.clock()
            result = self._admission.admit(self._tenant, session_id, grant_id, PURPOSE,
                                           body, as_of=requested_at)
        except (TypeError, ValueError):
            raise PublicationDenied("coverage artifact admission refused") from None
        grant = result.grant
        if (not result.allowed or grant is None or result.body is None
                or grant.source_id not in self._sources):
            raise PublicationDenied("coverage artifact or producer not approved")

        try:
            manifest = _parse(result.body)
            if manifest.verified_at > grant.acquired_at or any(
                not (grant.coverage_start <= event.scheduled_at <= grant.coverage_end)
                for event in manifest.events
            ):
                raise ValueError("evidence falls outside the source attestation")
            def publication_time() -> datetime:
                known_at = self._admission.clock()
                if not isinstance(known_at, datetime) or known_at.utcoffset() is None:
                    raise ValueError("invalid publication clock")
                # The consent writer lock covers both the audit lookup and publication.
                audit = store.db.execute("""
                    SELECT attempted_at FROM artifact_admission_audit
                    WHERE audit_id = ? AND tenant_id = ? AND session_id = ?
                      AND grant_id = ? AND purpose = ? AND outcome = 'allowed'
                """, (result.audit_id, self._tenant, session_id, grant.grant_id, PURPOSE)).fetchone()
                requested_utc = requested_at.astimezone(timezone.utc)
                published_utc = known_at.astimezone(timezone.utc)
                if (audit is None or not requested_utc
                        <= _timestamp(audit[0]).astimezone(timezone.utc)
                        <= published_utc < grant.expires_at):
                    raise ValueError("publication time outside admission window")
                return known_at

            # Hold the consent writer lock until publication has committed.
            # For a combined database, the archive writes in this transaction.
            with store._tx():
                if store.db.execute("""
                    SELECT 1 FROM artifact_grants AS g
                    JOIN sessions AS s ON s.session_id = g.session_id AND s.tenant_id = g.tenant_id
                    WHERE g.grant_id = ? AND g.tenant_id = ? AND g.session_id = ?
                      AND g.purpose = ? AND g.source_id = ? AND g.digest = ?
                      AND g.revoked_at IS NULL AND s.enabled = 1
                """, (grant.grant_id, self._tenant, session_id, PURPOSE,
                      grant.source_id, grant.sha256)).fetchone() is None:
                    raise ValueError("coverage approval no longer current")
                ref = (f"admitted:{grant.source_id}/{grant.revision}/{grant.asset_id}"
                       f"#sha256:{grant.sha256}")
                revision, known_at = self._archive.record_admitted(
                    manifest, publication_time=publication_time, source_ref=ref, consent_db=store.db)
        except (TypeError, ValueError, OverflowError, RecursionError, OSError, sqlite3.Error):
            raise PublicationDenied("coverage artifact not publishable") from None
        return PublishedManifest(revision, result.audit_id, known_at)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Check a saved coverage manifest without approving it.")
    parser.add_argument("--window", action="store_true", help="Summarize the candidate window from manifest claims only")
    parser.add_argument("file", help="Local offline coverage manifest JSON")
    args = parser.parse_args(argv)
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(args.file, flags), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise OSError("not a regular file")
            result = preview_coverage_manifest(stream.read(MAX_BYTES + 1), include_window=args.window)
    except (OSError, ValueError):
        print("Offline coverage manifest unavailable", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
