# Faren — Project Status

- **Current Phase:** Phase 0b — Pre-M0 Spikes (`Spike 1` & `Spike 2` in parallel worktrees) + Parallel Brand Identity
- **Active Milestone:** Pre-M0 Spikes → `ADR-001` & `ADR-002`
- **Architecture Spec:** `docs/spec/architecture.md` (`Approved v1` by Fable 5.2 + Opus 5.5)
- **Repository:** `fatihaydost/faren` (private) · local checkout `<repo-root>`
- **Secrets path:** `~/.config/faren/.env` (chmod 600, OpenRouter key populated)

## Milestone Roadmap

| Milestone | Scope | Status |
|---|---|---|
| Phase 0 | `docs/spec/architecture.md` (`Approved v1`) | `done` |
| Brand | Brand Identity (`brand-identity`, Set A — Offset, `docs/brand/brand-identity/faren/kit/A/`) | `done` |
| Spike 1 | Hardened `--network=none` Docker sandbox + Option A File I/O + RAM load (`ADR-001` Approved) | `done` |
| Spike 2 | Patch-based `SourceSpec` structured output & `LLMRouter` fallback (`ADR-002`) | `in_progress` |
| M0 | Walking skeleton, SQLite WAL, core contracts, `FakeLLM`, SSE, Host/Origin guard, CI, neutral React shell | `pending` |
| M1 | Single-source LLM-free pipeline, SSRF guard, fixture site, diff + quarantine, live table (`design-taste-frontend`) | `pending` |
| M2 | Hardened `SandboxRunner`, `LLMRouter`, Explorer, replay + minimal canary graduation | `pending` |
| M3 | Analyst Agent (change-triggered), multi-source Radar, feedback capture, web alerts | `pending` |
| M4 | Playwright `browser` container + SSRF proxy, sandboxed PDF tier, Health/Canary/Repair | `pending` |
| M5 | Agent X-Ray, `SourceSpec` diff/edit/rollback, encrypted Secrets, full UI polish | `pending` |
| M6 | MCP server integration, non-blocking HITL approval queue, user-defined Skills | `pending` |
| M7 | Preference learning loop, Telegram notifications, template gallery, L5 evals | `pending` |

## Open Risks & Blockers

- Host laptop has ~4 GiB free RAM: Spike 1 verifies `2 sandboxes + 1 bare Playwright container` keeps `MemAvailable >= 1 GiB`.
- Spike 2 verifies live OpenRouter `:free` models meet patch reliability thresholds (`>= 90%` first-try, `>= 95%` with 1 fix retry, `0` truncation at 4096 tokens).
