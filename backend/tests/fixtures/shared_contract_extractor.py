"""Shared extractor fixture executed identically by Builtin, LocalTest, and Docker runners.

Must stay free of host ``faren.*`` imports so its raw source executes unmodified inside
the isolated ``faren-sandbox`` container as well as when imported directly on the host.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from bs4 import BeautifulSoup

LogLevel = Literal["debug", "info", "warn", "error"]
LogFn = Callable[[LogLevel, str], None]

ERROR_SENTINEL = "<!-- FORCE_CONTRACT_ERROR -->"


def extract(reader: Any, log: LogFn) -> list[dict[str, Any]]:
    """Extract structured announcement records from a snapshot bundle via ``SnapshotReader``."""
    bundle = reader.bundle
    fetched_at = bundle.fetched_at
    if not isinstance(fetched_at, datetime) or fetched_at.tzinfo is None:
        raise TypeError(f"Expected timezone-aware datetime for fetched_at, got {fetched_at!r}")

    fetched_iso = fetched_at.astimezone(UTC).isoformat()
    log("info", f"bundle={bundle.bundle_id} source={bundle.source_id}")

    doc = bundle.documents[0]
    raw_bytes: bytes = reader.read_bytes(doc)
    html_text: str = reader.read_text(doc)
    path_text: str = reader.read_text(doc.raw_bytes_path)
    if html_text != path_text:
        raise AssertionError("read_text(doc) and read_text(doc.raw_bytes_path) diverged")

    log("debug", f"doc_bytes={len(raw_bytes)} url={doc.url}")

    if ERROR_SENTINEL in html_text:
        log("warn", "encountered forced contract error sentinel")
        raise RuntimeError("forced contract error: sentinel detected")

    soup = BeautifulSoup(html_text, "lxml")
    heading_tag = soup.find("h1")
    body_tag = soup.find("p")
    heading = heading_tag.get_text(strip=True) if heading_tag is not None else ""
    body = body_tag.get_text(strip=True) if body_tag is not None else ""

    xhr_items: list[dict[str, Any]] = []
    for xhr in doc.captured_xhr:
        xhr_bytes: bytes = reader.read_bytes(xhr)
        payload = json.loads(reader.read_text(xhr))
        log("info", f"xhr={xhr.url} bytes={len(xhr_bytes)}")
        xhr_items.append(
            {
                "url": xhr.url,
                "method": xhr.method,
                "status_code": xhr.status_code,
                "payload": payload,
            }
        )

    return [
        {
            "bundle_id": bundle.bundle_id,
            "source_id": bundle.source_id,
            "fetched_at": fetched_iso,
            "url": doc.url,
            "status_code": doc.status_code,
            "sha256": doc.sha256,
            "byte_length": len(raw_bytes),
            "heading": heading,
            "body": body,
            "xhr_items": xhr_items,
        }
    ]
