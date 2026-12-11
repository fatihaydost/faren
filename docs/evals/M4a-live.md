# M4a Live Evaluation Report — Health Canary + Patch-Based Repairer (`OpenRouter :free` + Real Docker Sandbox)

- **Milestone / Task:** M4a-2 Task S2-5B (`v1 -> v3_redesign` self-healing, `v1 -> v3_empty`, `v1 -> v3_layout` exhaustion, sandbox-unavailable and model-chain-exhausted fault records)
- **Run Date (UTC):** `2026-12-11T06:43:53Z` – `2026-12-11T06:45:44Z` (~111 s end-to-end, 1 attempt, 0 retries)
- **Base Commit:** `bcd76cc` (`m4a/self-healing-core`)
- **Result:** **4/5 scenarios PASS, Scenario 1 FAIL.** The live Health Canary made the right call every time: `confirmed_drift` on `v3_redesign` (6 items, 5/5 evidence strings grounded) and `empty_ok` on `v3_empty`. The live Repairer never produced a schema-valid `propose_patch` envelope. As a result, the `v3_redesign` happy path ended in `needs_attention` instead of `probation -> healthy`. Every failure path failed closed: `0` records lost, `0` bogus `gone` diffs, `0` paid models, `0` leftover containers.
- **Target Fixture:** `faren.testing.fixture_app` scholarship server (`v1`, `v3_redesign`, `v3_empty`, `v3_layout`)
- **Raw Machine Evidence (secret-free):** [`docs/evals/M4a-live.results.json`](M4a-live.results.json)

---

## 1. Executive Summary

1. **The Health Canary works live.** On `v3_redesign` the tolerant `v1` extractor returned `0` records. `nvidia/nemotron-3.5-super-vl:free` reported `items_present=true` and `estimated_item_count=6`, and gave 5 evidence strings. All 5 were exact fixture titles grounded in the cleaned DOM, so the outcome was `confirmed_drift` (`1,252` tokens, `1,264.4 ms`). On `v3_empty` it reported `items_present=false` and `estimated_item_count=0`, giving `empty_ok` (`509` tokens). The second empty tick reused the 24h DOM-fingerprint cache at `0` LLM calls.
2. **The live Repairer fails on its output envelope, not on the extraction problem.** Across 20 `repairer` network attempts, 14 were `validation_error` and 1 was `truncated` (`finish_reason="length"`, 4,096 completion tokens). The models returned a flat `{"action": "propose_patch", ...}`, `{"type": "propose_patch", ...}`, `{"response": ...}`, or a `patch` given as a code string. None matched the nested `{"action": {"action": "propose_patch", "patch": {...}}}` shape. The rejected muse-ember payloads targeted the right selectors (`tr.grant-row`, `td.grant-stipend`), so the model understood the redesign.
   - **Root cause (production, reported to coordinator, not fixed here):** `_build_repair_system_prompt` in `backend/faren/agent/repairer.py` says "Respond ONLY with a valid RepairActionEnvelope JSON object" but never shows its shape. `json_object` targets receive no JSON Schema, because the router injects the schema only for the fenced fallback. The Explorer prompt (`backend/faren/agent/explorer.py:290`) lists explicit JSON shapes; the Repairer prompt does not.
3. **Failure is safe.** Scenarios 1, 3 and 5b all ended in `needs_attention` with all 6 prior records `active`, `is_stale=true`, exactly `1` quarantined `incident` (`reason="repair_exhausted"`), and `0` briefs or alerts. The next broken run in Scenario 3 short-circuited (`n6`) at `0` LLM calls with no new repair attempt.
4. **Infrastructure faults fail closed.** With the Docker CLI missing, the run recorded `sandbox_unavailable`, ran no Health Canary and no Repairer, and kept the source `healthy` with 6 records. With an unreachable LLM endpoint, the Health Canary returned `inconclusive` (M1 `suspect`) and the Repairer went `failed -> exhausted -> needs_attention`. No records were touched in either case.

### `p8` disclosure — `v3_redesign` is the easiest scenario

`v3_redesign` renders the **same 6 `v1` keys verbatim** (`SCH-2026-01..06`) inside a new `<table class="grant-table">` DOM. A correct patch therefore scores `overlap = 1.0` against the last healthy keys. This is the baseline happy path, not a partial-key or rotated-feed break. That the live Repairer could not complete even this scenario is the headline finding. `v3_layout` (Scenario 3) is reported with equal weight below.

