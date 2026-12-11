"""Folded-AST substring literal-memorization gate for candidate extractors (C10, n5).

The folder statically evaluates string/bytes constants, ``+`` chains, f-strings, constant
``join``/``decode`` calls, and simple reversed slices (``expr[::-1]``, W3). Dynamic runtime
transforms (``join`` over computed values, ``chr`` arithmetic, ``base64``, ...) are out of scope
here: probation's second distinct-snapshot verification remains the primary defense (m9).
"""

from __future__ import annotations

import ast
import math
import unicodedata
from collections import deque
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


def _decode_bytes_safe(
    raw: bytes,
    encoding: str = "utf-8",
    errors: str = "replace",
) -> str:
    try:
        return raw.decode(encoding, errors=errors)
    except (LookupError, UnicodeError, ValueError):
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


@dataclass(slots=True)
class _FoldedStr:
    """Lazy rope-like accumulator for ``str`` literals avoiding O(N^2) concatenation."""

    parts: deque[str]
    total_len: int

    def materialize(self) -> str:
        if not self.parts:
            return ""
        if len(self.parts) == 1:
            return self.parts[0]
        joined = "".join(self.parts)
        self.parts = deque((joined,))
        return joined


@dataclass(slots=True)
class _FoldedBytes:
    """Lazy rope-like accumulator for ``bytes`` literals avoiding O(N^2) concatenation."""

    parts: deque[bytes]
    total_len: int

    def materialize(self) -> bytes:
        if not self.parts:
            return b""
        if len(self.parts) == 1:
            return self.parts[0]
        joined = b"".join(self.parts)
        self.parts = deque((joined,))
        return joined


_FoldedValue = _FoldedStr | _FoldedBytes


def _merge_str_deques(left: _FoldedStr, right: _FoldedStr) -> _FoldedStr:
    if len(left.parts) >= len(right.parts):
        left.parts.extend(right.parts)
        return _FoldedStr(left.parts, left.total_len + right.total_len)
    right.parts.extendleft(reversed(left.parts))
    return _FoldedStr(right.parts, left.total_len + right.total_len)


def _merge_bytes_deques(left: _FoldedBytes, right: _FoldedBytes) -> _FoldedBytes:
    if len(left.parts) >= len(right.parts):
        left.parts.extend(right.parts)
        return _FoldedBytes(left.parts, left.total_len + right.total_len)
    right.parts.extendleft(reversed(left.parts))
    return _FoldedBytes(right.parts, left.total_len + right.total_len)


def _append_str_prefix(target: _FoldedStr, source: _FoldedStr, remaining: int) -> _FoldedStr:
    if remaining <= 0:
        return target
    taken = 0
    for piece in source.parts:
        if taken >= remaining:
            break
        need = remaining - taken
        if len(piece) <= need:
            target.parts.append(piece)
            taken += len(piece)
        else:
            target.parts.append(piece[:need])
            taken += need
            break
    target.total_len += taken
    return target


def _append_bytes_prefix(
    target: _FoldedBytes,
    source: _FoldedBytes,
    remaining: int,
) -> _FoldedBytes:
    if remaining <= 0:
        return target
    taken = 0
    for piece in source.parts:
        if taken >= remaining:
            break
        need = remaining - taken
        if len(piece) <= need:
            target.parts.append(piece)
            taken += len(piece)
        else:
            target.parts.append(piece[:need])
            taken += need
            break
    target.total_len += taken
    return target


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
    folded: dict[int, _FoldedValue],
    max_literal_chars: int,
) -> None:
    if not run_parts:
        return
    total_len = sum(len(part) for part in run_parts)
    if total_len <= max_literal_chars:
        flushed_runs.append("".join(run_parts))
        for cid in run_child_ids:
            folded.pop(cid, None)
    else:
        flushed_runs.append(_bounded_str_join("", run_parts, max_literal_chars))
    run_parts.clear()
    run_child_ids.clear()


