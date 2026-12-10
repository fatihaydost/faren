# Faren — Project Status

- **Current Phase:** Core Spine — `M0`, `M1a`, `M1b`, `M2a`, `M2b` (+ M2a/M2b Hardening), `M2c` Complete · `M3` Analyst, Multi-Source Radar & Scheduler Next
- **Active Milestone:** `M2c` Explorer Agent, Independent Canary, Replay Graduation & Preview Approval UI `done` (merged `1bd9ada`, `592` non-Docker + `7/7` L4 fixture + `18/18` real-Docker L3/L4 + `247/247` Vitest + `0` OpenAPI/TS drift, `0 skipped`, live OpenRouter `:free` graduation verified `$0.00` in `docs/evals/M2-live.md` + `docs/evals/M2-live.results.json`, Brave CDP + Firefox 161 `tr-TR` light/dark desktop & `360px` mobile verified with `0` console errors / `0` external requests, Fable 5.2 `APPROVE` + `I1` closed in `396bce0` + Opus 5.5 `impl-validator` `WARN` [0 blockers, `W2`/`W4` closed in `396bce0`], CI `https://github.com/fatihaydost/faren/actions/runs/48654293136`) → `M3` Analyst Agent, Multi-Source Radar & `asyncio` Scheduler next
- **Architecture Spec:** `docs/spec/architecture.md` (`Approved v1.5` — technical gate + product approval by Fable under owner delegation, owner veto open; `ADR-001` + Amendment 1 & `ADR-002` + Amendment 1 Accepted; `docs/design/M2c-explorer-approval.md` Approved)
- **Repository:** `fatihaydost/faren` (private) · local checkout `<repo-root>`
- **Secrets path:** `~/.config/faren/.env` (chmod 600, OpenRouter key populated)

## Milestone Roadmap

| Milestone | Scope | Status |
|---|---|---|
| Phase 0 | `docs/spec/architecture.md` (`Approved v1.5` + `ADR-001`/`002` Amendment 1) | `done` |
| Brand | Brand Identity (`brand-identity`, Set A — Offset, `#1D4B43` / `#F4F6F5` / `#E0304E`, `docs/brand/brand-identity/faren/kit/A/`) | `done` |
| Spike 1 | Hardened `--network=none` Docker sandbox + Option A File I/O + RAM load (`ADR-001` Approved) | `done` |
| Spike 2 | Patch-based `SourceSpec` structured output & `LLMRouter` fallback (`ADR-002` Approved) | `done` |
| M0 | Walking skeleton, SQLite WAL, core contracts, `FakeLLM`, SSE, Host/Origin guard, CI, neutral React shell | `done` |
| M1a | Single-source LLM-free pipeline, default-deny SSRF + TLS SNI, snapshot store/retention, breakable fixture site, pure diff + quarantine, M1 health, REST+SSE, `uv run faren demo` | `done` |
| M1b | Brand tokens (`Offset` light+dark via `prefers-color-scheme`, no manual toggle), self-hosted `Atkinson Hyperlegible Next` `.woff2`, Live Table + Change Feed UI (`docs/design/M1-live-table.md` locked by Fable, owner veto open; merged `f40b839`) | `done` |
| M2a | Hardened `DockerSandboxRunner` (`ADR-001 Amendment 1` flags, unified `def extract(reader, log)` ABI, `DispatchingSandboxRunner`, L3 real-Docker `0 skipped` + CI `l3-docker`; `m1–m3` hardening closed in `f134baf`) | `done` |
| M2b | Real `LLMRouter` (`ADR-002` + Amendment 1, SQLite budget ledger `0003`, RPM bucket, `Retry-After`, strict `:free` allowlist/slug/HTTPS guard, redaction, L2 cassettes; `m3–m7` hardening closed in `f134baf`) | `done` |
| M2c | Explorer Agent (`0004` crash-safe `foreign_keys_off` migration, primary-subtree DOM cleaner + off-loop `to_thread`, folded-AST memorization gate, bounded 8-turn/120k-token/180s loop), independent DOM Canary + grounding + `exclude_target_names`, spec-scoped probation → `scripted` (`$0`), verification-only replay, `sandbox_unavailable` status, and Turkish Preview Approval / Probation UI (`docs/design/M2c-explorer-approval.md`; merged `1bd9ada`) | `done` |
| M3 | Analyst Agent (change-triggered), multi-source Radar, `asyncio` scheduler, feedback capture, web alerts | `pending` |
| M4 | Playwright `browser` container + SSRF proxy, sandboxed PDF tier, Health/Canary/Repair, manual `rebaseline` | `pending` |
| M5 | Agent X-Ray, `SourceSpec` diff/edit/rollback, encrypted Secrets, full UI polish | `pending` |
| M6 | MCP server integration, non-blocking HITL approval queue, user-defined Skills | `pending` |
| M7 | Preference learning loop, Telegram notifications, template gallery, L5 evals | `pending` |

