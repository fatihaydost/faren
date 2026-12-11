# M4a Implementation Plan — Self-Healing Core, Manual `rebaseline` & M3/M2c Hardening

- **Status:** Approved (Slice 1 `M4a-1` merged to `main` @ `4f6f8dd`; Slice 2 `M4a-2` Fable doc-diff gate `APPROVE` with `p1–p8` incorporated)
- **Worktree / Branch:** `~/Projects/faren-m4a2` (`m4a/self-healing-core`, branched from `main` @ `91a65db`)
- **Spec Reference:** `docs/spec/architecture.md` (`Approved v1.7`), `ADR-001` Amendment 1, `ADR-002` Amendment 1
- **Design Reference:** `docs/design/M4a-self-healing.md`
- **Scope Boundary (`m4`):**
  - M4 splits cleanly into **M4a** (Manual `rebaseline`, M3/M2c hardening, Health Canary, Patch-Based Repairer) and **M4b** (Acquisition Tiers: `tier="pdf"`, `faren-browser` Playwright container + Host SSRF Egress Proxy + `ADR-001` §6 seccomp probe + `update_fetch_plan` patch op).
  - To guarantee zero half-finished branches and small, independently reviewable PRs, **M4a executes in two clean, independently mergeable vertical slices:**
    - **Slice 1 (`M4a-1` — executed & merged immediately after Regate):** Manual `rebaseline` (full backend + OpenAPI/TS + Turkish UI + L4/Docker + Brave/Firefox) AND ALL 5 M3/M2c hardening fixes (`H5` + Fable `D5`/`m9`/`m10`).
    - **Slice 2 (`M4a-2` — executes cleanly atop Slice 1):** Migration `0006`, `HealthCanary` (`C1`, `C2`, `m2`, `m3`), `RepairerAgent` / `RepairerService` (`C3–C8`, `D2–D4`, `D6`, `m1`), Orchestrator/Batch/Scheduler integration, Turkish repair UI, L4/Docker & live OpenRouter `:free` eval.

---

## Locked Architectural Rulings (`C1–C9`, `D1–D6`, `m1–m10`)

### 1. Native Migration `0006_repair_attempts.sql` (`H1`, `C5`, `D6` — Slice 2)
- Zero `foreign_keys_off` table rebuild (`sources.health_state` CHECK in `0004` already allows `'healthy'`, `'suspect'`, `'confirmed_drift'`, `'repairing'`, `'probation'`, `'needs_attention'`).
- `CREATE TABLE repair_attempts`:
  - `attempt_id TEXT PRIMARY KEY`
  - `source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE`
  - `run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL`
  - `from_spec_version INTEGER NOT NULL CHECK (from_spec_version >= 1)`
  - `to_spec_version INTEGER CHECK (to_spec_version IS NULL OR to_spec_version > from_spec_version)`
  - `trigger_reason TEXT NOT NULL CHECK (trigger_reason IN ('extract_error', 'empty_drift', 'key_drift', 'manual'))`
  - `attempt_number INTEGER NOT NULL CHECK (attempt_number BETWEEN 1 AND 2)`
  - `status TEXT NOT NULL CHECK (status IN ('running', 'succeeded', 'failed', 'rejected_shadow', 'exhausted'))`
  - `patch_ops_json TEXT`
  - `shadow_overlap_score REAL CHECK (shadow_overlap_score IS NULL OR (shadow_overlap_score >= 0.0 AND shadow_overlap_score <= 1.0))`
  - `shadow_fill_rate REAL CHECK (shadow_fill_rate IS NULL OR (shadow_fill_rate >= 0.0 AND shadow_fill_rate <= 1.0))`
  - `shadow_record_count INTEGER CHECK (shadow_record_count IS NULL OR shadow_record_count >= 0)`
  - `model TEXT` (`D6`: winning/last model name for eval & DTO)
  - `detail TEXT` (`D6`: structured diagnostic / failure reason)
  - `llm_calls INTEGER NOT NULL DEFAULT 0 CHECK (llm_calls >= 0)`
  - `total_tokens INTEGER NOT NULL DEFAULT 0 CHECK (total_tokens >= 0)`
  - `duration_ms REAL CHECK (duration_ms IS NULL OR duration_ms >= 0)`
  - `started_at TEXT NOT NULL`, `finished_at TEXT`
- Indexes:
  - `idx_repair_attempts_source_started ON repair_attempts (source_id, started_at DESC)`
  - **`ux_repair_attempts_single_running ON repair_attempts (source_id) WHERE status = 'running'`** (`C5`: DB-level guarantee of max 1 running repair per source!)
- `CREATE TABLE health_canary_checks` (for `C2` daily cap & DOM-fingerprint cache without bloating `runs`):
  - `check_id TEXT PRIMARY KEY`, `source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE`, `spec_version INTEGER NOT NULL CHECK (spec_version >= 1)`, `dom_fingerprint TEXT NOT NULL`, `outcome TEXT NOT NULL CHECK (outcome IN ('confirmed_drift', 'empty_ok', 'count_ok', 'inconclusive'))`, `extracted_count INTEGER NOT NULL CHECK (extracted_count >= 0)`, `estimated_count INTEGER`, `llm_calls INTEGER NOT NULL DEFAULT 0`, `total_tokens INTEGER NOT NULL DEFAULT 0`, `checked_at TEXT NOT NULL`
  - Index: `idx_health_canary_source_day ON health_canary_checks (source_id, checked_at DESC)`
- `ALTER TABLE sources ADD COLUMN repair_attempts_for_incident INTEGER NOT NULL DEFAULT 0 CHECK (repair_attempts_for_incident >= 0)` (native `ADD COLUMN`).
- Scheduler & Batch eligibility (`C6`):
  - `SourceRepository.list_due_for_schedule` AND `SourceRepository.claim_scheduled_run` exclude `health_state IN ('needs_attention', 'confirmed_drift', 'repairing')` (keep `'healthy'`, `'suspect'`, and `'probation'` eligible so post-repair `probation` sources run live on schedule!).
  - `RadarBatchService._is_member_eligible` excludes `health_state IN ('needs_attention', 'confirmed_drift', 'repairing')`, and both `RadarScheduler._clean_skip_exception_types()` and `RadarBatchService` treat `SourceRepairInProgressError` as a clean `DEBUG`-only skip!

### 2. Health Canary Decision Rule (`H2`, `C1`, `C2`, `C8`, `m2`, `m3` — Slice 2)
- **Trigger eligibility (`m3`):** Runs ONLY when ALL hold:
  1. `health_canary is not None` (only wired when `llm is not None`; see `C8`),
  2. `source.extractor_kind == "code"` (never `BuiltinExtractorRef`),
  3. `source.baseline_established == True` (first-run with no baseline goes straight to M1 `suspect` per spec §3.6 `m3`),
  4. HTTP fetch succeeded and extractor exited `0` with low/zero-record anomaly (`record_count == 0` when `can_be_empty=False`, or below `min_records` / `max_drop_ratio` drop threshold). Never runs on `fetch_error` or `sandbox_unavailable`.
  5. **Per-run `<= 1` LLM call cap (`m3`):** If a probation run hits low/zero-record anomaly, Health Canary runs (and Probation Canary does NOT run on the quarantined anomaly), preserving `<= 1` LLM call per run.
