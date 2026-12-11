# M5 Implementation Plan — Agent X-Ray, Manual Hood, Encrypted Secrets & UI Polish

- **Branch:** `m5/xray-spec-secrets-polish` (branched from `main` @ `e1a61d6`)
- **Spec:** `docs/spec/architecture.md` (`Approved v1.9`)
- **Design:** `docs/design/M5-xray-spec-secrets-polish.md` (`Approved v2`)
- **Reviewers:** `faren-arch` (`t1n6`, `gemini-4-neon-xhigh`, Plan Gate + Final Adversarial Review) & `faren-validator` (`t1n7`, `gemini-4-neon-xhigh`, Independent `impl-validator`)

---

## 1. Non-Negotiable Security & Correctness Invariants (`S1`–`S10`)

- **S1 — External Fernet Master Key (`0600`, Zero Split-Brain, Never in SQLite, `C4`):**
  - `cryptography>=44.0` (`Apache-2.0 OR BSD-3-Clause`, zero AGPL per `m7`) encrypts `secrets.ciphertext` via `cryptography.fernet.Fernet`.
  - Add explicit `master_key_path: Path | None = None` parameter to `create_app()`.
  - **Strict resolution order (eliminating `--db-path` vs `FAREN_DB_PATH` split-brain):**
    1. Explicit `master_key_path` argument,
    2. `FAREN_MASTER_KEY` env var (validated via `Fernet(key)`),
    3. `FAREN_MASTER_KEY_PATH` env var,
    4. If `is_memory_db` (`:memory:`): fresh ephemeral in-memory `Fernet.generate_key()` (NEVER touches host `~/.config/faren/`!),
    5. Otherwise: `DEFAULT_MASTER_KEY_PATH = Path.home() / ".config" / "faren" / "master.key"`.
  - **Atomic creation & POSIX permission enforcement:** Create parent directory with mode `0o700`. Auto-create missing key file atomically (temp file with `0o600` + `fsync` + atomic link/create; unlink temp on failure). On open of an existing file, validate via **`os.fstat(fd)`** (post-open, zero TOCTOU) that target is a regular file owned by `os.geteuid()` with `(st_mode & 0o077) == 0` (permitting a symlink to a `0600` regular file owned by current UID, matching `.env`), and validate bytes with `Fernet(key)` — fail closed (`SecretKeyError`) on corrupt/empty/loose-perm files, NEVER silently regenerate!
  - **Test isolation (`C4`):** Add autouse fixture in `backend/tests/conftest.py` deleting `FAREN_MASTER_KEY` / `FAREN_MASTER_KEY_PATH` and monkeypatching `DEFAULT_MASTER_KEY_PATH` to per-test `tmp_path / "master.key"`.

- **S2 — Write-Only Tier 1 Secrets API & Transactional Reference Integrity (`C2`, `I1`, `m4`):**
  - M5 scopes `secrets` strictly to Tier 1 source auth (`kind: Literal["header", "cookie"]` validated in Pydantic; SQLite column omits a rigid `CHECK` per `0003` evolving-enum pattern `m4` so M6/M7 can add `api_key` / `mcp_token` / `telegram_token` without rebuilding `secrets`).
  - `GET /api/secrets` returns metadata ONLY (`secret_id`, `name`, `kind`, `allowed_domains`, `created_at`, `updated_at`, `referenced_by_source_ids`). Plaintext, ciphertext, and partial snippets are NEVER returned anywhere.
  - `POST /api/secrets` and `PUT /api/secrets/{name}` reject empty values, values containing CR/LF/NUL, invalid slug names (`^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$`), wildcards/ports/schemes/paths in `allowed_domains`, empty `allowed_domains`, and IP literals **EXCEPT** literal loopback IPs (`127.0.0.1` / `::1`) **if and only if** that IP is present in the app's configured `FetchPolicy.dev_loopback_allow` (`C2`). DNS domains are normalized with `ssrf.py:_normalize_dns_hostname` (IDNA + lowercase + trailing-dot strip).
  - **Transactional reference integrity on BOTH `PUT` and `DELETE` (`C2`):**
    - `DELETE /api/secrets/{name}` returns `409` if ANY source's active `SourceSpec.fetch_plan.secret_header_refs` references `name`.
    - `PUT /api/secrets/{name}` returns `409` if rotating narrows `allowed_domains` such that any referencing active source's `extract_fetch_plan_hosts` host is no longer covered, OR changes `kind` incompatibly with any bound header name (`cookie` requires `Cookie`, `header` forbids `Cookie`).
  - Every `POST`/`PUT`/`DELETE` writes a redacted `audit_log` entry (NEVER logging the secret value!).

