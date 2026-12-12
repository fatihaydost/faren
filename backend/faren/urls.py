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


def is_safe_clickable_http_url(value: Any) -> bool:
    """Return True iff value is a valid http(s) URL without userinfo, backslashes, or C1 controls.

    Applied only at the link/alert layer; record validation keeps ``is_valid_http_url`` so a
    scraped ``user:pass@host`` value never causes a false ``validation_error``.
    """
    if not is_valid_http_url(value):
        return False
    if "\\" in value or any(0x80 <= ord(ch) <= 0x9F for ch in value):
        return False
    parsed = urlsplit(value)
    return parsed.username is None and parsed.password is None and "@" not in parsed.netloc


__all__ = ["is_safe_clickable_http_url", "is_valid_http_url"]
