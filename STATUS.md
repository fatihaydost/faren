# Faren — Project Status

- **Current Phase:** Core Spine MVP Complete (`M0`, `M1a`, `M1b`, `M2a`, `M2b` + Hardening, `M2c`, `M3`) · `M4` Browser Tier, Sandboxed PDF, Health Canary & Repair Next
- **Active Milestone:** `M3` Change-Triggered Analyst Agent, Multi-Source Radar, `asyncio` Scheduler, Feedback Capture & Web Alerts `done` (merged `433c237`, `710` non-Docker + `10/10` L4 fixture + `19/19` real-Docker L3/L4 + `306/306` Vitest + `0` OpenAPI/TS drift, `0 skipped`, live OpenRouter `:free` multi-source eval verified `$0.00` in `docs/evals/M3-live.md` + `docs/evals/M3-live.results.json`, Brave CDP Desktop `1440×900` & Mobile `360×800` Light/Dark + Firefox 161 `tr-TR` Light/Dark verified with `0` console errors / `0` external requests / `0` overflow / `0` controls `<44px`, Fable 5.2 unconditional `APPROVE` [`0` Critical / `0` Important / `11` Minor] + Opus 5.5 `impl-validator` `WARN` [0 blockers; `W1`/`m2` M3 Turkish API error localization closed in `d281073`], CI `https://github.com/fatihaydost/faren/actions/runs/48694511826`) → `M4` Playwright `faren-browser` + SSRF proxy, PDF tier, Health/Canary/Repairer & manual `rebaseline` next
- **Architecture Spec:** `docs/spec/architecture.md` (`Approved v1.6` — technical gate + product approval by Fable under owner delegation, owner veto open; `ADR-001` + Amendment 1 & `ADR-002` + Amendment 1 Accepted; `docs/design/M2c-explorer-approval.md` & `docs/design/M3-radar-analyst.md` Approved)
- **Repository:** `fatihaydost/faren` (private) · local checkout `<repo-root>`
- **Secrets path:** `~/.config/faren/.env` (chmod 600, OpenRouter key populated)

## Milestone Roadmap

| Milestone | Scope | Status |
|---|---|---|
| Phase 0 | `docs/spec/architecture.md` (`Approved v1.6` + `ADR-001`/`002` Amendment 1) | `done` |
| Brand | Brand Identity (`brand-identity`, Set A — Offset, `#1D4B43` / `#F4F6F5` / `#E0304E`, `docs/brand/brand-identity/faren/kit/A/`) | `done` |
| Spike 1 | Hardened `--network=none` Docker sandbox + Option A File I/O + RAM load (`ADR-001` Approved) | `done` |
| Spike 2 | Patch-based `SourceSpec` structured output & `LLMRouter` fallback (`ADR-002` Approved) | `done` |
| M0 | Walking skeleton, SQLite WAL, core contracts, `FakeLLM`, SSE, Host/Origin guard, CI, neutral React shell | `done` |
| M1a | Single-source LLM-free pipeline, default-deny SSRF + TLS SNI, snapshot store/retention, breakable fixture site, pure diff + quarantine, M1 health, REST+SSE, `uv run faren demo` | `done` |
| M1b | Brand tokens (`Offset` light+dark via `prefers-color-scheme`, no manual toggle), self-hosted `Atkinson Hyperlegible Next` `.woff2`, Live Table + Change Feed UI (`docs/design/M1-live-table.md` locked by Fable, owner veto open; merged `f40b839`) | `done` |
| M2a | Hardened `DockerSandboxRunner` (`ADR-001 Amendment 1` flags, unified `def extract(reader, log)` ABI, `DispatchingSandboxRunner`, L3 real-Docker `0 skipped` + CI `l3-docker`; `m1–m3` hardening closed in `f134baf`) | `done` |
| M2b | Real `LLMRouter` (`ADR-002` + Amendment 1, SQLite budget ledger `0003`, RPM bucket, `Retry-After`, strict `:free` allowlist/slug/HTTPS guard, redaction, L2 cassettes; `m3–m7` hardening closed in `f134baf`) | `done` |
| M2c | Explorer Agent (`0004` crash-safe `foreign_keys_off` migration, primary-subtree DOM cleaner + off-loop `to_thread`, folded-AST memorization gate, bounded 8-turn/120k-token/180s loop), independent DOM Canary + grounding + `exclude_target_names`, spec-scoped probation → `scripted` (`$0`), verification-only replay, `sandbox_unavailable` status, and Turkish Preview Approval / Probation UI (`docs/design/M2c-explorer-approval.md`; merged `1bd9ada`) | `done` |
| M3 | Change-triggered Analyst Agent (`0005` native migration + `ON DELETE` rules, crash-safe Stage 5 `pending` brief + post-lock async finalization + startup sweep, prompt-injection URL sanitization + host-verified links + `fallback_host` + `bulk_summary` template, real token accounting, `ForbiddenLLM` propagation across Analyst/Batch/Scheduler/lifespan), multi-source Radars + `202`/`409` `RadarBatchService` + shared `Semaphore(2)`, claim-before-run `RadarScheduler` with exponential `fetch_error` backoff, per-source `notify_on_gone`, cursor-paginated Briefs & Web Alerts + 90-day startup prune, `👍/👎` Feedback capture, and Turkish M3 UI (`docs/design/M3-radar-analyst.md`; merged `433c237`) | `done` |
| M4 | Playwright `browser` container + SSRF proxy, sandboxed PDF tier, Health/Canary/Repair, manual `rebaseline` | `pending` |
| M5 | Agent X-Ray, `SourceSpec` diff/edit/rollback, encrypted Secrets, full UI polish | `pending` |
| M6 | MCP server integration, non-blocking HITL approval queue, user-defined Skills | `pending` |
| M7 | Preference learning loop, Telegram notifications, template gallery, L5 evals | `pending` |