- **S3 — Exact-Domain, HTTPS-Only Tier 1 Injection, Hop-0 Fail-Closed, Redirect Stripping & Live Redaction (`C2`, `C3`, `m1`):**
  - Keep `Tier1HttpFetcher.fetch_plan(plan)` signature unchanged; inject optional `secret_resolver` and `secrets_provider` via `Tier1HttpFetcher.__init__` (`C3`).
  - **Forbidden header names & `kind` matching (`C2`):** Enforce in **both** `FetchPlan._validate_secret_header_refs` (`sources/models.py`) and `Tier1HttpFetcher`: reject `Host`, `Content-Length`, `Transfer-Encoding`, `Connection`, `Keep-Alive`, `TE`, `Trailer`, `Upgrade`, `Expect`, `Proxy-*`, non-RFC-7230 token characters, and CR/LF/NUL. `kind == "cookie"` binds ONLY to `"Cookie"` (case-insensitive); `kind == "header"` binds ONLY to non-`"Cookie"` allowed headers.
  - **Hop-0 fail-closed vs Hop-`>=1` redirect stripping (`C2`):**
    - On hop 0: if any referenced secret is missing, has an incompatible `kind`, targets plain `http://` outside `(target.pinned_ip, target.port) in policy.dev_loopback_allow`, or `target.host.lower()` is not an exact member of `secret.allowed_domains` → **fail closed with `FetchError(code="secret_binding_error", ...)`** (zero drift, never sends unauthenticated request!).
    - On `3xx` redirect hops (`hop >= 1`): strip ALL secret headers whenever `(target.scheme, target.host.lower(), target.port)` differs from hop 0's `(scheme, host, port)` (protects against cross-domain, scheme-downgrade, AND port-change credential leaks!).
  - **Live process-wide redaction (`C3`):**
    - Introduce thread-safe `SecretRedactionRegistry` (`backend/faren/llm/redaction.py`) wired into `install_log_record_redaction`, populated on startup from `target_secrets` + all persisted DB secrets, and updated atomically on every `POST`/`PUT /api/secrets`.
    - Pass `redaction_registry.snapshot` as dynamic `secrets_provider` to `Tier1HttpFetcher` (scrubbing `FetchError` strings before raise; `"secret_binding_error"` added to `FetchErrorCode` Literal + localized in `recordView.ts` per `r2`), `Orchestrator` (`run_source` AND `rebaseline_source`), `ExploreService` (`r4`), `RunEventRecorder`, `AuditLog`, `SnapshotPreview`, `AnalystService`, `HealthCanary`, and `RepairerService`.
    - Extend `redaction.py` quoted/unquoted header regexes to scrub `cookie` and `set-cookie`. `SnapshotDoc` NEVER stores request headers.