- **Anti-loop cache & daily cap (`C2`, `n5`):**
  - Compute SHA-256 `dom_fingerprint` of the normalized cleaned primary DOM text (via `asyncio.to_thread`!).
  - If an `empty_ok` or `count_ok` verdict was already cached for `(source_id, spec_version, dom_fingerprint)` within the last 24h -> reuse cached outcome with **`0` LLM calls** (without inserting a duplicate row).
  - Hard daily cap: max **`3` Health Canary LLM calls per source per UTC day** (`health_canary_checks` count where `llm_calls > 0`). Once reached, skip LLM without inserting a row, and check the source's most recent `health_canary_checks` row for `(source_id, spec_version)` on the **same UTC day** (`n5`):
    - If `extracted == 0` and latest same-day verdict was `empty_ok` (with `extracted_count == 0`) → reuse **`empty_ok`** with `0` LLM calls!
    - If `extracted > 0` and latest same-day verdict was `count_ok` (with `prev = latest.extracted_count > 0` and exact `±20%` match `abs(extracted - prev) * 5 <= prev`) → reuse **`count_ok`** with `0` LLM calls!
    - Otherwise (no positive same-day verdict, or count class mismatch) → return **`inconclusive`** (M1 `suspect` + `N=3` escalation).
- **Structured verdict & grounding (`C1`, `m2`):**
  - Single call `LLMRouter.complete_structured(role="canary", budget_key=f"source:{source_id}", call_deadline_s=30.0)` returning `HealthCanaryVerdict` (`extra="forbid"`): `items_present: bool`, `estimated_item_count: int >= 0`, `sample_evidence: list[str]`, `reason: str`.
  - Grounding (`m2`): Count distinct non-trivial (`>= 4` chars after NFC/whitespace normalization) `sample_evidence` strings present in the normalized cleaned DOM text. Require **`>= min(3, estimated_item_count)`** grounded distinct evidence strings whenever `items_present=True` and `estimated_item_count >= 1`; otherwise resolve as **`inconclusive`**.
- **Four-way decision rule (`C1`, `C2`):**
  1. `extracted == 0` and `items_present=True` and `estimated >= 1` (grounded) -> **`confirmed_drift`**!
  2. `extracted > 0` and `items_present=True` and `estimated >= max(min_records, extracted * 2)` (grounded — clear extractor partial breakage) -> **`confirmed_drift`**!
  3. `extracted > 0` and (`not items_present` or `estimated < max(min_records, extracted * 2)`) -> **`count_ok`** (genuine drop on site, e.g. 100 -> 10): apply diff normally (respecting `source.notify_on_gone`), transition `health_state -> "healthy"`, reset `consecutive_suspect_runs = 0` and `repair_attempts_for_incident = 0`!
  4. `extracted == 0` and (`not items_present` or `estimated == 0`) -> **`empty_ok`** (`C2` resolved!): page is genuinely empty today — **apply the diff** (marking vanished active records `gone`, emitting `gone` events ONLY if `source.notify_on_gone == True`, so `is_stale` accurately clears with zero stale ghosts!), transition `health_state -> "healthy"`, reset `consecutive_suspect_runs = 0` and `repair_attempts_for_incident = 0`, and cache `empty_ok` for `dom_fingerprint` so subsequent ticks while empty cost **`0` LLM**!
  5. LLM unconfigured / `LLMRouterError` / timeout / ungrounded -> **`inconclusive`** (M1 `suspect` + `N=3` escalation). **`AssertionError` (`ForbiddenLLM`) ALWAYS re-raised!**

### 3. Bounded Patch-Based `RepairerAgent` & `RepairerService` (`H3`, `C3–C8`, `D2–D4`, `D6`, `m1`, `m5` — Slice 2)
- **Strict boundaries:**
  - Refuses `BuiltinExtractorRef` (`400` on manual API; no-op without LLM on automatic trigger).
  - Enforces **Schema & Key Lock** structurally via `apply_source_spec_patch` (`SourceSpecPatch` contains ONLY `PatchExtractorBlocksOp`, `ReplaceExtractorCodeOp`, `AddLearningOp`, `RetireLearningOp`; `RecordSchema` and `record_key` are immutable; `author="repair"` per `SpecAuthor` `D6`!).
  - Attempt 1 defaults strictly to `patch_extractor_blocks` (`ReplaceExtractorCodeOp` rejected on Attempt 1 unless `patch_extractor_blocks` already failed on an earlier turn in Attempt 1; unlocked freely on Attempt 2 per `ADR-002`).
  - Per-attempt caps: `6` turns, `60,000` tokens, `120s` wall-clock deadline; per-job (up to 2 attempts) wall-clock cap **`240s`** (`D4`); DOM cleaning strictly off-loop via `asyncio.to_thread` (`D4`).
  - **Global concurrency cap (`D4`):** Single shared `asyncio.Semaphore(1)` inside `RepairerService` so N simultaneously broken sources repair sequentially (no N × 120k token burst!), and Replay Shadow Runs execute under the app's shared `SandboxRunner` semaphore.
  - **Pinning broken snapshot (`D3`, `n9`):** `SnapshotStore` exposes thread-safe, reference-counted in-memory ephemeral pins (`add_ephemeral_pin(bundle_id)`, `remove_ephemeral_pin(bundle_id)`, `ephemeral_pinned_bundle_ids() -> frozenset[str]`, and `pin_bundle(bundle_id)` context manager, guarded by `threading.Lock`). `SnapshotStore.prune_source_db`, `SnapshotStore.cleanup_pruned_and_orphan_files`, `SnapshotStore.prune_source`, AND `SourceRunOrchestrator._best_effort_prune` unconditionally union `ephemeral_pinned_bundle_ids()` into `effective_protected` / `remaining_bundle_ids` so neither DB rows nor on-disk files can be pruned while pinned! Before calling `_best_effort_prune` or launching async repair (both automatic orchestrator dispatch and manual `POST /api/sources/{id}/repair`), the caller synchronously pins `broken_bundle_id` (and `last_healthy_bundle_id` if present), handing ownership of the pin to the repair task so `finally` (or spawn-failure error path) releases it cleanly.
- **Budget & Reset Lifecycle (`C3`, `C4`, `n6`):**
  - Max **2 repair attempts per incident** (`sources.repair_attempts_for_incident < 2`) AND hard **daily cap of 2 repair incidents (`<= 4` attempts) per source per UTC day** (`repair_attempts` count for UTC day!).
  - **Exhausted-incident short-circuit (`n6`):** When a `code` source with self-healing enabled hits a hard extraction error, `key_drift`, or Health Canary `confirmed_drift` while `repair_attempts_for_incident >= 2` OR UTC daily repair attempts `>= 4`, do **NOT** enter `confirmed_drift`/`repairing`; transition directly to `needs_attention` with `<= 1` `ChangeEvent(kind="incident", quarantined=True)` (prevents post-repair broken `probation` runs from looping!).
  - **`repair_attempts_for_incident` resets ONLY on:** (a) first genuinely healthy live run (`status == "ok"`, `health_state -> "healthy"`), (b) `empty_ok` / `count_ok` healthy run, (c) manual `rebaseline`, (d) user `approve_session` (Explore approval), or (e) explicit manual `POST /api/sources/{id}/repair` (`C4`: starts a fresh incident resetting `repair_attempts_for_incident = 0`, still subject to the UTC daily cap `4` -> `409` if daily cap reached!). **NEVER reset at repair commit (`C3`)!**
- **Strict Lifespan Shutdown Order (`C9`, `n7`):**
  - `RadarScheduler` → `RadarBatchService` + `AnalystService` + `RepairerService` → `ExploreService` → `EventBus` → `SandboxRunner` → LLM transport → `Database` (preserving and re-raising any background `AssertionError` / `ForbiddenLLM` after cleanup completes!).
  - Note: `RepairerService.close()` cancels active/queued repair tasks cleanly, awaits cancellation within a bounded deadline, marks any in-flight `repair_attempts(status='running')` row `status='failed'` (`detail='interrupted_by_shutdown'`) and resets `sources.health_state` from `'confirmed_drift'`/`'repairing'` to `'needs_attention'` BEFORE `Database` closes, unpins ephemeral snapshots, and propagates `AssertionError`.
