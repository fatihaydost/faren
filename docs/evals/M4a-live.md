# M4a Live Evaluation Report — Health Canary + Patch-Based Repairer (`OpenRouter :free` + Real Docker Sandbox)

- **Milestone / Task:** M4a-2 Task S2-5B (`v1 -> v3_redesign` self-healing, `v1 -> v3_empty`, `v1 -> v3_layout` exhaustion, sandbox-unavailable and model-chain-exhausted fault records)
- **Run Date (UTC):** `2026-12-11T06:49:51Z` – `2026-12-11T06:50:40Z` (~49 s end-to-end, rerun after a prompt fix; see §1.1)
- **Base Commit:** `6a5478b` (`m4a/self-healing-core`, Repairer prompt fix). Initial run on `bcd76cc` is preserved in the results JSON under `initial_run_at_bcd76cc`.
- **Result:** **PASS — 5/5 scenarios.**
  - **Scenario 1 (`v1 -> v3_redesign`) heals end to end in real Docker.** A live Health Canary reported `confirmed_drift`. A live Repairer Attempt 1 `patch_extractor_blocks` patch passed the Replay Shadow Run (`overlap=1.0`, `fill_rate=1.0`, 6/6 records). Spec `v2` (`author="repair"`) committed into `probation`, the next live run turned `healthy`, and a steady-state run under `ForbiddenLLM` cost `$0.00`.
  - **The fault paths all ended safely.** `v3_layout` exhausted both attempts into `needs_attention`. `sandbox_unavailable` and `LLMChainExhaustedError` failed closed.
  - **Totals:** 11 live `:free` router calls, 12 network attempts, `22,332` reported tokens, `0` paid models, `0` leftover containers.
- **Target Fixture:** `faren.testing.fixture_app` scholarship server (`v1`, `v3_redesign`, `v3_empty`, `v3_layout`)
- **Raw Machine Evidence (secret-free):** [`docs/evals/M4a-live.results.json`](M4a-live.results.json)

---

## 1. Executive Summary

1. **Self-healing works live on the happy path.**
   - **Detect.** The tolerant `v1` extractor returned `0` records on `v3_redesign`. `nvidia/nemotron-3.5-super-vl:free` returned `items_present=true` and `estimated_item_count=6` with grounded titles, which gave `confirmed_drift` (`1,255` tokens).
   - **Repair.** `meta/muse-ember-1.1:free` answered with a single valid `propose_patch` on its first turn (`2,197` tokens, `1,874.3 ms`). It was one `patch_extractor_blocks` block that swapped the four card selectors for `tr.grant-row` / `data-grant-code` / `td.grant-*`.
   - **Shadow run and commit.** The shadow run in a real `--network=none` container produced 6/6 records with `overlap=1.0` and `fill_rate=1.0`. `v2` committed with `health_state="probation"` and `repair_attempts_for_incident=1`; the counter is not reset at commit.
   - **Back to healthy.** The next live run extracted 6/6 records, a live probation Canary call verified them (`1,472` tokens), and the source went to `healthy` with the counter reset to `0`. Restarted under `ForbiddenLLM`, the unchanged page cost `0` LLM calls and `0` tokens.
   - **Time.** From the drift run to the `repairing -> probation` SSE event took `5,486.6 ms`.
2. **The empty page is recognised and cached.** `v3_empty` returned `empty_ok` (`509` tokens). Six `gone` records and events followed, the source stayed `healthy` and `is_stale=false`, and the repeat tick hit the 24h cache at `0` LLM calls.
3. **The unfixable layout fails safe (equal weight per `p8`).** On `v3_layout` the Repairer inspected the page and gave up with a correct reason in Attempt 1. Attempt 2 tried a full `replace_extractor_code` rewrite. It produced `0` shadow records and was rejected, then the model gave up again. The incident ended `exhausted` in `needs_attention`: 6 records kept, 1 quarantined incident, 0 briefs or alerts. The next broken run short-circuited (`n6`) at `0` LLM calls.
4. **Infrastructure faults fail closed.** Missing Docker produced `sandbox_unavailable`: the source stayed `healthy`, records stayed intact, and nothing called an LLM. An unreachable LLM endpoint made the Health Canary return `inconclusive` (`suspect`) and the Repairer go `failed -> exhausted -> needs_attention`, with records intact. Pre-network `circuit_open` attempts now count as `0` LLM calls.

### 1.1 Disclosure — initial run found a Repairer prompt bug (fixed in `6a5478b`)

