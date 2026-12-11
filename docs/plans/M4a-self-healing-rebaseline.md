# M4a Implementation Plan — Self-Healing Core, Manual `rebaseline` & M3/M2c Hardening

- **Status:** Approved (Fable Regate `APPROVE`; incorporates `C1–C9`, `D1–D6`, `m1–m10`, `n1–n9`)
- **Worktree / Branch:** `<worktree>` (`m4a/self-healing`, branched from `main` @ `61633ce`)
- **Spec Reference:** `docs/spec/architecture.md` (`Approved v1.6` + §3.6 manual `rebaseline` note for Slice 1; Slice 2 updates spec to `v1.7` per `n8`), `ADR-001` Amendment 1, `ADR-002` Amendment 1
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
- **Anti-loop cache & daily cap (`C2`):**
  - Compute SHA-256 `dom_fingerprint` of the normalized cleaned primary DOM text (via `asyncio.to_thread`!).
  - If an `empty_ok` or `count_ok` verdict was already cached for `(source_id, spec_version, dom_fingerprint)` within the last 24h -> reuse cached outcome with **`0` LLM calls**!
  - Hard daily cap: max **`3` Health Canary LLM calls per source per UTC day** (`health_canary_checks` count where `llm_calls > 0`); once reached, skip LLM without inserting a row and fall back to M1 `suspect`.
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
  - **Pinning broken snapshot (`D3`):** Before launching async repair, pin the triggering snapshot directory in memory (`pinned_snapshot_ids`) so `SnapshotStore` retention pruning never deletes it mid-repair; unpin in `finally`.
- **Budget & Reset Lifecycle (`C3`, `C4`):**
  - Max **2 repair attempts per incident** (`sources.repair_attempts_for_incident < 2`) AND hard **daily cap of 2 repair incidents (<= 4 attempts) per source per UTC day** (`repair_attempts` count for UTC day!).
  - **`repair_attempts_for_incident` resets ONLY on:** (a) first genuinely healthy live run (`status == "ok"`, `health_state -> "healthy"`), (b) `empty_ok` / `count_ok` healthy run, (c) manual `rebaseline`, (d) user `approve_session` (Explore approval), or (e) explicit manual `POST /api/sources/{id}/repair` (`C4`: starts a fresh incident resetting `repair_attempts_for_incident = 0`, still subject to the UTC daily cap -> `409` if daily cap reached!). **NEVER reset at repair commit (`C3`)!**
- **Replay Shadow Run & Anti-Memorization Gate (`D2`, `D3`):**
  1. `validate_extractor_ast` + AST literal-memorization gate (`memorization.py` with `W3` `[::-1]` folding AND **`D2` repair mode: check ALL `record_key` values regardless of length `< 8`, and NEVER include prior `record_key` values in the Repairer prompt — return only numeric `overlap_score` + pass/fail!**).
  2. Shadow run on `broken_bundle` inside configured `SandboxRunner` (never host `exec()`): exit `0`, valid `RecordSchema`, `>= min_records` (or `>= 1`), required-field fill rate **`>= 0.8`**.
  3. **`min_key_overlap >= 0.6` gate (`D3`):**
     - On `key_drift`: shadow output on `broken_bundle` MUST achieve `record_key` overlap `>= 0.6` against last healthy active record keys.
     - On `extract_error` / `empty_drift`: if `len(active_records) >= 2`, first check compatibility of the last healthy snapshot on disk (**defined formally (`D3`) as:** running candidate code on the last healthy snapshot exits `0` and produces `>= min_records` valid records). If compatible, require `record_key` overlap `>= 0.6` against active record keys on that last healthy snapshot; if the last healthy snapshot is pruned/incompatible (DOM changed completely), check `record_key` overlap `>= 0.6` against active records on `broken_bundle` (accepting that genuinely rotated sliding-window feeds after long downtime legitimately fail overlap and land in `needs_attention` for user review / `rebaseline` per `D3`!).
