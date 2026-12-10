"""Leaf strict HTTP/HTTPS URL validation helper (zero internal package dependencies)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

_ALLOWED_URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})


def is_valid_http_url(value: Any) -> bool:
    """Return True iff value is a strict absolute ``http://`` or ``https://`` URL (ADR-002 R3)."""
    if not isinstance(value, str) or not value:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return False

    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return False

    if port is not None and port == 0:
        return False

    return parsed.scheme in _ALLOWED_URL_SCHEMES and bool(parsed.netloc) and bool(hostname)


__all__ = ["is_valid_http_url"]
