# Faren M1a — Single-Source LLM-Free Pipeline & Breakable Fixture Site Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Faren's end-to-end single-source, strictly LLM-free monitoring pipeline (`Fetch -> Snapshot -> Builtin Extract -> Deterministic Diff & Quarantine -> SQLite Persist -> Commit-Before-Publish SSE -> REST API`) and standalone local breakable fixture app, closing all M0 contract debts and passing L1 + L4 (`@pytest.mark.fixture`) with zero skipped tests.

**Architecture:** Close M0 contract debts first (`UtcDatetime`, `float`/`bool` key prohibition, `ExtractorSpec = BuiltinExtractorRef | ExtractorCode`, discriminated SSE union + frozen API DTOs, `db.py` cleanup) so TypeScript types freeze early for parallel M1b static design exploration. Build pure, zero-DB modules for SSRF validation, snapshot retention, deterministic diff, mass-churn quarantine, and M1 health transitions; connect them in a single-transaction `SourceRunOrchestrator` that publishes SSE invalidation events strictly after SQLite commits, verified end-to-end against a deterministic standalone fixture FastAPI server with zero mocks and a `ForbiddenLLM` guard.

**Tech Stack:** Python 3.12, `uv`, `ruff`, `mypy --strict` (`pydantic.mypy`), FastAPI, Uvicorn, Pydantic v2, SQLite WAL (`0002_core_tables.sql`), `httpx`, `beautifulsoup4` + `lxml`, `pytest` + `pytest-asyncio` (zero-skip hook, `@pytest.mark.fixture`), TypeScript + `openapi-typescript` + Vitest.

**Spec:** `docs/spec/architecture.md` (Approved v1.3) · `docs/adr/001-docker-sandbox-transport.md` · `docs/adr/002-llm-router-patch-protocol.md`

## Global Constraints

- Python 3.12+, `uv`, `ruff check .`, `ruff format --check .`, `mypy --strict backend` must pass cleanly after every task.
- Zero skipped tests: `uv run pytest -m "not docker and not llm_live" -rs` enforces `0 skipped` via `backend/tests/conftest.py` (`--strict-markers`).
- Zero LLM invocations in M1a: `faren.fetch`, `faren.records`, and `faren.sources` MUST NEVER import `openai` or `anthropic`; all L4 end-to-end runs execute with `ForbiddenLLM` injected (raising on any access).
- Zero host `exec()`/`eval()`/`compile()`/`importlib` on extractor code or DB strings; `BuiltinExtractorRunner` resolves only statically registered in-code callables via `BuiltinExtractorRef` and rejects `ExtractorCode` with `SandboxConfigurationError`.
- Canonical key normalization is strictly Unicode NFC + trim + internal whitespace collapse (case-preserving, NEVER `.lower()`); `float` and `bool` fields are forbidden in `record_key`.
- All contract timestamps use shared `UtcDatetime` (naive datetimes rejected, normalized to UTC); SQLite stores timestamps in canonical fixed-width format `YYYY-MM-DDTHH:MM:SS.ffffffZ`.
- All state-mutating endpoints (`POST`, `PUT`, `PATCH`, `DELETE`, including bodyless triggers sending `{}`) REQUIRE an allowlisted `Origin` header (derived from `{actual_bind_port, 5173}`) and `Content-Type: application/json`; `GET`/`HEAD` endpoints NEVER mutate SQLite.
- SSRF guard blocks all non-`http(s)` schemes and all non-public IPs; the sole local-fixture exception is startup-only, immutable `FetchPolicy.dev_loopback_allow` parsed from literal `ip:port` env var `FAREN_DEV_LOOPBACK_ORIGINS` (hostnames and Faren's own API bind port refused).
- SSE invalidation events carry `source_id` and `run_id` and MUST be published strictly **after** the owning SQLite transaction commits.
- No background scheduler (`asyncio` loop arrives in M3), no Docker runner (M2), no LLM calls (M2), no `👍/👎` feedback (M3), no frontend UI redesign (M1b).
- Commit messages and code/comments in English; zero AI/agent attribution trailers (`Co-Authored-By`, etc.).

## Review Focus

1. **Reappearing `gone` record preserves original `first_seen`:** When a key marked `gone` in `v2` reappears in a later run (`v1 -> v2 -> v1`), `records` MUST reactivate it to `status="active"`, preserve its original `first_seen`, update `last_seen`, and emit a single `"new"` event without violating `UNIQUE(source_id, record_key)` — pinned in Task 4 & Task 11.
2. **DNS rebinding & IPv4-mapped IPv6 redirect bypass:** A target resolving to a public IP on hop 1 that redirects to `::ffff:169.254.169.254`, `169.254.169.254`, or rebinds to `10.0.0.1` on hop 2 MUST be blocked before opening any socket — pinned in Task 5 & Task 6.
3. **Commit-before-publish SSE visibility race:** An SSE subscriber querying SQLite immediately inside `EventBus.publish()` MUST observe already-committed `runs`, `records`, `change_events`, and `sources` rows — pinned in Task 14.
4. **Concurrent double-click on `POST /api/sources/{id}/run`:** Overlapping manual triggers for the same source MUST NOT interleave diffs or double-increment `consecutive_suspect_runs`; the second concurrent request receives `409 Conflict` deterministically — pinned in Task 14 & Task 15.
5. **Path traversal in `SnapshotStore` & pinned snapshot retention:** Any `source_id`/`bundle_id` containing `..`, `/`, or `\` MUST raise `ValueError` before touching disk, and pinned snapshots older than 30 days outside the latest 50 MUST NEVER be pruned — pinned in Task 7.

---

## File Structure

| Path | Responsibility | Task |
|---|---|---|
| `backend/faren/time.py` | Shared `UtcDatetime` type + fixed-width SQLite UTC format/parse | 1 |
| `backend/faren/records/models.py` | `UtcDatetime` adoption + forbid `float`/`bool` in `record_key` | 1 |
| `backend/faren/radar/models.py` | `UtcDatetime` adoption on `ChangeEvent` & `RunResult` | 1 |
| `backend/faren/storage/db.py` | Prune dead `autocommit=True`/legacy branches; UTC migration timestamps | 1 |
| `backend/faren/sources/models.py` | `BuiltinExtractorRef \| ExtractorCode` union, `frozen=True`, `UtcDatetime`, key check | 2 |
| `backend/faren/sources/patch.py` | Adapt to `SourceSpec.extractor`; reject code patches on builtin specs | 2 |
| `backend/faren/sandbox/base.py` | `SandboxRequest.extractor: ExtractorSpec` + `frozen=True` | 2 |
| `backend/faren/testing/local_runner.py` | Enforce `ExtractorCode`-only execution on `LocalTestRunner` | 2 |
| `backend/faren/api/events_models.py` | Discriminated `SSEEvent` union for M1 types + `UtcDatetime` | 3 |
| `backend/faren/api/dto.py` | Frozen M1 REST DTOs + `HealthResponse` with `dev_loopback_allow` | 3 |
| `frontend/openapi.json`, `frontend/src/api/generated.ts`, `frontend/src/api/sseClient.ts` | Narrowed TS discriminated SSE union + codegen freeze | 3, 15 |
| `backend/faren/storage/migrations/0002_core_tables.sql` | Core tables (`sources`, `source_specs`, `snapshots`, `records`, `change_events`, `runs`) | 4 |
| `backend/faren/storage/repositories.py` | Transactional sync repositories over `sqlite3.Connection` | 4 |
| `backend/faren/fetch/ssrf.py` | `FetchPolicy`, `FAREN_DEV_LOOPBACK_ORIGINS`, IP classifier, injected DNS resolver | 5 |
| `backend/faren/fetch/http_fetcher.py` | SSRF-pinned `httpx` transport (SNI/Host), manual redirect loop, byte cap, pagination | 6 |
| `backend/faren/fetch/snapshot_store.py` | Atomic disk snapshot store, path guard, 30d/50/pin retention pruner | 7 |
| `backend/faren/testing/fixture_app.py` | Standalone deterministic breakable fixture FastAPI server (`v1`..`redirect_ssrf`) | 8 |
| `backend/faren/sandbox/builtin_runner.py` | Closed-registry `BuiltinExtractorRunner` (`SandboxRunner` Protocol) | 9 |
| `backend/faren/sources/builtin_extractors.py` | Hand-written fixture announcements extractor (`BeautifulSoup` + `lxml`) + default registry | 10 |
| `backend/faren/records/diff.py` | Pure deterministic diff engine (baseline, `new`/`changed`/`gone`, `track_changes`, `churn_ratio`) | 11 |
| `backend/faren/records/quarantine.py` | Pure mass-churn exit paths (`key_drift` / `bulk_rotation`) & low/zero-record guard | 12 |
| `backend/faren/sources/health.py` | Pure M1 health transition table (`healthy`/`suspect`/`needs_attention`, `N=3`, recovery) | 13 |
| `backend/faren/testing/forbidden_llm.py`, `backend/faren/sources/orchestrator.py` | `ForbiddenLLM` guard + single-transaction `SourceRunOrchestrator` (commit-before-publish) | 14 |
| `backend/faren/api/security.py`, `backend/faren/api/sources_router.py`, `backend/faren/api/app.py`, `backend/faren/__main__.py` | Mandatory `Origin`+JSON write guard, dynamic bind-port allowlist, M1 REST routes | 15 |
| `backend/tests/test_l4_fixture_pipeline.py` | Zero-mock end-to-end L4 integration suite (`@pytest.mark.fixture`) | 16 |
| `backend/faren/demo.py` | `uv run faren demo` local launcher + idempotent demo source seeder | 17 |

---

### Task 1: Shared `UtcDatetime`, `float`/`bool` Key Prohibition, and `db.py` Cleanup

**Files:**
- Create: `backend/faren/time.py`
- Modify: `backend/faren/records/models.py:14-182,239-262`
- Modify: `backend/faren/radar/models.py:38-177`
- Modify: `backend/faren/storage/db.py:82-184`
- Test: `backend/tests/test_time.py`, `backend/tests/test_records_models.py`, `backend/tests/test_radar_models.py`, `backend/tests/test_storage_db.py`

**Interfaces:**
- Consumes: M0 `records/models.py`, `radar/models.py`, `storage/db.py`
- Produces:
  - `faren.time.UtcDatetime` (Pydantic annotated type rejecting naive datetimes and normalizing aware datetimes to `datetime.UTC`)
  - `faren.time.SQLITE_UTC_FORMAT: str = "%Y-%m-%dT%H:%M:%S.%fZ"`
  - `faren.time.format_sqlite_utc(dt: datetime) -> str`
  - `faren.time.parse_sqlite_utc(raw: str) -> datetime`
  - `faren.records.models.DISALLOWED_KEY_FIELD_TYPES: frozenset[FieldType] = frozenset({"float", "bool"})`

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

def test_record_change_event_run_result_reject_naive_datetimes():
    # Record, ChangeEvent, RunResult raise ValidationError on naive datetime

def test_apply_migration_requires_pep249_autocommit_false(tmp_path):
    # open_connection opens autocommit=False; passing an autocommit=True connection raises RuntimeError
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_time.py backend/tests/test_records_models.py backend/tests/test_radar_models.py backend/tests/test_storage_db.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'faren.time'` / assertion failures).