- **Lockless-Window Race Guards & State Transitions (`C5`, `C7`, `m1`, `m5`):**
  - `confirmed_drift` AND `repairing` reject `/run`, `/replay`, `/rebaseline`, and `/re-explore` with **`409 Conflict`** checked INSIDE the DB transaction AFTER acquiring `source_lock` (`C5(d)`).
  - Conditional atomic claim (`C5(a)(b)`): single SQLite tx checks `health_state IN ('confirmed_drift', 'needs_attention' [manual only])`, no existing `repair_attempts(status='running')` (enforced by partial unique index `ux_repair_attempts_single_running`), increments `repair_attempts_for_incident`, sets `health_state = 'repairing'`, inserts `repair_attempts(status='running')`.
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

## Execution Plan — Slice 2 (`M4a-2`: Health Canary & Patch-Based Repairer — Locked Blueprint for Next Session)
*(Pre-Slice-2 gate notes from Fable Regate `n5–n9` — run short doc-diff gate before coding Slice 2:)*
- **`n5` (Daily Canary cap fallback):** When the 3/UTC-day Health Canary cap is reached on a legitimately empty/low-count noisy-DOM page, reuse the source's most recent `empty_ok`/`count_ok` verdict from the same UTC day with `0` LLM calls rather than escalating to `suspect -> needs_attention`.
- **`n6` (Exhausted incident short-circuit):** When `repair_attempts_for_incident >= 2` and a new hard extraction error or `confirmed_drift` occurs, transition directly to `needs_attention` without re-entering `confirmed_drift`/`repairing`.
- **`n7` (Explicit `C9` shutdown order):** `RadarScheduler` → `RadarBatchService` + `AnalystService` + `RepairerService` → `ExploreService` → `EventBus` → `SandboxRunner` → LLM transport → `Database` (preserving `AssertionError`).
- **`n8` (Spec v1.7 before Slice 2):** Update `docs/spec/architecture.md` to `Approved v1.7` covering `empty_ok` diff application, `count_ok`, post-repair `health_state='probation'`, and daily Canary/Repair caps before implementing Slice 2.
- **`n9` (Expanded task file & test lists):** Expand `S2-1..S2-5` below into full file lists and named TDD test assertions in the short Slice 2 pre-gate diff.

- **Task S2-1:** `0006_repair_attempts.sql`, `RepairAttemptRepository`, `HealthCanaryCheckRepository`, `SourceRepository` (`repair_attempts_for_incident`, `list_due_for_schedule` + `claim_scheduled_run` excluding `confirmed_drift`/`repairing`), `test_migration_0006.py`.
- **Task S2-2:** `backend/faren/agent/health_canary.py` + `backend/tests/test_agent_health_canary.py` (`C1` 4 outcomes, `C2` `empty_ok` + DOM cache + daily cap, `m2` grounded evidence, `m3` eligibility, `C8` `ForbiddenLLM`).
- **Task S2-3:** `backend/faren/agent/repairer.py` + `backend/tests/test_agent_repairer.py` (`C3`–`C5`, `C7`, `D2` short-key memorization & hidden old keys, `D3` compatibility & snapshot pin, `D4` global semaphore + `to_thread` + shutdown, `D6` `author="repair"`, `m1` startup sweep).
- **Task S2-4:** `sources/health.py`, `sources/orchestrator.py`, `radar/batch_runner.py`, `radar/scheduler.py`, `api/dto.py`, `api/sources_router.py` (`POST /api/sources/{id}/repair` `202`), `api/explore_router.py` (`409` while `confirmed_drift`/`repairing`), `api/app.py`, OpenAPI/TS codegen + M4a-2 API tests.
- **Task S2-5 (Parallel):** Frontend Repair UI (`StateBanner.tsx`, `SourceHeader.tsx`, `App.tsx`, `app.css`) || L4 Fixture + Real Docker `v1 -> v3_layout` Self-Healing Tests & Live OpenRouter `:free` `M4a-live.md` Eval!
