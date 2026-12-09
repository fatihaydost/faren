# M0 Walking Skeleton, Core Contracts & CI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build Faren's M0 walking skeleton—Python 3.12 backend tooling, CI pipeline, SQLite WAL storage + migration runner, all 12 core Pydantic v2 contracts, `SandboxRunner` Protocol + `LocalTestRunner`, resilient `LLMRouter` + deterministic `FakeLLM`, localhost-guarded FastAPI + typed `system.heartbeat` SSE endpoint, OpenAPI→TS codegen, and a neutral-styled React shell displaying live heartbeats and reconnect state.

**Architecture:** Modular monolith under `backend/faren/` (`storage/`, `records/`, `sources/`, `radar/`, `sandbox/`, `llm/`, `api/`) paired with a React + TypeScript + Vite + Tailwind frontend under `frontend/`. All cross-layer boundaries are strict Pydantic v2 models (`ConfigDict(extra="forbid")`), exported deterministically to OpenAPI JSON and compiled into `frontend/src/api/generated.ts` so frontend and backend share one single source of truth.

**Tech Stack:** Python 3.12 (`uv`, `ruff`, `mypy --strict` + `pydantic.mypy`, `pytest`, `pytest-asyncio`, FastAPI, Uvicorn, Pydantic v2, `sqlite3`), React + TypeScript + Vite + Tailwind CSS + Vitest + `openapi-typescript`, GitHub Actions CI.

**Spec:** `docs/spec/architecture.md` (Approved v1.2), `docs/adr/001-docker-sandbox-transport.md`, `docs/adr/002-llm-router-patch-protocol.md`

---

## Global Constraints

- **Python / Typecheck:** Python `3.12` (`.python-version` = `3.12`), `uv` dependency management (`uv.lock` committed), `ruff check .` & `ruff format --check .`, and `mypy --strict backend` with the Pydantic v2 mypy plugin (`pydantic.mypy`).
- **Testing honesty (C8):** `pytest --strict-markers -m "not docker and not llm_live" -rs` must pass with **0 skipped** tests, mechanically enforced by a `conftest.py` session hook that fails pytest whenever `skipped > 0` (unless `--allow-skips` is explicitly passed); no CI step may use `continue-on-error`.
- **Scope guard (strictly out of M0):** NO `ToolRegistry`, NO `Skill`, NO Docker calls (`DockerSandboxRunner` is M2), NO real HTTP fetcher or real LLM SDK network calls (M1/M2), NO diff engine (M1), NO unused domain SQL tables in M0 (`0001_initial.sql` stays minimal; domain tables enter in the first milestone that uses them), NO brand visual polish (`design-taste-frontend` and Set A tokens start in M1; M0 uses neutral CSS variables in `tokens.css` only).
- **Security (ADR-001 / ADR-002 / Spec §1.3):** Server binds strictly to `127.0.0.1` (never `0.0.0.0`); API rejects non-localhost `Host`, non-allowlisted `Origin` (localhost ports `{8000, 5173}` only), and `Sec-Fetch-Site: cross-site` with `403`, disables CORS (zero `Access-Control-Allow-*` headers), and `GET` endpoints never mutate state; LLM-authored code is NEVER `exec()`'d on the host (`ADR-002` R6); `LocalTestRunner` lives outside production runtime (`faren/testing/`); `url` fields accept ONLY absolute `http://`/`https://` URLs (`ADR-002` R3); zero hardcoded hex colors or font families in React components (all styling through `tokens.css` variables).
- **Language & Git:** Code, comments, docs, and commit messages in English; zero AI/agent attribution lines (`Co-Authored-By`, etc.) in commits.

## Review Focus

1. **Prefix/suffix-spoofed `Host`, unauthorized local `Origin` ports, & `Sec-Fetch-Site: cross-site`:** `Host: localhost.evil.com`, `Origin: http://127.0.0.1.evil.com`, `Origin: http://localhost:3000` (non-allowlisted port), `Origin: null`, `Sec-Fetch-Site: cross-site`, and `OPTIONS` preflight must return `403` with zero `Access-Control-Allow-*` headers → pinned in **Task 12**.
2. **Infrastructure errors inside async `LLMRouter` validator (`ADR-002` R1):** Raising `OSError` / `RuntimeError` inside `validator` must propagate immediately rather than sending a fake "fix your patch" self-correction to the model; only `ModelCorrectableError` (including `PatchError` and `LLMValidationError`) and `ValidationError` trigger self-correction → pinned in **Task 11**.
3. **Concurrent async token budget overspend (`ADR-002` R5):** Two concurrent `complete_structured` calls sharing a `budget_key` must not bypass `daily_token_budget`; reserve-then-settle locks estimated tokens before transport and settles to actual usage (or `0` on transport failure) in `finally` → pinned in **Tasks 10 & 11**.
4. **SSE subscriber leaks and slow-consumer event loss (C7):** Client disconnects must remove the subscriber from `EventBus` (`subscriber_count == 0`), and a full subscriber queue must **close that slow subscriber's stream** (never silently dropping events like `run.finished`) without blocking healthy subscribers → pinned in **Task 13**.
5. **Unsafe relative/`javascript:` `record.url` and whitespace/NFC duplicate `record_key` (`ADR-002` R3, C1):** Relative paths (`/burs/1`), `javascript:alert(1)`, and duplicate normalized keys (`" B-1 "` vs `"B-1"`, or NFC/NFD equivalents) within a single run must be rejected, while case-distinct keys (`"AbC"` vs `"abc"`) remain distinct → pinned in **Task 4**.

---

## File Structure

