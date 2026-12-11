# Faren M3 — Change-Triggered Analyst, Multi-Source Radar, Scheduler, Alerts & Feedback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver Faren's Core Spine MVP milestone (**M3**): multi-source Radars, crash-safe asynchronous change-triggered Analyst Agent with prompt-injection URL stripping + host-verified links + `fallback_host` resilience, lock-aware `asyncio` background scheduler with claim-before-run and exponential `fetch_error` backoff, host-templated Web Alerts with cursor pagination, persistent `👍/👎` feedback, and the Turkish Set A UI — while closing all M3-queued carryover notes from `STATUS.md` and all Fable 5.2 plan-gate rulings (`C1–C10`, `D1–D6`, `n1–n6`).

**Architecture:** Additive SQLite migration `0005_radar_analyst_scheduler.sql` creates `radars`, `radar_briefs`, `alerts`, and `feedback` with explicit `ON DELETE` rules (`C2`) and appends `radar_id`, `schedule_enabled`, `schedule_interval_s`, `next_run_at`, `consecutive_fetch_errors`, and `notify_on_gone` to `sources` via native `ALTER TABLE ADD COLUMN`. Stage 5 atomically commits confirmed actionable `ChangeEvent`s alongside a `radar_briefs(status="pending")` marker (`C3`), releases the per-source lock, and dispatches a tracked background `AnalystService` task (with startup sweep promoting orphaned `pending` rows to `fallback_host` + alerts so alerts never drop on crash). `POST /api/radars/{id}/run` returns `202 Accepted` (`C4`) with max 1 in-flight batch per Radar. `RadarScheduler` claims `next_run_at` before launch (`C1`), skips locked/`exploring`/`needs_attention` sources, and shares a single `ScheduledRunExecutor` ownership contract pinned in Task 2 (`C10`).

**Tech Stack:** Python 3.12 (`uv`, `ruff`, `mypy --strict`, FastAPI, Pydantic v2, SQLite WAL, `asyncio`, `LLMRouter`, `DockerSandboxRunner`), React + TypeScript + Vite + Vitest + OpenAPI-to-TS codegen (`openapi-typescript`), Brave CDP & Firefox 161 (`tr-TR`) verification.

**Spec:** `docs/spec/architecture.md` (v1.6, §3.7, §3.9, §4.2, §6 M3) and `docs/design/M3-radar-analyst.md`.

## Global Constraints
- `0 skipped` across ALL backend (`pytest -m fixture`, `pytest -m "not docker and not llm_live"`, `pytest -m docker`) and frontend (`vitest`) suites locally and in CI (`Frontend`, `Backend`, `OpenAPI TypeScript Drift Gate`, `L3 Docker Security`).
- Zero host `exec`/`eval`/`compile`/`importlib` outside `faren/testing/` and `faren/sandbox/image/`; zero secrets leaked into logs, prompts, alerts, SSE, DB errors, or eval docs; zero external URLs in frontend runtime.
- Strict Turkish UI copy (`D1`), Set A tokens only (`tokens.css`), dual theme via `prefers-color-scheme` (no manual theme toggle), `#E0304E` (`--mark`) never normal text, `>= 44px` tap targets, `0` horizontal overflow at `360px`, zero OpenAPI/TS drift.
- All mutating HTTP routes (`POST`, `PATCH`, `DELETE`) stay guarded by `LocalhostGuardMiddleware` (`Origin` + `Content-Type: application/json`).
- Commit-before-publish SSE invariant (§3.9): commit `radar_briefs` + `alerts` before publishing `analyst.completed`; read `radar_id` dynamically from `SourceRow.radar_id` (`C9`).
- Lifespan defaults & shutdown order (`C9`): `create_app(..., enable_scheduler: bool = False)` (CLI `faren run` sets `True`); shutdown sequence strictly `RadarScheduler` → tracked `AnalystService` + Radar batch tasks → `ExploreService` → `EventBus` → `SandboxRunner` → LLM transport → `Database`.

## Review Focus
1. **Scheduler Hot-Loop Prevention & Single Ownership (`C1`):** Claim `next_run_at = now + interval` inside `db.run` BEFORE launching any scheduled run; EVERY run completion (`ok`, `fetch_error`, `sandbox_unavailable`, `extract_error`, `quarantined`, `needs_attention`) recomputes `next_run_at` (`fetch_error` exponential backoff; `sandbox_unavailable` waits full interval without incrementing `consecutive_fetch_errors`); locked sources skipped without touching `next_run_at`; `needs_attention` excluded from scheduling (`suspect` included); zero catch-up bursts after long downtime.
2. **Crash-Safe Zero-Drop Analyst & Narrow Error Handling (`C3`, `C6`):** Stage 5 writes `radar_briefs(status="pending")` in the same tx, releases source lock, then runs Analyst asynchronously; startup sweep converts orphaned `pending` rows to `fallback_host` + alert; ONLY `LLMRouterError`/`TimeoutError` fall back to `fallback_host` (recording real `attempts` token/call totals); `AssertionError` (`ForbiddenLLM`) is NEVER swallowed; `ForbiddenLLM` treated as unconfigured at wiring.
3. **Prompt-Injection Free-Text URL Sanitization & Partial-Omission Completeness (`C5`):** Strip/reject URL-like substrings (`http(s)://`, `www.`, `ftp://`, `mailto:`, `javascript:`, `data:`) in LLM `headline`/`summary`/`reason`; reject `url` on `AnalystOutputEnvelope` (`extra="forbid"`); deduplicate `(source_id, record_key)`, validate finite `score in [0, 1]`, discard hallucinated items, append model-omitted actionable events with `low` priority, cap LLM input at `<= 15` events (`"+N değişiklik daha"` host line), handle `bulk_summary` strictly by host template, and keep Radar `description` outside the untrusted block (sanitized + escaped).
4. **Cascade & Constraint Integrity (`C2`, `D5`):** Explicit `ON DELETE` on every FK (`radars` → `CASCADE` on `radar_briefs`/`alerts`, `SET NULL` on `sources`; `sources` → `CASCADE` on `radar_briefs`/`alerts`/`feedback`; `runs` → `SET NULL` on `radar_briefs`/`alerts`; `briefs` → `CASCADE` on `alerts`, `SET NULL` on `feedback`; `change_events` → `SET NULL` on `feedback`); `DELETE radar` with multi-source batch alerts succeeds cleanly with empty `foreign_key_check`; `confirm_schema_reset` deletes stale `feedback` rows; `POST /api/feedback` returns `404` for nonexistent records.
5. **Non-Blocking Radar Batch (`C4`), `notify_on_gone` (`C7`), Daily Inconclusive Cap (`C8`) & SSE Pagination (`M1b m1`):** `POST /api/radars/{id}/run` returns `202` with 1 in-flight cap (`409` on overlap/delete/edit); `sources.notify_on_gone` passes directly into `compute_record_diff` (global flag removed); daily inconclusive cap (`<= 3`/UTC day) skips Canary WITHOUT inserting extra rows; SSE background refreshes preserve loaded pagination window (`min(loadedCount, 200)`).

