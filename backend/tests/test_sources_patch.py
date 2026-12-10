"""Tests for atomic SourceSpecPatch protocol and copy-on-write AST applier."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from faren.errors import ModelCorrectableError
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sources import patch as sources_patch
from faren.sources.models import (
    BuiltinExtractorRef,
    ExtractorCode,
    FetchPlan,
    Learning,
    SourceSpec,
)
from faren.sources.patch import (
    MAX_EXTRACTOR_CODE_CHARS,
    AddLearningOp,
    PatchDryRunError,
    PatchError,
    PatchExtractorBlocksOp,
    PatchOperation,
    PatchOperationError,
    PatchSyntaxError,
    ReplaceExtractorCodeOp,
    RetireLearningOp,
    SearchReplaceBlock,
    SourceSpecPatch,
    apply_patch_operations,
    validate_extractor_ast,
)

INITIAL_EXTRACTOR = """def _normalize(text: str) -> str:
    return text.strip()


def extract(reader, log):
    items = []
    selector = "table.old-list tr"
    for doc in reader.bundle.documents:
        items.append({"selector": selector, "url": doc.url})
    return items
"""


def _sample_spec(**overrides: Any) -> SourceSpec:
    defaults: dict[str, Any] = {
        "version": 1,
        "fetch_plan": FetchPlan(
            seed_urls=["https://example.org/announcements"],
            tier="static_http",
            max_pages=3,
        ),
        "record_schema": RecordSchema(
            fields=[
                FieldDef(name="org", type="str", required=True),
                FieldDef(name="slug", type="str", required=True),
                FieldDef(name="title", type="str", required=True),
                FieldDef(name="url", type="url", required=True),
            ]
        ),
        "record_key": ["org", "slug"],
        "expectations": Expectations(min_records=1),
        "extractor": ExtractorCode(source=INITIAL_EXTRACTOR),
        "learnings": [
            Learning(id="l-1", note="Table layout uses .old-list", category="dom", active=True),
        ],
        "author": "explore",
        "summary": "Initial v1 extractor",
    }
    defaults.update(overrides)
    return SourceSpec(**defaults)


def test_patch_extractor_blocks_produces_immutable_next_version() -> None:
    # Verify C5 exception hierarchy and public exports.
    assert issubclass(PatchError, ModelCorrectableError)
    assert issubclass(PatchOperationError, PatchError)
    assert issubclass(PatchSyntaxError, PatchError)
    assert issubclass(PatchDryRunError, PatchError)

    expected_exports = {
        "PatchError",
        "PatchOperationError",
        "PatchSyntaxError",
        "PatchDryRunError",
        "SearchReplaceBlock",
        "ReplaceExtractorCodeOp",
        "PatchExtractorBlocksOp",
        "AddLearningOp",
        "RetireLearningOp",
        "PatchOperation",
        "SourceSpecPatch",
        "validate_extractor_ast",
        "apply_patch_operations",
    }
    assert expected_exports.issubset(set(sources_patch.__all__))
    _op_type_ref: object = PatchOperation
    assert _op_type_ref is not None

    spec_v1 = _sample_spec()
    v1_snapshot = spec_v1.model_dump_json()

    # Apply sequential search/replace blocks (block 2 depends on block 1, plus deletion with "")
    # alongside retire_learning and add_learning.
    patch = SourceSpecPatch(
        summary="Switch table selector to card grid and refresh DOM learnings",
        operations=[
            PatchExtractorBlocksOp(
                blocks=[
                    SearchReplaceBlock(
                        search='    selector = "table.old-list tr"\n',
                        replace='    selector = "article.card-item"\n    # marker\n',
                    ),
                    SearchReplaceBlock(
                        search="    # marker\n",
                        replace="",
                    ),
                ]
            ),
            RetireLearningOp(
                learning_id="l-1",
                reason="Site migrated from .old-list table to .card-item cards",
            ),
            AddLearningOp(
                id="l-2",
                note="Each announcement is rendered in article.card-item",
                category="dom",
            ),
        ],
    )

    # Discriminated union JSON round-trip preserves exact patch structure.
    reloaded_patch = SourceSpecPatch.model_validate_json(patch.model_dump_json())
    assert reloaded_patch == patch

    spec_v2 = apply_patch_operations(spec_v1, patch)

    assert spec_v2.version == 2
    assert spec_v2.author == "repair"
    assert spec_v2.summary == patch.summary
    assert isinstance(spec_v2.extractor, ExtractorCode)
    assert 'selector = "article.card-item"' in spec_v2.extractor.source
    assert "# marker" not in spec_v2.extractor.source
    assert "table.old-list" not in spec_v2.extractor.source
    assert len(spec_v2.learnings) == 2
    assert spec_v2.learnings[0].id == "l-1"
    assert spec_v2.learnings[0].active is False
    assert spec_v2.learnings[0].retired_reason == (
        "Site migrated from .old-list table to .card-item cards"
    )
    assert spec_v2.learnings[1] == Learning(
        id="l-2",
        note="Each announcement is rendered in article.card-item",
        category="dom",
        active=True,
    )

    # Original v1 must remain byte-for-byte unchanged, frozen models reject attr mutation,
    # and list container mutations on v2 must remain isolated from v1.
    assert spec_v1.model_dump_json() == v1_snapshot
    with pytest.raises(ValidationError):
        spec_v2.learnings[0].note = "mutated"  # type: ignore[misc]
    spec_v2.fetch_plan.seed_urls.append("https://example.org/mutated")
    spec_v2.record_key.append("title")
    spec_v2.learnings.append(Learning(id="l-mut", note="mutated list", category="dom"))
    assert spec_v1.model_dump_json() == v1_snapshot

    # ReplaceExtractorCodeOp with explicit author produces v2 cleanly.
    replace_patch = SourceSpecPatch(
        summary="Full rewrite for JSON XHR feed",
        operations=[
            ReplaceExtractorCodeOp(
                code="def extract(reader, log):\n    return [{'ok': True}]\n",
            )
        ],
    )
    spec_replaced = apply_patch_operations(spec_v1, replace_patch, author="manual")
    assert spec_replaced.version == 2
    assert spec_replaced.author == "manual"
    assert isinstance(spec_replaced.extractor, ExtractorCode)
    assert (
        spec_replaced.extractor.source == "def extract(reader, log):\n    return [{'ok': True}]\n"
    )
    assert spec_v1.model_dump_json() == v1_snapshot

    # Learnings-only patch (0 code-modifying ops) is allowed and increments version.
    learnings_only = SourceSpecPatch(
        summary="Record parsing quirk without changing extractor code",
        operations=[
            AddLearningOp(id="l-quirk", note="Dates use DD.MM.YYYY", category="parsing"),
        ],
    )
    spec_learned = apply_patch_operations(spec_v1, learnings_only, author="explore")
    assert spec_learned.version == 2
    assert spec_learned.author == "explore"
    assert spec_learned.extractor == spec_v1.extractor
    assert [item.id for item in spec_learned.learnings] == ["l-1", "l-quirk"]
    assert spec_v1.model_dump_json() == v1_snapshot


def test_patch_rejects_multiple_code_ops_and_identical_search_replace() -> None:
    # Identical search and replace is rejected.
    with pytest.raises(ValidationError, match="differ"):
        SearchReplaceBlock(search="selector = 'a'", replace="selector = 'a'")

    # Empty search is rejected.
    with pytest.raises(ValidationError):
        SearchReplaceBlock(search="", replace="non-empty")

    # Mixing replace_extractor_code and patch_extractor_blocks is rejected.
    with pytest.raises(ValidationError, match="at most one"):
        SourceSpecPatch(
            summary="Two conflicting code ops",
            operations=[
                ReplaceExtractorCodeOp(code="def extract(reader, log):\n    return []\n"),
                PatchExtractorBlocksOp(
                    blocks=[SearchReplaceBlock(search="return []", replace="return [1]")]
                ),
            ],
        )

    # Duplicate replace_extractor_code ops are rejected.
    with pytest.raises(ValidationError, match="at most one"):
        SourceSpecPatch(
            summary="Two full replacements",
            operations=[
                ReplaceExtractorCodeOp(code="def extract(reader, log):\n    return []\n"),
                ReplaceExtractorCodeOp(code="def extract(reader, log):\n    return [1]\n"),
            ],
        )

    # Duplicate patch_extractor_blocks ops are rejected.
    with pytest.raises(ValidationError, match="at most one"):
        SourceSpecPatch(
            summary="Two block patch ops",
            operations=[
                PatchExtractorBlocksOp(
                    blocks=[SearchReplaceBlock(search="a", replace="b")],
                ),
                PatchExtractorBlocksOp(
                    blocks=[SearchReplaceBlock(search="c", replace="d")],
                ),
            ],
        )

    # Empty operations / blocks, blank code, unknown discriminator, and extra fields are rejected.
    with pytest.raises(ValidationError):
        SourceSpecPatch(summary="No ops", operations=[])
    with pytest.raises(ValidationError):
        PatchExtractorBlocksOp(blocks=[])
    with pytest.raises(ValidationError):
        ReplaceExtractorCodeOp(code="   \n\t ")
    with pytest.raises(ValidationError):
        SourceSpecPatch.model_validate(
            {
                "summary": "Unknown op",
                "operations": [{"op": "unified_diff", "diff": "@@ -1 +1 @@"}],
            }
        )

    # ConfigDict(extra="forbid") on every patch model.
    with pytest.raises(ValidationError):
        SearchReplaceBlock.model_validate({"search": "a", "replace": "b", "extra": 1})
    with pytest.raises(ValidationError):
        ReplaceExtractorCodeOp.model_validate(
            {
                "op": "replace_extractor_code",
                "code": "def extract(reader, log): return []",
                "extra": 1,
            }
        )
    with pytest.raises(ValidationError):
        PatchExtractorBlocksOp.model_validate(
            {
                "op": "patch_extractor_blocks",
                "blocks": [{"search": "a", "replace": "b"}],
                "extra": 1,
            }
        )
    with pytest.raises(ValidationError):
        AddLearningOp.model_validate(
            {"op": "add_learning", "id": "l-x", "note": "note", "extra": 1}
        )
    with pytest.raises(ValidationError):
        RetireLearningOp.model_validate(
            {
                "op": "retire_learning",
                "learning_id": "l-1",
                "reason": "old",
                "extra": 1,
            }
        )
    with pytest.raises(ValidationError):
        SourceSpecPatch.model_validate(
            {
                "summary": "Extra field on patch",
                "operations": [{"op": "add_learning", "id": "l-2", "note": "note"}],
                "extra": 1,
            }
        )


def test_patch_raises_operation_error_on_missing_or_ambiguous_block_without_mutating_spec() -> None:
    ambiguous_code = """def extract(reader, log):
    tag = "item"
    other = "item"
    return [tag, other]
