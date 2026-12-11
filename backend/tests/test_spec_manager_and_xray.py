"""Tests for M5 T3: SpecManager, bounded safe snapshot preview, rollback, TOCTOU & usage."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from faren.events import SpecUpdatedEvent, SSEEvent
from faren.fetch.http_fetcher import FetchedDocument, FetchedXHR
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import FetchPolicy
from faren.ids import new_ulid
from faren.llm.redaction import REDACTED_TOKEN, SecretRedactionRegistry
from faren.radar.models import GraduationState, HealthState
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxRequest,
    SandboxRunResult,
)
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sandbox.dispatcher import DispatchingSandboxRunner
from faren.sources.builtin_extractors import (
    FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID,
    build_fixture_announcements_spec,
    create_default_builtin_registry,
)
from faren.sources.locks import SourceLockRegistry
from faren.sources.models import (
    BuiltinExtractorRef,
    ExtractorCode,
    FetchPlan,
    FetchTier,
    Learning,
    SnapshotBundle,
    SourceSpec,
    UrlTemplatePagination,
)
from faren.sources.spec_manager import (
    DRY_RUN_MAX_PREVIEW_RECORDS,
    DRY_RUN_STDERR_MAX_CHARS,
    SNAPSHOT_PREVIEW_MAX_BYTES,
    ManualSpecEditRequest,
    SpecConflictError,
    SpecManager,
    SpecNotFoundError,
    SpecSandboxUnavailableError,
    SpecValidationError,
    get_source_usage_7d,
    get_workspace_usage,
    validate_fetch_plan_urls_static,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    AuditLogRepository,
    ExploreSessionRepository,
    ExploreSessionRow,
    HealthCanaryCheckRepository,
    HealthCanaryCheckRow,
    ProbationVerificationRepository,
    ProbationVerificationRow,
    RadarBriefRepository,
    RadarBriefRow,
    RadarRepository,
    RadarRow,
    RepairAttemptRepository,
    RepairAttemptRow,
    RunEventRepository,
    RunRepository,
    RunRow,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.storage.secrets import SecretStore
from faren.testing.local_runner import LocalTestRunner

_BASE_NOW: datetime = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)

_VALID_EXTRACTOR_V1: str = (
    "def extract(reader, log):\n"
    "    log('info', 'v1')\n"
    "    return [{'id': '1', 'title': 'Grant A', 'url': 'https://grants.example.org/1'}]\n"
)

_VALID_EXTRACTOR_V2: str = (
    "def extract(reader, log):\n"
    "    log('info', 'v2')\n"
    "    return [\n"
    "        {'id': '1', 'title': 'Grant A Updated', 'url': 'https://grants.example.org/1'},\n"
    "        {'id': '2', 'title': 'Grant B', 'url': 'https://grants.example.org/2'},\n"
    "    ]\n"
)


class _RecordingEventBus:
    def __init__(self) -> None:
        self.events: list[SSEEvent] = []

    def publish(self, event: SSEEvent) -> int:
        self.events.append(event)
        return 1


class _HookedSandboxRunner:
    """Custom async SandboxRunner allowing assertions on pinning, TOCTOU races, and failures."""

    def __init__(
        self,
        handler: Callable[[SandboxRequest], Awaitable[SandboxRunResult]],
    ) -> None:
        self._handler = handler
        self.requests: list[SandboxRequest] = []

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.requests.append(request)
        return await self._handler(request)


def _make_schema(*, title_label: str | None = None) -> RecordSchema:
    return RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True),
            FieldDef(
                name="title",
                type="str",
                required=True,
                track_changes=True,
                label=title_label,
            ),
            FieldDef(name="url", type="url", required=True, track_changes=False),
        ]
    )


def _make_code_spec(
    *,
    version: int = 1,
    seed_url: str = "https://grants.example.org/list",
    source_code: str = _VALID_EXTRACTOR_V1,
    schema: RecordSchema | None = None,
    record_key: list[str] | None = None,
    secret_header_refs: dict[str, str] | None = None,
    tier: FetchTier = "static_http",
    min_records: int = 1,
    summary: str = "Initial explorer spec",
    learnings: list[Learning] | None = None,
) -> SourceSpec:
    return SourceSpec(
        version=version,
        fetch_plan=FetchPlan(
            seed_urls=[seed_url],
            tier=tier,
            max_pages=1,
            secret_header_refs=secret_header_refs or {},
        ),
        record_schema=schema or _make_schema(),
        record_key=record_key or ["id"],
        expectations=Expectations(min_records=min_records, can_be_empty=False),
        extractor=ExtractorCode(source=source_code),
        learnings=learnings or [],
        author="explore" if version == 1 else "manual",
        summary=summary,
    )


def _seed_source(
    conn: sqlite3.Connection,
    *,
    source_id: str = "src_alpha",
    name: str = "Grants",
    spec: SourceSpec | None = None,
    graduation_state: GraduationState = "scripted",
    health_state: HealthState = "healthy",
    schema_locked: bool = True,
    probation_verified_runs: int = 0,
    consecutive_suspect_runs: int = 0,
    repair_attempts_for_incident: int = 0,
    radar_id: str | None = None,
    last_healthy_bundle_id: str | None = None,
    created_at: datetime = _BASE_NOW,
) -> tuple[SourceRow, SourceSpec | None]:
    seed_url = spec.fetch_plan.seed_urls[0] if spec is not None else "https://grants.example.org/"
    source = SourceRow(
        source_id=source_id,
        name=name,
        seed_url=seed_url,
        active_spec_version=spec.version if spec is not None else None,
        graduation_state=graduation_state,
        health_state=health_state,
        baseline_established=spec is not None,
        consecutive_suspect_runs=consecutive_suspect_runs,
        schema_locked=schema_locked,
        probation_verified_runs=probation_verified_runs,
        probation_required_runs=2,
        last_healthy_bundle_id=last_healthy_bundle_id,
        radar_id=radar_id,
        repair_attempts_for_incident=repair_attempts_for_incident,
        created_at=created_at,
        updated_at=created_at,
    )
    SourceRepository.insert(conn, source)
    if spec is not None:
        SourceSpecRepository.insert(conn, source_id, spec, created_at=created_at)
    return source, spec


def _save_snapshot_in_db(
    conn: sqlite3.Connection,
    store: SnapshotStore,
    *,
    source_id: str,
    body: bytes,
    url: str = "https://grants.example.org/list",
    content_type: str = "text/html; charset=utf-8",
    fetched_at: datetime = _BASE_NOW,
    bundle_id: str | None = None,
    xhrs: tuple[FetchedXHR, ...] = (),
) -> SnapshotBundle:
    doc = FetchedDocument(
        url=url,
        status_code=200,
        content_type=content_type,
        raw_bytes=body,
        sha256=hashlib.sha256(body).hexdigest(),
        captured_xhr=xhrs,
    )
    bundle = store.save_bundle(source_id, [doc], fetched_at=fetched_at, bundle_id=bundle_id)
    SnapshotRepository.insert(conn, bundle)
    return bundle


async def _make_env(
    tmp_path: Path,
    *,
    sandbox: Any = None,
    policy: FetchPolicy | None = None,
    secrets_registry: SecretRedactionRegistry | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> tuple[
    Database,
    SnapshotStore,
    SourceLockRegistry,
    _RecordingEventBus,
    SecretRedactionRegistry,
    SpecManager,
]:
    db = Database(tmp_path / "faren.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    locks = SourceLockRegistry()
    bus = _RecordingEventBus()
    reg = secrets_registry if secrets_registry is not None else SecretRedactionRegistry()
    resolved_policy = policy if policy is not None else FetchPolicy()

    if sandbox is None:
        local = LocalTestRunner(
            {
                _VALID_EXTRACTOR_V1: lambda _reader, _log: [
                    {"id": "1", "title": "Grant A", "url": "https://grants.example.org/1"}
                ],
                _VALID_EXTRACTOR_V2: lambda _reader, _log: [
                    {"id": "1", "title": "Grant A Updated", "url": "https://grants.example.org/1"},
                    {"id": "2", "title": "Grant B", "url": "https://grants.example.org/2"},
                ],
            },
            reader_factory=store.open_reader,
        )
        builtin = BuiltinExtractorRunner(
            create_default_builtin_registry(),
            reader_factory=store.open_reader,
        )
        sandbox = DispatchingSandboxRunner(builtin_runner=builtin, code_runner=local)

    manager = SpecManager(
        db=db,
        snapshot_store=store,
        sandbox=sandbox,
        policy=resolved_policy,
        source_locks=locks,
        event_bus=bus,
        secrets_provider=reg.snapshot,
        now_fn=now_fn or (lambda: _BASE_NOW + timedelta(minutes=5)),
    )
    return db, store, locks, bus, reg, manager


# ---------------------------------------------------------------------------
# 1. Spec listing, detail, and diff
# ---------------------------------------------------------------------------


async def test_list_get_and_diff_specs(tmp_path: Path) -> None:
    db, _store, _locks, _bus, reg, manager = await _make_env(tmp_path)
    reg.add_one("SUPER_SECRET_DIFF_TOKEN_999")
    try:
        v1 = _make_code_spec(
            version=1,
            source_code=_VALID_EXTRACTOR_V1,
            min_records=1,
            learnings=[Learning(id="l1", note="Initial layout")],
        )
        v2 = _make_code_spec(
            version=2,
            seed_url="https://grants.example.org/v2",
            source_code=_VALID_EXTRACTOR_V2 + "# SUPER_SECRET_DIFF_TOKEN_999\n",
            min_records=2,
            learnings=[
                Learning(id="l1", note="Initial layout"),
                Learning(id="l2", note="Added second row"),
            ],
            summary="Manual update",
        )

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_source(conn, source_id="src_1", spec=v1)
            SourceSpecRepository.insert(
                conn, "src_1", v2, created_at=_BASE_NOW + timedelta(minutes=1)
            )

        await db.run(_seed)

        listed = await manager.list_specs("src_1")
        assert [row.version for row in listed] == [1, 2]

        fetched_v2 = await manager.get_spec("src_1", 2)
        assert fetched_v2.version == 2
        assert fetched_v2.spec.summary == "Manual update"

        diff = await manager.diff_specs("src_1", from_version=1, to_version=2)
        assert diff.source_id == "src_1"
        assert diff.from_version == 1
        assert diff.to_version == 2
        assert "--- v1/extractor.py" in diff.extractor_unified_diff
        assert "+++ v2/extractor.py" in diff.extractor_unified_diff
        assert "+    log('info', 'v2')" in diff.extractor_unified_diff
        assert "SUPER_SECRET_DIFF_TOKEN_999" not in diff.extractor_unified_diff
        assert REDACTED_TOKEN in diff.extractor_unified_diff
        assert diff.fetch_plan_changed is True
        assert diff.fetch_plan_diff["before"]["seed_urls"] == ["https://grants.example.org/list"]
        assert diff.fetch_plan_diff["after"]["seed_urls"] == ["https://grants.example.org/v2"]
        assert diff.expectations_changed is True
        assert diff.expectations_diff["before"]["min_records"] == 1
        assert diff.expectations_diff["after"]["min_records"] == 2
        assert diff.schema_changed is False
        assert diff.learnings_changed is True

        same_diff = await manager.diff_specs("src_1", from_version=1, to_version=1)
        assert same_diff.extractor_unified_diff == ""
        assert same_diff.fetch_plan_changed is False
        assert same_diff.fetch_plan_diff == {}
        assert same_diff.expectations_changed is False
        assert same_diff.expectations_diff == {}

        with pytest.raises(SpecNotFoundError):
            await manager.list_specs("missing_src")
        with pytest.raises(SpecNotFoundError):
            await manager.get_spec("src_1", 99)
        with pytest.raises(SpecNotFoundError):
            await manager.get_spec("src_1", 0)
        with pytest.raises(SpecNotFoundError):
            await manager.diff_specs("src_1", from_version=1, to_version=99)
    finally:
        await db.close()


async def test_diff_specs_builtin_to_code(tmp_path: Path) -> None:
    db, _store, _locks, _bus, _reg, manager = await _make_env(tmp_path)
    try:
        builtin_v1 = build_fixture_announcements_spec("https://grants.example.org/list")
        code_v2 = SourceSpec(
            version=2,
            fetch_plan=builtin_v1.fetch_plan,
            record_schema=builtin_v1.record_schema,
            record_key=builtin_v1.record_key,
            expectations=builtin_v1.expectations,
            extractor=ExtractorCode(source=_VALID_EXTRACTOR_V1),
            author="manual",
            summary="Switched to custom code",
        )

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_source(conn, source_id="src_b", spec=builtin_v1)
            SourceSpecRepository.insert(
                conn, "src_b", code_v2, created_at=_BASE_NOW + timedelta(minutes=1)
            )

        await db.run(_seed)

        diff = await manager.diff_specs("src_b", from_version=1, to_version=2)
        assert f"-# builtin:{FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID}" in diff.extractor_unified_diff
        assert "+def extract(reader, log):" in diff.extractor_unified_diff
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# 2. Bounded Safe Snapshot Preview (m5)
# ---------------------------------------------------------------------------


async def test_preview_snapshot_text_xhr_truncation_and_redact_before_truncate(
    tmp_path: Path,
) -> None:
    db, store, _locks, _bus, reg, manager = await _make_env(tmp_path)
    secret_tok = "LIVE_DB_SECRET_BOUNDARY_VALUE_XYZ123"
    reg.add_one(secret_tok)
    try:
        # Place secret straddling the exact 32,768-byte cutoff and include multibyte UTF-8 chars.
        prefix = "Ş" * 16_380  # 32,760 UTF-8 bytes
        html_body = (prefix + secret_tok + " Cookie: session=abc999 tail_data").encode("utf-8")
        xhr_payload = (
            f'{{"token": "{secret_tok}", "Authorization": "Bearer secret_bearer_42", "ok": true}}'
        ).encode()
        xhr = FetchedXHR(
            url="https://grants.example.org/api/items",
            method="GET",
            status_code=200,
            content_type="application/json; charset=utf-8",
            raw_bytes=xhr_payload,
            body_sha256=hashlib.sha256(xhr_payload).hexdigest(),
        )

        def _seed(conn: sqlite3.Connection) -> tuple[str, str]:
            _seed_source(conn, source_id="src_a", spec=_make_code_spec())
            _seed_source(conn, source_id="src_b", spec=_make_code_spec())
            b_a = _save_snapshot_in_db(conn, store, source_id="src_a", body=html_body, xhrs=(xhr,))
            b_b = _save_snapshot_in_db(conn, store, source_id="src_b", body=b"<p>other</p>")
            return b_a.bundle_id, b_b.bundle_id

        bundle_a, bundle_b = await db.run(_seed)

        # Document preview: truncated cleanly on UTF-8 boundary, ZERO secret fragment leaked!
        preview = await manager.preview_snapshot("src_a", bundle_a, doc_index=0)
        assert preview.bundle_id == bundle_a
        assert preview.source_id == "src_a"
        assert preview.doc_index == 0
        assert preview.xhr_index is None
        assert preview.is_pdf is False
        assert preview.truncated is True
        assert preview.size_bytes == len(html_body)
        assert len(preview.preview_text.encode("utf-8")) <= SNAPSHOT_PREVIEW_MAX_BYTES
        assert secret_tok not in preview.preview_text
        assert secret_tok[:8] not in preview.preview_text
        assert REDACTED_TOKEN[:8] in preview.preview_text

        # Captured XHR preview: redacted cleanly.
        xhr_preview = await manager.preview_snapshot("src_a", bundle_a, doc_index=0, xhr_index=0)
        assert xhr_preview.xhr_index == 0
        assert xhr_preview.url == "https://grants.example.org/api/items"
        assert xhr_preview.is_pdf is False
        assert xhr_preview.truncated is False
        assert secret_tok not in xhr_preview.preview_text
        assert "secret_bearer_42" not in xhr_preview.preview_text
        assert REDACTED_TOKEN in xhr_preview.preview_text

        # Ephemeral pin released after preview.
        assert store.ephemeral_pinned_bundle_ids() == frozenset()

        # Cross-source snapshot ownership -> 404!
        with pytest.raises(SpecNotFoundError):
            await manager.preview_snapshot("src_a", bundle_b)
        with pytest.raises(SpecNotFoundError):
            await manager.preview_snapshot("src_a", "../escape")
        with pytest.raises(SpecNotFoundError):
            await manager.preview_snapshot("unknown_src", bundle_a)

        # Out-of-range indices -> 422!
        with pytest.raises(SpecValidationError):
            await manager.preview_snapshot("src_a", bundle_a, doc_index=1)
        with pytest.raises(SpecValidationError):
            await manager.preview_snapshot("src_a", bundle_a, doc_index=-1)
        with pytest.raises(SpecValidationError):
            await manager.preview_snapshot("src_a", bundle_a, doc_index=0, xhr_index=5)
        with pytest.raises(SpecValidationError):
            await manager.preview_snapshot("src_a", bundle_a, doc_index=True)
    finally:
        await db.close()


async def test_preview_snapshot_pdf_magic_and_metadata_zero_host_parsing(tmp_path: Path) -> None:
    db, store, _locks, _bus, _reg, manager = await _make_env(tmp_path)
    try:
        pdf_bytes = b"\x00\x00%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n"
        xhr_pdf = FetchedXHR(
            url="https://grants.example.org/api/download",
            method="GET",
            status_code=200,
            content_type="application/octet-stream",
            raw_bytes=pdf_bytes,
            body_sha256=hashlib.sha256(pdf_bytes).hexdigest(),
        )

        def _seed(conn: sqlite3.Connection) -> tuple[str, str, str]:
            _seed_source(conn, source_id="src_pdf", spec=_make_code_spec())
            # 1) Spoofed content-type text/html with PDF magic bytes (caught by is_pdf_magic!).
            b_magic = _save_snapshot_in_db(
                conn,
                store,
                source_id="src_pdf",
                body=pdf_bytes,
                url="https://grants.example.org/disguised",
                content_type="text/html; charset=utf-8",
                xhrs=(xhr_pdf,),
            )
            # 2) Explicit application/pdf content-type without magic bytes.
            b_ct = _save_snapshot_in_db(
                conn,
                store,
                source_id="src_pdf",
                body=b"binary-content",
                url="https://grants.example.org/report",
                content_type="application/pdf",
            )
            # 3) .pdf URL extension.
            b_ext = _save_snapshot_in_db(
                conn,
                store,
                source_id="src_pdf",
                body=b"binary-content",
                url="https://grants.example.org/files/call.PDF",
                content_type="application/octet-stream",
            )
            return b_magic.bundle_id, b_ct.bundle_id, b_ext.bundle_id

        b_magic, b_ct, b_ext = await db.run(_seed)

        for bid in (b_magic, b_ct, b_ext):
            res = await manager.preview_snapshot("src_pdf", bid)
            assert res.is_pdf is True
            assert res.truncated is False
            assert res.preview_text == ""
            assert res.size_bytes > 0

        xhr_res = await manager.preview_snapshot("src_pdf", b_magic, doc_index=0, xhr_index=0)
        assert xhr_res.is_pdf is True
        assert xhr_res.truncated is False
        assert xhr_res.preview_text == ""
    finally:
        await db.close()


async def test_preview_snapshot_pins_bundle_during_disk_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, store, _locks, _bus, _reg, manager = await _make_env(tmp_path)
    try:

        def _seed(conn: sqlite3.Connection) -> str:
            _seed_source(conn, source_id="src_pin", spec=_make_code_spec())
            b = _save_snapshot_in_db(conn, store, source_id="src_pin", body=b"<h1>ok</h1>")
            return b.bundle_id

        bundle_id = await db.run(_seed)
        observed_pins: list[frozenset[str]] = []
        orig_open = store.open_reader

        def _spy_open(bundle: SnapshotBundle) -> Any:
            observed_pins.append(store.ephemeral_pinned_bundle_ids())
            return orig_open(bundle)

        monkeypatch.setattr(store, "open_reader", _spy_open)

        res = await manager.preview_snapshot("src_pin", bundle_id)
        assert res.preview_text == "<h1>ok</h1>"
        assert observed_pins == [frozenset({bundle_id})]
        assert store.ephemeral_pinned_bundle_ids() == frozenset()
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# 3. Unlocked Dry-Run Manual Edit
# ---------------------------------------------------------------------------


async def test_dry_run_unlocked_redacted_and_never_writes_db(tmp_path: Path) -> None:
    secret_val = "DRY_RUN_SECRET_LEAK_777"
    reg = SecretRedactionRegistry([secret_val])
    observed_pins: list[frozenset[str]] = []
    store_ref: list[SnapshotStore] = []

    async def _handler(req: SandboxRequest) -> SandboxRunResult:
        observed_pins.append(store_ref[0].ephemeral_pinned_bundle_ids())
        rows = [
            {
                "id": f"rec-{i}",
                "title": f"Row {i} {secret_val}",
                "url": f"https://grants.example.org/{i}",
            }
            for i in range(DRY_RUN_MAX_PREVIEW_RECORDS + 5)
        ]
        stderr = ("x" * 3000) + f" Bearer {secret_val} Cookie: sid=xyz"
        return SandboxRunResult(
            status="ok",
            records=rows,
            logs=[],
            exit_code=0,
            oom_killed=False,
            duration_s=0.125,
            stderr_tail=stderr,
        )

    db, store, locks, bus, _reg, manager = await _make_env(
        tmp_path,
        sandbox=_HookedSandboxRunner(_handler),
        secrets_registry=reg,
    )
    store_ref.append(store)
    try:

        def _seed(conn: sqlite3.Connection) -> str:
            _seed_source(conn, source_id="src_dry", spec=_make_code_spec())
            b = _save_snapshot_in_db(conn, store, source_id="src_dry", body=b"<html></html>")
            return b.bundle_id

        bundle_id = await db.run(_seed)

        # Dry-run succeeds EVEN while the source lock is held (read-only unlocked).
        async with locks.get("src_dry"):
            outcome = await manager.dry_run_manual_spec(
                "src_dry",
                ManualSpecEditRequest(
                    extractor=ExtractorCode(source=_VALID_EXTRACTOR_V2),
                    summary="Testing new extractor",
                    dry_run=True,
                ),
            )

        assert outcome.ok is True
        assert outcome.bundle_id == bundle_id
        assert outcome.records_extracted == DRY_RUN_MAX_PREVIEW_RECORDS + 5
        assert len(outcome.preview_records) == DRY_RUN_MAX_PREVIEW_RECORDS
        assert all(secret_val not in r["title"] for r in outcome.preview_records)
        assert all(REDACTED_TOKEN in r["title"] for r in outcome.preview_records)
        assert len(outcome.stderr_tail) <= DRY_RUN_STDERR_MAX_CHARS
        assert secret_val not in outcome.stderr_tail
        assert "sid=xyz" not in outcome.stderr_tail
        assert outcome.duration_ms == 125.0
        assert observed_pins == [frozenset({bundle_id})]
        assert store.ephemeral_pinned_bundle_ids() == frozenset()

        # Verify zero DB writes and zero SSE events!
        specs = await manager.list_specs("src_dry")
        assert [s.version for s in specs] == [1]
        audits = await db.run(lambda c: AuditLogRepository.list_recent(c))
        assert audits == []
        events_page = await db.run(lambda c: RunEventRepository.list_for_source(c, "src_dry"))
        assert events_page.items == []
        assert bus.events == []
    finally:
        await db.close()


async def test_dry_run_error_outcomes_and_sandbox_unavailable(tmp_path: Path) -> None:
    mode: list[str] = ["extractor_error"]

    async def _handler(_req: SandboxRequest) -> SandboxRunResult:
        if mode[0] == "extractor_error":
            return SandboxRunResult(
                status="extractor_error",
                records=[],
                logs=[],
                exit_code=1,
                oom_killed=False,
                duration_s=0.05,
                stderr_tail="Traceback: KeyError('missing')",
            )
        if mode[0] == "schema_error":
            return SandboxRunResult(
                status="ok",
                records=[{"id": "1", "title": "Bad URL", "url": "/relative-path"}],
                logs=[],
                exit_code=0,
                oom_killed=False,
                duration_s=0.04,
                stderr_tail="",
            )
        if mode[0] == "unavailable_status":
            return SandboxRunResult(
                status="sandbox_unavailable",
                records=[],
                logs=[],
                exit_code=125,
                oom_killed=False,
                duration_s=0.01,
                stderr_tail="Cannot connect to Docker daemon",
            )
        raise SandboxConfigurationError("No code sandbox runner configured")

    db, store, _locks, _bus, _reg, manager = await _make_env(
        tmp_path,
        sandbox=_HookedSandboxRunner(_handler),
    )
    try:

        def _seed(conn: sqlite3.Connection) -> str:
            _seed_source(conn, source_id="src_err", spec=_make_code_spec())
            b = _save_snapshot_in_db(conn, store, source_id="src_err", body=b"<html></html>")
            return b.bundle_id

        await db.run(_seed)

        req = ManualSpecEditRequest(
            extractor=ExtractorCode(source=_VALID_EXTRACTOR_V2),
            summary="Check failures",
            dry_run=True,
        )

        out1 = await manager.dry_run_manual_spec("src_err", req)
        assert out1.ok is False
        assert out1.records_extracted == 0
        assert "extractor_error" in out1.validation_errors[0]
        assert "KeyError" in out1.stderr_tail

        mode[0] = "schema_error"
        out2 = await manager.dry_run_manual_spec("src_err", req)
        assert out2.ok is False
        assert any("url" in err.lower() for err in out2.validation_errors)

        mode[0] = "unavailable_status"
        with pytest.raises(SpecSandboxUnavailableError):
            await manager.dry_run_manual_spec("src_err", req)

        mode[0] = "config_error"
        with pytest.raises(SpecSandboxUnavailableError):
            await manager.dry_run_manual_spec("src_err", req)
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# 4. Manual Spec Save: Happy Path, Locks, States, Schema Lock, SSRF, AST, Builtin
# ---------------------------------------------------------------------------


async def test_save_manual_spec_happy_path_audit_run_events_and_sse(tmp_path: Path) -> None:
    secret_val = "SUMMARY_LEAK_SECRET_555"
    reg = SecretRedactionRegistry([secret_val])
    db, store, _locks, bus, _reg, manager = await _make_env(tmp_path, secrets_registry=reg)
    try:

        def _seed(conn: sqlite3.Connection) -> str:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_1",
                    name="Scholarships",
                    description="Track grants",
                    status="active",
                    created_at=_BASE_NOW,
                    updated_at=_BASE_NOW,
                ),
            )
            _seed_source(
                conn,
                source_id="src_1",
                spec=_make_code_spec(),
                graduation_state="scripted",
                health_state="healthy",
                radar_id="rad_1",
            )
            b = _save_snapshot_in_db(conn, store, source_id="src_1", body=b"<html></html>")
            return b.bundle_id

        bundle_id = await db.run(_seed)

        new_plan = FetchPlan(
            seed_urls=["https://grants.example.org/new-feed"],
            tier="static_http",
            max_pages=2,
        )
        outcome = await manager.save_manual_spec(
            "src_1",
            ManualSpecEditRequest(
                fetch_plan=new_plan,
                extractor=ExtractorCode(source=_VALID_EXTRACTOR_V2),
                summary=f"Manual edit with {secret_val}",
            ),
        )

        assert outcome.spec_row.version == 2
        assert outcome.spec_row.spec.author == "manual"
        assert outcome.source.active_spec_version == 2
        assert outcome.source.seed_url == "https://grants.example.org/new-feed"
        assert outcome.source.health_state == "healthy"
        assert outcome.source.graduation_state == "scripted"
        assert outcome.source.consecutive_suspect_runs == 0
        assert outcome.source.repair_attempts_for_incident == 0
        assert outcome.dry_run is not None
        assert outcome.dry_run.ok is True
        assert outcome.dry_run.bundle_id == bundle_id
        assert outcome.dry_run.records_extracted == 2

        # Audit log written & redacted inside tx.
        audits = await db.run(lambda c: AuditLogRepository.list_recent(c, resource_id="src_1"))
        assert len(audits) == 1
        assert audits[0].actor == "user"
        assert audits[0].action == "spec.edited"
        assert audits[0].detail["from_version"] == 1
        assert audits[0].detail["to_version"] == 2
        assert secret_val not in str(audits[0].detail)

        # Persisted run_events row matches published SSE SpecUpdatedEvent ULID event_id!
        events_page = await db.run(lambda c: RunEventRepository.list_for_source(c, "src_1"))
        assert len(events_page.items) == 1
        assert len(bus.events) == 1
        sse_event = bus.events[0]
        assert isinstance(sse_event, SpecUpdatedEvent)
        assert sse_event.event_id == events_page.items[0].event_id
        assert sse_event.radar_id == "rad_1"
        assert sse_event.payload.from_version == 1
        assert sse_event.payload.to_version == 2
        assert sse_event.payload.author == "manual"
        assert sse_event.payload.rolled_back_to_version is None
        assert secret_val not in sse_event.payload.summary
        assert secret_val not in str(events_page.items[0].payload)
    finally:
        await db.close()


async def test_save_manual_spec_rejects_dry_run_flag_true(tmp_path: Path) -> None:
    db, _store, _locks, _bus, _reg, manager = await _make_env(tmp_path)
    try:
        await db.run(lambda c: _seed_source(c, source_id="src_1", spec=_make_code_spec()))
        with pytest.raises(SpecValidationError):
            await manager.save_manual_spec(
                "src_1",
                ManualSpecEditRequest(summary="Should not save", dry_run=True),
            )
    finally:
        await db.close()


async def test_save_manual_spec_non_blocking_lock_and_state_conflicts(tmp_path: Path) -> None:
    db, store, locks, _bus, _reg, manager = await _make_env(tmp_path)
    try:

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_source(conn, source_id="src_busy", spec=_make_code_spec())
            _seed_source(
                conn,
                source_id="src_exploring",
                spec=_make_code_spec(),
                graduation_state="exploring",
            )
            _seed_source(
                conn,
                source_id="src_repairing",
                spec=_make_code_spec(),
                health_state="repairing",
            )
            _seed_source(
                conn,
                source_id="src_drift",
                spec=_make_code_spec(),
                health_state="confirmed_drift",
            )
            _seed_source(conn, source_id="src_run_active", spec=_make_code_spec())
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_active_1",
                    source_id="src_run_active",
                    spec_version=1,
                    status="running",
                    started_at=_BASE_NOW,
                ),
            )
            _seed_source(conn, source_id="src_repair_active", spec=_make_code_spec())
            RepairAttemptRepository.insert(
                conn,
                RepairAttemptRow(
                    attempt_id="rep_active_1",
                    source_id="src_repair_active",
                    from_spec_version=1,
                    trigger_reason="extract_error",
                    attempt_number=1,
                    status="running",
                    started_at=_BASE_NOW,
                ),
            )
            _seed_source(conn, source_id="src_nospec", spec=None, graduation_state="probation")
            _save_snapshot_in_db(conn, store, source_id="src_busy", body=b"<html></html>")

        await db.run(_seed)

        req = ManualSpecEditRequest(summary="Attempt edit")

        # Non-blocking lock check fails fast with 409 without blocking!
        async with locks.get("src_busy"):
            with pytest.raises(SpecConflictError, match="busy"):
                await asyncio.wait_for(manager.save_manual_spec("src_busy", req), timeout=0.5)

        for blocked_id in (
            "src_exploring",
            "src_repairing",
            "src_drift",
            "src_run_active",
            "src_repair_active",
            "src_nospec",
        ):
            with pytest.raises(SpecConflictError):
                await manager.save_manual_spec(blocked_id, req)
    finally:
        await db.close()


async def test_schema_lock_enforced_and_label_only_allowed(tmp_path: Path) -> None:
    db, store, _locks, _bus, _reg, manager = await _make_env(tmp_path)
    try:

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_source(conn, source_id="src_locked", spec=_make_code_spec(), schema_locked=True)
            _seed_source(
                conn, source_id="src_unlocked", spec=_make_code_spec(), schema_locked=False
            )
            _save_snapshot_in_db(conn, store, source_id="src_locked", body=b"<html></html>")
            _save_snapshot_in_db(conn, store, source_id="src_unlocked", body=b"<html></html>")

        await db.run(_seed)

        # Changing schema fields when schema_locked=True -> 409!
        mutated_schema = RecordSchema(
            fields=[
                FieldDef(name="id", type="str", required=True),
                FieldDef(name="title", type="str", required=True),
                FieldDef(name="url", type="url", required=True),
                FieldDef(name="extra", type="str", required=False),
            ]
        )
        with pytest.raises(SpecConflictError, match="schema_locked"):
            await manager.save_manual_spec(
                "src_locked",
                ManualSpecEditRequest(record_schema=mutated_schema, summary="Add field"),
            )

        # Changing record_key when schema_locked=True -> 409!
        with pytest.raises(SpecConflictError, match="schema_locked"):
            await manager.save_manual_spec(
                "src_locked",
                ManualSpecEditRequest(record_key=["id", "title"], summary="Change key"),
            )

        # Changing ONLY presentational label when schema_locked=True -> ALLOWED (C11)!
        relabeled = _make_schema(title_label="Grant Title")
        outcome = await manager.save_manual_spec(
            "src_locked",
            ManualSpecEditRequest(record_schema=relabeled, summary="Relabel column"),
        )
        assert outcome.spec_row.version == 2
        assert outcome.spec_row.spec.record_schema.field_map()["title"].label == "Grant Title"

        # Unlocked source CAN add optional field.
        unlocked_outcome = await manager.save_manual_spec(
            "src_unlocked",
            ManualSpecEditRequest(record_schema=mutated_schema, summary="Extend unlocked schema"),
        )
        assert unlocked_outcome.spec_row.version == 2
        assert "extra" in unlocked_outcome.spec_row.spec.record_schema.field_map()
    finally:
        await db.close()


async def test_ssrf_static_prevalidation_and_dev_loopback_allow(tmp_path: Path) -> None:
    policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", 8765), ("::1", 8766)}))

    blocked_plans = [
        FetchPlan(seed_urls=["http://169.254.169.254/latest/meta-data/"]),
        FetchPlan(seed_urls=["http://10.0.0.1/internal"]),
        FetchPlan(seed_urls=["http://127.0.0.1:9999/wrong-port"]),
        FetchPlan(seed_urls=["http://127.1/shorthand"]),
        FetchPlan(seed_urls=["http://2130706433/decimal-ip"]),
        FetchPlan(seed_urls=["http://localhost:8765/hostname-blocked"]),
        FetchPlan(seed_urls=["https://user:pass@grants.example.org/auth"]),
        FetchPlan(seed_urls=["http://[::ffff:127.0.0.1]:8765/mapped"]),
        FetchPlan(seed_urls=["http://[fe80::1]/link-local"]),
        FetchPlan(
            seed_urls=["https://grants.example.org/list"],
            pagination=UrlTemplatePagination(
                template="http://192.168.1.5/page/{page}",
                start_page=1,
                end_page=3,
            ),
        ),
    ]
    for plan in blocked_plans:
        errors = validate_fetch_plan_urls_static(plan, policy=policy)
        assert errors, f"Expected SSRF static rejection for {plan}"

    allowed_plans = [
        FetchPlan(seed_urls=["https://grants.example.org/list"]),
        FetchPlan(seed_urls=["http://127.0.0.1:8765/fixture"]),
        FetchPlan(seed_urls=["http://[::1]:8766/fixture"]),
    ]
    for plan in allowed_plans:
        assert validate_fetch_plan_urls_static(plan, policy=policy) == []

    # Verify save_manual_spec rejects SSRF plan with 422 before touching DB.
    db, _store, _locks, _bus, _reg, manager = await _make_env(tmp_path, policy=policy)
    try:
        await db.run(lambda c: _seed_source(c, source_id="src_ssrf", spec=_make_code_spec()))
        with pytest.raises(SpecValidationError) as exc_info:
            await manager.save_manual_spec(
                "src_ssrf",
                ManualSpecEditRequest(
                    fetch_plan=FetchPlan(seed_urls=["http://169.254.169.254/latest"]),
                    summary="Try metadata SSRF",
                ),
            )
        assert exc_info.value.errors
        assert len(await manager.list_specs("src_ssrf")) == 1
    finally:
        await db.close()


async def test_ast_validation_and_mandatory_dry_run_for_code_changes(tmp_path: Path) -> None:
    db, store, _locks, bus, _reg, manager = await _make_env(tmp_path)
    try:
        await db.run(lambda c: _seed_source(c, source_id="src_code", spec=_make_code_spec()))

        # Invalid syntax -> 422.
        with pytest.raises(SpecValidationError):
            await manager.save_manual_spec(
                "src_code",
                ManualSpecEditRequest(
                    extractor=ExtractorCode(source="def extract(reader, log):\n    return [\n"),
                    summary="Syntax error",
                ),
            )

        # Async extract or wrong arity -> 422.
        with pytest.raises(SpecValidationError):
            await manager.save_manual_spec(
                "src_code",
                ManualSpecEditRequest(
                    extractor=ExtractorCode(source="async def extract(reader, log): return []\n"),
                    summary="Async extract",
                ),
            )

        # Valid modified ExtractorCode with ZERO snapshots -> 422!
        with pytest.raises(SpecValidationError, match="no snapshot bundle"):
            await manager.save_manual_spec(
                "src_code",
                ManualSpecEditRequest(
                    extractor=ExtractorCode(source=_VALID_EXTRACTOR_V2),
                    summary="No snapshots yet",
                ),
            )

        # FetchPlan-only edit (extractor byte-identical, tier switched static_http -> browser)
        # with ZERO snapshots -> PERMITTED cleanly without dry-run (C5)!
        tier_outcome = await manager.save_manual_spec(
            "src_code",
            ManualSpecEditRequest(
                fetch_plan=FetchPlan(
                    seed_urls=["https://grants.example.org/spa"],
                    tier="browser",
                    max_pages=1,
                ),
                summary="Switch tier to browser",
            ),
        )
        assert tier_outcome.spec_row.version == 2
        assert tier_outcome.spec_row.spec.fetch_plan.tier == "browser"
        assert tier_outcome.dry_run is None

        # BuiltinExtractorRef source editing fetch_plan/expectations with ZERO snapshots -> OK!
        builtin_spec = build_fixture_announcements_spec("https://grants.example.org/list")
        await db.run(lambda c: _seed_source(c, source_id="src_builtin", spec=builtin_spec))

        builtin_edit = await manager.save_manual_spec(
            "src_builtin",
            ManualSpecEditRequest(
                expectations=Expectations(min_records=3, can_be_empty=False),
                summary="Raise min_records on builtin",
            ),
        )
        assert builtin_edit.spec_row.version == 2
        assert isinstance(builtin_edit.spec_row.spec.extractor, BuiltinExtractorRef)
        assert builtin_edit.dry_run is None

        # Switching builtin -> code REQUIRES a snapshot dry-run (422 when 0 snapshots)!
        with pytest.raises(SpecValidationError, match="no snapshot bundle"):
            await manager.save_manual_spec(
                "src_builtin",
                ManualSpecEditRequest(
                    extractor=ExtractorCode(source=_VALID_EXTRACTOR_V2),
                    summary="Switch builtin to code without snapshot",
                ),
            )

        # Explicit snapshot_bundle_id on builtin source verifies ownership (404 on wrong source).
        other_bundle = await db.run(
            lambda c: _save_snapshot_in_db(c, store, source_id="src_code", body=b"<p>x</p>")
        )
        with pytest.raises(SpecNotFoundError):
            await manager.save_manual_spec(
                "src_builtin",
                ManualSpecEditRequest(
                    expectations=Expectations(min_records=2),
                    snapshot_bundle_id=other_bundle.bundle_id,
                    summary="Wrong source bundle",
                ),
            )
        assert len(bus.events) == 2
    finally:
        await db.close()


async def test_save_manual_spec_rejects_failed_dry_run_with_attached_outcome(
    tmp_path: Path,
) -> None:
    async def _fail_schema(_req: SandboxRequest) -> SandboxRunResult:
        return SandboxRunResult(
            status="ok",
            records=[{"id": "1", "title": "Missing url field"}],
            logs=[],
            exit_code=0,
            oom_killed=False,
            duration_s=0.02,
            stderr_tail="",
        )

    db, store, _locks, bus, _reg, manager = await _make_env(
        tmp_path,
        sandbox=_HookedSandboxRunner(_fail_schema),
    )
    try:

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_source(conn, source_id="src_fail", spec=_make_code_spec())
            _save_snapshot_in_db(conn, store, source_id="src_fail", body=b"<html></html>")

        await db.run(_seed)

        with pytest.raises(SpecValidationError) as exc_info:
            await manager.save_manual_spec(
                "src_fail",
                ManualSpecEditRequest(
                    extractor=ExtractorCode(source=_VALID_EXTRACTOR_V2),
                    summary="Broken extractor",
                ),
            )
        assert exc_info.value.dry_run_result is not None
        assert exc_info.value.dry_run_result.ok is False
        assert exc_info.value.errors
        assert len(await manager.list_specs("src_fail")) == 1
        assert bus.events == []
    finally:
        await db.close()


async def test_safe_health_and_graduation_transitions_on_edit_and_rollback(
    tmp_path: Path,
) -> None:
    db, store, _locks, _bus, _reg, manager = await _make_env(tmp_path)
    try:

        def _seed(conn: sqlite3.Connection) -> None:
            # 1) Unhealthy scripted source -> edit must go to health='probation', keep 'scripted'.
            _seed_source(
                conn,
                source_id="src_unhealthy",
                spec=_make_code_spec(),
                graduation_state="scripted",
                health_state="needs_attention",
                consecutive_suspect_runs=3,
                repair_attempts_for_incident=2,
            )
            _save_snapshot_in_db(conn, store, source_id="src_unhealthy", body=b"<html></html>")

            # 2) Probation source -> edit resets probation_verified_runs=0.
            _seed_source(
                conn,
                source_id="src_prob",
                spec=_make_code_spec(),
                graduation_state="probation",
                health_state="suspect",
                probation_verified_runs=1,
                consecutive_suspect_runs=2,
                repair_attempts_for_incident=1,
            )
            _save_snapshot_in_db(conn, store, source_id="src_prob", body=b"<html></html>")

        await db.run(_seed)

        res1 = await manager.save_manual_spec(
            "src_unhealthy",
            ManualSpecEditRequest(
                extractor=ExtractorCode(source=_VALID_EXTRACTOR_V2),
                summary="Fix broken selector",
            ),
        )
        assert res1.source.health_state == "probation"
        assert res1.source.is_stale is True
        assert res1.source.graduation_state == "scripted"
        assert res1.source.consecutive_suspect_runs == 0
        assert res1.source.repair_attempts_for_incident == 0

        res2 = await manager.save_manual_spec(
            "src_prob",
            ManualSpecEditRequest(
                extractor=ExtractorCode(source=_VALID_EXTRACTOR_V2),
                summary="Fix probation selector",
            ),
        )
        assert res2.source.health_state == "probation"
        assert res2.source.graduation_state == "probation"
        assert res2.source.probation_verified_runs == 0
        assert res2.source.consecutive_suspect_runs == 0
        assert res2.source.repair_attempts_for_incident == 0
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# 5. TOCTOU Closure During Save & Rollback (C5)
# ---------------------------------------------------------------------------


async def test_save_manual_spec_toctou_secret_deleted_during_sandbox_run(
    tmp_path: Path,
) -> None:
    db_holder: list[Database] = []
    secret_store = SecretStore(Fernet.generate_key())

    async def _delete_secret_mid_run(_req: SandboxRequest) -> SandboxRunResult:
        # Simulate concurrent DELETE /api/secrets/api_tok while sandbox is executing!
        await db_holder[0].run(lambda conn: secret_store.delete(conn, name="api_tok"))
        return SandboxRunResult(
            status="ok",
            records=[{"id": "1", "title": "Grant A", "url": "https://grants.example.org/1"}],
            logs=[],
            exit_code=0,
            oom_killed=False,
            duration_s=0.01,
            stderr_tail="",
        )

    db, store, _locks, bus, _reg, manager = await _make_env(
        tmp_path,
        sandbox=_HookedSandboxRunner(_delete_secret_mid_run),
    )
    db_holder.append(db)
    try:

        def _seed(conn: sqlite3.Connection) -> None:
            secret_store.create(
                conn,
                name="api_tok",
                kind="header",
                value="secret-value-123",
                allowed_domains=["grants.example.org"],
                now=_BASE_NOW,
            )
            _seed_source(conn, source_id="src_toctou", spec=_make_code_spec())
            _save_snapshot_in_db(conn, store, source_id="src_toctou", body=b"<html></html>")

        await db.run(_seed)

        with pytest.raises(SpecValidationError, match="does not exist"):
            await manager.save_manual_spec(
                "src_toctou",
                ManualSpecEditRequest(
                    fetch_plan=FetchPlan(
                        seed_urls=["https://grants.example.org/list"],
                        secret_header_refs={"Authorization": "api_tok"},
                    ),
                    extractor=ExtractorCode(source=_VALID_EXTRACTOR_V2),
                    summary="Bind api_tok",
                ),
            )

        # Zero spec inserted, zero audit log, zero SSE event!
        assert [row.version for row in await manager.list_specs("src_toctou")] == [1]
        assert await db.run(lambda c: AuditLogRepository.list_recent(c)) == []
        assert bus.events == []
    finally:
        await db.close()


async def test_save_manual_spec_toctou_state_changed_during_sandbox_run(
    tmp_path: Path,
) -> None:
    db_holder: list[Database] = []

    async def _start_repair_mid_run(_req: SandboxRequest) -> SandboxRunResult:
        def _mutate(conn: sqlite3.Connection) -> None:
            src = SourceRepository.get(conn, "src_race")
            if src is not None:
                SourceRepository.update(
                    conn,
                    src.model_copy(
                        update={
                            "health_state": "repairing",
                            "updated_at": _BASE_NOW + timedelta(seconds=10),
                        }
                    ),
                )

        await db_holder[0].run(_mutate)
        return SandboxRunResult(
            status="ok",
            records=[{"id": "1", "title": "Grant A", "url": "https://grants.example.org/1"}],
            logs=[],
            exit_code=0,
            oom_killed=False,
            duration_s=0.01,
            stderr_tail="",
        )

    db, store, _locks, bus, _reg, manager = await _make_env(
        tmp_path,
        sandbox=_HookedSandboxRunner(_start_repair_mid_run),
    )
    db_holder.append(db)
    try:

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_source(conn, source_id="src_race", spec=_make_code_spec())
            _save_snapshot_in_db(conn, store, source_id="src_race", body=b"<html></html>")

        await db.run(_seed)

        with pytest.raises(SpecConflictError, match="repairing"):
            await manager.save_manual_spec(
                "src_race",
                ManualSpecEditRequest(
                    extractor=ExtractorCode(source=_VALID_EXTRACTOR_V2),
                    summary="Concurrent repair race",
                ),
            )
        assert [row.version for row in await manager.list_specs("src_race")] == [1]
        assert bus.events == []
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# 6. Rollback Spec (S4 / C5)
# ---------------------------------------------------------------------------


async def test_rollback_spec_happy_path_and_guards(tmp_path: Path) -> None:
    db, _store, locks, bus, _reg, manager = await _make_env(tmp_path)
    secret_store = SecretStore(Fernet.generate_key())
    try:
        v1 = _make_code_spec(
            version=1,
            seed_url="https://grants.example.org/v1",
            source_code=_VALID_EXTRACTOR_V1,
        )
        v2 = _make_code_spec(
            version=2,
            seed_url="https://grants.example.org/v2",
            source_code=_VALID_EXTRACTOR_V2,
            summary="v2 edit",
        )

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_source(
                conn,
                source_id="src_rb",
                spec=v1,
                graduation_state="scripted",
                health_state="needs_attention",
                consecutive_suspect_runs=3,
                repair_attempts_for_incident=2,
            )
            SourceSpecRepository.insert(
                conn, "src_rb", v2, created_at=_BASE_NOW + timedelta(minutes=1)
            )
            src = SourceRepository.get(conn, "src_rb")
            if src is not None:
                SourceRepository.update(
                    conn,
                    src.model_copy(
                        update={
                            "active_spec_version": 2,
                            "seed_url": "https://grants.example.org/v2",
                        }
                    ),
                )

        await db.run(_seed)

        # Busy lock -> 409 immediately.
        async with locks.get("src_rb"):
            with pytest.raises(SpecConflictError, match="busy"):
                await manager.rollback_spec("src_rb", target_version=1)

        # Rolling back to already-active version -> 409.
        with pytest.raises(SpecConflictError, match="already active"):
            await manager.rollback_spec("src_rb", target_version=2)

        # Missing version -> 404.
        with pytest.raises(SpecNotFoundError):
            await manager.rollback_spec("src_rb", target_version=99)

        # Invalid version / blank summary -> 422.
        with pytest.raises(SpecValidationError):
            await manager.rollback_spec("src_rb", target_version=0)
        with pytest.raises(SpecValidationError):
            await manager.rollback_spec("src_rb", target_version=1, summary="   ")

        # Happy rollback v2 -> v1 creates append-only v3 (author='rollback').
        outcome = await manager.rollback_spec("src_rb", target_version=1)
        assert outcome.spec_row.version == 3
        assert outcome.spec_row.spec.author == "rollback"
        assert outcome.spec_row.spec.summary == "Rolled back to v1"
        assert outcome.spec_row.spec.extractor == v1.extractor
        assert outcome.source.active_spec_version == 3
        assert outcome.source.seed_url == "https://grants.example.org/v1"
        assert outcome.source.health_state == "probation"
        assert outcome.source.is_stale is True
        assert outcome.source.graduation_state == "scripted"
        assert outcome.source.consecutive_suspect_runs == 0
        assert outcome.source.repair_attempts_for_incident == 0
        assert outcome.dry_run is None

        # Append-only history preserved: v1, v2, v3 all exist!
        versions = [r.version for r in await manager.list_specs("src_rb")]
        assert versions == [1, 2, 3]

        # Audit log + run_events + SSE SpecUpdatedEvent with rolled_back_to_version=1.
        audits = await db.run(lambda c: AuditLogRepository.list_recent(c, resource_id="src_rb"))
        assert len(audits) == 1
        assert audits[0].action == "spec.rolled_back"
        assert audits[0].detail["rolled_back_to_version"] == 1

        events_page = await db.run(lambda c: RunEventRepository.list_for_source(c, "src_rb"))
        assert len(events_page.items) == 1
        assert len(bus.events) == 1
        evt = bus.events[0]
        assert isinstance(evt, SpecUpdatedEvent)
        assert evt.event_id == events_page.items[0].event_id
        assert evt.payload.author == "rollback"
        assert evt.payload.from_version == 2
        assert evt.payload.to_version == 3
        assert evt.payload.rolled_back_to_version == 1

        # Schema Lock mismatch on rollback -> 409!
        diff_schema_v1 = _make_code_spec(
            version=1,
            schema=RecordSchema(fields=[FieldDef(name="id", type="str", required=True)]),
        )
        new_schema_v2 = _make_code_spec(version=2, schema=_make_schema())

        def _seed_schema_rb(conn: sqlite3.Connection) -> None:
            _seed_source(
                conn,
                source_id="src_rb_lock",
                spec=diff_schema_v1,
                schema_locked=True,
                health_state="healthy",
            )
            SourceSpecRepository.insert(
                conn, "src_rb_lock", new_schema_v2, created_at=_BASE_NOW + timedelta(minutes=1)
            )
            s = SourceRepository.get(conn, "src_rb_lock")
            if s is not None:
                SourceRepository.update(conn, s.model_copy(update={"active_spec_version": 2}))

        await db.run(_seed_schema_rb)
        with pytest.raises(SpecConflictError, match="schema_locked"):
            await manager.rollback_spec("src_rb_lock", target_version=1)

        # Rollback referencing a deleted/narrowed secret -> 422 inside commit tx!
        sec_v1 = _make_code_spec(
            version=1,
            secret_header_refs={"Authorization": "old_secret"},
        )
        no_sec_v2 = _make_code_spec(version=2)

        def _seed_sec_rb(conn: sqlite3.Connection) -> None:
            secret_store.create(
                conn,
                name="old_secret",
                kind="header",
                value="val-1",
                allowed_domains=["other-domain.example.com"],
                now=_BASE_NOW,
            )
            _seed_source(conn, source_id="src_rb_sec", spec=sec_v1, health_state="healthy")
            SourceSpecRepository.insert(
                conn, "src_rb_sec", no_sec_v2, created_at=_BASE_NOW + timedelta(minutes=1)
            )
            s = SourceRepository.get(conn, "src_rb_sec")
            if s is not None:
                SourceRepository.update(conn, s.model_copy(update={"active_spec_version": 2}))

        await db.run(_seed_sec_rb)
        with pytest.raises(SpecValidationError, match="not authorized"):
            await manager.rollback_spec("src_rb_sec", target_version=1)
        assert [r.version for r in await manager.list_specs("src_rb_sec")] == [1, 2]
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# 7. Usage Aggregators (C6): Per-Source 7d & Workspace 7d/30d
# ---------------------------------------------------------------------------


async def test_get_source_usage_7d_aggregates_without_double_counting(tmp_path: Path) -> None:
    db, _store, _locks, _bus, _reg, manager = await _make_env(tmp_path)
    now = datetime(2026, 12, 11, 15, 0, 0, tzinfo=UTC)
    day_today = now
    day_2_ago = now - timedelta(days=2)
    day_6_ago = now - timedelta(days=6)
    day_7_ago = now - timedelta(days=7)  # Outside 7-day window!
    try:

        def _seed(conn: sqlite3.Connection) -> None:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_u",
                    name="Radar",
                    description="",
                    status="active",
                    created_at=day_7_ago,
                    updated_at=day_7_ago,
                ),
            )
            _seed_source(
                conn,
                source_id="src_u1",
                spec=_make_code_spec(),
                radar_id="rad_u",
                created_at=day_7_ago,
            )
            _seed_source(
                conn,
                source_id="src_u2",
                spec=_make_code_spec(),
                radar_id="rad_u",
                created_at=day_7_ago,
            )

            # runs for src_u1:
            # - 2 zero-LLM ok runs on today
            # - 1 LLM run (300 tokens, 2 calls; includes canary tokens!) on day_2_ago
            # - 1 fetch_error run (0 llm_calls, NOT status='ok') on today
            # - 1 old run on day_7_ago (excluded!)
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="r1",
                    source_id="src_u1",
                    spec_version=1,
                    status="ok",
                    started_at=day_today,
                    finished_at=day_today + timedelta(seconds=1),
                    duration_ms=1000.0,
                    llm_calls=0,
                    total_tokens=0,
                ),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="r2",
                    source_id="src_u1",
                    spec_version=1,
                    status="ok",
                    started_at=day_today + timedelta(minutes=1),
                    finished_at=day_today + timedelta(minutes=1, seconds=1),
                    duration_ms=1000.0,
                    llm_calls=0,
                    total_tokens=0,
                ),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="r3",
                    source_id="src_u1",
                    spec_version=1,
                    status="ok",
                    started_at=day_2_ago,
                    finished_at=day_2_ago + timedelta(seconds=2),
                    duration_ms=2000.0,
                    llm_calls=2,
                    total_tokens=300,
                ),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="r4",
                    source_id="src_u1",
                    spec_version=1,
                    status="fetch_error",
                    started_at=day_today + timedelta(minutes=2),
                    finished_at=day_today + timedelta(minutes=2, seconds=1),
                    duration_ms=500.0,
                    llm_calls=0,
                    total_tokens=0,
                ),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="r_old",
                    source_id="src_u1",
                    spec_version=1,
                    status="ok",
                    started_at=day_7_ago,
                    finished_at=day_7_ago + timedelta(seconds=1),
                    duration_ms=1000.0,
                    llm_calls=5,
                    total_tokens=9999,
                ),
            )
            # Other source run (must not bleed into src_u1).
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="r_other",
                    source_id="src_u2",
                    spec_version=1,
                    status="ok",
                    started_at=day_today,
                    finished_at=day_today + timedelta(seconds=1),
                    duration_ms=1000.0,
                    llm_calls=4,
                    total_tokens=4000,
                ),
            )

            # health_canary_checks & probation_verifications rows MUST NOT be double-counted!
            HealthCanaryCheckRepository.insert(
                conn,
                HealthCanaryCheckRow(
                    check_id="hc_1",
                    source_id="src_u1",
                    spec_version=1,
                    dom_fingerprint="fp1",
                    outcome="count_ok",
                    extracted_count=2,
                    estimated_count=2,
                    llm_calls=1,
                    total_tokens=150,
                    checked_at=day_2_ago,
                ),
            )
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_1",
                    source_id="src_u1",
                    spec_version=1,
                    run_id="r3",
                    record_set_fingerprint="rfp1",
                    outcome="verified",
                    overlap_score=1.0,
                    grounded_canary_count=3,
                    llm_calls=1,
                    total_tokens=150,
                    created_at=day_2_ago,
                ),
            )

            # explore_sessions on day_6_ago: 1200 tokens, 3 turns_used.
            ExploreSessionRepository.insert(
                conn,
                ExploreSessionRow(
                    session_id="exp_1",
                    source_id="src_u1",
                    state="approved",
                    seed_url="https://grants.example.org/list",
                    turns_used=3,
                    total_tokens=1200,
                    created_at=day_6_ago,
                    updated_at=day_6_ago,
                    finished_at=day_6_ago + timedelta(seconds=10),
                ),
            )

            # repair_attempts on day_today: 500 tokens, 2 llm_calls.
            RepairAttemptRepository.insert(
                conn,
                RepairAttemptRow(
                    attempt_id="rep_1",
                    source_id="src_u1",
                    from_spec_version=1,
                    trigger_reason="extract_error",
                    attempt_number=1,
                    status="failed",
                    llm_calls=2,
                    total_tokens=500,
                    started_at=day_today,
                    finished_at=day_today + timedelta(seconds=5),
                ),
            )

            # radar_briefs:
            # - per-source brief for src_u1 on day_today: 250 tokens, 1 llm_call
            # - multi-source brief (source_id=None, radar_id='rad_u'): MUST NOT bleed into src_u1!
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="br_1",
                    source_id="src_u1",
                    radar_id="rad_u",
                    headline="Updated grants",
                    summary="Summary",
                    llm_calls=1,
                    total_tokens=250,
                    status="ok",
                    created_at=day_today,
                ),
            )
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="br_multi",
                    source_id=None,
                    radar_id="rad_u",
                    headline="Combined radar brief",
                    summary="Combined",
                    llm_calls=1,
                    total_tokens=888,
                    status="ok",
                    created_at=day_today,
                ),
            )

        await db.run(_seed)

        summary = await db.run(lambda c: get_source_usage_7d(c, "src_u1", now=now))
        assert len(summary.days) == 7
        assert [d.day_utc for d in summary.days] == [
            "2026-12-05",
            "2026-12-06",
            "2026-12-07",
            "2026-12-08",
            "2026-12-09",
            "2026-12-10",
            "2026-12-11",
        ]
        by_day = {d.day_utc: d for d in summary.days}
        assert by_day["2026-12-05"].tokens == 1200  # explore_sessions
        assert by_day["2026-12-05"].llm_calls == 3
        assert by_day["2026-12-09"].tokens == 300  # runs ONLY (no canary double-count!)
        assert by_day["2026-12-09"].llm_calls == 2
        assert by_day["2026-12-11"].tokens == 750  # repair(500) + brief(250)
        assert by_day["2026-12-11"].llm_calls == 3  # repair(2) + brief(1)
        assert by_day["2026-12-06"].tokens == 0
        assert by_day["2026-12-06"].llm_calls == 0

        assert summary.total_tokens_7d == 1200 + 300 + 750
        assert summary.total_llm_calls_7d == 3 + 2 + 3
        assert summary.zero_llm_runs_7d == 2
        assert summary.llm_runs_7d == 1

        # SpecManager async wrapper checks 404 on unknown source.
        with pytest.raises(SpecNotFoundError):
            await manager.get_source_usage_7d("does_not_exist")
    finally:
        await db.close()


async def test_get_workspace_usage_7d_and_30d(tmp_path: Path) -> None:
    now = datetime(2026, 12, 11, 15, 0, 0, tzinfo=UTC)
    db, _store, _locks, _bus, _reg, manager = await _make_env(tmp_path, now_fn=lambda: now)
    try:

        def _insert_ledger(
            conn: sqlite3.Connection,
            *,
            res_id: str,
            scope: str,
            budget_key: str,
            reserved: int,
            settled: int,
            state: str,
            day_utc: str,
        ) -> None:
            conn.execute(
                """
                INSERT INTO llm_budget_ledger (
                    reservation_id, scope, budget_key, reserved_tokens, settled_tokens,
                    state, day_utc, created_at, settled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    res_id,
                    scope,
                    budget_key,
                    reserved,
                    settled,
                    state,
                    day_utc,
                    f"{day_utc}T10:00:00.000000Z",
                    f"{day_utc}T10:01:00.000000Z" if state != "reserved" else None,
                ),
            )

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_source(
                conn,
                source_id="src_w",
                spec=_make_code_spec(),
                created_at=now - timedelta(days=40),
            )
            # Global settled today (within 7d & 30d): 400 tokens
            _insert_ledger(
                conn,
                res_id="res_1",
                scope="global",
                budget_key="global",
                reserved=600,
                settled=400,
                state="settled",
                day_utc="2026-12-11",
            )
            # Duplicate source-scope row for same reservation (MUST be excluded!).
            _insert_ledger(
                conn,
                res_id="res_1",
                scope="source",
                budget_key="source:src_w",
                reserved=600,
                settled=400,
                state="settled",
                day_utc="2026-12-11",
            )
            # Global reserved today (counts reserved_tokens = 250).
            _insert_ledger(
                conn,
                res_id="res_2",
                scope="global",
                budget_key="global",
                reserved=250,
                settled=0,
                state="reserved",
                day_utc="2026-12-11",
            )
            # Global released today (MUST be excluded!).
            _insert_ledger(
                conn,
                res_id="res_3",
                scope="global",
                budget_key="global",
                reserved=500,
                settled=0,
                state="released",
                day_utc="2026-12-11",
            )
            # Global expired 15 days ago (within 30d, outside 7d): settled_tokens = 700.
            _insert_ledger(
                conn,
                res_id="res_4",
                scope="global",
                budget_key="global",
                reserved=700,
                settled=700,
                state="expired",
                day_utc="2026-11-26",
            )
            # Global settled 35 days ago (outside 30d -> excluded!).
            _insert_ledger(
                conn,
                res_id="res_5",
                scope="global",
                budget_key="global",
                reserved=900,
                settled=900,
                state="settled",
                day_utc="2026-11-06",
            )

            # Runs over last 30d: 3 zero-LLM ok runs, 1 LLM ok run, 1 in-flight running (excluded),
            # 1 old run 35d ago (excluded). Ratio = 3 / 4 = 0.75.
            for idx in range(3):
                ts = now - timedelta(days=idx)
                RunRepository.insert(
                    conn,
                    RunRow(
                        run_id=f"w_ok_{idx}",
                        source_id="src_w",
                        spec_version=1,
                        status="ok",
                        started_at=ts,
                        finished_at=ts + timedelta(seconds=1),
                        duration_ms=500.0,
                        llm_calls=0,
                        total_tokens=0,
                    ),
                )
            ts_llm = now - timedelta(days=10)
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="w_llm",
                    source_id="src_w",
                    spec_version=1,
                    status="ok",
                    started_at=ts_llm,
                    finished_at=ts_llm + timedelta(seconds=1),
                    duration_ms=500.0,
                    llm_calls=1,
                    total_tokens=400,
                ),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="w_running",
                    source_id="src_w",
                    spec_version=1,
                    status="running",
                    started_at=now,
                ),
            )
            ts_old = now - timedelta(days=35)
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="w_old",
                    source_id="src_w",
                    spec_version=1,
                    status="ok",
                    started_at=ts_old,
                    finished_at=ts_old + timedelta(seconds=1),
                    duration_ms=500.0,
                    llm_calls=0,
                    total_tokens=0,
                ),
            )

        await db.run(_seed)

        usage = await manager.get_workspace_usage()
        assert len(usage.days_7d) == 7
        assert usage.days_7d[-1].day_utc == "2026-12-11"
        assert usage.days_7d[-1].tokens == 650
        assert usage.days_7d[-1].llm_calls == 2
        assert usage.total_tokens_7d == 650
        assert usage.total_llm_calls_7d == 2
        assert usage.total_tokens_30d == 650 + 700
        assert usage.total_llm_calls_30d == 3
        assert usage.zero_llm_runs_30d == 3
        assert usage.total_runs_30d == 4
        assert usage.steady_state_zero_cost_ratio == pytest.approx(0.75)

        # Direct sync call on empty DB gives 0.0 ratio safely.
        empty_db = Database(tmp_path / "empty.db")
        await empty_db.initialize()
        try:
            empty_usage = await empty_db.run(lambda c: get_workspace_usage(c, now=now))
            assert empty_usage.total_tokens_30d == 0
            assert empty_usage.total_runs_30d == 0
            assert empty_usage.steady_state_zero_cost_ratio == 0.0
            assert len(empty_usage.days_7d) == 7
        finally:
            await empty_db.close()
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# 8. Input Model Validation & Strictness
# ---------------------------------------------------------------------------


