"""Zero-dependency strict flat YAML frontmatter + Markdown parser/serializer for Skills (M6b H4)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from faren.storage.repositories import (
    SKILL_DESCRIPTION_MAX_CHARS,
    SKILL_INSTRUCTIONS_MAX_CHARS,
    SKILL_NAME_MAX_CHARS,
    SKILL_SLUG_MAX_CHARS,
)

SKILL_DOCUMENT_MAX_BYTES: int = 8_192
SKILL_MAX_TAGS: int = 10
SKILL_SLUG_RE: re.Pattern[str] = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$", re.ASCII)
SKILL_TAG_RE: re.Pattern[str] = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$", re.ASCII)
ALLOWED_FRONTMATTER_KEYS: frozenset[str] = frozenset(
    {"slug", "name", "description", "tags", "enabled"}
)
_BLOCK_SCALAR_MARKERS: frozenset[str] = frozenset({"|", "|-", "|+", ">", ">-", ">+"})
_FORBIDDEN_UNQUOTED_PREFIXES: tuple[str, ...] = (
    "&",
    "*",
    "!",
    "{",
    "[",
    "|",
    ">",
    "?",
    "@",
    "`",
    "%",
)


class SkillMarkdownError(ValueError):
    """Raised when a Skill Markdown+YAML document or field fails strict validation."""


class ParsedSkillMarkdown(BaseModel):
    """Validated Skill fields parsed from a portable YAML-frontmatter Markdown document."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str
    name: str
    description: str = ""
    tags: tuple[str, ...] = ()
    enabled: bool = True
    instructions: str


def _reject_control_chars(value: str, *, field_name: str, allow_multiline: bool) -> None:
    for ch in value:
        code = ord(ch)
        if code == 0x7F or (code < 0x20 and ch not in ("\n", "\r", "\t")):
            raise SkillMarkdownError(f"{field_name} contains disallowed control characters")
        if not allow_multiline and ch in ("\n", "\r", "\t"):
            raise SkillMarkdownError(f"{field_name} must be a single-line value")


def validate_skill_fields(
    *,
    slug: str,
    name: str,
    description: str = "",
    tags: Sequence[str] = (),
    enabled: bool = True,
    instructions: str,
) -> ParsedSkillMarkdown:
    """Validate and normalize all Skill fields against M6b H4/C3 contracts."""
    if not isinstance(slug, str):
        raise SkillMarkdownError("slug must be a string")
    _reject_control_chars(slug, field_name="slug", allow_multiline=False)
    clean_slug = slug.strip()
    if len(clean_slug) > SKILL_SLUG_MAX_CHARS or not SKILL_SLUG_RE.fullmatch(clean_slug):
        raise SkillMarkdownError(
            "slug must match ^[a-z0-9][a-z0-9_-]{0,63}$ (lowercase ASCII slug)"
        )

    if not isinstance(name, str):
        raise SkillMarkdownError("name must be a string")
    _reject_control_chars(name, field_name="name", allow_multiline=False)
    clean_name = name.strip()
    if not clean_name:
        raise SkillMarkdownError("name must not be empty")
    if len(clean_name) > SKILL_NAME_MAX_CHARS:
        raise SkillMarkdownError(f"name exceeds {SKILL_NAME_MAX_CHARS} characters")

    if not isinstance(description, str):
        raise SkillMarkdownError("description must be a string")
    _reject_control_chars(description, field_name="description", allow_multiline=False)
    clean_description = description.strip()
    if len(clean_description) > SKILL_DESCRIPTION_MAX_CHARS:
        raise SkillMarkdownError(f"description exceeds {SKILL_DESCRIPTION_MAX_CHARS} characters")

    if not isinstance(enabled, bool):
        raise SkillMarkdownError("enabled must be a boolean")

    if isinstance(tags, (str, bytes)):
        raise SkillMarkdownError("tags must be a list of tag slugs")
    deduped_tags: list[str] = []
    seen_tags: set[str] = set()
    for raw_tag in tags:
        if not isinstance(raw_tag, str):
            raise SkillMarkdownError("Each tag must be a string")
        _reject_control_chars(raw_tag, field_name="tag", allow_multiline=False)
        clean_tag = raw_tag.strip()
        if not SKILL_TAG_RE.fullmatch(clean_tag):
            raise SkillMarkdownError(
                f"Invalid tag {raw_tag!r}: must match ^[a-z0-9][a-z0-9_-]{{0,31}}$"
            )
        if clean_tag not in seen_tags:
            seen_tags.add(clean_tag)
            deduped_tags.append(clean_tag)
    if len(deduped_tags) > SKILL_MAX_TAGS:
        raise SkillMarkdownError(f"At most {SKILL_MAX_TAGS} tags are permitted")

    if not isinstance(instructions, str):
        raise SkillMarkdownError("instructions must be a string")
    normalized_body = instructions.replace("\r\n", "\n").replace("\r", "\n")
    _reject_control_chars(normalized_body, field_name="instructions", allow_multiline=True)
    clean_instructions = normalized_body.strip()
    if not clean_instructions:
        raise SkillMarkdownError("instructions must not be empty")
    if len(clean_instructions) > SKILL_INSTRUCTIONS_MAX_CHARS:
        raise SkillMarkdownError(f"instructions exceeds {SKILL_INSTRUCTIONS_MAX_CHARS} characters")

    return ParsedSkillMarkdown(
        slug=clean_slug,
        name=clean_name,
        description=clean_description,
        tags=tuple(deduped_tags),
        enabled=enabled,
        instructions=clean_instructions,
    )