- **Replay Shadow Run & Anti-Memorization Gate (`D2`, `D3`, `p1`, `p2`, `p3`):**
  1. `validate_extractor_ast` + AST literal-memorization gate (`memorization.py` with `W3` `[::-1]` folding AND **`D2`/`p1` repair mode**: check ALL `record_key` values regardless of length, using **exact normalized literal equality** for short keys `< 8` chars so numeric/short IDs like `"1"`, `"12"`, `"A7"` NEVER false-reject inside CSS selectors like `"col-12"` or `"h2"`, while keeping substring containment for values `>= 8` chars! Prior `record_key` values are NEVER included in the Repairer prompt — return only numeric `overlap_score` + pass/fail).
  2. Shadow run on `broken_bundle` inside configured `SandboxRunner` (never host `exec()`): exit `0`, valid `RecordSchema`, `>= min_records` (or `>= 1`), required-field fill rate **`>= 0.8`**, AND **improvement gate (`p2`)**: when triggered by `empty_drift` (including partial low-record breakage where `broken_extracted_count > 0`) or `extract_error`, require `shadow_record_count > broken_extracted_count` (and on partial breakage where `broken_extracted_count > 0`, require `shadow_record_count >= max(min_records, broken_extracted_count * 2)` so a no-op patch that reproduces the same partial failure cannot pass shadow!).
  3. **`min_key_overlap >= 0.6` gate (`D3`, `p2`, `p3`):**
     - **Formal overlap definition (`p2`):** `overlap_score = len(shadow_keys & healthy_active_keys) / len(healthy_active_keys)` (defined whenever `len(healthy_active_keys) >= 2`).
     - On `key_drift`: shadow output on `broken_bundle` MUST achieve `overlap_score >= 0.6` against last healthy active record keys.
     - On `extract_error` / `empty_drift` / `manual` (`p3`): if `len(active_records) >= 2`, first check compatibility of the last healthy snapshot on disk (**defined formally (`D3`) as:** running candidate code on the last healthy snapshot exits `0` and produces `>= min_records` valid records). If compatible, require `overlap_score >= 0.6` against active record keys on that last healthy snapshot; if the last healthy snapshot is pruned/incompatible (DOM changed completely), check `overlap_score >= 0.6` against active records on `broken_bundle` (accepting that genuinely rotated sliding-window feeds after long downtime legitimately fail overlap and land in `needs_attention` for user review / `rebaseline` per `D3`!).
- **Lockless-Window Race Guards & State Transitions (`C5`, `C7`, `m1`, `m5`, `p3`, `p5`, `p6`):**
  - `confirmed_drift` AND `repairing` reject `/run`, `/replay`, `/rebaseline`, and `/re-explore` with **`409 Conflict`** checked INSIDE the DB transaction AFTER acquiring `source_lock` (`C5(d)`).
  - Unified queue → claim flow (`C5(a)(b)`, `p3`): BOTH automatic triggers (orchestrator) AND manual `POST /api/sources/{id}/repair` (which accepts `needs_attention` or `suspect`, resets `repair_attempts_for_incident = 0`, and commits `health_state = 'confirmed_drift'` under `source_lock`) enqueue into `RepairerService`. Inside `RepairerService`, the conditional atomic claim ALWAYS starts from `health_state == 'confirmed_drift'` (for Attempt 1) or `'repairing'` (for Attempt 2 inside the same job), verifies no existing `repair_attempts(status='running')` (enforced by partial unique index `ux_repair_attempts_single_running`), increments `repair_attempts_for_incident`, sets `health_state = 'repairing'`, and inserts `repair_attempts(status='running')`.
  - Shared lock registry (`p5`): break the `RepairerService <-> SourceRunOrchestrator` lock ownership cycle via a tiny shared `SourceLockRegistry` (injected into both services during `create_app` lifespan so lifespan setup order is strictly acyclic: `SourceLockRegistry` → `RepairerService` → `SourceRunOrchestrator`).
  - Sanitized `detail` fields (`p6`): `repair.completed` SSE payload `detail` and `RepairAttemptSummaryDTO.detail` are single-line, secret-redacted, host-path-stripped strings (matching orchestrator `_format_exception_message`), NEVER rendered raw in the Turkish UI (`D1`). `patch_ops_json` is never exposed on DTOs.
  - Final commit (`C5(c)`, `C7`): acquires `source_lock` briefly, verifies row still exists (silently aborts if deleted!), verifies `health_state == 'repairing'`, `active_spec_version == from_spec_version`, `graduation_state != 'exploring'`, and `repair_attempts.status == 'running'`; inserts immutable `SourceSpec vN+1` (`author='repair'`, `parent_version=vN`), sets `active_spec_version = vN+1`, **`graduation_state = 'probation'`**, `probation_verified_runs = 0`, **`health_state = 'probation'`** (`C7`: keeps `is_stale=True` until the first successful live run with `vN+1` validates live data and transitions `health_state -> 'healthy'` under normal quarantine rules!), marks `repair_attempts.status = 'succeeded'`, and publishes post-commit SSE (`graduation.changed`, `health.changed`).
  - Exhaustion / failure: marks `repair_attempts.status = 'exhausted' | 'failed'`, transitions `health_state -> 'needs_attention'`, emits `<= 1` `ChangeEvent(kind='incident', quarantined=True)`, preserves last healthy records with stale badge, publishes `health.changed` (`m5`: banner-only by design; Analyst stays strictly change-triggered).
  - `compute_next_health` (`C5(e)`): explicitly defines transitions from `current_state IN ('confirmed_drift', 'repairing', 'probation')` (e.g. `healthy_run` from `probation` -> `healthy` & resets counters; `confirmed_drift`/`repairing` cannot accidentally regress to `suspect`).
  - **Startup sweep (`m1`):** On startup (0 LLM calls), marks orphaned `repair_attempts(status='running')` -> `status='failed'` with `detail='interrupted_by_shutdown'`, and resets stuck `sources(health_state IN ('confirmed_drift', 'repairing'))` -> `'needs_attention'` (chosen over silent auto-requeue so a crash-looping site/OOM cannot re-trigger infinite repairs on every restart; user sees calm banner and can click `"Otomatik onarımı dene"`). Shutdown cancels active repair task cleanly, marks its `running` row `failed` before DB close, and NEVER swallows `AssertionError` (`ForbiddenLLM`).
- **LLM Wiring & Existing M1 Test Policy (`C8`):**
  - `create_app(..., llm=None)`: `health_canary=None`, `repair_service=None` -> M1 `suspect` + `N=3` escalation (sources never stick in `confirmed_drift`).
  - `create_app(..., llm=ForbiddenLLM())`: **preserves** `ForbiddenLLM` on `HealthCanary` and `RepairerService` (proving baseline/unchanged/scripted runs make `0` LLM calls!), with explicit `enable_self_healing: bool | None = None` override (`None` = auto when `llm is not None`) so ONLY the 2 existing M1 L4 layout-break/key-drift tests in `backend/tests/test_l4_fixture_pipeline.py` (`test_l4_key_drift_quarantine_incident_and_recovery_to_healthy` and `test_l4_v3_empty_and_v3_layout_three_suspect_escalation_and_recovery`) pass `enable_self_healing=False` to preserve M1 `suspect` regression coverage while all other L4 tests keep full `ForbiddenLLM` protection!

