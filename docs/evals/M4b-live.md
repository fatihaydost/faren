# M4b Live Evaluation Report — Acquisition Tiers (`pdf` + `browser` + XHR Promotion + Static→SPA Self-Healing)

- **Milestone / Task:** M4b Task 11 (Tier 2 `pdf` Explore → `$0` Scripted, Tier 3 `browser` SPA Explore → verbatim XHR promotion → `$0` HTTP Scripted, Static→SPA `v3_spa_migration` self-healing via `update_fetch_plan`, and `browser_unavailable` fail-closed)
- **Run Date (UTC):** `2026-12-11T10:23:40Z` – `2026-12-11T10:24:31Z` (`51.25 s` end-to-end, rerun after fixing JSON relative-URL Canary grounding; see §1.1)
- **Base Commit:** `5809e2c` (`m4b/acquisition-tiers`, JSON API URL grounding fix). Initial run on `422a544` is preserved verbatim in the results JSON under `initial_run_at_422a544`.
- **Result:** **PASS — 4/4 scenarios.**
  - **Scenario 1 (PDF auto-detect → `$0` Scripted):** Live Explorer (`meta/muse-ember-1.1:free`) auto-detected `tier="pdf"` in 2 turns (`4,292` tokens), wrote a sandboxed `pdfplumber` extractor (6/6 preview records), graduated via two live Probation Canary checks (`nvidia/nemotron-3.5-super-vl:free`) to `scripted`, and ran `v2` under `ForbiddenLLM` at `$0.00`.
  - **Scenario 2 (Browser SPA Explore → Verbatim XHR Promotion → `$0` HTTP Scripted):** Live Explorer rendered `/spa-announcements` inside real `--network=none` `faren-browser:latest` (`sandboxed` mode) with Host SSRF Egress Proxy, inspected captured XHR `/api/spa-announcements`, and promoted the candidate to `tier="static_http"` (`domain_changed=false`, 3 turns, `9,497` tokens). Two live Probation Canary checks graduated it to `scripted`, and `v2` steady-state ran under `ForbiddenLLM` with `browser_fetcher=None` (`browser_used=false`, `$0.00`).
  - **Scenario 3 (Static→SPA Self-Healing `v3_spa_migration`):** Live Health Canary (`nvidia/nemotron-3.5-super-vl:free`, `667` tokens) detected the unrendered SPA shell (`requires_javascript=true` → `confirmed_drift`). Live Repairer (`meta/muse-ember-1.1:free`, 2 calls, `5,400` tokens) emitted `update_fetch_plan(tier="browser")` on Attempt 1, passed the disk-only Replay Shadow Run (`faren-browser` + `faren-sandbox`, 6/6 records, `overlap=1.0`, `fill_rate=1.0`), committed `v2` (`probation`) in `12,027.1 ms`, verified live into `healthy`, and ran steady state under `ForbiddenLLM` at `$0.00`.
  - **Scenario 4 (`browser_unavailable` fail-closed `C7` / `n2`):** Running a Tier 3 source with `browser_fetcher=None` produced `status="sandbox_unavailable"`, `last_error_message` prefixed with `browser_unavailable:`, `health_state="healthy"`, `consecutive_fetch_errors=0`, and `0` LLM calls under `ForbiddenLLM`.
  - **Totals:** `13` live `:free` router calls, `13` network attempts (`0` retries, `0` validation errors), `25,488` reported tokens, `0` paid models, `0` leftover browser or sandbox containers, `browser_sandbox_mode="sandboxed"`.
- **Target Fixture:** `faren.testing.fixture_app` scholarship server (`/announcements.pdf`, `/spa-announcements`, `/api/spa-announcements`, `/announcements` in `v1` / `v1b` / `v2` / `v3_spa_migration`)
- **Raw Machine Evidence (secret-free):** [`docs/evals/M4b-live.results.json`](M4b-live.results.json)

---

## 1. Executive Summary