## Open Risks, Technical Debt & Blockers

- **Active CI Process Rule (Fable `m8`, owner veto open):**
  - `L3 Docker Security` (`l3-docker`) GitHub branch protection required check deferred (private personal Free-plan repo + external repo settings). Before every merge to `main`, verify all CI jobs including `L3 Docker Security` are green on HEAD via `gh` and record run URL in merge/STATUS notes; enable required check if repo goes public or plan upgrades.
  - Note on local Docker stress tests (Fable/Opus `W1`): under heavy host CPU/swap load (load average 6–13), `test_l3_60_runs_zero_orphans_and_sigkill_reaper_recovery` and `test_sandbox_runner_shared_contract[docker]` can hit per-run timeout margins; all `19/19` Docker tests pass cleanly at normal load locally and on CI (`48694511826`).
- **Open Owner Hardware Check (M1b `n4` / M2c `D6` / M3 `W6`):**
  - Real Android phone verification over USB (`adb reverse tcp:5173 tcp:5173 && adb reverse tcp:8000 tcp:8000`) remained unexecuted because `adb devices` had no attached phone during M1b, M2c, and M3. Verify M1b + M2c + M3 views (Radars, BriefCards, Web Alerts, ScheduleBar, FeedbackControls, dark-mode diff pill contrast, `#F8606F` legibility) on real phone hardware without loosening localhost guards.
- **M4 Queued Notes (Browser Tier, Sandboxed PDF, Health Canary & Repair):**
  - Run 30-min Playwright custom-seccomp probe + gateway-IP TCP negative test + tokenized browser control channel before finalizing `faren-browser` (provisional in `ADR-001` §6).
  - Add manual `rebaseline` action so permanently re-keyed sources recover cleanly after `key_drift` without returning to old keys.
  - Health Canary covers memorizing/obfuscated extractors (including transformed literals such as reversed slices `[::-1]`, Opus `W3`) that return unchanged output despite page changes.
  - **M2c `m2` / `m6` / `m11` / `m14` (agent ergonomics & re-explore safeguards):** Promote a valid candidate on final turn 8 (`m2`), cache parsed/cleaned DOM per explore session so repeated `inspect` calls on `>1 MB` pages do not re-parse (`m6`), cap Explorer-proposed `min_records` at half the sample count (`m11`), and review safeguards on direct `POST /api/sources/{id}/re-explore` for `scripted` sources (`m14`).
  - **M3 `m1` / `W4` / `n6` (long-running process & sweep hardening):** Wrap the post-LLM alert render/commit tail of `AnalystService.finalize_pending_brief` in the non-`AssertionError` `fallback_host` recovery path, isolate per-row errors in `sweep_pending_briefs_on_startup` so one corrupt row never blocks startup, and consider periodic (daily) pending sweep + 90-day retention prune alongside startup-only `n6` for long-lived processes.
  - **M3 `m4` (URL verification hardening):** Reject userinfo-bearing URLs (`http://user:pass@host`) in `faren.urls.is_valid_http_url` / `extract_verified_record_url`, and evaluate displaying link hostname on alert link chips.
  - **M3 `m6` (known `C8` scope):** Daily inconclusive Canary cap (`<= 3`/UTC day) is scoped per `(source_id, spec_version, fingerprint)` per spec; a source whose content changes every run does not trip the per-fingerprint cap. Revisit with a per-source cap in M4 Health Canary if needed.
  - **M3 `W3` (token accounting note for cost dashboard):** Brief `total_tokens` conservatively computes `max(total_tokens, prompt + completion + reasoning)` (OpenRouter includes reasoning in completion on some models, over-counting by ~25–36% in budget tracking); account for this accurately in M4/M5 cost views and consider checking live eval harness scripts into `backend/tests/` (`llm_live`) or `scripts/`.