### 4. Manual `rebaseline` (`H4`, `C9`, `D1`, `m8` — **Slice 1**)
- Route: `POST /api/sources/{source_id}/rebaseline` (guarded by `LocalhostGuardMiddleware`: Origin + `Content-Type: application/json`).
- Request DTO `SourceRebaselineRequest` (`extra="forbid"`): `confirm: Literal[True]` (`confirm=False` or missing -> `422`).
- Response DTO `SourceRebaselineResponse`: `source: SourceDetailDTO`, `run_id: str`, `archived_count: int`, `new_baseline_count: int`.
- Execution under `source_lock`:
  - Inside tx check: `404` if source missing; `409` if `graduation_state == "exploring"`, `active_spec_version is None`, `health_state in ("confirmed_drift", "repairing")`, or run/repair already active.
  - Fetch fresh live snapshot via `Fetcher` under SSRF guard (`502 Bad Gateway` on `FetchError` — **zero DB mutation, no broken `runs` row, existing records untouched!**).
  - Execute active `SourceSpec` inside configured `SandboxRunner` (`503 Service Unavailable` on `SandboxConfigurationError` / `sandbox_unavailable`; `422 Unprocessable Entity` on `extractor_error`, `validation_error`, `< min_records` [or `== 0` when `can_be_empty=False`], or required-field fill rate `< expectations.min_fill_rate` [`D1`] — **churn & key_drift gates intentionally bypassed**, zero DB mutation on failure!).
  - Single atomic SQLite commit (`n1`, `n2`):
    1. Marks all prior `status='active'` records whose key is NOT in the new baseline as `status='gone'` and deletes ONLY feedback rows belonging to those archived keys via new key-scoped `FeedbackRepository.delete_for_source_keys(conn, source_id, archived_keys)` (`n1`, preserving feedback on keys that survive rebaseline!). For records whose key STILL exists in the new baseline, updates `data_json` and `last_seen=now` while preserving original `first_seen` (`D1`); brand-new keys get `first_seen=now, last_seen=now`.
    2. Persists the fetched snapshot bundle cleanly (`snapshots` row + files) and updates `sources.last_healthy_bundle_id` (`n2`); on ANY fetch/sandbox/validation failure prior to commit, removes any temporary snapshot directory so zero orphan files or DB rows remain (`n2`).
    3. Inserts `runs(status='ok', records_extracted=len(new_records), changes_detected=0, llm_calls=0, total_tokens=0)`.
    4. Inserts single non-actionable audit `ChangeEvent(kind='incident', record_key=None, quarantined=False, after={'reason': 'manual_rebaseline', 'archived_count': archived_count, 'new_baseline_count': len(new_records)})` — **`0` Analyst LLM calls (`ForbiddenLLM` safe!)**.
    5. Updates `sources`: `baseline_established=True`, `health_state='healthy'`, `consecutive_suspect_runs=0`, `consecutive_fetch_errors=0`, `last_run_at=now`, `last_healthy_at=now`, `last_healthy_bundle_id=bundle_id`, recomputes `next_run_at` if `schedule_enabled=True` (`C1`/`n1`).
    6. Publishes post-commit SSE (`health.changed` if changed + `run.finished` with dynamic `source.radar_id`).
- Frontend `C9` rule (Slice 1):
  - `recordView.ts` (`getLatestActiveIncident` / `deriveSourceOperationalState`): explicitly ignores `ChangeEvent` where `kind === "incident"` AND `after?.reason === "manual_rebaseline"` so a freshly rebaselined source IMMEDIATELY renders as `healthy` (never flashes red incident banner!).
  - `ChangeFeed.tsx`: renders `reason === "manual_rebaseline"` as a calm neutral info card (`"Başlangıç listesi yenilendi"` showing archived/new counts, zero `FeedbackControls`).

### 5. M3 / M2c Hardening Fixes (`H5`, `D5`, `m9`, `m10` — **Slice 1**)
1. **M3 `m1` / `W4` (`backend/faren/agent/analyst.py`):**
   - Wrap the post-LLM alert rendering + commit section of `finalize_pending_brief` inside the non-`AssertionError` recovery handler so a transient post-LLM runtime error falls back cleanly (never silently leaves a brief stuck `pending` on recoverable errors, while still re-raising `AssertionError`).
   - Isolate per-row exceptions inside `sweep_pending_briefs_on_startup` (catch non-`AssertionError` per brief ID, log with `redact_secrets`, and continue sweeping remaining rows so one corrupt row never blocks FastAPI startup!).
2. **M3 `m4` (`D5` Fable ruling — `backend/faren/notify/templates.py`, `backend/faren/radar/models.py`):**
   - Add helper `is_safe_clickable_http_url(value: str) -> bool` (in `faren/urls.py` alongside `is_valid_http_url`) that calls `is_valid_http_url(value)` AND rejects userinfo (`parsed.username is not None or parsed.password is not None or "@" in parsed.netloc`).
   - Use `is_safe_clickable_http_url` strictly at the **link-resolution & alert/item-score layer** (`extract_verified_record_url`, `AlertLink`, `ItemScore`) — leaving `is_valid_http_url` in `records/models.py` untouched so a scraped page containing one `http://user:pass@host` field never triggers false `validation_error` -> `confirmed_drift` (`D5`)!
3. **M2c `m6` (`m10` Fable ruling — `backend/faren/agent/dom_inspector.py`, `backend/faren/agent/explorer.py`):**
   - Add `ParsedDomCache` / cached cleaned BeautifulSoup tree scoped strictly to a single Explorer (or Repairer) session (`dict[str, _CachedDom]` keyed by `(doc_path, sha256)` with `max_entries = 4` bounded memory cap, explicitly cleared in `finally` at session end!), avoiding repeated 2–4s BeautifulSoup parses on `>1 MB` pages during multi-turn `inspect` calls.
4. **M2c `m11` (`backend/faren/agent/expectations.py`):**
   - In `clamp_explorer_expectations`, cap Explorer-proposed `min_records` to `<= max(1, sample_count // 2)` (when `sample_count >= 2` and `not can_be_empty`) so Explorer never locks `min_records == sample_count` and causes false drift on a 1-item dip!
5. **Opus `W3` (`m9` Fable ruling — `backend/faren/agent/memorization.py`):**
   - Fold simple reversed-slice string/bytes literals (`expr[::-1]` where `lower is None, upper is None, step == -1`) in the AST folder so reversed-literal memorization cheats are caught immediately; document explicitly in module docstring that probation's 2nd distinct-snapshot check remains the primary defense against dynamic runtime transforms (`join`, `chr`, `base64`).

---

## Execution Plan — Slice 1 (`M4a-1`: Manual `rebaseline` + M3/M2c Hardening)

### Wave 1 (Parallel — Zero File Overlap)

#### Task S1-A [`faren-m4a`]: Manual `rebaseline` Backend + REST API + OpenAPI/TS Codegen (`H4`, `D1`)
- **Files:**
  - Modify: `backend/faren/storage/repositories.py` (`FeedbackRepository.delete_for_source_keys` per `n1`)
  - Modify: `backend/faren/sources/orchestrator.py` (`rebaseline_source(source_id)` under `source_lock` with full `D1` schema/fill-rate/min_records validation, atomic swap, snapshot persistence + `last_healthy_bundle_id` + zero-orphan failure cleanup `n2`, `0` LLM, `FeedbackRepository.delete_for_source_keys`, `manual_rebaseline` audit event, SSE publish)
  - Modify: `backend/faren/api/dto.py` (`SourceRebaselineRequest`, `SourceRebaselineResponse`)
  - Modify: `backend/faren/api/sources_router.py` (`POST /api/sources/{source_id}/rebaseline` + `404`/`409`/`422`/`502`/`503` error mapping)
  - Modify: `backend/faren/api/app.py` (register new DTOs in `_API_DTO_MODELS`)
  - Regenerate: `frontend/openapi.json`, `frontend/src/api/generated.ts`
  - Create/Modify: `backend/tests/test_api_m4a_rebaseline.py`, `backend/tests/test_api_security.py`, `backend/tests/test_openapi_export.py`
