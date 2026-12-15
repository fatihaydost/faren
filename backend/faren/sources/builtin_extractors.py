"""Trusted hand-written built-in extractors executed over a read-only SnapshotReader."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from faren.records.models import Expectations, FieldDef, RecordSchema, is_valid_http_url
from faren.sources.models import BuiltinExtractorRef, FetchPlan, SourceSpec

if TYPE_CHECKING:
    from faren.sandbox.base import SnapshotReader
    from faren.sandbox.builtin_runner import BuiltinExtractorRegistry, BuiltinLogCallback

FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID: str = "fixture_announcements_v1"

_CONTAINER_SELECTOR: str = "section#announcements-list"
_CARD_SELECTOR: str = "article.announcement-card"
_STRICT_INT_RE: re.Pattern[str] = re.compile(r"-?[0-9]+", re.ASCII)


def _normalize_text(value: str) -> str:
    """Collapse internal whitespace runs to single spaces and strip ends."""
    return " ".join(value.split())


def _parse_announcement_card(card: Tag, *, card_index: int, doc_url: str) -> dict[str, Any]:
    """Extract and strictly validate one scholarship announcement card."""
    raw_id = card.get("data-id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        raise ValueError(f"Card[{card_index}] is missing required non-empty 'data-id' attribute")
    record_id = raw_id.strip()

    title_el = card.select_one("h3.announcement-title")
    if title_el is None:
        raise ValueError(
            f"Card[{card_index}] (id={record_id!r}) is missing required 'h3.announcement-title'"
        )
    link_el = title_el.select_one("a.announcement-link")
    if link_el is None:
        raise ValueError(
            f"Card[{card_index}] (id={record_id!r}) is missing required 'a.announcement-link'"
        )

    title = _normalize_text(link_el.get_text())
    if not title:
        raise ValueError(f"Card[{card_index}] (id={record_id!r}) has empty required 'title'")

    raw_href = link_el.get("href")
    if not isinstance(raw_href, str) or not raw_href.strip():
        raise ValueError(
            f"Card[{card_index}] (id={record_id!r}) is missing required 'href' for 'url'"
        )
    resolved_url = urljoin(doc_url, raw_href.strip())
    if not is_valid_http_url(resolved_url):
        raise ValueError(
            f"Card[{card_index}] (id={record_id!r}) resolved invalid http(s) url "
            f"{resolved_url!r} from href {raw_href!r}"
        )

    deadline_el = card.select_one("span.announcement-deadline")
    if deadline_el is None:
        raise ValueError(
            f"Card[{card_index}] (id={record_id!r}) is missing required "
            "'span.announcement-deadline'"
        )
    deadline = _normalize_text(deadline_el.get_text())
    if not deadline:
        raise ValueError(f"Card[{card_index}] (id={record_id!r}) has empty required 'deadline'")

    stipend_el = card.select_one("span.announcement-stipend")
    if stipend_el is None:
        raise ValueError(
            f"Card[{card_index}] (id={record_id!r}) is missing required 'span.announcement-stipend'"
        )
    stipend_text = stipend_el.get_text().strip()
    if not stipend_text:
        raise ValueError(f"Card[{card_index}] (id={record_id!r}) has empty required 'stipend'")
    if _STRICT_INT_RE.fullmatch(stipend_text) is None:
        raise ValueError(
            f"Card[{card_index}] (id={record_id!r}) has invalid integer stipend {stipend_text!r}"
        )
    stipend = int(stipend_text)

    views_el = card.select_one("span.announcement-views")
    views_text: str | None = None
    if views_el is not None:
        normalized_views = _normalize_text(views_el.get_text())
        if normalized_views:
            views_text = normalized_views

    return {
        "id": record_id,
        "title": title,
        "deadline": deadline,
        "stipend": stipend,
        "url": resolved_url,
        "views_text": views_text,
    }


def build_fixture_announcements_schema() -> RecordSchema:
    """Build the typed ``RecordSchema`` for scholarship fixture announcements."""
    return RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True),
            FieldDef(name="title", type="str", required=True, track_changes=True),
            FieldDef(name="deadline", type="date", required=True, track_changes=True),
            FieldDef(name="stipend", type="int", required=True, track_changes=True),
            FieldDef(name="url", type="url", required=True, track_changes=True),
            FieldDef(name="views_text", type="str", required=False, track_changes=False),
        ]
    )


def build_fixture_announcements_spec(seed_url: str) -> SourceSpec:
    """Build an immutable ``SourceSpec`` for the built-in scholarship fixture extractor."""
    return SourceSpec(
        version=1,
        fetch_plan=FetchPlan(
            seed_urls=[seed_url],
            tier="static_http",
            max_pages=1,
        ),
        record_schema=build_fixture_announcements_schema(),
        record_key=["id"],
        expectations=Expectations(
            min_records=1,
            can_be_empty=False,
            max_drop_ratio=0.7,
            max_churn_ratio=0.7,
        ),
        extractor=BuiltinExtractorRef(builtin_id=FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID),
        author="manual",
        summary="Built-in scholarship fixture announcements extractor",
    )


def extract_fixture_announcements(
    reader: SnapshotReader,
    log: BuiltinLogCallback,
) -> list[dict[str, Any]]:
    """Parse scholarship announcement cards strictly via ``reader.read_text(doc)``."""
    from faren.sandbox.base import SnapshotReader as RuntimeSnapshotReader

    if not isinstance(reader, RuntimeSnapshotReader):
        raise TypeError(f"Expected SnapshotReader, got {type(reader).__name__}")
    if not callable(log):
        raise TypeError(f"Expected callable log callback, got {type(log).__name__}")

    records: list[dict[str, Any]] = []
    for doc in reader.bundle.documents:
        html_text = reader.read_text(doc)
        soup = BeautifulSoup(html_text, "lxml")

        container = soup.select_one(_CONTAINER_SELECTOR)
        if container is None:
            message = (
                f"Missing required container <section id='announcements-list'> "
                f"in document {doc.url!r}"
            )
            log("error", message)
            raise ValueError(message)

        cards = container.select(_CARD_SELECTOR)
        doc_records: list[dict[str, Any]] = []
        for idx, card in enumerate(cards):
            try:
                doc_records.append(_parse_announcement_card(card, card_index=idx, doc_url=doc.url))
            except ValueError as exc:
                log("error", str(exc))
                raise

        log("info", f"Extracted {len(doc_records)} announcement(s) from {doc.url}")
        records.extend(doc_records)

    return records


def create_default_builtin_registry() -> BuiltinExtractorRegistry:
    """Return a fresh ``BuiltinExtractorRegistry`` populated with FarenAI's built-in extractors."""
    from faren.sandbox.builtin_runner import BuiltinExtractorRegistry as RuntimeRegistry

    return RuntimeRegistry(
        {
            FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID: extract_fixture_announcements,
        }
    )


__all__ = [
    "FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID",
    "build_fixture_announcements_schema",
    "build_fixture_announcements_spec",
    "create_default_builtin_registry",
    "extract_fixture_announcements",
]