def _parse_yaml_scalar(raw_value: str, *, field_name: str) -> str:
    value = raw_value.strip()
    if not value:
        return ""
    if value in _BLOCK_SCALAR_MARKERS:
        raise SkillMarkdownError(
            f"Multiline YAML block scalars ({value!r}) are not supported in {field_name}"
        )
    if value.startswith('"'):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError as exc:
            raise SkillMarkdownError(
                f"Invalid double-quoted string in {field_name}: {exc.msg}"
            ) from exc
        if not isinstance(decoded, str):
            raise SkillMarkdownError(f"{field_name} must be a string")
        return decoded
    if value.startswith("'"):
        if len(value) < 2 or not value.endswith("'"):
            raise SkillMarkdownError(f"Unclosed single-quoted string in {field_name}")
        inner = value[1:-1]
        # Verify single quotes inside single-quoted YAML strings are strictly doubled ('').
        idx = 0
        out: list[str] = []
        while idx < len(inner):
            ch = inner[idx]
            if ch == "'":
                if idx + 1 < len(inner) and inner[idx + 1] == "'":
                    out.append("'")
                    idx += 2
                    continue
                raise SkillMarkdownError(f"Unescaped single quote in {field_name}")
            out.append(ch)
            idx += 1
        return "".join(out)
    if value.startswith(_FORBIDDEN_UNQUOTED_PREFIXES):
        raise SkillMarkdownError(
            f"Unsupported YAML syntax in {field_name}: anchors, aliases, tags, and nested "
            "structures are not allowed"
        )
    if " #" in value or "\t#" in value:
        raise SkillMarkdownError(
            f"Unquoted '#' comments inside scalar values are not allowed in {field_name}; "
            "quote the string"
        )
    if ": " in value or value.endswith(":"):
        raise SkillMarkdownError(
            f"Unquoted mapping separator ':' inside {field_name}; quote the string"
        )
    return value


