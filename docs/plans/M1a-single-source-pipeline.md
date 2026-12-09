# Faren M1a — Single-Source LLM-Free Pipeline & Breakable Fixture Site Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Faren's end-to-end single-source, strictly LLM-free monitoring pipeline (`Fetch -> Snapshot -> Builtin Extract -> Deterministic Diff & Quarantine -> SQLite Persist -> Commit-Before-Publish SSE -> REST API`) and standalone local breakable fixture app, closing all M0 contract debts and passing L1 + L4 (`@pytest.mark.fixture`) with zero skipped tests.

**Architecture:** Close M0 contract debts and establish clean layering first (`faren/ids.py`, `faren/time.py`, `faren/events.py` so domain modules never import `faren.api`; `float`/`bool` key prohibition; `ExtractorSpec = BuiltinExtractorRef | ExtractorCode`; discriminated SSE union + cursor-paginated M1 DTOs; `db.py` cleanup). Build pure, zero-DB modules for default-deny SSRF validation, relative-path snapshot storage with orphan sweep & last-healthy protection, deterministic diff, mass-churn quarantine, and M1 health transitions; connect them in a crash-safe, single-transaction `SourceRunOrchestrator` publishing SSE invalidation events strictly after SQLite commits, verified end-to-end against a deterministic standalone fixture FastAPI server with zero mocks and a `ForbiddenLLM` guard.

**Tech Stack:** Python 3.12, `uv`, `ruff`, `mypy --strict` (`pydantic.mypy`), FastAPI, Uvicorn, Pydantic v2, SQLite WAL (`0002_core_tables.sql`), `httpx`, `beautifulsoup4` + `lxml`, `trustme` (dev TLS test), `pytest` + `pytest-asyncio` (zero-skip hook, `@pytest.mark.fixture`), TypeScript + `openapi-typescript` + Vitest.

**Spec:** `docs/spec/architecture.md` (Approved v1.3) · `docs/adr/001-docker-sandbox-transport.md` · `docs/adr/002-llm-router-patch-protocol.md`

## Global Constraints

