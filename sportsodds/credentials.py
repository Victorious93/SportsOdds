"""Server-side environment secret resolution, not a persistent vault.

Bindings are provisioned by trusted operators, never by request payloads.
No secrets are written to the database or returned to clients.
"""
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from urllib.parse import urlsplit

from .session_policy import Profile
from .transport import Request

class CredentialError(Exception):
    """Fixed, redacted error."""

@dataclass(frozen=True)
class Binding:
    tenant_id: str
    profile_id: str
    provider_id: str
    credential_ref: str
    operation: str
    host: str
    path: str
    header: str
    environment_name: str
    bearer: bool = False

_ID_SEGMENT = "[a-z0-9]{1,64}"


def _path_matches(bound: str, actual: str) -> bool:
    """Exact match, except that a whole ``{id}`` segment in the bound path
    matches one lowercase alphanumeric segment of 1-64 characters."""
    if "{id}" not in bound:
        return actual == bound
    pattern = "/".join(_ID_SEGMENT if seg == "{id}" else re.escape(seg)
                       for seg in bound.split("/"))
    return re.fullmatch(pattern, actual) is not None


class EnvironmentCredentials:
    def __init__(self, bindings: list[Binding], environment: Mapping[str, str] | None = None):
        by_key = {}
        for b in bindings:
            key = (b.tenant_id, b.profile_id, b.operation)
            if (key in by_key or not all((*key, b.provider_id, b.credential_ref))
                    or not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", b.host)
                    or not re.fullmatch(r"(?:/(?:[A-Za-z0-9_-]+|\{id\}))+", b.path)
                    or not re.fullmatch(r"[A-Za-z0-9-]+", b.header)
                    or b.header.lower() in {"host","content-length","transfer-encoding","connection",
                                             "cookie","proxy-authorization","x-request-id","user-agent","accept"}
                    or not re.fullmatch(r"SPORTSODDS_SECRET_[A-Z0-9_]+", b.environment_name)):
                raise CredentialError("invalid credential binding")
            by_key[key] = b
        self._bindings = MappingProxyType(by_key)
        self._environment = os.environ if environment is None else environment

    def prepare(self, profile: Profile, operation: str, request: Request) -> Request:
        if request.credential is not None or request.credential_header is not None:
            raise CredentialError("caller credentials refused")
        b = self._bindings.get((profile.tenant_id, profile.profile_id, operation))
        if b is None or (b.provider_id, b.credential_ref) != (profile.provider_id, profile.credential_ref):
            raise CredentialError("credential binding unavailable")
        try:
            p = urlsplit(request.url)
            valid = (p.scheme == "https" and p.netloc == b.host and _path_matches(b.path, p.path)
                     and not p.fragment and not p.username and not p.password)
        except ValueError:
            valid = False
        if not valid:
            raise CredentialError("credential endpoint mismatch")
        secret = self._environment.get(b.environment_name)
        if not secret or not isinstance(secret, str) or len(secret) > 8192 or any(
                ord(ch) < 33 or ord(ch) > 126 for ch in secret):
            raise CredentialError("credential unavailable or invalid")
        return replace(request, allowed_hosts=frozenset({b.host}),
                       credential_header=b.header,
                       credential=("Bearer " if b.bearer else "") + secret)