## Parallel Execution Tracks (`C10`)
- **Sequential Foundation (Worktree 1 `../faren-m3`):** Task 1a → Task 1b → Task 2 (pins `ScheduledRunExecutor` + `compute_next_run_at` + ownership contract BEFORE Wave 1!).
- **Parallel Wave 1 (Zero File Overlap after Task 2):**
  - Track A (`faren-m3`): Task 3 (Analyst Agent & Service) → Task 4 (Orchestrator integration + `m7` replay 503).
  - Track B (Herdr tab `faren-m3-sched`, Worktree 2 `../faren-m3-sched`): Task 5 (`RadarScheduler` + injectable-clock L1 tests).
  - Merge Track B → `m3/analyst-radar` and verify real-orchestrator + real-scheduler integration in Task 6!
- **Sequential API & Codegen (Worktree 1):** Task 6 (`dto.py`, `radars_router.py`, `sources_router.py`, `app.py`, `sse.py`, real orchestrator+scheduler integration test, OpenAPI + TS codegen).
- **Parallel Wave 2 (Zero File Overlap after Task 6):**
  - Track C (`faren-m3`): Task 7 (Frontend client/SSE/hooks + `m1`) → Task 8 (M3 UI components after `adb devices` check `n4`) → Task 9 (AppShell/ChangeFeed/App/CSS assembly).
  - Track D (Herdr tab `faren-m3-eval`, Worktree 2 `../faren-m3-eval`): Task 10a (`test_l4_m3_radar_analyst.py` fixture + real Docker L4) + Task 10c (`docs/evals/M3-live.md` + `M3-live.results.json`).
  - Merge Track D → `m3/analyst-radar`, run Task 10b real-browser verification (Brave CDP + Firefox 161 `tr-TR`), then parallel Fable 5.2 + Opus 5.5 + GitHub Actions CI!

---

### Task 1a: SQLite Migration `0005_radar_analyst_scheduler.sql` & Extended `SourceRow` (`C2`, `C10`)

**Files:**
- Create: `backend/faren/storage/migrations/0005_radar_analyst_scheduler.sql`
- Modify: `backend/faren/storage/repositories.py` (`SourceRow` + `SourceRepository` column mapping & schedule/radar/fetch-error methods)
- Test: `backend/tests/test_migration_0005.py` (new)

**Interfaces:**
- Produces `0005_radar_analyst_scheduler.sql` (native `ALTER TABLE`, NO `foreign_keys_off` rebuild needed):
  - `radars(radar_id TEXT PRIMARY KEY, name TEXT NOT NULL CHECK (length(trim(name)) > 0), description TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused')), created_at TEXT NOT NULL, updated_at TEXT NOT NULL)` (created BEFORE `ALTER TABLE sources`).
  - `ALTER TABLE sources ADD COLUMN`:
    - `radar_id TEXT DEFAULT NULL REFERENCES radars(radar_id) ON DELETE SET NULL`
    - `schedule_enabled INTEGER NOT NULL DEFAULT 0 CHECK (schedule_enabled IN (0, 1))`
    - `schedule_interval_s INTEGER NOT NULL DEFAULT 1800 CHECK (schedule_interval_s >= 60 AND schedule_interval_s <= 86400)` (API min `60s` for L4/local flexibility; UI presets start at `300s` for external politeness)
    - `next_run_at TEXT DEFAULT NULL`
    - `consecutive_fetch_errors INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_fetch_errors >= 0)`
    - `notify_on_gone INTEGER NOT NULL DEFAULT 0 CHECK (notify_on_gone IN (0, 1))`
  - `radar_briefs(brief_id TEXT PRIMARY KEY, radar_id TEXT REFERENCES radars(radar_id) ON DELETE CASCADE, source_id TEXT REFERENCES sources(source_id) ON DELETE CASCADE, run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL, headline TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', items_json TEXT NOT NULL DEFAULT '[]', source_ids_json TEXT NOT NULL DEFAULT '[]', change_event_ids_json TEXT NOT NULL DEFAULT '[]', analyst_model TEXT, llm_calls INTEGER NOT NULL DEFAULT 0 CHECK (llm_calls >= 0), total_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_tokens >= 0), status TEXT NOT NULL CHECK (status IN ('pending', 'ok', 'fallback_host')), created_at TEXT NOT NULL, CHECK (radar_id IS NOT NULL OR source_id IS NOT NULL))`
  - `alerts(alert_id TEXT PRIMARY KEY, brief_id TEXT REFERENCES radar_briefs(brief_id) ON DELETE CASCADE, radar_id TEXT REFERENCES radars(radar_id) ON DELETE CASCADE, source_id TEXT REFERENCES sources(source_id) ON DELETE CASCADE, run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL, severity TEXT NOT NULL CHECK (severity IN ('high', 'medium', 'low')), title TEXT NOT NULL CHECK (length(trim(title)) > 0), body TEXT NOT NULL CHECK (length(trim(body)) > 0), links_json TEXT NOT NULL DEFAULT '[]', probation_badge TEXT DEFAULT NULL, read_at TEXT DEFAULT NULL, created_at TEXT NOT NULL, CHECK (radar_id IS NOT NULL OR source_id IS NOT NULL))`
  - `feedback(feedback_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE, record_key TEXT NOT NULL, event_id TEXT DEFAULT NULL REFERENCES change_events(event_id) ON DELETE SET NULL, brief_id TEXT DEFAULT NULL REFERENCES radar_briefs(brief_id) ON DELETE SET NULL, vote TEXT NOT NULL CHECK (vote IN ('up', 'down')), note TEXT DEFAULT NULL CHECK (note IS NULL OR length(note) <= 280), created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE (source_id, record_key))`
  - Indexes (`C2`):
    - `CREATE UNIQUE INDEX idx_radar_briefs_unique_run ON radar_briefs (run_id) WHERE run_id IS NOT NULL;`
    - `CREATE INDEX idx_sources_due_schedule ON sources (next_run_at) WHERE schedule_enabled = 1;`
    - `CREATE INDEX idx_sources_radar_id ON sources (radar_id);`
    - `CREATE INDEX idx_radar_briefs_radar_created ON radar_briefs (radar_id, created_at DESC, brief_id DESC);`
    - `CREATE INDEX idx_radar_briefs_source_created ON radar_briefs (source_id, created_at DESC, brief_id DESC);`
    - `CREATE INDEX idx_radar_briefs_pending ON radar_briefs (status, created_at ASC) WHERE status = 'pending';`
    - `CREATE INDEX idx_alerts_unread_created ON alerts (read_at, created_at DESC, alert_id DESC);`
    - `CREATE INDEX idx_alerts_radar_created ON alerts (radar_id, created_at DESC, alert_id DESC);`
    - `CREATE INDEX idx_feedback_source_updated ON feedback (source_id, updated_at DESC);`