---

## 2. Test Environment

The live run used Faren's production FastAPI app (`create_app` on real loopback TCP with `LocalhostGuardMiddleware`), real SQLite WAL, the real on-disk `SnapshotStore`, the real `Tier1HttpFetcher` with `FetchPolicy(dev_loopback_allow=...)` pinned to the fixture port, and the real `SourceRunOrchestrator`, `HealthCanary` and `RepairerService` wired by `create_app`. Every extractor run, including Replay Shadow Runs, executed in real `--network=none` `DockerSandboxRunner` containers.

| Control / Setting | Measured Value |
|---|---|
| Faren Version / Schema | `0.1.0` / `0006_repair_attempts.sql` |
| SQLite Journal Mode | `wal` |
| Sandbox Image ID Pin | `sha256:570a011a43a146d712015d746d3f04455dc24a01feb76229af3ab3eb88e22a73` (`pin_source="file"`) |
| Sandbox Isolation | Real `--network=none` Docker, `ExtractorCode` per source |
| Paid-Model Guard | **Active** (`FAREN_ALLOW_PAID_MODELS` unset; `:free` slugs only) |
| LLM Router | `default_free_router_config()` wrapped in a recording `LLMRouter` subclass (per-call `AttemptRecord` telemetry). No `SqliteTokenBudgetStore`/RPM limiter attached, unlike the lifespan-built router. |
| Analyst | `analyst_llm=None` (host fallback only), so every live call belongs to the Health Canary or the Repairer |
| Post-Run Cleanup | `0` leftover `faren.sandbox=1` containers |

### Active `:free` Chains

| Role | Priority 0 (Primary) | Priority 1 (Fallback) | `response_format` | `max_tokens` / `timeout_s` |
|---|---|---|---|---|
| `canary` | `nvidia/nemotron-3.5-super-vl:free` (`reasoning.enabled=false`) | `meta/muse-ember-1.1:free` (`reasoning.effort="low"`) | `json_object` | `4096` / `30.0s` |
| `repairer` | `meta/muse-ember-1.1:free` (`reasoning.effort="low"`) | `nvidia/nemotron-3.5-super-vl:free` (`reasoning.enabled=false`) | `json_object` | `4096` / `30.0s` |

Sources use a 5-field schema (`id`, `title`, `deadline`, `stipend`, `url`), `record_key=["id"]`, and `Expectations(min_records=3, can_be_empty=False)`. Scenarios 1, 2, 4 and 5a use the tolerant `v1` extractor, which yields `0` on an unknown DOM and so routes through the Health Canary. Scenarios 3 and 5b use the strict variant, which raises on a missing `#announcements-list` and so triggers `extract_error`.

---

## 3. Scenarios & Results

| # | Scenario | Live LLM | LLM Calls | Tokens | Wall | Final State | Records | Outcome |
|---|---|---|---:|---:|---:|---|---|---|
| 1 | `v1 -> v3_redesign` self-healing | Canary + Repairer | 1 Canary + 8 Repairer | `1,252` + `28,514` | `57,384.7 ms` | `needs_attention` (v1) | 6 active, stale | **FAIL** (both attempts invalid envelope) |
| 2 | `v1 -> v3_empty` `empty_ok` + cache | Canary | 1 (+0 repeat) | `509` | `3,419.0 ms` | `healthy` | 0 active, 6 gone | **PASS** |
| 3 | `v1 -> v3_layout` exhaustion + `n6` | Repairer | 12 (+0 `n6`) | `28,271` | `45,401.7 ms` | `needs_attention` (v1) | 6 active, stale | **PASS** (fails safe) |
| 4 | Sandbox unavailable | none (`ForbiddenLLM`) | 0 | 0 | `1,510.5 ms` | `healthy` | 6 active | **PASS** |
| 5 | LLM chain exhausted (offline endpoint) | none (dead loopback) | 1 Canary + 4 Repairer (accounted) | `886` (estimate) | `3,529.4 ms` | `suspect` / `needs_attention` | 6 + 6 active | **PASS** |

