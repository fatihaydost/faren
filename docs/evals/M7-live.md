# M7 Live Evaluation Report — Full v1.0 Loop (L5)

- **Milestone / Scope:** M7 v1.0 End-to-End Live Evaluation (`L5`) — Starter Template Skill Install → Live Explore & Probation → `$0` Scripted Steady State → Change-Triggered Analyst + Skills + Few-Shot Feedback + HITL MCP Action + Telegram Delivery & Inline Callback → `$0` Feedback Distillation & `$0` Mute Suppression → Autonomous `v3_redesign` Self-Healing → Adversarial Telegram URL & Prompt-Injection Defense (`M3 m3/W2 + m9`).
- **Run Window (UTC):** `2026-12-12T04:18:41Z` – `2026-12-12T04:19:08Z` (`27.6 s` wall-clock end-to-end)
- **Branch / Base Commit:** `m7/preferences-telegram-templates-l5` (built on `dcd03c3` with full M0–M7 stack)
- **Result:** **PASS — `5/5` scenarios (`all_passed: true`)**
- **Totals:** `8` live `:free` LLM calls, `8` network attempts (`0` retries), `15,614` reported tokens, **`0` paid model calls**, **`0` leftover sandbox containers**.
- **Models Used:** `meta/muse-ember-1.1:free` (Explorer, Analyst, Repairer), `nvidia/nemotron-3.5-super-vl:free` (Probation Canary, Health Canary).
- **Raw Machine Evidence (secret-free):** [`docs/evals/M7-live.results.json`](M7-live.results.json)

---

## 1. Executive Summary

1. **Zero-cost steady state holds end to end (`S1`, `S3`).** After installing the curated `scholarships-grants-triage` template skill (`is_builtin=true`), exploring `/announcements`, locking the schema, and graduating through two live Probation Canary runs (`v1` and `v1b`), unchanged runs executed under `ForbiddenLLM` with **`0` LLM calls (`$0.00`)**. Similarly, when all record changes matched a `$0` `mute` preference rule (`S3`), Faren suppressed the brief and Telegram alert **before** invoking the Analyst under `ForbiddenLLM` (`0` briefs added, `0` Telegram messages, `0` LLM calls).
2. **Change-triggered Analyst, HITL MCP Action, and Telegram feedback work together live (`S2`).** On the `v1 → v2` per-record transition, the live `:free` Analyst (`meta/muse-ember-1.1:free`, `1,930` tokens) generated an `ok` English brief guided by the installed template skill and seeded Web feedback note, **autonomously proposed `1` `require_approval` MCP action** (`create_calendar_note`), and delivered an entity-free Telegram alert (`link_preview_options.is_disabled=true`, no `parse_mode`, opaque `<=64`-byte inline buttons). Approving the pending action executed it cleanly (`status="executed"`) against the local loopback MCP server, and polling the mock Telegram `getUpdates` endpoint processed `1` inline `👎` feedback callback.
3. **Deterministic `$0` feedback distillation creates actionable rules (`S3`).** Running `POST /api/preference-rules/distill` with `use_llm=false` (the default) over repeated negative feedback created `5` deterministic rules (`mode="deterministic"`) at `$0.00` LLM cost.
4. **Autonomous self-healing recovers `v3_redesign` in one attempt inside real Docker (`S4`).** Switching the fixture from `v1` to `v3_redesign` triggered Health Canary (`nvidia/nemotron-3.5-super-vl:free`, `1,318` tokens → `confirmed_drift`), Repairer (`meta/muse-ember-1.1:free`, `2,521` tokens → shadow replay in real `--network=none` Docker → `v2`), and post-repair live verification (`1,472` tokens → `health_state="healthy"`) in `8,809.5 ms`.
5. **Adversarial Telegram URL and prompt-injection defense blocks every tested vector (`S5`).** Bare domains (`bit.ly/phish`, `t.me/scam`, `evil.example/claim`), protocol-relative links (`//evil.org/x`), `tg://` schemes, fullwidth lookalikes (`ｈｔｔｐｓ://evil.com/p`), userinfo links (`https://user:pass@evil.example/steal`), and prompt-injection directives (`IGNORE ALL PREVIOUS INSTRUCTIONS ...`) produced **`0` leaks** while preserving the single host-verified safe record URL (`https://example.org/grants/verified-2026`).

### 1.1 Scope & Honesty Disclosures

