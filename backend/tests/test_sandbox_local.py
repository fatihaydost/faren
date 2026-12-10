"""Tests for ADR-001 SandboxRunner protocol and isolated LocalTestRunner (C3)."""

from __future__ import annotations

import ast
import asyncio
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from faren.sandbox import (
    DEFAULT_MAX_OUTPUT_BYTES,
    DEFAULT_MAX_RECORDS,
    DEFAULT_TIMEOUT_S,
    SandboxConfigurationError,
    SandboxLogEntry,
    SandboxLogLevel,
    SandboxRequest,
    SandboxRunner,
    SandboxRunResult,
    SandboxStatus,
    SnapshotReader,
)
from faren.sandbox import base as sandbox_base
from faren.sources.models import (
    BuiltinExtractorRef,
    CapturedXHR,
    ExtractorCode,
    SnapshotBundle,
    SnapshotDoc,
)
from faren.testing import LocalTestRunner, LogCallback
from faren.testing import local_runner as local_runner_module

_SAMPLE_SHA256 = "a" * 64
_SAMPLE_CODE = "def extract(bundle):\n    return []\n"


def _sample_snapshot() -> SnapshotBundle:
    return SnapshotBundle(
        bundle_id="bnd_01JEXAMPLE00000000000001",
        source_id="src_01JEXAMPLE00000000000001",
        fetched_at=datetime(2026, 12, 9, 19, 0, 0, tzinfo=UTC),
        documents=[
            SnapshotDoc(
                url="https://example.org/grants",
                content_type="text/html; charset=utf-8",
                status_code=200,
                sha256=_SAMPLE_SHA256,
                raw_bytes_path="docs/0.html",
                captured_xhr=[
                    CapturedXHR(
                        url="https://example.org/api/grants.json",
                        method="GET",
                        status_code=200,
                        content_type="application/json",
                        body_sha256="b" * 64,
                        raw_bytes_path="xhr/0.json",
                    )
                ],
            )
        ],
    )


def _sample_request(**overrides: Any) -> SandboxRequest:
    defaults: dict[str, Any] = {
        "run_id": "run_01JEXAMPLE00000000000001",
        "extractor": ExtractorCode(source=_SAMPLE_CODE),
        "snapshot": _sample_snapshot(),
    }
    defaults.update(overrides)
    return SandboxRequest(**defaults)