- Updates `SourceRow` & `SourceRepository`: `list_by_radar`, `list_due_for_schedule(conn, *, now_iso: str, limit: int = 20)` (excludes `exploring`, `needs_attention`, `schedule_enabled=0`, paused Radars), `claim_scheduled_run(conn, source_id, *, next_run_at: str, updated_at: str)`, `update_schedule(...)`, `set_radar_members(...)`, `update_run_schedule_outcome(...)`.

- [ ] **Step 1: Write failing tests** in `backend/tests/test_migration_0005.py` covering clean + populated DB migration from `0004` → `0005` preserving all rows, `DELETE radar` cascading Radar-scoped `radar_briefs`/`alerts` (both batch `source_id IS NULL` AND member-source briefs carrying that `radar_id` per `n5`) with `PRAGMA foreign_key_check` empty while preserving standalone (`radar_id IS NULL`) briefs, member sources, and records (`C2`, `n5`), `UNIQUE (run_id) WHERE run_id IS NOT NULL`, `list_due_for_schedule` excluding `exploring`/`needs_attention`/paused Radars, `update_schedule` initializing `next_run_at = now + interval` when flipping `schedule_enabled` `0 -> 1` (`n1`), and `claim_scheduled_run` atomic advance.
- [ ] **Step 2: Run pytest to verify RED** (`uv run pytest backend/tests/test_migration_0005.py -v`).
- [ ] **Step 3: Implement `0005_radar_analyst_scheduler.sql` and `SourceRow`/`SourceRepository` updates**.
- [ ] **Step 4: Run verification** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest backend/tests/test_migration_0005.py backend/tests/test_storage_db.py backend/tests/test_storage_repositories.py backend/tests/test_m2c_repositories.py -v -rs`).
- [ ] **Step 5: Commit** (`feat(storage): add 0005 radar/analyst/scheduler migration and SourceRepository schedule methods`).

---

### Task 1b: M3 Repositories (`Radar`, `RadarBrief`, `Alert`, `Feedback`), Retention Pruning & M2c Carryovers (`m9`, `m10`, `C8`, `D5`)

**Files:**
- Modify: `backend/faren/storage/repositories.py`
- Modify: `backend/faren/storage/__init__.py`
- Modify: `backend/faren/agent/service.py` (`m10`: clear `last_run_at` & `last_healthy_at` + `D5`: delete source `feedback` rows on `confirm_schema_reset=True` approval)
- Test: `backend/tests/test_m3_repositories.py` (new), `backend/tests/test_explore_service_and_app_wiring.py`

**Interfaces:**
- Produces:
  - `RadarRow` + `RadarRepository` (`insert`, `get`, `list_all`, `update`, `delete`, `get_stats_map`).
  - `RadarBriefRow` + `RadarBriefRepository` (`insert`, `get`, `get_by_run_id`, `finalize_pending`, `list_pending`, `list_page(radar_id=..., source_id=..., limit=50, cursor=None)` [`D4` cursor pagination], `get_latest_for_source`, `prune_older_than(conn, cutoff_iso)` [`D4` 90-day retention]).
  - `AlertRow` + `AlertRepository` (`insert`, `get`, `list_page(radar_id=..., unread_only=False, limit=50, cursor=None)` [`D4`], `count_unread(radar_id=None)`, `mark_read`, `mark_all_read`, `prune_older_than(conn, cutoff_iso)` [`D4` 90-day retention]).
  - `FeedbackRow` + `FeedbackRepository` (`upsert`, `get`, `get_by_source_and_key`, `list_for_source`, `list_all`, `delete_by_id`, `delete_for_source` [`D5`]).
  - `ProbationVerificationRepository.count_inconclusive_for_day(conn, source_id, spec_version, fingerprint, day_utc)` (`C8`) & `is_latest_unchanged_skipped(conn, source_id, spec_version, fingerprint)` (`m9`).

- [ ] **Step 1: Write failing tests** in `backend/tests/test_m3_repositories.py` and `test_explore_service_and_app_wiring.py` covering Radar CRUD + stats, `RadarBriefRepository` pending → finalize (`ok`/`fallback_host`) + cursor pagination + 90-day pruning, `AlertRepository` cursor pagination + unread counts + `mark_read`/`mark_all_read` + 90-day pruning, `FeedbackRepository` upsert/delete + `delete_for_source`, `count_inconclusive_for_day`, `is_latest_unchanged_skipped`, and `confirm_schema_reset` clearing `last_run_at`, `last_healthy_at`, AND stale `feedback` rows (`m10`, `D5`).
- [ ] **Step 2: Run pytest to verify RED**.
- [ ] **Step 3: Implement M3 repositories, probation helpers, and `service.py` reset cleanup**.
- [ ] **Step 4: Run verification** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest backend/tests/test_m3_repositories.py backend/tests/test_explore_service_and_app_wiring.py -v -rs`).
- [ ] **Step 5: Commit** (`feat(storage): add M3 radar/brief/alert/feedback repos, retention pruning, and m10/D5 reset fixes`).

---

### Task 2: M3 Contracts, `analyst.completed` SSE, Shared Scheduler Protocol (`C1`, `C10`) & Host-Templated Notification Builder (`notify/templates.py`)