- Python 3.12+, `uv`, `ruff check .`, `ruff format --check .`, `mypy --strict backend` must pass cleanly after every task.
- Zero skipped tests: `uv run pytest -m "not docker and not llm_live" -rs` enforces `0 skipped` via `backend/tests/conftest.py` (`--strict-markers`).
- Clean dependency layering: domain packages (`faren.ids`, `faren.time`, `faren.events`, `faren.records`, `faren.fetch`, `faren.sandbox`, `faren.sources`, `faren.storage`) MUST NEVER import `faren.api`.
- Zero LLM invocations in M1a: `faren.fetch`, `faren.records`, and `faren.sources` MUST NEVER import `openai` or `anthropic`; all L4 end-to-end runs execute with `ForbiddenLLM` injected (raising on any access).
- Zero host `exec()`/`eval()`/`compile()`/`importlib` on extractor code or DB strings; `BuiltinExtractorRunner` resolves only statically registered in-code callables via `BuiltinExtractorRef` and rejects `ExtractorCode` with `SandboxConfigurationError`.
- Canonical key normalization is strictly Unicode NFC + trim + internal whitespace collapse (case-preserving, NEVER `.lower()`); `float` and `bool` fields are forbidden in `record_key`.
- All contract timestamps use shared `UtcDatetime` (naive datetimes rejected, normalized to UTC); SQLite stores timestamps in canonical fixed-width format `YYYY-MM-DDTHH:MM:SS.ffffffZ`.
- All state-mutating endpoints (`POST`, `PUT`, `PATCH`, `DELETE`, including bodyless triggers sending `{}`) REQUIRE an allowlisted `Origin` header (derived from `{actual_bind_port, 5173}`) and `Content-Type: application/json`; `GET`/`HEAD` endpoints NEVER mutate SQLite.
- SSRF guard is default-deny (`not ip.is_global` blocked, plus recursive unwrapping of embedded-IPv4 IPv6: `ipv4_mapped`, `6to4`, `Teredo`, `NAT64`); `httpx` runs with `trust_env=False`, per-document total deadline, and decoded + wire byte caps. The sole local-fixture exception is startup-only, immutable `FetchPolicy.dev_loopback_allow` parsed from literal `ip:port` env var `FAREN_DEV_LOOPBACK_ORIGINS` (hostnames and Faren's own API bind port refused).
- Snapshot `raw_bytes_path` is strictly relative to its bundle root (never an absolute host path); extractors read bytes exclusively via `SnapshotReader` (aligned with M2 `read_snapshot()`).
- SSE invalidation events carry `source_id` and `run_id` and MUST be published strictly **after** the owning SQLite transaction commits.
- `is_stale` is derived deterministically as `health_state != "healthy"` (not stored as a separate DB column).
- No background scheduler (`asyncio` loop arrives in M3), no Docker runner (M2), no LLM calls (M2), no `👍/👎` feedback (M3), no manual `rebaseline` action (M4), no frontend UI redesign (M1b).
- Commit messages and code/comments in English; zero AI/agent attribution trailers (`Co-Authored-By`, etc.).

## Review Focus

1. **Reappearing `gone` record preserves original `first_seen`:** When a key marked `gone` in `v2` reappears in a later run (`v1 -> v2 -> v1`), `records` MUST reactivate it to `status="active"`, preserve its original `first_seen`, update `last_seen`, and emit a single `"new"` event without violating `UNIQUE(source_id, record_key)` — pinned in Task 4 & Task 11.
2. **Default-deny SSRF across alternate IP encodings, embedded-IPv4 IPv6, proxy env, and real TLS SNI:** `0.0.0.0`, `127.1`, `2130706433`, `0x7f.0.0.1`, trailing-dot hostnames, `6to4`/`Teredo`/`NAT64`/`::ffff:169.254.169.254`, `HTTP_PROXY` env override, gzip zip-bombs, and wrong-hostname TLS certificates MUST all be rejected — pinned in Task 5 & Task 6.
3. **Commit-before-publish SSE visibility & crash-safe run lifecycle:** An SSE subscriber querying SQLite inside `EventPublisher.publish()` MUST observe committed rows; unexpected exceptions inside `run_source` MUST finalize the run as `"interrupted"` in `try/finally` + emit `run.finished`; startup MUST sweep stale `"running"` rows to `"interrupted"` — pinned in Task 4 & Task 14.
4. **Concurrent double-click on `POST /api/sources/{id}/run` & ephemeral port `0` binding:** Overlapping manual triggers for the same source receive `409 Conflict`; ephemeral-port servers pre-bind a TCP socket, pass its real port into `create_app(bind_port=...)`, and validate `Origin` from that real port — pinned in Task 14, Task 15 & Task 16.
5. **Relative snapshot path confinement, orphan directory sweep & last-healthy snapshot pin:** `SnapshotDoc.raw_bytes_path` rejects absolute paths and `..`; `SnapshotStore` rejects path traversal; last healthy snapshot is auto-pinned; `prune_source` sweeps orphan disk directories left by rolled-back DB writes — pinned in Task 7.

---

## File Structure

| Path | Responsibility | Task |
|---|---|---|
| `backend/faren/ids.py` | Leaf monotonic ULID generator (`new_ulid`, `is_valid_ulid`, zero internal deps) | 1 |
| `backend/faren/time.py` | Shared `UtcDatetime` type + fixed-width SQLite UTC format/parse | 1 |
| `backend/faren/records/models.py` | `UtcDatetime` adoption + forbid `float`/`bool` in `record_key` | 1 |
| `backend/faren/radar/models.py` | `UtcDatetime`, `ChangeKind` (`+ "incident"`), `RunStatus` (`+ "interrupted"`) | 1 |
| `backend/faren/storage/db.py` | Prune dead `autocommit=True`/legacy branches; UTC migration timestamps | 1 |
| `backend/faren/sources/models.py` | `BuiltinExtractorRef \| ExtractorCode` union, relative `raw_bytes_path`, `frozen=True`, `UtcDatetime` | 2 |
| `backend/faren/sources/patch.py` | Adapt to `SourceSpec.extractor`; reject code patches on builtin specs | 2 |
| `backend/faren/sandbox/base.py` | `SandboxRequest.extractor: ExtractorSpec` + `frozen=True` + `SnapshotReader` protocol | 2 |
| `backend/faren/testing/local_runner.py` | Enforce `ExtractorCode`-only execution on `LocalTestRunner` | 2 |
| `backend/faren/events.py` | Domain-level discriminated `SSEEvent` union (7 M1 types) + `EventPublisher` Protocol | 3 |
| `backend/faren/api/events_models.py` | Backwards-compatible re-export shim of `faren.events` & `faren.ids` | 3 |
| `backend/faren/api/dto.py` | Frozen cursor-paginated M1 REST DTOs + `HealthResponse` with `dev_loopback_allow` | 3 |
| `frontend/openapi.json`, `frontend/src/api/generated.ts`, `frontend/src/api/sseClient.ts` | Narrowed TS discriminated SSE union + cursor DTOs + codegen freeze | 3, 15 |
| `backend/faren/storage/migrations/0002_core_tables.sql` | Core tables (`sources`, `source_specs`, `snapshots`, `records`, `change_events`, `runs`) | 4 |
| `backend/faren/storage/repositories.py` | Transactional repositories, `RunRow`, stale-running sweeper, cursor queries | 4 |
| `backend/faren/fetch/ssrf.py` | Default-deny IP classifier (`not is_global` + embedded IPv4), `FetchPolicy`, injected DNS resolver | 5 |
| `backend/faren/fetch/http_fetcher.py` | SSRF-pinned `httpx` (`trust_env=False`, SNI/Host, total deadline, wire+decoded byte caps) + `trustme` TLS test | 6 |
| `backend/faren/fetch/snapshot_store.py` | Relative-path atomic disk store, `SnapshotReader` factory, 30d/50/pin retention + orphan sweep | 7 |
| `backend/faren/testing/fixture_app.py` | Standalone deterministic breakable fixture FastAPI server (`v1`..`redirect_ssrf`) | 8 |
| `backend/faren/sandbox/builtin_runner.py` | Closed-registry `BuiltinExtractorRunner` consuming `SnapshotReader` (`SandboxRunner` Protocol) | 9 |
| `backend/faren/sources/builtin_extractors.py` | Hand-written fixture announcements extractor via `SnapshotReader` + default registry | 10 |
| `backend/faren/records/diff.py` | Pure deterministic diff engine (baseline, `new`/`changed`/`gone`, `track_changes`, `churn_ratio`) | 11 |
| `backend/faren/records/quarantine.py` | Pure mass-churn exit paths (`key_drift` -> `incident` / `bulk_rotation` -> `bulk_summary`) & low-record guard | 12 |
| `backend/faren/sources/health.py` | Pure M1 health transition table (`healthy`/`suspect`/`needs_attention`, `N=3`, recovery) | 13 |
| `backend/faren/testing/forbidden_llm.py`, `backend/faren/sources/orchestrator.py` | `ForbiddenLLM` + crash-safe `SourceRunOrchestrator` (commit-before-publish, `EventPublisher`, auto-pin healthy snapshot) | 14 |
| `backend/faren/api/security.py`, `backend/faren/api/sources_router.py`, `backend/faren/api/app.py`, `backend/faren/__main__.py` | Mandatory `Origin`+JSON write guard, dynamic bind-port allowlist, startup sweep, cursor REST routes | 15 |
| `backend/tests/test_l4_fixture_pipeline.py` | Zero-mock pre-bound-socket L4 integration suite (`@pytest.mark.fixture`) | 16 |
| `backend/faren/demo.py` | `uv run faren demo` local launcher + idempotent demo source seeder | 17 |

---

### Task 1: Leaf `ids.py`, Shared `UtcDatetime`, `float`/`bool` Key Prohibition, `incident`/`interrupted` Enums & `db.py` Cleanup

**Files:**
- Create: `backend/faren/ids.py`
- Create: `backend/faren/time.py`
- Modify: `backend/faren/api/events_models.py` (re-export ULID symbols from `faren.ids`)
- Modify: `backend/faren/records/models.py:14-182,239-262`
- Modify: `backend/faren/radar/models.py:20-187`
- Modify: `backend/faren/storage/db.py:82-184`
- Test: `backend/tests/test_time.py`, `backend/tests/test_records_models.py`, `backend/tests/test_radar_models.py`, `backend/tests/test_storage_db.py`

**Interfaces:**
- Consumes: M0 `records/models.py`, `radar/models.py`, `storage/db.py`, `api/events_models.py`
- Produces:
  - `faren.ids.{CROCKFORD_BASE32_ALPHABET, MAX_ULID_TIMESTAMP_MS, ULID_LENGTH, ULID_PATTERN, MonotonicULIDGenerator, is_valid_ulid, new_ulid}`
  - `faren.time.{UtcDatetime, SQLITE_UTC_FORMAT, format_sqlite_utc, parse_sqlite_utc}`
  - `faren.records.models.DISALLOWED_KEY_FIELD_TYPES: frozenset[FieldType] = frozenset({"float", "bool"})`
  - `faren.radar.models.ChangeKind = Literal["new", "changed", "gone", "bulk_summary", "incident"]`
  - `faren.radar.models.RunStatus = Literal["ok", "fetch_error", "extract_error", "quarantined", "needs_attention", "interrupted"]`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_time.py` and existing contract test files, add tests asserting:
```python
def test_utc_datetime_rejects_naive_and_normalizes_offset():
    # naive datetime and naive ISO string raise ValidationError
    # "+03:00" datetime normalizes to UTC tzinfo with adjusted hour

def test_sqlite_utc_fixed_width_sorts_chronologically():
    # format_sqlite_utc(dt_zero_us) ends with ".000000Z" (length 27)
    # format_sqlite_utc(dt1) < format_sqlite_utc(dt2) iff dt1 < dt2
    # parse_sqlite_utc(format_sqlite_utc(dt)) == dt.astimezone(UTC)

def test_validate_record_batch_rejects_float_and_bool_key_fields():
    # FieldDef(name="price", type="float", required=True) in record_key -> errors non-empty
    # FieldDef(name="flag", type="bool", required=True) in record_key -> errors non-empty
    # normalize_key_value(1.5) and normalize_key_value(True) raise ValueError

def test_change_event_incident_and_run_result_interrupted_and_utc():
    # ChangeEvent(kind="incident", record_key=None, quarantined=True, ...) validates cleanly
    # RunResult(status="interrupted", ...) validates cleanly
    # Record, ChangeEvent, RunResult raise ValidationError on naive datetime

def test_apply_migration_requires_pep249_autocommit_false(tmp_path):
    # passing an autocommit=True connection to run_migrations raises RuntimeError
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_time.py backend/tests/test_records_models.py backend/tests/test_radar_models.py backend/tests/test_storage_db.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `faren/ids.py`, `faren/time.py` and update `records/models.py`, `radar/models.py`, `storage/db.py`, `api/events_models.py`**

- Move monotonic ULID generator and constants from `api/events_models.py` into leaf `faren/ids.py`; re-export them from `api/events_models.py` so existing imports remain intact.
- Implement `validate_utc_datetime`, `UtcDatetime`, `format_sqlite_utc` (`%Y-%m-%dT%H:%M:%S.%fZ`), and `parse_sqlite_utc` in `faren/time.py`.
- In `records/models.py`: adopt `UtcDatetime` on `Record.first_seen`/`last_seen`; reject `float` and `bool` in `_validate_key_definition` and `normalize_key_value`.
- In `radar/models.py`: adopt `UtcDatetime` on `ChangeEvent.created_at` and `RunResult.started_at`/`finished_at`; extend `ChangeKind` with `"incident"` (permitting `record_key=None` for `kind in {"bulk_summary", "incident"}`); extend `RunStatus` with `"interrupted"`.
- In `storage/db.py`: delete the dead `conn.autocommit is True` and legacy `LEGACY_TRANSACTION_CONTROL` branches; raise `RuntimeError` if `conn.autocommit is not False`; persist migration `applied_at` via `format_sqlite_utc(datetime.now(UTC))`.

- [ ] **Step 4: Verify full backend suite + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/ids.py backend/faren/time.py backend/faren/api/events_models.py backend/faren/records/models.py backend/faren/radar/models.py backend/faren/storage/db.py backend/tests/test_time.py backend/tests/test_records_models.py backend/tests/test_radar_models.py backend/tests/test_storage_db.py
git commit -m "feat(contracts): add leaf ids/time modules, forbid float/bool keys, add incident/interrupted, clean db.py"
```

---

### Task 2: Discriminated `ExtractorSpec` Union, Relative `raw_bytes_path`, `SnapshotReader` & Frozen Contracts

**Files:**
- Modify: `backend/faren/sources/models.py:1-433`
- Modify: `backend/faren/sources/patch.py:1-303`
- Modify: `backend/faren/sandbox/base.py:1-117`
- Modify: `backend/faren/testing/local_runner.py:1-266`
- Test: `backend/tests/test_sources_models.py`, `backend/tests/test_sources_patch.py`, `backend/tests/test_sandbox_local.py`

**Interfaces:**
- Consumes: `faren.time.UtcDatetime`, `faren.records.models.DISALLOWED_KEY_FIELD_TYPES`
- Produces:
  - `faren.sources.models.BuiltinExtractorRef(kind: Literal["builtin"] = "builtin", builtin_id: str)` (`frozen=True`, `^[a-z][a-z0-9_-]{0,63}$`)
  - `faren.sources.models.ExtractorCode(kind: Literal["code"] = "code", source: str)` (`frozen=True`, non-blank)
  - `faren.sources.models.ExtractorSpec = Annotated[BuiltinExtractorRef | ExtractorCode, Field(discriminator="kind")]`
  - `SourceSpec.extractor: ExtractorSpec` (`frozen=True`), `SandboxRequest.extractor: ExtractorSpec` (`frozen=True`)
  - `SnapshotDoc.raw_bytes_path` & `CapturedXHR.raw_bytes_path` restricted to safe relative POSIX paths (rejecting leading `/`, drive prefixes, `\\`, `..` segments, NUL bytes)
  - `faren.sandbox.base.SnapshotReader` (read-only interface: `.bundle: SnapshotBundle`, `.read_bytes(doc_or_rel_path: SnapshotDoc | str) -> bytes`, `.read_text(doc_or_rel_path: SnapshotDoc | str, encoding: str = "utf-8") -> str`)

- [ ] **Step 1: Write failing tests**

Update and extend `test_sources_models.py`, `test_sources_patch.py`, `test_sandbox_local.py`:
```python
def test_source_spec_extractor_union_frozen_and_relative_raw_bytes_path():
    # BuiltinExtractorRef and ExtractorCode round-trip JSON with kind discriminator
    # Invalid builtin_id ("../evil", "pkg.mod:fn", "Upper") rejected
    # SnapshotDoc(raw_bytes_path="/abs/path.html") and "../escape.bin" rejected (Review Focus #5)
    # SnapshotDoc(raw_bytes_path="doc_000.bin") and "xhr/resp_000.json" accepted
    # Mutating frozen SourceSpec or SandboxRequest raises ValidationError
    # SourceSpec rejects float/bool field in record_key; SnapshotBundle rejects naive fetched_at

def test_apply_patch_rejects_code_ops_on_builtin_source_spec():
    # ReplaceExtractorCodeOp and PatchExtractorBlocksOp against BuiltinExtractorRef raise PatchOperationError
    # AddLearningOp / RetireLearningOp on BuiltinExtractorRef succeeds and preserves BuiltinExtractorRef

def test_local_test_runner_rejects_builtin_extractor_ref():
    # SandboxRequest(extractor=BuiltinExtractorRef(...)) raises SandboxConfigurationError in LocalTestRunner
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_sources_models.py backend/tests/test_sources_patch.py backend/tests/test_sandbox_local.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `ExtractorSpec`, relative path validation, `SnapshotReader`, and `frozen=True`**

- In `sources/models.py`: add `BuiltinExtractorRef`, `ExtractorCode`, `ExtractorSpec`; replace `SourceSpec.extractor_code` with `SourceSpec.extractor: ExtractorSpec`; set `frozen=True` on `SourceSpec`, `SnapshotBundle`, `SnapshotDoc`, `CapturedXHR`, `FetchPlan`, `Learning`; adopt `UtcDatetime` on `SnapshotBundle.fetched_at`; enforce strictly relative normalized POSIX paths (no leading `/`, no `\\`, no `..`, no empty segments, no Windows drive prefix) in `_validate_raw_bytes_path`; reject `field_def.type in DISALLOWED_KEY_FIELD_TYPES` in `SourceSpec`.
- In `sources/patch.py`: adapt `apply_patch_operations` to `spec.extractor`, raising `PatchOperationError` when code ops target `BuiltinExtractorRef`.
- In `sandbox/base.py`: define `SnapshotReader` class/protocol (`bundle: SnapshotBundle`, `read_bytes(...) -> bytes`, `read_text(...) -> str`), replace `SandboxRequest.extractor_code` with `SandboxRequest.extractor: ExtractorSpec`, set `frozen=True` on `SandboxRequest`.
- In `testing/local_runner.py`: require `isinstance(request.extractor, ExtractorCode)` (raising `SandboxConfigurationError` on `BuiltinExtractorRef`), look up `request.extractor.source` in `_registry`, and support optional in-memory bytes mapping via `SnapshotReader` while keeping existing M0 test fixtures passing.

- [ ] **Step 4: Verify full backend suite + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sources/models.py backend/faren/sources/patch.py backend/faren/sandbox/base.py backend/faren/testing/local_runner.py backend/tests/test_sources_models.py backend/tests/test_sources_patch.py backend/tests/test_sandbox_local.py
git commit -m "feat(contracts): add ExtractorSpec union, relative snapshot paths, SnapshotReader, and frozen models"
```

---

### Task 3: Domain `faren/events.py` Discriminated SSE Union, Cursor-Paginated M1 DTO Freeze & OpenAPI→TS Codegen

**Files:**
- Create: `backend/faren/events.py`
- Modify: `backend/faren/api/events_models.py` (re-export from `faren.events` and `faren.ids`)
- Create: `backend/faren/api/dto.py`
- Modify: `backend/faren/api/app.py:26-132`
- Modify: `backend/faren/api/sse.py:1-196`
- Regenerate: `frontend/openapi.json`, `frontend/src/api/generated.ts`
- Modify: `frontend/src/api/sseClient.ts`, `frontend/src/api/sseClient.test.ts`
- Test: `backend/tests/test_events_models.py`, `backend/tests/test_openapi_export.py`, `backend/tests/test_api_sse.py`

**Interfaces:**
- Consumes: `faren.ids.*`, `faren.time.UtcDatetime`, `faren.radar.models.{GraduationState, HealthState, ChangeKind, RunStatus}`, `faren.records.models.{RecordSchema, RecordStatus}`
- Produces:
  - `faren.events.SSEEvent = Annotated[SystemHeartbeatEvent | RunStartedEvent | FetchCompletedEvent | ExtractCompletedEvent | DiffComputedEvent | HealthChangedEvent | RunFinishedEvent, Field(discriminator="type")]`
  - `faren.events.EventPublisher(Protocol)` (`def publish(self, event: SSEEvent) -> int: ...`)
  - Typed payloads (`HeartbeatPayload`, `RunStartedPayload`, `FetchCompletedPayload`, `ExtractCompletedPayload`, `DiffComputedPayload`, `HealthChangedPayload`, `RunFinishedPayload`) and constructors (`make_heartbeat_event`, `make_run_started_event`, `make_fetch_completed_event`, `make_extract_completed_event`, `make_diff_computed_event`, `make_health_changed_event`, `make_run_finished_event`, `parse_sse_event`)
  - Frozen API DTOs in `faren.api.dto`: `HealthResponse` (with `dev_loopback_allow: list[str]`), `SourceSummaryDTO`, `SourceDetailDTO` (`last_run_status: Literal["running"] | RunStatus | None`, `last_error_message: str | None`, `is_stale: bool`), `RecordDTO`, `RecordsListResponse(source_id, is_stale, records, total_count, next_cursor: str | None)`, `ChangeEventDTO`, `ChangeEventsListResponse(source_id, events, total_count, next_cursor: str | None)`, `RunTriggerRequest`, `RunTriggerResponse`

- [ ] **Step 1: Write failing backend and TypeScript narrowing tests**

In `backend/tests/test_events_models.py`, `backend/tests/test_openapi_export.py`, `backend/tests/test_api_sse.py`, and `frontend/src/api/sseClient.test.ts`:
```python
def test_sse_event_discriminated_union_validates_per_type_payload_and_utc_ts():
    # Each of the 7 M1 event types parses into its concrete subclass; wrong payload raises ValidationError
    # Naive ts or naive HeartbeatPayload.server_time raises ValidationError
    # All non-heartbeat M1 events require non-blank source_id AND run_id

def test_openapi_schema_exposes_discriminated_sse_union_and_cursor_paginated_dtos():
    # components.schemas contains SSEEvent oneOf + discriminator "type", all 7 event/payload models,
    # RecordsListResponse.next_cursor and ChangeEventsListResponse.next_cursor
```
In `frontend/src/api/sseClient.test.ts`:
```ts
it("narrows SSEEvent.payload by event.type in generated TypeScript types", () => {
  // Compile-time narrowing check (tsc --noEmit fails if payload were Record<string, unknown>):
  // if (event.type === "diff.computed") { const n: number = event.payload.new_count; ... }
  // if (event.type === "health.changed") { const s: string = event.payload.new_state; ... }
  // Runtime parseSSEEvent rejects diff.computed missing new_count
});
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_events_models.py backend/tests/test_openapi_export.py backend/tests/test_api_sse.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `faren/events.py`, `api/dto.py`, OpenAPI export, and `sseClient.ts`**

- In `faren/events.py`: define `_BaseSSEEvent` (`extra="forbid", frozen=True`, `v: Literal[1] = 1`, `event_id` ULID, `ts: UtcDatetime`, `radar_id: str | None = None`), `SystemHeartbeatEvent`, the 6 concrete M1 domain event classes (non-blank `source_id` & `run_id`, typed payload), `SSEEvent` discriminated union on `"type"`, `EventPublisher` Protocol, and per-event factory helpers.
- Re-export all symbols in `faren/api/events_models.py`; update `faren/api/sse.py` (`EventBus` satisfies `EventPublisher`).
- In `faren/api/dto.py`: define frozen `extra="forbid"` DTOs including cursor fields `total_count: int` and `next_cursor: str | None` on `RecordsListResponse` and `ChangeEventsListResponse`.
- Register `SSEEvent` union members + discriminator + M1 DTO schemas in `_FarenFastAPI.openapi()`; export `frontend/openapi.json` and run `npm run codegen`; update `frontend/src/api/sseClient.ts` for all 7 M1 event types.
- *(Checkpoint B2: After Task 3 commits, M1 DTOs & SSE union are frozen — non-code static M1b design preview for Fatih can run in parallel with Tasks 4–17.)*

- [ ] **Step 4: Verify backend + frontend + zero OpenAPI drift**

Run:
```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend
uv run pytest -m "not docker and not llm_live" -rs
uv run python -m faren.api.export_openapi frontend/openapi.json
(cd frontend && npm run codegen && npm run typecheck && npm test && npm run build)
git diff --exit-code frontend/openapi.json frontend/src/api/generated.ts
```
Expected: PASS, `0 skipped`, zero drift.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/events.py backend/faren/api/events_models.py backend/faren/api/dto.py backend/faren/api/app.py backend/faren/api/sse.py backend/tests/test_events_models.py backend/tests/test_openapi_export.py backend/tests/test_api_sse.py frontend/openapi.json frontend/src/api/generated.ts frontend/src/api/sseClient.ts frontend/src/api/sseClient.test.ts
git commit -m "feat(events): move discriminated SSE union to faren.events, freeze cursor-paginated M1 DTOs and TS codegen"
```

---

### Task 4: SQLite Migration `0002_core_tables.sql`, `RunRow` & Transactional Repositories

**Files:**
- Create: `backend/faren/storage/migrations/0002_core_tables.sql`
- Create: `backend/faren/storage/repositories.py`
- Test: `backend/tests/test_storage_repositories.py`

**Interfaces:**
- Consumes: `faren.storage.db.{Database, open_connection, run_migrations}`, `faren.time.{UtcDatetime, format_sqlite_utc, parse_sqlite_utc}`, `faren.sources.models.{SourceSpec, SnapshotBundle}`, `faren.records.models.Record`, `faren.radar.models.{ChangeEvent, RunStatus, GraduationState, HealthState}`
- Produces:
  - Migration `0002_core_tables.sql` defining `sources`, `source_specs`, `snapshots`, `records`, `change_events`, `runs`
  - `RunRowStatus = Literal["running", "ok", "fetch_error", "extract_error", "quarantined", "needs_attention", "interrupted"]`
  - `SourceRow`, `SnapshotRow`, `RunRow` (separate from completed `RunResult`, allowing `status="running"` & nullable `finished_at`/`duration_ms`)
  - `SourceRepository`, `SourceSpecRepository`, `SnapshotRepository`, `RecordRepository`, `ChangeEventRepository`, `RunRepository` (including `sweep_stale_running(conn, finished_at) -> int` and cursor-paginated `list_by_source` on `RecordRepository` & `ChangeEventRepository`)

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_storage_repositories.py`:
```python
def test_migration_0002_is_idempotent_and_enforces_uniques_and_fks(tmp_path):
    # Applying migrations twice succeeds; duplicate (source_id, version) in source_specs raises IntegrityError
    # Duplicate (source_id, record_key) in records raises IntegrityError
    # Unknown source_id in records/runs/snapshots raises IntegrityError (PRAGMA foreign_keys=ON)
    # Invalid status/kind enum rejected by CHECK constraint

def test_repositories_cursor_pagination_utc_order_and_gone_reactivation(tmp_path):
    # Records cursor pagination (limit=2 over 5 records) walks all 5 with zero overlap/gaps via next_cursor
    # Change events cursor pagination walks newest-first by (created_at DESC, event_id DESC) with fixed-width UTC
    # Upserting a previously 'gone' record back to 'active' preserves first_seen (Review Focus #1)
    # Raising inside db.run(...) rolls back all partial writes atomically

def test_run_repository_sweep_stale_running_marks_interrupted(tmp_path):
    # Leftover 'running' row becomes 'interrupted' with finished_at and error_message; completed 'ok' row untouched (Review Focus #3)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_storage_repositories.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `0002_core_tables.sql` and `repositories.py`**

- `0002_core_tables.sql` schema:
  - `sources(source_id TEXT PRIMARY KEY, name TEXT NOT NULL, active_spec_version INTEGER NOT NULL DEFAULT 1, graduation_state TEXT NOT NULL CHECK(...), health_state TEXT NOT NULL CHECK(...), baseline_established INTEGER NOT NULL DEFAULT 0 CHECK(baseline_established IN (0, 1)), consecutive_suspect_runs INTEGER NOT NULL DEFAULT 0 CHECK(consecutive_suspect_runs >= 0), last_healthy_bundle_id TEXT, last_run_at TEXT, last_healthy_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)` *(note: `is_stale` is NOT a column — derived as `health_state != "healthy"`)*
  - `source_specs(id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE, version INTEGER NOT NULL CHECK(version >= 1), spec_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(source_id, version))`
  - `snapshots(bundle_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE, fetched_at TEXT NOT NULL, bundle_json TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN (0, 1)))`
  - `records(source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE, record_key TEXT NOT NULL, data_json TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('active', 'gone')), first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, PRIMARY KEY(source_id, record_key))`
  - `change_events(event_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE, run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE, record_key TEXT, kind TEXT NOT NULL CHECK(kind IN ('new', 'changed', 'gone', 'bulk_summary', 'incident')), changed_fields_json TEXT NOT NULL, before_json TEXT, after_json TEXT, quarantined INTEGER NOT NULL DEFAULT 0 CHECK(quarantined IN (0, 1)), created_at TEXT NOT NULL)`
  - `runs(run_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE, spec_version INTEGER NOT NULL, status TEXT NOT NULL CHECK(status IN ('running', 'ok', 'fetch_error', 'extract_error', 'quarantined', 'needs_attention', 'interrupted')), started_at TEXT NOT NULL, finished_at TEXT, duration_ms REAL, records_extracted INTEGER NOT NULL DEFAULT 0, changes_detected INTEGER NOT NULL DEFAULT 0, llm_calls INTEGER NOT NULL DEFAULT 0, total_tokens INTEGER NOT NULL DEFAULT 0, health_metrics_json TEXT, error_message TEXT)`
  - Indexes: `idx_snapshots_source_fetched`, `idx_records_source_status`, `idx_change_events_source_created`, `idx_runs_source_started`.
- `repositories.py`: sync-over-`sqlite3.Connection` CRUD helpers (never committing inside repositories; outer `Database.run` owns transaction boundaries). Include `RecordRepository.list_paginated(conn, source_id, *, status="all", limit=50, cursor=None)` (`ORDER BY record_key ASC`), `ChangeEventRepository.list_paginated(conn, source_id, *, limit=50, cursor=None)` (`ORDER BY created_at DESC, event_id DESC`), `RunRepository.sweep_stale_running(conn, *, finished_at)`, `RunRepository.latest_for_source(conn, source_id)`, and `RunRepository.recent_healthy_record_counts(conn, source_id, limit=10)`.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/storage/migrations/0002_core_tables.sql backend/faren/storage/repositories.py backend/tests/test_storage_repositories.py
git commit -m "feat(storage): add 0002_core_tables migration, RunRow lifecycle, stale sweep, and cursor repositories"
```