- **S4 — Immutable Append-Only `SourceSpec` Manual Edit & Rollback + Schema Lock + TOCTOU Closure (`C5`):**
  - Both `save_manual_spec` (`POST /api/sources/{id}/specs/manual`) and `rollback_spec` (`POST /api/sources/{id}/specs/rollback`) perform a **synchronous non-blocking** `if lock.locked(): raise SourceBusyError (409)` BEFORE `async with lock:` (zero `await` between check and acquire, matching `sources/locks.py:12-16`).
  - Inside the committing `db.run` transaction, check: source exists (`404`), `graduation_state != "exploring"` (`409`), `health_state not in {"repairing", "confirmed_drift"}` (`409`), `not RepairAttemptRepository.has_running(conn, source_id)` (`409`), no active `status='running'` row in `runs` (`409`), compute `next_version = (SourceSpecRepository.latest_version(conn, source_id) or 0) + 1`, and sync `sources.seed_url = new_spec.fetch_plan.seed_urls[0]`.
  - **Schema Lock:** When `source.schema_locked` is `True`, manual edit CANNOT modify `record_schema` or `record_key` (`409`), and rollback CANNOT select a `target_version` whose `record_schema` or `record_key` differs from the current active spec (`409`).
  - **Secret Binding Re-Validation Inside Commit TX (`C5` TOCTOU fix):** Re-validate ALL `secret_header_refs` (existence, `kind`↔header, `allowed_domains` covering all `extract_fetch_plan_hosts`, HTTPS-only / `dev_loopback_allow`, `tier != "browser"`) **inside the final committing `db.run` transaction** for BOTH manual edit and rollback!
  - **SSRF Pre-Validation, Snapshot Ownership, Pinning & Dry-Run (`C5`):**
    - Validate manual `fetch_plan` URLs against `FetchPolicy` (rejecting blocked literal IPs / userinfo / non-HTTP schemes with `422`).
    - When `snapshot_bundle_id` is supplied, verify `bundle.source_id == source_id` (`404` otherwise) and hold `snapshot_store.pin_bundle(bundle.bundle_id)` around dry-run execution (including unlocked `dry_run=true`).
    - Any manual edit modifying `extractor.source` (or switching `builtin -> code`) MUST run `validate_extractor_ast` + `SandboxRunner` dry-run against a snapshot bundle (`422` if 0 snapshots exist or `status != "ok"` / `exit_code != 0` / any `validate_record_batch` error; `503` on `sandbox_unavailable`).
    - **`BuiltinExtractorRef` & `fetch_plan`-only edits (`C5`):** For `BuiltinExtractorRef` sources (like `faren demo`), editing `fetch_plan` / `expectations` / `summary` while keeping the `builtin` extractor intact (or `fetch_plan`/`expectations`-only edits on `code` sources where `extractor` is byte-identical to active spec) runs dry-run if a compatible snapshot exists and is permitted cleanly even if no snapshot exists yet for a newly switched tier (e.g. `static_http -> browser`).
  - **Safe Health & Graduation State Transition (`C5`):**
    - On BOTH manual edit and rollback: preserve `health_state = "healthy"` **ONLY** if the source was ALREADY `"healthy"`; otherwise set `health_state = "probation"` (keeping `is_stale=True` until the next live run succeeds cleanly!). Always reset `consecutive_suspect_runs = 0` and `repair_attempts_for_incident = 0`. Preserve `graduation_state` (`"scripted"` stays `"scripted"` at `$0`; if `"probation"`, reset `probation_verified_runs = 0`).
  - Write `audit_log` (`spec.edited` / `spec.rolled_back`) + `run_events` (`spec.updated`) inside the committing transaction, and publish `SpecUpdatedEvent` on SSE AFTER commit!