### Backend (`backend/`)
- `pyproject.toml`, `.python-version`, `uv.lock` — Python 3.12 project config, dependencies, `ruff`, `mypy --strict`, `pytest` markers.
- `backend/faren/__init__.py` — package root & version constant.
- `backend/faren/errors.py` — neutral shared exception base `ModelCorrectableError` (keeps `llm/` decoupled from `sources/` per C5).
- `backend/faren/__main__.py` — CLI entrypoint binding `uvicorn` strictly to `127.0.0.1` (default port `8000`).
- `backend/faren/storage/db.py` — async `Database` wrapping one SQLite WAL writer connection on a single-threaded `ThreadPoolExecutor(max_workers=1)`, XDG/env default path (independent of `cwd`), and idempotent numbered SQL migration runner (C6).
- `backend/faren/storage/migrations/0001_initial.sql` — minimal M0 baseline migration (`app_metadata`; domain tables enter in M1+ when first consumed).
- `backend/faren/records/models.py` — `FieldDef`, `RecordSchema`, `Expectations`, `Record`, case-preserving NFC+trim+collapse canonical key normalization (C1), absolute `http(s)` URL validation, batch duplicate-key & schema validator.
- `backend/faren/sources/models.py` — `BrowserAction`, typed `PaginationRule` (`NextLinkPagination` | `UrlTemplatePagination`, C4), `FetchPlan`, `CapturedXHR`, `SnapshotDoc`, `SnapshotBundle`, `Learning`, `SourceSpec`.
- `backend/faren/sources/patch.py` — `SearchReplaceBlock`, `ReplaceExtractorCodeOp`, `PatchExtractorBlocksOp`, `AddLearningOp`, `RetireLearningOp`, `SourceSpecPatch`, `PatchError(ModelCorrectableError)` hierarchy, `validate_extractor_ast`, copy-on-write `apply_patch_operations` (zero `exec()`).
- `backend/faren/radar/models.py` — `GraduationState`, `HealthState` (including `"probation"`, C2), `ChangeEvent`, `HealthMetrics`, `RunResult`.
- `backend/faren/api/events_models.py` — `SSEEvent` with lexicographically time-sortable ULID `event_id` (C7), `SSEEventType` (with `system.heartbeat`), `HeartbeatPayload`.
- `backend/faren/sandbox/base.py` — `SandboxStatus`, `SandboxRequest`, `SandboxRunResult`, `SandboxRunner` Protocol aligned 1:1 with `ADR-001 §7` (C3).
- `backend/faren/testing/local_runner.py` — `LocalTestRunner` kept out of production runtime `sandbox/` (L1 unit-test registry of hand-authored callables; zero `exec()`, zero Docker).
- `backend/faren/llm/models.py` — `RoleName`, `AttemptStatus`, `ModelTarget`, `CircuitBreakerConfig`, `RouterConfig`, `AttemptRecord` (`budget_key`, C5), `RouterResult`, typed `LLMRouterError` hierarchy (`LLMValidationError(ModelCorrectableError)`).
- `backend/faren/llm/guards.py` — `CircuitBreaker` (with `open_immediately` for permanent 401/402/404), `TokenBudgetTracker` (reserve-then-settle keyed by `budget_key`), `normalize_finish_reason`, `is_truncated_reason`, `extract_json_payload`.
- `backend/faren/llm/router.py` — `LLMTransport` Protocol + `LLMRouter` (`complete_structured` keyed by `budget_key`, failover, `call_deadline_s`, `provider_error`, truncation gate, `<= chain_len * 2`, async `validator` catching `(ModelCorrectableError, ValidationError)` only — zero import from `faren.sources`).
- `backend/faren/llm/fake.py` — deterministic `FakeLLM` transport implementing scripted responses, `429`/`5xx`/`401`/`404`/timeout/`provider_error`/truncation/fenced-JSON without touching any network.
- `backend/faren/api/security.py` — strict `LocalhostGuardMiddleware` validating `Host`, `Origin` (with explicit port allowlist `{8000, 5173}`), and `Sec-Fetch-Site: cross-site`, zero CORS headers.
- `backend/faren/api/sse.py` — async `EventBus`, bounded subscriber queues that **close slow subscribers on overflow** (C7), `GET /api/events` router emitting typed `system.heartbeat`, disconnect cleanup, `Last-Event-ID` live-only policy.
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

### Task 1: Backend Project Tooling, Shared Error Base & Zero-Skip Pytest Gate

**Files:**
- Create: `.python-version`
- Create: `pyproject.toml`
- Create: `backend/faren/__init__.py`
- Create: `backend/faren/errors.py`
- Create: `backend/tests/conftest.py`
- Create: `backend/tests/test_smoke.py`

**Interfaces:**
- Produces: `faren.__version__: str = "0.1.0"`; `ModelCorrectableError(Exception)` in `faren.errors`; `uv` virtual environment with `ruff`, `mypy --strict` (`pydantic.mypy`), `pytest --strict-markers`, `pytest-asyncio`, `fastapi`, `uvicorn`, `pydantic`, `httpx`; pytest markers `docker`, `llm_live`, `fixture`; zero-skip enforcement hook in `conftest.py` (C8).

- [ ] **Step 1: Create `.python-version` (`3.12`) and `pyproject.toml`**

Configure `pyproject.toml` with:
- `[project]`: `name = "faren"`, `version = "0.1.0"`, `requires-python = ">=3.12"`, runtime dependencies `fastapi>=0.115`, `uvicorn>=0.32`, `pydantic>=2.10`.
- `[dependency-groups]` `dev`: `pytest>=8.3`, `pytest-asyncio>=0.25`, `httpx>=0.28`, `ruff>=0.9`, `mypy>=1.14`.
- `[tool.hatch.build.targets.wheel]` (or `setuptools` / `uv_build`) pointing `packages = ["backend/faren"]`, and `[tool.pytest.ini_options]` setting `pythonpath = ["backend"]`, `testpaths = ["backend/tests"]`, `asyncio_mode = "auto"`, `addopts = ["--strict-markers"]`, `markers = ["docker: real Docker sandbox tests", "llm_live: live LLM API tests", "fixture: local breakable fixture integration tests"]`.
- `[tool.ruff]` (`line-length = 100`, `target-version = "py312"`, `src = ["backend"]`) and `[tool.ruff.lint]` (`select = ["E", "F", "I", "B", "UP", "ASYNC"]`).
- `[tool.mypy]` (`python_version = "3.12"`, `strict = true`, `plugins = ["pydantic.mypy"]`, `mypy_path = "backend"`, `explicit_package_bases = true`).