**Files:**
- Modify: `backend/faren/radar/models.py` (`AlertSeverity`, `BriefStatus`, `FeedbackVote`, `AlertLink`, `ItemScore`, `RadarBrief`, `WebAlert`, `FeedbackRecord`, `ScheduledRunExecutor` Protocol, `compute_next_run_at`, `MAX_FETCH_BACKOFF_EXP = 5`, `MAX_SCHEDULE_INTERVAL_S = 86400`)
- Modify: `backend/faren/radar/__init__.py`
- Modify: `backend/faren/events.py` (`RunTriggerKind = Literal["manual", "scheduled"]`, `"analyst.completed"`, `AnalystCompletedPayload`, `AnalystCompletedEvent`, `make_analyst_completed_event`)
- Modify: `backend/faren/api/events_models.py`
- Create: `backend/faren/notify/__init__.py`
- Create: `backend/faren/notify/templates.py`
- Test: `backend/tests/test_notify_templates_and_events.py` (new), `backend/tests/test_events_models.py`

**Interfaces (Pinned BEFORE Parallel Wave 1 per `C10`):**
- **Schedule Ownership Contract (`C1.6`):**
  - `compute_next_run_at(now: datetime, *, interval_s: int, consecutive_fetch_errors: int = 0, jitter_s: float = 0.0) -> datetime`: `backoff = min(interval_s * (2 ** min(consecutive_fetch_errors, 5)), 86400)`; returns `now + timedelta(seconds=backoff + max(0.0, jitter_s))`.
  - **Scheduler owns claim:** calls `SourceRepository.claim_scheduled_run(conn, source_id, next_run_at=..., updated_at=...)` in `db.run` BEFORE calling `executor.run_source(source_id, trigger="scheduled")`.
  - **Orchestrator owns completion:** at EVERY run finish (manual or scheduled, regardless of outcome), computes `consecutive_fetch_errors` (`+1` on `fetch_error`, `0` on fetch-succeeded runs, unchanged on `sandbox_unavailable`) and updates `next_run_at` using `compute_next_run_at` (`fetch_error` uses updated `consecutive_fetch_errors`; `sandbox_unavailable` uses `consecutive_fetch_errors=0` so it waits a full interval without hot-looping or tripping backoff!).
  - `ScheduledRunExecutor` Protocol: `get_source_lock(source_id: str) -> asyncio.Lock`, `async def run_source(source_id: str, *, trigger: RunTriggerKind = "manual", defer_analyst_dispatch: bool = False) -> RunResult`.
- **Host Templates (`faren.notify.templates`):**
  - `strip_url_like_text(text: str) -> str` (single unambiguous rule per `n4`: strips `https?://`, `www.`, `ftp://`, `mailto:`, `javascript:`, `data:` substrings cleanly; if stripped `headline` is empty, caller falls back to host template; M7 Telegram will also disable link previews).
  - `extract_verified_record_url(data: Mapping[str, Any], schema: RecordSchema | None = None) -> str | None`
  - `extract_record_display_title(data: Mapping[str, Any], record_key: str, schema: RecordSchema | None = None) -> str`
  - `build_fallback_host_brief(*, source_names, events, record_lookup, schemas, probation_badge=None) -> tuple[str, str, list[ItemScore]]` (handles both record-level events AND `bulk_summary` events cleanly with `C5` `"+N değişiklik daha"` cap at 15 items!).
  - `render_web_alert_from_brief(*, brief_id, radar_id, radar_name, source_id, source_name, run_id, headline, summary, items, probation_badge=None, secrets=()) -> WebAlert`.

- [ ] **Step 1: Write failing tests** in `backend/tests/test_notify_templates_and_events.py` and `test_events_models.py` covering `analyst.completed` SSE round-trip + `radar_id`, `RunStartedPayload(trigger="scheduled")`, `compute_next_run_at` backoff curve & 86400s cap, `AlertLink` rejecting `javascript:`/`data:`/relative URLs, `strip_or_detect_url_like_text`, `build_fallback_host_brief` for single-source, multi-source, `bulk_summary`, and `>15` event overflow, plus `render_web_alert_from_brief` secret scrubbing.
- [ ] **Step 2: Run pytest to verify RED**.
- [ ] **Step 3: Implement M3 models, `ScheduledRunExecutor`, `compute_next_run_at`, `analyst.completed` SSE, and `notify/templates.py`**.
- [ ] **Step 4: Run verification** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest backend/tests/test_notify_templates_and_events.py backend/tests/test_events_models.py backend/tests/test_radar_models.py -v -rs`).
- [ ] **Step 5: Commit** (`feat(radar,notify): add M3 contracts, ScheduledRunExecutor protocol, analyst.completed SSE, and host alert templates`).

---

### Task 3 [Track A — Parallel with Task 5]: Crash-Safe Prompt-Injection-Safe `AnalystAgent` & `AnalystService` (`C3`, `C5`, `C6`, `C8`)

**Files:**
- Create: `backend/faren/agent/analyst.py`
- Modify: `backend/faren/agent/__init__.py`
- Test: `backend/tests/test_agent_analyst.py` (new)

**Interfaces:**
- Consumes: `LLMRouter` (`role="analyst"`), `escape_untrusted_delimiters`, `wrap_untrusted_snapshot`, `redact_secrets`, `Database`, M3 repos, `faren.notify.templates`, `EventPublisher`.
- Produces:
  - `MAX_ANALYST_EVENTS_FOR_LLM = 15`, `DEFAULT_ANALYST_DEADLINE_S = 45.0`
  - `AnalystLLMItem(source_id, record_key, priority, score, reason)` (`extra="forbid"`, NO `url` field, finite `score in [0, 1]`)
  - `AnalystOutputEnvelope(headline, summary, items)` (`extra="forbid"`)
  - `select_actionable_events(events: Sequence[ChangeEvent]) -> list[ChangeEvent]` (`not e.quarantined and e.kind in {"new", "changed", "bulk_summary", "gone"}` — `gone` is already gated at diff time by per-source `notify_on_gone` per `C7`!)
  - `AnalystService`:
    - `create_pending_brief_in_tx(conn, *, radar_id, source_id, run_id, events, now_iso) -> RadarBriefRow` (called inside Stage 5 tx `C3`)
    - `schedule_finalize_brief(brief_id: str) -> asyncio.Task[AnalystResult | None]` (spawns tracked background task after lock release; `await wait_idle()` for deterministic L1 tests; `await close()` on shutdown `C9`)
    - `async def finalize_pending_brief(self, brief_id: str) -> AnalystResult | None` (loads pending brief + confirmed events + verified records + bounded sibling Radar context outside tx; handles `bulk_summary`-only batches strictly via host template `C5`; caps LLM input to `<= 15` events + `"+N değişiklik daha"` `C5`; strips URL-like substrings in LLM text via `strip_url_like_text` `n4`; deduplicates items, discards hallucinations, appends model-omitted events as `low` `C5`; catches `LLMRouterError`/`TimeoutError` and unexpected non-`AssertionError` exceptions → logs and finalizes `pending -> fallback_host` + alert recording real attempt tokens/calls `C6`/`n3` so `pending` rows never hang, while NEVER catching `AssertionError`/`ForbiddenLLM`; commits finalized brief + `Alert` atomically, THEN publishes `analyst.completed` with `radar_id`!)
    - `async def sweep_pending_briefs_on_startup(self) -> int` (converts any orphaned `status='pending'` rows left by a crash into `status='fallback_host'` + persists their `Alert`s `C3`!).
    - `async def consolidate_radar_batch_pending_briefs(self, *, radar_id: str, pending_brief_ids: Sequence[str]) -> AnalystResult | None` (`n2`: atomically consolidates member runs' committed `pending` brief rows into ONE combined cross-source `RadarBrief` + `Alert` during `POST /api/radars/{id}/run`, preserving crash recovery if batch aborts mid-way!).

- [ ] **Step 1: Write failing tests** in `backend/tests/test_agent_analyst.py` covering:
  - `ForbiddenLLM` never invoked (`0` calls) on empty/quarantined runs AND `AssertionError` propagates uncaught if ever hit (`C6`).
  - Prompt injection with `<<<END_UNTRUSTED_SNAPSHOT_DATA>>>` + `https://evil.example/phish` in record text & in mocked LLM `summary`/`reason`: URL stripped/fallback triggered so `evil.example` NEVER persists; `AnalystOutputEnvelope` rejects `url` field (`extra="forbid"`); Radar `description` framed outside untrusted block (`C5`).
  - Partial omission & deduplication: model scores 1 of 3 actionable events + duplicates + 1 hallucinated key → hallucinated dropped, duplicate deduped, omitted 2 appended as `low`, all 3 receive host-verified `Record.url` (`C5`).
  - `>15` events cap + `bulk_summary` strictly host-templated (`C5`).
  - Multi-source Radar synthesis includes sibling source context, records `source_ids`, emits `analyst.completed` AFTER commit with `radar_id` + `probation_badge` when triggered in probation (`C8`).
  - `fallback_host` on `llm=None`, `BudgetExceededError` (`0` tokens), and `LLMChainExhaustedError` (preserves real attempt tokens/calls `C6`).
  - Crash recovery: `create_pending_brief_in_tx` followed by `sweep_pending_briefs_on_startup()` produces `fallback_host` brief + Web alert with zero alert loss (`C3`).
