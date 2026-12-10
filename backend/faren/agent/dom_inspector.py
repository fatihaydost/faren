"""Primary-subtree DOM cleaner, untrusted delimiter framing, and bounded snapshot inspect tool."""

from __future__ import annotations

import asyncio
import math
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Comment, ProcessingInstruction, Tag
from soupsieve import SelectorSyntaxError

from faren.errors import ModelCorrectableError
from faren.records.models import is_valid_http_url
from faren.sandbox.base import SnapshotReader

MAX_INITIAL_DOM_CHARS: int = 12_000
MAX_INSPECT_SELECTOR_CHARS: int = 256
MAX_INSPECT_OUTPUT_CHARS: int = 4_000
INSPECT_TIMEOUT_S: float = 2.0
UNTRUSTED_START: str = "<<<UNTRUSTED_SNAPSHOT_DATA>>>"
UNTRUSTED_END: str = "<<<END_UNTRUSTED_SNAPSHOT_DATA>>>"

_ESCAPED_DELIMITER_TOKEN: str = "[ESCAPED_DELIMITER]"
_TRUNCATION_MARKER: str = "\n<!-- truncated -->"

# Strictly linear-time fixed-literal pattern (no backtracking quantifiers, zero ReDoS risk).
_UNTRUSTED_DELIMITER_RE: re.Pattern[str] = re.compile(
    r"<<<(?:END_)?UNTRUSTED_SNAPSHOT_DATA>>>",
    re.IGNORECASE,
)

_STRIPPED_TAGS: tuple[str, ...] = (
    "script",
    "style",
    "svg",
    "noscript",
    "template",
    "iframe",
)

_EXACT_SEMANTIC_ATTRS: frozenset[str] = frozenset(
    {
        "href",
        "datetime",
        "id",
        "class",
        "title",
        "aria-label",
        "role",
    }
)

_LANDMARK_TAGS: frozenset[str] = frozenset(
    {
        "nav",
        "header",
        "footer",
        "aside",
        "head",
    }
)

_LANDMARK_ROLES: frozenset[str] = frozenset(
    {
        "navigation",
        "banner",
        "contentinfo",
        "complementary",
    }
)

_NON_CONTAINER_TAGS: frozenset[str] = frozenset(
    {
        "html",
        "head",
        "tr",
        "select",
        "optgroup",
        "datalist",
        "colgroup",
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "a",
        "span",
        "label",
        "button",
    }
)

_NON_RECORD_CHILD_TAGS: frozenset[str] = frozenset(
    {
        "br",
        "hr",
        "wbr",
        "meta",
        "link",
        "input",
        "option",
        "optgroup",
        "col",
        "colgroup",
        "source",
        "track",
        "param",
        "area",
        "base",
        "td",
        "th",
        "span",
        "b",
        "i",
        "u",
        "s",
        "em",
        "strong",
        "small",
        "sub",
        "sup",
        "mark",
        "abbr",
        "code",
        "kbd",
        "samp",
        "var",
        "q",
        "cite",
        "time",
        "img",
        "picture",
        "label",
        "button",
        "script",
        "style",
        "svg",
        "noscript",
        "template",
        "iframe",
    }
)


@dataclass(frozen=True, slots=True)
class CleanedDomResult:
    """Cleaned primary-subtree HTML and extracted grounding metadata for Explorer and Canary.

    ``original_chars`` records the character length of the raw input HTML before cleaning
    and truncation. ``plain_text``, ``resolved_hrefs``, and ``attribute_values`` are
    collected from the full cleaned primary subtree before ``cleaned_html`` is capped.
    """

    cleaned_html: str
    plain_text: str
    resolved_hrefs: tuple[str, ...]
    attribute_values: tuple[str, ...]
    truncated: bool
    original_chars: int


@dataclass(frozen=True, slots=True)
class InspectResult:
    """Bounded, untrusted-delimited output returned by the host-side ``inspect`` tool."""

    content: str
    raw_chars: int
    truncated: bool
    match_count: int | None


def escape_untrusted_delimiters(text: str) -> str:
    """Neutralize untrusted snapshot delimiter breakout attempts in linear time.

    Replaces any case-insensitive occurrence of ``UNTRUSTED_START`` or ``UNTRUSTED_END``
    with a bracketed sentinel containing characters absent from both delimiters, so nested
    and overlapping constructions cannot reconstruct a delimiter and repeated calls are
    strictly idempotent.
    """
    return _UNTRUSTED_DELIMITER_RE.sub(_ESCAPED_DELIMITER_TOKEN, text)


def wrap_untrusted_snapshot(text: str) -> str:
    """Wrap untrusted snapshot text in explicit escaped delimiters."""
    return f"{UNTRUSTED_START}\n{escape_untrusted_delimiters(text)}\n{UNTRUSTED_END}"