---

### Task 5: Default-Deny SSRF Policy, IP Classifier & DNS Resolver Validator (Pure L1)

**Files:**
- Create: `backend/faren/fetch/__init__.py`
- Create: `backend/faren/fetch/ssrf.py`
- Test: `backend/tests/test_fetch_ssrf.py`

**Interfaces:**
- Consumes: stdlib `ipaddress`, `socket`, `urllib.parse`
- Produces:
  - `FAREN_DEV_LOOPBACK_ORIGINS_ENV: str = "FAREN_DEV_LOOPBACK_ORIGINS"`
  - `SSRFBlockedError(Exception)` (`url: str`, `reason: str`)
  - `FetchPolicy` (frozen dataclass: `dev_loopback_allow: frozenset[tuple[str, int]] = frozenset()`, `max_redirects: int = 5`, `max_response_bytes: int = 10_485_760`, `connect_timeout_s: float = 5.0`, `read_timeout_s: float = 15.0`, `total_doc_timeout_s: float = 30.0`)
  - `ResolvedTarget` (frozen dataclass: `url: str`, `scheme: Literal["http", "https"]`, `host: str`, `port: int`, `pinned_ip: str`, `host_header: str`)
  - `DNSResolver(Protocol)` (`async def resolve(self, host: str, port: int) -> list[str]`) + `SystemDNSResolver`
  - `parse_dev_loopback_origins(raw: str | None, *, self_api_port: int | None = None) -> frozenset[tuple[str, int]]`
  - `classify_ip_blocked(ip: IPv4Address | IPv6Address) -> str | None`
  - `async def validate_and_resolve_url(url: str, *, policy: FetchPolicy, resolver: DNSResolver) -> ResolvedTarget`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_fetch_ssrf.py`:
```python
@pytest.mark.parametrize("bad_url,resolved_ips", [
    ("http://0.0.0.0/", ["0.0.0.0"]),
    ("http://127.0.0.1:8765/", ["127.0.0.1"]),
    ("http://127.1/", ["127.0.0.1"]),
    ("http://2130706433/", ["127.0.0.1"]),
    ("http://0x7f.0.0.1/", ["127.0.0.1"]),
    ("http://localhost./", ["127.0.0.1"]),
    ("http://10.0.0.1/", ["10.0.0.1"]),
    ("http://172.16.0.1/", ["172.16.0.1"]),
    ("http://192.168.1.1/", ["192.168.1.1"]),
    ("http://169.254.169.254/latest/meta-data/", ["169.254.169.254"]),
    ("http://100.64.0.1/", ["100.64.0.1"]),
    ("http://[::1]:8765/", ["::1"]),
    ("http://[fd00::1]/", ["fd00::1"]),
    ("http://[fe80::1]/", ["fe80::1"]),
    ("http://[::ffff:169.254.169.254]/", ["::ffff:169.254.169.254"]),
    ("http://[::ffff:127.0.0.1]/", ["::ffff:127.0.0.1"]),
    ("http://[2002:7f00:0001::]/", ["2002:7f00:0001::"]),
    ("http://[2001:0000:4136:e378:8000:63bf:3fff:fdd2]/", ["2001:0000:4136:e378:8000:63bf:3fff:fdd2"]),
    ("http://[64:ff9b::169.254.169.254]/", ["64:ff9b::169.254.169.254"]),
    ("file:///etc/passwd", []),
    ("gopher://127.0.0.1:70/", []),
])
async def test_ssrf_default_deny_blocks_all_non_global_and_embedded_ipv4(...): ...