- **S5 — In-Transaction Redacted `run_events`, `audit_log`, Per-Source vs Global Usage & Safe Snapshot Preview (`C6`, `m2`, `m3`, `m5`):**
  - **`run_events` (`C6`, `m2`):**
    - Schema: `run_events(event_id TEXT PRIMARY KEY, source_id TEXT REFERENCES sources(source_id) ON DELETE CASCADE, radar_id TEXT REFERENCES radars(radar_id) ON DELETE CASCADE, run_id TEXT REFERENCES runs(run_id) ON DELETE CASCADE, event_type TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL, CHECK (source_id IS NOT NULL OR radar_id IS NOT NULL))`, indexed on `(source_id, event_id DESC)` and `(run_id, event_id ASC)`.
    - Persisted **inside the committing `db.run` transaction** using the exact same ULID `event_id` emitted post-commit on SSE (strict commit-before-publish, zero async publish races!). Handles multi-source `AnalystCompletedEvent(source_id=None, radar_id=...)` cleanly.
    - Hard cap `16,384` UTF-8 bytes (`len(encoded) <= 16_384`) with **redact-before-truncate** producing valid JSON. 90-day startup retention prune.
    - `GET /api/events` remains live-only (`Last-Event-ID` ignored); `GET /api/sources/{id}/xray` supports `?after_event_id=` (and optional `Last-Event-ID` header), `?cursor=`, `?limit=`.
  - **`audit_log` (`m3`):**
    - Schema: `audit_log(audit_id TEXT PRIMARY KEY, actor TEXT NOT NULL CHECK (actor IN ('user', 'agent', 'system')), action TEXT NOT NULL, resource_type TEXT NOT NULL, resource_id TEXT NOT NULL, detail_json TEXT NOT NULL, created_at TEXT NOT NULL)` — NO `ON DELETE CASCADE` so deletion audits survive! Redact-before-truncate `8,192` UTF-8 bytes; 90-day startup prune.
  - **Per-Source vs Workspace-Wide Usage (`C6`):**
    - Per-source 7-day token strip in `GET /api/sources/{id}/xray`: aggregate from per-source persisted tables (`runs.total_tokens` [which already includes probation & health canary tokens — NEVER double-count `health_canary_checks` or `probation_verifications`!] + `explore_sessions.total_tokens` + `repair_attempts.total_tokens` + `radar_briefs.total_tokens` where `source_id = ?`).
    - Workspace-wide `GET /api/usage`: aggregate `llm_budget_ledger WHERE scope = 'global' AND state IN ('settled', 'expired', 'reserved')` over last 7 & 30 UTC days plus global steady-state `$0` run ratio.
  - **Bounded Safe Snapshot Preview (`m5`):**
    - `GET /api/sources/{id}/snapshots/{bundle_id}/preview?doc_index=0&xhr_index=` verifies `bundle.source_id == source_id` (`404` otherwise), checks PDF via BOTH `is_pdf_document(doc)` AND `is_pdf_magic(raw[:1024])` (returning metadata + sandbox-only notice, ZERO host PDF parsing!), decodes text with `decode_snapshot_bytes`, redacts with live `SecretRedactionRegistry`, and truncates to `32,768` UTF-8 bytes.

- **S6 — Per-Role `model_configs` Live Edit Under Strict `B-R1` & SSRF Guards (`C1`, `m1`):**
  - `PUT /api/model-configs/{role}` restricts `provider` strictly to `Literal["openrouter", "openai_compat"]` (reject `"fake"`!).
  - **Tightened `base_url` SSRF & key-exfiltration guard (`C1`):**
    - For `provider == "openrouter"`: **unconditionally** enforce `base_url is None` or `https://openrouter.ai` (default port 443, zero userinfo — even when `FAREN_ALLOW_PAID_MODELS=1`!). Tighten `_parse_http_scheme_and_host` & `is_openrouter_host()` in `backend/faren/llm/model_config.py` (`r3`).
    - For `provider == "openai_compat"`: reject userinfo/control chars (`r3`), reject Faren's own `self_bind_port` on loopback (`r3`), reject non-loopback private/link-local/metadata literal IPs via `classify_ip_blocked`, and require `https://` for any non-loopback host (even under `FAREN_ALLOW_PAID_MODELS=1`).
    - Enforce `assert_target_billing_allowed` on every `ModelTarget` (`m1`).
  - **Atomic per-role persistence & fallback (`C1`):**
    - Add `ModelConfigRepository.replace_role_targets(conn, role, rows)` (`DELETE FROM model_configs WHERE role = ?` + insert).
    - Update `_build_lifespan_router_config`, `GET /api/model-configs`, and hot-reload to **per-role fallback**: if rows exist in `model_configs` for `role`, use them; otherwise use `default_free_router_config()` for that `role` (editing 1 role NEVER wipes the other 3 roles!).
    - Round-trip `base_url`, `extra_body`, `supports_structured_output`, and `response_format_mode` verbatim in API DTOs and Settings UI state (preserving `extra_body.reasoning`!).
  - **Safe `LLMRouter` hot-reload (`C1`):**
    - Add `LLMRouter.update_config(new_config)` validating `assert_target_billing_allowed`, swapping `self._config` atomically; `complete_structured()` captures one local `cfg = self._config` snapshot at entry so in-flight calls finish cleanly.
    - Guard `isinstance(active_llm, LLMRouter)` (NEVER touch `ForbiddenLLM`!). If `active_llm is None` at startup, persist rows cleanly and return `reloaded: false` (restart required to initialize router from disabled state). Log `audit_log` (`model_config.updated`).

