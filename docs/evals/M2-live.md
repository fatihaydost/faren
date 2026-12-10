# M2c Live Evaluation Report — L5-Lite Autonomous Graduation (`OpenRouter :free` + Real Docker Sandbox)

- **Milestone / Task:** M2c Task 11c (`Explorer -> Approve -> Probation Canary -> Scripted $0.00`)
- **Run Date (UTC):** `2026-12-10T20:29:47Z` – `2026-12-10T20:30:05Z` (~17.7 s end-to-end)
- **Result:** **PASS** (full autonomous graduation in 4 live `:free` LLM calls, 0 retries, 0 truncations, 0 paid models, 0 leftover containers, `$0.00` steady-state verified under `ForbiddenLLM`)
- **Target Fixture:** Local Faren scholarship fixture server (`faren.testing.fixture_app`, modes `v1` -> `v1b` -> `v1` -> `v2`)
- **Source / Session IDs (ephemeral run):** `src_01M9GTBN1ZB550F4GASEDH3Q7J` / `exp_01M9GTBN1ZB550F4GASEDH3Q7K`
- **Raw Machine Evidence (secret-free):** [`docs/evals/M2-live.results.json`](M2-live.results.json)

---

## 1. Environment & Safety Configuration

The live run exercised Faren's production FastAPI app (`create_app` over real loopback TCP with `LocalhostGuardMiddleware`), real SQLite WAL storage, real on-disk `SnapshotStore`, real `Tier1HttpFetcher` (narrow `FetchPolicy(dev_loopback_allow=...)` pinned to the ephemeral fixture port only), real `DockerSandboxRunner`, and real `LLMRouter` wired automatically in FastAPI lifespan via `faren.llm.model_config.load_openrouter_api_key()`.

| Control / Setting | Measured Value |
|---|---|
| Faren Version / Schema | `0.1.0` / `0004_graduation_explorer.sql` |
| SQLite Journal Mode | `wal` (`GET /api/health` -> `status: "ok"`) |
| `health.llm_configured` | `true` (lifespan-wired `LLMRouter` + `OpenAICompatTransport` + log redaction) |
| Paid-Model Guard (`B-R1`) | **Active** (`FAREN_ALLOW_PAID_MODELS` unset; strict `<vendor>/<model>:free` regex enforced at config load & invoke time; **zero paid models**) |
| Global Daily Token Budget | `1,000,000` tokens (`SqliteTokenBudgetStore` reserve-then-settle) |
| Sandbox Image Ref | `faren-sandbox:latest` |
| Sandbox Image ID Pin | `sha256:570a011a43a146d712015d746d3f04455dc24a01feb76229af3ab3eb88e22a73` |
| `health.sandbox_image_pin_source` | `file` (verified against `docker image inspect --format '{{.Id}}'`) |
| Sandbox Isolation | Real `--network=none` Docker (`memory=512m`, `cpus=1`, `pids_limit=64`, UID `10001:10001`, zero host `exec()`) |
| Post-Run Cleanup | `0` leftover `faren.sandbox=1` containers; `0` leftover `sandbox-runs` directories |

### Active Default `:free` Failover Chains (`default_free_router_config`)

| Role | Priority 0 (Primary) | Priority 1 (Fallback) | `response_format` | `max_tokens` / `timeout_s` |
|---|---|---|---|---|
| `explorer` | `meta/muse-ember-1.1:free` (`reasoning.effort="low"`) | `nvidia/nemotron-3.5-super-vl:free` (`reasoning.enabled=false`) | `json_object` | `4096` / `30.0s` |
| `canary` | `nvidia/nemotron-3.5-super-vl:free` (`reasoning.enabled=false`) | `meta/muse-ember-1.1:free` (`reasoning.effort="low"`) | `json_object` | `4096` / `30.0s` |
| `repairer` / `analyst` | `meta/muse-ember-1.1:free` (`reasoning.effort="low"`) | `nvidia/nemotron-3.5-super-vl:free` (`reasoning.enabled=false`) | `json_object` | `4096` / `30.0s` |

