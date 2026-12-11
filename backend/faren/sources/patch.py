"""Atomic SourceSpecPatch protocol and copy-on-write AST-validated applier."""

from __future__ import annotations

import ast
from typing import Annotated, Literal, assert_never
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from faren.errors import ModelCorrectableError
from faren.sources.models import (
    MAX_ACTIVE_LEARNINGS,
    MAX_BROWSER_ACTIONS,
    MAX_LEARNING_NOTE_LENGTH,
    MAX_RETIRED_REASON_LENGTH,
    MAX_SUMMARY_LENGTH,
    BuiltinExtractorRef,
    ExtractorCode,
    ExtractorSpec,
    FetchPlan,
    Learning,
    LearningCategory,
    SourceSpec,
    SpecAuthor,
    UrlTemplatePagination,
)

MAX_EXTRACTOR_CODE_CHARS: int = 100_000
MAX_AGENT_PATCH_PAGES: int = 10


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


class PatchError(ModelCorrectableError):
    """Base error for atomic SourceSpecPatch validation and application failures."""


class PatchOperationError(PatchError):
    """Raised when a patch operation cannot be applied cleanly to a SourceSpec."""


class PatchSyntaxError(PatchError):
    """Raised when candidate extractor code fails AST or entrypoint validation."""


class PatchDryRunError(PatchError):
    """Raised when sandboxed dry-run execution or schema verification fails."""


class SearchReplaceBlock(BaseModel):
    """Exact verbatim search/replace pair applied uniquely to extractor code."""

    model_config = ConfigDict(extra="forbid")

    search: str = Field(..., min_length=1)
    replace: str

    @model_validator(mode="after")
    def _validate_replace_differs_from_search(self) -> SearchReplaceBlock:
        if self.search == self.replace:
            raise ValueError("SearchReplaceBlock.replace must differ from search")
        return self


class ReplaceExtractorCodeOp(BaseModel):
    """Full extractor source replacement (Explore initial authoring or Repairer escalation)."""

    model_config = ConfigDict(extra="forbid")

    op: Literal["replace_extractor_code"] = "replace_extractor_code"
    code: str = Field(..., min_length=1)

    @field_validator("code")
    @classmethod
    def _validate_code_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "code")


class PatchExtractorBlocksOp(BaseModel):
    """Ordered exact search/replace edits applied sequentially to extractor code."""

    model_config = ConfigDict(extra="forbid")

    op: Literal["patch_extractor_blocks"] = "patch_extractor_blocks"
    blocks: list[SearchReplaceBlock] = Field(..., min_length=1)


class AddLearningOp(BaseModel):
    """Append a new active technical learning note to the SourceSpec."""

    model_config = ConfigDict(extra="forbid")

    op: Literal["add_learning"] = "add_learning"
    id: str = Field(..., min_length=1)
    note: str = Field(..., min_length=1, max_length=MAX_LEARNING_NOTE_LENGTH)
    category: LearningCategory = "dom"

    @field_validator("id")
    @classmethod
    def _validate_id_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "id")

    @field_validator("note")
    @classmethod
    def _validate_note_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "note")


class RetireLearningOp(BaseModel):
    """Mark an existing active learning as retired with an explicit reason."""

    model_config = ConfigDict(extra="forbid")

    op: Literal["retire_learning"] = "retire_learning"
    learning_id: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1, max_length=MAX_RETIRED_REASON_LENGTH)

    @field_validator("learning_id")
    @classmethod
    def _validate_learning_id_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "learning_id")

    @field_validator("reason")
    @classmethod
    def _validate_reason_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "reason")


class UpdateFetchPlanOp(BaseModel):
    """Replace the SourceSpec FetchPlan (tier, seed_urls, actions, pagination) atomically."""

    model_config = ConfigDict(extra="forbid")

    op: Literal["update_fetch_plan"] = "update_fetch_plan"
    fetch_plan: FetchPlan


PatchOperation = Annotated[
    ReplaceExtractorCodeOp
    | PatchExtractorBlocksOp
    | UpdateFetchPlanOp
    | AddLearningOp
    | RetireLearningOp,
    Field(discriminator="op"),
]