- [ ] **Step 3: Implement `faren/time.py` and update `records/models.py`, `radar/models.py`, `storage/db.py`**

- Implement `validate_utc_datetime(value: datetime) -> datetime` (checking `value.tzinfo is not None and value.utcoffset() is not None`, returning `value.astimezone(UTC)`), `UtcDatetime = Annotated[datetime, AfterValidator(validate_utc_datetime)]`, `format_sqlite_utc(dt: datetime) -> str` (rejects naive `dt`, formats `dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")`), and `parse_sqlite_utc(raw: str) -> datetime` (requires trailing `Z` and returns UTC-aware `datetime`).
- In `records/models.py`: replace `datetime` with `UtcDatetime` on `Record.first_seen`/`last_seen`; in `_validate_key_definition`, reject `field_def.type in DISALLOWED_KEY_FIELD_TYPES` (`"float"`, `"bool"`); in `normalize_key_value`, reject `isinstance(value, (bool, float))` with `ValueError`. Update any existing M0 test fixtures that passed naive datetimes to use `tzinfo=UTC`.
- In `radar/models.py`: replace `datetime` with `UtcDatetime` on `ChangeEvent.created_at` and `RunResult.started_at`/`finished_at`.
- In `storage/db.py`: delete the dead `conn.autocommit is True` and legacy `LEGACY_TRANSACTION_CONTROL` branches from `_apply_single_migration` and `run_migrations`; explicitly raise `RuntimeError` if `conn.autocommit is not False`; record `applied_at` using `format_sqlite_utc(datetime.now(UTC))`.

- [ ] **Step 4: Verify full backend suite + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/time.py backend/faren/records/models.py backend/faren/radar/models.py backend/faren/storage/db.py backend/tests/test_time.py backend/tests/test_records_models.py backend/tests/test_radar_models.py backend/tests/test_storage_db.py
git commit -m "feat(contracts): add shared UtcDatetime, forbid float/bool record keys, and prune dead db.py branches"
```

---

### Task 2: Discriminated `ExtractorSpec` Union & Frozen Immutable Contracts

**Files:**
- Modify: `backend/faren/sources/models.py:1-433`
- Modify: `backend/faren/sources/patch.py:1-303`
- Modify: `backend/faren/sandbox/base.py:55-117`
- Modify: `backend/faren/testing/local_runner.py:133-266`
- Test: `backend/tests/test_sources_models.py`, `backend/tests/test_sources_patch.py`, `backend/tests/test_sandbox_local.py`

**Interfaces:**
- Consumes: `faren.time.UtcDatetime`, `faren.records.models.DISALLOWED_KEY_FIELD_TYPES`
- Produces:
  - `faren.sources.models.BuiltinExtractorRef(kind: Literal["builtin"] = "builtin", builtin_id: str)` (`frozen=True`, `builtin_id` matches `^[a-z][a-z0-9_-]{0,63}$`)
  - `faren.sources.models.ExtractorCode(kind: Literal["code"] = "code", source: str)` (`frozen=True`, non-blank)
  - `faren.sources.models.ExtractorSpec = Annotated[BuiltinExtractorRef | ExtractorCode, Field(discriminator="kind")]`
  - `SourceSpec.extractor: ExtractorSpec` (`frozen=True`, replaces `extractor_code`)
  - `SandboxRequest.extractor: ExtractorSpec` (`frozen=True`, replaces `extractor_code`)

- [ ] **Step 1: Write failing tests**

Update and extend `test_sources_models.py`, `test_sources_patch.py`, `test_sandbox_local.py`:
```python
def test_source_spec_extractor_discriminated_union_and_frozen():
    # BuiltinExtractorRef(builtin_id="fixture_announcements_v1") round-trips JSON with kind="builtin"
    # ExtractorCode(source="def extract(b): return []") round-trips JSON with kind="code"
    # Invalid builtin_id ("../evil", "pkg.mod:fn", "Upper") rejected
    # Mutating spec.summary or req.run_id raises ValidationError (frozen=True)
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

- [ ] **Step 3: Implement `ExtractorSpec` migration across `sources/`, `sandbox/base.py`, and `testing/local_runner.py`**

- In `sources/models.py`: add `BuiltinExtractorRef` and `ExtractorCode` (both `extra="forbid", frozen=True`) and `ExtractorSpec`; replace `SourceSpec.extractor_code` with `SourceSpec.extractor: ExtractorSpec`; set `frozen=True` on `SourceSpec`, `SnapshotBundle`, `SnapshotDoc`, `FetchPlan`, `Learning`; use `UtcDatetime` on `SnapshotBundle.fetched_at`; reject `field_def.type in DISALLOWED_KEY_FIELD_TYPES` in `SourceSpec._validate_record_key_and_learnings`.
- In `sources/patch.py`: update `apply_patch_operations` so `ReplaceExtractorCodeOp` and `PatchExtractorBlocksOp` check `isinstance(spec.extractor, ExtractorCode)` (raising `PatchOperationError` on `BuiltinExtractorRef`), validate AST only when `candidate_extractor` is `ExtractorCode`, and construct `SourceSpec(..., extractor=candidate_extractor)`.
- In `sandbox/base.py`: replace `SandboxRequest.extractor_code: str` with `SandboxRequest.extractor: ExtractorSpec` and set `model_config = ConfigDict(extra="forbid", frozen=True)`.
- In `testing/local_runner.py`: update `LocalTestRunner.run` to require `isinstance(request.extractor, ExtractorCode)` (raising `SandboxConfigurationError` on `BuiltinExtractorRef`) and look up `request.extractor.source` in `self._registry`. Update existing tests for the new `extractor=ExtractorCode(source=...)` field.