def test_manual_spec_edit_request_validation() -> None:
    with pytest.raises(ValidationError):
        ManualSpecEditRequest(summary="   ")
    with pytest.raises(ValidationError):
        ManualSpecEditRequest(summary="x" * 501)
    with pytest.raises(ValidationError):
        ManualSpecEditRequest(summary="ok", snapshot_bundle_id="   ")
    with pytest.raises(ValidationError):
        ManualSpecEditRequest.model_validate({"summary": "ok", "extra_field": 1})
    assert new_ulid() != ""


async def test_builtin_explicit_snapshot_dry_run_and_unknown_builtin_id(tmp_path: Path) -> None:
    db, store, _locks, _bus, _reg, manager = await _make_env(tmp_path)
    valid_html = (
        b"<section id='announcements-list'>"
        b"<article class='announcement-card' data-id='a1'>"
        b"<h3 class='announcement-title'><a class='announcement-link' href='/a1'>Grant 1</a></h3>"
        b"<span class='announcement-deadline'>2026-12-31</span>"
        b"<span class='announcement-stipend'>1500</span>"
        b"</article></section>"
    )
    broken_html = b"<html><body><p>no list container</p></body></html>"
    try:

        def _seed(conn: sqlite3.Connection) -> tuple[str, str]:
            spec = build_fixture_announcements_spec("https://grants.example.org/list")
            _seed_source(conn, source_id="src_bi", spec=spec)
            b_ok = _save_snapshot_in_db(conn, store, source_id="src_bi", body=valid_html)
            b_bad = _save_snapshot_in_db(
                conn,
                store,
                source_id="src_bi",
                body=broken_html,
                fetched_at=_BASE_NOW + timedelta(seconds=5),
            )
            return b_ok.bundle_id, b_bad.bundle_id

        b_ok, b_bad = await db.run(_seed)

        # Explicit valid snapshot runs BuiltinExtractorRunner and attaches dry_run outcome!
        ok_outcome = await manager.save_manual_spec(
            "src_bi",
            ManualSpecEditRequest(
                expectations=Expectations(min_records=1, can_be_empty=False),
                snapshot_bundle_id=b_ok,
                summary="Verify builtin against explicit good snapshot",
            ),
        )
        assert ok_outcome.spec_row.version == 2
        assert ok_outcome.dry_run is not None
        assert ok_outcome.dry_run.ok is True
        assert ok_outcome.dry_run.records_extracted == 1

        # Explicit broken snapshot rejects with 422!
        with pytest.raises(SpecValidationError) as exc_bad:
            await manager.save_manual_spec(
                "src_bi",
                ManualSpecEditRequest(
                    expectations=Expectations(min_records=2, can_be_empty=False),
                    snapshot_bundle_id=b_bad,
                    summary="Should fail on broken snapshot",
                ),
            )
        assert exc_bad.value.dry_run_result is not None
        assert exc_bad.value.dry_run_result.ok is False

        # Switching to unknown builtin_id -> 422 SpecValidationError!
        with pytest.raises(SpecValidationError, match="Unknown built-in extractor"):
            await manager.save_manual_spec(
                "src_bi",
                ManualSpecEditRequest(
                    extractor=BuiltinExtractorRef(builtin_id="nonexistent_builtin_v9"),
                    snapshot_bundle_id=b_ok,
                    summary="Invalid builtin ref",
                ),
            )
    finally:
        await db.close()