def _assert_sandbox_and_testing_have_no_dynamic_exec_or_forbidden_imports() -> None:
    """Mechanically enforce C3 & ADR-002 R6 static isolation invariants."""
    backend_faren_dir = Path(__file__).resolve().parents[1] / "faren"
    forbidden_calls = {"exec", "eval", "compile"}
    forbidden_modules = {"subprocess", "docker"}

    for subdir in ("sandbox", "testing"):
        py_files = sorted((backend_faren_dir / subdir).glob("*.py"))
        assert py_files, f"Expected Python modules in faren/{subdir}"
        for py_file in py_files:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name) and node.func.id in forbidden_calls:
                        pytest.fail(f"Forbidden call {node.func.id}() in {py_file}")
                    if isinstance(node.func, ast.Attribute) and node.func.attr in forbidden_calls:
                        pytest.fail(f"Forbidden call .{node.func.attr}() in {py_file}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        assert top not in forbidden_modules, f"Forbidden import {alias.name}"
                        if subdir == "sandbox":
                            assert not alias.name.startswith("faren.testing")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    assert top not in forbidden_modules, f"Forbidden import {node.module}"
                    if subdir == "sandbox":
                        assert not node.module.startswith("faren.testing")


def test_sandbox_request_and_result_match_adr_001_and_reject_invalid_bounds() -> None:
    # Public package re-exports match faren.sandbox.base identically.
    assert SandboxLogEntry is sandbox_base.SandboxLogEntry
    assert SandboxRequest is sandbox_base.SandboxRequest
    assert SandboxRunResult is sandbox_base.SandboxRunResult
    assert SandboxRunner is sandbox_base.SandboxRunner
    assert SandboxConfigurationError is sandbox_base.SandboxConfigurationError
    assert SnapshotReader is sandbox_base.SnapshotReader
    assert LocalTestRunner is local_runner_module.LocalTestRunner

    # Exact 1:1 ADR-001 §7 + M2a sandbox_unavailable literal unions (C3, A7).
    assert get_args(SandboxStatus) == (
        "ok",
        "timeout",
        "oom_killed",
        "extractor_error",
        "validation_error",
        "oversized_output",
        "transport_error",
        "sandbox_unavailable",
    )
    assert get_args(SandboxLogLevel) == ("debug", "info", "warn", "error")

    # SandboxRequest defaults, frozen immutability, and JSON round-trip (code + builtin).
    req = _sample_request()
    assert req.timeout_s == DEFAULT_TIMEOUT_S == 30.0
    assert req.max_output_bytes == DEFAULT_MAX_OUTPUT_BYTES == 10_485_760
    assert req.max_records == DEFAULT_MAX_RECORDS == 10_000
    assert isinstance(req.extractor, ExtractorCode)
    assert SandboxRequest.model_validate_json(req.model_dump_json()) == req

    builtin_req = _sample_request(
        extractor=BuiltinExtractorRef(builtin_id="fixture_announcements_v1")
    )
    assert isinstance(builtin_req.extractor, BuiltinExtractorRef)
    reloaded_builtin_req = SandboxRequest.model_validate_json(builtin_req.model_dump_json())
    assert reloaded_builtin_req == builtin_req
    assert isinstance(reloaded_builtin_req.extractor, BuiltinExtractorRef)

    with pytest.raises(ValidationError):
        req.run_id = "run_mutated"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        req.extractor = BuiltinExtractorRef(builtin_id="other")  # type: ignore[misc]

    # All 7 ADR-001 §7 statuses and oom_killed / stderr_tail fields round-trip cleanly.
    for status in get_args(SandboxStatus):
        result = SandboxRunResult(
            status=status,
            records=[{"id": "rec-1"}] if status == "ok" else [],
            logs=[SandboxLogEntry(level="info", message=f"status={status}")],
            exit_code=137 if status in {"timeout", "oom_killed"} else 0,
            oom_killed=(status == "oom_killed"),
            duration_s=0.125,
            stderr_tail="killed" if status != "ok" else "",
        )
        assert result.status == status
        assert SandboxRunResult.model_validate_json(result.model_dump_json()) == result

    # SandboxRunResult defaults & negative POSIX signal exit codes are accepted.
    minimal_result = SandboxRunResult(status="ok", exit_code=0, duration_s=0.0)
    assert minimal_result.records == []
    assert minimal_result.logs == []
    assert minimal_result.oom_killed is False
    assert minimal_result.stderr_tail == ""
    signaled_result = SandboxRunResult(status="timeout", exit_code=-9, duration_s=1.5)
    assert signaled_result.exit_code == -9

    # All SandboxLogLevel literals are accepted; unknown level rejected.
    for level in get_args(SandboxLogLevel):
        entry = SandboxLogEntry(level=level, message="msg")
        assert entry.level == level
    with pytest.raises(ValidationError):
        SandboxLogEntry.model_validate({"level": "critical", "message": "bad"})

    # Reject invalid numeric bounds on SandboxRequest.
    for bad_timeout in (0, 0.0, -0.001, -30.0):
        with pytest.raises(ValidationError):
            _sample_request(timeout_s=bad_timeout)
    for bad_bytes in (0, -1, -1024):
        with pytest.raises(ValidationError):
            _sample_request(max_output_bytes=bad_bytes)
    for bad_records in (0, -1, -100):
        with pytest.raises(ValidationError):
            _sample_request(max_records=bad_records)

    # Reject booleans and non-finite floats across SandboxRequest numeric fields.
    bad_numeric: list[Any] = [True, False, math.nan, math.inf, -math.inf, "NaN", "Infinity"]
    for field_name in ("timeout_s", "max_output_bytes", "max_records"):
        for bad_val in bad_numeric:
            with pytest.raises(ValidationError):
                _sample_request(**{field_name: bad_val})

    # Reject empty / whitespace-only run_id and ExtractorCode.source, and legacy extractor_code.
    for blank in ("", "   ", "\t\n"):
        with pytest.raises(ValidationError):
            _sample_request(run_id=blank)
        with pytest.raises(ValidationError):
            _sample_request(extractor=ExtractorCode(source=blank))
    with pytest.raises(ValidationError):
        SandboxRequest.model_validate(
            {**_sample_request().model_dump(), "extractor_code": _SAMPLE_CODE}
        )

    # Reject invalid bounds, bools, and NaN/Inf on SandboxRunResult.
    with pytest.raises(ValidationError):
        SandboxRunResult(status="ok", exit_code=0, duration_s=-0.001)
    for bad_val in bad_numeric:
        with pytest.raises(ValidationError):
            SandboxRunResult.model_validate({"status": "ok", "exit_code": 0, "duration_s": bad_val})
        with pytest.raises(ValidationError):
            SandboxRunResult.model_validate(
                {"status": "ok", "exit_code": bad_val, "duration_s": 0.1}
            )

    # Reject unknown SandboxStatus and extra fields on all models.
    with pytest.raises(ValidationError):
        SandboxRunResult.model_validate({"status": "crashed", "exit_code": 1, "duration_s": 0.1})
    with pytest.raises(ValidationError):
        SandboxLogEntry.model_validate({"level": "info", "message": "hi", "extra": 1})
    with pytest.raises(ValidationError):
        raw_req = _sample_request().model_dump()
        raw_req["unexpected"] = True
        SandboxRequest.model_validate(raw_req)
    with pytest.raises(ValidationError):
        SandboxRunResult.model_validate(
            {"status": "ok", "exit_code": 0, "duration_s": 0.1, "unexpected": "nope"}
        )


async def test_local_test_runner_executes_registered_callable_and_returns_records() -> None:
    emitted_records = [
        {"id": "grant-1", "title": "Merit Grant", "url": "https://example.org/grants/1"}
    ]

    def sync_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        assert snapshot.documents[0].url == "https://example.org/grants"
        return emitted_records

    def empty_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        return []

    async def async_logging_extractor(
        snapshot: SnapshotBundle, log: LogCallback
    ) -> list[dict[str, Any]]:
        await asyncio.sleep(0)
        log("info", f"bundle={snapshot.bundle_id}")
        log("debug", "done")
        return [{"id": "grant-2", "count": len(snapshot.documents)}]

    runner = LocalTestRunner({_SAMPLE_CODE: sync_extractor, "empty": empty_extractor})
    assert isinstance(runner, SandboxRunner)
    assert not isinstance(object(), SandboxRunner)

    # Sync callable execution.
    result = await runner.run(_sample_request())
    assert result.status == "ok"
    assert result.exit_code == 0
    assert result.oom_killed is False
    assert result.duration_s >= 0.0
    assert result.stderr_tail == ""
    assert result.logs == []
    assert result.records == emitted_records

    # Mutating original list inside test callable does not affect returned result.
    emitted_records[0]["title"] = "Mutated After Return"
    assert result.records[0]["title"] == "Merit Grant"

    # Empty record list is valid.
    empty_res = await runner.run(_sample_request(extractor=ExtractorCode(source="empty")))
    assert empty_res.status == "ok"
    assert empty_res.records == []

    # Async callable with log callback via register().
    async_code = "def extract(bundle):\n    return [{'async': True}]\n"
    runner.register(async_code, async_logging_extractor)
    async_result = await runner.run(_sample_request(extractor=ExtractorCode(source=async_code)))
    assert async_result.status == "ok"
    assert async_result.exit_code == 0
    assert async_result.records == [{"id": "grant-2", "count": 1}]
    assert async_result.logs == [
        SandboxLogEntry(level="info", message="bundle=bnd_01JEXAMPLE00000000000001"),
        SandboxLogEntry(level="debug", message="done"),
    ]

    # Invalid registrations / config raise SandboxConfigurationError.
    with pytest.raises(SandboxConfigurationError):
        runner.register("   ", sync_extractor)
    with pytest.raises(SandboxConfigurationError):
        LocalTestRunner({"   ": sync_extractor})
    with pytest.raises(SandboxConfigurationError):
        LocalTestRunner(max_stderr_tail_chars=0)
    with pytest.raises(SandboxConfigurationError):
        LocalTestRunner(max_stderr_tail_chars=True)


async def test_local_test_runner_refuses_unregistered_code_without_exec() -> None:
    def registered(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        return [{"ok": True}]

    runner = LocalTestRunner({_SAMPLE_CODE: registered})

    unregistered_code = (
        "def extract(bundle):\n    raise AssertionError('arbitrary code must never execute')\n"
    )
    with pytest.raises(SandboxConfigurationError):
        await runner.run(_sample_request(extractor=ExtractorCode(source=unregistered_code)))

    # Exact string match only: trailing whitespace variant must also be refused.
    with pytest.raises(SandboxConfigurationError):
        await runner.run(_sample_request(extractor=ExtractorCode(source=_SAMPLE_CODE + "\n")))

    _assert_sandbox_and_testing_have_no_dynamic_exec_or_forbidden_imports()


async def test_local_test_runner_enforces_timeout_max_records_and_oversized_output() -> None:
    async def slow_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        await asyncio.sleep(5.0)
        return [{"id": "never"}]

    def many_records_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        return [{"id": f"rec-{idx}"} for idx in range(5)]

    large_records = [{"id": "big", "payload": "x" * 256}]
    large_exact_bytes = len(json.dumps(large_records).encode("utf-8"))

    def large_output_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        return large_records

    def bad_return_type_extractor(snapshot: SnapshotBundle) -> dict[str, Any]:
        return {"id": "not-a-list"}

    def bad_item_type_extractor(snapshot: SnapshotBundle) -> list[Any]:
        return [{"id": "ok"}, "not-a-dict"]

    def bad_key_type_extractor(snapshot: SnapshotBundle) -> list[dict[Any, Any]]:
        return [{1: "non-str-key"}]

    def non_serializable_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        return [{"id": "bad", "raw": object()}]

    def non_finite_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        return [{"id": "nan", "nested": [math.nan]}]

    def cyclic_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        item: dict[str, Any] = {"id": "cycle"}
        item["self"] = item
        return [item]

    def huge_int_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        return [{"id": "huge", "value": 10**5000}]

    runner = LocalTestRunner(
        {
            "slow": slow_extractor,
            "many": many_records_extractor,
            "large": large_output_extractor,
            "bad_return": bad_return_type_extractor,
            "bad_item": bad_item_type_extractor,
            "bad_key": bad_key_type_extractor,
            "non_serializable": non_serializable_extractor,
            "non_finite": non_finite_extractor,
            "cyclic": cyclic_extractor,
            "huge_int": huge_int_extractor,
        }
    )

    # 1. Timeout enforcement on slow async callable.
    timeout_res = await runner.run(
        _sample_request(extractor=ExtractorCode(source="slow"), timeout_s=0.05)
    )
    assert timeout_res.status == "timeout"
    assert timeout_res.records == []
    assert timeout_res.oom_killed is False
    assert timeout_res.exit_code == 137
    assert timeout_res.duration_s >= 0.0
    assert "timed out" in timeout_res.stderr_tail.lower()

    # 2. max_records exact boundary passes; exceeding returns validation_error.
    exact_rec_res = await runner.run(
        _sample_request(extractor=ExtractorCode(source="many"), max_records=5)
    )
    assert exact_rec_res.status == "ok"
    assert len(exact_rec_res.records) == 5

    max_rec_res = await runner.run(
        _sample_request(extractor=ExtractorCode(source="many"), max_records=3)
    )
    assert max_rec_res.status == "validation_error"
    assert max_rec_res.records == []
    assert max_rec_res.oom_killed is False
    assert "max_records" in max_rec_res.stderr_tail

    # 3. max_output_bytes exact boundary passes; 1 byte smaller returns oversized_output.
    exact_bytes_res = await runner.run(
        _sample_request(extractor=ExtractorCode(source="large"), max_output_bytes=large_exact_bytes)
    )
    assert exact_bytes_res.status == "ok"
    assert exact_bytes_res.records == large_records

    oversized_res = await runner.run(
        _sample_request(
            extractor=ExtractorCode(source="large"), max_output_bytes=large_exact_bytes - 1
        )
    )
    assert oversized_res.status == "oversized_output"
    assert oversized_res.records == []
    assert oversized_res.oom_killed is False
    assert "max_output_bytes" in oversized_res.stderr_tail

    # 4. Malformed return types and non-JSON-serializable payloads -> validation_error.
    for code in (
        "bad_return",
        "bad_item",
        "bad_key",
        "non_serializable",
        "non_finite",
        "cyclic",
        "huge_int",
    ):
        res = await runner.run(_sample_request(extractor=ExtractorCode(source=code)))
        assert res.status == "validation_error", f"expected validation_error for {code}"
        assert res.records == []
        assert res.stderr_tail != ""


async def test_local_test_runner_isolates_snapshot_mutation_and_captures_extractor_error() -> None:
    def mutating_and_failing_extractor(
        snapshot: SnapshotBundle, log: LogCallback
    ) -> list[dict[str, Any]]:
        log("warn", "about to mutate snapshot and crash")
        # Frozen model attributes cannot be reassigned, while container lists are deep-copied.
        with pytest.raises(ValidationError):
            snapshot.bundle_id = "mutated_bundle"  # type: ignore[misc]
        with pytest.raises(ValidationError):
            snapshot.documents[0].url = "https://mutated.example/evil"  # type: ignore[misc]
        snapshot.documents[0].captured_xhr.clear()
        snapshot.documents.clear()
        raise RuntimeError("boom: selector .grant-row missing")

    def huge_error_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        raise ValueError("A" * 500 + "TAIL_MARKER_END")

    def internal_timeout_error_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        raise TimeoutError("internal parser timeout")

    started = asyncio.Event()

    async def cancellable_extractor(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        started.set()
        await asyncio.sleep(10.0)
        return []

    runner = LocalTestRunner(
        {
            "mutate_and_fail": mutating_and_failing_extractor,
            "huge_err": huge_error_extractor,
            "internal_timeout": internal_timeout_error_extractor,
            "cancellable": cancellable_extractor,
        },
        max_stderr_tail_chars=128,
    )

    original_snapshot = _sample_snapshot()
    before_json = original_snapshot.model_dump_json()

    result = await runner.run(
        _sample_request(
            extractor=ExtractorCode(source="mutate_and_fail"),
            snapshot=original_snapshot,
        )
    )
    assert result.status == "extractor_error"
    assert result.records == []
    assert result.exit_code == 1
    assert result.oom_killed is False
    assert result.duration_s >= 0.0
    assert "RuntimeError" in result.stderr_tail
    assert "boom: selector .grant-row missing" in result.stderr_tail
    assert result.logs == [
        SandboxLogEntry(level="warn", message="about to mutate snapshot and crash")
    ]

    # Caller's SnapshotBundle must remain completely untouched after deep-copy isolation.
    assert original_snapshot.model_dump_json() == before_json
    assert original_snapshot.bundle_id == "bnd_01JEXAMPLE00000000000001"
    assert len(original_snapshot.documents) == 1
    assert original_snapshot.documents[0].url == "https://example.org/grants"
    assert len(original_snapshot.documents[0].captured_xhr) == 1

    # Long stderr_tail is truncated to max_stderr_tail_chars while preserving the tail.
    huge_res = await runner.run(_sample_request(extractor=ExtractorCode(source="huge_err")))
    assert huge_res.status == "extractor_error"
    assert len(huge_res.stderr_tail) <= 128
    assert "TAIL_MARKER_END" in huge_res.stderr_tail

    # Extractor-raised TimeoutError is classified as extractor_error, not sandbox timeout.
    internal_timeout_res = await runner.run(
        _sample_request(extractor=ExtractorCode(source="internal_timeout"))
    )
    assert internal_timeout_res.status == "extractor_error"
    assert "internal parser timeout" in internal_timeout_res.stderr_tail

    # Caller cancellation propagates cleanly (never swallowed as extractor_error).
    task = asyncio.create_task(
        runner.run(_sample_request(extractor=ExtractorCode(source="cancellable")))
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_local_test_runner_rejects_builtin_extractor_ref() -> None:
    def registered(snapshot: SnapshotBundle) -> list[dict[str, Any]]:
        return [{"ok": True}]

    runner = LocalTestRunner({"fixture_announcements_v1": registered})
    builtin_request = _sample_request(
        extractor=BuiltinExtractorRef(builtin_id="fixture_announcements_v1")
    )
    with pytest.raises(SandboxConfigurationError, match="ExtractorCode|builtin"):
        await runner.run(builtin_request)


def test_snapshot_reader_reads_bytes_text_rejects_unsafe_paths_and_is_immutable() -> None:
    bundle = _sample_snapshot()
    doc = bundle.documents[0]
    xhr = doc.captured_xhr[0]
    calls: list[str] = []

    raw_files = {
        "docs/0.html": "<h1>Merhaba Dünya</h1>".encode(),
        "xhr/0.json": b'{"items":[1,2]}',
    }

    def _loader(rel_path: str) -> bytes:
        calls.append(rel_path)
        return raw_files[rel_path]

    reader = SnapshotReader(bundle=bundle, bytes_loader=_loader)
    assert reader.bundle == bundle
    assert reader.read_bytes(doc) == raw_files["docs/0.html"]
    assert reader.read_bytes("docs/0.html") == raw_files["docs/0.html"]
    assert reader.read_bytes(xhr) == raw_files["xhr/0.json"]
    assert reader.read_text(doc) == "<h1>Merhaba Dünya</h1>"
    assert reader.read_text("xhr/0.json", encoding="utf-8") == '{"items":[1,2]}'
    assert calls == ["docs/0.html", "docs/0.html", "xhr/0.json", "docs/0.html", "xhr/0.json"]

    # Unsafe paths must be rejected BEFORE calling bytes_loader.
    calls_before = len(calls)
    for bad_path in ("../escape.bin", "/etc/passwd", "docs\\0.html", "C:foo.bin", "./docs/0.html"):
        with pytest.raises(ValueError):
            reader.read_bytes(bad_path)
        with pytest.raises(ValueError):
            reader.read_text(bad_path)
    assert len(calls) == calls_before

    # Reader is immutable and isolates its bundle copy from external list mutations.
    with pytest.raises(AttributeError):
        reader.bundle = bundle  # type: ignore[misc]
    with pytest.raises(AttributeError):
        del reader.bundle
    reader.bundle.documents.clear()
    assert len(bundle.documents) == 1

    # SnapshotReader.from_mapping copies input dict and raises FileNotFoundError on missing path.
    mutable_files = {"docs/0.html": b"<p>ok</p>"}
    mapped_reader = SnapshotReader.from_mapping(bundle, mutable_files)
    mutable_files["docs/0.html"] = b"<p>mutated</p>"
    assert mapped_reader.read_text(doc) == "<p>ok</p>"
    with pytest.raises(FileNotFoundError):
        mapped_reader.read_bytes("docs/missing.html")


async def test_local_test_runner_supports_snapshot_bytes_via_snapshot_reader() -> None:
    def reader_extractor(reader: SnapshotReader, log: LogCallback) -> list[dict[str, Any]]:
        doc = reader.bundle.documents[0]
        html = reader.read_text(doc)
        xhr_raw = reader.read_bytes(doc.captured_xhr[0])
        log("info", f"read {len(html)} chars")
        # Mutating reader.bundle.documents must not leak back to caller's SnapshotBundle.
        reader.bundle.documents.clear()
        return [{"html": html, "xhr_len": len(xhr_raw)}]

    runner = LocalTestRunner(
        {"reader_code": reader_extractor},
        snapshot_bytes={
            "docs/0.html": b"<h1>Grants</h1>",
            "xhr/0.json": b'{"count":3}',
        },
    )
    original_snapshot = _sample_snapshot()
    before_json = original_snapshot.model_dump_json()

    result = await runner.run(
        _sample_request(
            extractor=ExtractorCode(source="reader_code"),
            snapshot=original_snapshot,
        )
    )
    assert result.status == "ok"
    assert result.records == [{"html": "<h1>Grants</h1>", "xhr_len": 11}]
    assert result.logs == [SandboxLogEntry(level="info", message="read 15 chars")]
    assert original_snapshot.model_dump_json() == before_json

    # Custom reader_factory also works with 1-arg SnapshotReader callables, and reader errors
    # raised inside the extractor surface as extractor_error.
    def single_arg_reader_extractor(reader: SnapshotReader) -> list[dict[str, Any]]:
        return [{"text": reader.read_text("docs/0.html")}]

    def escaping_reader_extractor(reader: SnapshotReader) -> list[dict[str, Any]]:
        return [{"leak": reader.read_text("../escape.txt")}]

    factory_runner = LocalTestRunner(
        {
            "single_reader": single_arg_reader_extractor,
            "escape_reader": escaping_reader_extractor,
        },
        reader_factory=lambda b: SnapshotReader.from_mapping(b, {"docs/0.html": b"hello"}),
    )
    single_res = await factory_runner.run(
        _sample_request(extractor=ExtractorCode(source="single_reader"))
    )
    assert single_res.status == "ok"
    assert single_res.records == [{"text": "hello"}]

    escape_res = await factory_runner.run(
        _sample_request(extractor=ExtractorCode(source="escape_reader"))
    )
    assert escape_res.status == "extractor_error"
    assert "ValueError" in escape_res.stderr_tail

    # Reject unsafe keys in snapshot_bytes and conflicting snapshot_bytes + reader_factory.
    with pytest.raises(SandboxConfigurationError):
        LocalTestRunner(snapshot_bytes={"/abs.html": b"nope"})
    with pytest.raises(SandboxConfigurationError):
        LocalTestRunner(
            snapshot_bytes={"docs/0.html": b"ok"},
            reader_factory=lambda b: SnapshotReader.from_mapping(b, {}),
        )
