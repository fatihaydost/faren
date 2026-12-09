# M0 Walking Skeleton, Core Contracts & CI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build Faren's M0 walking skeleton—Python 3.12 backend tooling, CI pipeline, SQLite WAL storage + migration runner, all 12 core Pydantic v2 contracts, `SandboxRunner` Protocol + `LocalTestRunner`, resilient `LLMRouter` + deterministic `FakeLLM`, localhost-guarded FastAPI + typed `system.heartbeat` SSE endpoint, OpenAPI→TS codegen, and a neutral-styled React shell displaying live heartbeats and reconnect state.

**Architecture:** Modular monolith under `backend/faren/` (`storage/`, `records/`, `sources/`, `radar/`, `sandbox/`, `llm/`, `api/`) paired with a React + TypeScript + Vite + Tailwind frontend under `frontend/`. All cross-layer boundaries are strict Pydantic v2 models (`ConfigDict(extra="forbid")`), exported deterministically to OpenAPI JSON and compiled into `frontend/src/api/generated.ts` so frontend and backend share one single source of truth.

**Tech Stack:** Python 3.12 (`uv`, `ruff`, `mypy --strict` + `pydantic.mypy`, `pytest`, `pytest-asyncio`, FastAPI, Uvicorn, Pydantic v2, `sqlite3`), React + TypeScript + Vite + Tailwind CSS + Vitest + `openapi-typescript`, GitHub Actions CI.

**Spec:** `docs/spec/architecture.md` (Approved v1.1), `docs/adr/001-docker-sandbox-transport.md`, `docs/adr/002-llm-router-patch-protocol.md`

---

## Global Constraints

- **Python / Typecheck:** Python `3.12` (`.python-version` = `3.12`), `uv` dependency management (`uv.lock` committed), `ruff check .` & `ruff format --check .`, and `mypy --strict backend` with the Pydantic v2 mypy plugin (`pydantic.mypy`).
- **Testing honesty:** `pytest -m "not docker and not llm_live" -rs` must pass with **0 skipped** tests in M0; no CI step may use `continue-on-error`.
- **Scope guard (strictly out of M0):** NO `ToolRegistry`, NO `Skill`, NO Docker calls (`DockerSandboxRunner` is M2), NO real HTTP fetcher or real LLM SDK network calls (M1/M2), NO diff engine (M1), NO brand visual polish (`design-taste-frontend` and Set A tokens start in M1; M0 uses neutral CSS variables in `tokens.css` only).
- **Security (ADR-001 / ADR-002 / Spec §1.3):** Server binds strictly to `127.0.0.1` (never `0.0.0.0`); API rejects non-localhost `Host`/`Origin` headers with `403` and disables CORS (zero `Access-Control-Allow-*` headers); LLM-authored code is NEVER `exec()`'d on the host (`ADR-002` R6); `url` fields accept ONLY absolute `http://`/`https://` URLs (`ADR-002` R3); zero hardcoded hex colors or font families in React components (all styling through `tokens.css` variables).
- **Language & Git:** Code, comments, docs, and commit messages in English; zero AI/agent attribution lines (`Co-Authored-By`, etc.) in commits.

## Review Focus

1. **Prefix/suffix-spoofed `Host` & `Origin` headers (DNS rebinding / CSRF):** `Host: localhost.evil.com`, `Origin: http://127.0.0.1.evil.com`, `Origin: null`, `Host: 127.0.0.1:8000@evil.com`, and `OPTIONS` preflight must return `403` with zero `Access-Control-Allow-*` headers → pinned in **Task 12**.
2. **Infrastructure errors inside async `LLMRouter` validator (`ADR-002` R1):** Raising `OSError` / `RuntimeError` inside `validator` must propagate immediately rather than sending a fake "fix your patch" self-correction to the model; only `PatchError`, `ValidationError`, and `LLMValidationError` trigger self-correction → pinned in **Task 11**.
3. **Concurrent async token budget overspend (`ADR-002` R5):** Two concurrent `complete_structured` calls must not bypass `daily_token_budget`; reserve-then-settle locks estimated tokens before transport and settles to actual usage (or `0` on transport failure) in `finally` → pinned in **Tasks 10 & 11**.
4. **SSE subscriber leaks and slow-consumer stalls:** Client disconnects must remove the queue from `EventBus` (`subscriber_count == 0`), and a full subscriber queue must drop/evict without blocking heartbeats for healthy subscribers → pinned in **Task 13**.
5. **Unsafe relative/`javascript:` `record.url` and case/whitespace duplicate `record_key` (`ADR-002` R3):** Relative paths (`/burs/1`), `javascript:alert(1)`, and duplicate normalized keys (`" B-1 "` vs `"b-1"`) within a single run must be rejected → pinned in **Task 4**.

---

## File Structure

### Backend (`backend/`)
- `pyproject.toml`, `.python-version`, `uv.lock` — Python 3.12 project config, dependencies, `ruff`, `mypy --strict`, `pytest` markers.
- `backend/faren/__init__.py` — package root & version constant.
- `backend/faren/__main__.py` — CLI entrypoint binding `uvicorn` strictly to `127.0.0.1` (default port `8000`).
- `backend/faren/storage/db.py` — SQLite WAL connection helper (`PRAGMA journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000`) & idempotent numbered SQL migration runner.
- `backend/faren/storage/migrations/0001_initial.sql` — initial M0–M1 core tables (`radars`, `sources`, `source_specs`, `snapshots`, `records`, `change_events`, `runs`, `run_events`) + `schema_migrations` tracking.
- `backend/faren/records/models.py` — `FieldDef`, `RecordSchema`, `Expectations`, `Record`, canonical key normalization, absolute `http(s)` URL validation, batch duplicate-key & schema validator.
- `backend/faren/sources/models.py` — `BrowserAction`, `FetchPlan`, `CapturedXHR`, `SnapshotDoc`, `SnapshotBundle`, `Learning`, `SourceSpec`.
- `backend/faren/sources/patch.py` — `SearchReplaceBlock`, `ReplaceExtractorCodeOp`, `PatchExtractorBlocksOp`, `AddLearningOp`, `RetireLearningOp`, `SourceSpecPatch`, `PatchError` hierarchy, `validate_extractor_ast`, copy-on-write `apply_patch_operations` (zero `exec()`).
- `backend/faren/radar/models.py` — `GraduationState`, `HealthState`, `ChangeEvent`, `HealthMetrics`, `RunResult`.
- `backend/faren/api/events_models.py` — `SSEEvent`, `SSEEventType` (with `system.heartbeat`), `HeartbeatPayload`.
- `backend/faren/sandbox/base.py` — `SandboxRequest`, `SandboxResult`, `SandboxRunner` Protocol.
- `backend/faren/sandbox/local_runner.py` — `LocalTestRunner` (L1 unit-test registry of hand-authored callables; zero `exec()`, zero Docker).
- `backend/faren/llm/models.py` — `RoleName`, `AttemptStatus`, `ModelTarget`, `CircuitBreakerConfig`, `RouterConfig`, `AttemptRecord`, `RouterResult`, typed `LLMRouterError` hierarchy.
- `backend/faren/llm/guards.py` — `CircuitBreaker` (with `open_immediately` for permanent 401/402/404), `TokenBudgetTracker` (reserve-then-settle), `normalize_finish_reason`, `is_truncated_reason`, `extract_json_payload`.
- `backend/faren/llm/router.py` — `LLMTransport` Protocol + `LLMRouter` (`complete_structured` with failover, `call_deadline_s`, `provider_error`, truncation gate, `<= chain_len * 2`, async `validator` narrow catch).
- `backend/faren/llm/fake.py` — deterministic `FakeLLM` transport implementing scripted responses, `429`/`5xx`/`401`/`404`/timeout/`provider_error`/truncation/fenced-JSON without touching any network.
- `backend/faren/api/security.py` — strict `LocalhostGuardMiddleware` validating `Host` & `Origin`, zero CORS headers.
- `backend/faren/api/sse.py` — async `EventBus`, bounded subscriber queues, `GET /api/events` router emitting typed `system.heartbeat`, disconnect cleanup, `Last-Event-ID` live-only policy.
- `backend/faren/api/app.py` — FastAPI app factory (`create_app`), lifespan DB initialization, `GET /api/health`, `/api/events` mount, OpenAPI schema registration of `SSEEvent`.
- `backend/faren/api/export_openapi.py` — deterministic sorted-JSON OpenAPI exporter (`python -m faren.api.export_openapi`).