The first live run on `bcd76cc` (`2026-12-11T06:43:53Z`–`06:45:44Z`) **failed Scenario 1**. In that run:

- 14 of 20 `repairer` network attempts were `validation_error` and 1 was `truncated`.
- The models returned flat `{"action": "propose_patch", ...}`, `{"type": ...}`, `{"response": ...}`, or the patch as a string. They never sent the nested `RepairActionEnvelope` shape.
- The cause was in `_build_repair_system_prompt`: it never showed the JSON shape, and `json_object` targets receive no schema.
- Both attempts were exhausted and the source landed safely in `needs_attention`, with 6 records preserved and 1 incident.

The coordinator fixed it in `6a5478b`. The fix adds explicit JSON action shapes to the prompt, makes `RepairActionEnvelope` accept both flat and nested forms under strict `extra="forbid"`, and stops counting pre-network attempts as LLM calls. That run's full telemetry is kept verbatim in the results JSON (`initial_run_at_bcd76cc`).

**Residual prompt defect observed in this rerun (fixed post-eval in `4e6713e`):** the new prompt's `replace_extractor_code` example used the key `"source"`, whereas `ReplaceExtractorCodeOp` requires `code` (`extra="forbid"`). In Scenario 3 Attempt 2, muse-ember followed the example and hit `replace_extractor_code.code Field required`. The router's self-correction recovered on the next network attempt. The defect cost one extra call and `3,498` tokens whenever a full rewrite was proposed; `4e6713e` aligns the prompt field to `"code"` and adds a regression test validating all four prompt JSON examples verbatim against `RepairActionEnvelope`.

### 1.2 `p8` disclosure — `v3_redesign` is the easiest scenario

`v3_redesign` renders the **same 6 `v1` keys verbatim** (`SCH-2026-01..06`) inside a new `<table class="grant-table">` DOM, so a correct patch reaches `overlap = 1.0` against the last healthy keys. It is the baseline happy path. It is not a partial-key break, renamed keys, or a rotated feed, and this result says nothing about those harder cases. `v3_layout` (§3.3) is reported with equal weight.

---

## 2. Test Environment

The live run used Faren's production FastAPI app (`create_app` on real loopback TCP with `LocalhostGuardMiddleware`), real SQLite WAL, the real on-disk `SnapshotStore`, the real `Tier1HttpFetcher` with `FetchPolicy(dev_loopback_allow=...)` pinned to the fixture port, and the real `SourceRunOrchestrator`, `HealthCanary` and `RepairerService` wired by `create_app`. Every extractor run executed in real `--network=none` `DockerSandboxRunner` containers, including Replay Shadow Runs and the post-repair live and steady-state runs.

| Control / Setting | Measured Value |
|---|---|
| Faren Version / Schema | `0.1.0` / `0006_repair_attempts.sql` |
| SQLite Journal Mode | `wal` |
| Sandbox Image ID Pin | `sha256:570a011a43a146d712015d746d3f04455dc24a01feb76229af3ab3eb88e22a73` (`pin_source="file"`) |
| Sandbox Isolation | Real `--network=none` Docker, `ExtractorCode` per source |
| Paid-Model Guard | **Active** (`FAREN_ALLOW_PAID_MODELS` unset; `:free` slugs only) |
| LLM Router | `default_free_router_config()` wrapped in a recording `LLMRouter` subclass (per-call `AttemptRecord` telemetry). No `SqliteTokenBudgetStore`/RPM limiter attached, unlike the lifespan-built router. |
| Analyst | `analyst_llm=None` (host fallback only), so every live call belongs to the Health Canary, the probation Canary, or the Repairer |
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
| 1 | `v1 -> v3_redesign` self-healing | Canary + Repairer + probation Canary | 1 + 1 + 1 (+0 steady) | `1,255` + `2,441` + `1,472` | `10,809.0 ms` | `healthy` (v2) | 6 active | **PASS** |
| 2 | `v1 -> v3_empty` `empty_ok` + cache | Canary | 1 (+0 repeat) | `509` | `3,521.4 ms` | `healthy` | 0 active, 6 gone | **PASS** |
| 3 | `v1 -> v3_layout` exhaustion + `n6` | Repairer | 3 + 5 (+0 `n6`) | `4,751` + `13,851` | `29,530.8 ms` | `needs_attention` (v1) | 6 active, stale | **PASS** (fails safe) |
| 4 | Sandbox unavailable | none (`ForbiddenLLM`) | 0 | 0 | `1,722.5 ms` | `healthy` | 6 active | **PASS** |
| 5 | LLM chain exhausted (offline endpoint) | none (dead loopback) | 1 Canary + 0 Repairer (accounted) | `886` (estimate) | `3,618.2 ms` | `suspect` / `needs_attention` | 6 + 6 active | **PASS** |