def _extract_charset(content_type: str | None) -> str | None:
    if not content_type:
        return None
    for part in content_type.split(";")[1:]:
        key, sep, value = part.partition("=")
        if sep and key.strip().lower() == "charset":
            candidate = value.strip().strip('"').strip("'").strip()
            if candidate:
                return candidate
    return None


def decode_snapshot_bytes(raw_bytes: bytes, *, content_type: str | None = None) -> str:
    """Decode raw snapshot bytes safely using declared charset or UTF-8 with replacement."""
    charset = _extract_charset(content_type)
    if charset is not None:
        try:
            decoded = raw_bytes.decode(charset, errors="replace")
        except (LookupError, ValueError):
            decoded = raw_bytes.decode("utf-8", errors="replace")
    else:
        decoded = raw_bytes.decode("utf-8", errors="replace")

    if decoded.startswith("\ufeff"):
        return decoded[1:]
    return decoded


def _is_semantic_attr(attr_name: str) -> bool:
    lower = attr_name.lower()
    if lower in _EXACT_SEMANTIC_ATTRS:
        return True
    return lower.startswith("data-") and len(lower) > 5


def _attr_value_to_str(raw_value: Any) -> str:
    if isinstance(raw_value, str):
        return raw_value.strip()
    if isinstance(raw_value, (list, tuple)):
        parts = [str(item).strip() for item in raw_value if str(item).strip()]
        return " ".join(parts)
    return ""


def _tag_roles(tag: Tag) -> frozenset[str]:
    raw_role = _attr_value_to_str(tag.attrs.get("role"))
    if not raw_role:
        return frozenset()
    return frozenset(raw_role.lower().split())


def _is_landmark(tag: Tag) -> bool:
    if tag.name.lower() in _LANDMARK_TAGS:
        return True
    return bool(_tag_roles(tag) & _LANDMARK_ROLES)


def _iter_subtree_tags(root: Tag) -> Iterator[Tag]:
    if root.name != "[document]":
        yield root
    yield from root.find_all(True)


def _normalized_text(tag: Tag) -> str:
    return " ".join(tag.get_text(separator=" ", strip=True).split())


def _has_meaningful_content(tag: Tag, *, include_self_attrs: bool = True) -> bool:
    if _normalized_text(tag):
        return True
    candidates = _iter_subtree_tags(tag) if include_self_attrs else iter(tag.find_all(True))
    for candidate in candidates:
        href_val = _attr_value_to_str(candidate.attrs.get("href"))
        if href_val:
            return True
    return False


def _strip_noise_tags_and_comments(soup: BeautifulSoup) -> None:
    for node in list(
        soup.find_all(string=lambda text: isinstance(text, (Comment, ProcessingInstruction)))
    ):
        node.extract()
    for tag in list(soup.find_all(_STRIPPED_TAGS)):
        tag.decompose()


def _strip_non_semantic_attrs(root: Tag) -> None:
    for tag in _iter_subtree_tags(root):
        kept = {
            attr_name: attr_val
            for attr_name, attr_val in tag.attrs.items()
            if _is_semantic_attr(attr_name)
        }
        tag.attrs = kept


def _compact_html(raw_html: str) -> str:
    lines = [line.strip() for line in raw_html.splitlines() if line.strip()]
    return "\n".join(lines)