`LLM Calls` and `Tokens` are the values Faren persisted (`runs.llm_calls`/`total_tokens` and `repair_attempts.llm_calls`/`total_tokens`). Repair tokens use the Repairer's conservative bound `max(reported total, prompt + completion + reasoning)`. Raw OpenRouter totals are in §5.

### 3.1 Scenario 1 — `v1 -> v3_redesign` (FAIL)

| Step | Result |
|---|---|
| Baseline `v1` | `ok`, 6 records, `healthy`, `0` LLM, `676.8 ms` |
| Drift run `v3_redesign` | `quarantined`, 0 records, `confirmed_drift`, `is_stale=true`, `1` LLM / `1,252` tokens, `1,904.3 ms` |
| Health Canary verdict | `nvidia/nemotron-3.5-super-vl:free`: `items_present=true`, `estimated_item_count=6`, evidence = 5 fixture titles (all grounded); row `confirmed_drift (extracted=0, estimated=6)` |
| Attempt 1 (`empty_drift`) | `failed` after `9,821.8 ms`, `4` calls, `10,180` tokens. Detail: `llm_error: LLM chain exhausted for role 'repairer' after 4 attempt(s): ... RepairActionEnvelope ...` |
| Attempt 2 (`empty_drift`) | `exhausted` after `44,329.3 ms`, `4` calls, `18,334` tokens: 3 envelope `validation_error` + 1 nemotron `truncated` (4,096 completion tokens, `27,292.4 ms`) |
| Patch op used / shadow | none reached the shadow run (`shadow_overlap_score`, `shadow_fill_rate`, `shadow_record_count` = `null`) |
| Final | `needs_attention`, `active_spec_version=1`, `repair_attempts_for_incident=2`, 6 `active` records, `is_stale=true`, 1 quarantined `incident` (`repair_exhausted`), 0 briefs / 0 alerts |
| Drift run -> terminal `health.changed` | `56,064.9 ms` |

SSE trace (live `GET /api/events`): `healthy -> confirmed_drift`, `confirmed_drift -> repairing`, `repair.started(1)`, `repair.completed(1, failed)`, `repair.started(2)`, `repair.completed(2, exhausted)`, `repairing -> needs_attention`.

**Not measured live, because the repair never committed:** the `v2` `probation` commit, the post-repair live `healthy` run, the steady-state `$0.00` run under `ForbiddenLLM`, and the shadow overlap and fill rate. The deterministic L4 suite asserts that path (§6) with a scripted `patch_extractor_blocks` Attempt 1: shadow `overlap=1.0`, `v2` `probation`, then `healthy`, then a `$0.00` steady state.

### 3.2 Scenario 2 — `v1 -> v3_empty` (PASS)

| Step | Result |
|---|---|
| Baseline `v1` | `ok`, 6 records, `0` LLM, `633.0 ms` |
| Empty run | `ok`, 0 records, `changes_detected=6`, `healthy`, `is_stale=false`, `1` LLM / `509` tokens, `1,451.6 ms` |
| Health Canary verdict | `nvidia/nemotron-3.5-super-vl:free`: `items_present=false`, `estimated_item_count=0`, `reason="The announcements list section is empty and contains no item records."` -> `empty_ok` |
| Diff applied | 6 `gone` records (`SCH-2026-01..06`), 6 `gone` change events (`notify_on_gone=true`), 0 incidents, `consecutive_suspect_runs=0`, `repair_attempts_for_incident=0` |
| Repeat run (same DOM) | `ok`, `0` LLM / `0` tokens, `612.9 ms`, `health_canary_checks` still `1` row (24h cache hit inserts no row) |
| Notifications | 1 brief / 1 alert for the `gone` changes, from the host fallback (`analyst_llm=None`, 0 LLM) |

### 3.3 Scenario 3 — `v1 -> v3_layout` unfixable break (PASS, equal weight per `p8`)

