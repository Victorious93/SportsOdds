"""Trusted offline artifact admission, separate from HTTP quota accounting.

The operator verifies source rights and acquisition before approval. A digest
alone is not proof of provenance or permission. No file paths or network IO.
"""
import hashlib
import hmac
import json
import re
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from .store import Store, _ts

MAX_BYTES = 32 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_DIGEST = re.compile(r"[0-9a-f]{64}")

def _id(value):
    if not isinstance(value,str) or not _ID.fullmatch(value):
        raise ValueError("invalid opaque identifier")
    return value

def _text(value):
    if (not isinstance(value,str) or not value.strip() or len(value)>512
            or any(ord(c)<32 or ord(c)==127 for c in value)):
        raise ValueError("invalid review metadata")
    return value

def _now():
    return datetime.now(timezone.utc)

@dataclass(frozen=True)
class ArtifactGrant:
    grant_id: str
    tenant_id: str
    session_id: str
    source_id: str
    revision: str
    asset_id: str
    purpose: str
    sha256: str
    max_bytes: int
    license_id: str
    review_ref: str
    reviewer_id: str
    acquired_at: datetime
    coverage_start: datetime
    coverage_end: datetime
    expires_at: datetime
    rights_verified: bool = False

@dataclass(frozen=True)
class Admission:
    audit_id: int
    allowed: bool
    reason: str
    grant: ArtifactGrant | None = None
    body: bytes | None = None

class ArtifactAdmission:
    def __init__(self, store: Store, *, clock=_now):
        self.store, self.clock = store,clock
        with store._tx():
            store.db.execute("""CREATE TABLE IF NOT EXISTS artifact_grants (
                grant_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL,
                session_id TEXT NOT NULL, source_id TEXT NOT NULL,
                revision TEXT NOT NULL, asset_id TEXT NOT NULL,
                purpose TEXT NOT NULL, digest TEXT NOT NULL,
                metadata TEXT NOT NULL, approved_at TEXT NOT NULL,
                revoked_at TEXT)""")
            store.db.execute("""CREATE TABLE IF NOT EXISTS artifact_admission_audit (
                audit_id INTEGER PRIMARY KEY, grant_id TEXT NOT NULL,
                tenant_id TEXT NOT NULL, session_id TEXT NOT NULL,
                purpose TEXT NOT NULL, attempted_at TEXT NOT NULL,
                outcome TEXT NOT NULL, reason TEXT NOT NULL)""")
            for action in ("UPDATE","DELETE"):
                store.db.execute(f"""CREATE TRIGGER IF NOT EXISTS artifact_audit_no_{action.lower()}
                    BEFORE {action} ON artifact_admission_audit BEGIN
                    SELECT RAISE(ABORT,'artifact audit is append-only'); END""")

    def approve(self, grant: ArtifactGrant):
        """Privileged operator-only provisioning, not a client-facing method."""
        for v in (grant.grant_id,grant.tenant_id,grant.session_id,grant.source_id,
                  grant.revision,grant.asset_id,grant.purpose,grant.reviewer_id):
            _id(v)
        for v in (grant.license_id,grant.review_ref):
            _text(v)
        if not isinstance(grant.sha256,str) or not _DIGEST.fullmatch(grant.sha256):
            raise ValueError("expected SHA-256 required")
        if type(grant.max_bytes) is not int or not 1<=grant.max_bytes<=MAX_BYTES:
            raise ValueError("invalid byte limit")
        if grant.rights_verified is not True:
            raise ValueError("source rights not verified")
        now=_ts(self.clock())
        fields=asdict(grant)
        for k in ("acquired_at","coverage_start","coverage_end","expires_at"):
            fields[k]=_ts(fields[k])
        if not (fields["coverage_start"]<=fields["coverage_end"]<=fields["acquired_at"]
                <=now<fields["expires_at"]):
            raise ValueError("invalid acquisition, coverage or approval chronology")
        metadata=json.dumps(fields,sort_keys=True,separators=(",",":"))
        with self.store._tx():
            session=self.store.load_session(grant.session_id)
            if session is None or session.tenant_id!=grant.tenant_id or not session.enabled:
                raise ValueError("session not authorized")
            db=self.store.db
            old=db.execute("SELECT metadata,revoked_at FROM artifact_grants WHERE grant_id=?",
                           (grant.grant_id,)).fetchone()
            if old is not None:
                if old!=(metadata,None):
                    raise ValueError("grant conflict or revoked")
                return
            conflict=db.execute("""SELECT 1 FROM artifact_grants WHERE source_id=? AND revision=?
                 AND asset_id=? AND digest<>? LIMIT 1""",
                 (grant.source_id,grant.revision,grant.asset_id,grant.sha256)).fetchone()
            if conflict:
                raise ValueError("immutable source revision digest conflict")
            db.execute("""INSERT INTO artifact_grants VALUES (?,?,?,?,?,?,?,?,?,?,NULL)""",
                (grant.grant_id,grant.tenant_id,grant.session_id,grant.source_id,grant.revision,
                 grant.asset_id,grant.purpose,grant.sha256,metadata,now))

    def revoke(self, tenant_id: str, grant_id: str) -> bool:
        """Privileged operator-only, permanent revocation for future admissions."""
        with self.store._tx():
            cur=self.store.db.execute("""UPDATE artifact_grants SET revoked_at=?
                WHERE tenant_id=? AND grant_id=? AND revoked_at IS NULL""",
                (_ts(self.clock()),_id(tenant_id),_id(grant_id)))
            return cur.rowcount==1

    def admit(self, tenant_id: str, session_id: str, grant_id: str,
              purpose: str, body: bytes, *, as_of: datetime) -> Admission:
        """Trusted server passes authenticated identity; cutoff cannot predate approval.

        An accepted immutable bytes object may be passed to an internal parser
        immediately. Revocation fences subsequent admissions, not old copies.
        """
        for v in (tenant_id,session_id,grant_id,purpose):
            _id(v)
        now=_ts(self.clock())
        cutoff=_ts(as_of)
        with self.store._tx():
            db=self.store.db
            def result(reason,grant=None):
                allowed=grant is not None
                audit=db.execute("INSERT INTO artifact_admission_audit "
                    "(grant_id,tenant_id,session_id,purpose,attempted_at,outcome,reason) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (grant_id,tenant_id,session_id,purpose,now,
                     "allowed" if allowed else "denied",reason)).lastrowid
                return Admission(audit,allowed,reason,grant,body if allowed else None)
            session=self.store.load_session(session_id)
            row=db.execute("""SELECT metadata,approved_at,revoked_at FROM artifact_grants
                WHERE grant_id=? AND tenant_id=? AND session_id=? AND purpose=?""",
                (grant_id,tenant_id,session_id,purpose)).fetchone()
            if session is None or session.tenant_id!=tenant_id or not session.enabled or row is None:
                return result("access_denied")
            if row[2] is not None:
                return result("revoked")
            data=json.loads(row[0])
            if not row[1]<=cutoff<=now or now>=data["expires_at"] or cutoff>=data["expires_at"]:
                return result("approval_not_current_at_cutoff")
            if type(body) is not bytes or not 1<=len(body)<=data["max_bytes"]:
                return result("invalid_payload_size_or_type")
            if not hmac.compare_digest(hashlib.sha256(body).hexdigest(),data["sha256"]):
                return result("digest_mismatch")
            for k in ("acquired_at","coverage_start","coverage_end","expires_at"):
                data[k]=datetime.fromisoformat(data[k])
            return result("admitted",ArtifactGrant(**data))
