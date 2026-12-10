# Faren — Project Status

- **Current Phase:** Core Spine — `M1a` & `M2a` Complete · `M1b` Design Locked & Plan In Review · `M2b` Task 9 Finalizing
- **Active Milestone:** `M2b` (`faren-m2b`, Tasks 1–8 approved incl. 2 live `:free` cassettes = 637 tok; Task 9 running) → `M1b` (`docs/design/M1-live-table.md` locked by Fable under owner delegation; `docs/plans/M1b-live-table-ui.md` in Fable plan review)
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
| M1b | Brand tokens (`Offset` light+dark via `prefers-color-scheme`, no manual toggle), self-hosted `Atkinson Hyperlegible Next` `.woff2`, Live Table + Change Feed UI (`docs/design/M1-live-table.md` locked by Fable, owner veto open) | `plan_review` |
| M2a | Hardened `DockerSandboxRunner` (`ADR-001 Amendment 1` flags, unified `def extract(reader, log)` ABI, `DispatchingSandboxRunner`, L3 real-Docker `0 skipped` + CI `l3-docker`) | `done` |
| M2b | Real `LLMRouter` (`ADR-002` + Amendment 1, SQLite budget ledger `0003`, RPM bucket, `Retry-After`, `:free` paid-model guard, redaction, L2 cassettes) | `in_progress` |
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
- **M2b Active Notes (`faren-m2b`):**
  - Tasks 1–8 complete & individually reviewed (Task 8 `:free` live cassettes recorded under explicit owner approval: `meta/muse-ember-1.1:free` 315 tok + `nvidia/nemotron-3.5-super-vl:free` 322 tok = 637 tok total, 0 paid, 0 secrets). Task 9 (startup lifespan expiry + full gate) in progress.
- **M3/M4 Queued Resilience Notes (from Fable 5.2 M1a review):**
  - Track consecutive `fetch_error` runs / backoff badge alongside `asyncio` scheduler in M3 (`last_run_status` on `SourceSummaryDTO` already exposes fetch errors in M1).
  - Add manual `rebaseline` action in M4 so permanently re-keyed sources recover cleanly after `key_drift` without returning to old keys.
  - Run 30-min Playwright custom-seccomp probe + gateway-IP TCP negative test + tokenized browser control channel before finalizing `faren-browser` (provisional in `ADR-001` §6).