async def test_preview_snapshot_missing_file_on_disk_returns_404(tmp_path: Path) -> None:
    db, store, _locks, _bus, _reg, manager = await _make_env(tmp_path)
    try:

        def _seed(conn: sqlite3.Connection) -> str:
            _seed_source(conn, source_id="src_disk", spec=_make_code_spec())
            b = _save_snapshot_in_db(conn, store, source_id="src_disk", body=b"<p>gone</p>")
            return b.bundle_id

        bundle_id = await db.run(_seed)
        store.delete_bundle_files("src_disk", bundle_id)

        with pytest.raises(SpecNotFoundError):
            await manager.preview_snapshot("src_disk", bundle_id)
        assert store.ephemeral_pinned_bundle_ids() == frozenset()
    finally:
        await db.close()


async def test_save_manual_spec_toctou_source_deleted_during_dry_run_returns_404(
    tmp_path: Path,
) -> None:
    db_holder: list[Database] = []

    async def _delete_source_mid_run(_req: SandboxRequest) -> SandboxRunResult:
        await db_holder[0].run(lambda conn: SourceRepository.delete(conn, "src_del"))
        return SandboxRunResult(
            status="ok",
            records=[{"id": "1", "title": "Grant A", "url": "https://grants.example.org/1"}],
            logs=[],
            exit_code=0,
            oom_killed=False,
            duration_s=0.01,
            stderr_tail="",
        )

    db, store, _locks, bus, _reg, manager = await _make_env(
        tmp_path,
        sandbox=_HookedSandboxRunner(_delete_source_mid_run),
    )
    db_holder.append(db)
    try:

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_source(conn, source_id="src_del", spec=_make_code_spec())
            _save_snapshot_in_db(conn, store, source_id="src_del", body=b"<html></html>")

        await db.run(_seed)

        with pytest.raises(SpecNotFoundError):
            await manager.save_manual_spec(
                "src_del",
                ManualSpecEditRequest(
                    extractor=ExtractorCode(source=_VALID_EXTRACTOR_V2),
                    summary="Deleted mid-run",
                ),
            )
        assert bus.events == []
    finally:
        await db.close()