- **Mandatory TDD tests (`m7`):**
  1. `test_rebaseline_recovers_key_drift_with_zero_llm_archives_old_preserves_matching_first_seen_and_clears_feedback` (under `ForbiddenLLM`!)
  2. `test_rebaseline_failure_leaves_existing_records_and_health_untouched` (covers `fetch_error -> 502`, `sandbox_unavailable -> 503`, `min_records/fill_rate/schema fail -> 422`!)
  3. `test_rebaseline_guards_confirm_required_422_exploring_409_missing_404_and_origin_content_type`
  4. `test_rebaseline_updates_next_run_at_when_scheduled_and_publishes_sse_after_commit`

#### Task S1-B [Parallel Herdr Tab `faren-m4a-hardening`]: All 5 M3/M2c Hardening Fixes (`H5`, `D5`, `m9`, `m10`)
- **Files (100% disjoint from Task S1-A!):**
  - Modify: `backend/faren/urls.py` (`is_safe_clickable_http_url`)
  - Modify: `backend/faren/notify/templates.py` & `backend/faren/radar/models.py` (`D5` userinfo rejection at link layer only)
  - Modify: `backend/faren/agent/analyst.py` (`m1`/`W4` post-LLM recovery + per-row isolated startup sweep)
  - Modify: `backend/faren/agent/dom_inspector.py` & `backend/faren/agent/explorer.py` (`m6`/`m10` bounded session DOM cache cleared in `finally`)
  - Modify: `backend/faren/agent/expectations.py` (`m11` `min_records <= max(1, sample_count // 2)`)
  - Modify: `backend/faren/agent/memorization.py` (`W3`/`m9` `[::-1]` slice folding)
  - Modify: `backend/tests/test_notify_templates_and_events.py`, `backend/tests/test_agent_analyst.py`, `backend/tests/test_agent_explorer.py`, `backend/tests/test_agent_dom_and_expectations.py`
- **Mandatory TDD tests (`m7`):**
  1. `test_userinfo_url_rejected_in_alert_links_and_item_scores_but_allowed_in_record_validation` (`D5`)
  2. `test_analyst_startup_sweep_isolates_corrupt_row_and_post_llm_error_recovers_while_propagating_assertion_error` (`m1`/`W4`)
  3. `test_dom_inspector_session_cache_avoids_reparsing_and_clears_on_close` (`m6`/`m10`)
  4. `test_clamp_explorer_expectations_caps_min_records_at_half_sample` (`m11`)
  5. `test_memorization_gate_catches_reversed_slice_literals` (`W3`)

*(Merge Track B into `m4a/self-healing` and remove temporary worktree!)*

### Wave 2 (`faren-m4a`): Task S1-C — Turkish `rebaseline` UI (`C9`, `m8`) + L4 Fixture/Docker + Real-Browser Verification
- **Files:**
  - Modify: `frontend/src/lib/format.ts` & `format.test.ts` (`n4`: reject userinfo in `isSafeHttpUrl` matching backend `is_safe_clickable_http_url`)
  - Modify: `frontend/src/api/sourcesClient.ts` & `sourcesClient.test.ts` (`rebaselineSource`)
  - Modify: `frontend/src/lib/recordView.ts` & `recordView.test.ts` (exclude `reason === "manual_rebaseline"` from active incident derivation `C9`; add rebaseline error mappings in `localizeApiErrorDetailTr`)
  - Modify: `frontend/src/hooks/useSourceMonitor.ts` & `useSourceMonitor.test.ts` (`rebaselineAction`)
  - Modify: `frontend/src/components/StateBanner.tsx` & `StateBanner.test.tsx` (two-step `"Güncel listeyi yeni başlangıç noktası yap"` confirmation on `key_drift` `m8`)
  - Modify: `frontend/src/components/ChangeFeed.tsx` & `ChangeFeed.test.tsx` (calm `"Başlangıç listesi yenilendi"` info card for `manual_rebaseline`, zero `FeedbackControls` `C9`)
  - Modify: `frontend/src/App.tsx` & `App.test.tsx`, `frontend/src/styles/app.css`
  - Modify: `backend/tests/test_l4_fixture_pipeline.py` (add L4 `v1 -> v3_keydrift -> POST /rebaseline -> healthy` zero-LLM round-trip test!)
- **Final Verification Gates (ALL `0 skipped`):**
  - `ruff`, `mypy --strict`, `pytest -m fixture`, `pytest -m "not docker and not llm_live"`, `pytest -m docker`, OpenAPI/TS zero-drift, `npm run typecheck && npm test && npm run build`.
  - Real-browser verification (Brave CDP Light/Dark Desktop `1440×900` & Mobile `360×800` + Firefox 161 `tr-TR` showing `key_drift` -> two-step confirm -> `healthy` + calm `ChangeFeed` `Başlangıç listesi yenilendi` card, `0` console errors, `0` external requests, `0` overflow, `>= 44px`).
  - Parallel **Fable 5.2 final review + Opus 5.5 `impl-validator` + GitHub Actions CI 4/4 (`l3-docker` included)** -> `--no-ff` merge to `main` -> update `STATUS.md` & `local project notes`!

---

## Execution Plan — Slice 2 (`M4a-2`: Health Canary & Patch-Based Self-Healing Core)

### Pre-Execution Rulings Incorporated (`n5–n9`, `M4a-1 m1/m2/W3/W5`)
- **`n5`:** Daily Health Canary cap (`3`/UTC day) reuses the source's most recent same-UTC-day `empty_ok` (when `extracted == 0`) or `count_ok` (when `extracted > 0` and exact `±20%` `abs(extracted - prev) * 5 <= prev`) with `0` LLM calls and `0` inserted rows; otherwise falls back to `inconclusive` (M1 `suspect`).
- **`n6`:** When `repair_attempts_for_incident >= 2` or UTC daily repair attempts `>= 4`, new hard extraction errors / `key_drift` / `confirmed_drift` short-circuit directly to `needs_attention` (`<= 1` incident event) without re-entering `confirmed_drift`/`repairing`.
- **`n7`:** Explicit `C9` lifespan shutdown order restored: `RadarScheduler` → `RadarBatchService` + `AnalystService` + `RepairerService` → `ExploreService` → `EventBus` → `SandboxRunner` → LLM transport → `Database` (re-raising any `AssertionError`).
- **`n8`:** `docs/spec/architecture.md` updated to `Approved v1.7` covering `empty_ok` diff application, `count_ok`, post-repair `health_state='probation'`, daily Canary/Repair caps, `repair.started`/`repair.completed` SSE events, `0006_repair_attempts.sql`, and deferral of `update_fetch_plan` to M4b.
- **`M4a-1 m1`:** In `dom_inspector.py` (`_sync_inspect_snapshot`), store the finished cleaned BeautifulSoup tree into `DomParseCache` **before** checking `_check_cancelled` so a >2s initial parse still populates the cache for subsequent `inspect` calls in the same session.
- **`M4a-1 m2` / `Opus W3`:** Narrow `localizeApiErrorDetailTr` in `frontend/src/lib/recordView.ts` so rebaseline-only `502`, `confirmed_drift|repairing`, and rebaseline validation regexes live strictly inside `formatRebaselineErrorMessage`; widen `/run (?:is )?already in progress/i`; add explicit Turkish localization for M4a-2 `/repair` and `/run` `400`/`409`/`503` responses.
- **`M4a-1 Opus W5`:** Include a real-Docker manual `rebaseline` round-trip test alongside the real-Docker `v1 -> v3_redesign` self-healing and `v3_layout` exhaustion tests.