### Frontend (`frontend/`) & CI (`.github/workflows/ci.yml`)
- `.github/workflows/ci.yml` — GitHub Actions CI running `ruff`, `mypy --strict`, `pytest -rs`, OpenAPI codegen diff check, frontend `typecheck`, `test`, `build`.
- `frontend/package.json`, `frontend/tsconfig.json`, `frontend/vite.config.ts`, `frontend/vitest.config.ts`, `frontend/index.html`, `frontend/postcss.config.js`, `frontend/tailwind.config.ts` — Vite + React + TS + Tailwind + Vitest workspace with `/api` proxy to `127.0.0.1:8000`.
- `frontend/openapi.json` & `frontend/src/api/generated.ts` — generated OpenAPI schema & TypeScript types (never hand-edited).
- `frontend/src/styles/tokens.css` — neutral grayscale CSS custom properties only (no brand colors/fonts yet).
- `frontend/src/api/sseClient.ts` & `frontend/src/api/sseClient.test.ts` — typed SSE parser & connection-status state machine importing `SSEEvent` from `./generated`.
- `frontend/src/App.tsx` & `frontend/src/main.tsx` — minimal status shell showing live heartbeat counter, last timestamp, and disconnected/reconnecting indicator using only `tokens.css` variables.

---

## Tasks

### Task 1: Backend Project Tooling & Pytest Marker Skeleton

**Files:**
- Create: `.python-version`
- Create: `pyproject.toml`
- Create: `backend/faren/__init__.py`
- Create: `backend/tests/conftest.py`
- Create: `backend/tests/test_smoke.py`

**Interfaces:**
- Produces: `faren.__version__: str = "0.1.0"`; `uv` virtual environment with `ruff`, `mypy --strict` (`pydantic.mypy`), `pytest`, `pytest-asyncio`, `fastapi`, `uvicorn`, `pydantic`, `httpx`; pytest markers `docker`, `llm_live`, `fixture`.

- [ ] **Step 1: Create `.python-version` (`3.12`) and `pyproject.toml`**

Configure `pyproject.toml` with:
- `[project]`: `name = "faren"`, `version = "0.1.0"`, `requires-python = ">=3.12"`, runtime dependencies `fastapi>=0.115`, `uvicorn>=0.32`, `pydantic>=2.10`.
- `[dependency-groups]` `dev`: `pytest>=8.3`, `pytest-asyncio>=0.25`, `httpx>=0.28`, `ruff>=0.9`, `mypy>=1.14`.
- `[tool.hatch.build.targets.wheel]` (or `setuptools` / `uv_build`) pointing `packages = ["backend/faren"]`, and `[tool.pytest.ini_options]` setting `pythonpath = ["backend"]`, `testpaths = ["backend/tests"]`, `asyncio_mode = "auto"`, `markers = ["docker: real Docker sandbox tests", "llm_live: live LLM API tests", "fixture: local breakable fixture integration tests"]`.
- `[tool.ruff]` (`line-length = 100`, `target-version = "py312"`, `src = ["backend"]`) and `[tool.ruff.lint]` (`select = ["E", "F", "I", "B", "UP", "ASYNC"]`).
- `[tool.mypy]` (`python_version = "3.12"`, `strict = true`, `plugins = ["pydantic.mypy"]`, `mypy_path = "backend"`, `explicit_package_bases = true`).

- [ ] **Step 2: Create package root and initial smoke test**

Create `backend/faren/__init__.py` exporting `__version__ = "0.1.0"`, `backend/tests/conftest.py` (empty fixture scaffold), and `backend/tests/test_smoke.py`:
```python
import faren


def test_package_exposes_version() -> None:
    assert faren.__version__ == "0.1.0"
```

- [ ] **Step 3: Sync `uv`, lock dependencies, and verify tooling**

Run:
```bash
uv sync --dev
uv run ruff check . && uv run ruff format --check .
uv run mypy --strict backend
uv run pytest -m "not docker and not llm_live" -rs
```
Expected: All 4 commands exit `0`; pytest reports `1 passed` and `0 skipped`.

- [ ] **Step 4: Commit**

```bash
git add .python-version pyproject.toml uv.lock backend/faren/__init__.py backend/tests/conftest.py backend/tests/test_smoke.py
git commit -m "chore(m0): initialize Python 3.12 uv workspace, ruff, mypy strict, and pytest markers"
```

---

### Task 2: Frontend Workspace Scaffold & Early GitHub Actions CI

**Files:**
- Create: `frontend/package.json`
- Create: `frontend/tsconfig.json`
- Create: `frontend/vite.config.ts`
- Create: `frontend/vitest.config.ts`
- Create: `frontend/index.html`
- Create: `frontend/src/styles/tokens.css`
- Create: `frontend/src/main.tsx`
- Create: `frontend/src/App.tsx`
- Create: `frontend/src/smoke.test.ts`
- Create: `.github/workflows/ci.yml`

**Interfaces:**
- Produces: runnable `frontend/` Vite + React + TypeScript + Tailwind + Vitest workspace (`npm run typecheck`, `npm test`, `npm run build`); `.github/workflows/ci.yml` running backend `ruff`, `mypy --strict`, `pytest -rs` (0 skips), and frontend `typecheck`, `test`, `build` on push/PR with zero `continue-on-error`.

- [ ] **Step 1: Scaffold minimal `frontend/` configuration and neutral `tokens.css`**

Create `frontend/package.json` with `react`, `react-dom`, dev dependencies `typescript`, `vite`, `@vitejs/plugin-react`, `tailwindcss`, `@tailwindcss/vite` (or `postcss` + `autoprefixer`), `vitest`, `jsdom`, `@testing-library/react`, `@testing-library/jest-dom`, `openapi-typescript`, and scripts:
- `"dev": "vite --host 127.0.0.1 --port 5173"`
- `"typecheck": "tsc --noEmit"`
- `"test": "vitest run"`
- `"build": "vite build"`

Create `frontend/vite.config.ts` proxying `/api` to `http://127.0.0.1:8000` (with `changeOrigin: false` so `Host` stays localhost), `frontend/vitest.config.ts` (`environment: "jsdom"`), `frontend/tsconfig.json` (`strict: true`, `noEmit: true`), neutral grayscale `frontend/src/styles/tokens.css` (CSS variables `--color-bg`, `--color-surface`, `--color-border`, `--color-text`, `--color-text-muted`, `--color-status-ok`, `--color-status-warn`, `--color-status-err`, `--font-sans`, `--font-mono`), minimal placeholder `frontend/src/App.tsx` using only `var(--...)` classes/styles, and `frontend/src/smoke.test.ts` asserting `1 + 1 === 2`.

- [ ] **Step 2: Create `.github/workflows/ci.yml`**

