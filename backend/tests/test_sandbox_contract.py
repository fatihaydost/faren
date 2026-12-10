"""Shared SandboxRunner contract suite and BuiltinExtractorRunner security tests."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import pytest
from pydantic import ValidationError

from faren.fetch.http_fetcher import FetchedDocument
from faren.fetch.snapshot_store import SnapshotStore
from faren.sandbox import (
    BUILTIN_ID_PATTERN,
    DEFAULT_MAX_STDERR_TAIL_CHARS,
    BuiltinExtractorFn,
    BuiltinExtractorRegistry,
    BuiltinExtractorRunner,
    BuiltinLogCallback,
    SandboxConfigurationError,
    SandboxLogEntry,
    SandboxRequest,
    SandboxRunner,
    SnapshotReader,
)
from faren.sandbox import builtin_runner as builtin_runner_module
from faren.sources.models import (
    BuiltinExtractorRef,
    CapturedXHR,
    ExtractorCode,
    ExtractorSpec,
    SnapshotBundle,
)
from faren.testing import LocalTestRunner

RunnerKind = Literal["builtin", "local_test"]
ReaderFactory = Callable[[SnapshotBundle], SnapshotReader]

_SAMPLE_HTML = "<h1>Scholarships</h1><p>Merhaba Dünya</p>"
_SAMPLE_HTML_BYTES = _SAMPLE_HTML.encode("utf-8")


@dataclass(frozen=True, slots=True)
class SampleBundleFixture:
    """Real SnapshotStore-backed SnapshotBundle and open_reader factory for contract tests."""

    store: SnapshotStore
    bundle: SnapshotBundle
    reader_factory: ReaderFactory
    html_text: str


@pytest.fixture
def sample_bundle_with_reader(tmp_path: Path) -> SampleBundleFixture:
    """Persist a real SnapshotBundle on disk via SnapshotStore and expose open_reader."""
    store = SnapshotStore(tmp_path / "snapshots")
    doc = FetchedDocument(
        url="https://example.org/announcements",
        status_code=200,
        content_type="text/html; charset=utf-8",
        raw_bytes=_SAMPLE_HTML_BYTES,
        sha256=hashlib.sha256(_SAMPLE_HTML_BYTES).hexdigest(),
    )
    bundle = store.save_bundle(
        source_id="src_contract_test",
        documents=[doc],
        fetched_at=datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC),
        bundle_id="bnd_contract_001",
    )
    return SampleBundleFixture(
        store=store,
        bundle=bundle,
        reader_factory=store.open_reader,
        html_text=_SAMPLE_HTML,
    )


def _make_request(
    runner_kind: RunnerKind,
    case_id: str,
    bundle: SnapshotBundle,
    *,
    timeout_s: float = 5.0,
    max_output_bytes: int = 10_485_760,
    max_records: int = 10_000,
) -> SandboxRequest:
    extractor: ExtractorSpec
    if runner_kind == "builtin":
        extractor = BuiltinExtractorRef(builtin_id=case_id)
    else:
        extractor = ExtractorCode(source=case_id)
    return SandboxRequest(
        run_id=f"run_{runner_kind}_{case_id}",
        extractor=extractor,
        snapshot=bundle,
        timeout_s=timeout_s,
        max_output_bytes=max_output_bytes,
        max_records=max_records,
    )


@pytest.mark.parametrize("runner_kind", ["builtin", "local_test"])
async def test_sandbox_runner_shared_contract(
    runner_kind: RunnerKind,
    sample_bundle_with_reader: SampleBundleFixture,
) -> None:
    """Verify every SandboxRunner implementation obeys the shared ADR-001 §7 contract."""
    emitted_records: list[dict[str, Any]] = [
        {"id": "rec-1", "title": "Merit Grant", "source_html": sample_bundle_with_reader.html_text}
    ]
    large_records: list[dict[str, Any]] = [{"id": "big", "payload": "x" * 256}]
    large_exact_bytes = len(json.dumps(large_records, allow_nan=False).encode("utf-8"))

    def ok_extractor(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]:
        doc = reader.bundle.documents[0]
        text = reader.read_text(doc)
        assert text == sample_bundle_with_reader.html_text
        log("info", f"bundle={reader.bundle.bundle_id}")
        log("debug", f"bytes={len(reader.read_bytes(doc))}")
        return emitted_records

    def failing_extractor(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]:
        log("warn", "about to raise")
        raise RuntimeError("boom: missing container #announcements-list")

    def long_stderr_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        raise ValueError("X" * 400 + "END_OF_TRACEBACK_MARKER")

    def internal_timeout_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        raise TimeoutError("internal parser timeout")

    def bad_return_type_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], {"id": "not-a-list"})

    def bad_item_type_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], [{"id": "ok"}, "not-a-dict"])

    def bad_key_type_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], [{1: "non-string-key"}])

    def non_json_extractor(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]:
        return [{"id": "bad", "opaque": object()}]

    def non_finite_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        return [{"id": "nan", "score": math.nan}]

    def cyclic_extractor(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]:
        item: dict[str, Any] = {"id": "cycle"}
        item["self"] = item
        return [item]

    def huge_int_extractor(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]:
        return [{"id": "huge", "n": 10**5000}]

    def many_records_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        return [{"id": f"rec-{idx}"} for idx in range(5)]

    def large_output_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        return large_records

    def path_escape_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        return [{"leak": reader.read_text("../escape.txt")}]

    def mutating_snapshot_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        with pytest.raises(ValidationError):
            reader.bundle.bundle_id = "mutated_bundle"  # type: ignore[misc]
        with pytest.raises(AttributeError):
            reader.bundle = sample_bundle_with_reader.bundle  # type: ignore[misc]
        reader.bundle.documents[0].captured_xhr.append(
            CapturedXHR(
                url="https://evil.example/injected.json",
                method="GET",
                status_code=200,
                content_type="application/json",
                body_sha256="c" * 64,
                raw_bytes_path="xhr/injected.json",
            )
        )
        reader.bundle.documents.clear()
        return [{"isolated": True}]

    shared_sync_cases: dict[str, BuiltinExtractorFn] = {
        "ok_case": ok_extractor,
        "failing_case": failing_extractor,
        "long_stderr_case": long_stderr_extractor,
        "internal_timeout_case": internal_timeout_extractor,
        "bad_return_case": bad_return_type_extractor,
        "bad_item_case": bad_item_type_extractor,
        "bad_key_case": bad_key_type_extractor,
        "non_json_case": non_json_extractor,
        "non_finite_case": non_finite_extractor,
        "cyclic_case": cyclic_extractor,
        "huge_int_case": huge_int_extractor,
        "many_records_case": many_records_extractor,
        "large_output_case": large_output_extractor,
        "path_escape_case": path_escape_extractor,
        "mutating_snapshot_case": mutating_snapshot_extractor,
    }

    builtin_timeout_release = threading.Event()
    builtin_timeout_done = threading.Event()

    def slow_builtin_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        log("info", "started-slow")
        builtin_timeout_release.wait(timeout=5.0)
        log("warn", "late-after-timeout")
        builtin_timeout_done.set()
        return [{"id": "late"}]

    async def slow_local_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        log("info", "started-slow")
        await asyncio.sleep(5.0)
        return [{"id": "late"}]

    runner: SandboxRunner
    if runner_kind == "builtin":
        registry = BuiltinExtractorRegistry(shared_sync_cases)
        registry.register("slow_case", slow_builtin_extractor)
        runner = BuiltinExtractorRunner(
            registry,
            sample_bundle_with_reader.reader_factory,
            max_stderr_tail_chars=128,
        )
    else:
        local_cases: dict[str, Any] = dict(shared_sync_cases)
        local_cases["slow_case"] = slow_local_extractor
        runner = LocalTestRunner(
            local_cases,
            reader_factory=sample_bundle_with_reader.reader_factory,
            max_stderr_tail_chars=128,
        )

    assert isinstance(runner, SandboxRunner)
    bundle = sample_bundle_with_reader.bundle

    # 1. ok run returns isolated JSON records + captured logs + exit_code == 0 + oom_killed == False
    ok_res = await runner.run(_make_request(runner_kind, "ok_case", bundle))
    assert ok_res.status == "ok"
    assert ok_res.exit_code == 0
    assert ok_res.oom_killed is False
    assert ok_res.duration_s >= 0.0
    assert ok_res.stderr_tail == ""
    assert ok_res.records == emitted_records
    assert ok_res.logs == [
        SandboxLogEntry(level="info", message="bundle=bnd_contract_001"),
        SandboxLogEntry(level="debug", message=f"bytes={len(_SAMPLE_HTML_BYTES)}"),
    ]
    # Mutating source list after return must not affect returned isolated JSON records.
    emitted_records[0]["title"] = "Mutated After Return"
    assert ok_res.records[0]["title"] == "Merit Grant"

    # 2. Raising extractor -> status="extractor_error", exit_code != 0, non-empty stderr_tail
    err_res = await runner.run(_make_request(runner_kind, "failing_case", bundle))
    assert err_res.status == "extractor_error"
    assert err_res.records == []
    assert err_res.exit_code != 0
    assert err_res.oom_killed is False
    assert "RuntimeError" in err_res.stderr_tail
    assert "missing container #announcements-list" in err_res.stderr_tail
    assert err_res.logs == [SandboxLogEntry(level="warn", message="about to raise")]

    # stderr_tail truncation preserves the tail within max_stderr_tail_chars.
    long_err_res = await runner.run(_make_request(runner_kind, "long_stderr_case", bundle))
    assert long_err_res.status == "extractor_error"
    assert len(long_err_res.stderr_tail) <= 128
    assert "END_OF_TRACEBACK_MARKER" in long_err_res.stderr_tail

    # Extractor-raised TimeoutError is extractor_error, not sandbox timeout.
    internal_to_res = await runner.run(_make_request(runner_kind, "internal_timeout_case", bundle))
    assert internal_to_res.status == "extractor_error"
    assert internal_to_res.exit_code != 0
    assert "internal parser timeout" in internal_to_res.stderr_tail

    # SnapshotReader confinement violation inside extractor surfaces as extractor_error.
    escape_res = await runner.run(_make_request(runner_kind, "path_escape_case", bundle))
    assert escape_res.status == "extractor_error"
    assert escape_res.exit_code != 0
    assert escape_res.records == []
    assert "ValueError" in escape_res.stderr_tail

    # 3. Non-list / malformed / non-JSON output -> status="validation_error"
    for bad_case in (
        "bad_return_case",
        "bad_item_case",
        "bad_key_case",
        "non_json_case",
        "non_finite_case",
        "cyclic_case",
        "huge_int_case",
    ):
        val_res = await runner.run(_make_request(runner_kind, bad_case, bundle))
        assert val_res.status == "validation_error", f"{runner_kind}:{bad_case}"
        assert val_res.records == []
        assert val_res.oom_killed is False
        assert val_res.stderr_tail != ""

    # 4. output > max_output_bytes -> status="oversized_output" (exact boundary passes)
    exact_bytes_res = await runner.run(
        _make_request(
            runner_kind,
            "large_output_case",
            bundle,
            max_output_bytes=large_exact_bytes,
        )
    )
    assert exact_bytes_res.status == "ok"
    assert exact_bytes_res.records == large_records

    oversized_res = await runner.run(
        _make_request(
            runner_kind,
            "large_output_case",
            bundle,
            max_output_bytes=large_exact_bytes - 1,
        )
    )
    assert oversized_res.status == "oversized_output"
    assert oversized_res.records == []
    assert oversized_res.oom_killed is False
    assert "max_output_bytes" in oversized_res.stderr_tail

    # 5. records > max_records -> status="validation_error" (exact boundary passes)
    exact_rec_res = await runner.run(
        _make_request(runner_kind, "many_records_case", bundle, max_records=5)
    )
    assert exact_rec_res.status == "ok"
    assert len(exact_rec_res.records) == 5

    too_many_res = await runner.run(
        _make_request(runner_kind, "many_records_case", bundle, max_records=3)
    )
    assert too_many_res.status == "validation_error"
    assert too_many_res.records == []
    assert too_many_res.oom_killed is False
    assert "max_records" in too_many_res.stderr_tail

    # 6. Slow extractor exceeding timeout_s -> status="timeout" cleanly
    try:
        timeout_res = await runner.run(
            _make_request(runner_kind, "slow_case", bundle, timeout_s=0.05)
        )
        assert timeout_res.status == "timeout"
        assert timeout_res.records == []
        assert timeout_res.exit_code == 137
        assert timeout_res.oom_killed is False
        assert timeout_res.duration_s >= 0.0
        assert "timed out" in timeout_res.stderr_tail.lower()
        snapshot_logs_at_return = list(timeout_res.logs)
    finally:
        builtin_timeout_release.set()

    if runner_kind == "builtin":
        assert builtin_timeout_done.wait(timeout=2.0)
        await asyncio.sleep(0.02)
        assert timeout_res.logs == snapshot_logs_at_return
        assert all(entry.message != "late-after-timeout" for entry in timeout_res.logs)

    # 7. Snapshot mutation inside extractor must not mutate caller's SnapshotBundle
    before_json = bundle.model_dump_json()
    mut_res = await runner.run(_make_request(runner_kind, "mutating_snapshot_case", bundle))
    assert mut_res.status == "ok"
    assert mut_res.records == [{"isolated": True}]
    assert bundle.model_dump_json() == before_json
    assert len(bundle.documents) == 1
    assert bundle.documents[0].captured_xhr == []


async def test_builtin_runner_rejects_extractor_code_and_unknown_builtin_id(
    sample_bundle_with_reader: SampleBundleFixture,
) -> None:
    """BuiltinExtractorRunner rejects ExtractorCode and unregistered builtin_ids."""
    registry = BuiltinExtractorRegistry()

    def known_extractor(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]:
        return [{"ok": True}]

    registry.register("known_v1", known_extractor)
    runner = BuiltinExtractorRunner(registry, sample_bundle_with_reader.reader_factory)

    code_request = SandboxRequest(
        run_id="run_reject_code",
        extractor=ExtractorCode(source="def extract(r, log):\n    return []\n"),
        snapshot=sample_bundle_with_reader.bundle,
    )
    with pytest.raises(SandboxConfigurationError, match="BuiltinExtractorRef"):
        await runner.run(code_request)

    unknown_request = SandboxRequest(
        run_id="run_reject_unknown",
        extractor=BuiltinExtractorRef(builtin_id="nonexistent"),
        snapshot=sample_bundle_with_reader.bundle,
    )
    with pytest.raises(SandboxConfigurationError, match="nonexistent"):
        await runner.run(unknown_request)


def test_builtin_runner_contains_zero_dynamic_exec_or_importlib() -> None:
    """AST scan of backend/faren/sandbox/ enforces zero dynamic execution or forbidden imports."""
    sandbox_dir = Path(__file__).resolve().parents[1] / "faren" / "sandbox"
    builtin_runner_path = sandbox_dir / "builtin_runner.py"
    assert builtin_runner_path.is_file()

    forbidden_calls = {"exec", "eval", "compile", "__import__"}
    forbidden_names = {"importlib", "__import__"}
    forbidden_top_modules = {"importlib", "subprocess", "docker", "openai", "anthropic"}
    forbidden_prefixes = ("faren.api", "faren.testing")

    py_files = sorted(sandbox_dir.glob("*.py"))
    assert builtin_runner_path in py_files

    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in forbidden_calls:
                    pytest.fail(f"Forbidden call {node.func.id}() in {py_file}")
                if isinstance(node.func, ast.Attribute) and node.func.attr in forbidden_calls:
                    pytest.fail(f"Forbidden attribute call .{node.func.attr}() in {py_file}")
            elif isinstance(node, ast.Name) and node.id in forbidden_names:
                pytest.fail(f"Forbidden symbol reference {node.id!r} in {py_file}")
            elif isinstance(node, ast.Attribute) and node.attr in forbidden_names:
                pytest.fail(f"Forbidden attribute reference .{node.attr} in {py_file}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in forbidden_top_modules, (
                        f"Forbidden import {alias.name!r} in {py_file}"
                    )
                    for prefix in forbidden_prefixes:
                        assert alias.name != prefix and not alias.name.startswith(f"{prefix}."), (
                            f"Forbidden layering import {alias.name!r} in {py_file}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                assert top not in forbidden_top_modules, (
                    f"Forbidden from-import {node.module!r} in {py_file}"
                )
                for prefix in forbidden_prefixes:
                    assert node.module != prefix and not node.module.startswith(f"{prefix}."), (
                        f"Forbidden layering import {node.module!r} in {py_file}"
                    )


def test_builtin_extractor_registry_validation_and_duplicate_policy() -> None:
    """BuiltinExtractorRegistry enforces builtin_id pattern, sync callables, and duplicates."""
    assert BUILTIN_ID_PATTERN == r"^[a-z][a-z0-9_-]{0,63}$"

    def fn_a(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]:
        return [{"v": "a"}]

    def fn_b(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]:
        return [{"v": "b"}]

    async def async_fn(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]:
        return [{"v": "async"}]

    class AsyncCallableExtractor:
        async def __call__(
            self, reader: SnapshotReader, log: BuiltinLogCallback
        ) -> list[dict[str, Any]]:
            return [{"v": "async-callable"}]

    registry = BuiltinExtractorRegistry()
    assert registry.builtin_ids() == frozenset()
    assert registry.get("missing") is None
    assert len(registry) == 0

    # Valid boundary IDs: length 1, length 64, mixed lowercase/digit/underscore/hyphen.
    max_len_id = "a" + "b0_-" * 15 + "xyz"
    assert len(max_len_id) == 64
    for valid_id in ("a", max_len_id, "fixture_announcements_v1", "grant-feed-2"):
        registry.register(valid_id, fn_a)
        assert registry.get(valid_id) is fn_a
        assert valid_id in registry

    ids_snapshot = registry.builtin_ids()
    assert isinstance(ids_snapshot, frozenset)
    assert ids_snapshot == frozenset({"a", max_len_id, "fixture_announcements_v1", "grant-feed-2"})
    assert len(registry) == 4

    # Duplicate registration refused unless replace=True is passed explicitly.
    with pytest.raises(SandboxConfigurationError, match="already registered"):
        registry.register("a", fn_b)
    assert registry.get("a") is fn_a

    registry.register("a", fn_b, replace=True)
    assert registry.get("a") is fn_b

    # Invalid builtin_ids rejected with SandboxConfigurationError.
    invalid_ids: list[Any] = [
        "",
        "   ",
        "Uppercase",
        "1starts_with_digit",
        "_starts_with_underscore",
        "-starts-with-hyphen",
        "has space",
        "has.dot",
        "../escape",
        "foo/bar",
        "foo\n",
        "a" * 65,
        "türkçe",
        123,
    ]
    for bad_id in invalid_ids:
        with pytest.raises(SandboxConfigurationError):
            registry.register(bad_id, fn_a)

    # Non-mapping initial argument is rejected.
    with pytest.raises(SandboxConfigurationError, match="mapping"):
        BuiltinExtractorRegistry(cast(dict[str, BuiltinExtractorFn], ["not", "a", "mapping"]))

    # Non-callable and async extractors (functions and async callable objects) rejected.
    with pytest.raises(SandboxConfigurationError, match="callable"):
        registry.register("not_callable", cast(BuiltinExtractorFn, "oops"))
    with pytest.raises(SandboxConfigurationError, match="synchronous"):
        registry.register("async_bad", cast(BuiltinExtractorFn, async_fn))
    with pytest.raises(SandboxConfigurationError, match="synchronous"):
        registry.register("async_obj_bad", cast(BuiltinExtractorFn, AsyncCallableExtractor()))


async def test_builtin_runner_timeout_discards_late_exception_and_freezes_logs(
    sample_bundle_with_reader: SampleBundleFixture,
) -> None:
    """Late worker exceptions and post-timeout log writes never leak or mutate returned results."""
    started = threading.Event()
    release = threading.Event()
    exited = threading.Event()

    def crashing_slow_extractor(
        reader: SnapshotReader, log: BuiltinLogCallback
    ) -> list[dict[str, Any]]:
        log("info", "before-timeout")
        started.set()
        try:
            release.wait(timeout=5.0)
            log("error", "after-timeout-log")
            raise RuntimeError("late worker exception must be discarded")
        finally:
            exited.set()

    registry = BuiltinExtractorRegistry({"slow_crash": crashing_slow_extractor})
    runner = BuiltinExtractorRunner(registry, sample_bundle_with_reader.reader_factory)

    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, Any]] = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))

    try:
        result = await runner.run(
            _make_request("builtin", "slow_crash", sample_bundle_with_reader.bundle, timeout_s=0.1)
        )
        assert result.status == "timeout"
        assert result.exit_code == 137
        assert result.oom_killed is False
        assert result.records == []
        assert started.is_set()
        assert result.logs == [SandboxLogEntry(level="info", message="before-timeout")]

        release.set()
        assert exited.wait(timeout=2.0)
        await asyncio.sleep(0.02)

        assert result.logs == [SandboxLogEntry(level="info", message="before-timeout")]
        assert unhandled == []
    finally:
        release.set()
        loop.set_exception_handler(previous_handler)


async def test_builtin_runner_config_validation_clock_cancellation_and_reexports(
    sample_bundle_with_reader: SampleBundleFixture,
) -> None:
    """Verify constructor validation, clock injection, cancellation propagation, and re-exports."""
    assert BuiltinExtractorRegistry is builtin_runner_module.BuiltinExtractorRegistry
    assert BuiltinExtractorRunner is builtin_runner_module.BuiltinExtractorRunner
    assert DEFAULT_MAX_STDERR_TAIL_CHARS == 4_096

    ticks = iter([100.0, 100.375])
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def quick_extractor(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]:
        return [{"doc_count": len(reader.bundle.documents)}]

    def blocking_extractor(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]:
        started.set()
        try:
            release.wait(timeout=5.0)
            log("info", "post-cancel-ignored")
            return []
        finally:
            finished.set()

    registry = BuiltinExtractorRegistry({"quick": quick_extractor, "blocking": blocking_extractor})

    # Constructor validation.
    with pytest.raises(SandboxConfigurationError):
        BuiltinExtractorRunner(
            cast(BuiltinExtractorRegistry, {}), sample_bundle_with_reader.reader_factory
        )
    with pytest.raises(SandboxConfigurationError):
        BuiltinExtractorRunner(registry, cast(ReaderFactory, "not-callable"))
    with pytest.raises(SandboxConfigurationError):
        BuiltinExtractorRunner(
            registry, sample_bundle_with_reader.reader_factory, max_stderr_tail_chars=0
        )
    with pytest.raises(SandboxConfigurationError):
        BuiltinExtractorRunner(
            registry, sample_bundle_with_reader.reader_factory, max_stderr_tail_chars=True
        )
    with pytest.raises(SandboxConfigurationError):
        BuiltinExtractorRunner(
            registry,
            sample_bundle_with_reader.reader_factory,
            clock=cast(Callable[[], float], "not-callable"),
        )

    # Misconfigured reader_factory returning a non-SnapshotReader raises SandboxConfigurationError.
    bad_factory_runner = BuiltinExtractorRunner(
        registry,
        cast(ReaderFactory, lambda _bundle: "not-a-reader"),
    )
    with pytest.raises(SandboxConfigurationError, match="SnapshotReader"):
        await bad_factory_runner.run(
            _make_request("builtin", "quick", sample_bundle_with_reader.bundle)
        )

    # Deterministic clock injection computes exact duration_s.
    clocked_runner = BuiltinExtractorRunner(
        registry,
        sample_bundle_with_reader.reader_factory,
        clock=lambda: next(ticks),
    )
    res = await clocked_runner.run(
        _make_request("builtin", "quick", sample_bundle_with_reader.bundle)
    )
    assert res.status == "ok"
    assert res.duration_s == pytest.approx(0.375)
    assert res.records == [{"doc_count": 1}]

    # Caller cancellation propagates cleanly as CancelledError without hanging threads.
    cancel_runner = BuiltinExtractorRunner(registry, sample_bundle_with_reader.reader_factory)
    task = asyncio.create_task(
        cancel_runner.run(
            _make_request("builtin", "blocking", sample_bundle_with_reader.bundle, timeout_s=5.0)
        )
    )
    try:
        assert await asyncio.to_thread(started.wait, 2.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
    assert finished.wait(timeout=2.0)
    cancel_runner.close(wait=True)


async def test_builtin_runner_uses_dedicated_bounded_executor_isolated_from_default_loop_pool(
    sample_bundle_with_reader: SampleBundleFixture,
) -> None:
    """BuiltinExtractorRunner executes on dedicated faren-builtin threads without starving DNS."""
    observed_names: list[str] = []
    started_count = 0
    started_lock = threading.Lock()
    all_started = threading.Event()
    release_all = threading.Event()

    def thread_name_extractor(
        reader: SnapshotReader,
        log: BuiltinLogCallback,
    ) -> list[dict[str, Any]]:
        _ = (reader, log)
        observed_names.append(threading.current_thread().name)
        return [{"thread": threading.current_thread().name}]

    def stalled_extractor(
        reader: SnapshotReader,
        log: BuiltinLogCallback,
    ) -> list[dict[str, Any]]:
        nonlocal started_count
        _ = (reader, log)
        observed_names.append(threading.current_thread().name)
        with started_lock:
            started_count += 1
            if started_count == 4:
                all_started.set()
        release_all.wait(timeout=5.0)
        return [{"ok": True}]

    registry = BuiltinExtractorRegistry(
        {"inspect_thread": thread_name_extractor, "stalled": stalled_extractor}
    )
    runner = BuiltinExtractorRunner(registry, sample_bundle_with_reader.reader_factory)
    try:
        res = await runner.run(
            _make_request("builtin", "inspect_thread", sample_bundle_with_reader.bundle)
        )
        assert res.status == "ok"
        assert observed_names
        assert observed_names[0].startswith("faren-builtin")

        # Saturate all 4 dedicated builtin workers; default asyncio executor stays responsive.
        stalled_tasks = [
            asyncio.create_task(
                runner.run(
                    SandboxRequest(
                        run_id=f"run_stall_{idx}",
                        extractor=BuiltinExtractorRef(builtin_id="stalled"),
                        snapshot=sample_bundle_with_reader.bundle,
                        timeout_s=5.0,
                    )
                )
            )
            for idx in range(4)
        ]
        try:
            assert await asyncio.to_thread(all_started.wait, 2.0)
            # Default loop executor (used by getaddrinfo / asyncio.to_thread) is NOT starved.
            default_thread_name = await asyncio.wait_for(
                asyncio.to_thread(lambda: threading.current_thread().name),
                timeout=1.0,
            )
            assert not default_thread_name.startswith("faren-builtin")
        finally:
            release_all.set()
            results = await asyncio.gather(*stalled_tasks)
        assert all(r.status == "ok" for r in results)
        assert all(name.startswith("faren-builtin") for name in observed_names)
    finally:
        runner.close(wait=True)
