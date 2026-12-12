"""User-defined Skills CRUD, Markdown import/export, and bounded Analyst context loader (M6b H4)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict

from faren.agent.dom_inspector import escape_untrusted_delimiters
from faren.ids import new_ulid
from faren.llm.redaction import redact_secrets
from faren.skills.markdown import (
    SkillMarkdownError,
    parse_skill_markdown,
    serialize_skill_markdown,
    validate_skill_fields,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    AuditLogRepository,
    RadarRepository,
    SkillRepository,
    SkillRow,
    SkillSlugConflictError,
)
from faren.time import UtcDatetime, validate_utc_datetime

MAX_ANALYST_SKILLS: int = 5
MAX_ANALYST_SKILLS_TOTAL_CHARS: int = 2_000
_UNSET: object = object()


class SkillServiceError(Exception):
    """Base domain error for ``SkillService`` operations."""


class SkillNotFoundError(SkillServiceError):
    """Raised when a Skill ID does not exist (404)."""


class SkillRadarNotFoundError(SkillServiceError):
    """Raised when ``scope_radar_id`` references a non-existent Radar (404, C3)."""


class SkillConflictError(SkillServiceError):
    """Raised when a Skill slug already exists (409)."""


class SkillValidationError(SkillServiceError):
    """Raised when Skill fields or imported Markdown fail validation (422)."""


class SkillRecord(BaseModel):
    """Typed domain view of a persisted Skill with parsed ``tags`` list."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    skill_id: str
    slug: str
    name: str
    description: str
    instructions: str
    tags: list[str]
    scope_radar_id: str | None
    enabled: bool
    is_builtin: bool
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @classmethod
    def from_row(cls, row: SkillRow) -> SkillRecord:
        try:
            raw_tags = json.loads(row.tags_json)
        except json.JSONDecodeError:
            raw_tags = []
        tags = [str(item) for item in raw_tags] if isinstance(raw_tags, list) else []
        return cls(
            skill_id=row.skill_id,
            slug=row.slug,
            name=row.name,
            description=row.description,
            instructions=row.instructions,
            tags=tags,
            scope_radar_id=row.scope_radar_id,
            enabled=row.enabled,
            is_builtin=row.is_builtin,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


def _truncate_redacted_preserving_tokens(
    redacted_text: str,
    *,
    max_chars: int,
    secrets: Sequence[str],
) -> str:
    """Truncate already-redacted text to <= ``max_chars`` without splitting ``[REDACTED]`` (C3)."""
    if len(redacted_text) <= max_chars:
        return redacted_text
    if max_chars <= 0:
        return ""

    cut = max_chars
    while cut > 0:
        candidate = redacted_text[:cut].rstrip()
        last_open = candidate.rfind("[")
        if last_open != -1:
            tail = candidate[last_open:]
            if tail != "[REDACTED]" and "[REDACTED]".startswith(tail):
                candidate = candidate[:last_open].rstrip()
        rescrubbed = redact_secrets(candidate, secrets)
        if len(rescrubbed) <= max_chars:
            return rescrubbed
        overshoot = len(rescrubbed) - max_chars
        next_cut = min(len(candidate), cut) - max(1, overshoot)
        if next_cut >= cut:
            next_cut = cut - 1
        cut = next_cut
    return ""


def format_skills_context_for_analyst_tx(
    conn: sqlite3.Connection,
    *,
    radar_id: str | None,
    secrets: Sequence[str] = (),
    max_skills: int = MAX_ANALYST_SKILLS,
    max_total_chars: int = MAX_ANALYST_SKILLS_TOTAL_CHARS,
) -> str | None:
    """Load and safely format <= 5 matching enabled Skills within <= 2,000 chars (C3/H4).

    Returns ``None`` when zero enabled matching skills exist so Analyst prompts remain byte-for-byte
    identical to M5. Both ``name`` and ``instructions`` are secret-scrubbed and delimiter-escaped
    BEFORE bounded truncation.
    """
    rows = SkillRepository.list_for_analyst(conn, radar_id=radar_id, limit=max_skills)
    if not rows:
        return None

    blocks: list[str] = []
    used_chars = 0
    for row in rows:
        safe_name = " ".join(escape_untrusted_delimiters(redact_secrets(row.name, secrets)).split())
        safe_name = _truncate_redacted_preserving_tokens(safe_name, max_chars=120, secrets=secrets)
        safe_instructions = escape_untrusted_delimiters(
            redact_secrets(row.instructions, secrets)
        ).strip()
        if not safe_name or not safe_instructions:
            continue
        scope_tag = "radar" if row.scope_radar_id is not None else "workspace"
        header = f"- [{scope_tag}] {safe_name}:\n"
        sep_len = 1 if blocks else 0
        remaining = max_total_chars - used_chars - sep_len
        if remaining <= len(header) + 12:
            break
        body_budget = remaining - len(header)
        bounded_body = _truncate_redacted_preserving_tokens(
            safe_instructions,
            max_chars=body_budget,
            secrets=secrets,
        )
        if not bounded_body:
            break
        block = f"{header}{bounded_body}"
        blocks.append(block)
        used_chars += sep_len + len(block)
        if used_chars >= max_total_chars:
            break

    if not blocks:
        return None
    joined = "\n".join(blocks)
    if len(joined) > max_total_chars:
        joined = _truncate_redacted_preserving_tokens(
            joined, max_chars=max_total_chars, secrets=secrets
        )
    return joined or None


class SkillService:
    """Authoritative manager for user-defined Skills CRUD and Markdown export/import (M6b)."""

    def __init__(
        self,
        *,
        db: Database,
        secrets_provider: Callable[[], Iterable[str]] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._secrets_provider = secrets_provider
        self._clock = clock if clock is not None else (lambda: datetime.now(UTC))

    def _now(self) -> datetime:
        return validate_utc_datetime(self._clock())

    def _active_secrets(self) -> tuple[str, ...]:
        if self._secrets_provider is None:
            return ()
        try:
            return tuple(s for s in self._secrets_provider() if s)
        except Exception:
            return ()

    @staticmethod
    def _validate_scope_radar_in_tx(
        conn: sqlite3.Connection,
        scope_radar_id: str | None,
    ) -> str | None:
        if scope_radar_id is None:
            return None
        clean_rid = scope_radar_id.strip()
        if not clean_rid:
            return None
        if RadarRepository.get(conn, clean_rid) is None:
            raise SkillRadarNotFoundError(f"Radar {clean_rid!r} was not found")
        return clean_rid

    async def list_skills(
        self,
        *,
        enabled: bool | None = None,
        scope_radar_id: str | None = None,
    ) -> list[SkillRecord]:
        """List Skills ordered by name ASC with optional ``enabled`` and ``scope_radar_id``."""
        clean_rid = scope_radar_id.strip() if isinstance(scope_radar_id, str) else None
        if clean_rid == "":
            clean_rid = None
        rows = await self._db.run(
            lambda conn: SkillRepository.list_all(conn, enabled=enabled, scope_radar_id=clean_rid)
        )
        return [SkillRecord.from_row(row) for row in rows]

    async def get_skill(self, skill_id: str) -> SkillRecord:
        """Return one Skill by ID or raise ``SkillNotFoundError``."""
        if not isinstance(skill_id, str) or not skill_id.strip():
            raise SkillValidationError("skill_id must not be empty")
        row = await self._db.run(lambda conn: SkillRepository.get(conn, skill_id.strip()))
        if row is None:
            raise SkillNotFoundError(f"Skill {skill_id!r} was not found")
        return SkillRecord.from_row(row)

    async def create_skill(
        self,
        *,
        slug: str,
        name: str,
        description: str = "",
        instructions: str,
        tags: Sequence[str] = (),
        scope_radar_id: str | None = None,
        enabled: bool = True,
    ) -> SkillRecord:
        """Validate and create a new user-defined Skill (always forcing ``is_builtin=False``)."""
        try:
            validated = validate_skill_fields(
                slug=slug,
                name=name,
                description=description,
                tags=tags,
                enabled=enabled,
                instructions=instructions,
            )
            # Enforce serialized Markdown document size <= 8 KiB as well so export always succeeds.
            serialize_skill_markdown(
                slug=validated.slug,
                name=validated.name,
                description=validated.description,
                tags=validated.tags,
                enabled=validated.enabled,
                instructions=validated.instructions,
            )
        except SkillMarkdownError as exc:
            raise SkillValidationError(str(exc)) from exc

        now = self._now()
        skill_id = f"skl_{new_ulid(int(now.timestamp() * 1000))}"
        active_secrets = self._active_secrets()
        tags_json = json.dumps(list(validated.tags), ensure_ascii=False, separators=(",", ":"))

        def _tx(conn: sqlite3.Connection) -> SkillRow:
            clean_rid = self._validate_scope_radar_in_tx(conn, scope_radar_id)
            created = SkillRepository.create(
                conn,
                SkillRow(
                    skill_id=skill_id,
                    slug=validated.slug,
                    name=validated.name,
                    description=validated.description,
                    instructions=validated.instructions,
                    tags_json=tags_json,
                    scope_radar_id=clean_rid,
                    enabled=validated.enabled,
                    is_builtin=False,
                    created_at=now,
                    updated_at=now,
                ),
            )
            AuditLogRepository.insert(
                conn,
                actor="user",
                action="skill.created",
                resource_type="skill",
                resource_id=skill_id,
                detail={
                    "slug": validated.slug,
                    "scope_radar_id": clean_rid,
                    "enabled": validated.enabled,
                },
                created_at=now,
                secrets=active_secrets,
            )
            return created

        try:
            row = await self._db.run(_tx)
        except SkillSlugConflictError as exc:
            raise SkillConflictError(str(exc)) from exc
        return SkillRecord.from_row(row)

    async def update_skill(
        self,
        skill_id: str,
        *,
        slug: str | object = _UNSET,
        name: str | object = _UNSET,
        description: str | object = _UNSET,
        instructions: str | object = _UNSET,
        tags: Sequence[str] | object = _UNSET,
        scope_radar_id: str | None | object = _UNSET,
        enabled: bool | object = _UNSET,
    ) -> SkillRecord:
        """Partially update a Skill (``scope_radar_id=None`` explicitly clears to global, C3)."""
        if not isinstance(skill_id, str) or not skill_id.strip():
            raise SkillValidationError("skill_id must not be empty")
        clean_id = skill_id.strip()
        now = self._now()
        active_secrets = self._active_secrets()

        def _tx(conn: sqlite3.Connection) -> SkillRow:
            existing = SkillRepository.get(conn, clean_id)
            if existing is None:
                raise SkillNotFoundError(f"Skill {clean_id!r} was not found")
            existing_record = SkillRecord.from_row(existing)

            next_slug = existing.slug if slug is _UNSET else slug
            next_name = existing.name if name is _UNSET else name
            next_desc = existing.description if description is _UNSET else description
            next_instr = existing.instructions if instructions is _UNSET else instructions
            next_tags = existing_record.tags if tags is _UNSET else tags
            next_enabled = existing.enabled if enabled is _UNSET else enabled

            if scope_radar_id is _UNSET:
                next_scope = existing.scope_radar_id
            elif scope_radar_id is None:
                next_scope = None
            elif isinstance(scope_radar_id, str):
                next_scope = self._validate_scope_radar_in_tx(conn, scope_radar_id)
            else:
                raise SkillValidationError("scope_radar_id must be a string or null")

            if not isinstance(next_slug, str):
                raise SkillValidationError("slug must be a string")
            if not isinstance(next_name, str):
                raise SkillValidationError("name must be a string")
            if not isinstance(next_desc, str):
                raise SkillValidationError("description must be a string")
            if not isinstance(next_instr, str):
                raise SkillValidationError("instructions must be a string")
            if not isinstance(next_enabled, bool):
                raise SkillValidationError("enabled must be a boolean")
            if not isinstance(next_tags, Sequence) or isinstance(next_tags, (str, bytes)):
                raise SkillValidationError("tags must be a list of tag slugs")

            try:
                validated = validate_skill_fields(
                    slug=next_slug,
                    name=next_name,
                    description=next_desc,
                    tags=next_tags,
                    enabled=next_enabled,
                    instructions=next_instr,
                )
                serialize_skill_markdown(
                    slug=validated.slug,
                    name=validated.name,
                    description=validated.description,
                    tags=validated.tags,
                    enabled=validated.enabled,
                    instructions=validated.instructions,
                )
            except SkillMarkdownError as exc:
                raise SkillValidationError(str(exc)) from exc

            tags_json = json.dumps(list(validated.tags), ensure_ascii=False, separators=(",", ":"))
            updated = existing.model_copy(
                update={
                    "slug": validated.slug,
                    "name": validated.name,
                    "description": validated.description,
                    "instructions": validated.instructions,
                    "tags_json": tags_json,
                    "scope_radar_id": next_scope,
                    "enabled": validated.enabled,
                    "updated_at": now,
                }
            )
            saved = SkillRepository.update(conn, updated)
            AuditLogRepository.insert(
                conn,
                actor="user",
                action="skill.updated",
                resource_type="skill",
                resource_id=clean_id,
                detail={
                    "slug": saved.slug,
                    "scope_radar_id": saved.scope_radar_id,
                    "enabled": saved.enabled,
                },
                created_at=now,
                secrets=active_secrets,
            )
            return saved

        try:
            row = await self._db.run(_tx)
        except SkillSlugConflictError as exc:
            raise SkillConflictError(str(exc)) from exc
        return SkillRecord.from_row(row)

    async def delete_skill(self, skill_id: str) -> None:
        """Delete a Skill by ID and write an audit entry."""
        if not isinstance(skill_id, str) or not skill_id.strip():
            raise SkillValidationError("skill_id must not be empty")
        clean_id = skill_id.strip()
        now = self._now()
        active_secrets = self._active_secrets()

        def _tx(conn: sqlite3.Connection) -> bool:
            existing = SkillRepository.get(conn, clean_id)
            if existing is None:
                return False
            deleted = SkillRepository.delete(conn, clean_id)
            if deleted:
                AuditLogRepository.insert(
                    conn,
                    actor="user",
                    action="skill.deleted",
                    resource_type="skill",
                    resource_id=clean_id,
                    detail={"slug": existing.slug},
                    created_at=now,
                    secrets=active_secrets,
                )
            return deleted

        if not await self._db.run(_tx):
            raise SkillNotFoundError(f"Skill {clean_id!r} was not found")

    async def export_skill_markdown(self, skill_id: str) -> tuple[SkillRecord, str]:
        """Export one Skill as a portable YAML-frontmatter Markdown document."""
        record = await self.get_skill(skill_id)
        try:
            markdown = serialize_skill_markdown(
                slug=record.slug,
                name=record.name,
                description=record.description,
                tags=record.tags,
                enabled=record.enabled,
                instructions=record.instructions,
            )
        except SkillMarkdownError as exc:
            raise SkillValidationError(str(exc)) from exc
        return record, markdown

    async def import_skill_markdown(
        self,
        *,
        markdown: str,
        scope_radar_id: str | None = None,
    ) -> SkillRecord:
        """Parse and import a portable Markdown+YAML Skill (409 on duplicate slug, C3)."""
        try:
            parsed = parse_skill_markdown(markdown)
        except SkillMarkdownError as exc:
            raise SkillValidationError(str(exc)) from exc

        now = self._now()
        skill_id = f"skl_{new_ulid(int(now.timestamp() * 1000))}"
        active_secrets = self._active_secrets()
        tags_json = json.dumps(list(parsed.tags), ensure_ascii=False, separators=(",", ":"))

        def _tx(conn: sqlite3.Connection) -> SkillRow:
            clean_rid = self._validate_scope_radar_in_tx(conn, scope_radar_id)
            created = SkillRepository.create(
                conn,
                SkillRow(
                    skill_id=skill_id,
                    slug=parsed.slug,
                    name=parsed.name,
                    description=parsed.description,
                    instructions=parsed.instructions,
                    tags_json=tags_json,
                    scope_radar_id=clean_rid,
                    enabled=parsed.enabled,
                    is_builtin=False,
                    created_at=now,
                    updated_at=now,
                ),
            )
            AuditLogRepository.insert(
                conn,
                actor="user",
                action="skill.imported",
                resource_type="skill",
                resource_id=skill_id,
                detail={
                    "slug": parsed.slug,
                    "scope_radar_id": clean_rid,
                    "enabled": parsed.enabled,
                },
                created_at=now,
                secrets=active_secrets,
            )
            return created

        try:
            row = await self._db.run(_tx)
        except SkillSlugConflictError as exc:
            raise SkillConflictError(str(exc)) from exc
        return SkillRecord.from_row(row)


__all__ = [
    "MAX_ANALYST_SKILLS",
    "MAX_ANALYST_SKILLS_TOTAL_CHARS",
    "_UNSET",
    "SkillConflictError",
    "SkillNotFoundError",
    "SkillRadarNotFoundError",
    "SkillRecord",
    "SkillService",
    "SkillServiceError",
    "SkillValidationError",
    "format_skills_context_for_analyst_tx",
]