async def test_ssrf_blocks_dns_rebinding_and_trailing_dot_normalizes_for_public_host():
    # Mixed ["93.184.216.34", "10.0.0.1"] -> blocked; call 1 public / call 2 private -> call 2 blocked (Review Focus #2)
    # "https://example.com./news" resolving to ["93.184.216.34"] strips trailing dot for host_header/SNI

def test_parse_dev_loopback_origins_strict_literal_ip_port_and_self_port_rejection():
    # "127.0.0.1:8765,[::1]:8766" -> frozenset({("127.0.0.1", 8765), ("::1", 8766)})
    # "localhost:8765", "127.0.0.1", "127.0.0.1:*", "93.184.216.34:80" -> ValueError
    # "127.0.0.1:8000" with self_api_port=8000 -> ValueError

async def test_dev_loopback_allow_exact_ip_port_only():
    # Policy with ("127.0.0.1", 8765): allows exact resolved ("127.0.0.1", 8765), rejects :8766 and "::1"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_fetch_ssrf.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/fetch/ssrf.py`**

- Default-deny `classify_ip_blocked(ip)`:
  - For IPv6, unwrap & recursively check `ip.ipv4_mapped`, `ip.sixtofour`, both addresses in `ip.teredo` (`server`, `client`), and NAT64 prefixes (`64:ff9b::/96` and `64:ff9b:1::/48`, extracting the embedded 32-bit `IPv4Address`).
  - Reject any IP where `not ip.is_global` (plus explicit CGNAT `100.64.0.0/10` check).
- In `validate_and_resolve_url`: reject non-`http(s)` schemes, userinfo (`user:pass@`), missing host, control chars; strip single trailing `.` from DNS hostnames for `host_header`/SNI (rejecting empty/bare `.`); resolve non-literal hosts (including alternate IPv4 notations like `127.1`, `2130706433`, `0x7f.0.0.1`) via `resolver.resolve(host, port)` and require non-empty IP list; validate EVERY returned IP — permit a blocked loopback IP ONLY if `(str(canonical_ip), port) in policy.dev_loopback_allow`. Return `ResolvedTarget` with `pinned_ip = str(canonical_first_ip)`.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/fetch/__init__.py backend/faren/fetch/ssrf.py backend/tests/test_fetch_ssrf.py
git commit -m "feat(fetch): add default-deny SSRF validator with embedded-IPv4 IPv6 unwrapping and dev_loopback_allow"
```

---

### Task 6: SSRF-Pinned Tier 1 `httpx` Fetcher, Real TLS SNI Test & Manual Redirect Loop

**Files:**
- Modify: `pyproject.toml`, `uv.lock` (promote `httpx>=0.28` and add `beautifulsoup4>=4.12`, `lxml>=5.3` to runtime `[project] dependencies`; add `types-beautifulsoup4`, `trustme>=1.2` to `[dependency-groups] dev`)
- Create: `backend/faren/fetch/http_fetcher.py`
- Test: `backend/tests/test_fetch_http.py`

**Interfaces:**
- Consumes: `faren.fetch.ssrf.{FetchPolicy, DNSResolver, SystemDNSResolver, ResolvedTarget, SSRFBlockedError, validate_and_resolve_url}`, `faren.sources.models.{FetchPlan, NextLinkPagination, UrlTemplatePagination}`
- Produces:
  - `FetchErrorCode = Literal["ssrf_blocked", "http_status", "timeout", "network_error", "too_many_redirects", "response_too_large", "unsupported_tier"]`
  - `FetchError(Exception)` (`code: FetchErrorCode`, `url: str`, `status_code: int | None = None`, `message: str`)
  - `FetchedDocument` (frozen dataclass: `url: str`, `status_code: int`, `content_type: str`, `raw_bytes: bytes`, `sha256: str`)
  - `Tier1HttpFetcher(policy: FetchPolicy, resolver: DNSResolver | None = None, transport: httpx.AsyncBaseTransport | None = None, verify: ssl.SSLContext | bool = True)` with `async def fetch_url(url: str) -> FetchedDocument` and `async def fetch_plan(plan: FetchPlan) -> list[FetchedDocument]`

- [ ] **Step 1: Write failing tests (including real `trustme` local TLS server test!)**

In `backend/tests/test_fetch_http.py`:
```python
async def test_fetcher_pins_resolved_ip_ignores_proxy_env_and_preserves_host_sni(monkeypatch):
    # Setting HTTP_PROXY/HTTPS_PROXY does NOT redirect traffic (trust_env=False) (Review Focus #2)
    # Mock transport observes pinned-IP URL, Host header, and sni_hostname extension

async def test_fetcher_real_tls_sni_and_cert_hostname_verification():
    # Local asyncio TLS server using trustme.CA() cert issued for "fixture.example.test" on 127.0.0.1:<port>
    # Injected resolver maps both "fixture.example.test" and "wrong.example.test" -> ["127.0.0.1"]
    # https://fixture.example.test:{port}/ok -> 200 OK over pinned 127.0.0.1 socket with verified SNI cert
    # https://wrong.example.test:{port}/ok -> FetchError(code="network_error") on TLS hostname mismatch (Review Focus #2)