def _is_reverse_slice(node: ast.Subscript) -> bool:
    """Return True iff ``node`` is ``expr[::-1]`` (no lower/upper bound, literal step ``-1``)."""
    slc = node.slice
    if not isinstance(slc, ast.Slice) or slc.lower is not None or slc.upper is not None:
        return False
    step = slc.step
    if isinstance(step, ast.Constant):
        return type(step.value) is int and step.value == -1
    return (
        isinstance(step, ast.UnaryOp)
        and isinstance(step.op, ast.USub)
        and isinstance(step.operand, ast.Constant)
        and type(step.operand.value) is int
        and step.operand.value == 1
    )


def _parse_decode_call_args(
    node: ast.Call,
    folded: dict[int, _FoldedValue],
) -> tuple[str, str] | None:
    """Resolve constant ``encoding`` and ``errors`` args for ``bytes.decode(...)``."""
    if len(node.args) > 2 or len(node.args) + len(node.keywords) > 2:
        return None

    encoding_expr: ast.expr | None = node.args[0] if len(node.args) >= 1 else None
    errors_expr: ast.expr | None = node.args[1] if len(node.args) >= 2 else None

    for kw in node.keywords:
        if kw.arg == "encoding":
            if encoding_expr is not None:
                return None
            encoding_expr = kw.value
        elif kw.arg == "errors":
            if errors_expr is not None:
                return None
            errors_expr = kw.value
        else:
            return None

    encoding = "utf-8"
    if encoding_expr is not None:
        enc_val = folded.get(id(encoding_expr))
        if not isinstance(enc_val, _FoldedStr):
            return None
        encoding = enc_val.materialize()

    errors = "replace"
    if errors_expr is not None:
        err_val = folded.get(id(errors_expr))
        if not isinstance(err_val, _FoldedStr):
            return None
        errors = err_val.materialize()

    return encoding, errors