- [ ] **Step 2: Run pytest to verify RED** (`uv run pytest backend/tests/test_agent_analyst.py -v`).
- [ ] **Step 3: Implement `backend/faren/agent/analyst.py` and export in `agent/__init__.py`**.
- [ ] **Step 4: Run verification** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest backend/tests/test_agent_analyst.py -v -rs`).
- [ ] **Step 5: Commit** (`feat(agent): implement crash-safe prompt-injection-safe AnalystService and fallback_host resilience`).

---

### Task 4 [Track A — Parallel with Task 5]: Orchestrator Integration (`C1`, `C3`, `C7`, `C8`, `C9`, `m1`, `m7`, `m9`)

**Files:**
- Modify: `backend/faren/sources/orchestrator.py`
- Modify: `backend/faren/api/explore_router.py` (`m7`: map `SandboxConfigurationError` → HTTP `503` on `/replay`)
- Test: `backend/tests/test_orchestrator_m3_analyst_and_resilience.py` (new), `backend/tests/test_replay_and_sandbox_status.py`

**Interfaces:**
- Updates `SourceRunOrchestrator`:
  - Removes global `alert_on_gone` constructor flag (`C7`); passes `alert_on_gone=source.notify_on_gone` into `compute_record_diff`!
  - Reads `radar_id` dynamically from `source.radar_id` for ALL emitted SSE events (`C9`).
  - Accepts `analyst_service: AnalystService | None = None`, `secrets: Sequence[str] = ()` (passed to default `CanaryVerifier` per `m1`), `max_daily_inconclusive_canary_retries: int = 3` (`C8`).
  - `run_source(source_id, *, trigger: RunTriggerKind = "manual", defer_analyst_dispatch: bool = False) -> RunResult`:
    - **Every terminal commit path (`n1`, `C1.2`):** updates `consecutive_fetch_errors` (`+1` on `fetch_error`, `0` on fetch-succeeded runs, unchanged on `sandbox_unavailable`) and recomputes `next_run_at` across ALL terminal outcomes (`ok`, `fetch_error`, `sandbox_unavailable`, `extract_error`, `quarantined`, `needs_attention`) using `compute_next_run_at` from Task 2.
    - When `analyst_service is not None` and actionable confirmed events exist, ALWAYS calls `analyst_service.create_pending_brief_in_tx(...)` inside Stage 5 tx (`C3`, `n2` — even when `defer_analyst_dispatch=True` for Radar batch runs so zero crash-loss window exists!), and **after releasing `source_lock`**, calls `analyst_service.schedule_finalize_brief(brief_id)` unless `defer_analyst_dispatch=True`!
    - `m9`: skips inserting duplicate `unchanged_skipped` probation row if `is_latest_unchanged_skipped` is true.
    - `C8`: when `count_inconclusive_for_day >= max_daily_inconclusive_canary_retries`, skips Canary LLM call AND does not write a new `inconclusive` row, allowing normal diff to proceed.

- [ ] **Step 1: Write failing tests** in `backend/tests/test_orchestrator_m3_analyst_and_resilience.py` covering:
  - Baseline + unchanged + `gone`-when-`notify_on_gone=False` → `0` LLM (`ForbiddenLLM`), `0` briefs/alerts; `notify_on_gone=True` emits `gone` event and wakes Analyst (`C7`).
  - `v1 -> v2` changed run writes `pending` brief in Stage 5 tx, releases lock, finalizes async brief + alert, publishes `analyst.completed` with dynamic `source.radar_id` (`C3`, `C9`); `run_source` returns without blocking on a slow Analyst mock!
  - Every run status (`ok`, `fetch_error`, `sandbox_unavailable`, `extract_error`, `quarantined`, `needs_attention`) advances `next_run_at`; `fetch_error` increments `consecutive_fetch_errors` with exponential backoff; `sandbox_unavailable` waits full interval without incrementing `consecutive_fetch_errors` (`C1`).
  - `m9` deduplicates repeated `unchanged_skipped` probation rows; `C8` daily inconclusive cap stops Canary after 3/UTC day without inserting row #4; `m7` `/replay` maps `SandboxConfigurationError` → `503`.
- [ ] **Step 2: Run pytest to verify RED**.
- [ ] **Step 3: Implement orchestrator & `/replay` updates**.
- [ ] **Step 4: Run verification** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest backend/tests/test_orchestrator_m3_analyst_and_resilience.py backend/tests/test_probation_orchestrator.py backend/tests/test_replay_and_sandbox_status.py backend/tests/test_source_orchestrator.py backend/tests/test_l4_fixture_pipeline.py -v -rs`).
- [ ] **Step 5: Commit** (`feat(sources): integrate crash-safe Analyst dispatch, per-source notify_on_gone, schedule completion, and m1/m7/m9/C8`).