async def test_fetcher_revalidates_redirects_enforces_decoded_byte_cap_and_total_doc_timeout():
    # 302 -> http://169.254.169.254/ or http://[::ffff:169.254.169.254]/ -> FetchError(code="ssrf_blocked")
    # Small gzipped body whose decompressed size exceeds max_response_bytes -> FetchError(code="response_too_large")
    # Trickle slowloris stream exceeding total_doc_timeout_s -> FetchError(code="timeout")
    # HTTP 403/429 -> FetchError(code="http_status", status_code=403/429)
    # FetchPlan(tier="browser" / "pdf") -> FetchError(code="unsupported_tier")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_fetch_http.py -v`
Expected: FAIL.

- [ ] **Step 3: Update `pyproject.toml`/`uv.lock` and implement `http_fetcher.py`**

- Promote `httpx>=0.28` and add `beautifulsoup4>=4.12`, `lxml>=5.3` to runtime dependencies; add `types-beautifulsoup4`, `trustme>=1.2` to `dev`; refresh `uv.lock`.
- Implement `Tier1HttpFetcher`:
  - Construct `httpx.AsyncClient(trust_env=False, follow_redirects=False, verify=self._verify, transport=self._transport, timeout=httpx.Timeout(connect=policy.connect_timeout_s, read=policy.read_timeout_s, write=policy.connect_timeout_s, pool=policy.connect_timeout_s))`.
  - Wrap each `fetch_url` attempt in `asyncio.timeout(policy.total_doc_timeout_s)` so slowloris trickle streams fail deterministically with `FetchError(code="timeout")`.
  - Connect to pinned IP URL with `Host: target.host_header` and `extensions={"sni_hostname": target.host}` (for `https`).
  - Stream response via `client.stream("GET", ...)` checking BOTH `response.num_bytes_downloaded` (raw wire bytes) AND cumulative `len(chunk)` from `response.aiter_bytes()` (decoded/decompressed bytes) against `policy.max_response_bytes`.
  - Follow `301`/`302`/`303`/`307`/`308` manually via `urljoin` + `validate_and_resolve_url` up to `policy.max_redirects`.
  - Support `tier in {"static_http", "feed"}`, `UrlTemplatePagination`, and `NextLinkPagination` (resolving `BeautifulSoup(html, "lxml").select_one(rule.selector)` `<a href>` via `urljoin`, re-validated through SSRF).

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv sync --frozen --dev && uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml uv.lock backend/faren/fetch/http_fetcher.py backend/tests/test_fetch_http.py
git commit -m "feat(fetch): add SSRF-pinned Tier 1 httpx fetcher with real TLS SNI test, trust_env=False, and byte/time caps"
```

---

### Task 7: Relative-Path `SnapshotStore`, `SnapshotReader` Factory, Retention & Orphan Sweep

**Files:**
- Create: `backend/faren/fetch/snapshot_store.py`
- Test: `backend/tests/test_snapshot_store.py`

**Interfaces:**
- Consumes: `faren.ids.new_ulid`, `faren.fetch.http_fetcher.FetchedDocument`, `faren.sources.models.{SnapshotBundle, SnapshotDoc}`, `faren.sandbox.base.SnapshotReader`, `faren.storage.repositories.{SnapshotRepository, SnapshotRow}`
- Produces:
  - `DEFAULT_RETENTION_DAYS: int = 30`, `DEFAULT_MIN_KEEP_SNAPSHOTS: int = 50`
  - `SnapshotMeta` (frozen dataclass: `bundle_id: str`, `fetched_at: datetime`, `pinned: bool`)
  - `select_snapshots_to_prune(snapshots: Sequence[SnapshotMeta], *, now: datetime, protected_bundle_ids: AbstractSet[str] = frozenset(), max_age_days: int = 30, min_keep_count: int = 50) -> list[SnapshotMeta]` (pure L1 function)
  - `SnapshotStore(base_dir: Path)`:
    - `save_bundle(source_id: str, documents: Sequence[FetchedDocument], *, fetched_at: datetime, bundle_id: str | None = None) -> SnapshotBundle` (stores strictly relative `raw_bytes_path = "doc_000.bin"`)
    - `open_reader(bundle: SnapshotBundle) -> SnapshotReader` (resolves relative paths strictly inside bundle root with `is_relative_to` check)
    - `delete_bundle_files(source_id: str, bundle_id: str) -> None`
    - `prune_source(conn: sqlite3.Connection, source_id: str, *, now: datetime, protected_bundle_ids: AbstractSet[str] = frozenset(), max_age_days: int = 30, min_keep_count: int = 50) -> tuple[list[str], list[str]]` (returns `(pruned_db_bundle_ids, swept_orphan_dir_ids)`)

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_snapshot_store.py`:
```python
def test_retention_keeps_whichever_retains_more_and_protects_pinned_and_last_healthy():
    # 60 unpinned snapshots 1 day old -> prune []
    # 60 unpinned snapshots 40 days old -> prune oldest 10 (keep latest 50)
    # 10 unpinned snapshots 40 days old -> prune []
    # 60 snapshots 40 days old with 1 pinned + 1 in protected_bundle_ids (last healthy) -> prune 8, keep both (Review Focus #5)

def test_snapshot_store_relative_paths_reader_confinement_and_orphan_sweep(tmp_path):
    # save_bundle produces SnapshotDoc.raw_bytes_path == "doc_000.bin" (relative, never absolute)
    # open_reader(bundle).read_bytes(doc) returns exact written bytes; reader rejects "../escape"
    # source_id="../escape" or bundle_id="a/b" raises ValueError before touching disk (Review Focus #5)
    # Orphan directory on disk absent from snapshots DB table is swept during prune_source
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_snapshot_store.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/fetch/snapshot_store.py`**

- Enforce strict safe-segment regex `^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$` on `source_id` and `bundle_id`, plus `resolved_path.is_relative_to(bundle_dir.resolve())` on every read/write/delete.
- Store `raw_bytes_path = f"doc_{idx:03d}.bin"` (relative POSIX path inside `<base_dir>/<source_id>/<bundle_id>/`); write atomically via temp file + `os.replace`.
- Provide `open_reader(bundle)` returning a `SnapshotReader` bound to that bundle's confined loader.
- In `prune_source`: prune DB rows + disk dirs returned by `select_snapshots_to_prune` (always passing `protected_bundle_ids` including `source.last_healthy_bundle_id`), then scan `<base_dir>/<source_id>/` and remove any orphan bundle directories absent from `snapshots` DB rows.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/fetch/snapshot_store.py backend/tests/test_snapshot_store.py
git commit -m "feat(fetch): add relative-path SnapshotStore, SnapshotReader confinement, retention, and orphan sweep"
```

---

### Task 8: Standalone Deterministic Breakable Fixture App (L4 Target)

**Files:**
- Create: `backend/faren/testing/fixture_app.py`
- Test: `backend/tests/test_fixture_app.py`

**Interfaces:**
- Consumes: FastAPI, Uvicorn
- Produces:
  - `FixtureMode = Literal["v1", "v2", "v3_layout", "v3_empty", "v3_keydrift", "bulk_rotation", "fetch_error_403", "fetch_error_429", "fetch_error_timeout", "redirect_ssrf"]`
  - `create_fixture_app(*, initial_mode: FixtureMode = "v1", timeout_delay_s: float = 2.0) -> FastAPI`
  - `start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0, timeout_delay_s=2.0)` async context manager yielding `FixtureServerHandle(host, port, base_url)` using a pre-bound TCP socket

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_fixture_app.py`:
```python
def test_fixture_mode_switching_and_determinism():
    # GET /_fixture/mode -> {"mode": "v1"}; repeated GET /announcements returns byte-identical HTML
    # POST /_fixture/mode {"mode": "v2"} switches mode; invalid mode returns 422
    # fetch_error_403 -> 403; fetch_error_429 -> 429; redirect_ssrf -> 302 to http://169.254.169.254/latest/meta-data/
    # v1 renders SCH-2026-01..06; v2 adds SCH-2026-07, changes SCH-2026-02 stipend & SCH-2026-04 deadline,
    # removes SCH-2026-06, and changes only volatile views_text on SCH-2026-01
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_fixture_app.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/testing/fixture_app.py`**

- Hardcode deterministic scholarship announcements (zero `datetime.now()`, zero randomness, stable HTML ordering):
  - `v1`: `SCH-2026-01`..`SCH-2026-06` (`data-id`, title, ISO `deadline`, int `stipend`, relative `href="/announcements/{id}"`, volatile `views_text`).
  - `v2`: exact diff from `v1` (`1 new`: `SCH-2026-07`; `2 changed`: `SCH-2026-02` stipend `1500 -> 1850`, `SCH-2026-04` deadline `2026-11-15 -> 2026-12-01`; `1 gone`: `SCH-2026-06`; `1 volatile-only`: `SCH-2026-01` `views_text` `"142 views" -> "209 views"`).
  - `v3_layout`: breaks expected DOM (`<div class="redesigned-broken">`).
  - `v3_empty`: valid `<section id="announcements-list">` with `0` cards.
  - `v3_keydrift`: identical 6 items (`title`, `deadline`, `stipend`, `views_text` identical to `v1`) with IDs renamed `LEGACY-01`..`LEGACY-06`.
  - `bulk_rotation`: 6 completely different seasonal items (`AUTUMN-01`..`AUTUMN-06`).
  - `fetch_error_403`, `fetch_error_429`, `fetch_error_timeout`, `redirect_ssrf`.
- Pre-bind loopback TCP socket before starting uvicorn in `start_fixture_server` so `port=0` reliably reports the OS-assigned port.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/testing/fixture_app.py backend/tests/test_fixture_app.py
git commit -m "feat(testing): add standalone deterministic breakable fixture FastAPI server"
```

---

### Task 9: `BuiltinExtractorRunner` & Shared `SandboxRunner` Contract Test Suite

**Files:**
- Create: `backend/faren/sandbox/builtin_runner.py`
- Modify: `backend/faren/sandbox/__init__.py`
- Test: `backend/tests/test_sandbox_contract.py`

**Interfaces:**
- Consumes: `faren.sandbox.base.{SandboxRunner, SandboxRequest, SandboxRunResult, SandboxLogEntry, SandboxLogLevel, SandboxConfigurationError, SnapshotReader}`, `faren.sources.models.{BuiltinExtractorRef, ExtractorCode, SnapshotBundle}`, `faren.fetch.snapshot_store.SnapshotStore`
- Produces:
  - `BuiltinLogCallback = Callable[[SandboxLogLevel, str], None]`
  - `BuiltinExtractorFn = Callable[[SnapshotReader, BuiltinLogCallback], list[dict[str, Any]]]`
  - `BuiltinExtractorRegistry` (closed static registry: `register(builtin_id, fn)`, `get(builtin_id)`)
  - `BuiltinExtractorRunner(registry: BuiltinExtractorRegistry, reader_factory: Callable[[SnapshotBundle], SnapshotReader], ...)` implementing `SandboxRunner`

- [ ] **Step 1: Write failing contract & security tests**

In `backend/tests/test_sandbox_contract.py`:
```python
@pytest.mark.parametrize("runner_kind", ["builtin", "local_test"])
async def test_sandbox_runner_shared_contract(runner_kind, sample_bundle_with_reader):
    # Shared contract suite (will gain "docker" in M2):
    # - ok run returns isolated JSON records + captured logs + exit_code == 0 + oom_killed == False
    # - raising extractor returns status="extractor_error", exit_code != 0, non-empty stderr_tail
    # - non-list / non-JSON output returns status="validation_error"
    # - output > max_output_bytes returns status="oversized_output"
    # - records > max_records returns status="validation_error"
    # - slow extractor exceeding timeout_s returns status="timeout" cleanly (Fable note c)
    # - snapshot mutation inside extractor does not mutate caller's SnapshotBundle

