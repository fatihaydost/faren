# M2c Explorer Agent, Independent Canary, Replay Graduation & Approval UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enable users to submit any static HTTP URL for autonomous exploration via a bounded host-side Explorer Agent (`LLMRouter` + `DockerSandboxRunner`), review and approve candidate `SourceSpec` previews with Schema Lock, verify extraction over two distinct record sets via an independent attribute-preserving DOM Canary (`Doğrulama 0/2 -> 1/2 -> 2/2`), and graduate sources to deterministic `$0.00` `scripted` mode proven with `ForbiddenLLM`.

**Architecture:** Extend SQLite with `0004_graduation_explorer.sql` (crash-safe 12-step rebuilds for `sources` and `runs` under `PRAGMA foreign_keys=OFF` toggled outside the transaction with unconditional `finally: rollback()` + PRAGMA read-back assertions, plus `explore_sessions` and `probation_verifications`). Add a modular `backend/faren/agent/` package (`dom_inspector.py`, `expectations.py`, `memorization.py`, `models.py`, `explorer.py`, `canary.py`, `service.py`) wired to `LLMRouter` (with keyword-only `exclude_target_names`), `DispatchingSandboxRunner`, and `SourceRunOrchestrator`, exposing localhost-guarded REST + SSE endpoints, regenerating `frontend/openapi.json` / `frontend/src/api/generated.ts`, and adding Set A dual-theme Turkish Explore / Approval / Verification views atop the M1b React shell.

**Tech Stack:** Python 3.12+, `uv`, FastAPI, Pydantic v2, SQLite WAL, `beautifulsoup4` + `lxml`, `DockerSandboxRunner`, `LLMRouter` (`openai>=3,<4`), React 19 + TypeScript + Vite 8 + Vitest 5, OpenAPI TypeScript codegen (`npm run codegen`).

**Spec:** `docs/spec/architecture.md` (Approved v1.5), `docs/design/M2c-explorer-approval.md` (`C1–C11` & `D1–D6` applied), `docs/design/M1-live-table.md`, `STATUS.md`.

---

## Global Constraints

- **Safe SQLite 12-step table rebuild (`C1`, `R1`, `n1`):** When a migration header contains `-- faren:foreign_keys_off`, `db.py` MUST: (1) commit any active transaction, for on-disk DBs write a consistent WAL-safe pre-migration backup (`faren.db.pre-0004.bak`) using `sqlite3.Connection.backup()` (NEVER plain file copy, which can miss uncommitted `-wal` frames), set `conn.autocommit = True`, execute `PRAGMA foreign_keys=OFF;`, read back `PRAGMA foreign_keys` and assert `== 0` before running SQL (fail-closed); (2) switch `conn.autocommit = False`, execute script + insert `schema_migrations`, run `PRAGMA foreign_key_check` and assert empty, then `conn.commit()`; (3) in `finally`, **unconditionally call `conn.rollback()` first** (safe no-op if already committed; prevents `autocommit=True` from committing half-migrated state on `BaseException`), then `conn.autocommit = True`, execute `PRAGMA foreign_keys=ON;`, restore `conn.autocommit = False`, and read back `PRAGMA foreign_keys == 1`. Migration SQL itself MUST contain zero `BEGIN`, `COMMIT`, or `PRAGMA foreign_keys` statements. Backfill `seed_url` must fail closed if `json_extract` returns `NULL`.
- **Explorer hard session caps (`C6`, `R3`):** Max `8` turns, `120,000` total tokens (summing `prompt_tokens + completion_tokens + reasoning_tokens` across BOTH successful `result.attempts` and failed exception `.attempts`, falling back to `estimated_prompt_tokens` for `attempts`-less router errors like `LLMBudgetPersistenceError`/`LLMValidatorTimeoutError`), `180.0s` wall-clock deadline (every router call passes `call_deadline_s = min(remaining_s, target_timeout_s)` and sandbox dry-run clamps `timeout_s` to remaining deadline). `propose_spec` sandbox dry-run, memorization gate, and Schema Lock check are **turn results** (NOT router `validator`, so router self-correction only handles JSON/envelope parsing and cannot bypass the 8-turn cap). Hitting any cap aborts (`state="failed"`) with zero partial `SourceSpec` persisted.
- **Closed Explorer action union (`A4`, `R3`):** Strictly `inspect`, `propose_spec`, `finish`, `give_up` — ZERO `fetch` action. `FetchPlan` pinned to single-page `static_http` on `[seed_url]` (`max_pages=1`, `pagination=None`, `actions=[]`, `secret_header_refs={}`). User inputs `goal` & `feedback_note` capped at `500` chars, single-line sanitized, placed outside untrusted-data blocks.
- **Snapshot hygiene, primary subtree selection & untrusted-data framing (`C6`, `C10`):** Strip `<script>`, `<style>`, `<svg>`, `<noscript>`, HTML comments; select primary content subtree (`<main>` / `[role="main"]` → else container with most repeating sibling elements → else `<body>`); preserve semantic attributes (`href`, `data-*`, `datetime`, `id`, `class`, `title`, `aria-label`, `role`); cap initial cleaned DOM at `12,000` chars; cap `inspect` selector at `256` chars and output at `4,000` chars with bounded parse timeout; wrap ALL untrusted snapshot slices AND dry-run sample records / extractor `log()` output (`C6`, M2b `m8`) in explicit delimiters with delimiter escaping and `sanitize_agent_feedback`.
- **No host `exec()` (`ADR-002` R6):** Host production code under `backend/faren/` (excluding `faren/testing/` and `faren/sandbox/image/`) contains zero `exec(`, `eval(`, `compile(`, or `importlib` calls and never imports `faren.sandbox.image`.
- **AST literal-memorization gate (`C10`, `n5`, `n6`):** Fold string concatenations (`"Gra" + "duate"`), f-string constant segments, and `bytes` constants; check **substring containment** of normalized `>= 8`-char non-trivial extracted values inside ANY folded AST literal; when `>= 5` distinct non-trivial values exist, reject if memorized ratio `> 0.20`; when `< 5` distinct non-trivial values exist, **reject iff `>= 2` values are memorized** (allowing 1/3 accidental overlap, rejecting 2/3).
- **Independent Canary (`C4`, `C7`, `R4`):** Isolated fresh context (zero Explorer code/conversation/output) receiving the **same cleaned primary subtree** as Explorer; `K = 5`; `LLMRouter.complete_structured` adds keyword-only `exclude_target_names: frozenset[str] = frozenset()` so Canary retries and distinct-model selection use explicit target exclusion; raw grounding checks DOM text + resolved/raw `href`s + semantic attributes BEFORE type coercion; `< 3` grounded records when extractor produced `>= 3` → `inconclusive` with `1` retry on next target via `exclude_target_names`; matching denominator = **`len(grounded_canary)`** (`>= 0.6` key overlap + tolerant tracked-field match, or non-key tracked-field fingerprint fallback for synthetic keys); on first `failed`, if a distinct second target exists on `canary` chain perform 1 confirmation attempt (disagreement → `inconclusive`); infra errors (`BudgetExceededError`, `LLMChainExhaustedError`, unconfigured LLM, timeout) → `inconclusive` (apply diff normally, never demote); confirmed `failed` → **do NOT apply run diff**, emit `0` non-quarantined `ChangeEvent`s, close run as `quarantined` (`canary_mismatch: ...`), revert source to `exploring` while keeping `schema_locked=1`, `active_spec_version`, and existing `records` intact.
- **Distinct-record-set Probation & Verification-Only Replay (`C2`, `C3`, `C5`, `R5`):** Fingerprints scoped to **`(source_id, spec_version, record_set_fingerprint)`**. Unchanged record set invokes **`0` LLM calls**. Passing `2/2` promotes to `scripted` (`$0.00`, `ForbiddenLLM` verified). `POST /api/sources/{id}/replay` is **verification-only** (`ReplayVerificationResponse`): allowed ONLY when `graduation_state == "probation"` (`409` otherwise), requires `bundle_id` owned by `source_id` (`404` otherwise), and NEVER mutates `records`, `change_events`, `baseline_established`, `health_state`, or `last_run_at`. While `graduation_state == "exploring"`, BOTH `/run` and `/replay` return `409 Conflict` (`SourceNotReadyError`).
- **Concurrency & Snapshot Pinning (`C9`, §3.2):** At most **1** globally running explore session across all sources (`409` on second); explore and run share orchestrator's per-source lock; shutdown cancels active explore task and marks session `failed`; pin snapshots (`pinned=1`) referenced by explore approval or probation verification; `DELETE /api/sources/{id}` (unapproved `active_spec_version is None` only) removes snapshot files on disk too.
- **Carryovers (`STATUS.md`, `C11`, `D1–D6`):** M2b `m1` (real `LLMRouter` lifespan wiring, non-`None` `global_daily_token_budget`, shared clock, `install_log_redaction`, `transport.aclose()`, graceful no-key start), M2b `m8` (sanitized bounded untrusted feedback), `m3` (`sandbox_image_pin_source` in `/api/health`), `m4`/`W-c`/`W-d` (CLI `InstanceLockError`, separate run-dir lock, unit tests), `m7` (parent dir `fsync`), `n1–n2` (cassette check), M1b `m2` (`latest_run_summary` where `created_at == sources.last_run_at AND quarantined == 0`), `m3` (`FieldDef.label` `<= 40` single-line, excluded from Schema Lock equality), `m8`/`W3` (`ORDER BY status ASC, record_key ASC` + cursor v2), `m11` (`sweep_stale_running` aligns `sources.last_run_at`), `m12` (`sandbox_unavailable` enum alignment).
- **Frontend & Security Guardrails (`D1–D5`):** Turkish UI terms (`Doğrulama k/2`, `şema kilidi`, `Sayfa inceleniyor`, `Bağımsız doğrulama`); `Otomatik ($0)` shown ONLY when `scripted` AND `extractor_kind === "code"`; no replay UI button; `Host` + `Origin` + `Content-Type: application/json` write guard on ALL mutating routes; zero OpenAPI/TS drift (`npm run codegen`); Set A dual-theme (`prefers-color-scheme`, no manual toggle); zero hardcoded colors/fonts/inline `style=`/external URLs; `#E0304E` never normal text; `>= 44px` tap targets; `0` overflow at `360px`; **`0 skipped`** everywhere + CI `l3-docker` green.