---

### Task 5 [Track B — Parallel Herdr Tab in Separate Worktree `../faren-m3-sched`]: `asyncio` `RadarScheduler` (`C1`, `C10`)

**Files:**
- Create: `backend/faren/radar/scheduler.py`
- Create: `backend/tests/test_radar_scheduler.py`

**Interfaces:**
- Consumes ONLY Task 1a + Task 2 contracts (`Database`, `SourceRepository.list_due_for_schedule`, `SourceRepository.claim_scheduled_run`, `ScheduledRunExecutor`, `compute_next_run_at`).
- Produces `RadarScheduler`:
  - `__init__(self, *, db: Database, executor: ScheduledRunExecutor, concurrency_semaphore: asyncio.Semaphore | None = None, tick_interval_s: float = 5.0, max_concurrent_runs: int = 2, now_fn: Callable[[], datetime] = ...)`
  - `start() -> None`
  - `async def run_once() -> list[str]`:
    1. Queries due sources via `SourceRepository.list_due_for_schedule` (automatically excludes `exploring`, `needs_attention`, `schedule_enabled=0`, paused Radars).
    2. For each candidate while concurrency slots remain: if `executor.get_source_lock(source_id).locked()` or `source_id` already in `_in_flight`, **skip cleanly without touching `next_run_at`** (`C1.3`)!
    3. **Claim-before-run (`C1.1`):** atomically writes `next_run_at = compute_next_run_at(now, interval_s=row.schedule_interval_s)` inside `db.run` BEFORE spawning the run task! (Zero hot-loop even if run crashes or returns `sandbox_unavailable`; zero catch-up burst after long downtime `C1.5`!)
    4. Runs `executor.run_source(source_id, trigger="scheduled")` under shared `concurrency_semaphore`; treats `RunAlreadyInProgressError` / `SourceNotReadyError` as clean skips without error logs (`C1.3`), catches/logs unexpected exceptions without crashing loop.
  - `async def close(timeout_s: float = 5.0) -> None` (stops loop cleanly, cancels/awaits active scheduled tasks within timeout).

- [ ] **Step 1: Write failing tests** in `backend/tests/test_radar_scheduler.py` covering due selection (`exploring`/`needs_attention`/paused Radar excluded, `suspect` included), claim-before-run persistence BEFORE execution, consecutive `run_once()` after `sandbox_unavailable` AND after raised run exception NOT re-triggering the source (`C1`), locked source skipped without mutating `next_run_at`, `RunAlreadyInProgressError`/`SourceNotReadyError` skipped silently, concurrency cap `<= 2`, single run after long downtime (no catch-up burst), and clean `start()`/`close()`.
- [ ] **Step 2: Run pytest to verify RED** (`uv run pytest backend/tests/test_radar_scheduler.py -v`).
- [ ] **Step 3: Implement `backend/faren/radar/scheduler.py`**.
- [ ] **Step 4: Run verification** (`uv run ruff check . && uv run mypy --strict backend && uv run pytest backend/tests/test_radar_scheduler.py -v -rs`).
- [ ] **Step 5: Commit** (`feat(radar): implement claim-before-run asyncio RadarScheduler with lock skips and concurrency cap`).

*(Merge Track B into `m3/analyst-radar` cleanly and remove `../faren-m3-sched` before Task 6!)*

---

### Task 6: M3 REST API (`radars`, `briefs`, `alerts`, `feedback`, `schedule`), `202` Batch Radar Runner (`C4`), Lifespan Wiring (`C9`), Real Scheduler+Orchestrator Integration (`C10`) & OpenAPI/TS Codegen

**Files:**
- Modify: `backend/faren/api/dto.py`
- Create: `backend/faren/radar/batch_runner.py` (clean `RadarBatchService` managing `202` per-Radar in-flight guard, `409` on overlap/delete/edit, shared concurrency semaphore `<= 2`, skipping locked/`exploring`/`needs_attention` members, triggering single combined `AnalystService.run_radar_batch(...)`, clean `close()` on shutdown `C4`/`C9`!)
- Create: `backend/faren/api/radars_router.py`
- Modify: `backend/faren/api/sources_router.py` (`PATCH /api/sources/{id}/schedule` + extended `SourceSummaryDTO`/`SourceDetailDTO` fields)
- Modify: `backend/faren/api/sse.py` (`?radar_id=...` filtering)
- Modify: `backend/faren/api/app.py` (lifespan wiring: `enable_scheduler: bool = False`, startup `sweep_pending_briefs_on_startup()` + startup-only 90-day retention prune `n6`, `AnalystService`, `RadarBatchService`, `RadarScheduler`, `m1` `secrets=target_secrets` to orchestrator, strict shutdown order `C9`)
- Modify: `backend/faren/__main__.py` (pass `enable_scheduler=True` in CLI `run` command `C9`)
- Regenerate: `frontend/openapi.json`, `frontend/src/api/generated.ts`
- Test: `backend/tests/test_api_m3_radars_alerts_feedback.py` (new), `backend/tests/test_api_security.py`, `backend/tests/test_api_sse.py`, `backend/tests/test_openapi_export.py`