async def test_builtin_runner_rejects_extractor_code_and_unknown_builtin_id(sample_bundle_with_reader):
    # ExtractorCode raises SandboxConfigurationError
    # Unknown BuiltinExtractorRef(builtin_id="nonexistent") raises SandboxConfigurationError

def test_builtin_runner_contains_zero_dynamic_exec_or_importlib():
    # AST scan of backend/faren/sandbox/builtin_runner.py asserts zero importlib/exec/eval/compile/__import__
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_sandbox_contract.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/sandbox/builtin_runner.py`**

- Enforce `isinstance(request.extractor, BuiltinExtractorRef)` — raise `SandboxConfigurationError` on `ExtractorCode`.
- Resolve `request.extractor.builtin_id` exclusively from `self._registry`; never call `importlib`, `exec`, `eval`, or `compile`.
- Construct a read-only `SnapshotReader` over a deep copy of `request.snapshot` via `reader_factory` (e.g., `snapshot_store.open_reader`).
- Run sync built-in extractors in `asyncio.to_thread` wrapped with `asyncio.wait_for(..., timeout=request.timeout_s)`; on `TimeoutError`, discard any late result cleanly and return `SandboxRunResult(status="timeout", exit_code=137, ...)`; enforce JSON round-trip (`allow_nan=False`), `max_output_bytes`, `max_records`, and `stderr_tail` truncation.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sandbox/builtin_runner.py backend/faren/sandbox/__init__.py backend/tests/test_sandbox_contract.py
git commit -m "feat(sandbox): add closed-registry BuiltinExtractorRunner over SnapshotReader and shared contract suite"
```

---

### Task 10: Hand-Written Fixture Announcements Extractor (`BeautifulSoup` + `lxml`)

**Files:**
- Create: `backend/faren/sources/builtin_extractors.py`
- Test: `backend/tests/test_builtin_extractors.py`

**Interfaces:**
- Consumes: `faren.sources.models.{SourceSpec, FetchPlan, BuiltinExtractorRef}`, `faren.sandbox.base.SnapshotReader`, `faren.records.models.{RecordSchema, FieldDef, Expectations, validate_record_batch}`, `faren.sandbox.builtin_runner.{BuiltinExtractorRegistry, BuiltinLogCallback}`
- Produces:
  - `FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID: str = "fixture_announcements_v1"`
  - `build_fixture_announcements_schema() -> RecordSchema`
  - `build_fixture_announcements_spec(seed_url: str) -> SourceSpec`
  - `extract_fixture_announcements(reader: SnapshotReader, log: BuiltinLogCallback) -> list[dict[str, Any]]`
  - `create_default_builtin_registry() -> BuiltinExtractorRegistry`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_builtin_extractors.py`:
```python
def test_extract_fixture_html_via_snapshot_reader_for_all_modes(tmp_path):
    # Save rendered fixture HTML for v1, v2, v3_empty, v3_layout, v3_keydrift, bulk_rotation into SnapshotStore (L1, no sockets)
    # Invoke extract_fixture_announcements(store.open_reader(bundle), log)
    # v1 -> 6 valid records passing validate_record_batch (fill_rate == 1.0, absolute http:// urls)
    # v2 -> 6 valid records with SCH-2026-07 added, SCH-2026-06 absent, updated stipend/deadline/views_text
    # v3_empty -> [] cleanly (no exception)
    # v3_layout -> raises ValueError (missing expected container / required fields)
    # v3_keydrift -> 6 valid records with LEGACY-01..06 IDs and identical titles/stipends/deadlines to v1
    # bulk_rotation -> 6 valid records with AUTUMN-01..06 IDs
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_builtin_extractors.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/sources/builtin_extractors.py`**

- Schema fields: `id` (`str`, required, `track_changes=True`), `title` (`str`, required, `track_changes=True`), `deadline` (`date`, required, `track_changes=True`), `stipend` (`int`, required, `track_changes=True`), `url` (`url`, required, `track_changes=True`), `views_text` (`str`, required=False, `track_changes=False`); `record_key=["id"]`; `Expectations(min_records=1, can_be_empty=False, max_drop_ratio=0.7, max_churn_ratio=0.7)`.
- `extract_fixture_announcements` reads HTML strictly via `reader.read_text(doc)` (NEVER calling `Path(doc.raw_bytes_path)` directly), parses with `BeautifulSoup(html, "lxml")`, requires `<section id="announcements-list">` (raises `ValueError` if absent — catching `v3_layout`), extracts each `<article class="announcement-card">`, parses `stipend` as `int`, and resolves `urljoin(doc.url, href)` to absolute `http(s)` URLs.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sources/builtin_extractors.py backend/tests/test_builtin_extractors.py
git commit -m "feat(sources): add hand-written fixture announcements extractor over SnapshotReader"
```

---

### Task 11: Pure Deterministic Diff Engine (Baseline, `new`, `changed`, `track_changes`, `gone`)

**Files:**
- Create: `backend/faren/records/diff.py`
- Test: `backend/tests/test_records_diff.py`

**Interfaces:**
- Consumes: `faren.ids.new_ulid`, `faren.records.models.{Record, RecordSchema}`, `faren.radar.models.ChangeEvent`
- Produces:
  - `DiffOutcome` (frozen dataclass: `is_baseline: bool`, `next_records: list[Record]`, `change_events: list[ChangeEvent]`, `new_keys: list[str]`, `changed_keys: list[str]`, `gone_keys: list[str]`, `prior_active_count: int`, `churn_ratio: float`, `key_overlap: float | None`)
  - `compute_record_diff(previous_records: Sequence[Record], current_validated: Sequence[tuple[str, dict[str, Any]]], *, schema: RecordSchema, source_id: str, run_id: str, now: datetime, baseline_established: bool, alert_on_gone: bool = False) -> DiffOutcome`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_records_diff.py`:
```python
def test_baseline_run_marks_active_and_emits_zero_events(): ...
def test_subsequent_run_detects_new_changed_and_ignores_untracked_fields():
    # Only fields with track_changes=True trigger ChangeEvent(kind="changed"); volatile field updates silently
def test_missing_record_marked_gone_preserves_timestamps_and_silent_by_default():
    # Missing active record becomes status="gone", keeps original first_seen & last_seen; alert_on_gone=False -> 0 gone events; True -> 1
def test_reappearing_gone_record_preserves_original_first_seen():
    # Previously gone record returning -> status="active", original first_seen preserved, last_seen=now, emits kind="new" (Review Focus #1)
def test_churn_ratio_and_key_overlap_calculations():
    # 6 prior active, 6 new + 6 gone -> churn_ratio == 1.0, key_overlap == 0.0
    # 6 prior active, 6 new + 0 gone -> churn_ratio == 0.0 (growth alone is NOT simultaneous new+gone)
    # 6 prior active, 1 new + 1 gone -> churn_ratio == 1/6, key_overlap == 5/6
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_records_diff.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/records/diff.py`**

- Pure function (zero DB, zero I/O, imports `new_ulid` from `faren.ids`). Reject naive `now` (normalize to UTC).
- Compute `next_records`, `change_events`, `new_keys`, `changed_keys`, `gone_keys`, `churn_ratio = min(len(new_keys), len(gone_keys)) / prior_active_count` (when `prior_active_count > 0` else `0.0`), and `key_overlap`.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/records/diff.py backend/tests/test_records_diff.py
git commit -m "feat(records): add pure deterministic diff engine with baseline silence and gone semantics"
```

---

### Task 12: Mass-Churn Quarantine Exit Paths & Low/Zero-Record Anomaly Guard (Pure L1)

**Files:**
- Create: `backend/faren/records/quarantine.py`
- Test: `backend/tests/test_records_quarantine.py`

**Interfaces:**
- Consumes: `faren.ids.new_ulid`, `faren.records.diff.DiffOutcome`, `faren.records.models.{Record, RecordSchema, Expectations}`, `faren.radar.models.ChangeEvent`
- Produces:
  - `AnomalyKind = Literal["clean", "low_record_suspect", "key_drift", "bulk_rotation"]`
  - `AnomalyDecision` (frozen dataclass: `kind: AnomalyKind`, `apply_diff: bool`, `events: list[ChangeEvent]`, `non_key_match_ratio: float | None`, `reason: str`)
  - `KEY_DRIFT_MATCH_THRESHOLD: float = 0.5`, `MIN_PRIOR_RECORDS_FOR_CHURN_GUARD: int = 5`
  - `select_fingerprint_fields(schema: RecordSchema, record_key: Sequence[str]) -> list[str]`
  - `evaluate_run_anomaly(previous_records: Sequence[Record], current_validated: Sequence[tuple[str, dict[str, Any]]], diff: DiffOutcome, *, schema: RecordSchema, record_key: list[str], expectations: Expectations, baseline_established: bool, rolling_median_count: float | None, source_id: str, run_id: str, now: datetime) -> AnomalyDecision`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_records_quarantine.py`:
```python
def test_initial_zero_record_run_respects_can_be_empty():
    # baseline_established=False, 0 records, can_be_empty=False -> low_record_suspect, apply_diff=False, events=[]
    # baseline_established=False, 0 records, can_be_empty=True -> clean, apply_diff=True, events=[]

def test_low_or_zero_record_anomaly_skips_diff():
    # baseline_established=True, 0 records (v3_empty) -> low_record_suspect, apply_diff=False, events=[]
    # below expectations.min_records or drop > max_drop_ratio vs rolling_median_count -> low_record_suspect

def test_mass_churn_key_drift_holds_diff_and_emits_incident_event():
    # 6 prior active, 6 new with rewritten keys & URLs + identical title/stipend/deadline -> kind="key_drift",
    # apply_diff=False, len(events) == 1, events[0].kind == "incident", events[0].quarantined is True, non_key_match_ratio == 1.0