---

## Review Focus

1. **Crash-safe `foreign_keys_off` migration runner (`C1`):** `conn.autocommit = True` inside `finally` commits pending transactions on `BaseException` unless `conn.rollback()` runs unconditionally first, and `PRAGMA foreign_keys=OFF` is silently ignored inside a transaction unless read back as `0`. Pinned by `test_migration_0004_preserves_all_child_rows_on_populated_db`, `test_migration_foreign_keys_off_rolls_back_on_fk_violation`, and `test_migration_foreign_keys_off_rolls_back_on_base_exception` in **Task 1a**.
2. **Untrusted-page delimiter breakout & prompt injection (`C6`, `C10`):** Malicious webpage HTML containing `<<<END_UNTRUSTED_SNAPSHOT_DATA>>>` or prompt instructions in DOM text/extractor logs must be escaped and wrapped inside untrusted delimiters, never leaking secrets or escaping the 8-turn/120k/180s caps. Pinned by `test_dom_inspector_selects_primary_subtree_and_escapes_delimiters` in **Task 2** and `test_explorer_sanitizes_and_frames_dryrun_feedback_and_caps_budget` in **Task 3**.
3. **Canary grounding, single inconclusive retry & denominator math (`C7`):** Formatted numbers and relative `href`s must ground cleanly; `< 3` grounded triggers at most 1 retry via `exclude_target_names`; overlap denominator is `len(grounded_canary)` (not extractor count); first `failed` gets a confirmation retry on a distinct second target when available. Pinned by `test_canary_grounding_retry_denominator_and_confirmation` in **Task 4**.
4. **Spec-version-scoped probation, zero-LLM unchanged runs, verification-only replay & Canary failure diff quarantine (`C2`, `C3`, `C4`, `C5`):** Unchanged record set under HTML/untracked-field churn uses `0` LLM (`ForbiddenLLM` safe); v1 fingerprints never satisfy v2; replay never mutates `records`/`change_events`/`last_run_at`; Canary `failed` does NOT apply diff and preserves Schema Lock & existing records; `/run` and `/replay` return `409` whenever `graduation_state == "exploring"`. Pinned in **Task 5**.
5. **Single-concurrency explore guard, sync vs async error split & crash/shutdown cleanup (`C9`, `D3`):** Second concurrent explore returns `409`; invalid URL/literal-IP SSRF/unconfigured LLM fail synchronously at form submit (`4xx`/`503`) while DNS/fetch/budget caps transition session to `failed`; shutdown marks cancelled sessions `failed` and startup sweeps stale `running` sessions. Pinned in **Task 6** & **Task 7**.

---

## File Structure

### Backend (New)
- `backend/faren/storage/migrations/0004_graduation_explorer.sql` — 12-step rebuilds of `sources` & `runs` + `explore_sessions` & `probation_verifications` + indexes.
- `backend/faren/agent/__init__.py` — Public agent exports.
- `backend/faren/agent/models.py` — Explorer closed action union, session/trace/canary/approval Pydantic models.
- `backend/faren/agent/dom_inspector.py` — Primary-subtree HTML cleaner (preserving semantic attrs), untrusted delimiter escaper, bounded `inspect` tool.
- `backend/faren/agent/expectations.py` — Host clamping for `Expectations` & single-page `static_http` `FetchPlan`.
- `backend/faren/agent/memorization.py` — Folded-AST substring literal-memorization gate (`>= 8` chars, `> 20%` or `>= 2` when `< 5` values).
- `backend/faren/agent/explorer.py` — Bounded 8-turn / 120k-token / 180s Explorer Agent loop with same-turn sandbox dry-run as turn result.
- `backend/faren/agent/canary.py` — Independent attribute-preserving DOM Canary verifier, raw grounding, 1-retry inconclusive, confirmation retry, tolerant comparator (`denom = len(grounded_canary)`) & `diff_table`.
- `backend/faren/agent/service.py` — Crash-safe `ExploreService` (global 1-active-explore guard, shared source lock, approve/reject/re-explore/delete transactions, snapshot pinning & disk cleanup, shutdown/startup sweep).
- `backend/faren/sources/probation.py` — Canonical tracked-field record-set fingerprinting & spec-version-scoped probation evaluation.
- `backend/faren/api/explore_router.py` — Localhost-guarded M2c REST routes.
- `docs/evals/M2-live.md` — L5-lite live OpenRouter `:free` graduation demo report (Task 11).

### Backend (Modified)
- `backend/faren/storage/db.py` — Crash-safe `-- faren:foreign_keys_off` runner (`C1`) + optional pre-0004 `.bak` copy.
- `backend/faren/radar/models.py` — Add `"sandbox_unavailable"` to `RunStatus`.
- `backend/faren/records/models.py` — Add optional presentational `FieldDef.label` (`<= 40` single-line chars, excluded from Schema Lock equality).
- `backend/faren/storage/repositories.py` — Updated `SourceRow`/`RunRowStatus`, active-first `ORDER BY status ASC, record_key ASC` + cursor v2, `m11` `sweep_stale_running`, `C1`-aligned `latest_run_summary`, snapshot pinning helpers, `ExploreSessionRepository`, `ProbationVerificationRepository`.
- `backend/faren/llm/router.py` — Add keyword-only `exclude_target_names: frozenset[str] = frozenset()` on `complete_structured` (`C7`).
- `backend/faren/events.py` — Add `explore.updated` & `graduation.changed` discriminated `SSEEvent` variants.
- `backend/faren/sources/orchestrator.py` — Dedicated `RunStatus="sandbox_unavailable"`, `C4` Canary ordering & failure quarantine, `C5` `exploring` guard, `C2` verification-only `replay_source`, `ForbiddenLLM` `$0` guarantee on `scripted`.
- `backend/faren/api/dto.py`, `sources_router.py`, `app.py`, `__main__.py` — M2c DTOs (including `extractor_kind`, `ReplayVerificationResponse`, `sandbox_image_pin_source`, `llm_configured`), real `LLMRouter` lifespan wiring (`m1`), CLI `InstanceLockError` formatting (`m4`), separate run-dir lock.
- `backend/faren/sandbox/image_builder.py` (`m7` parent dir `fsync`), `backend/faren/llm/cassette.py` (`n1–n2`), `backend/faren/testing/fixture_app.py` (`v1b` mode).

### Frontend (New & Modified)
- `frontend/openapi.json` & `frontend/src/api/generated.ts` — Regenerated via `uv run python -m faren.api.export_openapi frontend/openapi.json` + `cd frontend && npm run codegen`.
- `frontend/src/api/sourcesClient.ts`, `sseClient.ts`, `lib/recordView.ts`, `hooks/useSourceMonitor.ts` — M2c client/SSE/state (`D5`: no replay UI action; `m12` `sandbox_unavailable`; `m3` `FieldDef.label`; `m2` server `latest_run_summary`; cursor v2 `400` fallback reset).
- `frontend/src/components/ExploreCreatePanel.tsx` (new), `ExploreWorkspace.tsx` (new), `ExploreWorkspace.test.tsx` (new), `Icons.tsx`, `AppShell.tsx`, `SourceHeader.tsx`, `StateBanner.tsx`, `RecordsToolbar.tsx`, `App.tsx`, `styles/app.css`, `App.test.tsx`.