**Interfaces:**
- Produces REST routes (ALL `POST`/`PATCH`/`DELETE` guarded by `LocalhostGuardMiddleware`):
  - `GET /api/radars`, `POST /api/radars`, `GET /api/radars/{radar_id}`, `PATCH /api/radars/{radar_id}` (`409` if batch running), `DELETE /api/radars/{radar_id}` (`409` if batch running), `POST /api/radars/{radar_id}/run` → **`202`** `RadarBatchStartResponse` (`409` if already running `C4`)
  - `PATCH /api/sources/{source_id}/schedule` (`409` if target/old Radar has batch running)
  - `GET /api/briefs` (`?radar_id=`, `?source_id=`, `?limit=50`, `?cursor=`) → cursor-paginated `BriefsListResponse` (`D4`)
  - `GET /api/alerts` (`?radar_id=`, `?unread_only=`, `?limit=50`, `?cursor=`) → cursor-paginated `AlertsListResponse` (`unread_count`, `next_cursor`) (`D4`)
  - `POST /api/alerts/{alert_id}/read`, `POST /api/alerts/read-all`
  - `GET /api/feedback`, `POST /api/feedback` (`404` if record does not exist `D5`), `DELETE /api/feedback/{feedback_id}`

- [ ] **Step 1: Write failing tests** in `backend/tests/test_api_m3_radars_alerts_feedback.py`, `test_api_security.py`, `test_api_sse.py` covering:
  - Origin + JSON Content-Type write guard on EVERY new mutating route (`POST`/`PATCH`/`DELETE`).
  - Radar CRUD, `DELETE radar` detaching sources (`radar_id=NULL`) & cascading Radar briefs/alerts while preserving sources/records (`C2`), `409` on concurrent `POST /radars/{id}/run`, `DELETE`, and membership edit during active batch (`C4`), paused Radar allowing manual batch run (`C4`).
  - Real `SourceRunOrchestrator` + real `RadarScheduler` end-to-end integration test (`C10`): due source runs once on tick, advances `next_run_at`, skips second immediate tick, applies `fetch_error` backoff cleanly!
  - `GET /api/alerts` & `GET /api/briefs` cursor pagination (`D4`), `POST /api/feedback` returning `404` for nonexistent record (`D5`) & `200`/`204` upsert/delete, and SSE `?radar_id=...` filtering.
  - Startup sweep promoting an orphaned `pending` brief into `fallback_host` + Web alert (`C3`).
- [ ] **Step 2: Run pytest to verify RED**.
- [ ] **Step 3: Implement `batch_runner.py`, `dto.py`, `radars_router.py`, `sources_router.py`, `sse.py`, `app.py`, `__main__.py`, and regenerate OpenAPI & TypeScript types**.
- [ ] **Step 4: Run full backend + OpenAPI drift verification** (`uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend && uv run pytest -m "not docker and not llm_live" -rs && uv run python -m faren.api.export_openapi frontend/openapi.json && (cd frontend && npm run codegen) && git diff --exit-code frontend/openapi.json frontend/src/api/generated.ts`).
- [ ] **Step 5: Commit** (`feat(api): add M3 radars/briefs/alerts/feedback/schedule APIs, 202 batch runner, scheduler wiring, and OpenAPI types`).

---

### Task 7 [Track C — Parallel with Task 10a/10c]: Frontend M3 API Client, SSE `analyst.completed`, Companion Hooks (`D6`) & `M1b m1` Pagination Preservation

**Files:**
- Modify: `frontend/src/api/sourcesClient.ts` & `sourcesClient.test.ts`
- Modify: `frontend/src/api/sseClient.ts` & `sseClient.test.ts`
- Modify: `frontend/src/lib/recordView.ts` & `recordView.test.ts`
- Modify: `frontend/src/hooks/useSourceMonitor.ts` & `useSourceMonitor.test.ts` (`M1b m1` pagination preservation on SSE refresh!)
- Create: `frontend/src/hooks/useRadarsAndAlerts.ts` & `useRadarsAndAlerts.test.ts` (`D6`: dedicated clean companion hook managing Radars, Briefs, cursor-paginated Alerts, Feedback votes, and `analyst.completed` SSE refreshes!)

**Interfaces:**
- Produces typed client helpers: `fetchRadars`, `createRadar`, `fetchRadarDetail`, `updateRadar`, `deleteRadar`, `triggerRadarRun`, `updateSourceSchedule`, `fetchBriefs`, `fetchAlerts`, `markAlertRead`, `markAllAlertsRead`, `fetchFeedback`, `submitFeedback`, `deleteFeedback` (by `feedback_id`).
- Updates `parseSSEEvent` for `"analyst.completed"` and `"scheduled"` trigger.
- `useSourceMonitor` preserves loaded pagination window (`limit = Math.min(loadedCount, 200)`) on SSE refresh (`M1b m1`).
- `useRadarsAndAlerts` exposes `radars`, `selectedRadarId`, `radarDetail`, `sourceBriefs`, `alerts`, `alertsNextCursor`, `unreadAlertCount`, `feedbackByKey`, plus mutations and SSE invalidation handler.

- [ ] **Step 1: Write failing tests** across `sourcesClient.test.ts`, `sseClient.test.ts`, `recordView.test.ts`, `useSourceMonitor.test.ts` (explicitly asserting `M1b m1` pagination preservation when SSE fires while >50 records are loaded!), and `useRadarsAndAlerts.test.ts`.
- [ ] **Step 2: Run Vitest to verify RED**.
- [ ] **Step 3: Implement client, SSE, `recordView`, `useSourceMonitor`, and `useRadarsAndAlerts`**.
- [ ] **Step 4: Run `cd frontend && npm run typecheck && npm test`**.
- [ ] **Step 5: Commit** (`feat(ui): wire M3 client, analyst.completed SSE, useRadarsAndAlerts hook, and m1 pagination preservation`).

---

### Task 8 [Track C — Parallel with Task 10a/10c]: M3 UI Components (`BriefCard`, `FeedbackControls`, `AlertsPanel`, `ScheduleBar`, `RadarWorkspace`)

**Pre-Task Check (`n4` / `C10`):** Re-check `adb devices`; if a physical Android phone is attached, run `n4` hardware verification; if none is attached, proceed unblocked and keep `n4` open in `STATUS.md`.