"""
    spec_v1 = _sample_spec(extractor=ExtractorCode(source=ambiguous_code))
    v1_snapshot = spec_v1.model_dump_json()

    # Missing block after add_learning and retire_learning must roll back completely.
    missing_patch = SourceSpecPatch(
        summary="Update nonexistent selector after mutating learnings",
        operations=[
            AddLearningOp(id="l-new", note="Should never leak into v1", category="dom"),
            RetireLearningOp(learning_id="l-1", reason="Should never leak into v1"),
            PatchExtractorBlocksOp(
                blocks=[
                    SearchReplaceBlock(
                        search="does_not_exist_anywhere",
                        replace="replacement",
                    )
                ]
            ),
        ],
    )
    with pytest.raises(PatchOperationError) as missing_exc:
        apply_patch_operations(spec_v1, missing_patch)
    assert isinstance(missing_exc.value, ModelCorrectableError)
    assert spec_v1.model_dump_json() == v1_snapshot
    assert len(spec_v1.learnings) == 1
    assert spec_v1.learnings[0].active is True

    # Ambiguous block (2 occurrences) after add_learning must also leave v1 untouched.
    ambiguous_patch = SourceSpecPatch(
        summary="Ambiguous search snippet",
        operations=[
            AddLearningOp(id="l-new-2", note="Must not persist", category="parsing"),
            PatchExtractorBlocksOp(
                blocks=[
                    SearchReplaceBlock(search='"item"', replace='"card"'),
                ]
            ),
        ],
    )
    with pytest.raises(PatchOperationError, match="2"):
        apply_patch_operations(spec_v1, ambiguous_patch)
    assert spec_v1.model_dump_json() == v1_snapshot

    # First block matches, second block fails -> v1 still untouched.
    second_block_fail = SourceSpecPatch(
        summary="Second block missing after first block succeeded",
        operations=[
            PatchExtractorBlocksOp(
                blocks=[
                    SearchReplaceBlock(search='tag = "item"', replace='tag = "card"'),
                    SearchReplaceBlock(search="missing_second_block", replace="x"),
                ]
            ),
        ],
    )
    with pytest.raises(PatchOperationError):
        apply_patch_operations(spec_v1, second_block_fail)
    assert spec_v1.model_dump_json() == v1_snapshot


def test_patch_raises_syntax_error_on_bad_python_or_missing_extract_entrypoint() -> None:
    # Valid top-level synchronous 2-arg extract forms return ast.Module (ADR-002 Amendment 1).
    for valid_code in (
        "def extract(reader, log):\n    return []\n",
        "def extract(r, l, /):\n    return []\n",
        "def extract(reader, /, log):\n    return []\n",
        "def extract(reader, log, *, debug=False):\n    return []\n",
    ):
        tree = validate_extractor_ast(valid_code)
        assert isinstance(tree, ast.Module)

    # Invalid syntax, NUL byte, missing extract, nested extract, async extract, 0/1/3-arg,
    # *args, required keyword-only args, **kwargs-only, and redefined-to-invalid extract
    # must all raise PatchSyntaxError.
    invalid_codes = [
        "def extract(reader, log:\n    return []\n",
        "def extract(reader, log):\x00\n    return []\n",
        "def parse(reader, log):\n    return []\n",
        "class Extractor:\n    def extract(self, reader, log):\n        return []\n",
        "def outer():\n    def extract(reader, log):\n        return []\n    return extract\n",
        "async def extract(reader, log):\n    return []\n",
        "def extract(bundle):\n    return []\n",
        "def extract():\n    return []\n",
        "def extract(a, b, c):\n    return []\n",
        "def extract(a, b, c=None):\n    return []\n",
        "def extract(*args):\n    return []\n",
        "def extract(reader, log, *args):\n    return []\n",
        "def extract(reader, log, *, req):\n    return []\n",
        "def extract(reader, log, *, opt=1, req):\n    return []\n",
        "def extract(*, reader, log):\n    return []\n",
        "def extract(**kwargs):\n    return []\n",
        "def extract(reader, log):\n    return []\n\ndef extract(bundle):\n    return []\n",
    ]
    for bad_code in invalid_codes:
        with pytest.raises(PatchSyntaxError) as exc_info:
            validate_extractor_ast(bad_code)
        assert isinstance(exc_info.value, ModelCorrectableError)

    # apply_patch_operations rejects syntax/entrypoint failures atomically (no leaked learnings).
    spec_v1 = _sample_spec()
    v1_snapshot = spec_v1.model_dump_json()

    syntax_patch = SourceSpecPatch(
        summary="Broken syntax after adding learning",
        operations=[
            AddLearningOp(id="l-syntax", note="Must not persist on AST error", category="dom"),
            PatchExtractorBlocksOp(
                blocks=[
                    SearchReplaceBlock(
                        search="def extract(reader, log):",
                        replace="def extract(reader, log:",
                    )
                ]
            ),
        ],
    )
    with pytest.raises(PatchSyntaxError):
        apply_patch_operations(spec_v1, syntax_patch)
    assert spec_v1.model_dump_json() == v1_snapshot

    async_patch = SourceSpecPatch(
        summary="Replace with async def extract",
        operations=[
            ReplaceExtractorCodeOp(code="async def extract(reader, log):\n    return []\n"),
        ],
    )
    with pytest.raises(PatchSyntaxError):
        apply_patch_operations(spec_v1, async_patch)
    assert spec_v1.model_dump_json() == v1_snapshot

    kwonly_patch = SourceSpecPatch(
        summary="Replace with required keyword-only extract",
        operations=[
            ReplaceExtractorCodeOp(code="def extract(reader, log, *, req):\n    return []\n"),
        ],
    )
    with pytest.raises(PatchSyntaxError):
        apply_patch_operations(spec_v1, kwonly_patch)
    assert spec_v1.model_dump_json() == v1_snapshot


def test_patch_enforces_active_learning_cap_and_unknown_retire_rejection() -> None:
    active_20 = [
        Learning(id=f"l-{i}", note=f"Active note {i}", category="dom", active=True)
        for i in range(20)
    ]
    retired_existing = Learning(
        id="l-retired",
        note="Historical note",
        category="quirk",
        active=False,
        retired_reason="No longer applies",
    )
    spec_full = _sample_spec(learnings=[*active_20, retired_existing])
    full_snapshot = spec_full.model_dump_json()

    # Adding a 21st active learning without retiring one raises PatchOperationError atomically.
    overflow_patch = SourceSpecPatch(
        summary="Overflow active learning cap",
        operations=[
            AddLearningOp(id="l-20", note="21st active learning", category="parsing"),
        ],
    )
    with pytest.raises(PatchOperationError, match="20"):
        apply_patch_operations(spec_full, overflow_patch)
    assert spec_full.model_dump_json() == full_snapshot

    # Retiring 1 active learning and adding 1 new learning in the same patch succeeds (20 active).
    retire_then_add = SourceSpecPatch(
        summary="Swap one active learning out for a fresh one",
        operations=[
            RetireLearningOp(learning_id="l-0", reason="Superseded by new DOM note"),
            AddLearningOp(id="l-20", note="Fresh active learning", category="dom"),
        ],
    )
    swapped_v2 = apply_patch_operations(spec_full, retire_then_add)
    assert sum(1 for item in swapped_v2.learnings if item.active) == 20
    assert len(swapped_v2.learnings) == 22
    assert swapped_v2.learnings[0].active is False
    assert swapped_v2.learnings[-1].id == "l-20"
    assert spec_full.model_dump_json() == full_snapshot

    # Adding 1 and retiring 1 in reverse order also succeeds when final active count <= 20.
    add_then_retire = SourceSpecPatch(
        summary="Add then retire in one atomic patch",
        operations=[
            AddLearningOp(id="l-20", note="Fresh active learning", category="dom"),
            RetireLearningOp(learning_id="l-1", reason="Superseded"),
        ],
    )
    swapped_rev = apply_patch_operations(spec_full, add_then_retire)
    assert sum(1 for item in swapped_rev.learnings if item.active) == 20
    assert spec_full.model_dump_json() == full_snapshot

    # Retiring 1 but adding 2 still overflows (> 20) and fails atomically.
    retire_one_add_two = SourceSpecPatch(
        summary="Net +1 over 20 active cap",
        operations=[
            RetireLearningOp(learning_id="l-0", reason="Old"),
            AddLearningOp(id="l-20", note="New 1", category="dom"),
            AddLearningOp(id="l-21", note="New 2", category="dom"),
        ],
    )
    with pytest.raises(PatchOperationError, match="20"):
        apply_patch_operations(spec_full, retire_one_add_two)
    assert spec_full.model_dump_json() == full_snapshot

    # Duplicate learning IDs (matching active, retired, or another add in same patch) are rejected.
    for dup_ops in (
        [AddLearningOp(id="l-0", note="Collides with active", category="dom")],
        [AddLearningOp(id="l-retired", note="Collides with retired", category="dom")],
        [
            RetireLearningOp(learning_id="l-0", reason="Free slot"),
            AddLearningOp(id="l-new", note="First", category="dom"),
            AddLearningOp(id="l-new", note="Duplicate within same patch", category="dom"),
        ],
    ):
        dup_patch = SourceSpecPatch(summary="Duplicate learning ID", operations=dup_ops)
        with pytest.raises(PatchOperationError, match="already exists"):
            apply_patch_operations(spec_full, dup_patch)
        assert spec_full.model_dump_json() == full_snapshot

    # Unknown retire_learning.learning_id is rejected atomically (even after a valid code op).
    unknown_retire = SourceSpecPatch(
        summary="Retire unknown learning",
        operations=[
            ReplaceExtractorCodeOp(code="def extract(reader, log):\n    return []\n"),
            RetireLearningOp(learning_id="l-does-not-exist", reason="Invalid reference"),
        ],
    )
    with pytest.raises(PatchOperationError, match="l-does-not-exist"):
        apply_patch_operations(spec_full, unknown_retire)
    assert spec_full.model_dump_json() == full_snapshot

    # Retiring an already-retired learning is rejected atomically.
    already_retired = SourceSpecPatch(
        summary="Retire already-retired learning",
        operations=[
            RetireLearningOp(learning_id="l-retired", reason="Double retire"),
        ],
    )
    with pytest.raises(PatchOperationError, match="already retired"):
        apply_patch_operations(spec_full, already_retired)
    assert spec_full.model_dump_json() == full_snapshot

    # Field bounds and blank guards on AddLearningOp and RetireLearningOp.
    assert len(AddLearningOp(id="ok", note="a" * 400).note) == 400
    assert len(RetireLearningOp(learning_id="ok", reason="r" * 300).reason) == 300
    with pytest.raises(ValidationError):
        AddLearningOp(id="ok", note="a" * 401)
    with pytest.raises(ValidationError):
        RetireLearningOp(learning_id="ok", reason="r" * 301)
    with pytest.raises(ValidationError):
        AddLearningOp(id="   ", note="Valid note")
    with pytest.raises(ValidationError):
        AddLearningOp(id="ok", note="   ")
    with pytest.raises(ValidationError):
        RetireLearningOp(learning_id="   ", reason="Valid reason")
    with pytest.raises(ValidationError):
        RetireLearningOp(learning_id="ok", reason="   ")


def test_source_spec_patch_allows_500_char_summary_and_rejects_501() -> None:
    spec_v1 = _sample_spec()

    summary_500 = "s" * 500
    patch_500 = SourceSpecPatch(
        summary=summary_500,
        operations=[AddLearningOp(id="l-500", note="Boundary summary test", category="fetch")],
    )
    assert len(patch_500.summary) == 500

    spec_v2 = apply_patch_operations(spec_v1, patch_500)
    assert spec_v2.summary == summary_500
    assert len(spec_v2.summary) == 500

    with pytest.raises(ValidationError):
        SourceSpecPatch(
            summary="s" * 501,
            operations=[AddLearningOp(id="l-501", note="Too long summary", category="fetch")],
        )

    with pytest.raises(ValidationError):
        SourceSpecPatch(
            summary="",
            operations=[AddLearningOp(id="l-empty", note="Empty summary", category="fetch")],
        )

    with pytest.raises(ValidationError):
        SourceSpecPatch(
            summary="   \n\t ",
            operations=[AddLearningOp(id="l-blank", note="Blank summary", category="fetch")],
        )


def test_patch_module_forbids_host_exec_eval_compile() -> None:
    """Pin ADR-002 R6: patch.py must never call exec, eval, or compile on the host."""
    assert sources_patch.__file__ is not None
    source_text = Path(sources_patch.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source_text)

    forbidden = {"exec", "eval", "compile"}
    found_refs: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in forbidden:
            found_refs.append(node.id)
        elif isinstance(node, ast.Attribute) and node.attr in forbidden:
            found_refs.append(node.attr)

    assert found_refs == [], f"Forbidden host execution symbols found in patch.py: {found_refs}"


def test_validate_extractor_ast_caps_code_length_and_catches_recursion_and_memory_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MINOR (6): extractor_code length cap and RecursionError/MemoryError -> PatchSyntaxError."""
    assert MAX_EXTRACTOR_CODE_CHARS == 100_000
    assert "MAX_EXTRACTOR_CODE_CHARS" in sources_patch.__all__

    header = "def extract(reader, log):\n    return []\n#"
    exact_limit_code = header + ("x" * (MAX_EXTRACTOR_CODE_CHARS - len(header)))
    assert len(exact_limit_code) == MAX_EXTRACTOR_CODE_CHARS
    assert isinstance(validate_extractor_ast(exact_limit_code), ast.Module)

    oversized_code = exact_limit_code + "x"
    assert len(oversized_code) == MAX_EXTRACTOR_CODE_CHARS + 1
    with pytest.raises(PatchSyntaxError, match="100000|100_000|length|maximum"):
        validate_extractor_ast(oversized_code)

    spec_v1 = _sample_spec()
    v1_snapshot = spec_v1.model_dump_json()
    oversized_patch = SourceSpecPatch(
        summary="Oversized extractor payload",
        operations=[ReplaceExtractorCodeOp(code=oversized_code)],
    )
    with pytest.raises(PatchSyntaxError):
        apply_patch_operations(spec_v1, oversized_patch)
    assert spec_v1.model_dump_json() == v1_snapshot

    for parse_exc in (
        RecursionError("maximum recursion depth exceeded during ast.parse"),
        MemoryError("out of memory while parsing AST"),
    ):

        def _raise_parse_error(
            *_args: Any,
            _exc: BaseException = parse_exc,
            **_kwargs: Any,
        ) -> ast.Module:
            raise _exc

        monkeypatch.setattr(ast, "parse", _raise_parse_error)
        with pytest.raises(PatchSyntaxError) as exc_info:
            validate_extractor_ast("def extract(reader, log):\n    return []\n")
        assert isinstance(exc_info.value, ModelCorrectableError)