1. **Tier 2 PDF works end to end without host PDF parsing.** `Tier1HttpFetcher` downloaded `/announcements.pdf` as raw bytes, validated `%PDF-` magic, and passed it to the `--network=none` `faren-sandbox:latest` container (`pdfplumber` / `pypdfium2`) for Explorer preview, Probation Canary grounding, and steady-state extraction. Zero PDF parser code executed on the host.
2. **Tier 3 Browser SPA exploration promotes automatically to `$0` Tier 1 HTTP.** `BrowserFetcher` booted `faren-browser:latest` in `sandboxed` mode (strict seccomp + Chromium sandbox, `--network=none`, reversed dual Unix sockets, host SSRF egress proxy), rendered `/spa-announcements`, and captured `/api/spa-announcements`. The Explorer verified the verbatim captured `GET` XHR endpoint (`C1`) and produced a `tier="static_http"` candidate that graduated to `scripted` and ran steady-state diffs with `browser_fetcher=None` (`browser_used=false`, `0` LLM).
3. **Static-to-SPA site migrations self-heal autonomously in one attempt.** When `/announcements` switched from server-rendered HTML (`v1`) to a JS-only SPA shell (`v3_spa_migration`), the Health Canary grounded `requires_javascript=true` against raw `<script>` tags (`confirmed_drift`), and the Repairer upgraded `fetch_plan.tier` from `static_http` to `browser` (`update_fetch_plan`), validated the shadow re-fetch on disk without polluting the `snapshots` table (`C7`), and returned the source to `healthy` `$0.00` operation.
4. **Missing browser runtime fails closed cleanly (`C7` / `n2`).** A `browser` source without a configured/available browser runtime records `runs.status="sandbox_unavailable"` with a `browser_unavailable:` prefix, leaves `health_state="healthy"` and `consecutive_fetch_errors=0`, preserves existing records, and makes `0` LLM calls.

### 1.1 Disclosure — initial run on `422a544` caught a real JSON URL grounding bug (fixed in `5809e2c`)

The first live run on `422a544` (`2026-12-11T10:17:47Z`–`10:19:00Z`, `73.14 s`, `14` router calls, `27,023` tokens) passed S1, S3, and S4, and **failed Scenario 2 graduation**:

- The live Explorer **did** promote `/spa-announcements` to `tier="static_http"` (`/api/spa-announcements`, `domain_changed=false`, `6/6` preview records, 3 turns, `10,017` tokens).
- However, Probation Canary returned `inconclusive` on both `v1` and `v1b` (exhausting both `nemotron` and `muse-ember` targets), leaving the source stuck in `graduation_state="probation"`.
- **Root cause:** `load_and_clean_primary_document` (`backend/faren/agent/dom_inspector.py`) sent `application/json` payloads through `clean_html_for_agent`, which only populates `resolved_hrefs` from HTML `<a href>` attributes. Relative URL strings inside JSON (`"url": "/announcements/SCH-2026-01"`) were never resolved against `primary_doc.url`, so `ground_canary_records` rejected all 6 Canary records (`grounded_canary_count=0`).
- **Fix (`5809e2c`):** Added bounded iterative JSON grounding (`_extract_json_grounding` / `_clean_json_for_agent`) for `application/json` (`+json`) primary snapshots and `captured_xhr` JSON bodies, resolving verbatim absolute/relative/URL-field JSON strings via `urljoin(base_url, ...)` and validating them with `is_valid_http_url` (plus decoding JSON Unicode escapes like `\u0131` for `plain_text` grounding), while still rejecting hallucinated or not-in-source URLs. Regression tests were added in `backend/tests/test_agent_canaries_m4b.py`.
- The full initial run telemetry is preserved verbatim in `docs/evals/M4b-live.results.json` under `initial_run_at_422a544`.

### 1.2 `m5` disclosure — baseline fixture scope

Both `/spa-announcements` (a single unauthenticated same-origin JSON XHR) and `v3_spa_migration` (same 6 `v1` record keys `SCH-2026-01..06` rendered client-side from `/api/spa-announcements`) represent the clean baseline happy path for Tier 3 rendering, XHR promotion, and static→SPA repair (`shadow_overlap_score=1.0`). They do not cover authenticated/cookie-gated SPAs, GraphQL `POST` endpoints, infinite scroll, anti-bot walls, or rotated keys. Real-world sites with those patterns remain out of scope for M4b.