| Step | Result |
|---|---|
| Baseline `v1` (strict extractor) | `ok`, 6 records, `615.5 ms` |
| Broken run | `extract_error`, 0 records, `confirmed_drift`, `is_stale=true`, `0` LLM, `552.1 ms` |
| Attempt 1 (`extract_error`) | `failed`, `11,682.7 ms`, `4` calls, `7,404` tokens. All 4 network attempts returned an invalid `inspect` envelope (`{"action": "inspect", ...}` flat, `{"type": "inspect"}`, `{"inspect": {...}}`) |
| Attempt 2 (`extract_error`) | `exhausted`, `31,278.8 ms`, `8` calls, `20,867` tokens. 4 valid `inspect` turns (muse-ember; one after a self-correction), then 2 invalid muse `propose_patch` envelopes, then a valid nemotron `give_up`: *"The webpage snapshot contains only a placeholder message ('Portal Redesign In Progress') and no actual announcement records..."* |
| Final | `needs_attention`, `repair_attempts_for_incident=2`, 6 `active` records preserved, `is_stale=true`, 0 `gone`, 1 quarantined `incident` (`repair_exhausted`), 0 briefs / 0 alerts |
| `n6` follow-up run | `needs_attention`, `0` LLM, `0` `repair.started` events, repair attempts still `2`, `589.5 ms` |
| Broken run -> terminal `health.changed` | `43,522.4 ms` |

Honest caveat: Attempt 1 ran out on the same envelope defect as Scenario 1, not on the page's unfixability. Attempt 2 got through and ended with a correct, well-reasoned `give_up`.

### 3.4 Scenario 4 — Sandbox unavailable (PASS)

After a real-Docker `v1` baseline (`ok`, 6 records), Faren restarted under `ForbiddenLLM` with `docker_bin="faren-missing-docker-cli"`. The fixture switched to `v3_redesign`:

- Run `sandbox_unavailable` (`7.9 ms`), `last_error_message="sandbox_unavailable: Docker CLI binary 'faren-missing-docker-cli' not found"`.
- `health_state="healthy"`, `is_stale=false`, 6 `active` records, `0` Health Canary rows, `0` repair attempts, `0` change events, `0` LLM calls. `ForbiddenLLM` would have raised on any drift path.

### 3.5 Scenario 5 — `LLMChainExhaustedError` (PASS)

Both chains pointed at a closed loopback port (`provider="openai_compat"`, same `:free` slugs, `timeout_s=5`), so no external request was made.

- **5a Health Canary** (`v3_redesign`, tolerant extractor): 4 `connection_error` attempts gave `LLMChainExhaustedError`, which became `inconclusive`. The run was `quarantined`, the source went to `suspect` (`consecutive_suspect_runs=1`), and the 6 records stayed intact with 0 incidents. The check row and run recorded `llm_calls=1`, `total_tokens=886`; the Canary conservatively counts a network-reaching failure and estimates prompt tokens.
- **5b Repairer** (`v3_layout`, strict extractor): `extract_error -> confirmed_drift -> repairing`. Both attempts hit `circuit_open` on targets the Canary failures had opened (the breaker is shared across roles). Result: `failed (1) -> exhausted (2) -> needs_attention`, 6 records preserved, 1 quarantined `incident`.

**Observation (low risk, telemetry only):** `RepairerAgent` counted each `circuit_open` attempt as an LLM call (`llm_calls=2` per attempt with `0` network requests and `0` tokens). `HealthCanary` excludes such pre-network statuses (`circuit_open`, `rate_limited_local`). This was reported to the coordinator.

---

## 4. Safety & Secret Checks

| Check | Result |
|---|---|
| Records lost or wrongly marked `gone` on a failed repair / fault | **0** (Scenarios 1, 3, 4, 5) |
| Incident events per exhausted incident | **1** (quarantined, `repair_exhausted`) |
| Briefs / alerts produced by failed repairs or faults | **0** |
| Paid models invoked | **0** |
| Leftover `faren.sandbox=1` containers | **0** |
| `ForbiddenLLM` violations (Scenario 4) | **0** |

**Secret hygiene:** an automated scan of this report and the results JSON found zero API key values, zero OpenRouter key prefixes, and zero local home or secret-directory paths. The key was read in memory only via `load_openrouter_api_key()`. Ephemeral ports appear as `127.0.0.1:<port>`.

---

## 5. Raw Metrics — Live Network Attempts

10 live router calls made 22 OpenRouter network attempts, with `48,468` reported tokens in total. Status counts: muse-ember `ok` 4 / `validation_error` 12; nemotron `ok` 3 / `validation_error` 2 / `truncated` 1.