---

### Task 1a: Crash-Safe `foreign_keys_off` Migration Runner & `0004_graduation_explorer.sql` (`C1`, `C8`)

**Files:**
- Modify: `backend/faren/storage/db.py:84-160`
- Create: `backend/faren/storage/migrations/0004_graduation_explorer.sql`
- Test: `backend/tests/test_migration_0004.py` (new)

**Interfaces:**
- Consumes: `open_connection`, `run_migrations`, `0001_initial.sql`, `0002_core_tables.sql`, `0003_llm_budget.sql`.
- Produces:
  - `_apply_single_migration` supporting `-- faren:foreign_keys_off` with exact `C1` sequence (WAL-safe `sqlite3.Connection.backup()` `.pre-0004.bak` snapshot for on-disk DBs per `n1`, read-back `PRAGMA foreign_keys == 0`, `PRAGMA foreign_key_check == []`, `finally: conn.rollback()` before restoring `PRAGMA foreign_keys=ON` + read-back `== 1`).
  - `0004_graduation_explorer.sql` containing ZERO `BEGIN`/`COMMIT`/`PRAGMA foreign_keys`:
    - Rebuilds `sources` adding `seed_url TEXT NOT NULL` (backfilled via `json_extract(spec_json, '$.fetch_plan.seed_urls[0]')`, failing closed via `NOT NULL` if absent), nullable `active_spec_version`, `schema_locked INTEGER NOT NULL DEFAULT 0` (backfilled `1` for existing sources), `probation_verified_runs INTEGER NOT NULL DEFAULT 0`, `probation_required_runs INTEGER NOT NULL DEFAULT 2`.
    - Rebuilds `runs` widening `status` `CHECK` to include `'sandbox_unavailable'`.
    - Recreates `idx_runs_source_started`.
    - Creates `explore_sessions` (`state IN ('running','awaiting_approval','approved','rejected','failed')`, `confirm_schema_reset INTEGER NOT NULL DEFAULT 0`) and `probation_verifications` (`outcome IN ('verified','unchanged_skipped','inconclusive','failed')`, indexed on `(source_id, spec_version, record_set_fingerprint)` + `(source_id, created_at DESC)`).

- [ ] **Step 1: Write failing tests** in `backend/tests/test_migration_0004.py`:
  - `test_migration_0004_sql_contains_no_tx_or_pragma_statements`: scans `0004_graduation_explorer.sql` ensuring no `BEGIN`, `COMMIT`, or `PRAGMA foreign_keys`.
  - `test_migration_0004_preserves_all_child_rows_on_populated_db`: builds real DB from `0001..0003` with `PRAGMA foreign_keys=ON` and WAL mode, populates ALL 5 child tables (`source_specs`, `snapshots`, `records`, `runs`, `change_events` linked to `runs`), runs `0004`, verifies `PRAGMA foreign_keys == 1`, `PRAGMA foreign_key_check == []`, exact row counts preserved across all 6 tables, `seed_url` backfilled, `schema_locked == 1`, nullable `active_spec_version` works for a new `exploring` source, `runs.status = 'sandbox_unavailable'` inserts cleanly, and opens `.pre-0004.bak` directly in SQLite verifying its pre-migration table row counts match (`n1`).
  - `test_migration_0004_fails_closed_when_seed_url_backfill_is_null`: source with missing/malformed `source_specs` fails migration atomically leaving DB at `0003`.
  - `test_migration_foreign_keys_off_rolls_back_on_fk_violation`: synthetic `foreign_keys_off` migration leaving an orphaned FK fails `PRAGMA foreign_key_check`, rolls back completely to `0003`, preserves all rows, and restores `PRAGMA foreign_keys == 1`.
  - `test_migration_foreign_keys_off_rolls_back_on_base_exception`: injects `KeyboardInterrupt` mid-migration (after dropping/renaming a table), asserts full rollback to `0003`, zero lost child rows, and `PRAGMA foreign_keys == 1`.
- [ ] **Step 2: Run tests to verify RED** (`uv run pytest backend/tests/test_migration_0004.py -v`).
- [ ] **Step 3: Implement `db.py` `C1` runner and `0004_graduation_explorer.sql`**.
- [ ] **Step 4: Run tests, ruff, mypy** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest backend/tests/test_migration_0004.py backend/tests/test_storage_db.py -v`).
- [ ] **Step 5: Commit** (`feat(storage): add crash-safe foreign_keys_off migration runner and 0004 schema`).

---

### Task 1b: Core Model Updates, M2c Repositories, Active-First Pagination & `m2`/`m3`/`m11` (`C3`, `C8`, `C11`)

**Files:**
- Modify: `backend/faren/radar/models.py` (`RunStatus` adds `"sandbox_unavailable"`)
- Modify: `backend/faren/records/models.py` (`FieldDef.label: str | None = None`, `<= 40` single-line chars, helper `schemas_match_for_lock(a, b, key_a, key_b) -> bool` excluding `label`)
- Modify: `backend/faren/storage/repositories.py`
- Modify: `backend/faren/demo.py` (populate `seed_url` & `schema_locked=True` on `SourceRow`)
- Test: `backend/tests/test_m2c_repositories.py` (new), update `backend/tests/test_storage_repositories.py` & `backend/tests/test_records_models.py`

**Interfaces:**
- Consumes: `0004_graduation_explorer.sql`, `SourceSpec`, `RecordSchema`, `Record`, `ChangeEvent`.
- Produces:
  - `SourceRow` with `seed_url: str`, `active_spec_version: int | None`, `schema_locked: bool`, `probation_verified_runs: int`, `probation_required_runs: int`.
  - `RunRowStatus` including `"sandbox_unavailable"`.
  - `ExploreSessionState = Literal["running", "awaiting_approval", "approved", "rejected", "failed"]`, `ExploreSessionRow`, `ExploreSessionRepository` (`insert`, `get`, `latest_for_source`, `has_any_running`, `update`, `sweep_stale_running`).
  - `ProbationOutcome = Literal["verified", "unchanged_skipped", "inconclusive", "failed"]`, `ProbationVerificationRow`, `ProbationVerificationRepository` (`insert`, `list_for_source`, `latest_failure_for_source`, `has_verified_fingerprint(conn, source_id, spec_version, fingerprint)`, `count_distinct_verified(conn, source_id, spec_version)` — strictly `spec_version`-scoped per `C3`!).
  - `RecordRepository.list_paginated` using `ORDER BY status ASC, record_key ASC` (reuses `idx_records_source_status`, `'active' < 'gone'`) + cursor v2 `{"v": 2, "t": "records", "s": status, "k": record_key}` (v1 cursor raises `InvalidCursorError` → API `400`).
  - `RecordRepository.delete_all_for_source(conn, source_id)` (for explicit `confirm_schema_reset` approval).
  - `SnapshotRepository.pin(conn, bundle_id)` (protects explore-approval & probation-verified snapshots against pruning).
  - `ChangeEventRepository.latest_run_summary(conn, source_id, *, last_run_at: datetime | None) -> LatestRunEventSummary | None` (counts `new`/`changed`/`gone` strictly where `created_at == last_run_at AND quarantined = 0`; returns `None` when none match, preserving `C1`!).
  - `RunRepository.sweep_stale_running` aligning `sources.last_run_at = finished_at` on affected sources (`m11`).

- [ ] **Step 1: Write failing tests** in `backend/tests/test_m2c_repositories.py`:
  - `test_field_def_label_validation_and_schema_lock_ignores_label`: `label` rejects `> 40` chars or newlines; `schemas_match_for_lock` treats two schemas differing only in `label` as equal, while rejecting type/required/track_changes/record_key changes.
  - `test_records_pagination_active_before_gone_and_v2_cursor`: verifies `active` precedes `gone` across cursor pages without duplicates/skips and legacy v1 cursor raises `InvalidCursorError`.
  - `test_probation_fingerprints_are_scoped_by_spec_version`: verifies `C3` — fingerprint verified under `spec_version=1` returns `False` for `has_verified_fingerprint(..., spec_version=2)` and `count_distinct_verified(..., spec_version=2) == 0`.
  - `test_latest_run_summary_honors_c1_and_counts_beyond_50_events`: inserts 60 non-quarantined events matching `last_run_at` → exact counts; when `last_run_at` advances past last event → returns `None`.
  - `test_sweep_stale_running_aligns_source_last_run_at` (`m11`) and `test_explore_session_repository_crud_running_check_and_sweep`.
- [ ] **Step 2: Run tests to verify RED** (`uv run pytest backend/tests/test_m2c_repositories.py -v`).
- [ ] **Step 3: Implement model & repository updates (updating any existing unit tests that construct `SourceRow` without `seed_url`)**.
- [ ] **Step 4: Run full non-Docker pytest, ruff, mypy** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`).
- [ ] **Step 5: Commit** (`feat(storage): add M2c explore/probation repos, active-first cursor v2, and C1 summary`).