## Open Risks, Technical Debt & Blockers

- **Active CI Process Rule (Fable `m8`, owner veto open):**
  - `L3 Docker Security` (`l3-docker`) GitHub branch protection required check deferred (private personal Free-plan repo + external repo settings). Before every merge to `main`, verify all CI jobs including `L3 Docker Security` are green on HEAD via `gh` and record run URL in merge/STATUS notes; enable required check if repo goes public or plan upgrades.
  - Note on local Docker stress tests (Fable/Opus `W1`): under heavy host CPU/swap load (load average 6–13), `test_l3_60_runs_zero_orphans_and_sigkill_reaper_recovery` and `test_sandbox_runner_shared_contract[docker]` can hit per-run timeout margins; both pass cleanly at normal load (`18/18` locally and `100%` green on CI `48654293136`). Track timeout-margin stabilization separately if CI ever flakes.
- **Open Owner Hardware Check (M1b `n4` / M2c `D6`):**
  - Real Android phone verification over USB (`adb reverse tcp:5173 tcp:5173 && adb reverse tcp:8000 tcp:8000`) remained unexecuted because `adb devices` had no attached phone during M1b Task 10 and M2c Task 9. Verify M1b + M2c views on real phone hardware (dark-mode diff pill contrast, `#F8606F` legibility, mobile preview/Canary diff cards) without loosening localhost guards.
- **M3 Queued Notes (Scheduler, Analyst & Multi-Source Radar):**
  - **M1b `m1`:** SSE full refresh resets `records` and `changeEvents` to page 1 (first 50) — preserve loaded pagination window / scroll position once the `asyncio` scheduler runs periodically.
  - **M1a resilience:** Track consecutive `fetch_error` runs / backoff badge alongside the `asyncio` scheduler (`last_run_status` already exposes fetch errors).
  - **M2c `m9`:** Repeated controls on an unchanged page during `probation` append `unchanged_skipped` rows per run; deduplicate or prune once the periodic scheduler runs.
  - **M2c `m14`:** Direct API `POST /api/sources/{id}/re-explore` immediately demotes a `scripted` source to `exploring` (consistent with spec state machine; UI restricts it to `exploring`). Review safeguards before exposing API-driven re-exploration in M3+ automation.
  - **M2c plan note:** Add a per-fingerprint daily cap for repeated `inconclusive` Canary retries once the `asyncio` scheduler runs periodically.
  - **M2c `m1` / `m7` / `m10` (quick backend hygiene in M3):** Pass `target_secrets` to `CanaryVerifier` in `SourceRunOrchestrator` (`m1`); map `SandboxConfigurationError` explicitly in `POST /replay` (`m7`); clear or align `last_run_at` when schema-reset approval resets baseline/records (`m10`).
