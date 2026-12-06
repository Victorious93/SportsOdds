"""Trusted, offline Chadwick snapshot importer.

Only server code may invoke this module with authenticated tenant/session
identity. Every shard must pass the persisted artifact admission gate.
No file access, network calls, canonical identity merges or global cache.
"""
import re
from dataclasses import dataclass
from datetime import datetime
from . import chadwick
from .artifacts import ArtifactAdmission

SOURCE_ID = "chadwick-register"
PURPOSE = "player-identity"
LICENSE_ID = "ODC-BY-1.0"
MAX_SNAPSHOT_BYTES = len(chadwick.SHARDS) * chadwick.MAX_SHARD_BYTES

class SnapshotDenied(ValueError):
    """Redacted snapshot refusal."""

@dataclass(frozen=True)
class ShardInput:
    grant_id: str
    body: bytes

@dataclass(frozen=True)
class AdmittedRegister:
    tenant_id: str
    session_id: str
    known_at: datetime
    acquired_at: datetime
    coverage_start: datetime
    coverage_end: datetime
    grant_ids: tuple[str, ...]
    audit_ids: tuple[int, ...]
    index: chadwick.RegisterIndex

    def lookup(self, namespace: str, external_id: str, *, as_of: datetime):
        """Conservative point-in-time lookup; internal caller must authorize use."""
        return self.index.lookup(namespace, external_id, as_of=as_of)

def import_register(admission: ArtifactAdmission, tenant_id: str,
                    session_id: str, shards: tuple[ShardInput, ...], *,
                    as_of: datetime) -> AdmittedRegister:
    """Build a scoped index from a complete, approved snapshot.

    Admission audit entries record individual checks, not successful imports.
    A later refusal does not undo those entries. No index is returned on any
    refusal. Do not cache or redistribute the returned index without a
    separate rights and access policy.
    """
    if (not isinstance(as_of,datetime) or as_of.utcoffset() is None
            or not isinstance(shards,tuple) or len(shards)!=len(chadwick.SHARDS)):
        raise SnapshotDenied("complete snapshot and aware cutoff required")
    ids=set()
    total=0
    for shard in shards:
        if (not isinstance(shard,ShardInput) or not isinstance(shard.grant_id,str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}",shard.grant_id)
                or shard.grant_id in ids or type(shard.body) is not bytes
                or not 1<=len(shard.body)<=chadwick.MAX_SHARD_BYTES):
            raise SnapshotDenied("invalid or duplicate shard input")
        ids.add(shard.grant_id)
        total+=len(shard.body)
    if total>MAX_SNAPSHOT_BYTES:
        raise SnapshotDenied("snapshot exceeds byte limit")
    accepted=[]
    filenames=set()
    metadata=None
    for shard in shards:
        result=admission.admit(tenant_id,session_id,shard.grant_id,PURPOSE,
                               shard.body,as_of=as_of)
        if not result.allowed or result.grant is None or result.body is None:
            raise SnapshotDenied("shard admission refused")
        g=result.grant
        if (g.source_id!=SOURCE_ID or g.license_id!=LICENSE_ID
                or not re.fullmatch(r"[0-9a-f]{40}",g.revision)
                or g.asset_id not in chadwick.SHARDS or g.asset_id in filenames):
            raise SnapshotDenied("unexpected source, revision, license or shard")
        expected=(g.revision,g.coverage_start,g.coverage_end)
        if metadata is not None and metadata!=expected:
            raise SnapshotDenied("mixed snapshot revision or coverage")
        metadata=expected
        filenames.add(g.asset_id)
        accepted.append((g,result))
    if filenames!=chadwick.SHARDS:
        raise SnapshotDenied("incomplete snapshot")
    revision,coverage_start,coverage_end=metadata
    artifacts=tuple(chadwick.Artifact(g.asset_id,g.sha256,r.body) for g,r in accepted)
    # The index is conservatively known at the requested admission cutoff,
    # not backdated to when an individual shard was originally acquired.
    index=chadwick.build_index(revision,as_of,artifacts)
    return AdmittedRegister(tenant_id,session_id,as_of,
                            max(g.acquired_at for g,_ in accepted),
                            coverage_start,coverage_end,
                            tuple(g.grant_id for g,_ in accepted),
                            tuple(r.audit_id for _,r in accepted),index)
