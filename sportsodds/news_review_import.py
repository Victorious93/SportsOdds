"""Publish a trusted, offline no-material-news review into one tenant's store.

The operator independently reviews evidence and approves the exact bytes.
This module accepts no network client, discovery result, or publisher content.
"""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
import stat
import sys

from .artifacts import ArtifactAdmission
from .evidence_time import parse_evidence_time
from .store import OPERATOR_REVIEWED_NEWS

PURPOSE = "reviewed-empty-news"
SOURCE_ID = OPERATOR_REVIEWED_NEWS
MAX_BYTES = 64 * 1024
MAX_PLAYERS = 64
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


class NewsReviewDenied(ValueError):
    """Redacted refusal to publish a news review."""


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _parse(body: bytes) -> tuple[datetime, dict[str, str]]:
    data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
    if (type(data) is not dict or set(data) != {"version", "reviewed_at", "players"}
            or type(data["version"]) is not int or data["version"] != 1):
        raise ValueError("unknown schema")
    stamp, players = data["reviewed_at"], data["players"]
    if (type(players) is not dict or not 1 <= len(players) <= MAX_PLAYERS
            or any(not _ID.fullmatch(player) for player in players)):
        raise ValueError("invalid scope")
    if any(not isinstance(note, str) or not note.strip() or not note.isprintable()
           or len(note) > 300 for note in players.values()):
        raise ValueError("invalid review note")
    return parse_evidence_time(stamp), players


def preview_news_review(body: bytes) -> dict:
    """Check shape and fingerprint exact bytes without admission or publication."""
    try:
        if type(body) is not bytes or not 1 <= len(body) <= MAX_BYTES:
            raise ValueError("invalid size or type")
        reviewed_at, players = _parse(body)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise NewsReviewDenied("Invalid offline news review") from None
    return {
        "status": "shape_valid_not_approved",
        "sha256": sha256(body).hexdigest(),
        "reviewed_at": reviewed_at.isoformat(),
        "player_count": len(players),
    }


@dataclass(frozen=True)
class PublishedNewsReview:
    fetch_id: int
    admission_audit_id: int
    known_at: datetime


class NewsReviewPublisher:
    """Server-only helper, bound to a tenant's dedicated research store.

    The server supplies the authenticated operator's session ID. Do not bind
    a second tenant to the same store: research observations are tenant-local.
    """

    def __init__(self, admission: ArtifactAdmission, *, tenant_id: str):
        if not isinstance(tenant_id, str) or not _ID.fullmatch(tenant_id):
            raise ValueError("invalid tenant")
        self._admission = admission
        self._tenant = tenant_id

    def publish(self, session_id: str, grant_id: str, body: bytes) -> PublishedNewsReview:
        """Record one digest-matched review at server publication time.

        A duplicate cannot refresh a check even under a new grant. An allowed
        admission audit records permission to inspect bytes, not publication.
        """
        if type(body) is not bytes or not 1 <= len(body) <= MAX_BYTES:
            raise NewsReviewDenied("invalid news review size or type")
        store = self._admission.store
        if store.db.in_transaction:
            raise NewsReviewDenied("news review publication requires its own authorization transaction")
        try:
            requested_at = self._admission.clock()
            admitted = self._admission.admit(self._tenant, session_id, grant_id, PURPOSE,
                                             body, as_of=requested_at)
        except (TypeError, ValueError):
            raise NewsReviewDenied("news review admission refused") from None
        grant = admitted.grant
        if (not admitted.allowed or grant is None or admitted.body is None
                or grant.source_id != SOURCE_ID):
            raise NewsReviewDenied("news review artifact or producer not approved")

        try:
            reviewed_at, players = _parse(admitted.body)
            if not grant.coverage_start <= reviewed_at <= grant.coverage_end:
                raise ValueError("review time outside approved coverage")
            # Store transactions are serialized for this SQLite database.
            with store._tx():
                known_at = self._admission.clock()
                # Compare instants, not the repeated local wall time during DST.
                if known_at.utcoffset() is None:
                    raise ValueError("invalid publication clock")
                published_utc = known_at.astimezone(timezone.utc)
                requested_utc = requested_at.astimezone(timezone.utc)
                audit = store.db.execute("""
                    SELECT attempted_at FROM artifact_admission_audit
                    WHERE audit_id = ? AND tenant_id = ? AND session_id = ?
                      AND grant_id = ? AND purpose = ? AND outcome = 'allowed'
                """, (admitted.audit_id, self._tenant, session_id, grant.grant_id, PURPOSE)).fetchone()
                if (audit is None or not requested_utc
                        <= parse_evidence_time(audit[0]).astimezone(timezone.utc)
                        <= published_utc < grant.expires_at):
                    raise ValueError("publication time outside admission window")
                # Byte admission is audited separately. Publishing evidence is
                # a new side effect and must use consent current at commit.
                if store.db.execute("""
                    SELECT 1 FROM artifact_grants AS grant
                    JOIN sessions AS session ON session.session_id = grant.session_id
                        AND session.tenant_id = grant.tenant_id
                    WHERE grant.grant_id = ? AND grant.tenant_id = ?
                      AND grant.session_id = ? AND grant.purpose = ?
                      AND grant.source_id = ? AND grant.digest = ?
                      AND grant.revoked_at IS NULL AND session.enabled = 1
                """, (grant.grant_id, self._tenant, session_id, PURPOSE,
                      SOURCE_ID, grant.sha256)).fetchone() is None:
                    raise ValueError("news review approval no longer current")
                ref = f"admitted:sha256:{grant.sha256}"
                if store.db.execute("SELECT 1 FROM fetches WHERE provider_id = ? AND source_ref = ? LIMIT 1",
                                    (SOURCE_ID, ref)).fetchone():
                    raise ValueError("review already published")
                fetch_id = store.record_news(SOURCE_ID, ref, known_at, list(players), [],
                                             reviewed_empty=players, reviewed_at=reviewed_at)
        except (TypeError, ValueError, OverflowError, RecursionError):
            raise NewsReviewDenied("news review not publishable") from None
        return PublishedNewsReview(fetch_id, admitted.audit_id, known_at)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Check saved news review format without approving it.")
    parser.add_argument("file", help="Local offline review JSON file")
    args = parser.parse_args(argv)
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(args.file, flags), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise OSError("not a regular file")
            result = preview_news_review(stream.read(MAX_BYTES + 1))
    except (OSError, ValueError):
        print("Offline news review unavailable", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