def test_mass_churn_bulk_rotation_applies_diff_with_single_bulk_summary_event():
    # 6 prior active, 6 completely different seasonal items -> kind="bulk_rotation", apply_diff=True,
    # len(events) == 1, events[0].kind == "bulk_summary", events[0].quarantined is False

def test_fingerprint_field_selection_fallback_and_no_non_key_non_url_fields():
    # Primary: non-key, track_changes=True, type != "url"
    # Fallback: non-key, type != "url" (when all non-key fields have track_changes=False)
    # Empty (only key + url fields exist) -> cannot prove key_drift, classifies as bulk_rotation

def test_mass_churn_guard_does_not_trigger_below_five_prior_records():
    # 4 prior active with 100% churn -> kind="clean", apply_diff=True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_records_quarantine.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/records/quarantine.py`**

- Check low/zero-record anomaly first (spec §3.6 #3).
- Check deterministic mass-churn quarantine second (`baseline_established`, `prior_active_count >= 5`, `diff.churn_ratio > expectations.max_churn_ratio`).
- Implement exact `select_fingerprint_fields` per spec §3.6 (primary: non-key + `track_changes=True` + `type != "url"`; fallback: non-key + `type != "url"`; empty → `bulk_rotation`).
- Multiset intersection match ratio `>= 0.5` → `kind="key_drift"`, `apply_diff=False`, 1 `ChangeEvent(kind="incident", quarantined=True, record_key=None, after={"reason": "key_drift", ...})`; `< 0.5` → `kind="bulk_rotation"`, `apply_diff=True`, 1 `ChangeEvent(kind="bulk_summary", quarantined=False, record_key=None, after={"reason": "bulk_rotation", ...})`.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/records/quarantine.py backend/tests/test_records_quarantine.py
git commit -m "feat(records): add deterministic mass-churn quarantine with incident/bulk_summary exit paths"
```

---

### Task 13: M1 Health State Machine (Pure L1)

**Files:**
- Create: `backend/faren/sources/health.py`
- Test: `backend/tests/test_sources_health.py`

**Interfaces:**
- Consumes: `faren.radar.models.HealthState`
- Produces:
  - `DEFAULT_SUSPECT_ESCALATION_THRESHOLD: int = 3`
  - `M1RunOutcome = Literal["healthy_run", "fetch_error", "extract_error", "low_record_suspect", "key_drift", "bulk_rotation"]`
  - `HealthTransition` (frozen dataclass: `previous_state: HealthState`, `next_state: HealthState`, `next_consecutive_suspect: int`, `is_stale: bool`, `state_changed: bool`, `emit_escalation_event: bool`, `reason: str`)
  - `compute_next_health(current_state: HealthState, consecutive_suspect_runs: int, *, outcome: M1RunOutcome, suspect_escalation_threshold: int = 3) -> HealthTransition`

- [ ] **Step 1: Write failing table-driven tests**

In `backend/tests/test_sources_health.py`:
```python
@pytest.mark.parametrize("state,count,outcome,exp_state,exp_count,exp_stale,exp_escalate", [
    ("healthy", 0, "healthy_run", "healthy", 0, False, False),
    ("healthy", 0, "bulk_rotation", "healthy", 0, False, False),
    ("healthy", 0, "fetch_error", "healthy", 0, False, False),
    ("suspect", 2, "fetch_error", "suspect", 2, True, False),
    ("healthy", 0, "low_record_suspect", "suspect", 1, True, False),
    ("suspect", 1, "extract_error", "suspect", 2, True, False),
    ("suspect", 2, "low_record_suspect", "needs_attention", 3, True, True),
    ("needs_attention", 3, "extract_error", "needs_attention", 4, True, False),
    ("healthy", 0, "key_drift", "needs_attention", 1, True, True),
    ("needs_attention", 1, "key_drift", "needs_attention", 2, True, False),
    ("suspect", 2, "healthy_run", "healthy", 0, False, False),
    ("needs_attention", 3, "healthy_run", "healthy", 0, False, False),
])
def test_m1_health_transition_table(...): ...
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_sources_health.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/sources/health.py`**

Implement `compute_next_health` matching the exact transition table (`is_stale = next_state != "healthy"`).

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sources/health.py backend/tests/test_sources_health.py
git commit -m "feat(sources): add pure M1 health state machine with N=3 suspect escalation and recovery"
```

---

### Task 14: Crash-Safe Single-Source Run Orchestrator, `ForbiddenLLM`, Layering Audit & Commit-Before-Publish SSE

**Files:**
- Create: `backend/faren/testing/forbidden_llm.py`
- Create: `backend/faren/sources/orchestrator.py`
- Test: `backend/tests/test_source_orchestrator.py`

**Interfaces:**
- Consumes: `faren.ids.new_ulid`, `faren.events.{EventPublisher, make_*}`, `faren.storage.db.Database`, `faren.storage.repositories.*`, `faren.fetch.http_fetcher.{Tier1HttpFetcher, FetchError}`, `faren.fetch.snapshot_store.SnapshotStore`, `faren.sandbox.base.{SandboxRunner, SandboxRequest}`, `faren.records.models.validate_record_batch`, `faren.records.diff.compute_record_diff`, `faren.records.quarantine.evaluate_run_anomaly`, `faren.sources.health.compute_next_health`
- Produces:
  - `faren.testing.forbidden_llm.ForbiddenLLM` (raises `AssertionError("LLM invocation is forbidden in M1")` on any call or attribute access)
  - `SourceNotFoundError(Exception)`, `RunAlreadyInProgressError(Exception)`
  - `SourceRunOrchestrator(db, fetcher, snapshot_store, sandbox_runner, event_publisher: EventPublisher, *, llm=None, clock=...)` with `async def run_source(self, source_id: str) -> RunResult`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_source_orchestrator.py`:
```python
async def test_orchestrator_publishes_sse_strictly_after_sqlite_commit(tmp_path):
    # Spy EventPublisher opens a separate read-only sqlite3 connection inside publish(event)
    # and asserts committed rows are ALREADY visible on disk for every emitted event (Review Focus #3)

async def test_orchestrator_finalizes_interrupted_run_on_unexpected_exception(tmp_path):
    # Inject crashing snapshot_store raising OSError("disk full") mid-run
    # Asserts runs.status == "interrupted", finished_at set, run.finished published, lock released (Review Focus #3)

async def test_orchestrator_rejects_concurrent_run_for_same_source_with_conflict(tmp_path):
    # Slow fake fetcher holds first run open; second concurrent run_source raises RunAlreadyInProgressError (Review Focus #4)

async def test_orchestrator_forbidden_llm_zero_sdk_imports_and_clean_layering(tmp_path):
    # Inject ForbiddenLLM(); verify baseline + v2 + key_drift + bulk + v3_empty + v3_layout + fetch_error
    # AST scan asserts: (1) faren/fetch, faren/records, faren/sources never import openai or anthropic;
    # (2) domain packages (ids, time, events, records, fetch, sandbox, sources, storage) never import faren.api
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_source_orchestrator.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `forbidden_llm.py` and `orchestrator.py`**

- Enforce non-blocking per-source `asyncio.Lock` check (`if lock.locked(): raise RunAlreadyInProgressError(...)`).
- Wrap execution after persisting initial `runs(status="running")` in `try ... except BaseException`: if any unhandled exception occurs before terminal persistence, persist `runs(status="interrupted", finished_at=now, error_message=...)` in `await db.run(...)`, publish terminal `run.finished(status="interrupted", ...)`, and re-raise (always releasing the lock cleanly).
- Stage commit-before-publish strictly:
  1. Insert `runs(status="running")` in `await db.run(...)` → publish `run.started`.
  2. Fetch via `fetcher.fetch_plan`; on `FetchError`, persist `runs(status="fetch_error")` in `await db.run(...)` without mutating records/health → publish `fetch.completed(status="fetch_error")` + `run.finished`.
  3. Persist snapshot bytes via `snapshot_store.save_bundle` + DB `SnapshotRepository.insert` in `await db.run(...)` → publish `fetch.completed(status="ok")`.
  4. Run `sandbox_runner.run(SandboxRequest(...))` + `validate_record_batch(...)`. On non-`ok` sandbox status or schema validation errors, compute `compute_next_health(..., outcome="extract_error")`, persist in one `await db.run(...)` transaction (updating source health/suspect counter, inserting 1 `ChangeEvent(kind="incident", quarantined=True)` iff `transition.emit_escalation_event`, and updating `runs`), commit → publish `extract.completed`, optional `health.changed`, `run.finished`.
  5. Compute `compute_record_diff` + `evaluate_run_anomaly` + `compute_next_health`. Map `RunStatus`: `"ok"` for `clean`/`bulk_rotation`, `"quarantined"` for `low_record_suspect` when `next_state == "suspect"`, `"extract_error"` for `extract_error` when `next_state == "suspect"`, `"needs_attention"` whenever `next_state == "needs_attention"`. Persist records (iff `decision.apply_diff`), `baseline_established=True` (iff `decision.apply_diff`), `last_healthy_bundle_id = bundle.bundle_id` (iff `transition.next_state == "healthy"`), change events (for `key_drift` or 3rd-suspect escalation, insert the single `ChangeEvent(kind="incident", quarantined=True)` iff `transition.emit_escalation_event`), source health/timestamps, and final `runs` row in ONE atomic `await db.run(...)` transaction → **AFTER COMMIT** publish `extract.completed`, `diff.computed`, optional `health.changed`, `run.finished`.
  6. Run best-effort `snapshot_store.prune_source(..., protected_bundle_ids=...)` (protecting `source.last_healthy_bundle_id`) in a follow-up `await db.run(...)`.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/testing/forbidden_llm.py backend/faren/sources/orchestrator.py backend/tests/test_source_orchestrator.py
git commit -m "feat(sources): add crash-safe orchestrator with commit-before-publish SSE, EventPublisher, and ForbiddenLLM"
```

---

### Task 15: Write-Hardened Security Guard, Startup Sweep, M1 REST API & Dynamic Origin Allowlist

**Files:**
- Modify: `backend/faren/api/security.py:1-227`
- Create: `backend/faren/api/sources_router.py`
- Modify: `backend/faren/api/app.py:26-132`
- Modify: `backend/faren/__main__.py:1-191`
- Regenerate: `frontend/openapi.json`, `frontend/src/api/generated.ts`
- Test: `backend/tests/test_api_security.py`, `backend/tests/test_api_sources.py`

**Interfaces:**
- Consumes: `faren.api.dto.*`, `faren.sources.orchestrator.{SourceRunOrchestrator, SourceNotFoundError, RunAlreadyInProgressError}`, `faren.fetch.ssrf.{FetchPolicy, parse_dev_loopback_origins}`, `faren.fetch.snapshot_store.SnapshotStore`, `faren.sources.builtin_extractors.create_default_builtin_registry`, `faren.sandbox.builtin_runner.BuiltinExtractorRunner`, `faren.storage.repositories.RunRepository`
- Produces:
  - `faren.api.security.MUTATING_HTTP_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})`
  - `faren.api.security.build_allowed_origin_ports(bind_port: int, dev_ui_port: int = 5173) -> frozenset[int]`
  - REST routes: `GET /api/sources`, `GET /api/sources/{source_id}`, `GET /api/sources/{source_id}/records?status=&limit=&cursor=`, `GET /api/sources/{source_id}/change-events?limit=&cursor=`, `POST /api/sources/{source_id}/run`
  - `create_app(..., bind_port: int = 8000, fetch_policy: FetchPolicy | None = None, snapshot_dir: Path | None = None, llm: Any = None)`

- [ ] **Step 1: Write failing security & API tests**

In `backend/tests/test_api_security.py` and `backend/tests/test_api_sources.py`:
```python
async def test_mutating_post_requires_origin_and_json_content_type():
    # POST /api/sources/src_1/run without Origin (even with Sec-Fetch-Site: same-site) -> 403
    # POST /api/sources/src_1/run with valid Origin but missing/text/plain/form-urlencoded Content-Type -> 415
    # POST /api/sources/src_1/run with Origin: http://localhost:5173 + Content-Type: application/json (and "; charset=utf-8") + "{}" -> 200
    # Dynamic bind_port=8081 allows Origin http://127.0.0.1:8081 and rejects http://127.0.0.1:8000