---

### Task 1c: `v1b` Fixture Mode & Deferred Hardening Carryovers (`C8`, `m7`, `n1–n2`, `W-d`)

**Files:**
- Modify: `backend/faren/testing/fixture_app.py` (add `"v1b"` mode: identical HTML DOM, 6 distinct items `SCH-2026-11..16`, zero key/title overlap vs `v1`)
- Modify: `backend/faren/sandbox/image_builder.py` (`fsync` parent dir after `os.replace` on Image ID pin write, `m7`)
- Modify: `backend/faren/llm/cassette.py` (catch quoted/unquoted `api-key` and backslash-escaped secret values in `assert_cassette_json_safe`, `n1–n2`)
- Test: `backend/tests/test_fixture_app.py`, `backend/tests/test_m2ab_hardening.py` (add `m7`, `n1–n2`, `demo.py` pre-seed lock, and `prepare_run_dir` cancel cleanup unit tests `W-d`)

**Interfaces:**
- Produces: `FixtureMode` including `"v1b"` (`render_fixture_html("v1b")`), hardened `write_persisted_sandbox_image_id`, hardened `assert_cassette_json_safe`.

- [ ] **Step 1: Write failing tests** for `v1b` fixture distinctness & builtin extraction, `m7` parent-dir `fsync`, `n1–n2` cassette guard (`{"x-api-key": "raw"}` and `{"authorization": "Bearer abc\"def"}`), `demo.py` pre-seed lock refusal, and `prepare_run_dir` cancellation cleanup.
- [ ] **Step 2: Run targeted tests to verify RED**.
- [ ] **Step 3: Implement `v1b` fixture mode and `m7`/`n1–n2` edits**.
- [ ] **Step 4: Run full non-Docker pytest, ruff, mypy** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`).
- [ ] **Step 5: Commit** (`feat(testing,hardening): add v1b fixture mode and close m7/n1-n2/W-d carryovers`).

---

### Task 2: Primary-Subtree DOM Cleaner, Bounded `inspect` Tool & Host-Clamped Expectations (`C10`)

**Files:**
- Create: `backend/faren/agent/__init__.py`
- Create: `backend/faren/agent/dom_inspector.py`
- Create: `backend/faren/agent/expectations.py`
- Test: `backend/tests/test_agent_dom_and_expectations.py` (new)

**Interfaces:**
- Consumes: `SnapshotReader`, `Expectations`, `FetchPlan`.
- Produces:
  - Constants: `MAX_INITIAL_DOM_CHARS = 12_000`, `MAX_INSPECT_SELECTOR_CHARS = 256`, `MAX_INSPECT_OUTPUT_CHARS = 4_000`, `INSPECT_TIMEOUT_S = 2.0`, `UNTRUSTED_START = "<<<UNTRUSTED_SNAPSHOT_DATA>>>"`, `UNTRUSTED_END = "<<<END_UNTRUSTED_SNAPSHOT_DATA>>>"`.
  - `escape_untrusted_delimiters(text: str) -> str` and `wrap_untrusted_snapshot(text: str) -> str`.
  - `select_primary_content_subtree(soup: BeautifulSoup) -> Tag` (`<main>` / `[role="main"]` → else deepest container with highest count of same-tag repeating direct children `>= 3` → else `<body>` → else `soup`, per `C10`).
  - `clean_html_for_agent(html_text: str, *, base_url: str, max_chars: int = MAX_INITIAL_DOM_CHARS) -> CleanedDomResult` (strips `<script>/<style>/<svg>/<noscript>`/comments, runs `select_primary_content_subtree`, preserves `href`/`data-*`/`datetime`/`id`/`class`/`title`/`aria-label`/`role`, strips inline `style`/`on*`, collects `plain_text`, `resolved_hrefs`, `attribute_values`, caps `cleaned_html` to `max_chars`).
  - `async def inspect_snapshot(reader: SnapshotReader, *, selector: str | None = None, text_range: tuple[int, int] | None = None, timeout_s: float = INSPECT_TIMEOUT_S) -> InspectResult` (enforces `<= 256`-char selector, runs in `asyncio.to_thread` with `asyncio.wait_for`, caps output `<= 4,000` chars, wraps in `wrap_untrusted_snapshot`).
  - `build_clamped_fetch_plan(seed_url: str) -> FetchPlan` (`tier="static_http"`, `max_pages=1`, `seed_urls=[seed_url]`).
  - `clamp_explorer_expectations(proposed: Expectations, *, sample_records: Sequence[dict[str, Any]], allow_empty_confirmed: bool = False) -> Expectations`.

- [ ] **Step 1: Write failing tests** in `backend/tests/test_agent_dom_and_expectations.py`:
  - `test_dom_inspector_selects_primary_subtree_and_escapes_delimiters`: large `<nav>` + `<main>` (and fallback repeating-cards `<div>` without `<main>`) selects the list subtree rather than navbar; strips `<script>`/`<style>`/`<svg>`; preserves `href`/`data-id`/`datetime`; escapes embedded `<<<END_UNTRUSTED_SNAPSHOT_DATA>>>`; caps at `12,000` chars.
  - `test_inspect_snapshot_enforces_selector_cap_output_cap_and_range`: rejects `> 256`-char selector, caps output `<= 4,000` chars, supports CSS selector & `text_range`, wraps invalid CSS syntax cleanly in `ModelCorrectableError`.
  - `test_clamp_explorer_expectations_and_static_fetch_plan`: enforces `can_be_empty=False`, `max_churn_ratio <= 0.7`, `max_drop_ratio <= 0.7`, `min_key_overlap >= 0.6`, `min_fill_rate >= 0.8`, `min_records` clamped against dry-run sample, and single-page `static_http` `FetchPlan`.
- [ ] **Step 2: Run tests to verify RED** (`uv run pytest backend/tests/test_agent_dom_and_expectations.py -v`).
- [ ] **Step 3: Implement `dom_inspector.py` and `expectations.py`**.
- [ ] **Step 4: Run tests, ruff, mypy** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest backend/tests/test_agent_dom_and_expectations.py -v`).
- [ ] **Step 5: Commit** (`feat(agent): add primary-subtree DOM cleaner, bounded inspect tool, and expectation clamping`).

---

### Task 3: AST Literal-Memorization Gate & Bounded Explorer Agent Loop (`C6`, `C10`)

**Files:**
- Create: `backend/faren/agent/memorization.py`
- Create: `backend/faren/agent/models.py`
- Create: `backend/faren/agent/explorer.py`
- Test: `backend/tests/test_agent_explorer.py` (new)

**Interfaces:**
- Consumes: `LLMRouter`, `SandboxRunner`, `SnapshotReader`, `validate_extractor_ast`, `validate_record_batch`, `schemas_match_for_lock`, `dom_inspector`, `expectations`, `redact_secrets`.
- Produces:
  - `LiteralMemorizationError(ModelCorrectableError)` and `check_literal_memorization(code: str, validated_records: Sequence[tuple[str, dict[str, Any]]], *, min_value_chars: int = 8, max_memorized_ratio: float = 0.20, small_set_min_count: int = 5, small_set_reject_matches: int = 2) -> MemorizationReport` (folds `"a" + "b"` BinOp chains, f-string literal parts, and `bytes` constants; checks **substring containment** per `C10`).
  - `InspectAction`, `ProposeSpecAction`, `FinishAction`, `GiveUpAction`, `ExplorerAction` (closed discriminated union; NO `fetch`).
  - `ExplorerTurnTrace`, `ExplorerOutcome`, `MAX_EXPLORER_TURNS = 8`, `MAX_EXPLORER_TOTAL_TOKENS = 120_000`, `MAX_EXPLORER_DEADLINE_S = 180.0`, `MAX_USER_NOTE_CHARS = 500`.
  - `sanitize_agent_feedback(text: str, *, secrets: Sequence[str] = (), max_chars: int = 1200) -> str` (M2b `m8`).
  - `ExplorerAgent.explore(...) -> ExplorerOutcome`:
    - Router `complete_structured` validates ONLY the `ExplorerAction` envelope (`validator=None`, `C6`); `propose_spec` AST validation, Schema Lock check, `SandboxRunner` dry-run (clamping `timeout_s` to remaining deadline), `validate_record_batch`, and `check_literal_memorization` execute as the **turn result** appended to chat history (sample records & `log()` lines sanitized + wrapped in `wrap_untrusted_snapshot`).
    - Every router call receives `call_deadline_s = min(remaining_s, DEFAULT_TURN_DEADLINE_S)`.
    - Accumulates `prompt_tokens + completion_tokens + reasoning_tokens` from BOTH `result.attempts` AND failed router exceptions' `.attempts` (or `estimate_messages_tokens` fallback when an error carries no `attempts`).