class SourceSpecPatch(BaseModel):
    """Atomic patch envelope evolving a SourceSpec from ``vN`` to ``vN+1`` (ADR-002)."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(..., min_length=1, max_length=MAX_SUMMARY_LENGTH)
    operations: list[PatchOperation] = Field(..., min_length=1)

    @field_validator("summary")
    @classmethod
    def _validate_summary_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "summary")

    @model_validator(mode="after")
    def _validate_operation_uniqueness(self) -> SourceSpecPatch:
        code_ops = sum(
            1
            for operation in self.operations
            if isinstance(operation, (ReplaceExtractorCodeOp, PatchExtractorBlocksOp))
        )
        if code_ops > 1:
            raise ValueError(
                "SourceSpecPatch allows at most one code-modifying operation "
                "('replace_extractor_code' or 'patch_extractor_blocks')"
            )
        fetch_plan_ops = sum(
            1 for operation in self.operations if isinstance(operation, UpdateFetchPlanOp)
        )
        if fetch_plan_ops > 1:
            raise ValueError("SourceSpecPatch allows at most one 'update_fetch_plan' operation")
        return self


def _normalize_idna_host(raw_host: str) -> str:
    """Normalize a hostname using IDNA ASCII folding, lowercasing, and trailing-dot stripping."""
    stripped = raw_host.strip()
    if not stripped:
        return ""
    # Preserve IPv6 literals without IDNA mangling.
    if ":" in stripped:
        return stripped.lower()
    try:
        return stripped.encode("idna").decode("ascii").rstrip(".").lower()
    except UnicodeError:
        return stripped.rstrip(".").lower()


def _normalized_url_origin(url: str) -> tuple[str, str, int | None]:
    """Return ``(scheme, normalized_host, non_default_port_or_none)`` with IDNA normalization."""
    parsed = urlsplit(url)
    raw_host = (parsed.hostname or "").strip()
    host = _normalize_idna_host(raw_host)
    scheme = (parsed.scheme or "").lower()
    port = parsed.port
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return (scheme, host, None)
    return (scheme, host, port)


def _normalized_url_host_and_port(url: str) -> tuple[str, int | None]:
    """Return ``(normalized_host, non_default_port_or_none)`` for domain/port comparison."""
    _scheme, host, port = _normalized_url_origin(url)
    return (host, port)


def _extract_fetch_plan_origins(plan: FetchPlan) -> frozenset[tuple[str, str, int | None]]:
    origins: set[tuple[str, str, int | None]] = {
        _normalized_url_origin(url) for url in plan.seed_urls
    }
    if isinstance(plan.pagination, UrlTemplatePagination):
        sample_url = plan.pagination.template.replace("{page}", str(plan.pagination.start_page))
        origins.add(_normalized_url_origin(sample_url))
    return frozenset(origins)


def _origin_compatible(
    base_origin: tuple[str, str, int | None],
    candidate_origin: tuple[str, str, int | None],
) -> bool:
    """Return True iff candidate stays on the exact same host/port without https->http downgrade."""
    base_scheme, base_host, base_port = base_origin
    cand_scheme, cand_host, cand_port = candidate_origin
    if base_host != cand_host or base_port != cand_port:
        return False
    # M5 m2 / I3: Reject https -> http downgrade on both default and explicit ports;
    # allow http -> https upgrade ONLY when port is unchanged (e.g., default port 80->443).
    if base_scheme == "https" and cand_scheme != "https":
        return False
    return True


def _extract_fetch_plan_host_ports(plan: FetchPlan) -> frozenset[tuple[str, int | None]]:
    return frozenset((host, port) for _, host, port in _extract_fetch_plan_origins(plan))


def extract_fetch_plan_hosts(plan: FetchPlan) -> frozenset[str]:
    """Return all normalized hostnames referenced by ``plan.seed_urls`` and URL pagination."""
    return frozenset(host for _, host, _ in _extract_fetch_plan_origins(plan))


def url_changes_domain(base_url: str, candidate_url: str) -> bool:
    """Return True if ``candidate_url`` changes host/port or downgrades ``https`` to ``http``."""
    return not _origin_compatible(
        _normalized_url_origin(base_url),
        _normalized_url_origin(candidate_url),
    )


def fetch_plan_changes_domain(old_plan: FetchPlan, new_plan: FetchPlan) -> bool:
    """Return True if ``new_plan`` adds a host/port absent from ``old_plan`` or downgrades HTTPS."""
    old_origins = _extract_fetch_plan_origins(old_plan)
    new_origins = _extract_fetch_plan_origins(new_plan)
    for new_origin in new_origins:
        if not any(_origin_compatible(old_origin, new_origin) for old_origin in old_origins):
            return True
    return False


def validate_extractor_ast(code: str) -> ast.Module:
    """Parse extractor code and verify top-level synchronous ``def extract(reader, log):``."""
    if len(code) > MAX_EXTRACTOR_CODE_CHARS:
        raise PatchSyntaxError(
            f"Extractor code length ({len(code)} chars) exceeds maximum allowed "
            f"({MAX_EXTRACTOR_CODE_CHARS} chars)"
        )
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        if isinstance(exc, SyntaxError):
            location = ""
            if exc.lineno is not None:
                location = f" at line {exc.lineno}"
                if exc.offset is not None:
                    location += f", column {exc.offset}"
            raise PatchSyntaxError(f"Extractor syntax error{location}: {exc.msg}") from exc
        raise PatchSyntaxError(f"Extractor source could not be parsed: {exc}") from exc

    extract_defs = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "extract"
    ]
    if not extract_defs:
        raise PatchSyntaxError(
            "Extractor must define a top-level synchronous `def extract(reader, log):` function"
        )

    extract_fn = extract_defs[-1]
    if isinstance(extract_fn, ast.AsyncFunctionDef):
        raise PatchSyntaxError(
            "Top-level `extract` must be synchronous (`def extract(reader, log):`), not `async def`"
        )

    positional_count = len(extract_fn.args.posonlyargs) + len(extract_fn.args.args)
    if positional_count != 2 or extract_fn.args.vararg is not None:
        raise PatchSyntaxError(
            "Top-level `def extract(reader, log):` must accept exactly 2 positional "
            "arguments without `*args`"
        )
    if not all(default is not None for default in extract_fn.args.kw_defaults):
        raise PatchSyntaxError(
            "Top-level `def extract(reader, log):` must not declare required "
            "keyword-only arguments without defaults"
        )

    return tree


def apply_patch_operations(
    spec: SourceSpec,
    patch: SourceSpecPatch,
    *,
    author: SpecAuthor = "repair",
    allow_domain_change: bool = False,
) -> SourceSpec:
    """Apply a ``SourceSpecPatch`` copy-on-write and return immutable ``vN+1``.

    Per ADR-002 R6, this function performs strictly static AST validation and never
    executes extractor code on the host. Any failure leaves ``spec`` untouched.
    """
    candidate_code: str | None
    if isinstance(spec.extractor, ExtractorCode):
        candidate_code = spec.extractor.source
    elif isinstance(spec.extractor, BuiltinExtractorRef):
        candidate_code = None
    else:
        assert_never(spec.extractor)

    candidate_fetch_plan: FetchPlan = spec.fetch_plan.model_copy(deep=True)
    candidate_learnings = [item.model_copy(deep=True) for item in spec.learnings]

    for op in patch.operations:
        if isinstance(op, ReplaceExtractorCodeOp):
            if candidate_code is None:
                raise PatchOperationError(
                    "Cannot apply 'replace_extractor_code' to a SourceSpec backed by "
                    "BuiltinExtractorRef"
                )
            candidate_code = op.code
        elif isinstance(op, PatchExtractorBlocksOp):
            if candidate_code is None:
                raise PatchOperationError(
                    "Cannot apply 'patch_extractor_blocks' to a SourceSpec backed by "
                    "BuiltinExtractorRef"
                )
            for block_idx, block in enumerate(op.blocks):
                occurrences = candidate_code.count(block.search)
                if occurrences == 0:
                    raise PatchOperationError(
                        f"Patch block {block_idx} search snippet was not found in extractor source"
                    )
                if occurrences > 1:
                    raise PatchOperationError(
                        f"Patch block {block_idx} search snippet matched {occurrences} times; "
                        "expected a unique match (1)"
                    )
                candidate_code = candidate_code.replace(block.search, block.replace, 1)
        elif isinstance(op, UpdateFetchPlanOp):
            is_autonomous = author in {"repair", "explore"}
            if is_autonomous and spec.fetch_plan.secret_header_refs:
                raise PatchOperationError(
                    "Autonomous 'update_fetch_plan' is forbidden on sources with "
                    "secret_header_refs (C2)"
                )
            if (
                is_autonomous
                and op.fetch_plan.secret_header_refs != spec.fetch_plan.secret_header_refs
            ):
                raise PatchOperationError(
                    "Autonomous 'update_fetch_plan' cannot add or modify secret_header_refs (C2)"
                )
            if not allow_domain_change and fetch_plan_changes_domain(
                spec.fetch_plan, op.fetch_plan
            ):
                raise PatchOperationError(
                    "update_fetch_plan cannot change target host/domain without explicit user "
                    "approval (C1)"
                )
            if is_autonomous and op.fetch_plan.max_pages > MAX_AGENT_PATCH_PAGES:
                raise PatchOperationError(
                    f"Agent-authored update_fetch_plan max_pages ({op.fetch_plan.max_pages}) "
                    f"exceeds maximum allowed ({MAX_AGENT_PATCH_PAGES})"
                )
            if is_autonomous and len(op.fetch_plan.actions) > MAX_BROWSER_ACTIONS:
                action_count = len(op.fetch_plan.actions)
                raise PatchOperationError(
                    f"Agent-authored update_fetch_plan actions count ({action_count}) "
                    f"exceeds maximum allowed ({MAX_BROWSER_ACTIONS})"
                )
            candidate_fetch_plan = op.fetch_plan.model_copy(deep=True)
        elif isinstance(op, AddLearningOp):
            if any(item.id == op.id for item in candidate_learnings):
                raise PatchOperationError(f"Learning ID {op.id!r} already exists in SourceSpec")
            candidate_learnings.append(
                Learning(
                    id=op.id,
                    note=op.note,
                    category=op.category,
                    active=True,
                )
            )
        elif isinstance(op, RetireLearningOp):
            match_idx: int | None = None
            for idx, item in enumerate(candidate_learnings):
                if item.id == op.learning_id:
                    match_idx = idx
                    break
            if match_idx is None:
                raise PatchOperationError(f"Cannot retire unknown learning ID {op.learning_id!r}")
            target = candidate_learnings[match_idx]
            if not target.active:
                raise PatchOperationError(f"Learning ID {op.learning_id!r} is already retired")
            candidate_learnings[match_idx] = Learning(
                id=target.id,
                note=target.note,
                category=target.category,
                active=False,
                retired_reason=op.reason,
            )
        else:
            assert_never(op)

    active_count = sum(1 for item in candidate_learnings if item.active)
    if active_count > MAX_ACTIVE_LEARNINGS:
        raise PatchOperationError(
            f"Patch would produce {active_count} active learnings, "
            f"exceeding the maximum of {MAX_ACTIVE_LEARNINGS}"
        )

    candidate_extractor: ExtractorSpec
    if candidate_code is not None:
        validate_extractor_ast(candidate_code)
        candidate_extractor = ExtractorCode(source=candidate_code)
    else:
        candidate_extractor = spec.extractor.model_copy(deep=True)

    return SourceSpec(
        version=spec.version + 1,
        fetch_plan=candidate_fetch_plan,
        record_schema=spec.record_schema.model_copy(deep=True),
        record_key=list(spec.record_key),
        expectations=spec.expectations.model_copy(deep=True),
        extractor=candidate_extractor,
        learnings=candidate_learnings,
        author=author,
        summary=patch.summary,
    )


__all__ = [
    "MAX_AGENT_PATCH_PAGES",
    "MAX_EXTRACTOR_CODE_CHARS",
    "AddLearningOp",
    "PatchDryRunError",
    "PatchError",
    "PatchExtractorBlocksOp",
    "PatchOperation",
    "PatchOperationError",
    "PatchSyntaxError",
    "ReplaceExtractorCodeOp",
    "RetireLearningOp",
    "SearchReplaceBlock",
    "SourceSpecPatch",
    "UpdateFetchPlanOp",
    "apply_patch_operations",
    "extract_fetch_plan_hosts",
    "fetch_plan_changes_domain",
    "url_changes_domain",
    "validate_extractor_ast",
]