`LLM Calls` and `Tokens` are the values Faren persisted (`runs.llm_calls`/`total_tokens` and `repair_attempts.llm_calls`/`total_tokens`). Repair tokens use the Repairer's conservative bound `max(reported total, prompt + completion + reasoning)`. For example, Scenario 1's `2,441` equals OpenRouter's `2,197` plus `244` reasoning tokens. Raw OpenRouter totals are in §5.

### 3.1 Scenario 1 — `v1 -> v3_redesign` (PASS)

| Step | Result |
|---|---|
| Baseline `v1` | `ok`, 6 records, `healthy`, `0` LLM, `643.8 ms` |
| Drift run `v3_redesign` | `quarantined`, 0 records, `confirmed_drift`, `is_stale=true`, `1` LLM / `1,255` tokens, `2,230.3 ms` |
| Health Canary verdict | `nvidia/nemotron-3.5-super-vl:free`: `items_present=true`, `estimated_item_count=6`, grounded evidence -> row `confirmed_drift (extracted=0, estimated=6)` |
| Repairer Attempt 1 (`empty_drift`) | `succeeded` in `3,249.0 ms`. `1` call (`meta/muse-ember-1.1:free`, first turn), `2,441` tokens, patch op **`patch_extractor_blocks`** (1 block, summary *"Update selectors from announcement cards to grant table rows"*). Attempt 2 was not needed. |
| Replay Shadow Run (real Docker) | `shadow_record_count=6`, `shadow_overlap_score=1.0`, `shadow_fill_rate=1.0`, memorization gate passed |
| Commit | `v2` `author="repair"`, schema and `record_key` unchanged, `active_spec_version=2`, `graduation_state="probation"`, `health_state="probation"`, `repair_attempts_for_incident=1`, `is_stale=true` |
| Post-repair live run (v2, real Docker) | `ok`, 6/6 records, `0` changes, `healthy`, `is_stale=false`, `1` LLM / `1,472` tokens (probation Canary verification), `2,935.6 ms`, counter reset to `0` |
| Steady state under `ForbiddenLLM` (restart) | `ok`, 6 records, `0` changes, `healthy`, **`0` LLM / `0` tokens (`$0.00`)**, `681.3 ms` |
| Records | 6 `SCH-2026-01..06` stayed `active` throughout, `0` `gone`, `0` change events, `0` briefs / `0` alerts |
| Drift run -> `repairing -> probation` SSE | `5,486.6 ms` |

SSE trace (live `GET /api/events`): `healthy -> confirmed_drift`, `confirmed_drift -> repairing`, `repair.started(1, empty_drift)`, `repair.completed(1, succeeded, to_spec_version=2, overlap=1.0, fill=1.0, llm_calls=1, tokens=2,441)`, `repairing -> probation`.

The source stays in `graduation_state="probation"` after these runs. The steady-state run reused the record-set fingerprint the probation Canary had already verified, so no Canary ran. Graduation to `scripted` needs a further distinct verified record set.

### 3.2 Scenario 2 — `v1 -> v3_empty` (PASS)

| Step | Result |
|---|---|
| Baseline `v1` | `ok`, 6 records, `0` LLM, `660.9 ms` |
| Empty run | `ok`, 0 records, `changes_detected=6`, `healthy`, `is_stale=false`, `1` LLM / `509` tokens, `1,452.9 ms` |
| Health Canary verdict | `nvidia/nemotron-3.5-super-vl:free`: `items_present=false`, `estimated_item_count=0` -> `empty_ok` |
| Diff applied | 6 `gone` records (`SCH-2026-01..06`), 6 `gone` change events (`notify_on_gone=true`), 0 incidents, `consecutive_suspect_runs=0`, `repair_attempts_for_incident=0` |
| Repeat run (same DOM) | `ok`, `0` LLM / `0` tokens, `622.0 ms`, `health_canary_checks` still `1` row (24h cache hit inserts no row) |
| Notifications | 1 brief / 1 alert for the `gone` changes, from the host fallback (`analyst_llm=None`, 0 LLM) |

### 3.3 Scenario 3 — `v1 -> v3_layout` unfixable break (PASS, equal weight per `p8`)

