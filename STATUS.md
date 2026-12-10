# Faren — Project Status

- **Current Phase:** Core Spine — `M1a` Complete · `M1b` Static Previews Ready (Awaiting Owner Pick) · `M2a`/`M2b` Backend Next
- **Active Milestone:** `M1a` `done` (merged & verified on `main`, `370` backend + `21` frontend + `6/6` L4 fixture, `0 skipped`) → `M2a`/`M2b` (`spec v1.4` + `ADR-002 Amendment 1` → `writing-plans` → Fable approval)
- **Architecture Spec:** `docs/spec/architecture.md` (`Approved v1.3` by Fable 5.2 + Opus 5.5; `ADR-001` & `ADR-002` Accepted)
- **Repository:** `fatihaydost/faren` (private) · local checkout `<repo-root>`
- **Secrets path:** `~/.config/faren/.env` (chmod 600, OpenRouter key populated)

## Milestone Roadmap

| Milestone | Scope | Status |
|---|---|---|
| Phase 0 | `docs/spec/architecture.md` (`Approved v1.3`) | `done` |
| Brand | Brand Identity (`brand-identity`, Set A — Offset, `#1D4B43` / `#F4F6F5` / `#E0304E`, `docs/brand/brand-identity/faren/kit/A/`) | `done` |
| Spike 1 | Hardened `--network=none` Docker sandbox + Option A File I/O + RAM load (`ADR-001` Approved) | `done` |
| Spike 2 | Patch-based `SourceSpec` structured output & `LLMRouter` fallback (`ADR-002` Approved) | `done` |
| M0 | Walking skeleton, SQLite WAL, core contracts, `FakeLLM`, SSE, Host/Origin guard, CI, neutral React shell | `done` |
| M1a | Single-source LLM-free pipeline, default-deny SSRF + TLS SNI, snapshot store/retention, breakable fixture site, pure diff + quarantine, M1 health, REST+SSE, `uv run faren demo` | `done` |
| M1b | Brand tokens, self-hosted `Atkinson Hyperlegible Next`, Live Table + Change Cards UI (3 static desktop+mobile previews ready for owner selection) | `awaiting_design_pick` |
| M2a | Hardened `DockerSandboxRunner` (`ADR-001` flags, harness ABI, L3 real-Docker `0 skipped` + CI `l3-docker`, runner dispatch) | `next` |
| M2b | Real `LLMRouter` (`ADR-002` R1–R6, SQLite budget ledger `0003`, RPM bucket, `Retry-After`, `:free` paid-model guard, redaction, L2 cassettes) | `next` |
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
- **M2a/M2b Queued Notes (from M0/M1a reviews & Opus M2 checklist):**
  - Unify extractor ABI to `def extract(reader, log) -> list[dict]` (`spec v1.4` + `ADR-002 Amendment 1`) and join `DockerSandboxRunner` into `test_sandbox_contract.py` (scoping static `subprocess`/`docker` AST audit cleanly away from `docker_runner.py`).
  - Route `ExtractorSpec.kind` (`builtin` → `BuiltinExtractorRunner`, `code` → `DockerSandboxRunner`) cleanly in a single dispatcher (resolving Fable M1a m9).
  - Enforce `:free`-only paid-model guard (unless `FAREN_ALLOW_PAID_MODELS=1`), SQLite `0003` reserve-then-settle `llm_budget_ledger` with startup stale-reservation release, in-memory per-key RPM bucket, `Retry-After` pass-2 discipline, and API key redaction tests (`ADR-002` R5–R6).
- **M3/M4 Queued Resilience Notes (from Fable 5.2 M1a review):**
  - Track consecutive `fetch_error` runs / backoff badge alongside `asyncio` scheduler in M3 (`last_run_status` on `SourceSummaryDTO` already exposes fetch errors in M1).
  - Add manual `rebaseline` action in M4 so permanently re-keyed sources recover cleanly after `key_drift` without returning to old keys.
  - Run 30-min Playwright custom-seccomp probe + gateway-IP TCP negative test + tokenized browser control channel before finalizing `faren-browser` (provisional in `ADR-001` §6).