- [ ] **Step 4: Verify full backend suite + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sources/models.py backend/faren/sources/patch.py backend/faren/sandbox/base.py backend/faren/testing/local_runner.py backend/tests/test_sources_models.py backend/tests/test_sources_patch.py backend/tests/test_sandbox_local.py
git commit -m "feat(contracts): replace extractor_code with discriminated ExtractorSpec union and freeze contracts"
```

---

### Task 3: Discriminated SSE Event Union, M1 API DTO Freeze & OpenAPI→TS Codegen

**Files:**
- Create: `backend/faren/api/dto.py`
- Modify: `backend/faren/api/events_models.py:1-253`
- Modify: `backend/faren/api/app.py:26-132`
- Modify: `backend/faren/api/sse.py:131-196`
- Regenerate: `frontend/openapi.json`, `frontend/src/api/generated.ts`
- Modify: `frontend/src/api/sseClient.ts`, `frontend/src/api/sseClient.test.ts`
- Test: `backend/tests/test_events_models.py`, `backend/tests/test_openapi_export.py`, `backend/tests/test_api_sse.py`

**Interfaces:**
- Consumes: `faren.time.UtcDatetime`, `faren.radar.models.{GraduationState, HealthState, ChangeKind, RunStatus}`, `faren.records.models.{RecordSchema, RecordStatus}`
- Produces:
  - Discriminated union `faren.api.events_models.SSEEvent = Annotated[SystemHeartbeatEvent | RunStartedEvent | FetchCompletedEvent | ExtractCompletedEvent | DiffComputedEvent | HealthChangedEvent | RunFinishedEvent, Field(discriminator="type")]`
  - Typed payloads: `HeartbeatPayload`, `RunStartedPayload`, `FetchCompletedPayload`, `ExtractCompletedPayload`, `DiffComputedPayload`, `HealthChangedPayload`, `RunFinishedPayload`
  - Factory helpers: `make_heartbeat_event`, `make_run_started_event`, `make_fetch_completed_event`, `make_extract_completed_event`, `make_diff_computed_event`, `make_health_changed_event`, `make_run_finished_event`, `parse_sse_event(raw: str | dict[str, Any]) -> SSEEvent`
  - Frozen API DTOs in `faren.api.dto`: `HealthResponse` (with `dev_loopback_allow: list[str]`), `SourceSummaryDTO`, `SourceDetailDTO`, `RecordDTO`, `RecordsListResponse`, `ChangeEventDTO`, `ChangeEventsListResponse`, `RunTriggerRequest`, `RunTriggerResponse`

- [ ] **Step 1: Write failing backend and TypeScript narrowing tests**

In `backend/tests/test_events_models.py`, `backend/tests/test_openapi_export.py`, and `frontend/src/api/sseClient.test.ts`:
```python
def test_sse_event_discriminated_union_validates_per_type_payload_and_utc_ts():
    # Each M1 event type parses into its concrete subclass; wrong payload fields for type raise ValidationError
    # Naive ts or naive HeartbeatPayload.server_time raises ValidationError
    # All non-heartbeat M1 events require non-blank source_id AND run_id

def test_openapi_schema_exposes_discriminated_sse_event_union_and_m1_dtos():
    # Exported openapi.json components.schemas contains SSEEvent with oneOf + discriminator "type",
    # all 7 event/payload models, and SourceDetailDTO/RecordDTO/ChangeEventDTO
```
In `frontend/src/api/sseClient.test.ts`:
```ts
it("narrows SSEEvent.payload by event.type in generated TypeScript types", () => {
  // Compile-time narrowing check:
  // if (event.type === "diff.computed") { const n: number = event.payload.new_count; ... }
  // if (event.type === "health.changed") { const s: string = event.payload.new_state; ... }
  // Runtime parseSSEEvent rejects diff.computed missing new_count
});
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_events_models.py backend/tests/test_openapi_export.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement discriminated `SSEEvent`, `api/dto.py`, OpenAPI export, and `sseClient.ts`**

- In `events_models.py`: define base `_BaseSSEEvent` (`extra="forbid", frozen=True`, `v: Literal[1] = 1`, `event_id` ULID, `ts: UtcDatetime`, `radar_id: str | None = None`), `SystemHeartbeatEvent` (`source_id: None = None`, `run_id: None = None`, `type: Literal["system.heartbeat"] = "system.heartbeat"`, `payload: HeartbeatPayload`), and the 6 concrete M1 domain event classes (`source_id: str`, `run_id: str` non-blank required, concrete typed `payload`), combined into `SSEEvent` discriminated on `"type"`. Keep `SSEEventType` aligned to the active M1 event literal set.
- In `api/dto.py`: define frozen `extra="forbid"` DTO models:
  - `HealthResponse(status="ok", version, db_journal_mode, schema_version, dev_loopback_allow: list[str] = [])`
  - `SourceSummaryDTO(source_id, name, seed_url, active_spec_version, graduation_state, health_state, is_stale, baseline_established, consecutive_suspect_runs, active_record_count, last_run_at, last_healthy_at)`
  - `SourceDetailDTO` extending summary with `record_schema: RecordSchema`, `record_key: list[str]`, `last_run_status: RunStatus | None`, `last_error_message: str | None`
  - `RecordDTO(record_key, data, status: RecordStatus, first_seen: UtcDatetime, last_seen: UtcDatetime)` & `RecordsListResponse(source_id, is_stale, records: list[RecordDTO])`
  - `ChangeEventDTO(event_id, source_id, run_id, record_key, kind: ChangeKind, changed_fields, before, after, quarantined, created_at: UtcDatetime)` & `ChangeEventsListResponse(source_id, events: list[ChangeEventDTO])`
  - `RunTriggerRequest()` (`extra="forbid"`, accepts `{}`) & `RunTriggerResponse(run_id, source_id, status: RunStatus, records_extracted, changes_detected, health_state: HealthState, is_stale: bool, duration_ms: float)`
- In `api/app.py`: register `SSEEvent` (via `TypeAdapter(SSEEvent)` / `models_json_schema` for all union members + `SSEEvent` `oneOf` with `discriminator: {"propertyName": "type"}`) and M1 DTO schemas in `_FarenFastAPI.openapi()`; export `frontend/openapi.json` and run `npm run codegen`.
- In `frontend/src/api/sseClient.ts`: update `parseSSEEvent` to validate per-type payloads for all 7 active M1 event types using the narrowed generated union types from `./generated`.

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
git add backend/faren/api/dto.py backend/faren/api/events_models.py backend/faren/api/app.py backend/faren/api/sse.py backend/tests/test_events_models.py backend/tests/test_openapi_export.py frontend/openapi.json frontend/src/api/generated.ts frontend/src/api/sseClient.ts frontend/src/api/sseClient.test.ts
git commit -m "feat(api): freeze M1 DTO contracts and discriminated SSEEvent union with narrowed TS codegen"
```

---

### Task 4: SQLite Migration `0002_core_tables.sql` & Transactional Repositories

**Files:**
- Create: `backend/faren/storage/migrations/0002_core_tables.sql`
- Create: `backend/faren/storage/repositories.py`
- Test: `backend/tests/test_storage_repositories.py`

**Interfaces:**
- Consumes: `faren.storage.db.{Database, open_connection, run_migrations}`, `faren.time.{format_sqlite_utc, parse_sqlite_utc}`, `faren.sources.models.{SourceSpec, SnapshotBundle}`, `faren.records.models.Record`, `faren.radar.models.{ChangeEvent, RunResult, GraduationState, HealthState}`
- Produces:
  - Migration `0002_core_tables.sql` defining `sources`, `source_specs`, `snapshots`, `records`, `change_events`, `runs`
  - `SourceRow` (frozen model/dataclass mirroring `sources` row) & `SnapshotRow`
  - `SourceRepository`, `SourceSpecRepository`, `SnapshotRepository`, `RecordRepository`, `ChangeEventRepository`, `RunRepository` (all accepting `sqlite3.Connection` directly so callers own transaction boundaries via `await db.run(...)`)

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_storage_repositories.py`:
```python
def test_migration_0002_is_idempotent_and_enforces_uniques_and_fks(tmp_path):
    # Applying migrations twice succeeds; duplicate (source_id, version) in source_specs raises IntegrityError
    # Duplicate (source_id, record_key) in records raises IntegrityError
    # Unknown source_id in records/runs/snapshots raises IntegrityError (PRAGMA foreign_keys=ON)

def test_repositories_round_trip_and_chronological_utc_ordering(tmp_path):
    # Insert source + spec v1 + snapshot + records + change_events + run; read back exact typed objects
    # Change events ordered DESC by created_at match fixed-width UTC chronological order
    # Upserting a previously 'gone' record back to 'active' preserves first_seen (Review Focus #1)
    # Raising inside db.run(...) rolls back all partial writes atomically
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_storage_repositories.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `0002_core_tables.sql` and `repositories.py`**

- `0002_core_tables.sql` schema:
  - `sources(source_id TEXT PRIMARY KEY, name TEXT NOT NULL, active_spec_version INTEGER NOT NULL DEFAULT 1, graduation_state TEXT NOT NULL CHECK(...), health_state TEXT NOT NULL CHECK(...), baseline_established INTEGER NOT NULL DEFAULT 0 CHECK(baseline_established IN (0, 1)), consecutive_suspect_runs INTEGER NOT NULL DEFAULT 0 CHECK(consecutive_suspect_runs >= 0), last_run_at TEXT, last_healthy_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)`
  - `source_specs(id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE, version INTEGER NOT NULL CHECK(version >= 1), spec_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(source_id, version))`
  - `snapshots(bundle_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE, fetched_at TEXT NOT NULL, bundle_json TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN (0, 1)))`
  - `records(source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE, record_key TEXT NOT NULL, data_json TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('active', 'gone')), first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, PRIMARY KEY(source_id, record_key))`
  - `change_events(event_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE, run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE, record_key TEXT, kind TEXT NOT NULL CHECK(kind IN ('new', 'changed', 'gone', 'bulk_summary')), changed_fields_json TEXT NOT NULL, before_json TEXT, after_json TEXT, quarantined INTEGER NOT NULL DEFAULT 0 CHECK(quarantined IN (0, 1)), created_at TEXT NOT NULL)`
  - `runs(run_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE, spec_version INTEGER NOT NULL, status TEXT NOT NULL CHECK(status IN ('running', 'ok', 'fetch_error', 'extract_error', 'quarantined', 'needs_attention')), started_at TEXT NOT NULL, finished_at TEXT, duration_ms REAL, records_extracted INTEGER NOT NULL DEFAULT 0, changes_detected INTEGER NOT NULL DEFAULT 0, llm_calls INTEGER NOT NULL DEFAULT 0, total_tokens INTEGER NOT NULL DEFAULT 0, health_metrics_json TEXT, error_message TEXT)`
  - Add indexes: `idx_snapshots_source_fetched`, `idx_records_source_status`, `idx_change_events_source_created`, `idx_runs_source_started`.
- `repositories.py`: implement clean, explicit-SQL CRUD helpers without committing inside repository methods (outer `Database.run()` owns commit/rollback). Include `RunRepository.recent_healthy_record_counts(conn, source_id, limit=10) -> list[int]` for rolling median calculation.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/storage/migrations/0002_core_tables.sql backend/faren/storage/repositories.py backend/tests/test_storage_repositories.py
git commit -m "feat(storage): add 0002_core_tables migration and transactional SQLite repositories"
```