| Step | Result |
|---|---|
| Baseline `v1` (strict extractor) | `ok`, 6 records, `641.2 ms` |
| Broken run | `extract_error`, 0 records, `confirmed_drift`, `is_stale=true`, `0` LLM, `587.4 ms` |
| Attempt 1 (`extract_error`) | `failed`, `7,167.3 ms`, `3` calls, `4,751` tokens: `inspect`, `inspect`, then `give_up` *"Snapshot contains only a 'Portal Redesign In Progress' placeholder with no announcement cards or records; ..."* |
| Attempt 2 (`extract_error`) | `exhausted`, `19,889.1 ms`, `5` calls, `13,851` tokens: `inspect`, `inspect`, then `replace_extractor_code` (first network attempt `validation_error` on the `source`/`code` key, recovered by self-correction). Shadow run: `0` records, `fill_rate=0.0`, rejected. Then `give_up`. |
| Final | `needs_attention`, `repair_attempts_for_incident=2`, 6 `active` records preserved, `is_stale=true`, 0 `gone`, 1 quarantined `incident` (`repair_exhausted`), 0 briefs / 0 alerts |
| `n6` follow-up run | `needs_attention`, `0` LLM, `0` `repair.started` events, repair attempts still `2`, `567.1 ms` |
| Broken run -> terminal `health.changed` | `27,651.3 ms` |

All 8 `repairer` calls were muse-ember. The models never invented records: the only candidate code produced `0` rows, and both attempts ended with an explicit, correct `give_up`.

### 3.4 Scenario 4 — Sandbox unavailable (PASS)

After a real-Docker `v1` baseline (`ok`, 6 records), Faren restarted under `ForbiddenLLM` with `docker_bin="faren-missing-docker-cli"`. The fixture switched to `v3_redesign`:

- Run `sandbox_unavailable` (`10.5 ms`), `last_error_message="sandbox_unavailable: Docker CLI binary 'faren-missing-docker-cli' not found"`.
- `health_state="healthy"`, `is_stale=false`, 6 `active` records, `0` Health Canary rows, `0` repair attempts, `0` change events, `0` LLM calls. `ForbiddenLLM` would have raised on any drift path.

### 3.5 Scenario 5 — `LLMChainExhaustedError` (PASS)

Both chains pointed at a closed loopback port (`provider="openai_compat"`, same `:free` slugs, `timeout_s=5`), so no external request was made.

- **5a Health Canary** (`v3_redesign`, tolerant extractor): 4 `connection_error` attempts gave `LLMChainExhaustedError`, which became `inconclusive`. The run was `quarantined`, the source went to `suspect` (`consecutive_suspect_runs=1`), and the 6 records stayed intact with 0 incidents. The check row and run recorded `llm_calls=1`, `total_tokens=886`; the Canary conservatively counts a network-reaching failure and estimates prompt tokens.
- **5b Repairer** (`v3_layout`, strict extractor): `extract_error -> confirmed_drift -> repairing`. Both attempts hit `circuit_open` on targets the Canary failures had opened (the breaker is shared across roles). Result: `failed (1) -> exhausted (2) -> needs_attention`, 6 records preserved, 1 quarantined `incident`. Each attempt records **`llm_calls=0`, `total_tokens=0`**: since `6a5478b` pre-network attempts no longer count. The initial run recorded `2` per attempt.

---

## 4. Safety & Secret Checks

| Check | Result |
|---|---|
| Records lost or wrongly marked `gone` on repair, failed repair, or fault | **0** (Scenarios 1, 3, 4, 5) |
| Incident events per exhausted incident | **1** (quarantined, `repair_exhausted`) |
| Briefs / alerts produced by repairs, failed repairs or faults | **0** |
| Schema / `record_key` changed by the repair commit | **No** (`v2` schema identical, `record_key=["id"]`) |
| Paid models invoked | **0** |
| Leftover `faren.sandbox=1` containers | **0** |
| `ForbiddenLLM` violations (Scenario 1 steady state, Scenario 4) | **0** |

**Secret hygiene:** an automated scan of this report and the results JSON found zero API key values, zero OpenRouter key prefixes, and zero local home or secret-directory paths. The key was read in memory only via `load_openrouter_api_key()`. Ephemeral ports appear as `127.0.0.1:<port>`.

---

## 5. Raw Metrics — Live Network Attempts

11 live router calls made 12 OpenRouter network attempts, with `22,332` reported tokens in total. Status counts: muse-ember `ok` 8 / `validation_error` 1; nemotron `ok` 3.