### Manual Repair REST & SSE Contracts (Slice 2)
- **Route:** `POST /api/sources/{source_id}/repair` (`202 Accepted`, guarded by `LocalhostGuardMiddleware`: allowlisted `Origin` + `Content-Type: application/json`, body `{}` validated by `SourceRepairTriggerRequest` `extra="forbid"`).
- **Response DTO `SourceRepairStartResponse`:** `source_id`, `health_state` (`"confirmed_drift"`), `from_spec_version`, `broken_bundle_id`, `repair_attempts_today`, `max_daily_repair_attempts` (`4`), `queued_at`.
- **Error Mapping:** `404` missing source; `400` `BuiltinExtractorRef` cannot be auto-repaired; `409` `exploring` / no active spec / `health_state` not in `("needs_attention", "suspect")` (includes `confirmed_drift`, `repairing`, `healthy`, `probation`) / active run lock / no stored snapshot / UTC daily cap (`>= 4`) reached; `503` LLM unconfigured or self-healing disabled.
- **`SourceDetailDTO` additive fields:** `repair_attempts_for_incident: int = 0`, `latest_repair_attempt: RepairAttemptSummaryDTO | None = None` (`attempt_id`, `from_spec_version`, `to_spec_version`, `trigger_reason`, `attempt_number`, `status`, `shadow_overlap_score`, `shadow_fill_rate`, `shadow_record_count`, `model`, `detail`, `llm_calls`, `total_tokens`, `duration_ms`, `started_at`, `finished_at`).
- **SSE Events joining `SSEEvent` discriminated union (`faren/events.py`):**
  - `repair.started`: `attempt_id`, `attempt_number`, `from_spec_version`, `trigger_reason`
  - `repair.completed`: `attempt_id`, `attempt_number`, `from_spec_version`, `to_spec_version`, `status`, `shadow_overlap_score`, `shadow_fill_rate`, `llm_calls`, `total_tokens`, `detail`
- **Additive Fixture Mode (`backend/faren/testing/fixture_app.py`):** Add `v3_redesign` rendering the exact 6 `v1` scholarships (`SCH-2026-01..06`) inside a completely redesigned `<table class="grant-table"><tr data-grant-code="...">` DOM structure so `v1` extractors yield `0` records while Health Canary sees all 6 grounded items and Repairer patches the extractor to achieve `overlap = 1.0`. Existing modes (`v1`, `v1b`, `v2`, `v3_layout`, `v3_empty`, `v3_keydrift`, `bulk_rotation`) stay byte-identical (`v3_layout` remains the unfixable exhaustion target!).

---

### Wave 1 (`faren-m4a2`): Task S2-1 — Migration `0006`, Repositories, `SnapshotStore` Ephemeral Pinning, `m1` DOM Cache & `v3_redesign` Fixture
- **Files:**
  - Create: `backend/faren/storage/migrations/0006_repair_attempts.sql` (`repair_attempts` + `ux_repair_attempts_single_running`, `health_canary_checks`, `ALTER TABLE sources ADD COLUMN repair_attempts_for_incident`)
  - Modify: `backend/faren/storage/repositories.py` (`SourceRow.repair_attempts_for_incident`, `SourceRepository.list_due_for_schedule` & `claim_scheduled_run` excluding `('needs_attention', 'confirmed_drift', 'repairing')`, `RepairAttemptRow`, `RepairAttemptRepository` [claim/insert, update, latest_for_source, count_for_day, get_running_for_source, fail_orphaned_running], `HealthCanaryCheckRow`, `HealthCanaryCheckRepository` [insert, latest_cached_for_fingerprint_within_24h, count_llm_calls_for_day, latest_for_day])
  - Modify: `backend/faren/fetch/snapshot_store.py` (thread-safe ref-counted `add_ephemeral_pin`, `remove_ephemeral_pin`, `ephemeral_pinned_bundle_ids`, `pin_bundle` context manager; honored automatically by `prune_source_db`, `cleanup_pruned_and_orphan_files`, and `prune_source`)
  - Modify: `backend/faren/agent/dom_inspector.py` (`M4a-1 m1`: put finished cleaned BeautifulSoup tree into `DomParseCache` before `_check_cancelled`)
  - Modify: `backend/faren/testing/fixture_app.py` (additive `v3_redesign` mode)
  - Create/Modify Tests: `backend/tests/test_migration_0006.py`, `backend/tests/test_snapshot_store.py`, `backend/tests/test_agent_dom_and_expectations.py`, `backend/tests/test_fixture_app.py`
- **Mandatory TDD tests (`n9`):**
  1. `test_migration_0006_preserves_existing_sources_and_enforces_single_running_partial_unique_index` (verifies native `ADD COLUMN`, FK `ON DELETE CASCADE`/`SET NULL`, second concurrent `status='running'` insert raises `IntegrityError`, multiple non-running rows succeed, `list_due_for_schedule` & `claim_scheduled_run` exclude `confirmed_drift`/`repairing` while keeping `probation` due)
  2. `test_repair_attempt_and_health_canary_repositories_daily_counts_cache_and_orphan_sweep`
  3. `test_snapshot_store_ephemeral_pin_refcounts_and_protects_db_and_disk_from_prune`
  4. `test_dom_parse_cache_populated_even_if_cancelled_immediately_after_parse` (`M4a-1 m1`)
  5. `test_fixture_v3_redesign_renders_same_six_v1_keys_in_incompatible_dom`

---

### Wave 2 (Parallel — Zero File Overlap!)

#### Task S2-2 [Parallel Herdr Tab `faren-m4a2-canary`]: Grounded `HealthCanary` (`C1`, `C2`, `C8`, `m2`, `m3`, `n5`)
- **Files (100% disjoint from Task S2-3!):**
  - Create: `backend/faren/agent/health_canary.py` (`HealthCanaryOutcome`, `HealthCanaryVerdict` [`extra="forbid"`], `HealthCanaryResult`, `HealthCanary`, `compute_dom_fingerprint` via `asyncio.to_thread`, grounded `sample_evidence` verifier `>= min(3, estimated_item_count)` with `>= 4`-char normalized distinct strings, 4-way decision rule, 24h DOM-fingerprint cache, 3/UTC-day LLM cap + `n5` same-day `empty_ok`/`count_ok` ±20% reuse, `AssertionError`/`ForbiddenLLM` propagation)
  - Create: `backend/tests/test_agent_health_canary.py`
- **Mandatory TDD tests (`n9`):**
  1. `test_health_canary_four_way_outcomes_confirmed_drift_count_ok_empty_ok_inconclusive` (`C1`: `0 vs items -> confirmed_drift`, `10 vs 100 -> confirmed_drift`, `10 vs 10 -> count_ok`, `0 vs 0 -> empty_ok`, LLM error -> `inconclusive`)
  2. `test_health_canary_grounding_rejects_hallucinated_or_short_evidence_as_inconclusive` (`m2`)
  3. `test_health_canary_caches_empty_ok_and_count_ok_by_dom_fingerprint_zero_llm_on_repeat` (`C2`)
  4. `test_health_canary_daily_cap_reuses_same_day_empty_ok_and_count_ok_within_20_percent_zero_llm` (`n5`: covers noisy-timestamp DOM changing every tick after 3 LLM calls, count within ±20% reuses `count_ok`, count outside ±20% or no prior positive verdict falls back to `inconclusive` without inserting a row)
  5. `test_health_canary_propagates_forbidden_llm_assertion_error_and_runs_dom_clean_off_loop` (`C8`, `D4`)