- **S7 — M4b Pre-Hardening Closure (`I2`, `I3`, `C7`, `W2`, `m7`):**
  - **`m1` / `I2` (`HealthCanary` `requires_javascript` structural SPA-shell guard):**
    - Suppress `requires_javascript` completely when `snapshot.xhr_context` is present or `fetch_tier == "browser"` or `snapshot.cleaned_dom.truncated` is `True`.
    - Require **positive** structural SPA-shell evidence alongside `verdict.requires_javascript`, `extracted == 0`, and `snapshot.has_script_tags`:
      - Tag-agnostic mount container (`id` in `{"root", "app", "__next", "__nuxt", "spa-root", "app-root"}` or attributes `data-reactroot`/`ng-version`/`data-v-app`/`data-api`), OR explicit loading/JS-required cue (incl. `<noscript>` JS notice), OR near-blank body (`len(plain_text) <= 40`) — while rejecting explicit empty-list phrasing!
    - Regression tests: positive SPA shell (`<section id="spa-root">`) AND negative short empty static page with analytics `<script>` (`<h1>Burs Duyuruları</h1><p>Aktif başvuru yok.</p>`) -> `empty_ok`!
  - **`m2` / `I3` (Domain/Scheme Downgrade & `UrlTemplatePagination`):**
    - IDNA-normalize hosts in `patch.py:_normalized_url_host_and_port` via `_normalize_dns_hostname`.
    - Reject `https -> http` scheme downgrade on both default ports (`443 -> 80`) and explicit non-default ports (`:8443`), while keeping port changes (`http:8080 -> https:443`) rejected as origin changes.
    - Validate `UrlTemplatePagination.template` via BOTH raw pre-path authority check (forbidding `{page}`, `@`, `\`) AND two-substitution check (`"1"` vs `"2"` asserting identical `(scheme, netloc)`).
  - **`W1` / `C7` (All 17 production `assert`s across 9 files):**
    - Split cleanly by Wave 1 ownership: `T4` removes 5 (`analyst.py:499,719,1289`, `templates.py:294,303`); `T2` removes 1 (`http_fetcher.py:356`); `T1` removes 11 (`repairer.py:2228`, `browser/fetcher.py:589,753,777,1012`, `canary.py:1959`, `dom_inspector.py:460`, `cassette.py:731,747,780`, `router.py:1020`). Add repo-wide AST zero-`assert` test for `backend/faren/` (excluding `testing/`) in **Wave 2A (`T5`)** after Wave 1 merges!
  - **`W2` & `m7`:** `AppShell.tsx` sidebar `Browser unavailable` parity; `.github/workflows/ci.yml` writes probed `browser_sandbox_mode` to `$GITHUB_STEP_SUMMARY`.

- **S8 — Complete Bilingual `TR / EN` Analyst & Host Fallback Templates (`I4`, `m1`):**
  - Persist `app_settings(key='ui_locale', value='tr'|'en')` (default `'tr'`).
  - `AnalystService` accepts injectable `locale_resolver: Callable[[sqlite3.Connection], Locale] | None = None` / `default_locale: Locale = "tr"` (zero coupling of `T4` to `T2`!; wired to `AppSettingsRepository` in `T5`).
  - Localize ALL 7 Turkish helpers in `analyst.py` (`_compute_probation_badge`, `_default_reason_for_kind`, `_format_mixed_bulk_note`, `_build_analyst_system_prompt`, `_build_analyst_user_message`, `"Kayıt"`/`"Record"`, `"+N değişiklik daha"`/`"+N more changes"`) AND `build_fallback_host_brief` + `render_web_alert_from_brief` (`m1`) in `notify/templates.py`.
  - Bidirectional `localizeProbationBadge` in `frontend/src/lib/recordView.ts` (`"Doğrulama k/N"` ↔ `"Verifying k/N"`).
  - Trigger `PUT /api/preferences` via explicit callback in `App.tsx` on user click (NEVER inside `setActiveLocale()` in `i18n/index.tsx`!).
  - Log resolved path cleanly when `FAREN_SECRETS_PATH` points to a missing file (`Public+i18n m4`).

- **S9 — Strict Localhost Write Guards, `DELETE` Body & OpenAPI/TS Zero Drift (`I5`):**
  - Every new M5 mutating endpoint (`POST`/`PUT`/`DELETE`) is covered by `LocalhostGuardMiddleware` (Origin allowlist + `Content-Type: application/json`), tested with `403` cross-origin and `415` non-JSON negative tests.
  - Extend `buildJsonMutationInit` in `sourcesClient.ts` to support `"PUT"` and send `"{}"` on `DELETE /api/secrets/{name}`.
  - `frontend/openapi.json` and `frontend/src/api/generated.ts` regenerated byte-identically.

- **S10 — Full Verification & Explicit Deferral List (`m6`, `m8`):**
  - `0 skipped` across all backend (`fixture`, non-Docker, full `-m docker`) and frontend (`Vitest`) suites, `ruff`, `mypy --strict`, `tsc`, `vite build`, Brave CDP (`1440×900` Light/Dark + `360×800`, `TR`/`EN`) + **hydrated Firefox** (waiting on `/api/sources/{id}` response before screenshot, closing `W3`!), visually inspected `docs/screenshots/` & updated `README.md`, CI `4/4` green, parallel `faren-arch` (`APPROVE`) + `faren-validator` (`PASS`/`WARN`, 0 blockers).
  - **Explicitly deferred beyond M5 (`m6`, remaining in `STATUS.md`):** `M4b m3/m4/m5` (browser 16 MiB frame cap, egress proxy header byte accounting, temp fallback dir), `M4a-2 n1/m4/m8/R1` (minor repairer polish), `M1b useSourceMonitor.ts` legacy error fallback, `M6` DB-stored LLM/MCP/Telegram tokens (`secrets.kind` extension), and `M7` Telegram bare-domain URL sanitizer.
  - **Worktree hygiene (`m8`):** Never stage untracked `frontend/node_modules` symlink (`git add <explicit paths>` only).

---

## 2. Task Breakdown & Strict Non-Overlapping File Ownership

| Task | Wave / Owner | Strictly Owned Files (Zero Cross-Track Overlap) | Verification |
|---|---|---|---|
| **T0** | Coordinator | Lock `docs/spec/architecture.md` (v1.9), `docs/design/M5-xray-spec-secrets-polish.md`, `docs/plans/M5-xray-spec-secrets-polish.md` after `faren-arch` regate APPROVE | `faren-arch` APPROVE |
| **T1** | Wave 1A (Coordinator) | `agent/health_canary.py` (`I2`), `sources/patch.py` (`I3`), `sources/models.py` (`C2`/`I3`), `agent/repairer.py` (`W1`), `browser/fetcher.py` (`W1`), `agent/canary.py` (`W1`), `agent/dom_inspector.py` (`W1`), `llm/cassette.py` (`W1`), `llm/router.py` (`C1` `update_config` + `W1`), `llm/model_config.py` (`C1` `is_openrouter_host`, `replace_role_targets`, `m4` missing `FAREN_SECRETS_PATH` log), `.github/workflows/ci.yml` (`m7`), `backend/tests/test_m5_pre_hardenings.py` | Targeted pytest + `ruff` + `mypy --strict` |
| **T2** | Wave 1A (Coordinator — after T1 commit on branch) | `pyproject.toml`, `uv.lock`, `migrations/0007_m5_xray_secrets_audit.sql`, `storage/secrets.py` (`S1`/`S2`), `storage/repositories.py` (`AuditLogRepository`, `RunEventRepository`, `AppSettingsRepository`, `SourceSpecRepository` helpers), `llm/redaction.py` (`C3` `SecretRedactionRegistry` + `cookie`/`set-cookie`), `fetch/http_fetcher.py` (`C2`/`C3`/`W1`), `backend/tests/conftest.py` (`C4` master-key isolation), `backend/tests/test_secrets_and_tier1_injection.py` | Unit + SSRF/redirect/redaction/master-key tests (`0` leaks) |
| **T3** | Wave 1B (Parallel Neon XHigh Worker — isolated worktree from T2) | `backend/faren/sources/spec_manager.py` (`S4`/`S5`: spec list/detail/diff, manual edit AST + sandbox dry-run + Schema Lock + in-tx secret ref check + rollback `author="rollback"`, bounded safe Snapshot preview `m5`, per-source & global usage aggregator `C6`) + `backend/tests/test_spec_manager_and_xray.py` | Unit + TOCTOU/lock/rollback/PDF-preview tests, `ruff`, `mypy --strict` |
| **T4** | Wave 1C (Parallel Neon XHigh Worker — isolated worktree from T1) | `backend/faren/notify/templates.py` (`I4` + 2 `assert`s `C7`), `backend/faren/agent/analyst.py` (`I4` `locale_resolver` + 3 `assert`s `C7`) + `backend/tests/test_bilingual_analyst_and_templates.py` | Unit tests verifying `tr` & `en`, URL stripping, host links, 0 M3 regressions |
| **T5** | Wave 2A (Coordinator — after merging T3 & T4) | `events.py` (`SpecUpdatedEvent`), in-tx `RunEventRepository.insert` wiring in `orchestrator.py` / `repairer.py` / `service.py` / `analyst.py` / `spec_manager.py` + `SecretRedactionRegistry` dynamic `secrets_provider` wiring + 90-day startup prune, new `api/xray_router.py` & `api/settings_router.py`, `api/dto.py`, `api/app.py` (`master_key_path`, per-role `model_configs` fallback + `B-R1`/SSRF guard + live reload, `ui_locale` preference), OpenAPI export + TS codegen (`openapi.json`, `generated.ts`), `backend/tests/test_api_m5_xray_specs_secrets.py` (incl. repo-wide zero-`assert` AST test `C7`, 403/415/409/422/503, write-only secrets, `B-R1`/SSRF guard) & `backend/tests/test_l4_m5_xray_and_rollback.py` (real-Docker manual edit dry-run & rollback + Tier 1 encrypted secret auth!) | API + real-Docker L4 + OpenAPI/TS zero drift |
| **T6** | Wave 2B (Coordinator + Optional Parallel Neon XHigh Frontend Worker) | `frontend/src/api/xrayClient.ts`, `settingsClient.ts`, `sourcesClient.ts` (`PUT` + `DELETE` `"{}"`), `sseClient.ts` (`spec.updated`), `XRayDrawer.tsx` (`I5` dialog a11y + `<progress>`/`<svg>` usage strip), `SpecHistoryPanel.tsx`, `SnapshotInspector.tsx`, `SettingsView.tsx`, `SourceHeader.tsx` (`X-Ray` + mobile `·`), `App.tsx` (explicit `PUT /api/preferences` callback + `X-Ray`/`Settings` routing), `AppShell.tsx` (`Settings` in desktop topbar & mobile sheet `I5` + `W2` `Browser unavailable` + SSE `aria-live` `m4`), `ChangeFeed.tsx` (`<h3>` `m4`), `AlertsPanel.tsx` (`M3 m5`), `recordView.ts` (bidirectional `localizeProbationBadge` `I4`), `format.ts` (`sanitizeSingleLine` dedup), `tokens.css` (`--faint: #596260`), `app.css` (`forced-colors`, zero inline styles), Vitest suites (`M5XRayAndSettings.test.tsx`, `M5A11yAndPolish.test.tsx`) | `npm run typecheck`, `npm test` (`0 skipped`), `npm run build` |
| **T7** | Wave 3 (Coordinator) | Real browser audit (`Brave CDP` `1440×900` Light/Dark + `360×800`, `TR` & `EN` covering X-Ray Timeline/Diff/Manual Edit/Rollback, Snapshots, Secrets write-only, Models, contrast + **hydrated Firefox** waiting on API data `W3`!), visually inspect `docs/screenshots/xray-spec-diff-en-light.png` & `docs/screenshots/settings-secrets-models-en-light.png`, update `README.md` (M5 `Complete`, remove Turkish-only Analyst caveat) | 0 console errors, 0 external URLs, 0 overflow, 0 `<44px`, 0 inline styles, 0 leaks |
| **T8** | Wave 3 (Coordinator) | Full local gates (`ruff`, `mypy --strict`, `fixture`, non-Docker, full `-m docker`, frontend, drift, secret/path/trailer scan) → push → `4/4` CI green → parallel `faren-arch` (`APPROVE`) + `faren-validator` (`PASS`/`WARN`, 0 blockers) → update `STATUS.md` → `--no-ff` merge to `main` → `main` CI `4/4` green → clean worktree → sync `zukoOS` | `4/4` CI + `APPROVE` + `PASS`/`WARN` |