async def test_usage_aggregators_normalize_non_utc_tz_aware_now(tmp_path: Path) -> None:
    db, _store, _locks, _bus, _reg, _manager = await _make_env(tmp_path)
    # 2026-12-12T01:00:00+03:00 == 2026-12-11T22:00:00Z -> UTC day is 2026-12-11.
    tz_plus_3 = timezone(timedelta(hours=3))
    now_istanbul = datetime(2026, 12, 12, 1, 0, 0, tzinfo=tz_plus_3)
    try:
        await db.run(lambda c: _seed_source(c, source_id="src_tz", spec=_make_code_spec()))
        src_usage = await db.run(lambda c: get_source_usage_7d(c, "src_tz", now=now_istanbul))
        ws_usage = await db.run(lambda c: get_workspace_usage(c, now=now_istanbul))
        assert src_usage.days[-1].day_utc == "2026-12-11"
        assert ws_usage.days_7d[-1].day_utc == "2026-12-11"

        # Naive datetime is rejected cleanly.
        naive_now = datetime(2026, 12, 11, 12, 0, 0)
        with pytest.raises(ValueError, match="timezone-aware"):
            await db.run(lambda c: get_source_usage_7d(c, "src_tz", now=naive_now))
        with pytest.raises(ValueError, match="timezone-aware"):
            await db.run(lambda c: get_workspace_usage(c, now=naive_now))
    finally:
        await db.close()


def test_spec_manager_contains_zero_production_asserts() -> None:
    spec_manager_path = (
        Path(__file__).resolve().parents[1] / "faren" / "sources" / "spec_manager.py"
    )
    tree = ast.parse(spec_manager_path.read_text(encoding="utf-8"))
    assert_nodes = [node for node in ast.walk(tree) if isinstance(node, ast.Assert)]
    assert assert_nodes == []