def test_apply_patch_rejects_code_ops_on_builtin_source_spec() -> None:
    builtin_ref = BuiltinExtractorRef(builtin_id="fixture_announcements_v1")
    spec_v1 = _sample_spec(extractor=builtin_ref)
    v1_snapshot = spec_v1.model_dump_json()

    # ReplaceExtractorCodeOp against BuiltinExtractorRef raises PatchOperationError atomically.
    replace_patch = SourceSpecPatch(
        summary="Attempt to replace builtin extractor with raw code",
        operations=[
            AddLearningOp(id="l-temp", note="Must not persist on error", category="dom"),
            ReplaceExtractorCodeOp(code="def extract(reader, log):\n    return []\n"),
        ],
    )
    with pytest.raises(PatchOperationError, match="builtin|BuiltinExtractorRef") as replace_exc:
        apply_patch_operations(spec_v1, replace_patch)
    assert isinstance(replace_exc.value, PatchError)
    assert isinstance(replace_exc.value, ModelCorrectableError)
    assert spec_v1.model_dump_json() == v1_snapshot

    # PatchExtractorBlocksOp against BuiltinExtractorRef raises PatchOperationError atomically.
    blocks_patch = SourceSpecPatch(
        summary="Attempt block edit on builtin extractor",
        operations=[
            PatchExtractorBlocksOp(
                blocks=[SearchReplaceBlock(search="old", replace="new")],
            ),
        ],
    )
    with pytest.raises(PatchOperationError, match="builtin|BuiltinExtractorRef"):
        apply_patch_operations(spec_v1, blocks_patch)
    assert spec_v1.model_dump_json() == v1_snapshot

    # AddLearningOp and RetireLearningOp succeed and preserve BuiltinExtractorRef.
    learning_patch = SourceSpecPatch(
        summary="Retire old DOM note and record new note on builtin spec",
        operations=[
            RetireLearningOp(learning_id="l-1", reason="Fixture updated to card grid"),
            AddLearningOp(
                id="l-2",
                note="Fixture uses section#announcements-list",
                category="dom",
            ),
        ],
    )
    spec_v2 = apply_patch_operations(spec_v1, learning_patch, author="manual")
    assert spec_v2.version == 2
    assert spec_v2.author == "manual"
    assert spec_v2.summary == learning_patch.summary
    assert spec_v2.extractor == builtin_ref
    assert isinstance(spec_v2.extractor, BuiltinExtractorRef)
    assert spec_v2.learnings[0].active is False
    assert spec_v2.learnings[0].retired_reason == "Fixture updated to card grid"
    assert spec_v2.learnings[1].id == "l-2"
    assert spec_v2.learnings[1].active is True
    assert spec_v1.model_dump_json() == v1_snapshot