async def test_all_get_endpoints_are_strictly_read_only_and_cursor_paginated(tmp_path):
    # Execute GET /api/health, /api/sources, /api/sources/{id}, /records, /change-events with PRAGMA query_only=ON -> 200 OK
    # Verify next_cursor pagination on /records and /change-events

async def test_lifespan_startup_sweeps_stale_running_rows_and_exposes_dev_loopback_allow(tmp_path):
    # Pre-seed a stale 'running' row -> app lifespan start sweeps it to 'interrupted'
    # /api/health exposes sorted dev_loopback_allow list; self-port in FAREN_DEV_LOOPBACK_ORIGINS fails startup

async def test_post_run_returns_404_for_unknown_and_409_for_concurrent_run(tmp_path):
    # Unknown source -> 404; overlapping POST /run -> 409 Conflict (Review Focus #4)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_api_security.py backend/tests/test_api_sources.py -v`
Expected: FAIL.

- [ ] **Step 3: Harden `security.py`, implement `sources_router.py`, wire `app.py` & `__main__.py`, refresh OpenAPI**

- In `security.py`: for any HTTP request with `method in MUTATING_HTTP_METHODS`:
  - Require exact 1 valid `Origin` header (missing `Origin` → `403`, regardless of `Sec-Fetch-Site`).
  - Require exact 1 `Content-Type` header whose media type (before optional `;`) lowercases to `application/json` (otherwise → `415 Unsupported Media Type` JSON response).
- In `app.py`:
  - Derive default `allowed_origin_ports = build_allowed_origin_ports(bind_port)` unless explicitly overridden (`bind_port` validated `1..65535`).
  - On lifespan startup: `await db.initialize()`, run `RunRepository.sweep_stale_running`, resolve `FetchPolicy` from parameter or `parse_dev_loopback_origins(os.environ.get(FAREN_DEV_LOOPBACK_ORIGINS_ENV), self_api_port=bind_port)`, log warning if non-empty, wire `Tier1HttpFetcher`, `SnapshotStore`, `BuiltinExtractorRunner(create_default_builtin_registry(), snapshot_store.open_reader)`, and `SourceRunOrchestrator` (keeping `create_app()` disk-free for OpenAPI export).
  - Expose `dev_loopback_allow: list[str]` in `GET /api/health`.
- In `sources_router.py`: implement the 5 typed endpoints with `limit` (`1..200`, default `50`) and `cursor` pagination.
- Re-export `frontend/openapi.json` and run `npm run codegen`.

- [ ] **Step 4: Verify backend + frontend + zero OpenAPI drift**

Run:
```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend
uv run pytest -m "not docker and not llm_live" -rs
uv run python -m faren.api.export_openapi frontend/openapi.json
(cd frontend && npm run codegen && npm run typecheck && npm test && npm run build)
git diff --exit-code frontend/openapi.json frontend/src/api/generated.ts
```
Expected: PASS, `0 skipped`, zero drift.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/api/security.py backend/faren/api/sources_router.py backend/faren/api/app.py backend/faren/__main__.py backend/tests/test_api_security.py backend/tests/test_api_sources.py frontend/openapi.json frontend/src/api/generated.ts
git commit -m "feat(api): harden Origin+JSON write guard, add startup stale-run sweep, cursor REST routes, and refresh OpenAPI"
```

---

### Task 16: End-to-End L4 Fixture Integration Suite (`@pytest.mark.fixture`, Zero Mocks)

**Files:**
- Create: `backend/tests/test_l4_fixture_pipeline.py`
- Modify: `.github/workflows/ci.yml` (add explicit step running `uv run pytest -m fixture -v -rs`)

**Interfaces:**
- Consumes: `faren.testing.fixture_app.start_fixture_server`, `faren.testing.forbidden_llm.ForbiddenLLM`, `faren.api.app.create_app`, `faren.sources.builtin_extractors.build_fixture_announcements_spec`, real `uvicorn`, real `httpx`, real SQLite WAL
- Produces: Complete zero-mock L4 integration suite covering Opus D2 #1–#12 & Fable C2/note 2

- [ ] **Step 1: Write the 6 `@pytest.mark.fixture` end-to-end scenarios using pre-bound ephemeral sockets**

In `backend/tests/test_l4_fixture_pipeline.py` (all decorated `@pytest.mark.fixture`):
- Helper `start_faren_server(...)`: pre-binds `sock = socket.socket(...)` to `("127.0.0.1", 0)`, reads `actual_port = sock.getsockname()[1]`, calls `create_app(bind_port=actual_port, fetch_policy=..., llm=ForbiddenLLM())`, serves via `_FarenUvicornServer` with `sockets=[sock]`, and sends all mutating writes with `Origin: f"http://127.0.0.1:{actual_port}"` + `Content-Type: application/json` + `"{}"` (Review Focus #4).
```python
async def test_l4_baseline_and_v1_to_v2_live_diff_and_sse(tmp_path): ...
async def test_l4_key_drift_quarantine_incident_and_recovery_to_healthy(tmp_path): ...
async def test_l4_bulk_rotation_single_summary_event(tmp_path): ...
async def test_l4_v3_empty_and_v3_layout_three_suspect_escalation_and_recovery(tmp_path): ...
async def test_l4_fetch_errors_403_429_timeout_never_trigger_drift(tmp_path): ...
async def test_l4_ssrf_fixture_redirect_and_missing_allowlist_blocked(tmp_path): ...
```

- [ ] **Step 2: Run the L4 fixture suite and inspect output**

Run: `uv run pytest -m fixture -v -rs`
Expected: 6 passed, 0 skipped.

- [ ] **Step 3: Update `.github/workflows/ci.yml` to verify `fixture` test execution visibly**

Add an explicit CI step running `uv run pytest -m fixture -v -rs` (fails on 0 collected tests or any skip) alongside `uv run pytest -m "not docker and not llm_live" -rs`.

- [ ] **Step 4: Verify full backend + CI checks**

Run:
```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend
uv run pytest -m fixture -v -rs
uv run pytest -m "not docker and not llm_live" -rs
```
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/tests/test_l4_fixture_pipeline.py .github/workflows/ci.yml
git commit -m "test(l4): add zero-mock pre-bound-socket fixture pipeline suite and CI fixture gate"
```

---

### Task 17: Local M1 Demo Launcher (`uv run faren demo`) & Idempotent Seeder

**Files:**
- Create: `backend/faren/demo.py`
- Modify: `backend/faren/__main__.py`
- Modify: `pyproject.toml`, `uv.lock` (add `[project.scripts] faren = "faren.__main__:main"`)
- Test: `backend/tests/test_demo_seed.py`

**Interfaces:**
- Consumes: `faren.api.app.create_app`, `faren.testing.fixture_app.create_fixture_app`, `faren.sources.builtin_extractors.build_fixture_announcements_spec`, `faren.storage.repositories.{SourceRepository, SourceSpecRepository}`, `faren.__main__.validate_bind_host`
- Produces:
  - `DEMO_SOURCE_ID: str = "src_scholarships_demo"`
  - `async def seed_demo_source(db: Database, *, fixture_base_url: str) -> str`
  - CLI command `uv run faren demo [--port 8000] [--fixture-port 8765] [--db-path ...]` (refuses `port == fixture_port` and non-loopback hosts; starts both servers cleanly and shuts both down on `SIGINT`/`SIGTERM`; notes that post-`key_drift` recovery in M1 returns fixture to `v1`, with manual `rebaseline` queued for M4)

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_demo_seed.py`:
```python
async def test_seed_demo_source_is_idempotent(tmp_path):
    # Calling seed_demo_source twice creates exactly 1 source + 1 spec v1 with BuiltinExtractorRef

def test_demo_cli_rejects_colliding_ports_and_non_loopback_host():
    # parse_args(["demo", "--port", "8000", "--fixture-port", "8000"]) -> SystemExit
    # parse_args(["demo", "--host", "0.0.0.0"]) -> SystemExit
    # parse_args(["--port", "8000"]) keeps backwards-compatible default server invocation
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_demo_seed.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `demo.py`, update `__main__.py` and `pyproject.toml`**

- Keep `python -m faren [--host ... --port ...]` backwards compatible while supporting `python -m faren demo` (`uv run faren demo`).
- Run both `_FarenUvicornServer` (Faren API with `bind_port=args.port`, `dev_loopback_allow={("127.0.0.1", args.fixture_port)}`, and seeded demo source) and the standalone fixture `uvicorn.Server` on `127.0.0.1:{args.fixture_port}` concurrently via `asyncio.gather`, propagating `SIGINT`/`SIGTERM` cleanly to both servers, and print exact `curl` snippets for toggling fixture modes (`v1`, `v2`, `v3_keydrift`, `bulk_rotation`, `v3_empty`, `v3_layout`).

- [ ] **Step 4: Verify full backend + frontend + zero OpenAPI drift**

Run:
```bash
uv sync --frozen --dev
uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend
uv run pytest -m "not docker and not llm_live" -rs
(cd frontend && npm run typecheck && npm test && npm run build)
```
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/demo.py backend/faren/__main__.py pyproject.toml uv.lock backend/tests/test_demo_seed.py
git commit -m "feat(cli): add uv run faren demo launcher and idempotent M1 fixture seeder"
```