Explorer and Canary use distinct primary model families by default so independent verification cannot share the Explorer's model weights or conversation context.

---

## 2. Step-by-Step Measured Results

**User prompt submitted to `POST /api/sources/explore`:**
- `name`: `"University Scholarships Live Demo"`
- `seed_url`: `"http://127.0.0.1:<ephemeral>/announcements"`
- `goal`: `"Extract scholarship announcements with id, title, deadline, stipend, and url; ignore views count."`

### 2.1 Lifecycle Summary Table

| Phase | Fixture Mode | Graduation State (After) | Turns / LLM Calls | Model Used | Distinct from Explorer | Grounded Canary | Overlap Score | Prompt / Comp. (Reas.) / Total Tokens | Wall Latency (ms) | Outcome |
|---|---|---|---:|---|---:|---:|---:|---:|---:|---|
| **1. Live Explorer** | `v1` | `exploring` (`awaiting_approval`) | 2 turns / 2 calls | `meta/muse-ember-1.1:free` | N/A | N/A | N/A | `4,042` / `782` (`115`) / **`4,824`** (`4,939`\* cap) | `6,090.6` | `awaiting_approval` (6 preview records) |
| **2. Approve + Lock** | `v1` | `probation` (`0/2`) | 0 / 0 | None | N/A | N/A | N/A | `0` / `0` (`0`) / **`0`** | `43.6` | `approved`, `schema_locked=true`, `extractor_kind="code"` |
| **3. Probation Run 1** | `v1` | `probation` (`1/2`) | 1 call | `nvidia/nemotron-3.5-super-vl:free` | **Yes (`true`)** | `5/5` | `1.00` | `1,137` / `357` (`0`) / **`1,494`** | `3,980.6` (`3,933.3` run) | `ok` + `verified` (baseline: 6 active) |
| **4. Unchanged Repeat (`ForbiddenLLM`)** | `v1` | `probation` (`1/2`) | **0 calls** | `ForbiddenLLM` (uncalled) | N/A | `0` | N/A | **`0` / `0` (`0`) / `0` (`$0.00`)** | `687.4` (`640.9` run) | `ok` + `unchanged_skipped` (same fp) |
| **5. Probation Run 2** | `v1b` | **`scripted` (`2/2`)** | 1 call | `nvidia/nemotron-3.5-super-vl:free` | **Yes (`true`)** | `5/5` | `1.00` | `1,139` / `359` (`0`) / **`1,498`** | `4,518.0` (`4,470.5` run) | `ok` + `verified` -> **promoted to `scripted`** |
| **6a. Scripted Baseline Restore (`ForbiddenLLM`)** | `v1` | `scripted` (`2/2`) | **0 calls** | `ForbiddenLLM` (uncalled) | N/A | N/A | N/A | **`0` / `0` (`0`) / `0` (`$0.00`)** | `703.8` (`658.7` run) | `ok` (6 active `v1` records restored) |
| **6b. Scripted Diff Run (`ForbiddenLLM`)** | `v2` | `scripted` (`2/2`) | **0 calls** | `ForbiddenLLM` (uncalled) | N/A | N/A | N/A | **`0` / `0` (`0`) / `0` (`$0.00`)** | `647.0` (`601.5` run) | `ok` (6 active, 3 tracked changes, 1 `gone`) |
| **Total Graduation (Phases 1–5)** | `v1` -> `v1b` | **`scripted`** | **4 calls** | 2 distinct `:free` models | **Yes** | `10/10` | `1.00` | `6,318` / `1,498` (`115`) / **`7,816`** (`7,931`\* cap) | `15,320.2` | **Graduated at `$0.00`** |

> \*Note on Explorer token accounting: OpenRouter reports `total_tokens = prompt_tokens + completion_tokens` (`4,042 + 782 = 4,824`), where `reasoning_tokens` (`115`) is included inside `completion_tokens`. `ExplorerAgent._attempt_tokens()` intentionally uses the conservative upper bound `max(total_tokens, prompt_tokens + completion_tokens + reasoning_tokens)` (`4,939`, or `4.1%` of the `120,000` session cap) so providers that report reasoning tokens separately can never under-count against session budgets.