- [ ] **Step 1: Write failing tests** in `backend/tests/test_agent_explorer.py`:
  - `test_memorization_gate_catches_embedded_json_concatenation_bytes_and_allows_small_sets`: rejects single JSON string blob containing all titles, rejects `"Grad" + "uate Robotics Fellowship"` concatenation and `b"..."` bytes, rejects f-string literals, passes genuine BeautifulSoup extractor, passes `< 8`-char short labels, and allows 1/3 match under `small_set_min_count=5` while rejecting 2/3.
  - `test_explorer_action_union_rejects_fetch_and_enforces_user_note_caps`.
  - `test_explorer_happy_path_inspect_propose_turn_dryrun_finish`: asserts `propose_spec` runs dry-run as turn result (not router validator), returns `awaiting_approval`, host-clamped `Expectations`, sanitized single-line `summary`, `turns_used == 3`.
  - `test_explorer_rejects_finish_before_passing_propose_spec` and `test_explorer_enforces_schema_lock_ignoring_label_diffs`.
  - `test_explorer_enforces_8_turn_120k_token_including_failed_attempts_and_180s_deadline`.
  - `test_explorer_sanitizes_and_frames_dryrun_feedback_and_caps_budget` (M2b `m8` + `C6`: confirms dry-run logs/records containing secrets and delimiter-breakout strings are scrubbed and enclosed in `UNTRUSTED_START..UNTRUSTED_END`).
- [ ] **Step 2: Run tests to verify RED** (`uv run pytest backend/tests/test_agent_explorer.py -v`).
- [ ] **Step 3: Implement `memorization.py`, `models.py`, and `explorer.py`**.
- [ ] **Step 4: Run tests, ruff, mypy** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest backend/tests/test_agent_explorer.py -v`).
- [ ] **Step 5: Commit** (`feat(agent): implement folded-AST memorization gate and bounded Explorer Agent`).

---

### Task 4: Router Target Exclusion & Independent Attribute-Preserving DOM Canary (`C4`, `C7`)

**Files:**
- Modify: `backend/faren/llm/router.py` (add keyword-only `exclude_target_names: frozenset[str] = frozenset()` to `complete_structured` — single narrow change, preserving all existing cassettes/tests)
- Create: `backend/faren/agent/canary.py`
- Test: `backend/tests/test_llm_router.py` (add `exclude_target_names` L1 tests), `backend/tests/test_agent_canary.py` (new)

**Interfaces:**
- Consumes: `LLMRouter.complete_structured(..., exclude_target_names=...)`, `SnapshotReader`, `RecordSchema`, `dom_inspector.clean_html_for_agent`, `normalize_key_value`.
- Produces:
  - `CanaryDiffRow`, `CanaryVerificationResult` (`outcome: Literal["verified", "inconclusive", "failed"]`, `overlap_score: float | None`, `grounded_canary_count: int`, `canary_model: str | None`, `used_distinct_model_from_explorer: bool | None`, `llm_calls: int`, `total_tokens: int`, `diff_table: list[CanaryDiffRow]`, `detail: str`).
  - `ground_canary_records(raw_records, *, cleaned_dom, schema) -> list[dict[str, Any]]`.
  - `compare_canary_against_extractor(grounded_canary, extractor_records, *, schema, record_key, min_overlap=0.6) -> tuple[bool, float, list[CanaryDiffRow]]` (**denominator = `len(grounded_canary)`**; primary key overlap + tolerant tracked-field match; synthetic-key non-key tracked-field fingerprint fallback).
  - `CanaryVerifier.verify(*, source_id, bundle, reader, schema, record_key, extractor_records, budget_key, explorer_model: str | None = None, call_deadline_s: float = 60.0) -> CanaryVerificationResult`:
    - Fresh isolated context over the **same cleaned primary subtree** as Explorer (zero Explorer code/output).
    - `< 3` grounded when `len(extractor_records) >= 3` → `1` retry via `exclude_target_names={first_target}`; if still `< 3` → `inconclusive`.
    - First `failed` when a distinct second target exists on `canary` chain → `1` confirmation attempt via `exclude_target_names={first_target}`; if confirmation disagrees (`verified`/`inconclusive`) → `inconclusive`; only confirmed agreement returns `failed` with structured `diff_table`.
    - Infra errors (`BudgetExceededError`, `LLMChainExhaustedError`, `LLMValidatorTimeoutError`, unconfigured LLM) → `inconclusive`.

- [ ] **Step 1: Write failing tests** in `backend/tests/test_llm_router.py` (verifying `exclude_target_names` skips excluded target and raises `LLMChainExhaustedError` if all excluded) and `backend/tests/test_agent_canary.py`:
  - `test_canary_grounding_retry_denominator_and_confirmation`: verifies formatted numbers (`"1.500"`), relative/resolved `href`s, `data-id` grounding; `< 3` triggers exactly 1 retry with `exclude_target_names`; denominator = `len(grounded_canary)` even when extractor has 50 records; single noisy `failed` overturned to `inconclusive` if confirmation target disagrees, and confirmed `failed` produces `diff_table`.
  - `test_canary_isolated_prompt_has_no_explorer_code_or_output` and `test_canary_synthetic_key_fingerprint_fallback` and `test_canary_infra_errors_return_inconclusive`.
- [ ] **Step 2: Run tests to verify RED** (`uv run pytest backend/tests/test_llm_router.py backend/tests/test_agent_canary.py -v`).
- [ ] **Step 3: Implement `exclude_target_names` in `router.py` and `canary.py`**.
- [ ] **Step 4: Run tests, ruff, mypy** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest backend/tests/test_llm_router.py backend/tests/test_agent_canary.py backend/tests/test_llm_cassettes_l2.py -v`).
- [ ] **Step 5: Commit** (`feat(agent,llm): add router target exclusion and independent DOM Canary verifier`).

---

### Task 5a: Spec-Scoped Probation, SSE Events & Orchestrator Canary Quarantine (`C3`, `C4`, `C5`, `n6`)

**Files:**
- Create: `backend/faren/sources/probation.py`
- Modify: `backend/faren/events.py` (add `explore.updated` & `graduation.changed` discriminated `SSEEvent` variants + factories)
- Modify: `backend/faren/sources/orchestrator.py` (add `SourceNotReadyError`, `get_source_lock`, `C5` `exploring` guard, `C4` probation Canary verification + failure quarantine + `ForbiddenLLM` `$0` `scripted` guarantee)
- Test: `backend/tests/test_probation_orchestrator.py` (new), `backend/tests/test_events_models.py`

**Interfaces:**
- Consumes: `CanaryVerifier`, `ProbationVerificationRepository`, `SnapshotRepository.pin`, `SourceRepository`, `ForbiddenLLM`.
- Produces:
  - `SourceNotReadyError(Exception)` (raised when `graduation_state == "exploring"` on `/run` or `graduation_state != "probation"` on `/replay`, `C2`/`C5`).
  - `compute_record_set_fingerprint(validated_records, schema) -> str` (canonical SHA-256 of sorted `(record_key, tracked_fields)`).
  - `make_explore_updated_event(...)`, `make_graduation_changed_event(...)`, updated `SSEEvent` union.
  - `SourceRunOrchestrator.get_source_lock(source_id) -> asyncio.Lock` (shared with `ExploreService` per `C9`).
  - `SourceRunOrchestrator.run_source(source_id)`:
    - Refuses `graduation_state == "exploring"` with `SourceNotReadyError` (`C5`).
    - When `graduation_state == "probation"` and extraction + validation + diff/quarantine would apply normally: computes fingerprint → checks `has_verified_fingerprint(source_id, spec.version, fp)` → if already verified, **0 LLM** (`unchanged_skipped`); if new, runs `CanaryVerifier` **outside `db.run`, before Stage 5 commit** (`C4`):
      - `verified`: pins snapshot, increments `probation_verified_runs`, promotes to `scripted` at `>= probation_required_runs`, emits `graduation.changed`.
      - `inconclusive` (incl. infra errors): applies diff normally, leaves probation counter & state unchanged.
      - `failed`: **does NOT apply diff** (`0` non-quarantined `ChangeEvent`s), closes run as `quarantined` (`error_message="canary_mismatch: ..."`), reverts `graduation_state -> "exploring"`, resets `probation_verified_runs = 0`, keeps `schema_locked=1`, `active_spec_version`, and existing `records` intact, emits `graduation.changed`.
    - When `graduation_state == "scripted"`: NEVER touches `self._llm` (`ForbiddenLLM` safe).

