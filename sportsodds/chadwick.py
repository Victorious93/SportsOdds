"""Read-only Chadwick public Register adapter; no network or store mutation.

Internal parser for trusted, already authorized artifact acquisition. A digest
checks integrity, not rights or source authenticity. Never expose directly to
untrusted callers or treat a match as a canonical player merge.
"""
import csv
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Mapping
from uuid import UUID

SOURCE = "https://github.com/chadwickbureau/register"
ATTRIBUTION = "Chadwick Baseball Bureau Persons Register (ODC-BY 1.0)"
LICENSE_URL = "https://opendatacommons.org/licenses/by/1-0/"
SHARDS = frozenset(f"people-{n}.csv" for n in "0123456789abcdef")
MAX_SHARD_BYTES = 16 * 1024 * 1024
MAX_SHARD_ROWS = 100_000
MAX_TOTAL_ROWS = 500_000
NAMESPACES = ("key_mlbam", "key_retro", "key_bbref", "key_bbref_minors",
              "key_fangraphs")
REQUIRED = frozenset(("key_uuid", *NAMESPACES))
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_UUID = re.compile(r"(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})")


@dataclass(frozen=True)
class Artifact:
    filename: str
    sha256: str
    body: bytes


@dataclass(frozen=True)
class RegisterIndex:
    revision: str
    retrieved_at: datetime
    digests: tuple[tuple[str, str], ...]
    rows: int
    matches: Mapping[tuple[str, str], tuple[str, ...]]

    @property
    def source_ref(self) -> str:
        return f"{SOURCE}/tree/{self.revision}/data"

    def lookup(self, namespace: str, external_id: str, *, as_of: datetime) -> tuple[str, ...]:
        """Zero, one, or several observed UUIDs; never resolve ambiguity."""
        if as_of.utcoffset() is None or as_of < self.retrieved_at:
            raise ValueError("snapshot not known at requested cutoff")
        _validate_id(namespace, external_id)
        return self.matches.get((namespace, external_id), ())


def _validate_id(namespace: str, value: str) -> None:
    if namespace not in NAMESPACES or not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("invalid source namespace or identifier")
    if namespace == "key_mlbam" and (not value.isascii() or not value.isdecimal()
                                      or value.startswith("0")):
        raise ValueError("MLBAM identifier must be a positive canonical integer")


def _parse(artifact: Artifact):
    if (not isinstance(artifact.body, bytes) or not artifact.body
            or len(artifact.body) > MAX_SHARD_BYTES):
        raise ValueError("invalid shard byte size")
    if (not _HEX64.fullmatch(artifact.sha256)
            or hashlib.sha256(artifact.body).hexdigest() != artifact.sha256):
        raise ValueError("shard digest mismatch")
    reader = csv.DictReader(io.StringIO(artifact.body.decode("utf-8-sig"), newline=""),
                            strict=True)
    fields = reader.fieldnames
    if (not fields or len(fields) > 128 or len(fields) != len(set(fields))
            or not REQUIRED.issubset(fields)):
        raise ValueError("unexpected Register schema")
    for i, row in enumerate(reader, 1):
        if i > MAX_SHARD_ROWS:
            raise ValueError("shard row limit exceeded")
        if None in row or any(v is None for v in row.values()):
            raise ValueError("malformed Register row")
        raw = row["key_uuid"]
        if not _UUID.fullmatch(raw):
            raise ValueError("invalid Register UUID")
        uid = str(UUID(raw))
        pairs = []
        for namespace in NAMESPACES:
            value = row[namespace]
            if value:
                _validate_id(namespace, value)
                pairs.append((namespace, value))
        yield uid, pairs


def build_index(revision: str, retrieved_at: datetime,
                artifacts: tuple[Artifact, ...]) -> RegisterIndex:
    """Build one immutable index from all 16 files at one trusted revision.

    The caller must independently verify that all bytes came from that commit,
    acquisition rights, actual retrieval time and manifest integrity. UUIDs
    may have multiple source IDs; source collisions are returned as ambiguous.
    """
    if not _HEX40.fullmatch(revision) or retrieved_at.utcoffset() is None:
        raise ValueError("commit SHA and aware retrieval time required")
    if len(artifacts) != len(SHARDS) or {a.filename for a in artifacts} != SHARDS:
        raise ValueError("exactly one of every Register shard required")
    matches: dict[tuple[str, str], set[str]] = {}
    seen: set[str] = set()
    for artifact in artifacts:
        for uid, pairs in _parse(artifact):
            if uid in seen:
                raise ValueError("duplicate Register UUID")
            seen.add(uid)
            if len(seen) > MAX_TOTAL_ROWS:
                raise ValueError("Register row limit exceeded")
            for pair in pairs:
                matches.setdefault(pair, set()).add(uid)
    if not seen:
        raise ValueError("empty Register snapshot")
    return RegisterIndex(revision, retrieved_at,
                         tuple(sorted((a.filename, a.sha256) for a in artifacts)),
                         len(seen),
                         MappingProxyType({k: tuple(sorted(v)) for k, v in matches.items()}))