### 2.2 Per-Attempt `LLMRouter` Telemetry

| # | Phase | Role | Model | HTTP | Status | Finish | Fenced Fallback | Prompt | Completion | Reasoning | Reported Total | Attempt Latency (ms) |
|---:|---|---|---|---:|---|---|---:|---:|---:|---:|---:|---:|
| 1 | Phase 1 (Turn 1: `propose_spec`) | `explorer` | `meta/muse-ember-1.1:free` | `200` | `ok` | `stop` | `false` | `1,528` | `730` | `106` | `2,258` | `2,817.9` |
| 2 | Phase 1 (Turn 2: `finish`) | `explorer` | `meta/muse-ember-1.1:free` | `200` | `ok` | `stop` | `false` | `2,514` | `52` | `9` | `2,566` | `2,518.1` |
| 3 | Phase 3 (Canary `v1`) | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `200` | `ok` | `stop` | `false` | `1,137` | `357` | `0` | `1,494` | `3,315.8` |
| 4 | Phase 5 (Canary `v1b`) | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `200` | `ok` | `stop` | `false` | `1,139` | `359` | `0` | `1,498` | `3,831.4` |

Every call succeeded on attempt 1 with `finish_reason="stop"`, zero `429`/provider errors, zero self-correction retries, and zero truncations.

---

## 3. Explorer Output: Schema, Host-Clamped Guardrails & Zero Memorization

### 3.1 Proposed & Locked `RecordSchema` (`SourceSpec v1`)

- **`record_key`:** `["id"]`
- **`schema_locked`:** `true` (locked atomically upon `POST /api/explore-sessions/{id}/approve`)
- **`extractor_kind`:** `"code"` (37 lines, 1,553 chars; uses `BeautifulSoup(html, "html.parser")`, `urllib.parse.urljoin`, regex integer parsing for `stipend`, and exact 2-arg `log("info", ...)`; **zero raw extractor code exposed** in `GET /api/sources/{id}/explore-session`)
- **Sanitized single-line `summary`:**
  > `Extract scholarship announcements from article.announcement-card elements: id from data-id, title/url from announcement-link (urljoin with doc URL), deadline from announcement-deadline, stipend as int from announcement-stipend; ignore views.`

| Field | Type | Required | `track_changes` | `label` | Notes |
|---|---|---:|---:|---|---|
| `id` | `str` | `true` | `true` | `null` | Primary key (`data-id` attribute) |
| `title` | `str` | `true` | `true` | `null` | Anchor text from `a.announcement-link` |
| `deadline` | `date` | `true` | `true` | `null` | Strict `YYYY-MM-DD` from `.announcement-deadline` |
| `stipend` | `int` | `true` | `true` | `null` | Integer parsed from `.announcement-stipend` |
| `url` | `url` | `true` | `true` | `null` | Absolute URL via `urljoin(doc.url, href)` |

Explorer obeyed `"ignore views count"` cleanly by omitting `views_text` from the locked schema.

### 3.2 Host-Clamped `FetchPlan` & `Expectations`

Host clamping enforced all `C10` / `A4` boundaries on the persisted `SourceSpec v1`:

- **`FetchPlan`:** `tier="static_http"`, `seed_urls=["http://127.0.0.1:<port>/announcements"]`, `max_pages=1`, `pagination=null`, `detail_link_selector=null`, `actions=[]`, `secret_header_refs={}`.
- **`Expectations`:** `min_records=1`, `can_be_empty=false`, `max_drop_ratio=0.7`, `max_churn_ratio=0.7`, `min_key_overlap=0.6`, `min_fill_rate=0.8`, `sample_records` populated with 5 validated dry-run rows.

### 3.3 Zero-Memorization Proof & Sample Extracted Records