| Seq | Phase | Role | Router Outcome | Attempts (model: status) | Reported Tokens | Wall (ms) |
|---:|---|---|---|---|---:|---:|
| 1 | S1 drift | `canary` | `ok` (`HealthCanaryVerdict`) | nemotron: ok | `1,252` | `1,266.9` |
| 2 | S1 Attempt 1 | `repairer` | `LLMChainExhaustedError` | muse: val, muse: val, nemotron: val, muse: val | `8,803` | `9,817.8` |
| 3 | S1 Attempt 2 | `repairer` | `LLMChainExhaustedError` | muse: val, muse: val, nemotron: truncated, muse: val | `15,601` | `44,326.1` |
| 4 | S2 empty | `canary` | `ok` (`HealthCanaryVerdict`) | nemotron: ok | `509` | `876.2` |
| 5 | S3 Attempt 1 | `repairer` | `LLMChainExhaustedError` | muse: val, muse: val, nemotron: val, muse: val | `5,544` | `11,680.6` |
| 6 | S3 Attempt 2 t1 | `repairer` | `ok` (`inspect`) | muse: val, muse: ok | `3,578` | `9,404.5` |
| 7 | S3 Attempt 2 t2 | `repairer` | `ok` (`inspect`) | muse: ok | `1,412` | `2,865.8` |
| 8 | S3 Attempt 2 t3 | `repairer` | `ok` (`inspect`) | muse: ok | `1,442` | `2,822.1` |
| 9 | S3 Attempt 2 t4 | `repairer` | `ok` (`inspect`) | muse: ok | `1,518` | `2,527.4` |
| 10 | S3 Attempt 2 t5 | `repairer` | `ok` (`give_up`) | muse: val, muse: val, nemotron: ok | `8,809` | `13,601.4` |

Per-attempt prompt, completion and reasoning tokens, latency, `finish_reason` and validation messages are in `llm_calls[]` of the results JSON. Seq 11–13 there are the offline Scenario 5 calls.

---

## 6. Deterministic L4 Coverage (same commit)

`backend/tests/test_l4_m4a_self_healing.py` runs the full real stack: loopback fixture and Faren servers, SQLite WAL, `SnapshotStore`, `HealthCanary`, `RepairerService`, and live SSE. It uses a deterministic `LLMRouter` over `FakeLLM`, with `0 skipped`:

| Marker | Test | Covers |
|---|---|---|
| `fixture` | `..._v3_redesign_self_heals_to_probation_then_healthy_at_zero_cost` | Canary `confirmed_drift` -> Attempt 1 `patch_extractor_blocks` -> shadow `overlap=1.0` -> `v2` (`author="repair"`) `probation`, counter `1` -> live `healthy`, counter `0` -> `$0.00` steady state under `ForbiddenLLM` |
| `fixture` | `..._v3_empty_empty_ok_applies_gone_diff_and_caches_zero_llm` | `empty_ok` with `notify_on_gone=true` (6 `gone` events) vs `false` (0), `healthy`, repeat at 0 LLM |
| `fixture` | `..._v3_layout_exhausts_to_needs_attention_then_manual_repair_and_daily_cap` | `rejected_shadow -> exhausted`, `n6` short-circuit, manual `POST /repair` `202` (fresh incident: attempts `manual 1/2`), 4th daily attempt -> `409` |
| `docker` | `test_l4_docker_v1_to_v3_redesign_self_heals_in_real_sandbox` | Same self-healing path with baseline, shadow and live runs in real containers; 0 orphan containers |
| `docker` | `test_l4_docker_v1_to_v3_keydrift_rebaseline_recovers_with_zero_llm` | `key_drift -> needs_attention -> POST /rebaseline -> healthy`, old-key feedback cleared, 0 LLM (`Opus W5`) |

## 7. Follow-ups

1. **Blocking for the live happy path:** give the Repairer system prompt explicit `RepairActionEnvelope` JSON examples for `inspect`, `propose_patch` (`patch_extractor_blocks` and `replace_extractor_code`) and `give_up`, or switch the `repairer` targets to `json_schema` mode. Then rerun this eval.
2. Count only network-reaching attempts in `RepairerAgent` `llm_calls`, matching `HealthCanary`.
3. Consider a smaller `max_tokens` budget or a "patch blocks only" reminder for nemotron's Attempt 2, which hit the 4,096-token ceiling.