---

### Task 5: SSRF Policy, IP Classifier & DNS Resolver Validator (Pure L1)

**Files:**
- Create: `backend/faren/fetch/__init__.py`
- Create: `backend/faren/fetch/ssrf.py`
- Test: `backend/tests/test_fetch_ssrf.py`

**Interfaces:**
- Consumes: stdlib `ipaddress`, `socket`, `urllib.parse`
- Produces:
  - `FAREN_DEV_LOOPBACK_ORIGINS_ENV: str = "FAREN_DEV_LOOPBACK_ORIGINS"`
  - `SSRFBlockedError(Exception)` (carries `url: str`, `reason: str`)
  - `FetchPolicy` (frozen dataclass: `dev_loopback_allow: frozenset[tuple[str, int]] = frozenset()`, `max_redirects: int = 5`, `max_response_bytes: int = 10_485_760`, `connect_timeout_s: float = 5.0`, `read_timeout_s: float = 15.0`)
  - `ResolvedTarget` (frozen dataclass: `url: str`, `scheme: Literal["http", "https"]`, `host: str`, `port: int`, `pinned_ip: str`, `host_header: str`)
  - `DNSResolver(Protocol)` (`async def resolve(self, host: str, port: int) -> list[str]`) + `SystemDNSResolver`
  - `parse_dev_loopback_origins(raw: str | None, *, self_api_port: int | None = None) -> frozenset[tuple[str, int]]`
  - `classify_ip_blocked(ip: IPv4Address | IPv6Address) -> str | None`
  - `async def validate_and_resolve_url(url: str, *, policy: FetchPolicy, resolver: DNSResolver) -> ResolvedTarget`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_fetch_ssrf.py`:
```python
@pytest.mark.parametrize("bad_url,resolved_ips", [
    ("http://127.0.0.1:8765/", ["127.0.0.1"]),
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
    ("file:///etc/passwd", []),
    ("gopher://127.0.0.1:70/", []),
])
async def test_ssrf_blocks_private_loopback_metadata_mapped_ipv6_and_schemes(...): ...

async def test_ssrf_blocks_dns_rebinding_mixed_or_second_lookup_private():
    # Resolver returning ["93.184.216.34", "10.0.0.1"] -> blocked (ALL resolved IPs must pass)
    # Resolver returning public on call 1 and private on call 2 -> call 2 blocked (Review Focus #2)

def test_parse_dev_loopback_origins_strict_literal_ip_port_and_self_port_rejection():
    # "127.0.0.1:8765,[::1]:8766" -> frozenset({("127.0.0.1", 8765), ("::1", 8766)})
    # "localhost:8765" -> raises ValueError (hostname forbidden)
    # "127.0.0.1" or "127.0.0.1:*" -> raises ValueError
    # "127.0.0.1:8000" with self_api_port=8000 -> raises ValueError (cannot SSRF self)
    # "93.184.216.34:80" -> raises ValueError (non-loopback)

async def test_dev_loopback_allow_exact_ip_port_only():
    # Policy with ("127.0.0.1", 8765): allows http://127.0.0.1:8765/a, rejects :8766 and http://localhost:8765/a
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_fetch_ssrf.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/fetch/ssrf.py`**

- Normalize IPv4-mapped IPv6 addresses (`ip.ipv4_mapped`) before checking IPv4 blocklists (`is_private`, `is_loopback`, `is_link_local`, `is_multicast`, `is_reserved`, `is_unspecified`, plus explicit CGNAT `100.64.0.0/10` network check).
- In `validate_and_resolve_url`: reject non-`http(s)` schemes, userinfo (`user:pass@host`), missing host, control chars. If host is already a literal IP, skip DNS and check directly; otherwise resolve via injected `resolver.resolve(host, port)`. Require non-empty IP list; check EVERY resolved IP — if any IP is blocked and NOT an exact `(canonical_ip, port)` member of `policy.dev_loopback_allow` (only permitted when URL host itself was a literal loopback IP, never via DNS hostname resolution!), raise `SSRFBlockedError`. Compute `host_header` (omitting default port 80/443, bracketing IPv6).

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/fetch/__init__.py backend/faren/fetch/ssrf.py backend/tests/test_fetch_ssrf.py
git commit -m "feat(fetch): add SSRF policy, IP classifier, and startup-only dev_loopback_allow validator"
```

---

### Task 6: SSRF-Pinned Tier 1 `httpx` Fetcher & Manual Redirect Loop

**Files:**
- Modify: `pyproject.toml`, `uv.lock` (promote `httpx>=0.28` and add `beautifulsoup4>=4.12`, `lxml>=5.3` to runtime `[project] dependencies`, plus `types-beautifulsoup4` to `dev`)
- Create: `backend/faren/fetch/http_fetcher.py`
- Test: `backend/tests/test_fetch_http.py`

**Interfaces:**
- Consumes: `faren.fetch.ssrf.{FetchPolicy, DNSResolver, SystemDNSResolver, ResolvedTarget, SSRFBlockedError, validate_and_resolve_url}`, `faren.sources.models.{FetchPlan, NextLinkPagination, UrlTemplatePagination}`
- Produces:
  - `FetchErrorCode = Literal["ssrf_blocked", "http_status", "timeout", "network_error", "too_many_redirects", "response_too_large", "unsupported_tier"]`
  - `FetchError(Exception)` (`code: FetchErrorCode`, `url: str`, `status_code: int | None = None`, `message: str`)
  - `FetchedDocument` (frozen dataclass: `url: str`, `status_code: int`, `content_type: str`, `raw_bytes: bytes`, `sha256: str`)
  - `Tier1HttpFetcher(policy: FetchPolicy, resolver: DNSResolver | None = None, transport: httpx.AsyncBaseTransport | None = None)` with `async def fetch_url(url: str) -> FetchedDocument` and `async def fetch_plan(plan: FetchPlan) -> list[FetchedDocument]`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_fetch_http.py`:
```python
async def test_fetcher_pins_resolved_ip_preserves_host_and_sni_for_https():
    # Mock AsyncBaseTransport records request.url (https://93.184.216.34:443/items),
    # request.headers["host"] == "example.com", request.extensions["sni_hostname"] == "example.com"

