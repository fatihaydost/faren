"""Sandboxed PDF preview extractor and bounded per-session LRU cache (m1, m3, C7).

Untrusted PDF bytes are NEVER parsed in the host Python process. Both initial inspection and
Canary grounding run a small built-in ``pdfplumber`` (with ``pypdfium2`` fallback) extractor
strictly inside ``SandboxRunner`` (``DockerSandboxRunner`` in production).
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from dataclasses import dataclass

from faren.agent.dom_inspector import (
    MAX_INITIAL_DOM_CHARS,
    MAX_INSPECT_OUTPUT_CHARS,
    CleanedDomResult,
    InspectResult,
    escape_untrusted_delimiters,
    wrap_untrusted_snapshot,
)
from faren.errors import ModelCorrectableError
from faren.ids import new_ulid
from faren.records.models import is_valid_http_url
from faren.sandbox.base import (
    SandboxRequest,
    SandboxRunner,
    SandboxStatus,
    SnapshotReader,
)
from faren.sources.models import ExtractorCode

PDF_PREVIEW_CACHE_MAX_ENTRIES: int = 4
DEFAULT_PDF_PREVIEW_MAX_CHARS: int = MAX_INITIAL_DOM_CHARS
DEFAULT_PDF_PREVIEW_MAX_PAGES: int = 30
DEFAULT_PDF_PREVIEW_SANDBOX_MAX_CHARS: int = 60_000
DEFAULT_PDF_PREVIEW_TIMEOUT_S: float = 20.0
_TRUNCATION_MARKER: str = "\n<!-- truncated -->"


class PdfPreviewError(RuntimeError):
    """Raised when sandboxed PDF preview extraction fails."""

    def __init__(self, status: SandboxStatus, detail: str = "") -> None:
        self.status: SandboxStatus = status
        self.detail: str = detail or status
        super().__init__(f"Sandboxed PDF preview failed ({status}): {self.detail}")


class PdfSandboxUnavailableError(PdfPreviewError):
    """Raised when ``SandboxRunner`` returns ``sandbox_unavailable`` during PDF preview (C7)."""

    def __init__(self, detail: str = "") -> None:
        super().__init__("sandbox_unavailable", detail or "Docker sandbox is unavailable")


@dataclass(frozen=True, slots=True)
class _CachedPdfPreview:
    preview_text: str
    plain_text: str
    resolved_hrefs: tuple[str, ...]
    original_chars: int


class PdfPreviewCache:
    """Bounded, thread-safe LRU of sandboxed PDF previews scoped to ONE agent session (m3).

    Keyed by ``(bundle_id, doc_sha256_lower)``. Owning session MUST ``clear()`` in ``finally``.
    """

    __slots__ = ("_entries", "_lock", "_max_entries")

    def __init__(self, max_entries: int = PDF_PREVIEW_CACHE_MAX_ENTRIES) -> None:
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError(f"max_entries must be an integer >= 1, got {max_entries!r}")
        self._max_entries: int = max_entries
        self._entries: OrderedDict[tuple[str, str], _CachedPdfPreview] = OrderedDict()
        self._lock: threading.Lock = threading.Lock()

    def get(self, key: tuple[str, str]) -> _CachedPdfPreview | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
            return entry

    def put(self, key: tuple[str, str], value: _CachedPdfPreview) -> None:
        with self._lock:
            self._entries[key] = value
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def build_pdf_preview_extractor_source(
    *,
    doc_index: int = 0,
    max_pages: int = DEFAULT_PDF_PREVIEW_MAX_PAGES,
    max_chars: int = DEFAULT_PDF_PREVIEW_SANDBOX_MAX_CHARS,
) -> str:
    """Build the self-contained sandbox extractor source for PDF text + table preview."""
    if isinstance(doc_index, bool) or not isinstance(doc_index, int) or doc_index < 0:
        raise ValueError(f"doc_index must be a non-negative int, got {doc_index!r}")
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
        raise ValueError(f"max_pages must be an int >= 1, got {max_pages!r}")
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError(f"max_chars must be an int >= 1, got {max_chars!r}")

    return f"""import io
import pdfplumber

_DOC_INDEX = {doc_index}
_MAX_PAGES = {max_pages}
_MAX_CHARS = {max_chars}
_MAX_URLS = 200