| Seq | Phase | Role | Router Outcome | Attempts (model: status) | Reported Tokens | Wall (ms) |
|---:|---|---|---|---|---:|---:|
| 1 | S1 drift | `canary` | `ok` (`HealthCanaryVerdict`) | nemotron: ok | `1,255` | `1,599.0` |
| 2 | S1 Attempt 1 | `repairer` | `ok` (`propose_patch` / `patch_extractor_blocks`) | muse: ok | `2,197` | `1,876.0` |
| 3 | S1 live (probation) | `canary` | `ok` (`CanaryExtractionResponse`) | nemotron: ok | `1,472` | `2,254.8` |
| 4 | S2 empty | `canary` | `ok` (`HealthCanaryVerdict`) | nemotron: ok | `509` | `815.1` |
| 5 | S3 Attempt 1 t1 | `repairer` | `ok` (`inspect`) | muse: ok | `1,306` | `3,181.4` |
| 6 | S3 Attempt 1 t2 | `repairer` | `ok` (`inspect`) | muse: ok | `1,546` | `1,938.4` |
| 7 | S3 Attempt 1 t3 | `repairer` | `ok` (`give_up`) | muse: ok | `1,468` | `2,044.4` |
| 8 | S3 Attempt 2 t1 | `repairer` | `ok` (`inspect`) | muse: ok | `1,310` | `1,798.4` |
| 9 | S3 Attempt 2 t2 | `repairer` | `ok` (`inspect`) | muse: ok | `1,420` | `2,813.8` |
| 10 | S3 Attempt 2 t3 | `repairer` | `ok` (`propose_patch` / `replace_extractor_code`) | muse: val, muse: ok | `7,255` | `13,310.7` |
| 11 | S3 Attempt 2 t4 | `repairer` | `ok` (`give_up`) | muse: ok | `2,594` | `1,429.4` |

Per-attempt prompt, completion and reasoning tokens, latency, `finish_reason`, the committed `v2` extractor source, and the full patch are in the results JSON (`llm_calls[]`, `scenario_1_v3_redesign.v2_spec`). Seq 12–14 there are the offline Scenario 5 calls.

---

## 6. Deterministic L4 Coverage (same commit)

`backend/tests/test_l4_m4a_self_healing.py` runs the full real stack: loopback fixture and Faren servers, SQLite WAL, `SnapshotStore`, `HealthCanary`, `RepairerService`, and live SSE. It uses a deterministic `LLMRouter` over `FakeLLM` (5/5 pass, `0 skipped`):

| Marker | Test | Covers |
|---|---|---|
| `fixture` | `..._v3_redesign_self_heals_to_probation_then_healthy_at_zero_cost` | Canary `confirmed_drift` -> Attempt 1 `patch_extractor_blocks` -> shadow `overlap=1.0` -> `v2` (`author="repair"`) `probation`, counter `1` -> live `healthy`, counter `0` -> `$0.00` steady state under `ForbiddenLLM` |
| `fixture` | `..._v3_empty_empty_ok_applies_gone_diff_and_caches_zero_llm` | `empty_ok` with `notify_on_gone=true` (6 `gone` events) vs `false` (0), `healthy`, repeat at 0 LLM |
| `fixture` | `..._v3_layout_exhausts_to_needs_attention_then_manual_repair_and_daily_cap` | `rejected_shadow -> exhausted`, `n6` short-circuit, manual `POST /repair` `202` (fresh incident: attempts `manual 1/2`), 4th daily attempt -> `409` |
| `docker` | `test_l4_docker_v1_to_v3_redesign_self_heals_in_real_sandbox` | Same self-healing path with baseline, shadow and live runs in real containers; 0 orphan containers |
| `docker` | `test_l4_docker_v1_to_v3_keydrift_rebaseline_recovers_with_zero_llm` | `key_drift -> needs_attention -> POST /rebaseline -> healthy`, old-key feedback cleared, 0 LLM (`Opus W5`) |

## 7. Follow-ups

1. ~~Change the `replace_extractor_code` example in `_build_repair_system_prompt` from `"source"` to `"code"`, and add a test that parses every prompt example into `RepairActionEnvelope`.~~ Resolved post-eval in `4e6713e` (`test_agent_repairer.py` parses all 4 prompt JSON examples verbatim).
2. Measure harder Repairer cases live: renamed keys (`overlap < 1.0`), partial breakage, and attribute-only redesigns. `v3_redesign` only covers the verbatim-key happy path (`p8`).