1. **Folded-AST literal-memorization gate (`check_literal_memorization`):** `0 / 24` distinct non-trivial values (`>= 8` chars) appeared in any string, bytes, concatenated, or f-string literal of the generated extractor (`memorized_ratio = 0.0`, `rejected = false`).
2. **Cross-snapshot generalization (`v1` -> `v1b`):** Without any LLM involvement in extraction, the same 37-line Docker extractor extracted all 6 previously unseen `v1b` announcements (`SCH-2026-11..16`, zero key/title overlap with `v1`), and the independent Nemotron Canary verified `5/5` (`overlap_score = 1.0`).

#### Sample Extracted Records — `v1` (Phase 3, baseline)

| `record_key` | `title` | `deadline` | `stipend` | `url` (path) |
|---|---|---|---:|---|
| `SCH-2026-01` | Graduate Robotics Fellowship | `2026-10-15` | `2200` | `/announcements/SCH-2026-01` |
| `SCH-2026-02` | Clean Energy Research Grant | `2026-10-30` | `1500` | `/announcements/SCH-2026-02` |
| `SCH-2026-03` | Computational Biology Scholarship | `2026-11-05` | `1750` | `/announcements/SCH-2026-03` |

*(Plus `SCH-2026-04`, `SCH-2026-05`, `SCH-2026-06`; 6/6 extracted with `required_fill_rate = 1.0`.)*

#### Sample Extracted Records — `v1b` (Phase 5, unseen distinct set)

| `record_key` | `title` | `deadline` | `stipend` | `url` (path) |
|---|---|---|---:|---|
| `SCH-2026-11` | Oceanographic Telemetry Fellowship | `2026-12-20` | `1900` | `/announcements/SCH-2026-11` |
| `SCH-2026-12` | Precision Agriculture Research Grant | `2026-12-28` | `2100` | `/announcements/SCH-2026-12` |
| `SCH-2026-13` | Photonic Computing Scholarship | `2027-01-05` | `2300` | `/announcements/SCH-2026-13` |

*(Plus `SCH-2026-14`, `SCH-2026-15`, `SCH-2026-16`; 6/6 extracted with `required_fill_rate = 1.0`.)*

---

## 4. Verification of `$0.00` Runs Under `ForbiddenLLM`

`app.state.orchestrator._llm` was replaced with `ForbiddenLLM()` (which raises immediately if any LLM method is invoked) for both unchanged probation deduplication and post-graduation scripted execution:

1. **Phase 4 — Unchanged Repeat `v1` during `probation`:**
   - Computed record-set fingerprint `d022aeac728417752136a78c11312480503833f5daf4724a626d2650715130e3` matched Phase 3's verified fingerprint for `(source_id, spec_version=1)`.
   - Orchestrator recorded `probation_verifications.outcome = "unchanged_skipped"` with **`llm_calls = 0`**, **`total_tokens = 0`**, **`router_attempts_added = 0`**, keeping `probation_verified_runs` at **`1/2`** (`640.9 ms` inside `--network=none` Docker).
   - Phase 5 (`v1b`) then produced distinct fingerprint `99bae8b92a11940b1be16a97974781ad99d9c37de5fde16dd393421fc6007d5a`, triggering the second independent Canary call and promoting the source to `scripted` (`2/2`).