async def test_fetcher_revalidates_every_redirect_hop_and_blocks_metadata_redirect():
    # Hop 1 public 302 -> http://169.254.169.254/latest/meta-data/ raises FetchError(code="ssrf_blocked")
    # Hop 1 public 302 -> http://[::ffff:169.254.169.254]/ raises FetchError(code="ssrf_blocked") (Review Focus #2)
    # > max_redirects raises FetchError(code="too_many_redirects")

async def test_fetcher_enforces_streaming_byte_cap_and_maps_http_and_timeout_errors():
    # Stream > max_response_bytes raises FetchError(code="response_too_large")
    # HTTP 403 / 429 raises FetchError(code="http_status", status_code=403/429)
    # httpx.TimeoutException raises FetchError(code="timeout")
    # FetchPlan(tier="browser" / "pdf") raises FetchError(code="unsupported_tier")

async def test_fetcher_real_loopback_socket_requires_dev_loopback_allow():
    # Ephemeral real loopback HTTP server: default policy raises ssrf_blocked;
    # exact dev_loopback_allow succeeds and returns sha256 + bytes; redirect to wrong port raises ssrf_blocked
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_fetch_http.py -v`
Expected: FAIL.

- [ ] **Step 3: Promote `httpx` in `pyproject.toml` (`uv lock`) and implement `http_fetcher.py`**

- Move `"httpx>=0.28"` from `[dependency-groups] dev` into `[project] dependencies` and refresh `uv.lock`.
- Implement `Tier1HttpFetcher`:
  - Build pinned request URL using `target.pinned_ip` (bracketed if IPv6) and explicit `target.port`, attach `Host: target.host_header`, and for `https` set `extensions={"sni_hostname": target.host}` (so TLS SNI and hostname cert verification use the real hostname while the TCP socket connects strictly to `pinned_ip`).
  - Disable `httpx` built-in redirects (`follow_redirects=False`); manually resolve `Location` via `urljoin(current_url, location)` and re-run `validate_and_resolve_url` on every hop up to `policy.max_redirects`.
  - Stream chunks via `client.stream("GET", ...)` checking cumulative byte count against `policy.max_response_bytes` before buffering; compute lowercase hex SHA-256.
  - In `fetch_plan`: support `tier in {"static_http", "feed"}`, `UrlTemplatePagination` (capped at `plan.max_pages`), and `NextLinkPagination` (capped at `plan.max_pages`, resolving `BeautifulSoup(html, "lxml").select_one(rule.selector)` `<a href>` via `urljoin` and re-validating every next-page URL through SSRF).

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv sync --frozen --dev && uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml uv.lock backend/faren/fetch/http_fetcher.py backend/tests/test_fetch_http.py
git commit -m "feat(fetch): add SSRF-pinned Tier 1 httpx fetcher with SNI preservation and manual redirect guard"
```

---

### Task 7: SnapshotBundle Disk Store & Retention Pruner

**Files:**
- Create: `backend/faren/fetch/snapshot_store.py`
- Test: `backend/tests/test_snapshot_store.py`

**Interfaces:**
- Consumes: `faren.fetch.http_fetcher.FetchedDocument`, `faren.sources.models.{SnapshotBundle, SnapshotDoc}`, `faren.storage.repositories.{SnapshotRepository, SnapshotRow}`, `faren.api.events_models.new_ulid`
- Produces:
  - `DEFAULT_RETENTION_DAYS: int = 30`, `DEFAULT_MIN_KEEP_SNAPSHOTS: int = 50`
  - `SnapshotMeta` (frozen dataclass: `bundle_id: str`, `fetched_at: datetime`, `pinned: bool`)
  - `select_snapshots_to_prune(snapshots: Sequence[SnapshotMeta], *, now: datetime, max_age_days: int = 30, min_keep_count: int = 50) -> list[SnapshotMeta]` (pure L1 function)
  - `SnapshotStore(base_dir: Path)`:
    - `save_bundle(source_id: str, documents: Sequence[FetchedDocument], *, fetched_at: datetime, bundle_id: str | None = None) -> SnapshotBundle` (atomic write, path-traversal safe)
    - `delete_bundle_files(source_id: str, bundle_id: str) -> None`
    - `prune_source(conn: sqlite3.Connection, source_id: str, *, now: datetime, max_age_days: int = 30, min_keep_count: int = 50) -> list[str]`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_snapshot_store.py`:
```python
def test_retention_keeps_whichever_retains_more_and_never_prunes_pinned():
    # 60 unpinned snapshots all 1 day old -> prune [] (all within 30 days)
    # 60 unpinned snapshots all 40 days old -> prune oldest 10 (keep latest 50)
    # 10 unpinned snapshots all 40 days old -> prune [] (< 50 kept)
    # 60 snapshots 40 days old where oldest 2 are pinned -> prune 8 unpinned, keep both pinned (Review Focus #5)

def test_snapshot_store_atomic_write_and_path_traversal_rejection(tmp_path):
    # save_bundle writes bytes matching sha256; returned SnapshotBundle validates cleanly
    # source_id="../escape" or bundle_id="a/b" raises ValueError before touching disk (Review Focus #5)
    # prune_source deletes unpinned expired DB rows and removes their disk directories
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_snapshot_store.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/fetch/snapshot_store.py`**

- Enforce strict safe-segment regex `^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$` on `source_id` and `bundle_id`, plus verify `resolved_path.is_relative_to(base_dir.resolve())`.
- Write each document to a temp file in the bundle directory and `os.replace` into `doc_000.bin`, `doc_001.bin`, ...
- Implement pure `select_snapshots_to_prune`: sort descending by `(fetched_at, bundle_id)`; retain any snapshot if `idx < min_keep_count` OR `snapshot.pinned` OR `(now - snapshot.fetched_at) <= timedelta(days=max_age_days)`; return the rest.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/fetch/snapshot_store.py backend/tests/test_snapshot_store.py
git commit -m "feat(fetch): add atomic SnapshotBundle disk store and 30d/50/pin retention pruner"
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
  - `FixtureServerHandle` (context manager / async helper starting ephemeral-port loopback uvicorn and cleanly shutting it down, exposing `host`, `port`, `base_url`)

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_fixture_app.py`:
```python
def test_fixture_mode_switching_and_determinism():
    # GET /_fixture/mode returns {"mode": "v1"}; GET /announcements returns identical HTML on repeated calls (zero wall-clock timestamps)
    # POST /_fixture/mode {"mode": "v2"} switches mode; invalid mode returns 422
    # fetch_error_403 -> HTTP 403; fetch_error_429 -> HTTP 429; redirect_ssrf -> HTTP 302 Location http://169.254.169.254/latest/meta-data/
    # v1 renders 6 items SCH-2026-01..06; v2 adds SCH-2026-07, modifies SCH-2026-02 stipend & SCH-2026-04 deadline,
    # removes SCH-2026-06, and changes only volatile views_text on SCH-2026-01
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_fixture_app.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/testing/fixture_app.py`**

- Hardcode deterministic scholarship announcements (zero `datetime.now()`, zero randomness, stable HTML ordering):
  - `v1`: `SCH-2026-01`..`SCH-2026-06` (each with `data-id`, title, ISO `deadline`, numeric `stipend`, relative `href="/announcements/{id}"`, volatile `views_text`).
  - `v2`: exact diff from `v1` (`1 new`: `SCH-2026-07`; `2 changed`: `SCH-2026-02` stipend `1500 -> 1850`, `SCH-2026-04` deadline `2026-11-15 -> 2026-12-01`; `1 gone`: `SCH-2026-06`; `1 volatile-only`: `SCH-2026-01` `views_text` `"142 views" -> "209 views"`).
  - `v3_layout`: breaks expected DOM selectors (`<div class="redesigned-broken">` omitting required announcement attributes/titles).
  - `v3_empty`: valid announcement container with `0` rows.
  - `v3_keydrift`: identical 6 items (`title`, `deadline`, `stipend`, `views_text` identical to `v1`) with IDs renamed `LEGACY-01`..`LEGACY-06`.
  - `bulk_rotation`: 6 completely different seasonal items (`AUTUMN-01`..`AUTUMN-06`) with distinct titles, stipends, and deadlines.
  - `fetch_error_403`, `fetch_error_429`, `fetch_error_timeout` (`await asyncio.sleep(timeout_delay_s)`), `redirect_ssrf` (`RedirectResponse("http://169.254.169.254/latest/meta-data/", status_code=302)`).