---

## 2. Test Environment

The live run used Faren's production `create_app` services on loopback (`127.0.0.1:<port>`), real SQLite WAL, real on-disk `SnapshotStore`, real `Tier1HttpFetcher` + `AcquisitionDispatcher`, real `BrowserFetcher` (`faren-browser:latest` in `sandboxed` mode, `--network=none`, reversed dual Unix sockets, host SSRF egress proxy with `dev_loopback_allow` pinned strictly to the fixture port), and real `DockerSandboxRunner` (`faren-sandbox:latest`, `--network=none`).

| Control / Setting | Measured Value |
|---|---|
| Faren Version / Schema | `0.1.0` / `0006_repair_attempts.sql` (no schema migration required for M4b) |
| SQLite Journal Mode | `wal` |
| Sandbox Image ID Pin | `sha256:570a011a43a146d712015d746d3f04455dc24a01feb76229af3ab3eb88e22a73` |
| Browser Image ID Pin | `sha256:1f12ce68e473cf809c24efebc14c6d17da4559be982be33cba9ecdf2540c600f` |
| Browser Sandbox Mode | **`sandboxed`** (strict custom seccomp profile + Chromium sandbox enabled; `no_sandbox_fallback` NOT used) |
| Paid-Model Guard | **Active** (`FAREN_ALLOW_PAID_MODELS` unset; `:free` slugs only) |
| Analyst | `analyst_llm=None` (host fallback only), isolating every live LLM call to Explorer, Probation Canary, Health Canary, and Repairer |
| Post-Run Cleanup | `0` leftover `faren.browser=1` containers, `0` leftover `faren.sandbox=1` containers |

### Active `:free` Chains

| Role | Priority 0 (Primary) | Priority 1 (Fallback) | `response_format` | `max_tokens` / `timeout_s` |
|---|---|---|---|---|
| `explorer` | `meta/muse-ember-1.1:free` (`reasoning.effort="low"`) | `nvidia/nemotron-3.5-super-vl:free` (`reasoning.enabled=false`) | `json_object` | `4096` / `30.0s` |
| `canary` | `nvidia/nemotron-3.5-super-vl:free` (`reasoning.enabled=false`) | `meta/muse-ember-1.1:free` (`reasoning.effort="low"`) | `json_object` | `4096` / `30.0s` |
| `repairer` | `meta/muse-ember-1.1:free` (`reasoning.effort="low"`) | `nvidia/nemotron-3.5-super-vl:free` (`reasoning.enabled=false`) | `json_object` | `4096` / `30.0s` |

---

## 3. Scenarios & Results

| # | Scenario | Live LLM Roles | Router Calls | Tokens (reported) | Wall | Final State | Records | Outcome |
|---|---|---|---:|---:|---:|---|---|---|
| 1 | PDF Explore (`auto` → `pdf`) → `$0` Scripted | Explorer (2) + Probation Canary (2) | 4 | `6,073` | `14,717.5 ms` | `scripted` (`tier="pdf"`) | 6 active (`v2`: 1 change) | **PASS** |
| 2 | Browser SPA Explore → XHR Promotion → `$0` HTTP | Explorer (3) + Probation Canary (2) | 5 | `11,623` | `16,993.4 ms` | `scripted` (`tier="static_http"`, `/api/spa-announcements`) | 6 active (`v2`: 1 change, `browser_used=false`) | **PASS** |
| 3 | Static→SPA Self-Healing (`v3_spa_migration`) | Health Canary (1) + Repairer (2) + Probation Canary (1) | 4 | `7,792` | `19,243.2 ms` | `healthy` (`v2`, `tier="browser"`) | 6 active (`0` lost, `0` changes) | **PASS** |
| 4 | `browser_unavailable` fail-closed (`C7` / `n2`) | none (`ForbiddenLLM`) | 0 | `0` | `38.4 ms` | `healthy` (run `sandbox_unavailable`) | 6 active (`consecutive_fetch_errors=0`) | **PASS** |