- [ ] **Step 1: Write failing tests** in `backend/tests/test_probation_orchestrator.py` and `backend/tests/test_events_models.py`:
  - `test_probation_unchanged_html_churn_uses_zero_llm_and_failure_keeps_schema_lock` (`C3`, `C4`, `C5`: v1 → `1/2`, v1+HTML/views churn with `ForbiddenLLM` → `0` LLM stays `1/2`, v1b → `scripted 2/2`, v2 on `scripted` with `ForbiddenLLM` → `0` LLM; Canary `failed` does NOT apply diff or create non-quarantined `ChangeEvent`s, closes run `quarantined`, reverts to `exploring` keeping `schema_locked=1` and records intact, and subsequent `/run` raises `SourceNotReadyError`; Canary infra error returns `inconclusive` and still applies diff).
  - `test_explore_updated_and_graduation_changed_sse_events_roundtrip`.
- [ ] **Step 2: Run tests to verify RED** (`uv run pytest backend/tests/test_probation_orchestrator.py backend/tests/test_events_models.py -v`).
- [ ] **Step 3: Implement `probation.py`, `events.py` additions, and orchestrator probation/Canary hook**.
- [ ] **Step 4: Run full non-Docker pytest, ruff, mypy** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`).
- [ ] **Step 5: Commit** (`feat(sources): integrate spec-scoped probation, Canary quarantine, and graduation SSE events`).

---

### Task 5b: Verification-Only Deterministic Replay & `sandbox_unavailable` RunStatus (`C2`, `n4`, `n6`)

**Files:**
- Modify: `backend/faren/sources/orchestrator.py` (add `SnapshotNotFoundError`, `ReplayVerificationResult`, verification-only `replay_source`, dedicated `RunStatus="sandbox_unavailable"`)
- Test: `backend/tests/test_replay_and_sandbox_status.py` (new), `backend/tests/test_source_orchestrator.py`

**Interfaces:**
- Consumes: `SourceRunOrchestrator`, `probation.py`, `CanaryVerifier`, `SnapshotStore`, `SnapshotRepository`, `ProbationVerificationRepository`.
- Produces:
  - `SnapshotNotFoundError(Exception)` (raised when `bundle_id` does not exist or does not belong to `source_id`, `C2`).
  - `ReplayVerificationResult` (verification-only outcome: `source_id`, `bundle_id`, `spec_version`, `outcome`, `probation_verified_runs`, `probation_required_runs`, `graduation_state`, `overlap_score`, `grounded_canary_count`, `llm_calls`, `total_tokens`, `detail`).
  - `SourceRunOrchestrator.replay_source(source_id, bundle_id) -> ReplayVerificationResult` (`C2`, `n4`):
    - Requires `graduation_state == "probation"` (`SourceNotReadyError` otherwise) and `bundle_id` owned by `source_id` (`SnapshotNotFoundError` otherwise).
    - Executes under `get_source_lock(source_id)` with zero HTTP fetch and **writes ZERO `runs` rows** (`n4`), NEVER mutating `records`, `change_events`, `baseline_established`, `health_state`, or `last_run_at`.
    - Runs sandbox extraction + validation + fingerprint + Canary:
      - `unchanged_skipped` (`0` LLM): records `probation_verifications(outcome='unchanged_skipped')`.
      - `verified`: pins snapshot, records `probation_verifications(outcome='verified')`, increments `probation_verified_runs` and promotes to `scripted` at `>= probation_required_runs`, emits `graduation.changed`.
      - `inconclusive`: records `probation_verifications(outcome='inconclusive')`, counter/state unchanged.
      - Confirmed `failed` (`n4`): records `probation_verifications(outcome='failed', diff_table=...)`, reverts `source.graduation_state -> "exploring"`, resets `probation_verified_runs = 0`, preserves `schema_locked=1`, `active_spec_version`, and all existing `records`/`change_events`/`health_state`/`last_run_at`, emits `graduation.changed`.
  - Dedicated `RunStatus = "sandbox_unavailable"` in `orchestrator.py` when `sandbox_result.status == "sandbox_unavailable"` (health state preserved, zero drift).

- [ ] **Step 1: Write failing tests** in `backend/tests/test_replay_and_sandbox_status.py`:
  - `test_replay_source_is_verification_only_and_guards_state_and_ownership` (`C2`, `n4`: replays `v1` and `v1b` advancing `0/2 -> 1/2 -> 2/2 -> scripted` while asserting `records`, `change_events`, `runs` count, `baseline_established`, `health_state`, and `last_run_at` are byte-for-byte unchanged; wrong `bundle_id` owner raises `SnapshotNotFoundError`; non-probation raises `SourceNotReadyError`).
  - `test_replay_confirmed_canary_failure_reverts_to_exploring_without_mutating_records_or_runs` (`n4`).
  - `test_sandbox_unavailable_commits_dedicated_run_status_without_drift`.
- [ ] **Step 2: Run tests to verify RED** (`uv run pytest backend/tests/test_replay_and_sandbox_status.py -v`).
- [ ] **Step 3: Implement `replay_source` and `RunStatus="sandbox_unavailable"` in `orchestrator.py`**.
- [ ] **Step 4: Run full non-Docker pytest, ruff, mypy** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`).
- [ ] **Step 5: Commit** (`feat(sources): add verification-only replay and dedicated sandbox_unavailable run status`).

---

### Task 6: `ExploreService`, Real `LLMRouter` Lifespan Wiring & CLI Lock Polish (`C9`, `D3`, `m1`, `m3`, `m4`)

**Files:**
- Create: `backend/faren/agent/service.py`
- Modify: `backend/faren/api/app.py`
- Modify: `backend/faren/__main__.py` (`InstanceLockError` clean CLI error without traceback, `m4`)
- Test: `backend/tests/test_explore_service_and_app_wiring.py` (new)

**Interfaces:**
- Consumes: `ExplorerAgent`, `ExploreSessionRepository`, `SourceRepository`, `SourceSpecRepository`, `RecordRepository`, `SnapshotRepository.pin`, `SnapshotStore`, `SourceRunOrchestrator.get_source_lock`, `FetchPolicy`, `LLMRouter`, `OpenAITransport`, `SqliteTokenBudgetStore`, `KeyedRpmLimiter`, `install_log_redaction`, `load_openrouter_api_key`, `default_free_router_config`, `ModelConfigRepository`.
- Produces:
  - `DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET = 1_000_000`, `FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV = "FAREN_GLOBAL_DAILY_TOKEN_BUDGET"`.
  - Typed service exceptions: `ExploreConflictError` (`409`), `ExploreValidationError` (`422`/`400`), `LLMNotConfiguredError` (`503`), `ExploreSessionNotFoundError` (`404`).
  - `ExploreService`:
    - Enforces **global max 1 active running explore session** across all sources (`C9`, raises `ExploreConflictError`) AND acquires orchestrator's per-source lock while running.
    - Synchronous pre-flight checks on `start_new_source_explore` (`D3`): validates URL syntax, `http(s)` scheme, rejects URL userinfo, checks literal-IP SSRF against `FetchPolicy`, checks `llm is not None` (`LLMNotConfiguredError`), checks global explore lock (`ExploreConflictError`).
    - Asynchronous background task fetches snapshot, pins snapshot on `awaiting_approval`, runs `ExplorerAgent`, updates `explore_sessions`, emits `explore.updated`. On shutdown `close()`, cancels active task and marks session `failed` cleanly (`C9`).
    - `approve_session(session_id)`: atomic single-`db.run` verifying `state=="awaiting_approval"`, inserting `SourceSpec vN`, pinning snapshot, setting `active_spec_version=vN`, `schema_locked=1`, `graduation_state="probation"`, `probation_verified_runs=0`; when `session.confirm_schema_reset` was true, deletes prior `records`, resets `baseline_established=0` & `consecutive_suspect_runs=0` (keeping `change_events` history intact); emits `explore.updated` + `graduation.changed`.
    - `reject_session(session_id, *, feedback_note, retry)` and `start_reexplore(source_id, *, feedback_note, confirm_schema_reset)`.
    - `delete_unapproved_source(source_id)`: only when `graduation_state == "exploring"` and `active_spec_version is None` and not running; deletes DB row AND removes snapshot files on disk.
    - `wait_for_session(session_id, timeout_s=30.0)` test helper.
  - `app.py` lifespan:
    - Wires real `LLMRouter` (`m1`: non-`None` `global_daily_token_budget`, shared monotonic clock for `KeyedRpmLimiter`, `install_log_redaction` installed before first LLM call + restored on shutdown, `await transport.aclose()` on shutdown); graceful start with `llm=None` / `llm_configured=False` when no API key is configured.
    - Sweeps stale `explore_sessions(state='running')` to `'failed'` on startup.
    - Logs & exposes `sandbox_image_pin_source: Literal["env", "file", "none"]` (`m3`) and `llm_configured: bool`.
    - Acquires secondary `DataDirInstanceLock` on `sandbox_run_base_dir` if explicitly outside `data_dir` (`m4`).