- [ ] **Step 2: Create package root, `errors.py`, zero-skip `conftest.py`, and smoke test**

- `backend/faren/__init__.py`: exports `__version__ = "0.1.0"`.
- `backend/faren/errors.py`: defines `class ModelCorrectableError(Exception): """Errors eligible for LLM self-correction feedback."""` (C5).
- `backend/tests/conftest.py`: adds `--allow-skips` option and a `pytest_sessionfinish` hook (using terminal reporter / report tracking) that sets `session.exitstatus = pytest.ExitCode.TESTS_FAILED` whenever `skipped_count > 0` and `--allow-skips` is not passed (C8).
- `backend/tests/test_smoke.py`:
```python
import faren
from faren.errors import ModelCorrectableError


def test_package_exposes_version_and_base_error() -> None:
    assert faren.__version__ == "0.1.0"
    assert issubclass(ModelCorrectableError, Exception)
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
git add .python-version pyproject.toml uv.lock backend/faren/__init__.py backend/faren/errors.py backend/tests/conftest.py backend/tests/test_smoke.py
git commit -m "chore(m0): initialize Python 3.12 uv workspace, strict mypy, and zero-skip pytest gate"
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

### Task 3: Async SQLite WAL Database & Idempotent SQL Migration Runner (C6)

**Files:**
- Create: `backend/faren/storage/__init__.py`
- Create: `backend/faren/storage/db.py`
- Create: `backend/faren/storage/migrations/0001_initial.sql`
- Test: `backend/tests/test_storage_db.py`

**Interfaces:**
- Consumes: `sqlite3`, `concurrent.futures.ThreadPoolExecutor`, `pathlib.Path`
- Produces:
  - `resolve_default_db_path() -> Path` (`FAREN_DB_PATH` env var if set, else `~/.local/share/faren/faren.db` — independent of `cwd`)
  - `open_connection(db_path: Path) -> sqlite3.Connection`
  - `run_migrations(conn: sqlite3.Connection, migrations_dir: Path | None = None) -> list[str]`
  - `get_schema_version(conn: sqlite3.Connection) -> str | None`
  - `get_journal_mode(conn: sqlite3.Connection) -> str`
  - `Database(db_path: Path)` async wrapper owning a single SQLite writer connection on a single-threaded `ThreadPoolExecutor(max_workers=1)`:
    - `async def initialize(self, migrations_dir: Path | None = None) -> list[str]`
    - `async def run(self, fn: Callable[[sqlite3.Connection], T]) -> T`
    - `async def journal_mode(self) -> str`
    - `async def schema_version(self) -> str | None`
    - `async def close(self) -> None`

- [ ] **Step 1: Write failing tests in `backend/tests/test_storage_db.py`**

Tests covering:
- `test_resolve_default_db_path_is_independent_of_cwd_and_respects_env` (changing `cwd` does not alter default path; setting `FAREN_DB_PATH` overrides it)
- `test_database_enables_wal_foreign_keys_and_runs_on_single_writer_thread` (opens `Database(tmp_path / "nested" / "faren.db")`, awaits `initialize()`, checks `await db.journal_mode() == "wal"`, `PRAGMA foreign_keys == 1`, and concurrent `asyncio.gather` calls execute cleanly on the single dedicated SQLite thread)
- `test_migrations_apply_in_order_and_are_idempotent` (applies `0001_initial.sql`, verifies `app_metadata` + `schema_migrations` exist and NO unused M1–M6 tables like `skills`/`mcp_servers` exist yet; re-running returns `[]`; adding a temporary `0002_test.sql` in a copied `migrations_dir` applies only `0002_test.sql` and updates `schema_version`)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_storage_db.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'faren.storage'`).

- [ ] **Step 3: Implement `db.py` and minimal `0001_initial.sql`**