**Files:**
- Modify: `frontend/src/components/Icons.tsx` (add quiet `BellIcon`, `RadarIcon`, `ThumbsUpIcon`, `ThumbsDownIcon`, `SparklesIcon`, `PauseIcon`, `PlayIcon`, all `aria-hidden="true"`)
- Create: `frontend/src/components/FeedbackControls.tsx`
- Create: `frontend/src/components/BriefCard.tsx`
- Create: `frontend/src/components/AlertsPanel.tsx`
- Create: `frontend/src/components/ScheduleBar.tsx`
- Create: `frontend/src/components/RadarWorkspace.tsx`
- Create: `frontend/src/components/M3Workspace.test.tsx` (new)

**Interfaces:**
- Produces all 5 focused M3 UI components following `docs/design/M3-radar-analyst.md` (strict Turkish `D1` copy, `Model özeti` / `Otomatik özet` / `Özet hazırlanıyor…` provenance `D2`, `Doğrulama k/2` probation tag `C8`, two-step Radar delete explaining exact cascade scope `D3`, cursor `Daha fazla yükle` in `AlertsPanel` `D4`, Set A tokens only, zero inline `style=`, `isSafeHttpUrl` on every link, explicit `id`/`name`/`htmlFor`, `>= 44px` controls).

- [ ] **Step 1: Write failing tests** in `frontend/src/components/M3Workspace.test.tsx`.
- [ ] **Step 2: Run Vitest to verify RED**.
- [ ] **Step 3: Implement Icons + all 5 M3 components**.
- [ ] **Step 4: Run `cd frontend && npm run typecheck && npm test`**.
- [ ] **Step 5: Commit** (`feat(ui): build BriefCard, FeedbackControls, AlertsPanel, ScheduleBar, and RadarWorkspace`).

---

### Task 9 [Track C]: Assemble M3 Shell, ChangeFeed Feedback, `App.tsx`, `app.css` & Full Integration Tests

**Files:**
- Modify: `frontend/src/components/AppShell.tsx` & `AppShell.test.tsx` (`Radarlar` sidebar section + `+ Radar ekle`, topbar `Uyarılar` button with unread badge, valid mobile ARIA switcher)
- Modify: `frontend/src/components/ChangeFeed.tsx` & `ChangeFeed.test.tsx` (attach `FeedbackControls` to non-incident/non-bulk change cards)
- Modify: `frontend/src/App.tsx` & `App.test.tsx` (wire Radar view, Create Radar view, Web Alerts view, `ScheduleBar`, `BriefCard`, `FeedbackControls`, full M3 end-to-end integration tests + static CSS/TSX hygiene audit!)
- Modify: `frontend/src/styles/app.css` (Set A Offset Stone/Night responsive styling for all M3 classes, zero hardcoded colors/fonts, `>= 44px`, `0` overflow at `360px`)

- [ ] **Step 1: Write failing integration tests** in `AppShell.test.tsx`, `ChangeFeed.test.tsx`, and `App.test.tsx` covering full M3 flow: create Radar → assign sources → toggle schedule → trigger Radar `202` batch → live `analyst.completed` SSE updates `BriefCard` (`Model özeti`) & unread `Uyarılar` badge → open `Uyarılar`, verify host-rendered links, paginate/mark read → submit `👍 İlgili` + note on brief & change card → toggle off via `DELETE /api/feedback/{feedback_id}` → confirm zero English jargon & `0` static CSS/TSX hygiene violations!
- [ ] **Step 2: Run Vitest to verify RED**.
- [ ] **Step 3: Implement assembly in `AppShell.tsx`, `ChangeFeed.tsx`, `App.tsx`, and `app.css`**.
- [ ] **Step 4: Run full frontend gates (`npm run typecheck && npm test && npm run build`)**.
- [ ] **Step 5: Commit** (`feat(ui): assemble M3 Radars, Analyst Briefs, Web Alerts, Schedule, and Feedback in App`).

---

### Task 10: L4 Multi-Source Radar/Analyst Tests (Fixture + Real Docker), Live OpenRouter `:free` Eval & Real-Browser Verification

**Files:**
- Create [Track D — Parallel Herdr Tab]: `backend/tests/test_l4_m3_radar_analyst.py` (`@pytest.mark.fixture` + `@pytest.mark.docker` full multi-source Radar + unchanged `$0.00` `ForbiddenLLM` + `v1 -> v2` Analyst wake-up + prompt-injection URL sanitization + host-verified links + `202` Radar batch + scheduler tick/backoff + `👍/👎` persistence!)
- Create [Track D — Parallel Herdr Tab]: `docs/evals/M3-live.md` + `docs/evals/M3-live.results.json` (L5-lite live OpenRouter `:free` M3 multi-source Analyst eval over real fixture server + real Docker sandbox, proving unchanged = `0` LLM under `ForbiddenLLM` and `v1 -> v2` change wakes real `:free` Analyst with host-verified links, zero secrets!)

**Verification Matrix:**
1. **L4 Multi-Source Radar & Analyst (`@pytest.mark.fixture` + `@pytest.mark.docker`):** Real TCP loopback servers, real SQLite WAL, real SSE, `ForbiddenLLM` proving `0` LLM on baseline & unchanged runs, changed run waking Analyst, verified record URLs, `fallback_host` resilience, scheduler tick + claim-before-run + backoff, feedback persistence.
2. **Real-Browser Verification (Brave CDP + Firefox 161 `tr-TR`, Light & Dark, Desktop `1440×900` & Mobile `360×800`):** Walk through Radar creation, schedule bar, live `v1 -> v2` run waking `Değişiklik Özeti` (`BriefCard`) + `Uyarılar` unread badge, `Web Uyarıları` view with verified links + `Okundu`, `👍 İlgili` + note persistence; verify `0` external requests, `0` console errors, `0` overflow at `360px`, all controls `>= 44px`, `0` English jargon; inspect all screenshots in `scratch/m3-verify/`.
3. **Final Gate Commands (ALL `0 skipped`):**
   ```bash
   uv run ruff check . && uv run ruff format --check . && uv run mypy --strict backend
   uv run pytest -m fixture -v -rs
   uv run pytest -m "not docker and not llm_live" -rs
   uv run pytest -m docker -v -rs
   uv run python -m faren.api.export_openapi frontend/openapi.json && (cd frontend && npm run codegen && npm run typecheck && npm test && npm run build) && git diff --exit-code frontend/openapi.json frontend/src/api/generated.ts
   ```
4. **Parallel Final Gate:** Fable 5.2 whole-branch final review + Opus 5.5 `impl-validator` + GitHub Actions CI 4/4 green (`l3-docker` included) → merge `--no-ff` to `main` → update `STATUS.md` & project notes.