def _parse_flow_tags(raw_value: str) -> list[str]:
    text = raw_value.strip()
    if not text.startswith("[") or not text.endswith("]"):
        raise SkillMarkdownError("tags flow list must be enclosed in '[' and ']'")
    inner = text[1:-1].strip()
    if not inner:
        return []
    tokens: list[str] = []
    idx = 0
    n = len(inner)
    while idx < n:
        while idx < n and inner[idx] in (" ", "\t"):
            idx += 1
        if idx >= n:
            break
        ch = inner[idx]
        if ch in ("[", "{", "]", "}"):
            raise SkillMarkdownError("Nested structures are not permitted inside tags")
        if ch == '"':
            end = idx + 1
            escaped = False
            while end < n:
                cur = inner[end]
                if escaped:
                    escaped = False
                elif cur == "\\":
                    escaped = True
                elif cur == '"':
                    break
                end += 1
            if end >= n or inner[end] != '"':
                raise SkillMarkdownError("Unclosed double-quoted tag in tags list")
            token_raw = inner[idx : end + 1]
            tokens.append(_parse_yaml_scalar(token_raw, field_name="tags"))
            idx = end + 1
        elif ch == "'":
            end = idx + 1
            while end < n:
                if inner[end] == "'":
                    if end + 1 < n and inner[end + 1] == "'":
                        end += 2
                        continue
                    break
                end += 1
            if end >= n or inner[end] != "'":
                raise SkillMarkdownError("Unclosed single-quoted tag in tags list")
            token_raw = inner[idx : end + 1]
            tokens.append(_parse_yaml_scalar(token_raw, field_name="tags"))
            idx = end + 1
        else:
            start = idx
            while idx < n and inner[idx] != ",":
                if inner[idx] in ("[", "]", "{", "}"):
                    raise SkillMarkdownError("Nested structures are not permitted inside tags")
                idx += 1
            token_raw = inner[start:idx].strip()
            if not token_raw:
                raise SkillMarkdownError("Empty element in tags list")
            tokens.append(_parse_yaml_scalar(token_raw, field_name="tags"))
        while idx < n and inner[idx] in (" ", "\t"):
            idx += 1
        if idx < n:
            if inner[idx] != ",":
                raise SkillMarkdownError("Expected ',' between items in tags list")
            idx += 1
            while idx < n and inner[idx] in (" ", "\t"):
                idx += 1
            if idx >= n:
                raise SkillMarkdownError("Trailing comma is not allowed in tags list")
    return tokens


def parse_skill_markdown(raw_text: str) -> ParsedSkillMarkdown:
    """Parse and validate a strict flat YAML-frontmatter + Markdown Skill document (C3)."""
    if not isinstance(raw_text, str):
        raise SkillMarkdownError("Skill document must be a string")
    if len(raw_text.encode("utf-8")) > SKILL_DOCUMENT_MAX_BYTES:
        raise SkillMarkdownError(
            f"Skill document exceeds maximum size ({SKILL_DOCUMENT_MAX_BYTES} UTF-8 bytes)"
        )

    text = raw_text[1:] if raw_text.startswith("\ufeff") else raw_text
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    _reject_control_chars(text, field_name="document", allow_multiline=True)

    lines = text.split("\n")
    if not lines or lines[0] != "---":
        raise SkillMarkdownError("Skill document must start with YAML frontmatter delimiter '---'")

    closing_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx] == "---":
            closing_idx = idx
            break
    if closing_idx is None:
        raise SkillMarkdownError("Skill document is missing closing frontmatter delimiter '---'")

    frontmatter_lines = lines[1:closing_idx]
    body = "\n".join(lines[closing_idx + 1 :])

    seen_keys: set[str] = set()
    fields: dict[str, object] = {}
    in_block_tags = False
    block_tags: list[str] = []

    for line_no, raw_line in enumerate(frontmatter_lines, start=2):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        if raw_line.startswith((" ", "\t")):
            if not in_block_tags:
                raise SkillMarkdownError(
                    f"Line {line_no}: nested YAML structures are not supported in frontmatter"
                )
            if not stripped.startswith("-"):
                raise SkillMarkdownError(
                    f"Line {line_no}: expected flat '- tag' item under 'tags:'"
                )
            item_part = stripped[1:]
            if item_part and not item_part[0].isspace():
                raise SkillMarkdownError(
                    f"Line {line_no}: expected space after '-' in tags block list"
                )
            item_raw = item_part.strip()
            if not item_raw:
                raise SkillMarkdownError(f"Line {line_no}: empty item in tags block list")
            if item_raw.startswith("-"):
                raise SkillMarkdownError(f"Line {line_no}: nested list inside tags is not allowed")
            block_tags.append(_parse_yaml_scalar(item_raw, field_name="tags"))
            continue

        # Also support unindented "- tag" directly following "tags:".
        if in_block_tags and stripped.startswith("-"):
            item_part = stripped[1:]
            if item_part and not item_part[0].isspace():
                raise SkillMarkdownError(
                    f"Line {line_no}: expected space after '-' in tags block list"
                )
            item_raw = item_part.strip()
            if not item_raw:
                raise SkillMarkdownError(f"Line {line_no}: empty item in tags block list")
            if item_raw.startswith("-"):
                raise SkillMarkdownError(f"Line {line_no}: nested list inside tags is not allowed")
            block_tags.append(_parse_yaml_scalar(item_raw, field_name="tags"))
            continue

        if in_block_tags:
            fields["tags"] = block_tags
            in_block_tags = False

        if ":" not in raw_line:
            raise SkillMarkdownError(f"Line {line_no}: expected 'key: value' entry in frontmatter")
        raw_key, raw_val = raw_line.split(":", 1)
        key = raw_key.strip()
        if not key or key != raw_key:
            raise SkillMarkdownError(f"Line {line_no}: invalid frontmatter key {raw_key!r}")
        if key == "<<":
            raise SkillMarkdownError(f"Line {line_no}: YAML merge key '<<' is not allowed")
        if key not in ALLOWED_FRONTMATTER_KEYS:
            raise SkillMarkdownError(f"Line {line_no}: unknown frontmatter key {key!r}")
        if key in seen_keys:
            raise SkillMarkdownError(f"Line {line_no}: duplicate frontmatter key {key!r}")
        seen_keys.add(key)

        val_stripped = raw_val.strip()
        if key == "tags":
            if not val_stripped:
                in_block_tags = True
                block_tags = []
            elif val_stripped.startswith("["):
                fields["tags"] = _parse_flow_tags(val_stripped)
            else:
                raise SkillMarkdownError(
                    f"Line {line_no}: 'tags' must be a flow list [...] or block list"
                )
        elif key == "enabled":
            low = val_stripped.lower()
            if low == "true":
                fields["enabled"] = True
            elif low == "false":
                fields["enabled"] = False
            else:
                raise SkillMarkdownError(f"Line {line_no}: 'enabled' must be boolean true or false")
        else:
            if not val_stripped:
                fields[key] = ""
            else:
                fields[key] = _parse_yaml_scalar(val_stripped, field_name=key)

    if in_block_tags:
        fields["tags"] = block_tags

    if "slug" not in fields or "name" not in fields:
        raise SkillMarkdownError("Frontmatter must include required keys 'slug' and 'name'")

    raw_slug = fields["slug"]
    raw_name = fields["name"]
    raw_desc = fields.get("description", "")
    raw_tags = fields.get("tags", [])
    raw_enabled = fields.get("enabled", True)

    return validate_skill_fields(
        slug=raw_slug if isinstance(raw_slug, str) else "",
        name=raw_name if isinstance(raw_name, str) else "",
        description=raw_desc if isinstance(raw_desc, str) else "",
        tags=raw_tags if isinstance(raw_tags, list) else [],
        enabled=raw_enabled if isinstance(raw_enabled, bool) else True,
        instructions=body,
    )


