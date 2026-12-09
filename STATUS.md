# Faren — Project Status

- **Current Phase:** Core Spine — Milestone M1 Next (Single-Source LLM-Free Pipeline, Breakable Fixture Site & Live Table)
- **Active Milestone:** M0 `done` → M1 `next` (`writing-plans` → Fable plan review → worktree implementation)
- **Architecture Spec:** `docs/spec/architecture.md` (`Approved v1.2` by Fable 5.2 + Opus 5.5; `ADR-001` & `ADR-002` Accepted)
- **Repository:** `fatihaydost/faren` (private) · local checkout `<repo-root>`
- **Secrets path:** `~/.config/faren/.env` (chmod 600, OpenRouter key populated)

## Milestone Roadmap

| Milestone | Scope | Status |
|---|---|---|
| Phase 0 | `docs/spec/architecture.md` (`Approved v1`) | `done` |
| Brand | Brand Identity (`brand-identity`, Set A — Offset, `#1D4B43` / `#F4F6F5` / `#E0304E`, `docs/brand/brand-identity/faren/kit/A/`) | `done` |
| Spike 1 | Hardened `--network=none` Docker sandbox + Option A File I/O + RAM load (`ADR-001` Approved) | `done` |
| Spike 2 | Patch-based `SourceSpec` structured output & `LLMRouter` fallback (`ADR-002` Approved) | `done` |
| M0 | Walking skeleton, SQLite WAL, core contracts, `FakeLLM`, SSE, Host/Origin guard, CI, neutral React shell | `done` |
| M1 | Single-source LLM-free pipeline, SSRF guard, fixture site, diff + quarantine, live table (`design-taste-frontend`) | `next` |
| M2 | Hardened `SandboxRunner`, `LLMRouter`, Explorer, replay + minimal canary graduation | `pending` |
| M3 | Analyst Agent (change-triggered), multi-source Radar, feedback capture, web alerts | `pending` |
| M4 | Playwright `browser` container + SSRF proxy, sandboxed PDF tier, Health/Canary/Repair | `pending` |
| M5 | Agent X-Ray, `SourceSpec` diff/edit/rollback, encrypted Secrets, full UI polish | `pending` |
| M6 | MCP server integration, non-blocking HITL approval queue, user-defined Skills | `pending` |
| M7 | Preference learning loop, Telegram notifications, template gallery, L5 evals | `pending` |

## Open Risks, Technical Debt & Blockers

- **M0 Deferred Minor Debts (tracked from Fable 5.2 whole-branch review):**
  1. `SourceSpec` and `SandboxRequest` can be hardened with `frozen=True` when mutation guarantees are needed across async tasks (M1/M2).
  2. Disallow `float` fields in `record_key` (or canonicalize `1` vs `1.0` string formatting) before M1 persists record keys to SQLite; enforce timezone-aware `SSEEvent.ts` and add per-event discriminated SSE payload models in M1.
  3. Keep `GET` endpoints strictly read-only (`Sec-Fetch-Site: same-site` without `Origin` is accepted on `GET`).
  4. `db.py` contains an untested `autocommit=True` helper branch (`_apply_single_migration`); keep or trim when M1 adds `0002_core_tables.sql`.
  5. `LocalTestRunner` runs sync callables directly (cannot interrupt blocking sync loops with `wait_for`) and uses `(bundle, log)` rather than the container `read_snapshot()`/`emit()` SDK surface — verify parity with `DockerSandboxRunner` via a shared contract test suite in M2 (and scope Task 9's static AST `subprocess`/`docker` audit away from `docker_runner.py`).
- **M3/M4 Queued Resilience Notes (from Fable 5.2 M1a plan review):**
  - Track consecutive `fetch_error` runs / backoff badge in M3 (`last_run_status` + `last_error_message` already surface fetch errors in M1).
  - Add manual `rebaseline` action in M4 so permanently re-keyed sources can recover cleanly after `key_drift` without returning to old keys.
- **M2/M4 LLM Hardening (`ADR-002` R5–R6):** Enforce per-key RPM token bucket, reserve-then-settle SQLite-persisted budgets, `Retry-After` pass-2 skip on `429`, zero host `exec()` of LLM code, and hardcoded-literal patch detection in M4 probation.
- **M4 Browser Seccomp & Isolation (provisional in `ADR-001` §6):** Run 30-min Playwright custom-seccomp probe + gateway-IP TCP negative test + tokenized browser control channel before finalizing `faren-browser`.