def _truncate_with_marker(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    if max_chars <= len(_TRUNCATION_MARKER):
        return text[:max_chars], True
    prefix_budget = max_chars - len(_TRUNCATION_MARKER)
    return f"{text[:prefix_budget].rstrip()}{_TRUNCATION_MARKER}", True


def select_primary_content_subtree(soup: BeautifulSoup) -> Tag:
    """Select the primary content subtree of ``soup`` following C10 priority rules.

    Priority order:
    1. Non-empty ``<main>`` or ``[role="main"]`` (case-insensitive); ties prefer richer text
       then more descendant elements.
    2. Deepest non-landmark container (excluding ``<nav>``, ``<header>``, ``<footer>``,
       ``<aside>``, ``<head>``, ARIA landmark equivalents, and their descendants) with the
       highest count (``>= 3``) of same-tag repeating direct record-bearing children; ties
       prefer deeper tree depth first, then larger normalized text length.
    3. ``<body>`` if present.
    4. ``soup`` itself.
    """
    best_main: Tag | None = None
    best_main_score: tuple[int, int] = (-1, -1)

    stack: list[tuple[Tag, int, bool]] = []
    direct_root_tags = [child for child in soup.children if isinstance(child, Tag)]
    for child in reversed(direct_root_tags):
        stack.append((child, 0, False))

    while stack:
        tag, depth, in_head = stack.pop()
        tag_name = tag.name.lower()
        next_in_head = in_head or tag_name == "head"
        if next_in_head:
            continue

        if (tag_name == "main" or "main" in _tag_roles(tag)) and _has_meaningful_content(
            tag, include_self_attrs=False
        ):
            score = (len(_normalized_text(tag)), sum(1 for _ in tag.find_all(True)))
            if score > best_main_score:
                best_main_score = score
                best_main = tag

        child_tags = [child for child in tag.children if isinstance(child, Tag)]
        for child in reversed(child_tags):
            stack.append((child, depth + 1, next_in_head))

    if best_main is not None:
        return best_main

    best_container: Tag | None = None
    best_container_score: tuple[int, int, int] = (-1, -1, -1)

    walk_stack: list[tuple[Tag, int]] = []
    for child in reversed(direct_root_tags):
        walk_stack.append((child, 0))

    while walk_stack:
        tag, depth = walk_stack.pop()
        if _is_landmark(tag):
            continue

        tag_name = tag.name.lower()
        child_tags = [child for child in tag.children if isinstance(child, Tag)]
        for child in reversed(child_tags):
            walk_stack.append((child, depth + 1))

        if tag_name in _NON_CONTAINER_TAGS:
            continue

        same_tag_counts: Counter[str] = Counter()
        for child in child_tags:
            child_name = child.name.lower()
            if child_name in _NON_RECORD_CHILD_TAGS or _is_landmark(child):
                continue
            if _has_meaningful_content(child):
                same_tag_counts[child_name] += 1

        max_repeat = max(same_tag_counts.values(), default=0)
        if max_repeat >= 3:
            text_len = len(_normalized_text(tag))
            container_score = (max_repeat, depth, text_len)
            if container_score > best_container_score:
                best_container_score = container_score
                best_container = tag

    if best_container is not None:
        return best_container

    if soup.body is not None:
        return soup.body

    return soup


def _collect_hrefs_and_attributes(
    root: Tag,
    *,
    base_url: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    resolved_hrefs: list[str] = []
    seen_hrefs: set[str] = set()
    attribute_values: list[str] = []
    seen_attrs: set[str] = set()

    for tag in _iter_subtree_tags(root):
        for attr_name, raw_val in tag.attrs.items():
            if not _is_semantic_attr(attr_name):
                continue
            normalized_val = _attr_value_to_str(raw_val)
            if not normalized_val:
                continue
            if normalized_val not in seen_attrs:
                seen_attrs.add(normalized_val)
                attribute_values.append(normalized_val)
            if attr_name.lower() == "href":
                resolved = urljoin(base_url, normalized_val)
                if is_valid_http_url(resolved) and resolved not in seen_hrefs:
                    seen_hrefs.add(resolved)
                    resolved_hrefs.append(resolved)

    return tuple(resolved_hrefs), tuple(attribute_values)


def clean_html_for_agent(
    html_text: str,
    *,
    base_url: str,
    max_chars: int = MAX_INITIAL_DOM_CHARS,
) -> CleanedDomResult:
    """Clean raw snapshot HTML, select the primary subtree, and extract grounding metadata."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError(f"max_chars must be an integer >= 1, got {max_chars!r}")
    if not isinstance(html_text, str):
        raise TypeError(f"html_text must be a str, got {type(html_text).__name__}")

    original_chars = len(html_text)
    if not html_text.strip():
        return CleanedDomResult(
            cleaned_html="",
            plain_text="",
            resolved_hrefs=(),
            attribute_values=(),
            truncated=False,
            original_chars=original_chars,
        )

    soup = BeautifulSoup(html_text, "lxml")
    _strip_noise_tags_and_comments(soup)
    primary = select_primary_content_subtree(soup)
    _strip_non_semantic_attrs(primary)

    plain_text = _normalized_text(primary)
    resolved_hrefs, attribute_values = _collect_hrefs_and_attributes(primary, base_url=base_url)

    full_cleaned = escape_untrusted_delimiters(_compact_html(str(primary)))
    cleaned_html, truncated = _truncate_with_marker(full_cleaned, max_chars)

    return CleanedDomResult(
        cleaned_html=cleaned_html,
        plain_text=plain_text,
        resolved_hrefs=resolved_hrefs,
        attribute_values=attribute_values,
        truncated=truncated,
        original_chars=original_chars,
    )


def _validate_inspect_inputs(
    reader: SnapshotReader,
    *,
    selector: str | None,
    text_range: tuple[int, int] | None,
    doc_index: int,
    timeout_s: float,
) -> tuple[str | None, tuple[int, int] | None, int, float]:
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not math.isfinite(timeout_s)
        or timeout_s <= 0.0
    ):
        raise ValueError(f"timeout_s must be a positive finite number, got {timeout_s!r}")

    if isinstance(doc_index, bool) or not isinstance(doc_index, int):
        raise ModelCorrectableError(f"doc_index must be an integer, got {doc_index!r}")
    doc_count = len(reader.bundle.documents)
    if doc_index < 0 or doc_index >= doc_count:
        raise ModelCorrectableError(
            f"doc_index {doc_index} is out of range (bundle has {doc_count} document(s))"
        )

    validated_selector: str | None = None
    if selector is not None:
        if not isinstance(selector, str):
            raise ModelCorrectableError("selector must be a string")
        if len(selector) > MAX_INSPECT_SELECTOR_CHARS:
            raise ModelCorrectableError(
                f"selector exceeds maximum length of {MAX_INSPECT_SELECTOR_CHARS} characters "
                f"(got {len(selector)})"
            )
        if "\x00" in selector:
            raise ModelCorrectableError("selector must not contain NUL characters")
        stripped_selector = selector.strip()
        if not stripped_selector:
            raise ModelCorrectableError("selector must not be empty or whitespace-only")
        validated_selector = stripped_selector

    validated_range: tuple[int, int] | None = None
    if text_range is not None:
        if not isinstance(text_range, (tuple, list)) or len(text_range) != 2:
            raise ModelCorrectableError("text_range must be a (start, end) pair of integers")
        start, end = text_range
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, int)
            or not isinstance(end, int)
        ):
            raise ModelCorrectableError("text_range bounds must be integers (not booleans)")
        if start < 0 or end < start:
            raise ModelCorrectableError(
                f"text_range must satisfy 0 <= start <= end, got ({start}, {end})"
            )
        validated_range = (start, end)

    return validated_selector, validated_range, doc_index, float(timeout_s)


def _sync_inspect_snapshot(
    reader: SnapshotReader,
    *,
    selector: str | None,
    text_range: tuple[int, int] | None,
    doc_index: int,
) -> InspectResult:
    doc = reader.bundle.documents[doc_index]
    raw_bytes = reader.read_bytes(doc)
    html_text = decode_snapshot_bytes(raw_bytes, content_type=doc.content_type)

    soup = BeautifulSoup(html_text, "lxml")
    _strip_noise_tags_and_comments(soup)
    _strip_non_semantic_attrs(soup)

    match_count: int | None
    if selector is not None:
        try:
            matches = soup.select(selector)
        except (SelectorSyntaxError, ValueError, NotImplementedError) as exc:
            raise ModelCorrectableError(f"Invalid CSS selector {selector!r}: {exc}") from exc
        match_count = len(matches)
        rendered = "\n".join(
            chunk for chunk in (_compact_html(str(tag)) for tag in matches) if chunk
        )
    else:
        match_count = None
        target: Tag = (
            soup.body if soup.body is not None and _has_meaningful_content(soup.body) else soup
        )
        rendered = _compact_html(str(target))

    raw_snippet = rendered[text_range[0] : text_range[1]] if text_range is not None else rendered
    raw_chars = len(raw_snippet)
    capped_snippet, truncated = _truncate_with_marker(raw_snippet, MAX_INSPECT_OUTPUT_CHARS)
    wrapped = wrap_untrusted_snapshot(capped_snippet)

    return InspectResult(
        content=wrapped,
        raw_chars=raw_chars,
        truncated=truncated,
        match_count=match_count,
    )


async def inspect_snapshot(
    reader: SnapshotReader,
    *,
    selector: str | None = None,
    text_range: tuple[int, int] | None = None,
    doc_index: int = 0,
    timeout_s: float = INSPECT_TIMEOUT_S,
) -> InspectResult:
    """Inspect a cleaned snapshot document under strict selector, output, and timeout bounds."""
    validated_selector, validated_range, validated_doc_index, validated_timeout = (
        _validate_inspect_inputs(
            reader,
            selector=selector,
            text_range=text_range,
            doc_index=doc_index,
            timeout_s=timeout_s,
        )
    )

    try:
        return await asyncio.wait_for(
            asyncio.to_thread(
                _sync_inspect_snapshot,
                reader,
                selector=validated_selector,
                text_range=validated_range,
                doc_index=validated_doc_index,
            ),
            timeout=validated_timeout,
        )
    except TimeoutError as exc:
        raise ModelCorrectableError(
            f"Snapshot inspect timed out after {validated_timeout:.2f}s"
        ) from exc


__all__ = [
    "INSPECT_TIMEOUT_S",
    "MAX_INITIAL_DOM_CHARS",
    "MAX_INSPECT_OUTPUT_CHARS",
    "MAX_INSPECT_SELECTOR_CHARS",
    "UNTRUSTED_END",
    "UNTRUSTED_START",
    "CleanedDomResult",
    "InspectResult",
    "clean_html_for_agent",
    "decode_snapshot_bytes",
    "escape_untrusted_delimiters",
    "inspect_snapshot",
    "select_primary_content_subtree",
    "wrap_untrusted_snapshot",
]
