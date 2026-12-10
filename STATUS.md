# Faren — Project Status

- **Current Phase:** Core Spine — `M1a` & `M2a` Complete · `M1b` Static Previews Ready (Awaiting Owner Pick) · `M2b` Router In Progress
- **Active Milestone:** `M2a` `done` (merged & verified on `main`, `437` non-Docker + `15/15` real-Docker L3 + `6/6` L4 fixture + `21` frontend, `0 skipped`) → `M2b` (`faren-m2b`, Tasks 1–7 + 9 offline; Task 8 live cassette recording queued for owner approval)
- **Architecture Spec:** `docs/spec/architecture.md` (`Approved v1.4` technical gate by Fable 5.2 + Opus 5.5; `ADR-001` + Amendment 1 & `ADR-002` + Amendment 1 Accepted; owner v1.4 product sign-off queued)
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
| M1b | Brand tokens, self-hosted `Atkinson Hyperlegible Next`, Live Table + Change Cards UI (3 static desktop+mobile previews ready for owner selection) | `awaiting_design_pick` |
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
  - Add `L3 Docker Security` (`l3-docker`) to GitHub repository branch protection required checks (`m8`).
- **M2b Active Notes (`faren-m2b`):**
  - Execute Tasks 1–7 + Task 9 (100% offline/local — zero external API calls); hold Task 8 live `@pytest.mark.llm_live` OpenRouter cassette recording until explicit owner approval in the morning.
- **M3/M4 Queued Resilience Notes (from Fable 5.2 M1a review):**
  - Track consecutive `fetch_error` runs / backoff badge alongside `asyncio` scheduler in M3 (`last_run_status` on `SourceSummaryDTO` already exposes fetch errors in M1).
  - Add manual `rebaseline` action in M4 so permanently re-keyed sources recover cleanly after `key_drift` without returning to old keys.
  - Run 30-min Playwright custom-seccomp probe + gateway-IP TCP negative test + tokenized browser control channel before finalizing `faren-browser` (provisional in `ADR-001` §6).