Workflow triggers on `push` and `pull_request` with two jobs (or sequential steps) and **no** `continue-on-error`:
- Backend: `actions/checkout@v4`, `astral-sh/setup-uv@v5` (`python-version: "3.12"`), `uv sync --frozen --dev`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy --strict backend`, `uv run pytest -m "not docker and not llm_live" -rs`.
- Frontend: `actions/setup-node@v4` (`node-version: "22"`), `npm ci` in `frontend`, `npm run typecheck`, `npm test`, `npm run build`.

- [ ] **Step 3: Install frontend packages and verify all CI commands locally**

Run:
```bash
cd frontend && npm install && npm run typecheck && npm test && npm run build
```
Expected: All commands exit `0`, `package-lock.json` generated, `dist/` built cleanly.

- [ ] **Step 4: Commit**

```bash
git add .github/workflows/ci.yml frontend/
git commit -m "chore(m0): scaffold neutral frontend workspace and GitHub Actions CI"
```

---

### Task 3: SQLite WAL Storage & Idempotent Numbered SQL Migration Runner

**Files:**
- Create: `backend/faren/storage/__init__.py`
- Create: `backend/faren/storage/db.py`
- Create: `backend/faren/storage/migrations/0001_initial.sql`
- Test: `backend/tests/test_storage_db.py`

**Interfaces:**
- Consumes: `sqlite3`, `pathlib.Path`
- Produces:
  - `open_connection(db_path: Path) -> sqlite3.Connection`
  - `run_migrations(conn: sqlite3.Connection, migrations_dir: Path | None = None) -> list[str]`
  - `get_schema_version(conn: sqlite3.Connection) -> str | None`
  - `get_journal_mode(conn: sqlite3.Connection) -> str`

- [ ] **Step 1: Write failing tests in `backend/tests/test_storage_db.py`**

```python
from pathlib import Path

from faren.storage.db import get_journal_mode, get_schema_version, open_connection, run_migrations