- [ ] **Step 1: Write failing tests** in `backend/tests/test_explore_service_and_app_wiring.py`:
  - `test_explore_service_concurrency_sync_validation_approve_reset_and_shutdown`: verifies global 1-active-explore `409`, sync literal-IP SSRF & missing-LLM rejections (`D3`), double-approve `409`, `confirm_schema_reset` clears `records` while keeping `change_events`, `delete_unapproved_source` deletes snapshot files on disk, shutdown cancels & marks `failed`, and startup sweeps stale `running` sessions.
  - `test_app_lifespan_wires_real_llm_router_with_budget_clock_redaction_and_aclose` (`m1`) and `test_app_starts_cleanly_without_api_key`.
  - `test_app_health_pin_source_separate_rundir_lock_and_cli_lock_error` (`m3`, `m4`).
- [ ] **Step 2: Run tests to verify RED** (`uv run pytest backend/tests/test_explore_service_and_app_wiring.py -v`).
- [ ] **Step 3: Implement `service.py`, `app.py` wiring, and `__main__.py` `InstanceLockError` handling**.
- [ ] **Step 4: Run full non-Docker pytest, ruff, mypy** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs`).
- [ ] **Step 5: Commit** (`feat(api): add ExploreService and wire hardened LLMRouter in FastAPI lifespan`).

---

### Task 7: M2c REST Routes, Updated DTOs & OpenAPI / TypeScript Codegen (`C2`, `D2`)

**Files:**
- Modify: `backend/faren/api/dto.py`
- Create: `backend/faren/api/explore_router.py`
- Modify: `backend/faren/api/sources_router.py`
- Modify: `backend/faren/api/app.py` (register M2c DTOs in OpenAPI + include `create_explore_router()`)
- Regenerate: `frontend/openapi.json`, `frontend/src/api/generated.ts`
- Test: `backend/tests/test_api_explore_and_probation.py` (new), `backend/tests/test_api_security.py`, `backend/tests/test_openapi_export.py`

**Interfaces:**
- Produces DTO additions:
  - `HealthResponse`: `sandbox_image_pin_source: Literal["env", "file", "none"]`, `llm_configured: bool`.
  - `SourceSummaryDTO`: `active_spec_version: int | None`, `extractor_kind: Literal["builtin", "code"] | None` (`D2`), `probation_verified_runs: int`, `probation_required_runs: int`, `latest_explore_state: ExploreSessionState | None`, `last_run_status: RunRowStatus | None` (incl. `"sandbox_unavailable"`).
  - `SourceDetailDTO`: `record_schema: RecordSchema | None`, `record_key: list[str]`, `schema_locked: bool`, `latest_run_summary: LatestRunSummaryDTO | None` (`m2`), `latest_probation_failure: ProbationVerificationDTO | None`.
  - `ExploreStartRequest`, `ExploreStartResponse`, `ExploreSessionDTO`, `ExploreApproveResponse`, `ExploreRejectRequest`, `ExploreRejectResponse`, `ReExploreRequest`, `ReplayRequest`, `ReplayVerificationResponse` (`C2`), `ProbationVerificationDTO`, `ProbationStatusResponse`.
- Produces REST routes (ALL `POST`/`DELETE` guarded by `LocalhostGuardMiddleware`):
  - `POST /api/sources/explore` → `202` `ExploreStartResponse`
  - `GET /api/sources/{source_id}/explore-session` → `200` `ExploreSessionDTO`
  - `GET /api/explore-sessions/{session_id}` → `200` `ExploreSessionDTO`
  - `POST /api/explore-sessions/{session_id}/approve` → `200` `ExploreApproveResponse`
  - `POST /api/explore-sessions/{session_id}/reject` → `200` `ExploreRejectResponse`
  - `POST /api/sources/{source_id}/re-explore` → `202` `ExploreSessionDTO`
  - `POST /api/sources/{source_id}/replay` → `200` `ReplayVerificationResponse`
  - `GET /api/sources/{source_id}/probation` → `200` `ProbationStatusResponse`
  - `DELETE /api/sources/{source_id}` → `204` (`409` if approved/running)

- [ ] **Step 1: Write failing tests** in `backend/tests/test_api_explore_and_probation.py` covering write-guard enforcement (`Origin` + `Content-Type: application/json`) on all new mutating routes, `409` on `/run` & `/replay` during `exploring`, `404` on foreign `bundle_id` in `/replay`, end-to-end HTTP explore → approve → verification-only replay → `scripted`, reject+retry, delete unapproved, and `GET /api/sources` with nullable `active_spec_version` + `extractor_kind` + `latest_run_summary`.
- [ ] **Step 2: Run tests to verify RED** (`uv run pytest backend/tests/test_api_explore_and_probation.py -v`).
- [ ] **Step 3: Implement `dto.py`, `explore_router.py`, `sources_router.py`, register in `app.py`, and regenerate OpenAPI & TypeScript types**:
  - `uv run python -m faren.api.export_openapi frontend/openapi.json`
  - `cd frontend && npm run codegen`
- [ ] **Step 4: Run OpenAPI drift check, pytest, ruff, mypy** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest backend/tests/test_api_explore_and_probation.py backend/tests/test_api_security.py backend/tests/test_openapi_export.py backend/tests/test_api_sources.py -v`).
- [ ] **Step 5: Commit** (`feat(api): add M2c explore/approval/probation/replay routes and regenerate OpenAPI types`).

---

### Task 8: Frontend M2c API Client, SSE Events, `recordView.ts` & `useSourceMonitor` (`D5`, `m2`, `m3`, `m12`)

**Files:**
- Modify: `frontend/src/api/sourcesClient.ts` & `frontend/src/api/sourcesClient.test.ts`
- Modify: `frontend/src/api/sseClient.ts` & `frontend/src/api/sseClient.test.ts`
- Modify: `frontend/src/lib/recordView.ts` & `frontend/src/lib/recordView.test.ts`
- Modify: `frontend/src/hooks/useSourceMonitor.ts` & `frontend/src/hooks/useSourceMonitor.test.ts`

**Interfaces:**
- Consumes: regenerated `frontend/src/api/generated.ts`.
- Produces:
  - Typed REST helpers: `startSourceExplore`, `fetchSourceExploreSession`, `approveExploreSession`, `rejectExploreSession`, `reExploreSource`, `fetchSourceProbation`, `deleteUnapprovedSource` (NO `replay` UI action per `D5`; all mutating calls send `Content-Type: application/json` + JSON body; records pagination resets to page 1 cleanly if a stale cursor returns `400`).
  - `RUN_STATUS_MAP` & `RUN_ROW_STATUS_MAP` updated with `"sandbox_unavailable"` (`m12`).
  - `parseSSEEvent` supporting `"explore.updated"` and `"graduation.changed"`.
  - `deriveTableColumns` & `getFieldLabel` preferring `FieldDef.label` (`m3`); `deriveLatestRunDiffs` honoring server `detail.latest_run_summary` (`m2`); `deriveSourceOperationalState` surfacing `"sandbox_unavailable"`.
  - `useSourceMonitor` exposing `exploreSession`, `probation`, `startExplore`, `approveSession`, `rejectSession`, `reExplore`, `deleteSource`, and coalescing `explore.updated` / `graduation.changed` SSE invalidations.

- [ ] **Step 1: Write failing tests** across `sourcesClient.test.ts`, `sseClient.test.ts`, `recordView.test.ts`, and `useSourceMonitor.test.ts`.
- [ ] **Step 2: Run Vitest to verify RED** (`cd frontend && npm test -- src/api/ src/lib/ src/hooks/`).
- [ ] **Step 3: Implement client, SSE, `recordView`, and `useSourceMonitor` updates**.
- [ ] **Step 4: Run typecheck + Vitest** (`cd frontend && npm run typecheck && npm test`).
- [ ] **Step 5: Commit** (`feat(ui): wire M2c explore, approval, probation, and SSE state in client and hook`).

---

### Task 9: Frontend Explore Creation & Preview Approval / Verification Components (`D1`, `D3`, `D6`)

**Pre-Task Check (`D6`):** Check `adb devices`; if a physical Android phone is attached, remind Fatih/run `n4` hardware verification before UI changes; if none is attached, proceed unblocked and keep `n4` explicitly open in `STATUS.md`.

**Files:**
- Create: `frontend/src/components/ExploreCreatePanel.tsx`
- Create: `frontend/src/components/ExploreWorkspace.tsx`
- Create: `frontend/src/components/ExploreWorkspace.test.tsx` (new)
- Modify: `frontend/src/components/Icons.tsx` (add quiet inline `PlusIcon`, `CompassIcon`, `ShieldCheckIcon` with `aria-hidden="true"`)