*Note on token accounting:* Explorer (`4,292` / `9,497`) and Repairer (`5,400`) persisted totals include their conservative reasoning-token margin (`max(reported total, prompt + completion + reasoning)`), whereas the table's `Tokens (reported)` column sums OpenRouter's raw `total_tokens` across the `llm_calls` ledger (`25,488` total).

### 3.1 Scenario 1 — PDF Explore (`auto`) → `$0` Scripted (PASS)

| Step | Result |
|---|---|
| Explore (`/announcements.pdf`, `fetch_tier="auto"`) | `awaiting_approval` in `2` turns (`meta/muse-ember-1.1:free`, `4,292` persisted tokens), auto-detected **`candidate_fetch_tier="pdf"`**, `6/6` preview records extracted inside `faren-sandbox:latest` |
| Approve | `approved_fetch_tier="pdf"`, `graduation_state="probation"` |
| Probation (`v1`, `v1_repeat`, `v1b`) | `ok` (`6`, `6`, `6` records); `v1` + `v1b` verified by `nvidia/nemotron-3.5-super-vl:free` (`978` + `980` tokens; `v1_repeat` reused fingerprint at `0` LLM) → **`graduation_state="scripted"`** (`probation_verified_runs=2`) |
| Steady state `v2` under `ForbiddenLLM` | `ok`, `6` records, `changes_detected=1`, **`llm_calls=0` (`$0.00`)** |

### 3.2 Scenario 2 — Browser SPA Explore → Verbatim XHR Promotion → `$0` HTTP Scripted (PASS)

| Step | Result |
|---|---|
| Explore (`/spa-announcements`, `fetch_tier="browser"`) | Rendered in real `faren-browser:latest` (`sandboxed`), captured `GET /api/spa-announcements`; `awaiting_approval` in `3` turns (`meta/muse-ember-1.1:free`, `9,497` persisted tokens) |
| Promotion decision | **`promoted_to_static_http=true`**, `candidate_fetch_tier="static_http"`, `candidate_seed_url_path="/api/spa-announcements"`, `domain_changed=false`, `6/6` preview records |
| Probation (`v1`, `v1b`) | `ok` (`6`, `6` records); both verified on first attempt by `nvidia/nemotron-3.5-super-vl:free` (`1,176` + `1,181` tokens) → **`graduation_state="scripted"`** |
| Steady state `v2` (`ForbiddenLLM`, `browser_fetcher=None`) | `ok`, `6` records, `changes_detected=1`, **`browser_used=false`**, **`llm_calls=0` (`$0.00`)** |

### 3.3 Scenario 3 — Static→SPA Self-Healing `v3_spa_migration` (PASS)

| Step | Result |
|---|---|
| Baseline (`v1` static HTML) | `ok`, `6` records, `tier="static_http"`, `healthy` |
| Drift run (`v3_spa_migration`) | `quarantined`, `health_state="confirmed_drift"`, Health Canary `nvidia/nemotron-3.5-super-vl:free` (`667` tokens) returned `requires_javascript=true` grounded by raw `<script>` |
| Repair Attempt 1 | `succeeded` in `12,027.1 ms` (drift-to-settled); `meta/muse-ember-1.1:free` (`2` calls, `5,400` persisted tokens) emitted `update_fetch_plan(tier="browser")` + extractor patch |
| Replay Shadow Run (real `faren-browser` + `faren-sandbox`) | `shadow_record_count=6`, `shadow_overlap_score=1.0`, `shadow_fill_rate=1.0`; shadow bundle written strictly to disk (no `snapshots` row persisted before commit, `C7`) |
| Commit | `v2` (`post_repair_fetch_tier="browser"`), `post_repair_health_state="probation"` |
| Post-repair live run (`v2`) | `ok`, `6/6` records, Probation Canary (`nvidia/nemotron-3.5-super-vl:free`, `2,335` tokens) → **`health_state="healthy"`** |
| Steady state under `ForbiddenLLM` | `ok`, `6` records, `changes_detected=0`, **`llm_calls=0` (`$0.00`)** |

