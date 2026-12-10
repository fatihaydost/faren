# Faren — Project Status

- **Current Phase:** Core Spine — `M0`, `M1a`, `M2a`, `M2b` (+ M2a/M2b Hardening) Complete · `M1b` Live Table UI Finishing (`Task 9` Next)
- **Active Milestone:** `M2a/M2b` deferred hardening (`m1–m3` / `m3–m7`) `done` (merged `f134baf`, `491` non-Docker + `15/15` real-Docker L3 + `6/6` L4 fixture + 2 offline `:free` L2 cassettes, `0 skipped`, Fable `APPROVE` + Opus `WARN` merge-ready, CI `https://github.com/fatihaydost/faren/actions/runs/48511079356`) → `M1b` (`faren-m1b`, Tasks 1–8 approved + Tasks 1–6 minors cleaned, `173/173` Vitest green, Task 9 next)
- **Architecture Spec:** `docs/spec/architecture.md` (`Approved v1.4` — technical gate + product approval by Fable under owner delegation, owner veto open; `ADR-001` + Amendment 1 & `ADR-002` + Amendment 1 Accepted)
- **Repository:** `fatihaydost/faren` (private) · local checkout `<repo-root>`
- **Secrets path:** `~/.config/faren/.env` (chmod 600, OpenRouter key populated)

## Milestone Roadmap

| Milestone | Scope | Status |
|---|---|---|
| Phase 0 | `docs/spec/architecture.md` (`Approved v1.4` + `ADR-001`/`002` Amendment 1) | `done` |
| Brand | Brand Identity (`brand-identity`, Set A — Offset, `#1D4B43` / `#F4F6F5` / `#E0304E`, `docs/brand/brand-identity/faren/kit/A/`) | `done` |
| Spike 1 | Hardened `--network=none` Docker sandbox + Option A File I/O + RAM load (`ADR-001` Approved) | `done` |
| Spike 2 | Patch-based `SourceSpec` structured output & `LLMRouter` fallback (`ADR-002` Approved) | `done` |
| M0 | Walking skeleton, SQLite WAL, core contracts, `FakeLLM`, SSE, Host/Origin guard, CI, neutral React shell | `done` |
| M1a | Single-source LLM-free pipeline, default-deny SSRF + TLS SNI, snapshot store/retention, breakable fixture site, pure diff + quarantine, M1 health, REST+SSE, `uv run faren demo` | `done` |
| M1b | Brand tokens (`Offset` light+dark via `prefers-color-scheme`, no manual toggle), self-hosted `Atkinson Hyperlegible Next` `.woff2`, Live Table + Change Feed UI (`docs/design/M1-live-table.md` locked by Fable, owner veto open) | `in_progress` |
| M2a | Hardened `DockerSandboxRunner` (`ADR-001 Amendment 1` flags, unified `def extract(reader, log)` ABI, `DispatchingSandboxRunner`, L3 real-Docker `0 skipped` + CI `l3-docker`; `m1–m3` hardening closed in `f134baf`) | `done` |
| M2b | Real `LLMRouter` (`ADR-002` + Amendment 1, SQLite budget ledger `0003`, RPM bucket, `Retry-After`, strict `:free` allowlist/slug/HTTPS guard, redaction, L2 cassettes; `m3–m7` hardening closed in `f134baf`) | `done` |
| M2c | Explorer Agent, independent Canary + grounding, literal-cheat guard, replay + probation → scripted (`$0`), preview approval UI | `pending` |
| M3 | Analyst Agent (change-triggered), multi-source Radar, `asyncio` scheduler, feedback capture, web alerts | `pending` |
| M4 | Playwright `browser` container + SSRF proxy, sandboxed PDF tier, Health/Canary/Repair, manual `rebaseline` | `pending` |
| M5 | Agent X-Ray, `SourceSpec` diff/edit/rollback, encrypted Secrets, full UI polish | `pending` |
| M6 | MCP server integration, non-blocking HITL approval queue, user-defined Skills | `pending` |
| M7 | Preference learning loop, Telegram notifications, template gallery, L5 evals | `pending` |

## Open Risks, Technical Debt & Blockers

- **Active CI Process Rule (Fable `m8`, owner veto open):**
  - `L3 Docker Security` (`l3-docker`) GitHub branch protection required check deferred (private personal Free-plan repo + external repo settings). Before every merge to `main`, verify all CI jobs including `L3 Docker Security` are green on HEAD via `gh` and record run URL in merge/STATUS notes; enable required check if repo goes public or plan upgrades.
- **M1b Notes (from Fable 5.2 M1a review):**
  - Surface clearly in UI when a source is in `needs_attention` due to `key_drift` that recovery in M1 requires site keys returning (manual `rebaseline` arrives in M4).
  - Keep `GET` endpoints strictly read-only (`Sec-Fetch-Site: same-site` without `Origin` is accepted on `GET`; mutating methods require `Origin` + `Content-Type: application/json`).
- **M2c Wiring & Carryover Notes (from Fable 5.2 & Opus 5.5 M2a/M2b/Hardening reviews):**
  - **M2b `m1` (M2c FastAPI wiring):** Never leave `global_daily_token_budget=None` (if both caps are `None`, router skips reservation), install handler/`LogRecordFactory` redaction before first LLM call, share one monotonic clock between `KeyedRpmLimiter` and `LLMRouter`, and call `transport.aclose()` on shutdown.
  - **M2b `m8` (M2c Explorer/Repairer):** Bound & sanitize validator self-correction feedback before feeding back to Explorer/Repairer models to close prompt-injection paths.
  - **Carryover non-blocking minors from `chore/m2ab-hardening` (`f134baf`):**
    - Startup pin visibility (`m3`): log active sandbox Image ID pin source (`env`/`file`/`none`) at startup and surface in `/api/health` when M2c opens OpenAPI.
    - Lock UX & scope (`m4`, `W-c`, `W-d`): lock `run_base_dir` if explicitly separated from `data_dir`, format `InstanceLockError` cleanly in CLI without raw traceback, add unit tests for `demo.py` pre-seed lock and `prepare_run_dir` cancel cleanup, and `fsync` parent dir after atomic Image ID pin write (`m7`).
    - Cassette/redaction defense-in-depth (`n1–n4`, `W-a`): catch quoted/unquoted `api-key` and backslash-escaped secret values in `assert_cassette_json_safe`, tighten prose `"authorization:"` edge case, and evaluate base64-shaped headerless `Basic` detection if needed.
    - Note on `test_l3_neg_sec_6_infinite_loop_timeout_distinguished_from_oom` (`W-b`): timeout raised `2.0s -> 3.0s` (bounds `1.8..4.5s -> 2.8..6.0s`) in `3fc3942` to eliminate post-OOM startup flakiness while tightening upper ratio (`2.25x -> 2x`); passed `3/3` full local Docker runs + CI `48511079356`.
  - Re-evaluate conservative `estimated_prompt_tokens` timeout/cancel settlement if paid models are ever enabled (`m2`), and optionally move `cassette.py` under `faren/testing/` later (`m9`).
- **M3/M4 Queued Resilience Notes (from Fable 5.2 M1a review):**
  - Track consecutive `fetch_error` runs / backoff badge alongside `asyncio` scheduler in M3 (`last_run_status` on `SourceSummaryDTO` already exposes fetch errors in M1).
  - Add manual `rebaseline` action in M4 so permanently re-keyed sources recover cleanly after `key_drift` without returning to old keys.
  - Run 30-min Playwright custom-seccomp probe + gateway-IP TCP negative test + tokenized browser control channel before finalizing `faren-browser` (provisional in `ADR-001` §6).