- Provide `start_fixture_server(initial_mode="v1", host="127.0.0.1", port=0, timeout_delay_s=2.0)` async context manager binding strictly to loopback.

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
- Consumes: `faren.sandbox.base.{SandboxRunner, SandboxRequest, SandboxRunResult, SandboxLogEntry, SandboxLogLevel, SandboxConfigurationError}`, `faren.sources.models.{BuiltinExtractorRef, ExtractorCode, SnapshotBundle}`
- Produces:
  - `BuiltinLogCallback = Callable[[SandboxLogLevel, str], None]`
  - `BuiltinExtractorFn = Callable[[SnapshotBundle, BuiltinLogCallback], list[dict[str, Any]]]`
  - `BuiltinExtractorRegistry` (closed static registry with `register(builtin_id, fn)` and `get(builtin_id)`)
  - `BuiltinExtractorRunner(registry: BuiltinExtractorRegistry, ...)` implementing `SandboxRunner`

- [ ] **Step 1: Write failing contract & security tests**

In `backend/tests/test_sandbox_contract.py`:
```python
@pytest.mark.parametrize("runner_kind", ["builtin", "local_test"])
async def test_sandbox_runner_shared_contract(runner_kind, sample_bundle):
    # Shared contract suite (will gain "docker" in M2):
    # - ok run returns isolated JSON records + captured logs + exit_code == 0 + oom_killed == False
    # - raising extractor returns status="extractor_error", exit_code != 0, non-empty stderr_tail
    # - non-list / non-JSON output returns status="validation_error"
    # - output > max_output_bytes returns status="oversized_output"
    # - records > max_records returns status="validation_error"
    # - snapshot mutation inside extractor does not mutate caller's SnapshotBundle

async def test_builtin_runner_rejects_extractor_code_and_unknown_builtin_id(sample_bundle):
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
- Execute sync built-in extractors in `asyncio.to_thread` wrapped with `asyncio.wait_for(..., timeout=request.timeout_s)` so even slow sync functions respect timeouts; enforce JSON round-trip (`allow_nan=False`), `max_output_bytes`, `max_records`, and `stderr_tail` truncation.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sandbox/builtin_runner.py backend/faren/sandbox/__init__.py backend/tests/test_sandbox_contract.py
git commit -m "feat(sandbox): add closed-registry BuiltinExtractorRunner and shared SandboxRunner contract suite"
```

---

### Task 10: Hand-Written Fixture Announcements Extractor (`BeautifulSoup` + `lxml`)

**Files:**
- Create: `backend/faren/sources/builtin_extractors.py`
- Test: `backend/tests/test_builtin_extractors.py`

**Interfaces:**
- Consumes: `faren.sources.models.{SourceSpec, FetchPlan, BuiltinExtractorRef, SnapshotBundle}`, `faren.records.models.{RecordSchema, FieldDef, Expectations, validate_record_batch}`, `faren.sandbox.builtin_runner.{BuiltinExtractorRegistry, BuiltinLogCallback}`
- Produces:
  - `FIXTURE_ANNOUNCEMENTS_EXTRACTOR_ID: str = "fixture_announcements_v1"`
  - `build_fixture_announcements_schema() -> RecordSchema`
  - `build_fixture_announcements_spec(seed_url: str) -> SourceSpec`
  - `extract_fixture_announcements(bundle: SnapshotBundle, log: BuiltinLogCallback) -> list[dict[str, Any]]`
  - `create_default_builtin_registry() -> BuiltinExtractorRegistry`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_builtin_extractors.py`:
```python
def test_extract_fixture_html_from_disk_for_all_modes(tmp_path):
    # Render fixture HTML for v1, v2, v3_empty, v3_layout, v3_keydrift, bulk_rotation to disk files (L1, no sockets)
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
- `extract_fixture_announcements` reads UTF-8 HTML from `Path(doc.raw_bytes_path)`, parses with `BeautifulSoup(html, "lxml")`, requires `<section id="announcements-list">` (raises `ValueError` if absent — catching `v3_layout`), extracts each `<article class="announcement-card">`, parses `stipend` as `int`, resolves `urljoin(doc.url, href)` so `url` is always absolute `http://`/`https://`.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv sync --frozen --dev && uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sources/builtin_extractors.py backend/tests/test_builtin_extractors.py
git commit -m "feat(sources): add hand-written fixture announcements extractor and default builtin registry"
```

---

### Task 11: Pure Deterministic Diff Engine (Baseline, `new`, `changed`, `track_changes`, `gone`)

**Files:**
- Create: `backend/faren/records/diff.py`
- Test: `backend/tests/test_records_diff.py`

**Interfaces:**
- Consumes: `faren.records.models.{Record, RecordSchema}`, `faren.radar.models.ChangeEvent`, `faren.api.events_models.new_ulid`
- Produces:
  - `DiffOutcome` (frozen dataclass: `is_baseline: bool`, `next_records: list[Record]`, `change_events: list[ChangeEvent]`, `new_keys: list[str]`, `changed_keys: list[str]`, `gone_keys: list[str]`, `prior_active_count: int`, `churn_ratio: float`, `key_overlap: float | None`)
  - `compute_record_diff(previous_records: Sequence[Record], current_validated: Sequence[tuple[str, dict[str, Any]]], *, schema: RecordSchema, source_id: str, run_id: str, now: datetime, baseline_established: bool, alert_on_gone: bool = False) -> DiffOutcome`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_records_diff.py`:
```python
def test_baseline_run_marks_active_and_emits_zero_events(): ...
def test_subsequent_run_detects_new_changed_and_ignores_untracked_fields():
    # Only fields with track_changes=True trigger ChangeEvent(kind="changed"); volatile field updates silently in next_records
def test_missing_record_marked_gone_preserves_timestamps_and_silent_by_default():
    # Missing active record becomes status="gone", keeps original first_seen & last_seen; alert_on_gone=False -> 0 gone events; alert_on_gone=True -> 1 gone event
def test_reappearing_gone_record_preserves_original_first_seen():
    # Previously gone record returning in current_validated -> status="active", original first_seen preserved, last_seen=now, emits kind="new" (Review Focus #1)
def test_churn_ratio_and_key_overlap_calculations():
    # 6 prior active, 6 new + 6 gone -> churn_ratio == 1.0, key_overlap == 0.0
    # 6 prior active, 6 new + 0 gone -> churn_ratio == 0.0 (growth alone is NOT simultaneous new+gone)
    # 6 prior active, 1 new + 1 gone -> churn_ratio == 1/6, key_overlap == 5/6
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_records_diff.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/records/diff.py`**

- Pure function (zero DB, zero I/O). Reject naive `now` (normalize to UTC).
- `prior_active = {r.record_key: r for r in previous_records if r.status == "active"}` and `prior_all = {r.record_key: r for r in previous_records}`.
- When `not baseline_established`: produce `Record(status="active", first_seen=now, last_seen=now)` for every validated item, `change_events=[]`, `is_baseline=True`, `churn_ratio=0.0`, `key_overlap=None`.
- When `baseline_established`:
  - `new_keys`: keys in `current_map` not in `prior_active` (includes reactivated `gone` keys, preserving `prior_all[k].first_seen`).
  - `changed_keys`: keys in both `current_map` and `prior_active` where any `field.track_changes=True` value differs; emit `ChangeEvent(kind="changed", changed_fields=sorted_diff_fields, before=prev.data, after=curr_data)`.
  - `gone_keys`: keys in `prior_active` missing from `current_map`; preserve `first_seen` and prior `last_seen`, set `status="gone"`. Preserve previously `gone` records unchanged.
  - `churn_ratio = min(len(new_keys), len(gone_keys)) / prior_active_count if prior_active_count > 0 else 0.0`.
  - `key_overlap = len(prior_active.keys() & current_map.keys()) / prior_active_count if prior_active_count > 0 else None`.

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
- Consumes: `faren.records.diff.DiffOutcome`, `faren.records.models.{Record, RecordSchema, Expectations}`, `faren.radar.models.ChangeEvent`
- Produces:
  - `AnomalyKind = Literal["clean", "low_record_suspect", "key_drift", "bulk_rotation"]`
  - `AnomalyDecision` (frozen dataclass: `kind: AnomalyKind`, `apply_diff: bool`, `events: list[ChangeEvent]`, `non_key_match_ratio: float | None`, `reason: str`)
  - `KEY_DRIFT_MATCH_THRESHOLD: float = 0.5`, `MIN_PRIOR_RECORDS_FOR_CHURN_GUARD: int = 5`
  - `evaluate_run_anomaly(previous_records: Sequence[Record], current_validated: Sequence[tuple[str, dict[str, Any]]], diff: DiffOutcome, *, schema: RecordSchema, record_key: list[str], expectations: Expectations, baseline_established: bool, rolling_median_count: float | None, source_id: str, run_id: str, now: datetime) -> AnomalyDecision`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_records_quarantine.py`:
```python
def test_initial_zero_record_run_respects_can_be_empty():
    # baseline_established=False, 0 records, can_be_empty=False -> low_record_suspect, apply_diff=False, events=[]
    # baseline_established=False, 0 records, can_be_empty=True -> clean, apply_diff=True, events=[]