def serialize_skill_markdown(
    *,
    slug: str,
    name: str,
    description: str = "",
    tags: Sequence[str] = (),
    enabled: bool = True,
    instructions: str,
) -> str:
    """Serialize a Skill into a lossless, JSON-quoted YAML-frontmatter Markdown document (C3)."""
    validated = validate_skill_fields(
        slug=slug,
        name=name,
        description=description,
        tags=tags,
        enabled=enabled,
        instructions=instructions,
    )
    quoted_tags = ", ".join(json.dumps(tag, ensure_ascii=False) for tag in validated.tags)
    lines = [
        "---",
        f"slug: {validated.slug}",
        f"name: {json.dumps(validated.name, ensure_ascii=False)}",
        f"description: {json.dumps(validated.description, ensure_ascii=False)}",
        f"tags: [{quoted_tags}]",
        f"enabled: {'true' if validated.enabled else 'false'}",
        "---",
        "",
        validated.instructions,
        "",
    ]
    document = "\n".join(lines)
    if len(document.encode("utf-8")) > SKILL_DOCUMENT_MAX_BYTES:
        raise SkillMarkdownError(
            f"Serialized skill document exceeds {SKILL_DOCUMENT_MAX_BYTES} UTF-8 bytes"
        )
    return document


__all__ = [
    "ALLOWED_FRONTMATTER_KEYS",
    "SKILL_DOCUMENT_MAX_BYTES",
    "SKILL_MAX_TAGS",
    "SKILL_SLUG_RE",
    "SKILL_TAG_RE",
    "ParsedSkillMarkdown",
    "SkillMarkdownError",
    "parse_skill_markdown",
    "serialize_skill_markdown",
    "validate_skill_fields",
]
