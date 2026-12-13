"""Strict, lossless timestamp parsing at offline evidence boundaries."""
from datetime import datetime, timezone
import re

_EVIDENCE_STAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def parse_evidence_time(value: object) -> datetime:
    """Require a full offset-bearing timestamp exactly representable at store precision."""
    if not isinstance(value, str) or not _EVIDENCE_STAMP.fullmatch(value):
        raise ValueError("invalid evidence timestamp")
    # fromisoformat alone may truncate fractional seconds or normalize invalid offsets.
    at = datetime.fromisoformat(value)
    at.astimezone(timezone.utc)  # The corresponding UTC instant must be representable too.
    return at