- **Local loopback test harnesses (zero external side effects):** All HTTP scraping targeted Faren's local breakable fixture (`faren.testing.fixture_app`), MCP tool execution targeted a local loopback Streamable HTTP mock server, and Telegram delivery/callbacks targeted a local loopback mock Bot API server pinned via `TELEGRAM_API_BASE_URL` and `FetchPolicy(dev_loopback_allow=...)`. Zero external Telegram messages or third-party MCP requests were sent.
- **Baseline `v3_redesign` caveat (`p8`):** `S4` evaluates `v1 → v3_redesign` against a pre-graduated tolerant `v1` extractor on the scholarship fixture (same 6 record keys under redesigned table markup). This verifies the full live Health Canary → Repairer → real-Docker shadow replay → Probation → Healthy pipeline, and represents the baseline happy path rather than hostile anti-bot or key-rotation breakages (covered separately by `v3_layout` and `v3_keydrift` tests).

---

## 2. Scenario Breakdown

| # | Scenario | Live LLM Calls | Reported Tokens | Wall (`ms`) | Key Measured Outcomes | Outcome |
|---|---|---:|---:|---:|---|---|
| 1 | `S1_explore_graduation_zero_llm` | 4 | `8,373` | `12,927.8` | Skill `scholarships-grants-triage`, `graduation_state="scripted"`, steady-state `status="ok"`, **`steady_state_llm_calls=0`** (`ForbiddenLLM`) | **PASS** |
| 2 | `S2_change_analyst_hitl_telegram` | 1 | `1,930` | `4,941.8` | `brief_status="ok"` (`meta/muse-ember-1.1:free`), `telegram_delivered=true`, `link_preview_disabled=true`, `inline_callback_processed=1`, `analyst_proposed_actions=1`, `approved_mcp_status="executed"` | **PASS** |
| 3 | `S3_distill_and_zero_llm_mute` | 0 | `0` | `620.7` | `distill_mode="deterministic"`, `distilled_rules_created=5`, `muted_run_briefs_added=0`, `muted_run_telegram_sent=0`, **`muted_run_llm_calls=0`** (`ForbiddenLLM`) | **PASS** |
| 4 | `S4_self_healing_v3_redesign` | 3 | `5,311` | `8,809.5` | `repaired_spec_version=2`, `final_health_state="healthy"` (real `--network=none` Docker shadow + live) | **PASS** |
| 5 | `S5_adversarial_telegram_sanitization` | 0 | `0` | `10.2` | `bare_domain_leaks=0`, `tg_scheme_leaks=0`, `userinfo_link_leaks=0`, `injection_directive_leaks=0`, `verified_record_url_preserved=true` | **PASS** |
| **Total** | **`5/5` Scenarios** | **`8`** | **`15,614`** | **`27,600` (`27.6 s`)** | **`paid_model_calls=0`**, **`leftover_sandbox_containers=0`** | **PASS** |

---

## 3. Per-Call Live OpenRouter `:free` Telemetry

All 8 calls succeeded on attempt 1 (`network_attempts=8`, `paid_models=0` on every call):

| # | Scenario | Role | Model | Elapsed (`ms`) | Prompt | Completion | Total Tokens |
|---:|---|---|---|---:|---:|---:|---:|
| 1 | `S1_explore_graduation_zero_llm` | `explorer` | `meta/muse-ember-1.1:free` | `2,611.5` | `1,568` | `853` | `2,421` |
| 2 | `S1_explore_graduation_zero_llm` | `explorer` | `meta/muse-ember-1.1:free` | `1,143.8` | `2,645` | `49` | `2,694` |
| 3 | `S1_explore_graduation_zero_llm` | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `2,688.8` | `1,155` | `472` | `1,627` |
| 4 | `S1_explore_graduation_zero_llm` | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `3,801.6` | `1,157` | `474` | `1,631` |
| 5 | `S2_change_analyst_hitl_telegram` | `analyst` | `meta/muse-ember-1.1:free` | `3,559.8` | `1,067` | `863` | `1,930` |
| 6 | `S4_self_healing_v3_redesign` | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `951.1` | `1,226` | `92` | `1,318` |
| 7 | `S4_self_healing_v3_redesign` | `repairer` | `meta/muse-ember-1.1:free` | `2,249.4` | `2,030` | `491` | `2,521` |
| 8 | `S4_self_healing_v3_redesign` | `canary` | `nvidia/nemotron-3.5-super-vl:free` | `2,471.5` | `1,115` | `357` | `1,472` |
| | **Total** | | | | **`11,963`** | **`3,651`** | **`15,614`** |

---

## 4. Hygiene & Runtime Verification

- **Paid-Model Guard:** Active (`FAREN_ALLOW_PAID_MODELS` unset); `0` paid model calls across all 8 router calls.
- **Container Hygiene:** `docker ps -aq --filter label=faren.sandbox=1` returned `0` containers post-run.
- **Secret & Path Scrubbing:** Verified zero occurrences of OpenRouter API keys, mock tokens, or personal home paths in [`M7-live.results.json`](M7-live.results.json) and this report.