def _collect_urls(page, seen, out):
    annots = getattr(page, "annots", None) or []
    for annot in annots:
        if len(out) >= _MAX_URLS:
            return
        if not isinstance(annot, dict):
            continue
        uri = annot.get("uri")
        if not isinstance(uri, str):
            action = annot.get("A")
            if isinstance(action, dict) and isinstance(action.get("URI"), str):
                uri = action["URI"]
        if isinstance(uri, str):
            cleaned = uri.strip()
            if cleaned and cleaned not in seen and cleaned.startswith(("http://", "https://")):
                seen.add(cleaned)
                out.append(cleaned)


def extract(reader, log):
    docs = reader.bundle.documents
    if _DOC_INDEX >= len(docs):
        raise IndexError(f"doc_index {{_DOC_INDEX}} out of range (len={{len(docs)}})")
    raw = reader.read_bytes(docs[_DOC_INDEX])
    sections = []
    plain_parts = []
    urls = []
    seen_urls = set()
    total_pages = 0
    accumulated = 0

    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        total_pages = len(pdf.pages)
        for page_idx, page in enumerate(pdf.pages[:_MAX_PAGES], start=1):
            _collect_urls(page, seen_urls, urls)
            text = (page.extract_text() or "").strip()
            tables = page.extract_tables() or []
            table_lines = []
            for table in tables[:5]:
                for row in (table or [])[:30]:
                    cells = [" ".join(str(cell or "").split()) for cell in row]
                    if any(cells):
                        table_lines.append(" | ".join(cells))
            block_parts = [f"--- Page {{page_idx}}/{{total_pages}} ---"]
            if text:
                block_parts.append(text)
                plain_parts.append(" ".join(text.split()))
            if table_lines:
                block_parts.append("[Tables]")
                block_parts.extend(table_lines)
                plain_parts.append(" ".join(" ".join(table_lines).split()))
            block = "\\n".join(block_parts)
            sections.append(block)
            accumulated += len(block) + 2
            if accumulated >= _MAX_CHARS:
                break

    preview_text = "\\n\\n".join(sections)
    plain_text = " ".join(plain_parts)
    if len(preview_text) > _MAX_CHARS:
        preview_text = preview_text[:_MAX_CHARS]
    if len(plain_text) > _MAX_CHARS:
        plain_text = plain_text[:_MAX_CHARS]
    return [
        {{
            "page_count": total_pages,
            "preview_text": preview_text,
            "plain_text": plain_text,
            "urls": urls,
        }}
    ]
