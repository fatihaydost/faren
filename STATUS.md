# Faren — Project Status

- **Current Phase:** Core Spine — `M0`, `M1a`, `M2a`, `M2b` Complete · `M1b` Live Table UI In Progress
- **Active Milestone:** `M2b` `done` (merged `3e2961d`, `483` non-Docker + `15/15` real-Docker L3 + `6/6` L4 fixture + 2 offline `:free` L2 cassettes, `0 skipped`, Fable `APPROVE` + `impl-validator` `6/6 PASS`) → `M1b` (`faren-m1b`, Task 1 approved, Task 2 running)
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
| M2a | Hardened `DockerSandboxRunner` (`ADR-001 Amendment 1` flags, unified `def extract(reader, log)` ABI, `DispatchingSandboxRunner`, L3 real-Docker `0 skipped` + CI `l3-docker`) | `done` |
| M2b | Real `LLMRouter` (`ADR-002` + Amendment 1, SQLite budget ledger `0003`, RPM bucket, `Retry-After`, strict `:free` allowlist/slug/HTTPS guard, redaction, L2 cassettes) | `done` |
| M2c | Explorer Agent, independent Canary + grounding, literal-cheat guard, replay + probation → scripted (`$0`), preview approval UI | `pending` |
| M3 | Analyst Agent (change-triggered), multi-source Radar, `asyncio` scheduler, feedback capture, web alerts | `pending` |
| M4 | Playwright `browser` container + SSRF proxy, sandboxed PDF tier, Health/Canary/Repair, manual `rebaseline` | `pending` |
| M5 | Agent X-Ray, `SourceSpec` diff/edit/rollback, encrypted Secrets, full UI polish | `pending` |
| M6 | MCP server integration, non-blocking HITL approval queue, user-defined Skills | `pending` |
| M7 | Preference learning loop, Telegram notifications, template gallery, L5 evals | `pending` |

## Open Risks, Technical Debt & Blockers

- **M1b Notes (from Fable 5.2 M1a review):**
  - Surface clearly in UI when a source is in `needs_attention` due to `key_drift` that recovery in M1 requires site keys returning (manual `rebaseline` arrives in M4).
  - Keep `GET` endpoints strictly read-only (`Sec-Fetch-Site: same-site` without `Origin` is accepted on `GET`; mutating methods require `Origin` + `Content-Type: application/json`).
- **M2a Hardening Follow-ups (non-blocking minors from Fable 5.2 M2a review):**
  - Offload `prepare_run_dir`, `read_sandbox_outputs`, `cleanup_run_dir`, and `_sweep_stale_run_dirs` via `asyncio.to_thread` so large PDF snapshots do not stall SSE heartbeats (`m1`).
  - Persist built sandbox Image ID to data dir (or require `FAREN_SANDBOX_IMAGE_DIGEST`) and add single-instance `flock` / `:memory:` tempdir isolation on `run_base_dir` (`m2`, `m3`).
  - `L3 Docker Security` (`l3-docker`) GitHub branch protection required check deferred (Fable ruling, owner veto open — private personal Free-plan repo + external repo settings). Active process rule instead: before every merge to `main`, verify all CI jobs including `L3 Docker Security` are green on HEAD via `gh` and record run URL in merge/STATUS notes; enable required check if repo goes public or plan upgrades (`m8`).
- **M2b Hardening Follow-ups for M2c (non-blocking minors from Fable 5.2 M2b review `m1–m9`):**
  - When wiring `LLMRouter` / `OpenAICompatTransport` / `SqliteTokenBudgetStore` / redaction into FastAPI in M2c (`m1`): **never** leave `global_daily_token_budget=None` (if both caps are `None`, router skips reservation), install handler/`LogRecordFactory` redaction before first LLM call, share one monotonic clock between `KeyedRpmLimiter` and `LLMRouter`, and call `transport.aclose()` on shutdown.
  - Bound & sanitize validator self-correction feedback before feeding back to Explorer/Repairer models in M2c to close prompt-injection paths (`m8`).
  - Tighten `LLMRouter` exception wrapping (`TimeoutError` & `_finalize_reservation` DB errors -> `LLMRouterError` family, `m3`), redact non-`Authorization` secret headers (`x-api-key`, `Basic`, `m4`), consider `trust_env=False` `http_client` for `AsyncOpenAI` (`m6`), pin `openai<4` upper bound (`m7`), and address shared-DB concurrent process expiry alongside M2a `m3` single-instance `flock` (`m5`).
  - Re-evaluate conservative `estimated_prompt_tokens` timeout/cancel settlement if paid models are ever enabled (`m2`), and optionally move `cassette.py` under `faren/testing/` later (`m9`).
- **M3/M4 Queued Resilience Notes (from Fable 5.2 M1a review):**
  - Track consecutive `fetch_error` runs / backoff badge alongside `asyncio` scheduler in M3 (`last_run_status` on `SourceSummaryDTO` already exposes fetch errors in M1).
  - Add manual `rebaseline` action in M4 so permanently re-keyed sources recover cleanly after `key_drift` without returning to old keys.
  - Run 30-min Playwright custom-seccomp probe + gateway-IP TCP negative test + tokenized browser control channel before finalizing `faren-browser` (provisional in `ADR-001` §6).