#### Task S2-3 [Parallel Herdr Tab `faren-m4a2-repairer`]: Short-Key Memorization (`D2`) + Bounded Patch-Based `RepairerAgent` & `RepairerService` (`C3–C7`, `D2–D4`, `D6`, `m1`)
- **Files (100% disjoint from Task S2-2!):**
  - Modify: `backend/faren/agent/memorization.py` (`D2`: optional `extra_checked_values: Iterable[str] = ()` / `check_record_keys_unbounded: bool = False` so Repairer checks ALL `record_key` string values regardless of `< 8` length while Explorer defaults stay untouched!)
  - Create: `backend/faren/agent/repairer.py` (`RepairTriggerReason`, `RepairAction` closed union [`inspect`, `propose_patch`, `give_up`], `RepairAttemptOutcome`, `RepairerAgent`, `RepairerService`: global `asyncio.Semaphore(1)`, per-attempt caps `6` turns / `60k` tokens / `120s` + job cap `240s`, Attempt 1 `patch_extractor_blocks`-first with unlock only after patch failure + Attempt 2 `replace_extractor_code`, `asyncio.to_thread` DOM cleaning + session `DomParseCache` cleared in `finally`, `D2` prompt never contains prior `record_key` values, `D3` shadow run inside `SandboxRunner` checking schema/`>= min_records`/`fill_rate >= 0.8`/compatibility-gated `min_key_overlap >= 0.6`, `C5` conditional atomic claim + `C5(c)` final commit under `source_lock` setting `active_spec_version=vN+1`, `graduation_state='probation'`, `health_state='probation'` without resetting `repair_attempts_for_incident`, exhaustion -> `needs_attention` + `<= 1` incident event, `m1` `sweep_orphaned_repairs_on_startup()`, `close()` cancelling active jobs & marking `running` -> `failed` (`interrupted_by_shutdown`) while propagating `AssertionError`)
  - Create/Modify Tests: `backend/tests/test_agent_repairer.py`, `backend/tests/test_agent_dom_and_expectations.py` (for `D2` short-key memorization)
- **Mandatory TDD tests (`n9`, `p1`, `p2`):**
  1. `test_memorization_repair_mode_catches_short_record_keys_below_8_chars_without_false_rejecting_numeric_ids_in_selectors` (`D2`, `p1`: exact normalized literal match for `< 8` chars; `"1"`/`"12"`/`"A7"` inside `"col-12"`/`"h2"` do NOT false-reject, while hardcoded `"12"`/`"A7"` keys DO reject!)
  2. `test_repairer_attempt1_prefers_patch_blocks_passes_shadow_and_commits_health_probation_without_resetting_counter` (`C3`, `C7`, `D6` `author='repair'`, verifies prior `record_key`s absent from LLM prompt `D2`, verifies `p2` shadow improvement gate rejects no-op partial-break patch)
  3. `test_repairer_attempt1_shadow_reject_escalates_to_attempt2_replace_code_and_exhausts_to_needs_attention` (`C3`, `D3` overlap `< 0.6` with `|shadow ∩ healthy| / |healthy|` denominator rejected; exhaustion emits single incident)
  4. `test_repairer_d3_compatibility_uses_last_healthy_snapshot_when_compatible_and_falls_back_to_broken_bundle_when_incompatible` (`D3`, including `trigger_reason='manual'` following `extract_error` rule `p3`)
  5. `test_repairer_c5_race_guards_deleted_source_and_concurrent_spec_version_change_abort_commit_cleanly` (`C5(c)`)
  6. `test_repairer_global_semaphore_serializes_concurrent_repairs_and_pins_snapshots_until_finally` (`D3`, `D4`)
  7. `test_repairer_startup_sweep_fails_orphaned_running_and_resets_stuck_confirmed_drift_repairing_to_needs_attention` (`m1`)
  8. `test_repairer_close_cancels_active_repair_marks_interrupted_and_propagates_assertion_error` (`C8`, `n7`)

*(Merge Track S2-2 & Track S2-3 into `m4a/self-healing-core` and remove both temporary worktrees!)*

---

### Wave 3 (`faren-m4a2`): Task S2-4 — Health State Machine, SSE, Orchestrator, Batch/Scheduler, REST API & OpenAPI/TS Codegen (`C5–C8`, `n6`, `n7`)
- **Files:**
  - Modify: `backend/faren/sources/health.py` (`C5(e)`: explicit `confirmed_drift`/`repairing`/`probation` transitions, `empty_ok`/`count_ok`/`confirmed_drift`/`repair_exhausted` outcomes, never regress `confirmed_drift`/`repairing` -> `suspect`)
  - Modify: `backend/faren/events.py` & `backend/faren/api/events_models.py` (add `RepairStartedPayload`, `RepairStartedEvent`, `RepairCompletedPayload`, `RepairCompletedEvent`, `make_repair_started_event`, `make_repair_completed_event` into `SSEEvent` union)
  - Modify: `backend/faren/sources/orchestrator.py` (wire optional `health_canary` & `repair_service`; reject `/run` & `/replay` & `/rebaseline` with `409` `SourceRepairInProgressError` when `health_state in ('confirmed_drift', 'repairing')` inside lock+tx `C5(d)`; integrate Health Canary in Stage 4.5/5 [`C1`, `C2`, `m3`, `n5`, `<= 1` LLM call per run]; `empty_ok` & `count_ok` apply diff and reset `repair_attempts_for_incident = 0`; hard `extract_error` / `key_drift` / `confirmed_drift` enqueue `RepairerService` with pre-prune ephemeral snapshot pinning or short-circuit to `needs_attention` when budget exhausted `n6`; healthy live run on `probation` resets `health_state -> 'healthy'` & `repair_attempts_for_incident = 0` `C3`/`C7`; rebaseline resets `repair_attempts_for_incident = 0`; `_best_effort_prune` honors `SnapshotStore.ephemeral_pinned_bundle_ids()`)
  - Modify: `backend/faren/agent/service.py` & `backend/faren/api/explore_router.py` (reject `/re-explore` with `409` while `health_state in ('confirmed_drift', 'repairing')` `C5(d)`; reset `repair_attempts_for_incident = 0` on `approve_session` `C3`)
  - Modify: `backend/faren/radar/batch_runner.py` & `backend/faren/radar/scheduler.py` (`C6`: exclude `confirmed_drift`/`repairing` in `_is_member_eligible`; add `SourceRepairInProgressError` to `_clean_skip_exception_types()`)
  - Modify: `backend/faren/api/dto.py`, `backend/faren/api/sources_router.py`, `backend/faren/api/app.py` (`RepairAttemptSummaryDTO`, `SourceRepairTriggerRequest`, `SourceRepairStartResponse`, `SourceDetailDTO` repair fields, `POST /api/sources/{id}/repair` `202` + `400`/`404`/`409`/`503`, `create_app(..., enable_self_healing: bool | None = None)` `C8` preserving `ForbiddenLLM`, startup `sweep_orphaned_repairs_on_startup`, `n7` strict shutdown order!)
  - Regenerate: `frontend/openapi.json`, `frontend/src/api/generated.ts`
  - Create/Modify Tests: `backend/tests/test_sources_health.py`, `backend/tests/test_events.py`, `backend/tests/test_sources_orchestrator.py`, `backend/tests/test_radar_scheduler.py`, `backend/tests/test_radar_batch_runner.py`, `backend/tests/test_api_m4a_repair.py`, `backend/tests/test_api_security.py`, `backend/tests/test_openapi_export.py`, `backend/tests/test_l4_fixture_pipeline.py` (pass `enable_self_healing=False` ONLY on the 2 M1 regression tests per `C8`!)
