"""Folded-AST substring literal-memorization gate for candidate extractors (C10, n5)."""

from __future__ import annotations

import ast
import math
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from faren.errors import ModelCorrectableError
from faren.sources.patch import PatchSyntaxError

DEFAULT_MIN_VALUE_CHARS: int = 8
DEFAULT_MAX_MEMORIZED_RATIO: float = 0.20
DEFAULT_SMALL_SET_MIN_COUNT: int = 5
DEFAULT_SMALL_SET_REJECT_MATCHES: int = 2
MAX_FOLDED_LITERAL_CHARS: int = 500_000


def _require_int_at_least(value: Any, minimum: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{field_name} must be an integer >= {minimum}, got {value!r}")
    return value


def _require_ratio(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite float in [0.0, 1.0], got {value!r}")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0 or numeric > 1.0:
        raise ValueError(f"{field_name} must be a finite float in [0.0, 1.0], got {value!r}")
    return numeric


def _normalize_text(text: str) -> str:
    """Normalize text with NFC + trim + whitespace collapse + lowercase."""
    return " ".join(unicodedata.normalize("NFC", text).strip().split()).lower()


def _decode_bytes_safe(raw: bytes, encoding: str = "utf-8") -> str:
    try:
        return raw.decode(encoding, errors="replace")
    except (LookupError, ValueError):
        return raw.decode("utf-8", errors="replace")


@dataclass(frozen=True, slots=True)
class MemorizationReport:
    """Outcome summary produced by ``check_literal_memorization``."""

    distinct_non_trivial_values: int
    memorized_values: tuple[str, ...]
    memorized_ratio: float
    rejected: bool


class LiteralMemorizationError(ModelCorrectableError):
    """Raised when candidate extractor source hardcodes/memorizes extracted record values."""

    def __init__(self, message: str, *, report: MemorizationReport) -> None:
        self.report: MemorizationReport = report
        super().__init__(message)


def _bounded_str_join(sep: str, parts: Sequence[str], max_chars: int) -> str:
    chunks: list[str] = []
    cur = 0
    for idx, piece in enumerate(parts):
        if idx > 0 and sep:
            take_sep = sep[: max_chars - cur]
            chunks.append(take_sep)
            cur += len(take_sep)
            if cur >= max_chars:
                break
        take_piece = piece[: max_chars - cur]
        chunks.append(take_piece)
        cur += len(take_piece)
        if cur >= max_chars:
            break
    return "".join(chunks)


def _bounded_bytes_join(sep: bytes, parts: Sequence[bytes], max_chars: int) -> bytes:
    chunks: list[bytes] = []
    cur = 0
    for idx, piece in enumerate(parts):
        if idx > 0 and sep:
            take_sep = sep[: max_chars - cur]
            chunks.append(take_sep)
            cur += len(take_sep)
            if cur >= max_chars:
                break
        take_piece = piece[: max_chars - cur]
        chunks.append(take_piece)
        cur += len(take_piece)
        if cur >= max_chars:
            break
    return b"".join(chunks)


def _flush_fstring_run(
    run_parts: list[str],
    run_child_ids: list[int],
    flushed_runs: list[str],
    absorbed: set[int],
    max_literal_chars: int,
) -> None:
    if not run_parts:
        return
    total_len = sum(len(part) for part in run_parts)
    if total_len <= max_literal_chars:
        flushed_runs.append("".join(run_parts))
        absorbed.update(run_child_ids)
    else:
        flushed_runs.append(_bounded_str_join("", run_parts, max_literal_chars))
    run_parts.clear()
    run_child_ids.clear()


def _collect_folded_literals(
    tree: ast.AST,
    *,
    max_literal_chars: int = MAX_FOLDED_LITERAL_CHARS,
) -> list[str]:
    """Iteratively fold string/bytes constants, ``+`` chains, f-strings, and constant ``join``s."""
    folded: dict[int, str | bytes] = {}
    absorbed: set[int] = set()
    extra_literals: list[str] = []

    stack: list[tuple[ast.AST, bool]] = [(tree, False)]
    while stack:
        node, visited = stack.pop()
        if not visited:
            stack.append((node, True))
            children = list(ast.iter_child_nodes(node))
            for child in reversed(children):
                stack.append((child, False))
            continue

        node_id = id(node)

        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                folded[node_id] = node.value[:max_literal_chars]
            elif isinstance(node.value, bytes):
                folded[node_id] = node.value[:max_literal_chars]
            continue

        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left_id = id(node.left)
            right_id = id(node.right)
            left_val = folded.get(left_id)
            right_val = folded.get(right_id)
            if isinstance(left_val, str) and isinstance(right_val, str):
                if len(left_val) + len(right_val) <= max_literal_chars:
                    folded[node_id] = left_val + right_val
                    absorbed.add(left_id)
                    absorbed.add(right_id)
                elif len(left_val) >= max_literal_chars:
                    folded[node_id] = left_val
                else:
                    folded[node_id] = left_val + right_val[: max_literal_chars - len(left_val)]
            elif isinstance(left_val, bytes) and isinstance(right_val, bytes):
                if len(left_val) + len(right_val) <= max_literal_chars:
                    folded[node_id] = left_val + right_val
                    absorbed.add(left_id)
                    absorbed.add(right_id)
                elif len(left_val) >= max_literal_chars:
                    folded[node_id] = left_val
                else:
                    folded[node_id] = left_val + right_val[: max_literal_chars - len(left_val)]
            continue

        if isinstance(node, ast.JoinedStr):
            run_parts: list[str] = []
            run_child_ids: list[int] = []
            flushed_runs: list[str] = []
            all_constant = True

            for item in node.values:
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    run_parts.append(item.value[:max_literal_chars])
                    run_child_ids.append(id(item))
                elif (
                    isinstance(item, ast.FormattedValue)
                    and (
                        item.format_spec is None
                        or (
                            isinstance(item.format_spec, ast.JoinedStr)
                            and not item.format_spec.values
                        )
                    )
                    and item.conversion in (-1, ord("s"))
                ):
                    inner_id = id(item.value)
                    inner_val = folded.get(inner_id)
                    if isinstance(inner_val, str):
                        run_parts.append(inner_val)
                        run_child_ids.append(inner_id)
                    else:
                        all_constant = False
                        _flush_fstring_run(
                            run_parts, run_child_ids, flushed_runs, absorbed, max_literal_chars
                        )
                else:
                    all_constant = False
                    _flush_fstring_run(
                        run_parts, run_child_ids, flushed_runs, absorbed, max_literal_chars
                    )

            _flush_fstring_run(run_parts, run_child_ids, flushed_runs, absorbed, max_literal_chars)
            if all_constant:
                folded[node_id] = flushed_runs[0] if flushed_runs else ""
            else:
                extra_literals.extend(flushed_runs)
            continue

        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            recv_id = id(node.func.value)
            recv_val = folded.get(recv_id)

            if (
                attr == "join"
                and len(node.args) == 1
                and not node.keywords
                and isinstance(node.args[0], (ast.List, ast.Tuple))
            ):
                elts = node.args[0].elts
                if isinstance(recv_val, str):
                    str_parts: list[str] = []
                    elt_ids: list[int] = []
                    all_folded = True
                    for elt in elts:
                        elt_val = folded.get(id(elt))
                        if isinstance(elt_val, str):
                            str_parts.append(elt_val)
                            elt_ids.append(id(elt))
                        else:
                            all_folded = False
                            break
                    if all_folded:
                        if not str_parts:
                            folded[node_id] = ""
                            absorbed.add(recv_id)
                        else:
                            est_len = sum(len(p) for p in str_parts) + len(recv_val) * (
                                len(str_parts) - 1
                            )
                            if est_len <= max_literal_chars:
                                folded[node_id] = recv_val.join(str_parts)
                                absorbed.add(recv_id)
                                absorbed.update(elt_ids)
                            else:
                                folded[node_id] = _bounded_str_join(
                                    recv_val, str_parts, max_literal_chars
                                )
                elif isinstance(recv_val, bytes):
                    bytes_parts: list[bytes] = []
                    elt_ids = []
                    all_folded = True
                    for elt in elts:
                        elt_val = folded.get(id(elt))
                        if isinstance(elt_val, bytes):
                            bytes_parts.append(elt_val)
                            elt_ids.append(id(elt))
                        else:
                            all_folded = False
                            break
                    if all_folded:
                        if not bytes_parts:
                            folded[node_id] = b""
                            absorbed.add(recv_id)
                        else:
                            est_len = sum(len(p) for p in bytes_parts) + len(recv_val) * (
                                len(bytes_parts) - 1
                            )
                            if est_len <= max_literal_chars:
                                folded[node_id] = recv_val.join(bytes_parts)
                                absorbed.add(recv_id)
                                absorbed.update(elt_ids)
                            else:
                                folded[node_id] = _bounded_bytes_join(
                                    recv_val, bytes_parts, max_literal_chars
                                )
            elif (
                attr == "decode"
                and isinstance(recv_val, bytes)
                and not node.keywords
                and len(node.args) <= 1
            ):
                encoding = "utf-8"
                can_fold_decode = True
                if len(node.args) == 1:
                    arg_val = folded.get(id(node.args[0]))
                    if isinstance(arg_val, str):
                        encoding = arg_val
                    else:
                        can_fold_decode = False
                if can_fold_decode:
                    decoded = _decode_bytes_safe(recv_val, encoding)
                    folded[node_id] = decoded[:max_literal_chars]
                    absorbed.add(recv_id)

    literals: list[str] = []
    for nid, val in folded.items():
        if nid in absorbed:
            continue
        if isinstance(val, bytes):
            literals.append(_decode_bytes_safe(val))
        else:
            literals.append(val)
    literals.extend(extra_literals)
    return literals


def check_literal_memorization(
    code: str,
    validated_records: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    min_value_chars: int = DEFAULT_MIN_VALUE_CHARS,
    max_memorized_ratio: float = DEFAULT_MAX_MEMORIZED_RATIO,
    small_set_min_count: int = DEFAULT_SMALL_SET_MIN_COUNT,
    small_set_reject_matches: int = DEFAULT_SMALL_SET_REJECT_MATCHES,
    max_literal_chars: int = MAX_FOLDED_LITERAL_CHARS,
) -> MemorizationReport:
    """Reject extractor code whose folded AST literals contain memorized record values (C10, n5)."""
    min_chars = _require_int_at_least(min_value_chars, 1, "min_value_chars")
    ratio_limit = _require_ratio(max_memorized_ratio, "max_memorized_ratio")
    small_min = _require_int_at_least(small_set_min_count, 1, "small_set_min_count")
    small_reject = _require_int_at_least(small_set_reject_matches, 1, "small_set_reject_matches")
    literal_cap = _require_int_at_least(max_literal_chars, 1, "max_literal_chars")

    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise PatchSyntaxError(f"Extractor source could not be parsed: {exc}") from exc

    distinct_values: set[str] = set()
    for _canonical_key, record_data in validated_records:
        for value in record_data.values():
            if not isinstance(value, str):
                continue
            normalized = _normalize_text(value)
            if len(normalized) >= min_chars:
                distinct_values.add(normalized)

    distinct_count = len(distinct_values)
    if distinct_count == 0:
        return MemorizationReport(
            distinct_non_trivial_values=0,
            memorized_values=(),
            memorized_ratio=0.0,
            rejected=False,
        )

    raw_literals = _collect_folded_literals(tree, max_literal_chars=literal_cap)
    normalized_literals = tuple(
        {norm for lit in raw_literals if len(norm := _normalize_text(lit)) >= min_chars}
    )

    memorized = tuple(
        sorted(val for val in distinct_values if any(val in lit for lit in normalized_literals))
    )
    memorized_count = len(memorized)
    memorized_ratio = memorized_count / distinct_count

    if distinct_count >= small_min:
        rejected = memorized_ratio > ratio_limit
    else:
        rejected = memorized_count >= small_reject

    report = MemorizationReport(
        distinct_non_trivial_values=distinct_count,
        memorized_values=memorized,
        memorized_ratio=memorized_ratio,
        rejected=rejected,
    )
    if rejected:
        raise LiteralMemorizationError(
            f"Hardcoded/memorized record values detected in extractor source "
            f"({memorized_count}/{distinct_count} distinct non-trivial values, "
            f"ratio={memorized_ratio:.2f}). Parse values dynamically from the snapshot "
            "instead of embedding them as literals.",
            report=report,
        )
    return report


__all__ = [
    "DEFAULT_MAX_MEMORIZED_RATIO",
    "DEFAULT_MIN_VALUE_CHARS",
    "DEFAULT_SMALL_SET_MIN_COUNT",
    "DEFAULT_SMALL_SET_REJECT_MATCHES",
    "MAX_FOLDED_LITERAL_CHARS",
    "LiteralMemorizationError",
    "MemorizationReport",
    "check_literal_memorization",
]
