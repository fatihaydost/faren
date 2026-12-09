# Faren — Project Status

- **Current Phase:** Phase 0 — Architecture Spec (`docs/spec/architecture.md`) & Parallel Brand Identity
- **Active Milestone:** Pre-M0 (Architecture review + Spike 1 & Spike 2)
- **Repository:** `fatihaydost/faren` (private) · local checkout `<repo-root>`
- **Secrets path:** `~/.config/faren/.env` (chmod 600, never committed)

## Milestone Roadmap

| Milestone | Scope | Status |
|---|---|---|
| Phase 0 | `docs/spec/architecture.md` (Fable + Opus review) & Brand Identity (`brand-identity`) | `in_progress` |
| Spike 1 | Hardened `--network=none` Docker + Unix socket broker + `browser` container (`ADR-001`) | `pending` |
| Spike 2 | Patch-based structured output & multi-provider `LLMRouter` fallback (`ADR-002`) | `pending` |
| M0 | Walking skeleton, SQLite WAL, Pydantic contracts, `FakeLLM`, SSE, OpenAPI→TS React shell | `pending` |
| M1 | Single-source LLM-free pipeline, SSRF guard, fixture site, diff engine, live table | `pending` |
| M2 | Hardened `SandboxRunner`, `LLMRouter`, Explorer, replay-based graduation | `pending` |
| M3 | Analyst Agent (change-triggered), multi-source Radar, feedback capture, web alerts | `pending` |
| M4 | Playwright `browser` container, PDF tier, Health/Canary/Repair, isolated shadow test | `pending` |
| M5 | Agent X-Ray, Playbook diff/edit/rollback, encrypted Secrets, model settings | `pending` |
| M6 | MCP server integration, non-blocking HITL approval queue, user-defined Skills | `pending` |
| M7 | Preference learning loop, Telegram notifications, template gallery, polish | `pending` |

## Open Risks & Blockers

- Live OpenRouter/LLM API key needed in `~/.config/faren/.env` for Spike 2 live run and L2/L5 tests.
- Host laptop has ~4 GiB free RAM: enforce global semaphore (max 1 browser render + max 2 sandboxes).