### 3.4 Scenario 4 — `browser_unavailable` Fail-Closed (PASS)

| Step | Result |
|---|---|
| Run Tier 3 source with `browser_fetcher=None` and `ForbiddenLLM` | `run_status="sandbox_unavailable"`, `last_error_prefix_ok=true` (`browser_unavailable:...`), `health_state="healthy"`, `consecutive_fetch_errors=0`, `llm_calls=0`, `38.4 ms` |

---

## 4. Safety & Secret Checks

| Check | Result |
|---|---|
| Browser container mode | **`sandboxed`** (`--network=none`, strict custom seccomp, Chromium sandbox active) |
| Host PDF parsing | **0** (all PDF text extraction inside `faren-sandbox:latest`) |
| Verbatim XHR promotion domain-change guard (`C1`) | Verified (`domain_changed=false`, exact captured `GET` URL) |
| Paid models invoked | **0** |
| Leftover `faren.browser=1` / `faren.sandbox=1` containers | **0 / 0** |
| `ForbiddenLLM` violations (S1/S2/S3 steady state, S4) | **0** |

**Secret hygiene:** automated scans of this report and [`M4b-live.results.json`](M4b-live.results.json) found zero API key values, zero key prefixes, and zero local home or secret-directory paths. The API key was loaded in memory only via `load_openrouter_api_key()`. Ephemeral loopback ports are scrubbed or reported only by path.

---

## 5. Raw Metrics — Live Network Attempts

| # | Scenario | Role | Model | Status | Prompt | Completion | Reasoning | Total | Latency (ms) |
|---:|---|---|---|---|---:|---:|---:|---:|---:|
| 1 | `S1_pdf_explore_to_scripted` | `explorer` | `meta/muse-ember-1.1:free` | `ok` | 1,229 | 756 | 166 | 1,985 | 3,189.4 |
| 2 | `S1_pdf_explore_to_scripted` | `explorer` | `meta/muse-ember-1.1:free` | `ok` | 2,075 | 55 | 11 | 2,130 | 1,207.6 |
| 3 | `S1_pdf_explore_to_scripted` | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `ok` | 664 | 314 | 0 | 978 | 1,946.9 |
| 4 | `S1_pdf_explore_to_scripted` | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `ok` | 665 | 315 | 0 | 980 | 3,119.3 |
| 5 | `S2_browser_spa_xhr_promotion` | `explorer` | `meta/muse-ember-1.1:free` | `ok` | 1,979 | 55 | 5 | 2,034 | 1,231.0 |
| 6 | `S2_browser_spa_xhr_promotion` | `explorer` | `meta/muse-ember-1.1:free` | `ok` | 2,408 | 1,109 | 217 | 3,517 | 5,530.2 |
| 7 | `S2_browser_spa_xhr_promotion` | `explorer` | `meta/muse-ember-1.1:free` | `ok` | 3,661 | 54 | 9 | 3,715 | 1,673.2 |
| 8 | `S2_browser_spa_xhr_promotion` | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `ok` | 819 | 357 | 0 | 1,176 | 2,744.3 |
| 9 | `S2_browser_spa_xhr_promotion` | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `ok` | 822 | 359 | 0 | 1,181 | 2,209.6 |
| 10 | `S3_static_to_spa_self_healing` | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `ok` | 617 | 50 | 0 | 667 | 905.9 |
| 11 | `S3_static_to_spa_self_healing` | `repairer` | `meta/muse-ember-1.1:free` | `ok` | 1,573 | 366 | 295 | 1,939 | 2,581.5 |
| 12 | `S3_static_to_spa_self_healing` | `repairer` | `meta/muse-ember-1.1:free` | `ok` | 1,675 | 1,176 | 315 | 2,851 | 4,749.4 |
| 13 | `S3_static_to_spa_self_healing` | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `ok` | 1,931 | 404 | 0 | 2,335 | 2,965.9 |
| **Total** | | | **13 calls / 13 attempts (0 paid)** | **13 ok** | **20,118** | **5,370** | **1,018** | **25,488** | **34,054.2** |