- `resolve_default_db_path()`: returns `Path(os.environ["FAREN_DB_PATH"]).expanduser()` if set, else `Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "faren" / "faren.db"`.
- `open_connection(db_path)`: creates parent directories, opens `sqlite3.connect(db_path)` (normal thread-checked connection created strictly inside the single worker thread), sets `row_factory = sqlite3.Row`, runs `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;`.
- `run_migrations(conn, migrations_dir=None)`: ensures `schema_migrations(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)`, applies each unapplied sorted `*.sql` script atomically inside a transaction, records version + UTC ISO timestamp, returns newly applied filenames.
- `Database`: creates a dedicated `ThreadPoolExecutor(max_workers=1, thread_name_prefix="faren-sqlite")`; opens the SQLite connection on that single thread inside `initialize()`, executes all callbacks via `loop.run_in_executor(self._executor, ...)`, and closes connection + shuts down executor inside `close()`.
- `0001_initial.sql`: defines minimal M0 table `app_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)` and seeds `('schema_ready', '1', datetime('now'))`. Domain tables (`radars`, `sources`, `source_specs`, etc.) are intentionally deferred to the first milestone that consumes them (C6).

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_storage_db.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`3 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/storage/ backend/tests/test_storage_db.py
git commit -m "feat(m0): add single-writer async SQLite WAL database and idempotent migration runner"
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
- `test_validate_record_batch_rejects_duplicate_normalized_keys_and_preserves_case` (asserts `[{"id": " B-1 ", ...}, {"id": "B-1", ...}]` and NFC/NFD equivalents return duplicate-key error, while `[{"id": "AbC", ...}, {"id": "abc", ...}]` remain distinct — `ADR-002` R3 & C1)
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
- `normalize_key_value` applies **Unicode NFC + trim + internal whitespace collapse ONLY (`" ".join(unicodedata.normalize("NFC", str(v)).strip().split())`) — strictly case-preserving (NO `.lower()`, C1)**; `build_canonical_record_key` joins normalized `key_fields` values with `\x1f` (or returns single normalized value when `len(key_fields) == 1`); `validate_record_batch` detects duplicate normalized keys within the batch and reports them in `errors`.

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
  - `NextLinkPagination(BaseModel)` (`kind: Literal["next_link"] = "next_link"`, `selector: str`)
  - `UrlTemplatePagination(BaseModel)` (`kind: Literal["url_template"] = "url_template"`, `template: str` requiring `"{page}"`, `start_page: int = 1`, `end_page: int = 5` requiring `end_page >= start_page`)
  - `PaginationRule = Annotated[NextLinkPagination | UrlTemplatePagination, Field(discriminator="kind")]` (C4)
  - `FetchPlan(BaseModel)` (`seed_urls`, `tier`, `pagination: PaginationRule | None = None`, `max_pages`, `detail_link_selector`, `actions`, `secret_header_refs`)
  - `CapturedXHR(BaseModel)` (`url`, `method`, `status_code`, `content_type`, `body_sha256`, `raw_bytes_path`)
  - `SnapshotDoc(BaseModel)` (`url`, `content_type`, `status_code`, `sha256`, `raw_bytes_path`, `captured_xhr`)
  - `SnapshotBundle(BaseModel)` (`bundle_id`, `source_id`, `fetched_at`, `documents`)
  - `Learning(BaseModel)` (`id`, `note`, `category`, `active`, `retired_reason`)
  - `SourceSpec(BaseModel)` (`version`, `fetch_plan`, `record_schema`, `record_key: list[str]`, `expectations`, `extractor_code`, `learnings`, `author`, `summary`)

- [ ] **Step 1: Write failing tests in `backend/tests/test_sources_models.py`**

Tests covering:
- `test_fetch_plan_rejects_non_http_seed_url_and_excessive_max_pages` (rejects `file:///etc/passwd`, `max_pages=0`, `max_pages=51`)
- `test_fetch_plan_validates_typed_pagination_rules` (accepts `NextLinkPagination` and `UrlTemplatePagination`; rejects missing `"{page}"` placeholder, `end_page < start_page`, and raw string pagination — C4)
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
- Consumes: `ModelCorrectableError` from `faren.errors`, `Learning`, `LearningCategory`, `SourceSpec`, `SpecAuthor` from `faren.sources.models`
- Produces:
  - `PatchError(ModelCorrectableError)`, `PatchOperationError`, `PatchSyntaxError`, `PatchDryRunError` (C5)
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
  - `HealthState = Literal["healthy", "suspect", "confirmed_drift", "repairing", "probation", "needs_attention"]` (C2 — matches spec §3.6 health axis)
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

### Task 8: Core Contracts Group 4 — Versioned `SSEEvent` Envelope & Sortable ULID (Spec §3.9 v1.2, C7)

**Files:**
- Create: `backend/faren/api/__init__.py`
- Create: `backend/faren/api/events_models.py`
- Test: `backend/tests/test_events_models.py`

**Interfaces:**
- Produces:
  - `SSEEventType = Literal["system.heartbeat", "run.started", "fetch.completed", "extract.completed", "diff.computed", "health.changed", "repair.started", "repair.completed", "analyst.completed", "action.pending", "run.finished"]`
  - `HeartbeatPayload(BaseModel)` (`seq: int`, `server_time: datetime`)
  - `SSEEvent(BaseModel)` (`v: Literal[1] = 1`, `event_id: str`, `ts: datetime`, `radar_id: str | None`, `source_id: str | None`, `run_id: str | None`, `type: SSEEventType`, `payload: dict[str, Any]`)
  - `new_ulid(now_ms: int | None = None) -> str` (26-char Crockford Base32 lexicographically time-sortable ULID — zero external deps, C7)
  - `make_heartbeat_event(seq: int, *, now: datetime | None = None) -> SSEEvent`

- [ ] **Step 1: Write failing tests in `backend/tests/test_events_models.py`**

Tests covering:
- `test_ulid_is_26_char_crockford_and_lexicographically_time_sortable` (asserts `new_ulid(1000) < new_ulid(1001)` and exact 26-char Crockford Base32 alphabet — C7)
- `test_make_heartbeat_event_matches_spec_v1_2_envelope` (verifies `v == 1`, ULID `event_id`, `radar_id is None`, `source_id is None`, `run_id is None`, `type == "system.heartbeat"`, `payload` validates as `HeartbeatPayload`)
- `test_sse_event_rejects_unknown_type_and_wrong_version` (rejects `v=2`, `type="unknown.event"`, extra fields)
- `test_sse_event_non_heartbeat_requires_radar_or_source_context_and_round_trips` (asserts JSON round-trip preserves exact fields)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_events_models.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `backend/faren/api/events_models.py`**

Enforce `ConfigDict(extra="forbid")` on `HeartbeatPayload` and `SSEEvent`. Implement dependency-free `new_ulid(now_ms=None)` encoding 48-bit millisecond timestamp + 80-bit `os.urandom(10)` randomness into 26 Crockford Base32 characters so `event_id` sorts chronologically for M5 replay (C7). For `type == "system.heartbeat"`, validate `radar_id is None`, `source_id is None`, `run_id is None`, and validate `payload` through `HeartbeatPayload`. *(Note: per-event discriminated payload models expand in M1 when concrete domain events ship.)*

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_events_models.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`4 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/api/__init__.py backend/faren/api/events_models.py backend/tests/test_events_models.py
git commit -m "feat(m0): add versioned SSEEvent envelope with sortable ULID event_id"
```

---

### Task 9: `SandboxRunner` Protocol (`ADR-001 §7`) & Isolated `LocalTestRunner` (C3)

**Files:**
- Create: `backend/faren/sandbox/__init__.py`
- Create: `backend/faren/sandbox/base.py`
- Create: `backend/faren/testing/__init__.py`
- Create: `backend/faren/testing/local_runner.py`
- Test: `backend/tests/test_sandbox_local.py`