- **M5 Queued Notes (UI, A11y & Code Hygiene Polish):**
  - **M1b `m4`:** Use semantic headings for ChangeFeed run groups, evaluate `tabIndex={0}` on `tabpanel`s, add live-region text for mobile SSE status dot changes, and announce live incoming changes for screen readers.
  - **M1b `m5`:** Review light-mode `--faint` (`#6E7573`) on `--bg` (`4.34:1` on mobile cards; `4.71:1` on desktop `--surface`) and `--border` non-text contrast (`1.36:1`); dark mode pairs are all `>= 4.69:1`.
  - **M1b `m9` / `W4` / `W6` (`m7`) & M2c `m8` / Opus `W5` & M3 `m5` / `W5`:** Consolidate duplicated `sanitizeSingleLine` & `TR_COUNT_FORMATTER` into `format.ts`, soften dark-mode danger/incident card fill, remove dangling mobile meta `·` separator, add `@media (forced-colors: active)` outline fallback for `.search`, show source chip/disambiguator on duplicate-title multi-source alert links (`m5`), align `docs/design/M3-radar-analyst.md` label (`Kalkan kayıtları bildir`), and localize remaining M1b `useSourceMonitor.ts` raw API error fallback to match M3 `localizeApiErrorDetailTr`.
  - **M2c `m5`:** Evaluate lightweight confirmation on `Kaynağı sil` for unapproved drafts.
- **M7 Mandatory Pre-Gate (Telegram Notifications & Preference Learning):**
  - **M3 `m3` / `W2` (MANDATORY before M7 Telegram):** `strip_url_like_text` currently strips schemed URLs (`http(s)/ftp://`, `www.`, `mailto:`, `javascript:`, `data:`) plus Unicode `Cf` obfuscation, which is safe in React plain text, but does NOT strip bare domains (`evil.com/login`, `bit.ly/abc`), protocol-relative `//evil.com/x`, `tg://`, `ws://`, `file:///`, or fullwidth `ｈｔｔｐｓ://` — Telegram auto-linkifies bare domains and `tg://`. Expand `strip_url_like_text` and disable Telegram link previews / send entity-free plain text before M7 ships. Also evaluate filtering prompt-injection phrasing from host-rendered record display titles (`m9`).
- **Deferred Minor Cleanup Notes (non-blocking, opportunistic):**
  - **M2b `m2` / `m9` / `n3–n4`:** Re-evaluate conservative `estimated_prompt_tokens` timeout/cancel settlement if paid models are ever enabled (`m2`); optionally move `cassette.py` under `faren/testing/` (`m9`); tighten prose `"authorization:"` edge case (`n3`) and headerless `Basic` detection (`n4`).
  - **M2c `m3` / `m4`:** Skip `.pre-0004.bak` creation on empty fresh installs (`m3`); replace `isinstance(llm, ForbiddenLLM)` in production `app.py`/`service.py` with a protocol/marker attribute so production code has zero `faren.testing` imports (`m4`).
  - **M2c `m13` & M3 `m10`:** `docs/evals/M2-live.md` & `M3-live.md` report single-run L5-lite live OpenRouter `:free` evals on local fixtures (M3 eval ran without budget/RPM store and model ignored the injection so URL stripping was exercised in L4 rather than live); broader multi-site external L5 evals belong in M7.
  - **M3 `m7` / `m8`:** Scheduler due query uses `LIMIT 20` (`m7`, theoretical at desktop scale); manual single-source `POST /api/sources/{id}/run` bypasses the scheduler/batch `Semaphore(2)` (`m8`, Docker semaphore still caps containers separately).
- **Closed in M3 (`433c237`):**
  - M1b carryovers: `m1` (SSE refresh preserves loaded pagination window up to `200`, resets on source switch).
  - M1a resilience: `consecutive_fetch_errors` tracking + exponential backoff across every terminal run commit path (including `interrupted`).
  - M2c carryovers: `m1` (`target_secrets` passed to `CanaryVerifier` & error redaction), `m7` (`SandboxConfigurationError -> 503` on `/replay` and `/run`), `m9` (`is_latest_unchanged_skipped` probation dedup), `m10` (schema-reset clears `last_run_at`/`last_healthy_at` + old feedback), daily `inconclusive` Canary cap (`C8`).
  - M3 review closure: Fable `m2` / Opus `W1` (`localizeApiErrorDetailTr` eliminating raw English backend `ApiError` details in M3 UI, `d281073`).
- **Closed in M2c (`1bd9ada`):**
  - M1b carryovers: `m2`, `m3`, `m8`/`W3`, `m11`, `m12`, `W2`.
  - M2b carryovers: `m1`, `m3`, `m4`, `m7`, `m8`, `n1`–`n2`.