2. **Phase 6a & 6b — Graduated `scripted` Execution (`v1` baseline restore -> `v2` diff):**
   - **6a (`v1` restore):** Executed inside `--network=none` Docker with `ForbiddenLLM` active (`658.7 ms` run duration, `llm_calls = 0`, `total_tokens = 0`, `6` active `SCH-2026-01..06` records restored cleanly).
   - **6b (`v2` diff against `v1` baseline):** Executed inside `--network=none` Docker with `ForbiddenLLM` active (`601.5 ms` run duration, `llm_calls = 0`, `total_tokens = 0`, `health_state = "healthy"`, `is_stale = false`, `key_overlap = 0.8333`, `required_fill_rate = 1.0`):
     - **`new` (`1`):** `SCH-2026-07` (`Quantum Networking Fellowship`, deadline `2026-12-15`, stipend `2600`, `quarantined = false`).
     - **`changed` (`2`):**
       - `SCH-2026-02` (`changed_fields = ["stipend"]`: `1500 -> 1850`, `quarantined = false`).
       - `SCH-2026-04` (`changed_fields = ["deadline"]`: `2026-11-15 -> 2026-12-01`, `quarantined = false`).
     - **Ignored volatile DOM noise (`0` events):** `SCH-2026-01` changed `142 views -> 209 views` in `v2` HTML and generated **0** change events because views were excluded per user goal.
     - **`gone` transition:** `SCH-2026-06` transitioned to `status = "gone"` in persisted `records` (`latest_run_summary.gone_count = 0` because `alert_on_gone` defaults to `false` per architecture spec §3.5).

---

## 5. Real-World OpenRouter `:free` Observations & Engineering Signal

1. **Both default `:free` slugs were healthy and fast with explicit reasoning caps:** Neither `meta/muse-ember-1.1:free` nor `nvidia/nemotron-3.5-super-vl:free` hit `404`, `429`, `5xx`, or truncation during this evaluation. Keeping `extra_body={"reasoning": {"effort": "low"}}` on Muse (`106` + `9` reasoning tokens) and `extra_body={"reasoning": {"enabled": False}}` on Nemotron (`0` reasoning tokens) completely avoided the `4,096`-token reasoning starvation discovered in ADR-002 Spike 2.
2. **Real upstream latency variance on `:free` tier (~3.3×):** During a preliminary script run minutes earlier (aborted post-Phase 1 due to a runner-script attribute bug, before Phase 2), the exact same 2-turn `meta/muse-ember-1.1:free` Explorer session took `20,005.6 ms` (`5,004` tokens) versus `6,090.6 ms` (`4,939` tokens) in the final end-to-end run. Even without `429` errors, `:free` providers exhibit 3×+ queue jitter; Explorer's `180s` session deadline and `30s` per-target timeout remain well-calibrated.
3. **Zero-inspect fast path worked well on clean primary subtrees:** Because `clean_html_for_agent()` isolated `<main>` cleanly within the `12,000`-char initial window, Muse bypassed `inspect` and went straight to `propose_spec` (Turn 1) -> `finish` (Turn 2). Larger/multi-section real-world portals that truncate at `12,000` chars will exercise `inspect` turns (budgeted up to 8 turns).
4. **Canary relative-URL tolerance proved load-bearing in practice:** In both Phase 3 (`v1`) and Phase 5 (`v1b`), `nvidia/nemotron-3.5-super-vl:free` extracted raw relative `href` paths (`"/announcements/SCH-2026-01"`) directly from the DOM, whereas Muse's extractor normalized them via `urljoin` to absolute URLs (`"http://127.0.0.1:<port>/announcements/SCH-2026-01"`). Faren's `base_url`-aware raw DOM grounding (`_is_field_grounded`) and tolerant URL comparator matched all `25/25` field pairs (`overlap_score = 1.0`) without false mismatches.
5. **Bulk-rotation probation transition worked smoothly (`v1` -> `v1b`):** Switching all 6 records simultaneously produced `key_overlap = 0.0` (`6 -> 6` records, `100%` fill rate). Faren classified the transition as `bulk_rotation` (`status = "ok"`, `health_state = "healthy"`) rather than false-quarantining it, enabling immediate Canary verification and graduation to `scripted`.
6. **Optional UX polish note for future milestones:** Explorer left `FieldDef.label` as `null` when the goal was written in English without requesting localized column labels (the UI falls back cleanly to field names). Prompting for concise labels—or matching the user's goal language—remains an easy post-M2c polish item.
7. **Secret hygiene verification:** Zero API keys, prefixes, or `.env` contents appear in `LLMRouter` telemetry, SQLite rows, API responses, or this report.