**Interfaces:**
- Consumes: `SnapshotBundle` from `faren.sources.models`
- Produces:
  - `SandboxStatus = Literal["ok", "timeout", "oom_killed", "extractor_error", "validation_error", "oversized_output", "transport_error"]` (1:1 match with `ADR-001 §7`, C3)
  - `SandboxLogEntry(BaseModel)` (`level: Literal["debug", "info", "warn", "error"]`, `message: str`)
  - `SandboxRequest(BaseModel)` (`run_id: str`, `extractor_code: str`, `snapshot: SnapshotBundle`, `timeout_s: float = 30.0`, `max_output_bytes: int = 10_485_760`, `max_records: int = 10_000`)
  - `SandboxRunResult(BaseModel)` (`status: SandboxStatus`, `records: list[dict[str, Any]]`, `logs: list[SandboxLogEntry]`, `exit_code: int`, `oom_killed: bool = False`, `duration_s: float`, `stderr_tail: str = ""`) (1:1 match with `ADR-001 §7`, C3)
  - `SandboxRunner(Protocol)` with `async def run(self, request: SandboxRequest) -> SandboxRunResult`
  - `SandboxConfigurationError(Exception)`
  - `LocalTestRunner` in `backend/faren/testing/local_runner.py` (segregated outside production runtime `sandbox/`; maps exact `extractor_code` to pre-registered Python test callables for L1 tests only — NEVER calls `exec()`)

- [ ] **Step 1: Write failing tests in `backend/tests/test_sandbox_local.py`**