def test_low_or_zero_record_anomaly_skips_diff():
    # baseline_established=True, 0 records (v3_empty) -> low_record_suspect, apply_diff=False, events=[]
    # below expectations.min_records -> low_record_suspect, apply_diff=False
    # drop > max_drop_ratio vs rolling_median_count (e.g., 10 -> 2 with max_drop_ratio=0.7) -> low_record_suspect

def test_mass_churn_key_drift_holds_diff_and_emits_single_quarantined_event():
    # 6 prior active, 6 new with rewritten keys + identical non-key fields -> kind="key_drift", apply_diff=False,
    # len(events) == 1, events[0].kind == "bulk_summary", events[0].quarantined is True, non_key_match_ratio == 1.0

def test_mass_churn_bulk_rotation_applies_diff_with_single_summary_event():
    # 6 prior active, 6 completely different seasonal items -> kind="bulk_rotation", apply_diff=True,
    # len(events) == 1, events[0].kind == "bulk_summary", events[0].quarantined is False, non_key_match_ratio == 0.0

def test_mass_churn_guard_does_not_trigger_below_five_prior_records():
    # 4 prior active with 100% churn -> kind="clean", apply_diff=True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_records_quarantine.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `backend/faren/records/quarantine.py`**

- Check low/zero-record anomaly first (spec §3.6 #3 & R2):
  - If `not baseline_established`: block when `(count == 0 and not expectations.can_be_empty)` or `(not expectations.can_be_empty and count < expectations.min_records)`.
  - If `baseline_established`: block when `(count == 0 and not expectations.can_be_empty)` or `count < expectations.min_records` or `(rolling_median_count is not None and rolling_median_count > 0 and (1.0 - count / rolling_median_count) > expectations.max_drop_ratio)`.
- Check deterministic mass-churn quarantine second (spec §3.5 #5 & §3.6 #2):
  - Active when `baseline_established`, `diff.prior_active_count >= MIN_PRIOR_RECORDS_FOR_CHURN_GUARD`, and `diff.churn_ratio > expectations.max_churn_ratio`.
  - Build deterministic multiset fingerprints (`Counter`) over normalized non-key fields (`field.name not in record_key` and `field.track_changes`, falling back to all non-key fields if none have `track_changes=True`; exclude `url` if only `url` embeds the drifted key? Keep tracked non-key scalar fields excluding `url` when other tracked non-key fields exist so URL-slug key changes like `/announcements/LEGACY-01` don't mask matching `title`/`stipend`/`deadline`!).
  - Compute multiset intersection ratio `matched / max(len(gone_records), 1)`: `>= 0.5` → `"key_drift"` (`apply_diff=False`, 1 quarantined `bulk_summary` event); `< 0.5` → `"bulk_rotation"` (`apply_diff=True`, 1 non-quarantined `bulk_summary` event).

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/records/quarantine.py backend/tests/test_records_quarantine.py
git commit -m "feat(records): add deterministic mass-churn quarantine exit paths and low-record anomaly guard"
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

Implement `compute_next_health` matching the exact transition table above (validating `consecutive_suspect_runs >= 0` and `suspect_escalation_threshold >= 1`).

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sources/health.py backend/tests/test_sources_health.py
git commit -m "feat(sources): add pure M1 health state machine with N=3 suspect escalation and recovery"
```

---

### Task 14: Single-Source Run Orchestrator, `ForbiddenLLM` Proof & Commit-Before-Publish SSE

**Files:**
- Create: `backend/faren/testing/forbidden_llm.py`
- Create: `backend/faren/sources/orchestrator.py`
- Test: `backend/tests/test_source_orchestrator.py`

**Interfaces:**
- Consumes: `faren.storage.db.Database`, `faren.storage.repositories.*`, `faren.fetch.http_fetcher.{Tier1HttpFetcher, FetchError}`, `faren.fetch.snapshot_store.SnapshotStore`, `faren.sandbox.base.{SandboxRunner, SandboxRequest}`, `faren.records.models.validate_record_batch`, `faren.records.diff.compute_record_diff`, `faren.records.quarantine.evaluate_run_anomaly`, `faren.sources.health.compute_next_health`, `faren.api.sse.EventBus`, `faren.api.events_models.*`
- Produces:
  - `faren.testing.forbidden_llm.ForbiddenLLM` (raises `AssertionError("LLM invocation is forbidden in M1")` on any call or attribute access)
  - `SourceNotFoundError(Exception)`, `RunAlreadyInProgressError(Exception)`
  - `SourceRunOrchestrator(db, fetcher, snapshot_store, sandbox_runner, event_bus, *, llm=None, clock=...)` with `async def run_source(self, source_id: str) -> RunResult`

- [ ] **Step 1: Write failing tests**

In `backend/tests/test_source_orchestrator.py`:
```python
async def test_orchestrator_publishes_sse_strictly_after_sqlite_commit(tmp_path):
    # Custom EventBus spy opens a separate read-only sqlite3 connection inside publish(event)
    # and asserts the run / records / change_events / source health_state are ALREADY committed on disk
    # for run.started, fetch.completed, extract.completed, diff.computed, health.changed, run.finished (Review Focus #3)

async def test_orchestrator_rejects_concurrent_run_for_same_source_with_conflict(tmp_path):
    # Slow fake fetcher holds first run open; second concurrent run_source(source_id) raises RunAlreadyInProgressError (Review Focus #4)

async def test_orchestrator_executes_with_forbidden_llm_and_zero_sdk_imports(tmp_path):
    # Inject ForbiddenLLM(); run baseline + v2 + key_drift + bulk + v3_empty + v3_layout + fetch_error cleanly
    # Static AST scan verifies faren/fetch, faren/records, faren/sources never import openai or anthropic
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_source_orchestrator.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `forbidden_llm.py` and `orchestrator.py`**

- Enforce non-blocking per-source `asyncio.Lock` check (`if lock.locked(): raise RunAlreadyInProgressError(...)`) so overlapping manual triggers fail fast with `409` instead of queueing stale diffs.
- Stage commit-before-publish strictly:
  1. Insert `runs(status="running")` in `await db.run(...)` → publish `run.started`.
  2. Fetch via `fetcher.fetch_plan`; on `FetchError`, persist `runs(status="fetch_error")` in `await db.run(...)` without mutating records/health → publish `fetch.completed(status="fetch_error")` + `run.finished`.
  3. Persist snapshot bytes via `snapshot_store.save_bundle` + DB `SnapshotRepository.insert` in `await db.run(...)` → publish `fetch.completed(status="ok")`.
  4. Run `sandbox_runner.run(SandboxRequest(...))` + `validate_record_batch(...)`. On non-`ok` sandbox status or schema validation errors, compute `compute_next_health(..., outcome="extract_error")`, persist in one `await db.run(...)` transaction (updating source health/suspect counter, optional single escalation `ChangeEvent`, and `runs`), commit → publish `extract.completed`, optional `health.changed`, `run.finished`.
  5. Compute `compute_record_diff` + `evaluate_run_anomaly` + `compute_next_health`. Map final `RunStatus` deterministically: `"ok"` for `clean`/`bulk_rotation`, `"quarantined"` for `low_record_suspect` when `next_state == "suspect"`, `"extract_error"` for `extract_error` when `next_state == "suspect"`, and `"needs_attention"` whenever `next_state == "needs_attention"` (both `key_drift` and 3rd consecutive suspect escalation). Persist records (iff `decision.apply_diff`), `baseline_established=True` (iff `decision.apply_diff`), change events (for `key_drift` or 3rd-suspect escalation, insert the single quarantined incident `ChangeEvent` iff `transition.emit_escalation_event` is `True` so repeated broken runs never flood events), source health/timestamps, and final `runs` row in ONE atomic `await db.run(...)` transaction → **AFTER COMMIT** publish `extract.completed`, `diff.computed`, optional `health.changed`, `run.finished`.
  6. Run best-effort `snapshot_store.prune_source` in a follow-up `await db.run(...)`.

- [ ] **Step 4: Verify tests + lint + mypy**

Run: `uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`
Expected: PASS, `0 skipped`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/testing/forbidden_llm.py backend/faren/sources/orchestrator.py backend/tests/test_source_orchestrator.py
git commit -m "feat(sources): add single-source orchestrator with commit-before-publish SSE and ForbiddenLLM proof"
```

---

### Task 15: Write-Hardened Security Guard, M1 REST API & Dynamic Origin Allowlist

**Files:**
- Modify: `backend/faren/api/security.py:1-227`
- Create: `backend/faren/api/sources_router.py`
- Modify: `backend/faren/api/app.py:26-132`
- Modify: `backend/faren/__main__.py:1-191`
- Regenerate: `frontend/openapi.json`, `frontend/src/api/generated.ts`
- Test: `backend/tests/test_api_security.py`, `backend/tests/test_api_sources.py`

**Interfaces:**
- Consumes: `faren.api.dto.*`, `faren.sources.orchestrator.{SourceRunOrchestrator, SourceNotFoundError, RunAlreadyInProgressError}`, `faren.fetch.ssrf.{FetchPolicy, parse_dev_loopback_origins}`, `faren.sources.builtin_extractors.create_default_builtin_registry`, `faren.sandbox.builtin_runner.BuiltinExtractorRunner`
- Produces:
  - `faren.api.security.MUTATING_HTTP_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})`
  - `faren.api.security.build_allowed_origin_ports(bind_port: int, dev_ui_port: int = 5173) -> frozenset[int]`
  - REST routes: `GET /api/sources`, `GET /api/sources/{source_id}`, `GET /api/sources/{source_id}/records`, `GET /api/sources/{source_id}/change-events`, `POST /api/sources/{source_id}/run`
  - `create_app(..., bind_port: int = 8000, fetch_policy: FetchPolicy | None = None, snapshot_dir: Path | None = None, llm: Any = None)`

- [ ] **Step 1: Write failing security & API tests**

In `backend/tests/test_api_security.py` and `backend/tests/test_api_sources.py`:
```python
async def test_mutating_post_requires_origin_and_json_content_type():
    # POST /api/sources/src_1/run without Origin (even with Sec-Fetch-Site: same-site) -> 403
    # POST /api/sources/src_1/run with valid Origin but missing/text/plain/form-urlencoded Content-Type -> 415
    # POST /api/sources/src_1/run with Origin: http://localhost:5173 + Content-Type: application/json (and "; charset=utf-8") + "{}" -> 200
    # Dynamic bind_port=8081 allows Origin http://127.0.0.1:8081 and rejects http://127.0.0.1:8000

async def test_all_get_endpoints_are_strictly_read_only(tmp_path):
    # Execute GET /api/health, /api/sources, /api/sources/{id}, /records, /change-events with PRAGMA query_only=ON
    # Assert 200 OK and zero DB mutations (A5 route audit)

async def test_post_run_returns_404_for_unknown_and_409_for_concurrent_run(tmp_path):
    # Unknown source -> 404; overlapping POST /run -> 409 Conflict (Review Focus #4)

async def test_health_exposes_dev_loopback_allow_and_startup_refuses_self_port(tmp_path):
    # /api/health includes sorted dev_loopback_allow list (["127.0.0.1:8765"] when configured, [] by default)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest backend/tests/test_api_security.py backend/tests/test_api_sources.py -v`
Expected: FAIL.

- [ ] **Step 3: Harden `security.py`, implement `sources_router.py`, wire `app.py` & `__main__.py`, refresh OpenAPI**

- In `security.py`: for any HTTP request with `method in MUTATING_HTTP_METHODS`:
  - Require exact 1 valid `Origin` header (missing `Origin` → `403`, regardless of `Sec-Fetch-Site`).
  - Require exact 1 `Content-Type` header whose media type (before optional `;`) lowercases to `application/json` (missing or other media type → `415 Unsupported Media Type` JSON response).
- In `app.py`:
  - Derive default `allowed_origin_ports = build_allowed_origin_ports(bind_port)` unless explicitly overridden.
  - Resolve `fetch_policy` from parameter or `parse_dev_loopback_origins(os.environ.get(FAREN_DEV_LOOPBACK_ORIGINS_ENV), self_api_port=bind_port)` on lifespan startup (logging a clear warning if non-empty, exposing formatted `ip:port` strings in `GET /api/health`).
  - Wire `Tier1HttpFetcher`, `SnapshotStore`, `BuiltinExtractorRunner(create_default_builtin_registry())`, and `SourceRunOrchestrator` inside `lifespan` (keeping `create_app()` disk-free for OpenAPI export).
- In `sources_router.py`: implement the 5 typed endpoints; reject invalid query params (`limit` 1..200, `status` in `{"active", "gone", "all"}`).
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
git commit -m "feat(api): harden mutating Origin+JSON guard, wire M1 source REST endpoints, and refresh OpenAPI"
```

---

### Task 16: End-to-End L4 Fixture Integration Suite (`@pytest.mark.fixture`, Zero Mocks)

**Files:**
- Create: `backend/tests/test_l4_fixture_pipeline.py`
- Modify: `.github/workflows/ci.yml` (add explicit step verifying `@pytest.mark.fixture` collects > 0 tests with 0 skipped)

**Interfaces:**
- Consumes: `faren.testing.fixture_app.start_fixture_server`, `faren.testing.forbidden_llm.ForbiddenLLM`, `faren.api.app.create_app`, `faren.sources.builtin_extractors.build_fixture_announcements_spec`, real `uvicorn`, real `httpx`, real SQLite WAL
- Produces: Complete zero-mock L4 integration verification covering every M1a acceptance criterion (Opus D2 #1–#12 & Fable note 2)

- [ ] **Step 1: Write the 6 `@pytest.mark.fixture` end-to-end scenarios (red-first verification against a fresh temp SQLite + real ephemeral uvicorn servers)**

In `backend/tests/test_l4_fixture_pipeline.py` (all decorated `@pytest.mark.fixture`):
```python
async def test_l4_baseline_and_v1_to_v2_live_diff_and_sse(tmp_path): ...
async def test_l4_key_drift_quarantine_and_recovery_to_healthy(tmp_path): ...
async def test_l4_bulk_rotation_single_summary_event(tmp_path): ...
async def test_l4_v3_empty_and_v3_layout_three_suspect_escalation_and_recovery(tmp_path): ...
async def test_l4_fetch_errors_403_429_timeout_never_trigger_drift(tmp_path): ...
async def test_l4_ssrf_fixture_redirect_and_missing_allowlist_blocked(tmp_path): ...
```
Each test launches a real loopback fixture server on port `0` (OS-assigned ephemeral port), launches a real Faren uvicorn server on port `0` with `ForbiddenLLM()` injected and `FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", fixture.port)}))` (except the negative SSRF test which verifies empty/wrong-port allowlist rejection), subscribes to live `GET /api/events`, and drives real HTTP `POST /api/sources/{id}/run` + `GET` assertions.

- [ ] **Step 2: Run the L4 fixture suite and inspect output**

Run: `uv run pytest -m fixture -v -rs`
Expected: 6 passed, 0 skipped (if any edge bug surfaces in real socket/SSE/transaction wiring, fix with TDD before proceeding).

- [ ] **Step 3: Update `.github/workflows/ci.yml` to verify `fixture` test execution visibly**

Add an explicit CI check step running `uv run pytest -m fixture -v -rs` (ensuring exit code 0 — pytest returns exit 5 if 0 tests collected — and 0 skipped) alongside the full `uv run pytest -m "not docker and not llm_live" -rs` job.

- [ ] **Step 4: Verify full backend + frontend + CI checks**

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
git commit -m "test(l4): add zero-mock breakable fixture pipeline suite and CI fixture gate"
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
  - `async def seed_demo_source(db: Database, *, fixture_base_url: str) -> str` (idempotent; updates `seed_urls` only if source does not exist yet or returns existing `source_id`)
  - CLI command `uv run faren demo [--port 8000] [--fixture-port 8765] [--db-path ...]` (refuses `port == fixture_port` and non-loopback hosts; starts both servers cleanly and shuts both down on `SIGINT`/`SIGTERM`)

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

- Keep `python -m faren [--host ... --port ...]` 100% backwards compatible while supporting `python -m faren demo` (`uv run faren demo`).
- In `demo.py`: run both `_FarenUvicornServer` (Faren API with `dev_loopback_allow={("127.0.0.1", fixture_port)}` and seeded demo source) and the standalone fixture `uvicorn.Server` on `127.0.0.1:{fixture_port}` concurrently via `asyncio.gather`, propagating shutdown signals cleanly so `SIGINT` stops both servers promptly, and print exact `curl` snippets for toggling fixture modes (`v1`, `v2`, `v3_keydrift`, `bulk_rotation`, `v3_empty`, `v3_layout`).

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