"""


def _truncate_text(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    if max_chars <= len(_TRUNCATION_MARKER):
        return text[:max_chars], True
    return text[: max_chars - len(_TRUNCATION_MARKER)].rstrip() + _TRUNCATION_MARKER, True


def _build_cleaned_dom_result(cached: _CachedPdfPreview, max_chars: int) -> CleanedDomResult:
    cleaned, truncated = _truncate_text(cached.preview_text, max_chars)
    return CleanedDomResult(
        cleaned_html=cleaned,
        plain_text=cached.plain_text,
        resolved_hrefs=cached.resolved_hrefs,
        attribute_values=(),
        truncated=truncated,
        original_chars=cached.original_chars,
    )


async def _load_cached_pdf_preview(
    sandbox: SandboxRunner,
    reader: SnapshotReader,
    *,
    doc_index: int = 0,
    timeout_s: float = DEFAULT_PDF_PREVIEW_TIMEOUT_S,
    cache: PdfPreviewCache | None = None,
) -> _CachedPdfPreview:
    if isinstance(doc_index, bool) or not isinstance(doc_index, int):
        raise ModelCorrectableError(f"doc_index must be an integer, got {doc_index!r}")
    docs = reader.bundle.documents
    if doc_index < 0 or doc_index >= len(docs):
        raise ModelCorrectableError(
            f"doc_index {doc_index} is out of range (bundle has {len(docs)} document(s))"
        )
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not math.isfinite(timeout_s)
        or timeout_s <= 0.0
    ):
        raise ValueError(f"timeout_s must be a positive finite number, got {timeout_s!r}")

    doc = docs[doc_index]
    cache_key = (reader.bundle.bundle_id, doc.sha256.lower())
    if cache is not None:
        hit = cache.get(cache_key)
        if hit is not None:
            return hit

    extractor_source = build_pdf_preview_extractor_source(doc_index=doc_index)
    result = await sandbox.run(
        SandboxRequest(
            run_id=f"pdfprev_{new_ulid()}",
            extractor=ExtractorCode(source=extractor_source),
            snapshot=reader.bundle,
            timeout_s=float(timeout_s),
            max_output_bytes=2_097_152,
            max_records=10,
        )
    )
    if result.status == "sandbox_unavailable":
        raise PdfSandboxUnavailableError(result.stderr_tail or "Docker sandbox is unavailable")
    if result.status != "ok" or not result.records:
        raise PdfPreviewError(
            result.status,
            result.stderr_tail or f"PDF preview sandbox returned status={result.status!r}",
        )

    payload = result.records[0]
    raw_preview = payload.get("preview_text")
    raw_plain = payload.get("plain_text")
    raw_urls = payload.get("urls")

    preview_str = raw_preview if isinstance(raw_preview, str) else ""
    plain_str = raw_plain if isinstance(raw_plain, str) else " ".join(preview_str.split())
    escaped_preview = escape_untrusted_delimiters(preview_str)
    escaped_plain = escape_untrusted_delimiters(" ".join(plain_str.split()))

    valid_urls: list[str] = []
    seen_urls: set[str] = set()
    if isinstance(raw_urls, list):
        for candidate in raw_urls:
            if isinstance(candidate, str) and candidate not in seen_urls:
                if is_valid_http_url(candidate):
                    seen_urls.add(candidate)
                    valid_urls.append(candidate)

    entry = _CachedPdfPreview(
        preview_text=escaped_preview,
        plain_text=escaped_plain,
        resolved_hrefs=tuple(valid_urls),
        original_chars=len(preview_str),
    )
    if cache is not None:
        cache.put(cache_key, entry)
    return entry


async def inspect_pdf_via_sandbox(
    sandbox: SandboxRunner,
    reader: SnapshotReader,
    *,
    doc_index: int = 0,
    max_chars: int = DEFAULT_PDF_PREVIEW_MAX_CHARS,
    timeout_s: float = DEFAULT_PDF_PREVIEW_TIMEOUT_S,
    cache: PdfPreviewCache | None = None,
) -> CleanedDomResult:
    """Extract a bounded, delimiter-escaped PDF preview strictly inside ``SandboxRunner``."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError(f"max_chars must be an integer >= 1, got {max_chars!r}")
    cached = await _load_cached_pdf_preview(
        sandbox,
        reader,
        doc_index=doc_index,
        timeout_s=timeout_s,
        cache=cache,
    )
    return _build_cleaned_dom_result(cached, max_chars=max_chars)


async def inspect_pdf_text_range(
    sandbox: SandboxRunner,
    reader: SnapshotReader,
    *,
    doc_index: int = 0,
    text_range: tuple[int, int] | None = None,
    max_chars: int = MAX_INSPECT_OUTPUT_CHARS,
    timeout_s: float = DEFAULT_PDF_PREVIEW_TIMEOUT_S,
    cache: PdfPreviewCache | None = None,
) -> InspectResult:
    """Slice a sandboxed PDF preview by ``text_range`` for Explorer/Repairer ``inspect`` calls."""
    if text_range is not None:
        start, end = text_range
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, int)
            or not isinstance(end, int)
            or start < 0
            or end < start
        ):
            raise ModelCorrectableError(
                f"text_range must satisfy 0 <= start <= end integers, got {text_range!r}"
            )
    cached = await _load_cached_pdf_preview(
        sandbox,
        reader,
        doc_index=doc_index,
        timeout_s=timeout_s,
        cache=cache,
    )
    snippet = (
        cached.preview_text[text_range[0] : text_range[1]]
        if text_range is not None
        else cached.preview_text
    )
    capped, truncated = _truncate_text(snippet, max_chars)
    return InspectResult(
        content=wrap_untrusted_snapshot(capped),
        raw_chars=len(snippet),
        truncated=truncated,
        match_count=None,
    )


__all__ = [
    "DEFAULT_PDF_PREVIEW_MAX_CHARS",
    "DEFAULT_PDF_PREVIEW_MAX_PAGES",
    "DEFAULT_PDF_PREVIEW_SANDBOX_MAX_CHARS",
    "DEFAULT_PDF_PREVIEW_TIMEOUT_S",
    "PDF_PREVIEW_CACHE_MAX_ENTRIES",
    "PdfPreviewCache",
    "PdfPreviewError",
    "PdfSandboxUnavailableError",
    "build_pdf_preview_extractor_source",
    "inspect_pdf_text_range",
    "inspect_pdf_via_sandbox",
]
