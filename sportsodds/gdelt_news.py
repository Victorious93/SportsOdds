"""GDELT DOC 2.0 news discovery. No network I/O, persistence or qualification."""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import ipaddress
import json
import os
import re
import stat
import sys
import unicodedata
from urllib.parse import urlencode, urlsplit

from .transport import Request

HOST = "api.gdeltproject.org"
ATTRIBUTION = "https://www.gdeltproject.org/"
MAX_BYTES = 256 * 1024
MAX_RESULTS = 20
SPORTS = {"NBA": "NBA", "NFL": "NFL", "MLB": "MLB"}


@dataclass(frozen=True)
class NewsLink:
    """Provider-indexed time is not an article's asserted publication time."""

    url: str
    publisher_host: str
    first_seen_at: datetime
    retrieved_at: datetime


def discovery_request(player_name: str, league: str) -> Request:
    """Build a fixed, bounded request; the caller must authorize any dispatch."""
    if not isinstance(league, str) or league not in SPORTS:
        raise ValueError("unsupported news league")
    if not isinstance(player_name, str) or len(player_name) > 120:
        raise ValueError("invalid news player name")
    name = " ".join(unicodedata.normalize("NFC", player_name).split())
    if not 3 <= len(name) <= 80 or not any(c.isalpha() for c in name) or any(
        not (c.isalnum() or unicodedata.category(c).startswith("M") or c in " .-'’")
        for c in name
    ):
        raise ValueError("invalid news player name")
    query = urlencode({
        "query": f'"{name}" {SPORTS[league]}',
        "mode": "artlist",
        "format": "json",
        "maxrecords": MAX_RESULTS,
        "timespan": "7d",
        "sort": "datedesc",
    })
    return Request(f"https://{HOST}/api/v2/doc/doc?{query}", frozenset({HOST}),
                   timeout_s=8, max_bytes=MAX_BYTES)


def _publisher_url(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2048 or any(
        c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in value
    ):
        raise ValueError("invalid publisher URL")
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if (parts.scheme != "https" or not host or parts.username is not None or
                parts.password is not None or parts.port not in (None, 443) or
                "." not in host or len(host) > 253 or not all(
                    re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in host.split(".")
                )):
            raise ValueError
    except ValueError:
        raise ValueError("invalid publisher URL") from None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return parts._replace(fragment="").geturl(), host
    raise ValueError("invalid publisher URL")


def _unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("ambiguous GDELT field")
        fields[key] = value
    return fields


def _reject_constant(_value):
    raise ValueError("invalid GDELT JSON constant")


def parse_discovery(body: bytes, *, retrieved_at: datetime) -> tuple[NewsLink, ...]:
    """Read untrusted response metadata. Never fetch, store or certify a result."""
    if not isinstance(retrieved_at, datetime) or retrieved_at.utcoffset() is None:
        raise ValueError("timezone-aware retrieval time required")
    if not isinstance(body, bytes) or len(body) > MAX_BYTES:
        raise ValueError("GDELT response is invalid or too large")
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields,
                          parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise ValueError("invalid GDELT JSON") from None
    items = data.get("articles") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) > MAX_RESULTS:
        raise ValueError("invalid GDELT article list")

    links = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("invalid GDELT article")
        url, host = _publisher_url(item.get("url"))
        raw = item.get("seendate")
        if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", raw):
            raise ValueError("invalid GDELT seen time")
        seen = datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        if seen > retrieved_at:
            raise ValueError("GDELT seen time is after retrieval")
        previous = links.get(url)
        if previous is None or seen < previous.first_seen_at:
            links[url] = NewsLink(url, host, seen, retrieved_at)
    return tuple(sorted(links.values(), key=lambda link: (-link.first_seen_at.timestamp(), link.url)))


def main(argv=None) -> int:
    """Preview an already acquired response without any dispatch or store write."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("response", help="path to the saved GDELT JSON response")
    parser.add_argument("--retrieved-at", required=True,
                        help="actual acquisition time in ISO 8601, with UTC offset")
    args = parser.parse_args(argv)
    try:
        retrieved_at = datetime.fromisoformat(args.retrieved_at)
        if retrieved_at.utcoffset() is None:
            raise ValueError
        retrieved_at = retrieved_at.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        print("GDELT preview refused: retrieval time must have a valid UTC offset", file=sys.stderr)
        return 2
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(args.response, flags), "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise OSError("not a regular saved response")
            payload = source.read(MAX_BYTES + 1)
        links = parse_discovery(payload, retrieved_at=retrieved_at)
    except OSError:
        print("GDELT preview refused: could not read response file", file=sys.stderr)
        return 2
    except ValueError:
        print("GDELT preview refused: invalid response, size or seen time", file=sys.stderr)
        return 2
    print(json.dumps({
        "source": "The GDELT Project",
        "attribution_url": ATTRIBUTION,
        "retrieved_at": retrieved_at.isoformat(),
        "discovery_only": True,
        "links": [{
            "url": link.url,
            "publisher_host": link.publisher_host,
            "gdelt_seen_at": link.first_seen_at.isoformat(),
        } for link in links],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