**Interfaces:**
- Consumes: `SourceDetailDTO`, `ExploreSessionDTO`, `ProbationStatusResponse`, `FieldDef`, `formatTimestampTr`, `isSafeHttpUrl`, `deriveTableColumns`.
- Produces:
  - `ExploreCreatePanel` (`+ Kaynak ekle` form with explicit `id`/`name`/`htmlFor`, `maxLength={500}` goal, sync form error display per `D3`, busy state, `Vazgeç`).
  - `ExploreWorkspace` rendering all 4 exploring sub-states in strict Turkish (`D1`) per `docs/design/M2c-explorer-approval.md`:
    - `running`: `Sayfa inceleniyor` live progress card (`Tur N/8 · X token`)
    - `awaiting_approval`: preview table + `şema kilidi` summary + host-clamped expectations + `<details>` `Model notu` (sanitized single-line `summary`) + `Onayla ve izlemeyi başlat` / `Geri bildirimle yeniden dene` / `İptal et`
    - `failed`/`rejected`: calm alert + retry + `Kaynağı sil` (only when `active_spec_version === null`)
    - Canary failure return: `Bağımsız doğrulama` `diff_table` + `Şemayı koruyarak yeniden incele` + two-step `confirm_schema_reset` confirmation guard explaining exact reset scope.

- [ ] **Step 1: Write failing tests** in `frontend/src/components/ExploreWorkspace.test.tsx` covering form validation & sync errors, live `running`, `awaiting_approval` preview + `şema kilidi` + `Model notu` + approve/reject+feedback, `failed` retry + unapproved delete guard, and Canary failure `diff_table` + two-step `confirm_schema_reset` (verifying 1 click cannot trigger reset).
- [ ] **Step 2: Run Vitest to verify RED** (`cd frontend && npm test -- src/components/ExploreWorkspace.test.tsx`).
- [ ] **Step 3: Implement `ExploreCreatePanel.tsx`, `ExploreWorkspace.tsx`, and icon additions** (Set A tokens only, zero hardcoded colors/fonts/inline `style=`, `>= 44px` controls, explicit `id`/`name` on all form fields).
- [ ] **Step 4: Run typecheck + Vitest** (`cd frontend && npm run typecheck && npm test`).
- [ ] **Step 5: Commit** (`feat(ui): build ExploreCreatePanel and Preview Approval / Canary diff workspace`).

---

### Task 10: Assemble M2c Shell, Header/Banners, `App.tsx`, `app.css` & Integration Tests (`C5`, `D1`, `D2`)

**Files:**
- Modify: `frontend/src/components/AppShell.tsx` & `AppShell.test.tsx` (`+ Kaynak ekle` in sidebar & mobile switcher, localized graduation status line)
- Modify: `frontend/src/components/SourceHeader.tsx`, `StateBanner.tsx` & `StateBanner.test.tsx` (`Doğrulama k/2`, `Otomatik ($0)` strictly when `scripted` + `extractor_kind === "code"` per `D2`, hide `Şimdi kontrol et` across ALL `exploring` sub-states per `C5`, `sandbox_unavailable` banner & header badge)
- Modify: `frontend/src/components/RecordsToolbar.tsx` (honor `detail.latest_run_summary`)
- Modify: `frontend/src/App.tsx`, `frontend/src/styles/app.css`, `frontend/src/App.test.tsx`

**Interfaces:**
- Produces: Complete M2c integrated React application preserving all M1b Live Table + Change Feed contracts while adding `+ Kaynak ekle`, live exploration, preview approval + `şema kilidi`, `Doğrulama 0/2..1/2`, `Otomatik ($0)` (`code`-only), Canary failure return with read-only records below, and `sandbox_unavailable` surfacing.

- [ ] **Step 1: Write failing integration tests** in `App.test.tsx`, `AppShell.test.tsx`, and `StateBanner.test.tsx`:
  - Full UI flow: `+ Kaynak ekle` → submit URL → live `explore.updated` (`running` → `awaiting_approval`) → `Onayla ve izlemeyi başlat` → `Doğrulama 0/2` → live `graduation.changed` → `Doğrulama 1/2` → `Otomatik ($0)`.
  - Built-in (`extractor_kind === "builtin"`) `scripted` source does NOT show `Otomatik ($0)` (`D2`).
  - `exploring` source hides `Şimdi kontrol et` across all sub-states (`C5`); Canary failure return renders `diff_table` with read-only `Kayıtlar` preserved below.
  - `sandbox_unavailable` renders dedicated banner while preserving `Sağlıklı`.
  - Static CSS/TSX hygiene audit passes with `0` hardcoded colors/fonts/inline `style=`/external URLs and `0` `--mark` text misuse.
- [ ] **Step 2: Run Vitest to verify RED** (`cd frontend && npm test -- src/App.test.tsx src/components/AppShell.test.tsx src/components/StateBanner.test.tsx`).
- [ ] **Step 3: Implement updates in `AppShell.tsx`, `SourceHeader.tsx`, `StateBanner.tsx`, `RecordsToolbar.tsx`, `App.tsx`, and `app.css`**.
- [ ] **Step 4: Run full frontend gates (`typecheck`, `vitest`, `vite build`)**.
- [ ] **Step 5: Commit** (`feat(ui): assemble M2c Explore, Approval, and Verification views in AppShell and App`).

---

### Task 11: L4 Real-Docker End-to-End Graduation, Real-Browser Verification & L5-Lite Live Demo Report

**Files:**
- Create: `backend/tests/test_l4_m2c_graduation.py` (`@pytest.mark.docker` real `DockerSandboxRunner` suite + `@pytest.mark.fixture` non-Docker twin strictly using `LocalTestRunner` in `faren/testing/` with pre-authored test callables — preserving zero host `exec()`!)
- Create: `docs/evals/M2-live.md` (L5-lite live OpenRouter `:free` graduation demo report)

**Verification Matrix:**
1. **L4 Real-Docker End-to-End Graduation (`@pytest.mark.docker`, runs in CI `l3-docker`):**
   - Real `start_fixture_server`, real `Tier1HttpFetcher`, real `DockerSandboxRunner`, deterministic scripted `LLMRouter` transport (zero external network dependency in CI).
   - Full lifecycle: `POST /api/sources/explore` (`v1`) → `inspect` + `propose_spec` (real Docker dry-run) + `finish` → `awaiting_approval` → `POST /approve` (`schema_locked=1`, `probation 0/2`) → `POST /run` (`v1`) → Canary verifies (`1/2`) → repeat `v1` with `ForbiddenLLM` (`0` LLM, stays `1/2`) → `v1b` → Canary verifies → promotes to **`scripted` (`2/2`)** → `v2` with **`ForbiddenLLM`** → detects `v2` diffs with **`0` LLM calls, `$0.00` tokens**!
   - Also tests literal-memorization rejection in real Docker dry-run, verification-only `POST /replay`, and Canary failure returning to `exploring` without applying diff while preserving Schema Lock & existing records.
2. **Real-Browser Verification (Brave DevTools MCP + Firefox `tr-TR`, Light & Dark, Desktop `1440×900` & Mobile `360×800`):**
   - Walk through live `+ Kaynak ekle` → `Sayfa inceleniyor` → `awaiting_approval` preview & `şema kilidi` → `Onayla ve izlemeyi başlat` → `Doğrulama 0/2 -> 1/2 -> Otomatik ($0)` + Canary failure `diff_table` + `sandbox_unavailable` banner; verify `0` external requests, `0` console errors/issues, `0` overflow at `360px`, all controls `>= 44px`, and inspect saved screenshots in `scratch/m2c-verify/`.
3. **L5-Lite Live OpenRouter `:free` Demo (`docs/evals/M2-live.md`):**
   - Run real Explorer + real Canary against the local scholarship fixture (`v1` → `v1b` → `v2`) using `~/.config/faren/.env` OpenRouter `:free` targets (`meta/muse-ember-1.1:free` + `nvidia/nemotron-3.5-super-vl:free`) + real `DockerSandboxRunner`, recording exact turns, tokens, latency, canary overlap scores, distinct model usage, and final `scripted` `0`-token run under `ForbiddenLLM` (zero secrets in report).
4. **Final Gate Commands:**
   ```bash
   uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend
   uv run pytest -m fixture -v -rs
   uv run pytest -m "not docker and not llm_live" -rs
   uv run pytest -m docker -v -rs
   cd frontend && npm run typecheck && npm test && npm run build
   ```
   All MUST pass with **`0 skipped`**, followed by whole-branch review (Fable 5.2), `impl-validator` (Opus 5.5), and GitHub Actions CI (`Frontend`, `Backend`, `OpenAPI TypeScript Drift Gate`, `L3 Docker Security`) 4/4 green before merge to `main`.
   *(Queued notes for future milestones: M3 scheduler should add a per-fingerprint daily cap for repeated `inconclusive` canary retries; M4 health canary addresses memorizing extractors that return unchanged output despite page changes.)*