def test_open_connection_enables_wal_and_foreign_keys(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "faren.db"
    conn = open_connection(db_path)
    try:
        assert get_journal_mode(conn) == "wal"
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        assert fk == 1
    finally:
        conn.close()


def test_migrations_create_initial_tables_and_are_idempotent(tmp_path: Path) -> None:
    conn = open_connection(tmp_path / "faren.db")
    try:
        applied_first = run_migrations(conn)
        assert applied_first == ["0001_initial.sql"]
        assert get_schema_version(conn) == "0001_initial.sql"

        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        expected = {
            "schema_migrations",
            "radars",
            "sources",
            "source_specs",
            "snapshots",
            "records",
            "change_events",
            "runs",
            "run_events",
        }
        assert expected.issubset(tables)
        assert "skills" not in tables
        assert "mcp_servers" not in tables

        applied_second = run_migrations(conn)
        assert applied_second == []
    finally:
        conn.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_storage_db.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'faren.storage'`).

- [ ] **Step 3: Implement `db.py` and `0001_initial.sql`**

- `open_connection(db_path: Path) -> sqlite3.Connection`: creates parent directories, connects with `sqlite3.connect(db_path)`, sets `row_factory = sqlite3.Row`, executes `PRAGMA journal_mode=WAL;`, `PRAGMA foreign_keys=ON;`, `PRAGMA busy_timeout=5000;`.
- `run_migrations(conn, migrations_dir=None) -> list[str]`: ensures `schema_migrations(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)` exists; scans sorted `*.sql` files in `migrations_dir` (defaulting to sibling `migrations/`), skips already-applied versions, applies each remaining file inside a transaction, inserts version + UTC ISO timestamp into `schema_migrations`, and returns newly applied filenames.
- `0001_initial.sql`: defines clean core M0/M1 tables (`radars`, `sources`, `source_specs`, `snapshots`, `records`, `change_events`, `runs`, `run_events`) with proper foreign keys and indexes; explicitly omits M6 tables (`skills`, `mcp_servers`, `pending_actions`).

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_storage_db.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`2 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/storage/ backend/tests/test_storage_db.py
git commit -m "feat(m0): add SQLite WAL connection manager and idempotent SQL migration runner"
```

---

### Task 4: Core Contracts Group 1 — `RecordSchema`, `Record`, `Expectations` & R3 Validation

**Files:**
- Create: `backend/faren/records/__init__.py`
- Create: `backend/faren/records/models.py`
- Test: `backend/tests/test_records_models.py`

**Interfaces:**
- Produces:
  - `FieldType = Literal["str", "int", "float", "bool", "date", "url"]`
  - `FieldDef(BaseModel)` (`name`, `type`, `required`, `track_changes`)
  - `RecordSchema(BaseModel)` (`fields: list[FieldDef]`, unique field names validator, `field_map()`)
  - `Expectations(BaseModel)` (`min_records`, `can_be_empty`, `max_drop_ratio`, `max_churn_ratio`, `min_key_overlap`, `min_fill_rate`, `sample_records`)
  - `Record(BaseModel)` (`record_key: str`, `data: dict[str, Any]`, `status: Literal["active", "gone"]`, `first_seen: datetime`, `last_seen: datetime`)
  - `normalize_key_value(value: Any) -> str`
  - `build_canonical_record_key(data: dict[str, Any], key_fields: list[str]) -> str`
  - `validate_record_batch(raw_records: list[dict[str, Any]], schema: RecordSchema, record_key: list[str]) -> tuple[list[tuple[str, dict[str, Any]]], float, list[str]]`

- [ ] **Step 1: Write failing tests in `backend/tests/test_records_models.py`**

Test all positive round-trips AND negative cases (including **Review Focus #5**):
- `test_record_schema_rejects_duplicate_field_names_and_extra_fields`
- `test_expectations_rejects_out_of_range_ratios` (`max_churn_ratio=1.5`, `min_records=-1`)
- `test_record_round_trip_json`
- `test_validate_record_batch_rejects_relative_and_javascript_urls` (asserts `/burs/1`, `javascript:alert(1)`, `ftp://example.com` fail while `https://example.org/a` passes — `ADR-002` R3)
- `test_validate_record_batch_rejects_duplicate_normalized_keys` (asserts `[{"id": " B-1 ", ...}, {"id": "b-1", ...}]` returns duplicate-key error — `ADR-002` R3)
- `test_validate_record_batch_supports_composite_record_key_and_computes_fill_rate`

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_records_models.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `backend/faren/records/models.py`**

All models use `ConfigDict(extra="forbid")`.
- `FieldDef`: non-empty valid identifier-like `name`, `type: FieldType`, `required: bool = True`, `track_changes: bool = True`.
- `RecordSchema`: `fields: list[FieldDef] = Field(..., min_length=1)`, rejects duplicate field names.
- `Expectations`: exact defaults from spec §3.1 (`min_records=1`, `can_be_empty=False`, `max_drop_ratio=0.7`, `max_churn_ratio=0.7`, `min_key_overlap=0.6`, `min_fill_rate=0.8`, `sample_records: list[dict[str, Any]] = []`).
- `url` validation strictly parses with `urllib.parse.urlsplit` requiring `scheme in {"http", "https"}` and non-empty `netloc` (rejects `/relative`, `javascript:`, `data:`, `ftp:`).
- `date` validation requires `YYYY-MM-DD` valid calendar date (`datetime.date.fromisoformat`).
- `normalize_key_value` trims and lowercases strings (`" ".join(str(v).strip().lower().split())`); `build_canonical_record_key` joins normalized `key_fields` values with `\x1f` (or returns single normalized value when `len(key_fields) == 1`); `validate_record_batch` detects duplicate normalized keys within the batch and reports them in `errors`.

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_records_models.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`6 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/records/ backend/tests/test_records_models.py
git commit -m "feat(m0): add RecordSchema, Record, Expectations, and R3 key/URL validation"
```

---

### Task 5: Core Contracts Group 2 — `FetchPlan`, `SnapshotBundle`, `SourceSpec`

**Files:**
- Create: `backend/faren/sources/__init__.py`
- Create: `backend/faren/sources/models.py`
- Test: `backend/tests/test_sources_models.py`

**Interfaces:**
- Consumes: `RecordSchema`, `Expectations` from `faren.records.models`
- Produces:
  - `FetchTier = Literal["static_http", "feed", "pdf", "browser"]`
  - `BrowserAction(BaseModel)` (`action: Literal["wait_for", "click", "scroll", "fill"]`, `selector`, `value`, `timeout_ms`)
  - `FetchPlan(BaseModel)` (`seed_urls`, `tier`, `pagination`, `max_pages`, `detail_link_selector`, `actions`, `secret_header_refs`)
  - `CapturedXHR(BaseModel)` (`url`, `method`, `status_code`, `content_type`, `body_sha256`, `raw_bytes_path`)
  - `SnapshotDoc(BaseModel)` (`url`, `content_type`, `status_code`, `sha256`, `raw_bytes_path`, `captured_xhr`)
  - `SnapshotBundle(BaseModel)` (`bundle_id`, `source_id`, `fetched_at`, `documents`)
  - `Learning(BaseModel)` (`id`, `note`, `category`, `active`, `retired_reason`)
  - `SourceSpec(BaseModel)` (`version`, `fetch_plan`, `record_schema`, `record_key: list[str]`, `expectations`, `extractor_code`, `learnings`, `author`, `summary`)

- [ ] **Step 1: Write failing tests in `backend/tests/test_sources_models.py`**

Tests covering:
- `test_fetch_plan_rejects_non_http_seed_url_and_excessive_max_pages` (rejects `file:///etc/passwd`, `max_pages=0`, `max_pages=51`)
- `test_fetch_plan_rejects_secret_header_refs_on_browser_tier` (spec §1.3: Tier 1 HTTP auth only in v1!)
- `test_snapshot_bundle_requires_non_empty_documents_and_round_trips`
- `test_source_spec_enforces_record_key_is_required_schema_field_list` (rejects missing field, optional field `required=False`, empty `record_key=[]`, duplicate key fields — `ADR-002` R3)
- `test_source_spec_caps_active_learnings_at_20_and_summary_at_500` (accepts 20 active + 5 retired; rejects 21 active; rejects 501-char summary — `ADR-002`)
- `test_source_spec_json_round_trip`

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_sources_models.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `backend/faren/sources/models.py`**

All models enforce `ConfigDict(extra="forbid")`:
- `FetchPlan`: `seed_urls` must each be absolute `http://`/`https://`; `max_pages` bounded `1..50`; `secret_header_refs` rejected when `tier == "browser"` (enforcing spec §1.3 & `ADR-001`).
- `SnapshotDoc` & `SnapshotBundle`: matches spec §3.2 exactly (`documents` `min_length=1`, `sha256` 64-char hex).
- `SourceSpec`: `record_key: list[str] = Field(..., min_length=1)` where every key name exists in `record_schema`, is unique in `record_key`, and has `required=True`; `summary: str = Field(default="", max_length=500)`; at most `20` active learnings (`sum(1 for l in self.learnings if l.active) <= 20`).

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_sources_models.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`6 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sources/ backend/tests/test_sources_models.py
git commit -m "feat(m0): add FetchPlan, SnapshotBundle, and SourceSpec contracts"
```

---

### Task 6: Atomic `SourceSpecPatch` Protocol & AST-Validated Applier (Zero Host `exec`)

**Files:**
- Create: `backend/faren/sources/patch.py`
- Test: `backend/tests/test_sources_patch.py`

**Interfaces:**
- Consumes: `Learning`, `LearningCategory`, `SourceSpec`, `SpecAuthor` from `faren.sources.models`
- Produces:
  - `PatchError`, `PatchOperationError`, `PatchSyntaxError`, `PatchDryRunError`
  - `SearchReplaceBlock`, `ReplaceExtractorCodeOp`, `PatchExtractorBlocksOp`, `AddLearningOp`, `RetireLearningOp`, `PatchOperation`, `SourceSpecPatch`
  - `validate_extractor_ast(code: str) -> ast.Module`
  - `apply_patch_operations(spec: SourceSpec, patch: SourceSpecPatch, *, author: SpecAuthor = "repair") -> SourceSpec`

- [ ] **Step 1: Write failing tests in `backend/tests/test_sources_patch.py`**

Tests covering:
- `test_patch_extractor_blocks_produces_immutable_next_version` (verifies `v1 -> v2`, original `v1` byte-for-byte unchanged)
- `test_patch_rejects_multiple_code_ops_and_identical_search_replace`
- `test_patch_raises_operation_error_on_missing_or_ambiguous_block_without_mutating_spec` (even when `add_learning` precedes the failing block!)
- `test_patch_raises_syntax_error_on_bad_python_or_missing_extract_entrypoint`
- `test_patch_enforces_active_learning_cap_and_unknown_retire_rejection`
- `test_source_spec_patch_allows_500_char_summary_and_rejects_501`

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_sources_patch.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `backend/faren/sources/patch.py`**

Port clean `ADR-002` patch models (`ConfigDict(extra="forbid")`, `summary` `max_length=500`, single code-modifying op validator) and pure copy-on-write `apply_patch_operations`:
- Applies `replace_extractor_code` / `patch_extractor_blocks` (requiring `occurrences == 1`), `add_learning` (rejecting duplicate IDs and >20 active learnings), and `retire_learning` (rejecting unknown IDs).
- Validates candidate code via `validate_extractor_ast` (`ast.parse` + top-level `def extract(bundle):` with `>= 1` positional arg).
- Returns immutable `vN+1` `SourceSpec`.
- **CRITICAL (`ADR-002` R6):** Contains ZERO `exec()` / `compile()` / in-memory code execution. Sandboxed dry-run execution is composed asynchronously via `SandboxRunner` in M2/M4.

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_sources_patch.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`6 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sources/patch.py backend/tests/test_sources_patch.py
git commit -m "feat(m0): add atomic SourceSpecPatch schema and copy-on-write AST applier"
```

---

### Task 7: Core Contracts Group 3 — `ChangeEvent`, `HealthMetrics`, `RunResult`

**Files:**
- Create: `backend/faren/radar/__init__.py`
- Create: `backend/faren/radar/models.py`
- Test: `backend/tests/test_radar_models.py`

**Interfaces:**
- Produces:
  - `GraduationState = Literal["exploring", "probation", "scripted"]`
  - `HealthState = Literal["healthy", "suspect", "confirmed_drift", "repairing", "needs_attention"]`
  - `ChangeKind = Literal["new", "changed", "gone", "bulk_summary"]`
  - `ChangeEvent(BaseModel)` (`event_id`, `source_id`, `run_id`, `record_key`, `kind`, `changed_fields`, `before`, `after`, `quarantined`, `created_at`)
  - `HealthMetrics(BaseModel)` (`record_count`, `rolling_median`, `key_overlap`, `required_fill_rate`, `dom_fingerprint`, `health_state`, `graduation_state`)
  - `RunStatus = Literal["ok", "fetch_error", "extract_error", "quarantined", "needs_attention"]`
  - `RunResult(BaseModel)` (`run_id`, `source_id`, `spec_version`, `status`, `started_at`, `finished_at`, `duration_ms`, `records_extracted`, `changes_detected`, `llm_calls`, `total_tokens`, `health_metrics`, `error_message`)

- [ ] **Step 1: Write failing tests in `backend/tests/test_radar_models.py`**

Tests covering:
- `test_change_event_changed_kind_requires_changed_fields_and_round_trips`
- `test_health_metrics_rejects_out_of_bounds_overlap_and_fill_rate` (rejects `key_overlap=1.2`, `required_fill_rate=-0.1`, `record_count=-1`)
- `test_run_result_rejects_finished_before_started_and_negative_tokens`
- `test_run_result_json_round_trip`

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_radar_models.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `backend/faren/radar/models.py`**

All models enforce `ConfigDict(extra="forbid")`:
- `ChangeEvent`: if `kind == "changed"`, requires non-empty `changed_fields`.
- `HealthMetrics`: `record_count >= 0`, `key_overlap` (`0.0..1.0 | None`), `required_fill_rate` (`0.0..1.0`).
- `RunResult`: `spec_version >= 1`, `duration_ms >= 0.0`, `records_extracted >= 0`, `changes_detected >= 0`, `llm_calls >= 0`, `total_tokens >= 0`, and `finished_at >= started_at`.

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_radar_models.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`4 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/radar/ backend/tests/test_radar_models.py
git commit -m "feat(m0): add ChangeEvent, HealthMetrics, and RunResult contracts"
```

---

### Task 8: Core Contracts Group 4 — Versioned `SSEEvent` Envelope (Spec §3.9 v1.1)

**Files:**
- Create: `backend/faren/api/__init__.py`
- Create: `backend/faren/api/events_models.py`
- Test: `backend/tests/test_events_models.py`

**Interfaces:**
- Produces:
  - `SSEEventType = Literal["system.heartbeat", "run.started", "fetch.completed", "extract.completed", "diff.computed", "health.changed", "repair.started", "repair.completed", "analyst.completed", "action.pending", "run.finished"]`
  - `HeartbeatPayload(BaseModel)` (`seq: int`, `server_time: datetime`)
  - `SSEEvent(BaseModel)` (`v: Literal[1] = 1`, `event_id: str`, `ts: datetime`, `radar_id: str | None`, `source_id: str | None`, `run_id: str | None`, `type: SSEEventType`, `payload: dict[str, Any]`)
  - `make_heartbeat_event(seq: int, *, now: datetime | None = None) -> SSEEvent`

- [ ] **Step 1: Write failing tests in `backend/tests/test_events_models.py`**

Tests covering:
- `test_make_heartbeat_event_matches_spec_v1_1_envelope` (verifies `v == 1`, non-empty `event_id`, `radar_id is None`, `source_id is None`, `run_id is None`, `type == "system.heartbeat"`, `payload` validates as `HeartbeatPayload`)
- `test_sse_event_rejects_unknown_type_and_wrong_version` (rejects `v=2`, `type="unknown.event"`, extra fields)
- `test_sse_event_non_heartbeat_requires_radar_or_source_context_and_round_trips` (asserts JSON round-trip preserves exact fields)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_events_models.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `backend/faren/api/events_models.py`**

Enforce `ConfigDict(extra="forbid")` on `HeartbeatPayload` and `SSEEvent`. For `type == "system.heartbeat"`, validate `radar_id is None`, `source_id is None`, `run_id is None`, and validate `payload` through `HeartbeatPayload`. Generate monotonic/unique `event_id` (e.g., `evt_<uuid4().hex[:16]>`).

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_events_models.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`3 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/api/__init__.py backend/faren/api/events_models.py backend/tests/test_events_models.py
git commit -m "feat(m0): add versioned SSEEvent envelope and system.heartbeat contract"
```

---

### Task 9: `SandboxRunner` Protocol & Deterministic `LocalTestRunner` (No Docker, No `exec`)

**Files:**
- Create: `backend/faren/sandbox/__init__.py`
- Create: `backend/faren/sandbox/base.py`
- Create: `backend/faren/sandbox/local_runner.py`
- Test: `backend/tests/test_sandbox_local.py`

**Interfaces:**
- Consumes: `SnapshotBundle` from `faren.sources.models`
- Produces:
  - `SandboxStatus = Literal["ok", "nonzero_exit", "timeout", "oom_killed", "validation_error", "infra_error"]`
  - `SandboxLogEntry(BaseModel)` (`level: Literal["debug", "info", "warn", "error"]`, `message: str`)
  - `SandboxRequest(BaseModel)` (`run_id: str`, `extractor_code: str`, `snapshot: SnapshotBundle`, `timeout_s: float = 30.0`, `max_output_bytes: int = 10_485_760`, `max_records: int = 10_000`)
  - `SandboxResult(BaseModel)` (`status: SandboxStatus`, `records: list[dict[str, Any]]`, `logs: list[SandboxLogEntry]`, `exit_code: int`, `duration_ms: float`, `error_message: str | None`)
  - `SandboxRunner(Protocol)` with `async def run(self, request: SandboxRequest) -> SandboxResult`
  - `LocalTestRunner` (maps SHA-256 or extractor label to pre-registered Python test callables for L1 tests only; raises `SandboxConfigurationError` if unregistered — NEVER calls `exec()`)

- [ ] **Step 1: Write failing tests in `backend/tests/test_sandbox_local.py`**

Tests covering:
- `test_sandbox_request_rejects_invalid_timeout_and_zero_max_records`
- `test_local_test_runner_executes_registered_callable_and_returns_records` (also verifies `isinstance(runner, SandboxRunner)` runtime-checkable protocol)
- `test_local_test_runner_refuses_unregistered_code_without_exec` (asserts unregistered arbitrary Python code raises `SandboxConfigurationError`, proving zero `exec()` fallback)
- `test_local_test_runner_enforces_timeout_and_max_records_cap` (returns `status="timeout"` on slow async callable; returns `status="validation_error"` when records exceed `max_records`)
- `test_local_test_runner_isolates_snapshot_mutation_and_captures_runtime_exception` (returns `status="nonzero_exit"` on callable exception; caller's `SnapshotBundle` remains untouched)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_sandbox_local.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `base.py` and `local_runner.py`**

- Define `@runtime_checkable class SandboxRunner(Protocol)` with `async def run(self, request: SandboxRequest) -> SandboxResult`.
- `LocalTestRunner` accepts a registry `dict[str, Callable[[SnapshotBundle, Callable[[str, str], None]], list[dict[str, Any]] | Awaitable[list[dict[str, Any]]]]]` keyed by exact `extractor_code` string (or registered via `register(code, fn)`). Deep-copies `request.snapshot`, enforces `asyncio.wait_for(..., timeout=request.timeout_s)`, enforces `len(records) <= request.max_records`, and captures logs cleanly. Zero `exec()`, zero `subprocess`, zero Docker imports.

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_sandbox_local.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`5 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sandbox/ backend/tests/test_sandbox_local.py
git commit -m "feat(m0): add SandboxRunner protocol and exec-free LocalTestRunner"
```

---

### Task 10: `LLMRouter` Models & Guards (`CircuitBreaker`, Reserve-Then-Settle Budget, Fenced JSON)

**Files:**
- Create: `backend/faren/llm/__init__.py`
- Create: `backend/faren/llm/models.py`
- Create: `backend/faren/llm/guards.py`
- Test: `backend/tests/test_llm_guards.py`

**Interfaces:**
- Produces:
  - `RoleName`, `ResponseFormatMode`, `AttemptStatus` (including `"provider_error"`, `"truncated"`, `"circuit_open"`, `"rate_limited"`, `"server_error"`, `"timeout"`, `"connection_error"`, `"validation_error"`, `"client_error"`, `"ok"`)
  - `ModelTarget`, `CircuitBreakerConfig`, `RouterConfig`, `AttemptRecord`, `RouterResult[T]`
  - `LLMRouterError`, `BudgetExceededError`, `LLMTruncationError`, `LLMValidationError`, `LLMChainExhaustedError`
  - `CircuitBreaker` (`is_open`, `record_failure`, `open_immediately`, `record_success`, `remaining_cooldown`)
  - `TokenBudgetTracker` (`used_today`, `reserved_today`, `reserve(source_id, estimated_tokens, daily_limit) -> str`, `settle(reservation_id, actual_tokens) -> int`)
  - `normalize_finish_reason`, `is_truncated_reason`, `extract_json_payload`, `estimate_messages_tokens`

- [ ] **Step 1: Write failing tests in `backend/tests/test_llm_guards.py`**

Tests covering (including **Review Focus #3**):
- `test_model_target_and_router_config_reject_invalid_bounds` (`timeout_s <= 0`, `max_tokens < 64`, `call_deadline_s <= 0`, extra fields)
- `test_circuit_breaker_trips_at_threshold_opens_immediately_on_permanent_4xx_and_recovers` (uses injectable clock)
- `test_token_budget_reserve_then_settle_blocks_concurrent_overspend` (reserving `600` out of `1000` blocks a second concurrent reservation of `500` with `BudgetExceededError`; settling first reservation to `100` frees `500` so second succeeds; settling to `0` on failure releases full reservation)
- `test_truncation_reason_normalizes_openai_and_anthropic` (`"length"`, `"max_tokens"`, `"model_length"` → `True`; `"stop"`, `"end_turn"`, `None` → `False`)
- `test_extract_json_payload_handles_raw_fenced_and_prose_wrapped_and_rejects_garbage`

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_llm_guards.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `models.py` and `guards.py`**

- `ModelTarget`: `ConfigDict(extra="forbid")`, `provider: Literal["openai_compat", "openrouter", "fake"] = "openrouter"`, `api_key: SecretStr`, `extra_body: dict[str, Any] = {}`, `supports_structured_output: bool = True`, `response_format_mode: ResponseFormatMode = "json_object"`, `timeout_s: float = 30.0`, `max_tokens: int = 4096`.
- `RouterConfig`: adds `call_deadline_s: float = Field(default=60.0, gt=0.0)` (`ADR-002` R2).
- `CircuitBreaker.open_immediately(key: str)` opens circuit immediately for `cooldown_seconds` (`ADR-002` R2 permanent 401/402/404).
- `TokenBudgetTracker`: tracks `_used[(source_id, day)]` + active `_reservations[res_id] = (source_id, day, estimated)`; `reserve()` checks `used + active_reserved + estimated <= daily_limit`; `settle(res_id, actual_tokens)` removes reservation and adds `max(0, actual_tokens)` to `_used` (idempotent if called twice).

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_llm_guards.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`5 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/llm/ backend/tests/test_llm_guards.py
git commit -m "feat(m0): add LLMRouter models, circuit breaker, and reserve-then-settle budget tracker"
```

---

### Task 11: `LLMRouter` Engine & Deterministic `FakeLLM` Transport (`ADR-002` R1/R2/R5)

**Files:**
- Create: `backend/faren/llm/router.py`
- Create: `backend/faren/llm/fake.py`
- Test: `backend/tests/test_llm_router.py`

**Interfaces:**
- Consumes: `models.py`, `guards.py` from `faren.llm`, `PatchError` from `faren.sources.patch`
- Produces:
  - `RawLLMOutcome(BaseModel)` (`text: str`, `finish_reason: str | None`, `prompt_tokens: int`, `completion_tokens: int`, `total_tokens: int`, `reasoning_tokens: int`, `provider_error: str | None = None`)
  - `TransportError` hierarchy (`TransportRateLimitError`, `TransportStatusError`, `TransportTimeoutError`, `TransportConnectionError`, `TransportProviderError`)
  - `LLMTransport(Protocol)` with `async def invoke(self, target: ModelTarget, messages: list[dict[str, str]], *, max_tokens: int, temperature: float, timeout_s: float, response_format: dict[str, Any] | None) -> RawLLMOutcome`
  - `FakeLLM` implementing `LLMTransport` (scripted queue of outcomes/errors per target name; records every invocation; zero network / zero `openai` SDK import)
  - `LLMRouter` with `async def complete_structured(self, *, role: RoleName, messages: list[dict[str, str]], response_model: type[T], source_id: str, daily_token_budget: int | None = None, max_tokens: int | None = None, temperature: float = 0.0, validator: Callable[[T], Awaitable[Any]] | None = None, allow_self_correction: bool = True, max_total_attempts: int | None = None, call_deadline_s: float | None = None) -> RouterResult[T]`

- [ ] **Step 1: Write failing tests in `backend/tests/test_llm_router.py`**

Tests covering all `ADR-002` M0 requirements + **Review Focus #2 & #3**:
- `test_429_primary_fails_over_deterministically_to_secondary_without_network`
- `test_provider_error_empty_choices_or_200_error_body_fails_over_and_logs_status` (`ADR-002` R2)
- `test_permanent_401_402_404_opens_circuit_immediately_and_skips_subsequent_call` (`ADR-002` R2)
- `test_call_deadline_exceeded_aborts_chain_and_raises_exhausted` (uses injectable clock advancing past `call_deadline_s` — `ADR-002` R2)
- `test_truncation_never_invokes_validator_and_fails_over` (both `length` and `max_tokens`)
- `test_attempt_cap_enforces_chain_len_times_two_and_accounts_all_tokens`
- `test_fenced_json_fallback_when_supports_structured_output_is_false` (verifies `response_format is None` sent to `FakeLLM` and `used_fenced_fallback is True`)
- `test_async_validator_patch_error_triggers_self_correction_while_infra_error_propagates` (**Review Focus #2 / R1**: `PatchSyntaxError` feeds back for retry and succeeds; `OSError("docker socket gone")` propagates immediately with `1` LLM call, never retrying!)
- `test_concurrent_calls_respect_reserve_then_settle_daily_budget` (**Review Focus #3 / R5**: two concurrent tasks launched with `asyncio.gather`; second hits `BudgetExceededError` with `0` extra `FakeLLM` invocations; transport failure settles reservation to `0`)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_llm_router.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `router.py` and `fake.py`**

- `LLMRouter` accepts `config: RouterConfig`, `transport: LLMTransport`, optional `budget_tracker`, optional `clock`.
- In `complete_structured`:
  - Checks `call_deadline_s` (default `config.call_deadline_s`) before every attempt and clamps `attempt_timeout_s = min(target.timeout_s, remaining_deadline)`.
  - Reserves budget via `budget.reserve(...)` before `transport.invoke(...)` and settles in `try ... finally` to actual `total_tokens` (or `0` on transport exception).
  - Handles `TransportProviderError` (or `outcome.provider_error is not None`) → `status="provider_error"`, records circuit failure, fails over.
  - Handles `TransportStatusError` with `status_code in {401, 402, 404}` → `status="client_error"`, calls `circuit_breaker.open_immediately(target.name)`, fails over.
  - Checks `is_truncated_reason(outcome.finish_reason)` BEFORE JSON extraction/validation → records `status="truncated"`, fails over.
  - Calls `await validator(parsed)` inside `try ... except (PatchError, ValidationError, LLMValidationError)` ONLY; any other exception (such as `OSError`, `RuntimeError`, `asyncio.CancelledError`) propagates immediately without self-correction (`ADR-002` R1).
  - Enforces `hard_cap = min(max_total_attempts or chain_len * 2, chain_len * 2)`.
- `FakeLLM` lives in `fake.py` with zero network/SDK imports; supports scripted outcomes, delays (via `asyncio.Event` for concurrency tests), and error injection.

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_llm_router.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`9 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/llm/router.py backend/faren/llm/fake.py backend/tests/test_llm_router.py
git commit -m "feat(m0): add LLMRouter engine and deterministic FakeLLM transport"
```

---

### Task 12: FastAPI App Factory, `127.0.0.1` Entrypoint & Host/Origin Security Guard

**Files:**
- Create: `backend/faren/api/security.py`
- Create: `backend/faren/api/app.py`
- Create: `backend/faren/__main__.py`
- Test: `backend/tests/test_api_security.py`

**Interfaces:**
- Consumes: `open_connection`, `run_migrations`, `get_journal_mode`, `get_schema_version` from `faren.storage.db`
- Produces:
  - `LocalhostGuardMiddleware` (ASGI middleware rejecting foreign `Host` / `Origin` with `403`, never emitting `Access-Control-Allow-*` headers)
  - `HealthResponse(BaseModel)` (`status: Literal["ok"]`, `version: str`, `db_journal_mode: str`, `schema_version: str | None`)
  - `create_app(*, db_path: Path | None = None, heartbeat_interval_s: float = 5.0) -> FastAPI`
  - `DEFAULT_HOST = "127.0.0.1"`, `DEFAULT_PORT = 8000` in `backend/faren/__main__.py`

- [ ] **Step 1: Write failing tests in `backend/tests/test_api_security.py`**

Tests covering **Review Focus #1** + spec §1.3 / §6 M0:
- `test_health_endpoint_accepts_localhost_and_127_and_reports_wal` (tests `Host: 127.0.0.1:8000`, `Host: localhost:8000`, `Host: [::1]:8000`; verifies `db_journal_mode == "wal"` and `schema_version == "0001_initial.sql"`)
- `test_rejects_foreign_and_spoofed_host_headers` (parameterized over `evil.example`, `localhost.evil.com`, `127.0.0.1.evil.com`, `127.0.0.1:8000@evil.com`, `""` → all return `403`)
- `test_rejects_foreign_and_spoofed_origin_headers` (parameterized over `http://evil.example`, `https://evil.example`, `http://localhost.evil.com`, `http://127.0.0.1.evil.com`, `null`, `file://` → all return `403`, while `http://127.0.0.1:5173` and `http://localhost:5173` return `200`)
- `test_cors_headers_never_emitted_even_on_options` (asserts zero headers starting with `access-control-allow-` on `GET /api/health` and `OPTIONS /api/health`)
- `test_server_entrypoint_defaults_strictly_to_loopback_127_0_0_1` (asserts `DEFAULT_HOST == "127.0.0.1"` and CLI parser rejects non-loopback host unless explicit? Even better: `DEFAULT_HOST == "127.0.0.1"`, never `0.0.0.0`)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_api_security.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `security.py`, `app.py`, and `__main__.py`**

- `LocalhostGuardMiddleware` (pure ASGI middleware so it handles both HTTP and SSE streaming cleanly without buffering responses):
  - Parse `Host` via `urllib.parse.urlsplit(f"http://{host}")` rejecting `@` userinfo, path, query, or hostname not in `{"127.0.0.1", "localhost", "::1"}`.
  - If `Origin` header is present: parse via `urllib.parse.urlsplit(origin)` requiring `scheme == "http"`, no userinfo/path/query/fragment, and `hostname in {"127.0.0.1", "localhost", "::1"}`; otherwise return `403` JSON `{"detail": "Forbidden origin"}`.
  - Do NOT add `CORSMiddleware`.
- `create_app`: lifespan opens SQLite WAL at `db_path` (default `Path("data/faren.db")`), runs `run_migrations`, stores connection on `app.state`, closes on shutdown. Mounts `GET /api/health`.
- `backend/faren/__main__.py`: CLI via `argparse` defaulting `--host` to `127.0.0.1` and `--port` to `8000` (refusing `0.0.0.0` in v1 with a clear error message per spec §1.3!).

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_api_security.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`5 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/api/security.py backend/faren/api/app.py backend/faren/__main__.py backend/tests/test_api_security.py
git commit -m "feat(m0): add FastAPI app, 127.0.0.1 entrypoint, and localhost Host/Origin guard"
```

---

### Task 13: Async `EventBus` & `GET /api/events` Typed SSE Stream

**Files:**
- Create: `backend/faren/api/sse.py`
- Modify: `backend/faren/api/app.py`
- Test: `backend/tests/test_api_sse.py`

**Interfaces:**
- Consumes: `SSEEvent`, `HeartbeatPayload`, `make_heartbeat_event` from `faren.api.events_models`
- Produces:
  - `EventBus` (`subscribe(radar_id: str | None = None) -> AsyncIterator[SSEEvent]`, `publish(event: SSEEvent) -> int`, `subscriber_count: int`)
  - `GET /api/events` endpoint (optional `?radar_id=...`, optional `Last-Event-ID` header accepted with M0 live-only non-replay behavior, `text/event-stream` framing `id: <event_id>\nevent: <type>\ndata: <json>\n\n`)

- [ ] **Step 1: Write failing tests in `backend/tests/test_api_sse.py`**

Tests covering **Review Focus #4** + spec §3.9 v1.1:
- `test_sse_endpoint_emits_valid_system_heartbeat_envelopes` (opens streaming request to `/api/events` with `heartbeat_interval_s=0.05`, reads 2 SSE frames, parses `data:` JSON into `SSEEvent.model_validate_json`, asserts `v == 1`, `type == "system.heartbeat"`, `HeartbeatPayload.model_validate(evt.payload).seq` increments `1, 2`)
- `test_sse_endpoint_filters_by_radar_id_and_accepts_last_event_id_live_only` (publishes events for `rad_1` and `rad_2` + passes `Last-Event-ID: evt_old`; client subscribed to `?radar_id=rad_1` receives `rad_1` + heartbeats only and does NOT receive pre-connect historical events)
- `test_sse_disconnect_cleans_up_subscriber_with_zero_leak` (closes streaming client, asserts `app.state.event_bus.subscriber_count == 0`)
- `test_event_bus_bounded_queue_does_not_block_healthy_subscribers` (slow subscriber fills bounded queue; publisher drops oldest/skips full queue without raising or blocking a fast subscriber)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_api_sse.py -v`
Expected: FAIL (`404` or `ModuleNotFoundError`).

- [ ] **Step 3: Implement `backend/faren/api/sse.py` and mount in `app.py`**

- `EventBus`: maintains active subscribers as bounded `asyncio.Queue[SSEEvent](maxsize=64)` entries with optional `radar_id` filter. `publish()` drops the oldest item on `QueueFull` before `put_nowait` so a stalled consumer never stalls other subscribers or leaks RAM. Always removes subscriber in `finally:`.
- `GET /api/events`: streams `StreamingResponse(..., media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})`. Uses `asyncio.wait_for(queue.get(), timeout=heartbeat_interval_s)` to emit `make_heartbeat_event(seq)` whenever idle, and exits cleanly when `await request.is_disconnected()` or stream closes.
- Ensure `SSEEvent` and `HeartbeatPayload` are registered in the FastAPI OpenAPI schema (`app.openapi` extra schemas or a typed schema component hook) so Task 14's OpenAPI→TS codegen exports them directly without manual duplication!

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_api_sse.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`4 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/api/sse.py backend/faren/api/app.py backend/tests/test_api_sse.py
git commit -m "feat(m0): add bounded EventBus and typed /api/events SSE heartbeat stream"
```

---

### Task 14: Deterministic OpenAPI → TypeScript Codegen & CI Drift Gate

**Files:**
- Create: `backend/faren/api/export_openapi.py`
- Create: `frontend/openapi.json`
- Create: `frontend/src/api/generated.ts`
- Modify: `frontend/package.json`
- Modify: `.github/workflows/ci.yml`
- Test: `backend/tests/test_openapi_export.py`

**Interfaces:**
- Consumes: `create_app` from `faren.api.app`, `SSEEvent`, `HeartbeatPayload` from `faren.api.events_models`
- Produces:
  - `export_openapi_schema(output_path: Path) -> dict[str, Any]` (`python -m faren.api.export_openapi`)
  - `npm run codegen` generating `frontend/src/api/generated.ts` with `components["schemas"]["SSEEvent"]`, `components["schemas"]["HeartbeatPayload"]`, and `components["schemas"]["HealthResponse"]`
  - CI step running export + codegen + `git diff --exit-code frontend/openapi.json frontend/src/api/generated.ts`

- [ ] **Step 1: Write failing test in `backend/tests/test_openapi_export.py`**

```python
import json
from pathlib import Path

from faren.api.export_openapi import export_openapi_schema


def test_openapi_export_is_deterministic_and_includes_sse_and_health_schemas(tmp_path: Path) -> None:
    out1 = tmp_path / "openapi1.json"
    out2 = tmp_path / "openapi2.json"
    schema = export_openapi_schema(out1)
    export_openapi_schema(out2)

    assert out1.read_text(encoding="utf-8") == out2.read_text(encoding="utf-8")
    schemas = schema["components"]["schemas"]
    assert "HealthResponse" in schemas
    assert "SSEEvent" in schemas
    assert "HeartbeatPayload" in schemas
    assert "ToolRegistry" not in schemas
    assert "Skill" not in schemas
    parsed = json.loads(out1.read_text(encoding="utf-8"))
    assert "/api/events" in parsed["paths"]
    assert "/api/health" in parsed["paths"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_openapi_export.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `export_openapi.py`, run codegen, and wire CI drift gate**

- `export_openapi.py`: builds `create_app(db_path=None)` (no DB file created during schema export!), retrieves `app.openapi()`, injects `SSEEvent` and `HeartbeatPayload` JSON schemas into `components.schemas` if not already referenced directly by FastAPI, and writes sorted UTF-8 JSON with trailing newline to `output_path` (default `frontend/openapi.json`).
- Add `"codegen": "openapi-typescript openapi.json -o src/api/generated.ts"` to `frontend/package.json`.
- Update `.github/workflows/ci.yml` to run:
  ```bash
  uv run python -m faren.api.export_openapi frontend/openapi.json
  cd frontend && npm run codegen
  git diff --exit-code frontend/openapi.json frontend/src/api/generated.ts
  ```

- [ ] **Step 4: Run codegen, tests, lint, typecheck, and drift check**

Run:
```bash
uv run pytest backend/tests/test_openapi_export.py -v
uv run python -m faren.api.export_openapi frontend/openapi.json
cd frontend && npm run codegen && npm run typecheck && cd ..
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS, `frontend/src/api/generated.ts` contains `SSEEvent`, `HeartbeatPayload`, `HealthResponse`.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/api/export_openapi.py backend/tests/test_openapi_export.py frontend/package.json frontend/openapi.json frontend/src/api/generated.ts .github/workflows/ci.yml
git commit -m "feat(m0): add deterministic OpenAPI to TypeScript codegen and CI drift gate"
```

---

### Task 15: Minimal React Shell & TDD Typed SSE Client (Neutral `tokens.css`)

**Files:**
- Create: `frontend/src/api/sseClient.ts`
- Create: `frontend/src/api/sseClient.test.ts`
- Modify: `frontend/src/styles/tokens.css`
- Modify: `frontend/src/App.tsx`
- Modify: `frontend/src/main.tsx`
- Delete: `frontend/src/smoke.test.ts`

**Interfaces:**
- Consumes: `components["schemas"]["SSEEvent"]`, `components["schemas"]["HeartbeatPayload"]`, `components["schemas"]["HealthResponse"]` from `./generated`
- Produces:
  - `type SSEEvent = components["schemas"]["SSEEvent"]`
  - `type HeartbeatPayload = components["schemas"]["HeartbeatPayload"]`
  - `type ConnectionStatus = "connecting" | "connected" | "disconnected"`
  - `parseSSEEvent(raw: string): SSEEvent | null`
  - `createSSEConnection(url: string, handlers: SSEHandlers, eventSourceFactory?: EventSourceFactory): { close(): void }`
  - Neutral walking-skeleton `App.tsx` showing live connection status (`Connected` / `Disconnected` / `Connecting`), heartbeat sequence count, last event timestamp/ID, and backend WAL status — strictly referencing CSS variables in `tokens.css` (zero hardcoded hex colors or font families in `.tsx`/`.ts`).

- [ ] **Step 1: Write failing Vitest tests in `frontend/src/api/sseClient.test.ts`**

Tests covering:
- `parseSSEEvent` parses a valid `v: 1` `system.heartbeat` JSON string into a typed `SSEEvent` and rejects malformed JSON or `v !== 1` (returns `null`).
- `createSSEConnection` transitions `connecting -> connected` on `open` / heartbeat receipt, increments heartbeat count on `system.heartbeat` messages, transitions to `disconnected` on `EventSource` `error` event (while keeping native reconnect active or scheduling reconnect), and returns to `connected` when a subsequent `open` / heartbeat arrives.
- `App` component renders heartbeat counter updating live when mocked `EventSource` emits `system.heartbeat` events, and displays `"Disconnected"` state when stream errors out.

- [ ] **Step 2: Run Vitest to verify tests fail**

Run: `cd frontend && npm test`
Expected: FAIL (`Cannot find module './sseClient'`).

- [ ] **Step 3: Implement `sseClient.ts`, refine neutral `tokens.css`, and wire `App.tsx`**

- `sseClient.ts` imports `components` directly from `./generated` (never hand-copies `SSEEvent` fields!). Listens to both `"system.heartbeat"` named SSE events and default `"message"` fallback.
- `App.tsx` fetches `GET /api/health` on mount, opens `createSSEConnection("/api/events", ...)`, displays:
  - Heading: `Faren — M0 Walking Skeleton`
  - Connection status indicator (`Connecting` / `Connected` / `Disconnected`)
  - Heartbeat count (`seq`), last `server_time`, last `event_id`
  - Backend health (`status`, `db_journal_mode`, `schema_version`)
- Ensure `grep -rnE '#[0-9a-fA-F]{3,8}' frontend/src --exclude=tokens.css` returns **zero matches** and no font-family literals appear outside `tokens.css`.

- [ ] **Step 4: Run full frontend and backend verification**

Run:
```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy --strict backend
uv run pytest -m "not docker and not llm_live" -rs
uv run python -m faren.api.export_openapi frontend/openapi.json
cd frontend && npm run codegen && npm run typecheck && npm test && npm run build && cd ..
git diff --exit-code frontend/openapi.json frontend/src/api/generated.ts
```
Expected: All commands exit `0`; `0 skipped` in pytest; zero hardcoded hex colors outside `tokens.css`.

- [ ] **Step 5: Commit**

```bash
git add frontend/
git commit -m "feat(m0): add typed SSE client and neutral React heartbeat shell"
```

---

## Self-Review Checklist (Author Verification)

1. **Spec coverage (`docs/spec/architecture.md` v1.1 §6 M0):**
   - `uv`, `ruff`, `mypy --strict`, `pytest` markers → Task 1
   - GitHub Actions CI (early, zero `continue-on-error`) → Task 2 (+ Task 14 drift gate)
   - SQLite WAL + idempotent migration runner → Task 3
   - All 12 core contracts (`RecordSchema`, `Record`, `Expectations`, `FetchPlan`, `SnapshotBundle`, `SourceSpec`, `ChangeEvent`, `HealthMetrics`, `RunResult`, `SSEEvent`, `SandboxRunner`+`LocalTestRunner`, `LLMRouter`+`FakeLLM`) + atomic `SourceSpecPatch` → Tasks 4–11 (`ToolRegistry` & `Skill` excluded)
   - FastAPI + `127.0.0.1` + Host/Origin guard + CORS disabled → Task 12
   - `/api/events` SSE with `system.heartbeat`, `v: 1`, `Last-Event-ID` live-only, disconnect cleanup → Task 13
   - OpenAPI→TS codegen with CI drift check → Task 14
   - Neutral React shell with `tokens.css` + Vitest TDD SSE client → Task 15
2. **ADR-002 R1–R6 coverage:** R1 async validator + narrow catch (Task 11); R2 `call_deadline_s`, `provider_error`, permanent 401/402/404 immediate open (Tasks 10–11); R3 `record_key: list[str]`, duplicate normalized key rejection, absolute `http(s)` URL only (Tasks 4–5); R4 no Anthropic/real SDK in M0 (Task 11); R5 reserve-then-settle budget (Tasks 10–11); R6 zero host `exec()` (Tasks 6 & 9).
3. **Type consistency:** `record_key: list[str]` in `SourceSpec` matches `validate_record_batch(..., record_key: list[str])` and `build_canonical_record_key`; `SSEEvent` generated in Task 14 matches `sseClient.ts` import in Task 15; `PatchError` from Task 6 matches `LLMRouter` narrow catch in Task 11.
4. **Review Focus coverage:** All 5 failure modes explicitly pinned to Tasks 4, 10, 11, 12, and 13.
5. **Proportion:** 15 focused tasks (within Opus's 12–20 target), concise signatures and assertions without code transcripts.
