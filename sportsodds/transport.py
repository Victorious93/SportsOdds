"""Bounded, fail-closed HTTPS GET transport (stdlib only).

No provider-specific endpoints live here. Guarantees:
- HTTPS only, exact-host allow-list per request, no redirects (a redirect
  could carry credentials to another host).
- Credentials travel only in a request header and never appear in errors.
  URLs carrying credential-like query parameters are refused.
- Timeout and a hard response-size cap; oversize bodies are rejected, not
  truncated.
- Every request carries a caller-visible request ID.
"""
import uuid
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlsplit

MAX_BYTES_LIMIT = 8 * 1024 * 1024
CREDENTIAL_PARAMS = frozenset({"api_key", "apikey", "key", "token", "access_token",
                               "auth", "secret", "password", "client_secret"})


class TransportError(Exception):
    """Redacted failure. Message never includes headers or credentials."""


@dataclass(frozen=True)
class Request:
    url: str
    allowed_hosts: frozenset[str]
    credential_header: str | None = None
    credential: str | None = field(default=None, repr=False)
    timeout_s: float = 10.0
    max_bytes: int = 1024 * 1024
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)


@dataclass(frozen=True)
class Response:
    request_id: str
    url: str
    status: int
    body: bytes


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise TransportError(f"redirect {code} refused")


def _opener():
    # Explicit handlers: no redirect following, proxies from environment.
    return urllib.request.build_opener(_NoRedirect())


def validate(req: Request) -> None:
    parts = urlsplit(req.url)
    if parts.scheme != "https" or not parts.hostname:
        raise TransportError("https URL with host required")
    if parts.username or parts.password:
        raise TransportError("credentials in URL refused")
    if parts.hostname.lower() not in {h.lower() for h in req.allowed_hosts}:
        raise TransportError(f"host {parts.hostname} not allow-listed")
    if any(name.lower() in CREDENTIAL_PARAMS for name, _ in parse_qsl(parts.query, keep_blank_values=True)):
        raise TransportError("credential-like query parameter refused; use a header")
    if (req.credential is None) != (req.credential_header is None):
        raise TransportError("credential and credential_header must be given together")
    if not (0 < req.timeout_s <= 60):
        raise TransportError("timeout must be in (0, 60] seconds")
    if type(req.max_bytes) is not int or not (0 < req.max_bytes <= MAX_BYTES_LIMIT):
        raise TransportError("max_bytes out of range")


def get(req: Request, opener=None) -> Response:
    """Perform one GET. Raises TransportError on any refusal or failure."""
    validate(req)
    headers = {"Accept": "application/json", "X-Request-ID": req.request_id,
               "User-Agent": "SportsOddsAIPlus-research/0"}
    if req.credential_header:
        headers[req.credential_header] = req.credential
    http_req = urllib.request.Request(req.url, headers=headers, method="GET")
    opener = opener or _opener()
    try:
        with opener.open(http_req, timeout=req.timeout_s) as resp:
            body = resp.read(req.max_bytes + 1)
            status = resp.status
    except TransportError:
        raise
    except urllib.error.HTTPError as exc:
        raise TransportError(f"HTTP {exc.code}") from None
    except Exception as exc:  # network, TLS, timeout: report type only
        raise TransportError(f"transport failure: {type(exc).__name__}") from None
    if len(body) > req.max_bytes:
        raise TransportError("response exceeds max_bytes")
    return Response(req.request_id, req.url, status, body)
