# Faren — Project Status

- **Current Phase:** Core Spine — Milestone M0 (Walking Skeleton, Core Contracts & CI)
- **Active Milestone:** M0 (`writing-plans` → Fable plan review → worktree implementation)
- **Architecture Spec:** `docs/spec/architecture.md` (`Approved v1.1` by Fable 5.2 + Opus 5.5; `ADR-001` & `ADR-002` Accepted)
- **Repository:** `fatihaydost/faren` (private) · local checkout `<repo-root>`
- **Secrets path:** `~/.config/faren/.env` (chmod 600, OpenRouter key populated)

## Milestone Roadmap

| Milestone | Scope | Status |
|---|---|---|
| Phase 0 | `docs/spec/architecture.md` (`Approved v1`) | `done` |
| Brand | Brand Identity (`brand-identity`, Set A — Offset, `docs/brand/brand-identity/faren/kit/A/`) | `done` |
| Spike 1 | Hardened `--network=none` Docker sandbox + Option A File I/O + RAM load (`ADR-001` Approved) | `done` |
| Spike 2 | Patch-based `SourceSpec` structured output & `LLMRouter` fallback (`ADR-002` Approved) | `done` |
| M0 | Walking skeleton, SQLite WAL, core contracts, `FakeLLM`, SSE, Host/Origin guard, CI, neutral React shell | `in_progress` |
| M1 | Single-source LLM-free pipeline, SSRF guard, fixture site, diff + quarantine, live table (`design-taste-frontend`) | `pending` |
| M2 | Hardened `SandboxRunner`, `LLMRouter`, Explorer, replay + minimal canary graduation | `pending` |
| M3 | Analyst Agent (change-triggered), multi-source Radar, feedback capture, web alerts | `pending` |
| M4 | Playwright `browser` container + SSRF proxy, sandboxed PDF tier, Health/Canary/Repair | `pending` |
| M5 | Agent X-Ray, `SourceSpec` diff/edit/rollback, encrypted Secrets, full UI polish | `pending` |
| M6 | MCP server integration, non-blocking HITL approval queue, user-defined Skills | `pending` |
| M7 | Preference learning loop, Telegram notifications, template gallery, L5 evals | `pending` |

## Open Risks & Blockers

- **Brand Accent Distinction (pre-M1):** Set A `#E8412C` is `ΔE2000 2.1` from Visualping `#dd4b34`; measured crimson-vermilion alternative `#E0304E` (`ΔE 11.4`, `4.11:1`) queued for decision before wiring brand tokens in M1.
- **M4 Browser Seccomp & Isolation (provisional in `ADR-001` §6):** Run 30-min Playwright custom-seccomp probe + gateway-IP TCP negative test + tokenized browser control channel before finalizing `faren-browser`.
- **M2/M4 LLM Hardening (`ADR-002` R5–R6):** Enforce per-key RPM token bucket, reserve-then-settle persistent budgets, `Retry-After` pass-2 skip on `429`, zero host `exec()` of LLM code, and hardcoded-literal patch detection in M4 probation.