- **M4 Queued Notes (Browser Tier, Health Canary & Repair):**
  - Add manual `rebaseline` action so permanently re-keyed sources recover cleanly after `key_drift` without returning to old keys.
  - Run 30-min Playwright custom-seccomp probe + gateway-IP TCP negative test + tokenized browser control channel before finalizing `faren-browser` (provisional in `ADR-001` §6).
  - Health Canary covers memorizing/obfuscated extractors (including transformed literals such as reversed slices `[::-1]`, Opus `W3`) that return unchanged output despite page changes.
  - **M2c `m2` / `m6` / `m11` (agent ergonomics):** Consider promoting a valid candidate on final turn 8 (`m2`), caching parsed/cleaned DOM per explore session so repeated `inspect` calls on `>1 MB` pages do not re-parse (`m6`), and capping Explorer-proposed `min_records` at half the sample count (`m11`).
- **M5 Queued Notes (UI, A11y & Code Hygiene Polish):**
  - **M1b `m4`:** Use semantic headings for ChangeFeed run groups, evaluate `tabIndex={0}` on `tabpanel`s, add live-region text for mobile SSE status dot changes, and announce live incoming changes for screen readers.
  - **M1b `m5`:** Review light-mode `--faint` (`#6E7573`) on `--bg` (`4.34:1` on mobile cards; `4.71:1` on desktop `--surface`) and `--border` non-text contrast (`1.36:1`); dark mode pairs are all `>= 4.69:1`.
  - **M1b `m9` / `W4` / `W6` (`m7`) & M2c `m8` / Opus `W5`:** Consolidate duplicated `sanitizeSingleLine` & `TR_COUNT_FORMATTER` into `format.ts`, soften dark-mode danger/incident card fill (`10-canary-failed-mobile-dark.png`), remove dangling mobile meta `·` separator (`05`/`10`), and add `@media (forced-colors: active)` outline fallback for `.search`.
  - **M2c `m5`:** Evaluate adding lightweight confirmation on `Kaynağı sil` for unapproved drafts (currently 1-click below `İptal et` on mobile, vs two-step confirmation on schema reset).
- **Deferred Minor Cleanup Notes (non-blocking, opportunistic):**
  - **M2b `m2` / `m9` / `n3–n4`:** Re-evaluate conservative `estimated_prompt_tokens` timeout/cancel settlement if paid models are ever enabled (`m2`); optionally move `cassette.py` under `faren/testing/` (`m9`); tighten prose `"authorization:"` edge case (`n3`) and headerless `Basic` detection (`n4`).
  - **M2c `m3` / `m4`:** Skip `.pre-0004.bak` creation on empty fresh installs (or document cleanup, `m3`); replace `isinstance(llm, ForbiddenLLM)` in production `app.py`/`service.py` with a protocol/marker attribute so production code has zero `faren.testing` imports (`m4`).
  - **M2c `m13`:** `docs/evals/M2-live.md` + `docs/evals/M2-live.results.json` report a single 6-phase L5-lite live OpenRouter `:free` run on the local scholarship fixture; broader multi-site external L5 evals belong in M7.
- **Closed in M2c (`1bd9ada`):**
  - M1b carryovers: `m2` (server-derived `latest_run_summary`), `m3` (`FieldDef.label`), `m8`/`W3` (active-first `ORDER BY status ASC, record_key ASC` + cursor v2), `m11` (monotonic `last_run_at` on `sweep_stale_running`), `m12` (exhaustive TS enum validators + `sandbox_unavailable`), `W2` (ruling recorded in `M2c-explorer-approval.md` `D4`).
  - M2b carryovers: `m1` (FastAPI lifespan `LLMRouter` wiring + non-None global budget + redaction + shared clock + `aclose`), `m3` (`sandbox_image_pin_source` log + `/api/health`), `m4` (separate `run_base_dir` lock + clean CLI `InstanceLockError`), `m7` (parent-dir `fsync`), `m8` (bounded untrusted dry-run feedback), `n1`–`n2` (quoted/backslash redaction + linear ReDoS-free regex).