- **Mandatory TDD tests (`n9`):**
  1. `test_compute_next_health_handles_confirmed_drift_repairing_probation_empty_ok_count_ok_and_never_regresses_to_suspect` (`C5(e)`)
  2. `test_orchestrator_confirmed_drift_and_repairing_reject_run_replay_rebaseline_reexplore_with_409` (`C5(d)`)
  3. `test_orchestrator_exhausted_incident_short_circuits_directly_to_needs_attention_without_reentering_repair` (`n6`, `C3`)
  4. `test_orchestrator_empty_ok_applies_gone_diff_respecting_notify_on_gone_and_caches_zero_llm` (`C2`)
  5. `test_scheduler_and_batch_runner_exclude_confirmed_drift_and_repairing_while_running_probation` (`C6`, `C7`)
  6. `test_api_manual_repair_202_resets_incident_counter_enforces_daily_cap_409_builtin_400_and_llm_unconfigured_503` (`C4`, `C8`)
  7. `test_app_lifespan_startup_sweeps_orphaned_repairs_and_shutdown_follows_n7_order_propagating_assertion_error` (`m1`, `n7`)

---

### Wave 4 (Parallel — Zero File Overlap!)

#### Task S2-5A [Parallel Herdr Tab `faren-m4a2-ui`]: Turkish Self-Healing Repair UI + `m2`/`W3` Error Localization Narrowing
- **Files (100% frontend — zero backend overlap!):**
  - Modify: `frontend/src/api/sourcesClient.ts` & `sourcesClient.test.ts` (`triggerSourceRepair`)
  - Modify: `frontend/src/lib/recordView.ts` & `recordView.test.ts` (`M4a-1 m2`/`W3` narrow `localizeApiErrorDetailTr` moving rebaseline-specific 502/confirmed_drift/validation into `formatRebaselineErrorMessage`; widen `/run (?:is )?already in progress/i`; add `formatRepairErrorMessage` + Turkish mappings for `400` builtin, `409` daily cap / already repairing / healthy, `503` LLM unconfigured; derive `confirmed_drift`, `repairing`, post-repair `probation`, and `repair_exhausted` states cleanly)
  - Modify: `frontend/src/hooks/useSourceMonitor.ts` & `useSourceMonitor.test.ts` (`repairAction`, refetch on `repair.started` / `repair.completed` SSE events, read `llmConfigured` from `/api/health`)
  - Modify: `frontend/src/components/StateBanner.tsx` & `StateBanner.test.tsx` (calm Turkish banners for `confirmed_drift`, `repairing` with `Deneme {k}/2` + disabled `Onarım sürüyor…` pill, post-repair `probation` notice `C7`, and `"Otomatik onarımı dene"` button shown ONLY when `extractor_kind === "code"` AND `llmConfigured === true` `C8`/`m8`)
  - Modify: `frontend/src/components/SourceHeader.tsx`, `frontend/src/components/RadarWorkspace.tsx` (`p7`: ensure `probation` / `confirmed_drift` / `repairing` health badges map consistently via `recordView.ts`), `frontend/src/App.tsx` & `App.test.tsx`, `frontend/src/styles/app.css`
- **Mandatory Vitest coverage:**
  - `confirmed_drift` / `repairing` / `probation` / `repair_exhausted` banners in strict Turkish (zero jargon, zero English backend detail);
  - `"Otomatik onarımı dene"` hidden on `builtin` or `llmConfigured=false`, triggers `POST /api/sources/{id}/repair` on `code` + `llmConfigured=true`;
  - `localizeApiErrorDetailTr` regression tests proving `m2`/`W3` (non-rebaseline `502` and `/run` / `/repair` `409`s do NOT render rebaseline copy!).

#### Task S2-5B [Parallel Herdr Tab `faren-m4a2-eval`]: L4 Fixture + Real Docker Self-Healing (`v1 -> v3_redesign` + `v3_layout` + `rebaseline` `W5`) & Live OpenRouter `:free` `M4a-live.md` Eval
- **Files (100% backend tests + `docs/evals/` — zero frontend overlap!):**
  - Create: `backend/tests/test_l4_m4a_self_healing.py` (`@pytest.mark.fixture` + `@pytest.mark.docker` tests, `0 skipped`!):
    1. L4 Fixture: `v1 -> v3_redesign` full self-healing (`HealthCanary` `confirmed_drift` -> `Repairer` patch -> Replay Shadow Pass -> `v2` `probation` -> live run `healthy`, then unchanged run `$0.00` under `ForbiddenLLM`!)
    2. L4 Fixture: `v1 -> v3_empty` (`HealthCanary` `empty_ok` -> diff applied respecting `notify_on_gone`, `healthy`, repeat `0` LLM!)
    3. L4 Fixture: `v1 -> v3_layout` unfixable break -> Repairer exhausts 2 attempts -> `needs_attention` with stale records preserved -> manual `POST /repair` starts fresh incident respecting daily cap!
    4. L4 Real Docker (`@pytest.mark.docker`): real `DockerSandboxRunner` executing `v1 -> v3_redesign` self-healing (Attempt 1 `patch_extractor_blocks` inside hardened `--network=none` container -> shadow pass -> `v2` `probation` -> live `healthy`) + real-Docker `v1 -> v3_keydrift -> POST /rebaseline -> healthy` (`Opus W5`!).
  - Create: `docs/evals/M4a-live.md` & `docs/evals/M4a-live.results.json` (live OpenRouter `:free` end-to-end measurement: `v1 -> v3_redesign` real Health Canary + real Repairer patch + Replay Shadow Run in real Docker -> `probation` -> `healthy` [explicitly noting per `p8` that `v3_redesign` preserves all 6 keys so `overlap=1.0` is the baseline happy-path scenario]; `v1 -> v3_empty` real `empty_ok`; `v1 -> v3_layout` real exhaustion reported with equal weight; plus documented sandbox-unavailable and model-chain-exhausted outcomes; `0` secrets / `0` home paths).

*(Merge S2-5A & S2-5B into `m4a/self-healing-core` and remove both temporary worktrees!)*

---

### Wave 5 (`faren-m4a2`): Final Verification Gates, Real-Browser Audit & Merge
- **ALL `0 skipped`:** `ruff check`, `ruff format --check`, `mypy --strict`, `pytest -m fixture`, `pytest -m "not docker and not llm_live"`, `pytest -m docker` (0 orphan containers), OpenAPI/TS zero-drift, `tsc --noEmit`, `vitest run`, `vite build`, zero secrets/external URLs.
- **Real-Browser Verification (Brave CDP Light/Dark Desktop `1440×900` & Mobile `360×800` + Firefox 161 `tr-TR`):** Live `create_app` + fixture server showing `confirmed_drift` -> `repairing` -> post-repair `probation` -> `healthy`, plus exhausted `needs_attention` with `"Otomatik onarımı dene"` button (verified hidden when `llm_configured=false`), `0` console errors, `0` external requests, `0` overflow, `>= 44px`.
- **Parallel Final Gates:** Fable 5.2 whole-branch final review + Opus 5.5 `impl-validator` + GitHub Actions CI 4/4 (`l3-docker` included) → `--no-ff` merge to `main` → update `STATUS.md` & `local project notes` (`obsidian-wiki memory sync UPDATE`).