Tests covering:
- `test_sandbox_request_and_result_match_adr_001_and_reject_invalid_bounds` (rejects `timeout_s <= 0`, `max_records <= 0`, `duration_s < 0`; verifies all 7 `ADR-001 §7` status values & `oom_killed`/`stderr_tail` fields)
- `test_local_test_runner_executes_registered_callable_and_returns_records` (also verifies `isinstance(runner, SandboxRunner)` runtime-checkable protocol)
- `test_local_test_runner_refuses_unregistered_code_without_exec` (asserts unregistered arbitrary Python code raises `SandboxConfigurationError`, proving zero `exec()` fallback)
- `test_local_test_runner_enforces_timeout_max_records_and_oversized_output` (returns `status="timeout"` on slow async callable; `status="validation_error"` when records exceed `max_records`; `status="oversized_output"` when serialized JSON exceeds `max_output_bytes`)
- `test_local_test_runner_isolates_snapshot_mutation_and_captures_extractor_error` (returns `status="extractor_error"` with `stderr_tail` populated on callable exception; caller's `SnapshotBundle` remains untouched)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_sandbox_local.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `sandbox/base.py` and `testing/local_runner.py`**

- Define `@runtime_checkable class SandboxRunner(Protocol)` with `async def run(self, request: SandboxRequest) -> SandboxRunResult` using exact `ADR-001 §7` fields.
- `LocalTestRunner` lives in `backend/faren/testing/local_runner.py` (kept strictly out of production `faren/sandbox/`). Accepts a registry of hand-authored callables keyed by exact `extractor_code`, deep-copies `request.snapshot`, enforces `asyncio.wait_for(..., timeout=request.timeout_s)`, checks `len(json.dumps(records).encode()) <= request.max_output_bytes` (`oversized_output`), checks `len(records) <= request.max_records` (`validation_error`), and captures exceptions as `extractor_error` with truncated `stderr_tail`. Zero `exec()`, zero `subprocess`, zero Docker imports.

- [ ] **Step 4: Run tests, lint, and typecheck**

Run:
```bash
uv run pytest backend/tests/test_sandbox_local.py -v
uv run ruff check . && uv run mypy --strict backend
```
Expected: PASS (`5 passed`), lint & strict mypy clean.

- [ ] **Step 5: Commit**

```bash
git add backend/faren/sandbox/ backend/faren/testing/ backend/tests/test_sandbox_local.py
git commit -m "feat(m0): add ADR-001 SandboxRunner protocol and isolated LocalTestRunner"
```

---

### Task 10: `LLMRouter` Models & Guards (`CircuitBreaker`, Reserve-Then-Settle Budget, Fenced JSON)

**Files:**
- Create: `backend/faren/llm/__init__.py`
- Create: `backend/faren/llm/models.py`
- Create: `backend/faren/llm/guards.py`
- Test: `backend/tests/test_llm_guards.py`

**Interfaces:**
- Consumes: `ModelCorrectableError` from `faren.errors` (C5 — zero dependency on `faren.sources`)
- Produces:
  - `RoleName`, `ResponseFormatMode`, `AttemptStatus` (including `"provider_error"`, `"truncated"`, `"circuit_open"`, `"rate_limited"`, `"server_error"`, `"timeout"`, `"connection_error"`, `"validation_error"`, `"client_error"`, `"ok"`)
  - `ModelTarget`, `CircuitBreakerConfig`, `RouterConfig`, `AttemptRecord` (`budget_key: str`, C5), `RouterResult[T]`
  - `LLMRouterError`, `BudgetExceededError`, `LLMTruncationError`, `LLMValidationError(ModelCorrectableError)`, `LLMChainExhaustedError`
  - `CircuitBreaker` (`is_open`, `record_failure`, `open_immediately`, `record_success`, `remaining_cooldown`)
  - `TokenBudgetTracker` (`used_today(budget_key)`, `reserved_today(budget_key)`, `reserve(budget_key, estimated_tokens, daily_limit) -> str`, `settle(reservation_id, actual_tokens) -> int`)
  - `normalize_finish_reason`, `is_truncated_reason`, `extract_json_payload`, `estimate_messages_tokens`

- [ ] **Step 1: Write failing tests in `backend/tests/test_llm_guards.py`**

Tests covering (including **Review Focus #3**):
- `test_model_target_and_router_config_reject_invalid_bounds` (`timeout_s <= 0`, `max_tokens < 64`, `call_deadline_s <= 0`, extra fields)
- `test_circuit_breaker_trips_at_threshold_opens_immediately_on_permanent_4xx_and_recovers` (uses injectable clock)
- `test_token_budget_reserve_then_settle_blocks_concurrent_overspend` (reserving `600` out of `1000` for `budget_key="source:src_1"` blocks a second concurrent reservation of `500` with `BudgetExceededError`; settling first reservation to `100` frees `500` so second succeeds; settling to `0` on failure releases full reservation; separate `budget_key="radar:rad_1"` is tracked independently)
- `test_truncation_reason_normalizes_openai_and_anthropic` (`"length"`, `"max_tokens"`, `"model_length"` → `True`; `"stop"`, `"end_turn"`, `None` → `False`)
- `test_extract_json_payload_handles_raw_fenced_and_prose_wrapped_and_rejects_garbage`

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_llm_guards.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `models.py` and `guards.py`**

- `ModelTarget`: `ConfigDict(extra="forbid")`, `provider: Literal["openai_compat", "openrouter", "fake"] = "openrouter"`, `api_key: SecretStr`, `extra_body: dict[str, Any] = {}`, `supports_structured_output: bool = True`, `response_format_mode: ResponseFormatMode = "json_object"`, `timeout_s: float = 30.0`, `max_tokens: int = 4096`.
- `RouterConfig`: adds `call_deadline_s: float = Field(default=60.0, gt=0.0)` (`ADR-002` R2).
- `LLMValidationError` subclasses `ModelCorrectableError` (C5).
- `CircuitBreaker.open_immediately(key: str)` opens circuit immediately for `cooldown_seconds` (`ADR-002` R2 permanent 401/402/404).
- `TokenBudgetTracker`: tracks `_used[(budget_key, day)]` + active `_reservations[res_id] = (budget_key, day, estimated)`; `reserve()` checks `used + active_reserved + estimated <= daily_limit`; `settle(res_id, actual_tokens)` removes reservation and adds `max(0, actual_tokens)` to `_used` (idempotent if called twice).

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

### Task 11: `LLMRouter` Engine & Deterministic `FakeLLM` Transport (`ADR-002` R1/R2/R5, C5)

**Files:**
- Create: `backend/faren/llm/router.py`
- Create: `backend/faren/llm/fake.py`
- Test: `backend/tests/test_llm_router.py`

**Interfaces:**
- Consumes: `ModelCorrectableError` from `faren.errors` (zero import from `faren.sources`, C5), `models.py` & `guards.py` from `faren.llm`
- Produces:
  - `RawLLMOutcome(BaseModel)` (`text: str`, `finish_reason: str | None`, `prompt_tokens: int`, `completion_tokens: int`, `total_tokens: int`, `reasoning_tokens: int`, `provider_error: str | None = None`)
  - `TransportError` hierarchy (`TransportRateLimitError`, `TransportStatusError`, `TransportTimeoutError`, `TransportConnectionError`, `TransportProviderError`)
  - `LLMTransport(Protocol)` with `async def invoke(self, target: ModelTarget, messages: list[dict[str, str]], *, max_tokens: int, temperature: float, timeout_s: float, response_format: dict[str, Any] | None) -> RawLLMOutcome`
  - `FakeLLM` implementing `LLMTransport` (scripted queue of outcomes/errors per target name; records every invocation; zero network / zero `openai` SDK import)
  - `LLMRouter` with `async def complete_structured(self, *, role: RoleName, messages: list[dict[str, str]], response_model: type[T], budget_key: str, daily_token_budget: int | None = None, max_tokens: int | None = None, temperature: float = 0.0, validator: Callable[[T], Awaitable[Any]] | None = None, allow_self_correction: bool = True, max_total_attempts: int | None = None, call_deadline_s: float | None = None) -> RouterResult[T]`

- [ ] **Step 1: Write failing tests in `backend/tests/test_llm_router.py`**

Tests covering all `ADR-002` M0 requirements + **Review Focus #2 & #3**:
- `test_429_primary_fails_over_deterministically_to_secondary_without_network`
- `test_provider_error_empty_choices_or_200_error_body_fails_over_and_logs_status` (`ADR-002` R2)
- `test_permanent_401_402_404_opens_circuit_immediately_and_skips_subsequent_call` (`ADR-002` R2)
- `test_call_deadline_exceeded_aborts_chain_and_raises_exhausted` (uses injectable clock advancing past `call_deadline_s` — `ADR-002` R2)
- `test_truncation_never_invokes_validator_and_fails_over` (both `length` and `max_tokens`)
- `test_attempt_cap_enforces_chain_len_times_two_and_accounts_all_tokens`
- `test_fenced_json_fallback_when_supports_structured_output_is_false` (verifies `response_format is None` sent to `FakeLLM` and `used_fenced_fallback is True`)
- `test_async_validator_correctable_error_triggers_self_correction_while_infra_error_propagates` (**Review Focus #2 / R1 / C5**: `PatchSyntaxError` [subclass of `ModelCorrectableError`] feeds back for retry and succeeds; `OSError("docker socket gone")` propagates immediately with `1` LLM call, never retrying!)
- `test_concurrent_calls_respect_reserve_then_settle_daily_budget` (**Review Focus #3 / R5**: two concurrent tasks launched with `asyncio.gather` sharing `budget_key="radar:rad_1"`; second hits `BudgetExceededError` with `0` extra `FakeLLM` invocations; transport failure settles reservation to `0`)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_llm_router.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `router.py` and `fake.py`**

- `LLMRouter` accepts `config: RouterConfig`, `transport: LLMTransport`, optional `budget_tracker`, optional `clock`. Must NOT import `faren.sources` (C5).
- In `complete_structured`:
  - Checks `call_deadline_s` (default `config.call_deadline_s`) before every attempt and clamps `attempt_timeout_s = min(target.timeout_s, remaining_deadline)`.
  - Reserves budget via `budget.reserve(budget_key, ...)` before `transport.invoke(...)` and settles in `try ... finally` to actual `total_tokens` (or `0` on transport exception).
  - Handles `TransportProviderError` (or `outcome.provider_error is not None`) → `status="provider_error"`, records circuit failure, fails over.
  - Handles `TransportStatusError` with `status_code in {401, 402, 404}` → `status="client_error"`, calls `circuit_breaker.open_immediately(target.name)`, fails over.
  - Checks `is_truncated_reason(outcome.finish_reason)` BEFORE JSON extraction/validation → records `status="truncated"`, fails over.
  - Calls `await validator(parsed)` inside `try ... except (ModelCorrectableError, ValidationError)` ONLY; any other exception (such as `OSError`, `RuntimeError`, `asyncio.CancelledError`) propagates immediately without self-correction (`ADR-002` R1, C5).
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

### Task 12: FastAPI App Factory, `127.0.0.1` Entrypoint & Host/Origin/Sec-Fetch Guard

**Files:**
- Create: `backend/faren/api/security.py`
- Create: `backend/faren/api/app.py`
- Create: `backend/faren/__main__.py`
- Test: `backend/tests/test_api_security.py`

**Interfaces:**
- Consumes: `Database`, `resolve_default_db_path` from `faren.storage.db`
- Produces:
  - `DEFAULT_ALLOWED_ORIGIN_PORTS: frozenset[int] = frozenset({8000, 5173})`
  - `LocalhostGuardMiddleware` (ASGI middleware rejecting foreign `Host`, non-allowlisted `Origin` hosts/ports, and `Sec-Fetch-Site: cross-site` with `403`, never emitting `Access-Control-Allow-*` headers)
  - `HealthResponse(BaseModel)` (`status: Literal["ok"]`, `version: str`, `db_journal_mode: str`, `schema_version: str | None`)
  - `create_app(*, db_path: Path | None = None, heartbeat_interval_s: float = 5.0, allowed_origin_ports: frozenset[int] = DEFAULT_ALLOWED_ORIGIN_PORTS) -> FastAPI`
  - `DEFAULT_HOST = "127.0.0.1"`, `DEFAULT_PORT = 8000` in `backend/faren/__main__.py`

- [ ] **Step 1: Write failing tests in `backend/tests/test_api_security.py`**

Tests covering **Review Focus #1** + spec §1.3 / §6 M0:
- `test_health_endpoint_accepts_localhost_and_127_and_reports_wal` (tests `Host: 127.0.0.1:8000`, `Host: localhost:8000`, `Host: [::1]:8000`; verifies `db_journal_mode == "wal"` and `schema_version == "0001_initial.sql"`)
- `test_rejects_foreign_and_spoofed_host_headers` (parameterized over `evil.example`, `localhost.evil.com`, `127.0.0.1.evil.com`, `127.0.0.1:8000@evil.com`, `""` → all return `403`)
- `test_rejects_foreign_spoofed_and_non_allowlisted_port_origin_headers` (parameterized over `http://evil.example`, `https://evil.example`, `http://localhost.evil.com`, `http://127.0.0.1.evil.com`, `http://localhost:3000`, `http://127.0.0.1:9999`, `null`, `file://` → all return `403`, while `http://127.0.0.1:5173`, `http://localhost:5173`, and `http://127.0.0.1:8000` return `200`)
- `test_rejects_cross_site_sec_fetch_site_and_never_emits_cors_headers` (`Sec-Fetch-Site: cross-site` returns `403`, while `same-origin`/`same-site`/`none` return `200`; zero headers starting with `access-control-allow-` on `GET /api/health` and `OPTIONS /api/health`)
- `test_server_entrypoint_defaults_strictly_to_loopback_127_0_0_1` (asserts `DEFAULT_HOST == "127.0.0.1"` and CLI rejects `0.0.0.0`)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_api_security.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `security.py`, `app.py`, and `__main__.py`**

- `LocalhostGuardMiddleware` (pure ASGI middleware so it handles HTTP and SSE streaming cleanly):
  - Parse `Host` via `urllib.parse.urlsplit(f"http://{host}")` rejecting `@` userinfo, path, query, or hostname not in `{"127.0.0.1", "localhost", "::1"}`.
  - If `Origin` header is present: parse via `urllib.parse.urlsplit(origin)` requiring `scheme == "http"`, no userinfo/path/query/fragment, `hostname in {"127.0.0.1", "localhost", "::1"}`, and `port in allowed_origin_ports` (default `{8000, 5173}`).
  - If `Sec-Fetch-Site` header equals `"cross-site"` (case-insensitive): reject with `403`.
  - Do NOT add `CORSMiddleware`. Maintain invariant: `GET` endpoints never mutate state.
- `create_app`: lifespan instantiates `Database(db_path or resolve_default_db_path())`, awaits `db.initialize()`, stores `db` on `app.state`, awaits `db.close()` on shutdown. Mounts `GET /api/health` (read-only).
- `backend/faren/__main__.py`: CLI via `argparse` defaulting `--host` to `127.0.0.1` and `--port` to `8000`, refusing non-loopback binds (`0.0.0.0`) in v1.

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
git commit -m "feat(m0): add FastAPI app, 127.0.0.1 entrypoint, and localhost security guard"
```

---

### Task 13: Async `EventBus` & `GET /api/events` Typed SSE Stream (C7)

**Files:**
- Create: `backend/faren/api/sse.py`
- Modify: `backend/faren/api/app.py`
- Test: `backend/tests/test_api_sse.py`

**Interfaces:**
- Consumes: `SSEEvent`, `HeartbeatPayload`, `make_heartbeat_event` from `faren.api.events_models`
- Produces:
  - `EventBus(max_queue_size: int = 64)` (`subscribe(radar_id: str | None = None) -> AsyncIterator[SSEEvent]`, `publish(event: SSEEvent) -> int`, `subscriber_count: int`)
  - `GET /api/events` endpoint (optional `?radar_id=...`, optional `Last-Event-ID` header accepted with M0 live-only non-replay behavior, `text/event-stream` framing `id: <event_id>\nevent: <type>\ndata: <json>\n\n`; closes slow subscribers on queue overflow so they reconnect and refresh via REST)

- [ ] **Step 1: Write failing tests in `backend/tests/test_api_sse.py`**

Tests covering **Review Focus #4** + spec §3.9 v1.2 (C7):
- `test_sse_endpoint_emits_valid_system_heartbeat_envelopes` (opens streaming request to `/api/events` with `heartbeat_interval_s=0.05`, reads 2 SSE frames, parses `data:` JSON into `SSEEvent.model_validate_json`, asserts `v == 1`, sortable ULID `event_id` ascending, `type == "system.heartbeat"`, `HeartbeatPayload.model_validate(evt.payload).seq` increments `1, 2`)
- `test_sse_endpoint_filters_by_radar_id_and_accepts_last_event_id_live_only` (publishes events for `rad_1` and `rad_2` + passes `Last-Event-ID: 01J...`; client subscribed to `?radar_id=rad_1` receives `rad_1` + heartbeats only and does NOT receive pre-connect historical events)
- `test_sse_disconnect_cleans_up_subscriber_with_zero_leak` (closes streaming client, asserts `app.state.event_bus.subscriber_count == 0`)
- `test_event_bus_closes_slow_subscriber_on_overflow_without_dropping_for_healthy_subscriber` (C7: slow subscriber with `max_queue_size=2` receives 3rd published event → slow subscriber stream terminates cleanly and is removed from `EventBus`, while a concurrent healthy subscriber receives all 3 events intact!)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest backend/tests/test_api_sse.py -v`
Expected: FAIL (`404` or `ModuleNotFoundError`).

- [ ] **Step 3: Implement `backend/faren/api/sse.py` and mount in `app.py`**

- `EventBus`: maintains active subscribers as bounded `asyncio.Queue[SSEEvent | None](maxsize=max_queue_size)` entries paired with an overflow flag. When `queue.put_nowait(event)` raises `asyncio.QueueFull`, **do NOT drop oldest events** — instead mark the subscriber closed/overflowed, remove it from active subscribers, and wake it (drain + `put_nowait(None)` sentinel) so its `subscribe()` async iterator exits cleanly and the HTTP SSE response closes (prompting the client to reconnect and refresh state via REST per spec §3.9 / C7). Always remove subscriber in `finally:`.
- `GET /api/events`: streams `StreamingResponse(..., media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})`. Uses `asyncio.wait_for` with `heartbeat_interval_s` to emit `make_heartbeat_event(seq)` whenever idle, and exits cleanly on sentinel or `await request.is_disconnected()`.
- Override `app.openapi` in `create_app()` to register `SSEEvent` and `HeartbeatPayload` schemas in `components.schemas` so both live `/openapi.json` and Task 14's `export_openapi.py` produce identical schemas!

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

- `export_openapi.py`: builds `create_app(db_path=None)` (no DB file created during schema export!), retrieves `app.openapi()` (which already includes `SSEEvent` and `HeartbeatPayload` registered in `create_app()` in Task 13), and writes sorted UTF-8 JSON with trailing newline to `output_path` (default `frontend/openapi.json`).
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
- `App.tsx` fetches `GET /api/health` on mount **and whenever the SSE stream transitions back to `"connected"` after a disconnect (C7 REST state refresh invariant)**, opens `createSSEConnection("/api/events", ...)`, displays:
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

1. **Spec coverage (`docs/spec/architecture.md` v1.2 §6 M0):**
   - `uv`, `ruff`, `mypy --strict`, `pytest --strict-markers` + zero-skip conftest gate (C8) → Task 1
   - GitHub Actions CI (early, zero `continue-on-error`) → Task 2 (+ Task 14 drift gate)
   - Single-writer async SQLite WAL `Database` + cwd-independent default path + minimal `0001_initial.sql` (C6) → Task 3
   - All 12 core contracts (`RecordSchema`, `Record`, `Expectations`, `FetchPlan` with typed `PaginationRule` [C4], `SnapshotBundle`, `SourceSpec`, `ChangeEvent`, `HealthMetrics` with `probation` [C2], `RunResult`, `SSEEvent` with sortable ULID [C7], `SandboxRunner`+`SandboxRunResult` aligned with `ADR-001 §7` [C3] + isolated `faren/testing/local_runner.py`, `LLMRouter`+`FakeLLM` decoupled via `ModelCorrectableError` & `budget_key` [C5]) + atomic `SourceSpecPatch` → Tasks 4–11 (`ToolRegistry` & `Skill` excluded)
   - FastAPI + `127.0.0.1` + Host/Origin (port allowlist `{8000, 5173}`)/`Sec-Fetch-Site` guard + CORS disabled → Task 12
   - `/api/events` SSE with `system.heartbeat`, `v: 1`, ULID `event_id`, `Last-Event-ID` live-only, slow-consumer stream close (C7), disconnect cleanup → Task 13
   - OpenAPI→TS codegen with CI drift check → Task 14
   - Neutral React shell with `tokens.css` + Vitest TDD SSE client + REST refresh on reconnect → Task 15
2. **ADR-002 R1–R6 & Fable C1–C8 coverage:** C1 case-preserving NFC+trim key normalization (Task 4); C2 `HealthState` includes `probation` (Task 7); C3 `SandboxRunResult` matches `ADR-001 §7` (Task 9); C4 typed `PaginationRule` (Task 5); C5 `ModelCorrectableError` + `budget_key` (Tasks 1, 6, 10, 11); C6 minimal `0001_initial.sql` + single-writer async `Database` (Task 3); C7 slow-consumer close + sortable ULID (Tasks 8, 13, 15); C8 enforced zero-skip pytest hook + `--strict-markers` (Task 1).
3. **Type consistency:** `record_key: list[str]` in `SourceSpec` matches `validate_record_batch(..., record_key: list[str])` and `build_canonical_record_key`; `SSEEvent` generated in Task 14 matches `sseClient.ts` import in Task 15; `PatchError(ModelCorrectableError)` from Task 6 matches `LLMRouter`'s `(ModelCorrectableError, ValidationError)` catch in Task 11 without importing `faren.sources`.
4. **Review Focus coverage:** All 5 failure modes explicitly pinned to Tasks 4, 10, 11, 12, and 13.
5. **Proportion:** 15 focused tasks (within Opus's 12–20 target), concise signatures and assertions without code transcripts.