def _collect_folded_literals(
    tree: ast.AST,
    *,
    max_literal_chars: int = MAX_FOLDED_LITERAL_CHARS,
) -> list[str]:
    """Iteratively fold string/bytes constants, ``+`` chains, f-strings, ``join``s, ``[::-1]``."""
    folded: dict[int, _FoldedValue] = {}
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
                piece = node.value[:max_literal_chars]
                folded[node_id] = _FoldedStr(deque((piece,)), len(piece))
            elif isinstance(node.value, bytes):
                bpiece = node.value[:max_literal_chars]
                folded[node_id] = _FoldedBytes(deque((bpiece,)), len(bpiece))
            continue

        if isinstance(node, ast.Subscript) and _is_reverse_slice(node):
            sub_id = id(node.value)
            sub_val = folded.get(sub_id)
            if isinstance(sub_val, _FoldedStr):
                folded.pop(sub_id, None)
                reversed_str = sub_val.materialize()[::-1]
                folded[node_id] = _FoldedStr(deque((reversed_str,)), len(reversed_str))
            elif isinstance(sub_val, _FoldedBytes):
                folded.pop(sub_id, None)
                reversed_bytes = sub_val.materialize()[::-1]
                folded[node_id] = _FoldedBytes(deque((reversed_bytes,)), len(reversed_bytes))
            continue

        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left_id = id(node.left)
            right_id = id(node.right)
            left_val = folded.get(left_id)
            right_val = folded.get(right_id)
            if isinstance(left_val, _FoldedStr) and isinstance(right_val, _FoldedStr):
                folded.pop(left_id, None)
                if left_val.total_len + right_val.total_len <= max_literal_chars:
                    folded.pop(right_id, None)
                    folded[node_id] = _merge_str_deques(left_val, right_val)
                else:
                    # Keep right_id in folded so tail content past max_literal_chars stays visible.
                    folded[node_id] = _append_str_prefix(
                        left_val, right_val, max_literal_chars - left_val.total_len
                    )
            elif isinstance(left_val, _FoldedBytes) and isinstance(right_val, _FoldedBytes):
                folded.pop(left_id, None)
                if left_val.total_len + right_val.total_len <= max_literal_chars:
                    folded.pop(right_id, None)
                    folded[node_id] = _merge_bytes_deques(left_val, right_val)
                else:
                    folded[node_id] = _append_bytes_prefix(
                        left_val, right_val, max_literal_chars - left_val.total_len
                    )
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
                    if isinstance(inner_val, _FoldedStr):
                        run_parts.append(inner_val.materialize())
                        run_child_ids.append(inner_id)
                    else:
                        all_constant = False
                        _flush_fstring_run(
                            run_parts, run_child_ids, flushed_runs, folded, max_literal_chars
                        )
                else:
                    all_constant = False
                    _flush_fstring_run(
                        run_parts, run_child_ids, flushed_runs, folded, max_literal_chars
                    )

            _flush_fstring_run(run_parts, run_child_ids, flushed_runs, folded, max_literal_chars)
            if all_constant:
                combined_fstr = flushed_runs[0] if flushed_runs else ""
                folded[node_id] = _FoldedStr(deque((combined_fstr,)), len(combined_fstr))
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
                if isinstance(recv_val, _FoldedStr):
                    str_parts: list[str] = []
                    elt_ids: list[int] = []
                    all_folded = True
                    for elt in elts:
                        elt_val = folded.get(id(elt))
                        if isinstance(elt_val, _FoldedStr):
                            str_parts.append(elt_val.materialize())
                            elt_ids.append(id(elt))
                        else:
                            all_folded = False
                            break
                    if all_folded:
                        sep_str = recv_val.materialize()
                        if not str_parts:
                            folded.pop(recv_id, None)
                            folded[node_id] = _FoldedStr(deque(("",)), 0)
                        else:
                            est_len = sum(len(p) for p in str_parts) + len(sep_str) * (
                                len(str_parts) - 1
                            )
                            if est_len <= max_literal_chars:
                                joined_str = sep_str.join(str_parts)
                                folded.pop(recv_id, None)
                                for eid in elt_ids:
                                    folded.pop(eid, None)
                                folded[node_id] = _FoldedStr(deque((joined_str,)), len(joined_str))
                            else:
                                bounded_str = _bounded_str_join(
                                    sep_str, str_parts, max_literal_chars
                                )
                                folded[node_id] = _FoldedStr(
                                    deque((bounded_str,)), len(bounded_str)
                                )
                elif isinstance(recv_val, _FoldedBytes):
                    bytes_parts: list[bytes] = []
                    elt_ids = []
                    all_folded = True
                    for elt in elts:
                        elt_val = folded.get(id(elt))
                        if isinstance(elt_val, _FoldedBytes):
                            bytes_parts.append(elt_val.materialize())
                            elt_ids.append(id(elt))
                        else:
                            all_folded = False
                            break
                    if all_folded:
                        sep_bytes = recv_val.materialize()
                        if not bytes_parts:
                            folded.pop(recv_id, None)
                            folded[node_id] = _FoldedBytes(deque((b"",)), 0)
                        else:
                            est_len = sum(len(p) for p in bytes_parts) + len(sep_bytes) * (
                                len(bytes_parts) - 1
                            )
                            if est_len <= max_literal_chars:
                                joined_bytes = sep_bytes.join(bytes_parts)
                                folded.pop(recv_id, None)
                                for eid in elt_ids:
                                    folded.pop(eid, None)
                                folded[node_id] = _FoldedBytes(
                                    deque((joined_bytes,)), len(joined_bytes)
                                )
                            else:
                                bounded_bytes = _bounded_bytes_join(
                                    sep_bytes, bytes_parts, max_literal_chars
                                )
                                folded[node_id] = _FoldedBytes(
                                    deque((bounded_bytes,)), len(bounded_bytes)
                                )
            elif attr == "decode" and isinstance(recv_val, _FoldedBytes):
                decode_args = _parse_decode_call_args(node, folded)
                if decode_args is not None:
                    encoding, errors = decode_args
                    decoded = _decode_bytes_safe(recv_val.materialize(), encoding, errors)[
                        :max_literal_chars
                    ]
                    folded.pop(recv_id, None)
                    folded[node_id] = _FoldedStr(deque((decoded,)), len(decoded))

    literals: list[str] = []
    for val in folded.values():
        if isinstance(val, _FoldedBytes):
            literals.append(_decode_bytes_safe(val.materialize()))
        else:
            literals.append(val.materialize())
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
    check_short_record_keys: bool = False,
) -> MemorizationReport:
    """Reject extractor code whose AST literals contain memorized record values (C10, D2, p1).

    When ``check_short_record_keys=True`` (Repairer mode), all canonical ``record_key`` values
    are checked regardless of length: keys with length ``< min_value_chars`` use **exact**
    normalized literal equality (preventing false positives for short/numeric IDs like ``"1"``
    or ``"12"`` inside CSS selectors such as ``"col-12"`` or ``"h2"``), while values of length
    ``>= min_value_chars`` continue to use substring containment.
    """
    min_chars = _require_int_at_least(min_value_chars, 1, "min_value_chars")
    ratio_limit = _require_ratio(max_memorized_ratio, "max_memorized_ratio")
    small_min = _require_int_at_least(small_set_min_count, 1, "small_set_min_count")
    small_reject = _require_int_at_least(small_set_reject_matches, 1, "small_set_reject_matches")
    literal_cap = _require_int_at_least(max_literal_chars, 1, "max_literal_chars")
    if not isinstance(check_short_record_keys, bool):
        raise TypeError(
            f"check_short_record_keys must be a bool, got {type(check_short_record_keys).__name__}"
        )

    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise PatchSyntaxError(f"Extractor source could not be parsed: {exc}") from exc

    long_values: set[str] = set()
    short_key_values: set[str] = set()
    all_key_values: set[str] = set()
    for canonical_key, record_data in validated_records:
        if check_short_record_keys and isinstance(canonical_key, str):
            norm_key = _normalize_text(canonical_key)
            if norm_key:
                all_key_values.add(norm_key)
                if len(norm_key) >= min_chars:
                    long_values.add(norm_key)
                else:
                    short_key_values.add(norm_key)
        for value in record_data.values():
            if not isinstance(value, str):
                continue
            normalized = _normalize_text(value)
            if len(normalized) >= min_chars:
                long_values.add(normalized)

    distinct_values = long_values | short_key_values
    distinct_count = len(distinct_values)
    if distinct_count == 0:
        return MemorizationReport(
            distinct_non_trivial_values=0,
            memorized_values=(),
            memorized_ratio=0.0,
            rejected=False,
        )

    raw_literals = _collect_folded_literals(tree, max_literal_chars=literal_cap)
    unique_raw_literals = dict.fromkeys(raw_literals)
    all_normalized_literals = frozenset(
        norm for lit in unique_raw_literals if (norm := _normalize_text(lit))
    )
    long_normalized_literals = tuple(
        dict.fromkeys(lit for lit in all_normalized_literals if len(lit) >= min_chars)
    )

    memorized_long = {
        val for val in long_values if any(val in lit for lit in long_normalized_literals)
    }
    memorized_short_keys = {val for val in short_key_values if val in all_normalized_literals}
    memorized_set = memorized_long | memorized_short_keys
    memorized = tuple(sorted(memorized_set))
    memorized_count = len(memorized)
    memorized_ratio = memorized_count / distinct_count

    if distinct_count >= small_min:
        rejected = memorized_ratio > ratio_limit
    else:
        rejected = memorized_count >= small_reject

    # D2: in repair mode, also evaluate record_key memorization independently so extra dynamic
    # fields cannot dilute a patch that hardcodes all record keys.
    if not rejected and check_short_record_keys and all_key_values:
        memorized_key_count = len(all_key_values & memorized_set)
        key_count = len(all_key_values)
        if key_count >= small_min:
            rejected = (memorized_key_count / key_count) > ratio_limit
        else:
            rejected = memorized_key_count >= small_reject

    report = MemorizationReport(
        distinct_non_trivial_values=distinct_count,
        memorized_values=memorized,
        memorized_ratio=memorized_ratio,
        rejected=rejected,
    )
    if rejected:
        raise LiteralMemorizationError(
            f"Hardcoded/memorized record values detected in extractor source "
            f"({memorized_count}/{distinct_count} distinct values, "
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
