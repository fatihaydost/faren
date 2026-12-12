# Faren — M7 Implementation Plan (v1.0: Preference Learning, Telegram Delivery, Template Gallery & L5 Evals)

- **Status:** Approved v2 (approved by `faren-arch` M7 plan re-gate)
- **Branch / Worktree:** `m7/preferences-telegram-templates-l5` (isolated worktree from `main @ d2210be`)
- **Spec / Design:** `docs/spec/architecture.md` (`Approved v2.2`), `docs/design/M7-preferences-telegram-templates.md` (`Approved v2`)
- **Dependencies:** ZERO new Python or npm runtime dependencies (`httpx`, `pydantic`, `sqlite3`, React/TS only).

---

## Task Breakdown (`T0`–`T6`)

### `T0` — Lock M7 Architecture Spec `v2.2`, Design & Plan
- **Files:** `docs/spec/architecture.md`, `docs/design/M7-preferences-telegram-templates.md`, `docs/plans/M7-preferences-telegram-templates.md`.
- **Gate:** Receive `faren-arch` `APPROVE` on Plan/Design Re-Gate before writing any implementation code; promote headers to `Approved v2.2` / `Approved` and commit `T0`.

### `T1` — Mandatory Security Pre-Gate (`P1`, `C1`, `C2`, `I1`, `I4`, `m4`) & Migration `0010` + Repositories
- **Files:**
  - `backend/faren/urls.py` (`is_safe_clickable_http_url`: reject `\` and C1 controls `0x80..0x9F`, `I4`)
  - `backend/faren/agent/dom_inspector.py` (extend `_UNTRUSTED_DELIMITER_RE` to escape BOTH `UNTRUSTED_SNAPSHOT_DATA` and `UNTRUSTED_FEEDBACK_NOTES`, `C1`)
  - `backend/faren/llm/redaction.py` (add linear-time Telegram bot URL path pattern `(?i)(/bot)\d{5,15}:[A-Za-z0-9_-]{20,}` -> `\1[REDACTED]`, `C2`)
  - `backend/faren/llm/model_config.py` (`load_env_var_from_secrets_file` reusing `resolve_secrets_env_path`)
  - `backend/faren/notify/templates.py` (linear-time hardened `strip_url_like_text` with `I1` prose protection + `user@domain.tld` atomic strip; bounded non-greedy `extract_record_display_title` directive stripping + `escape_untrusted_delimiters`, `m4`)
  - `backend/faren/api/dto.py` (`AlertLinkDTO.url` and `BriefItemScoreDTO.url` tightened to `is_safe_clickable_http_url`)
  - `backend/faren/api/radars_router.py` (`build_brief_dto` graceful legacy unsafe-URL nulling before `BriefItemScoreDTO.model_validate`)
  - `backend/faren/storage/migrations/0010_m7_preferences_telegram.sql` (`preference_rules`, `telegram_callback_tokens` with `CHECK (length(trim(record_key)) > 0)`)
  - `backend/faren/storage/repositories.py` (`PreferenceRuleRow`, `PreferenceRuleRepository`, `TelegramCallbackTokenRow`, `TelegramCallbackTokenRepository`, `RadarBriefRepository.delete_pending` CAS helper `I2`, `FeedbackRepository.upsert(..., preserve_note_when_none=False)` `C3`, `FeedbackRepository.list_recent_for_analyst`)
  - `backend/tests/conftest.py` (`autouse` fixture isolating `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_API_BASE_URL` and blocking implicit host `.env` Telegram reads across all tests, `C2`)
  - Tests: `backend/tests/test_notify_templates_and_events.py`, `backend/tests/test_storage_db.py` (update `tables` and remove deferred `"preference_rules" not in tables` assertion, `I4`), `backend/tests/test_api_security.py` (update `0010_m7_preferences_telegram.sql`, `I4`), `backend/tests/test_migration_0005.py`, `backend/tests/test_migration_0006.py`, `backend/tests/test_m7_url_and_migration.py`.
- **Verification:** `ruff check`, `ruff format --check`, `mypy --strict`, targeted pytest (`0 skipped`), 100 KiB linear-time fuzz, `I1` prose tests, `C1` delimiter breakout tests, `C2` bot-token URL redaction tests, and legacy userinfo DTO regression tests.

### `T2` — Preference Rule Engine, Analyst Few-Shot/Distill, Telegram Client & Template Gallery (`P2`–`P4`, `C1`–`C4`, `I2`, `m2`–`m3`)
- **Files:**
  - `backend/faren/notify/preferences.py` (`PreferenceRuleService` with `<= 200` rule cap, kind-switch weight normalization, in-tx scope validation, `audit_log`; deterministic `$0` `evaluate_preference_rules` with `after -> before -> RecordRepository.get` fallback and monotonic boost priority promotion; `$0` deterministic + optional `use_llm=True` distiller obeying `C6` no-`ForbiddenLLM`-check/re-raise-`AssertionError`; bounded `redact -> strip_url -> escape_untrusted_delimiters -> truncate_redacted` few-shot formatter `<= 1,500` chars)
  - `backend/faren/notify/telegram.py` (`TelegramConfig`, `mask_chat_id`, `TelegramService` with `asyncio.Lock` poll serialization, monotonic `telegram_update_offset`, pinned-IP SSRF + TLS `sni_hostname` + `3xx` fail-closed + raw/decompressed `<= 1 MiB` streaming cap under `asyncio.timeout(10.0)`, `secrets.token_urlsafe(15)` opaque callback tokens, entity-free plain-text `render_telegram_alert_message` with `link_preview_options={"is_disabled": True}`, foreign-`chat_id` head-of-line-safe offset advance without `answerCallbackQuery` + `feedback.telegram_rejected` audit, Web note-preserving `FeedbackRepository.upsert`, `stop_poller()` + `close()`)
  - `backend/faren/notify/__init__.py`
  - `backend/faren/skills/templates.py` (4 curated bilingual horizontal templates using valid `FetchTier` `"static_http"`/`"browser"` `C4` + `install_template_skill` setting `is_builtin=True`)
  - `backend/faren/skills/__init__.py`
  - `backend/faren/agent/analyst.py` (Stage 5 `$0` `create_pending_brief_in_tx` preference filter keeping `change_events` intact; `_load_brief_context_tx` rules + recent feedback; byte-identical zero-feedback prompt; CAS `delete_pending` on all-muted briefs + `sweep_pending_briefs_on_startup` batch-progress fix `I2`; monotonic deterministic `boost` on LLM & fallback items; post-commit non-blocking `telegram_notifier` dispatch)
  - Tests: `backend/tests/test_m7_preferences_telegram_templates.py` (covering `$0` `mute` & `keyword_filter` under `ForbiddenLLM`, `sweep_pending_briefs_on_startup` all-muted batch recovery `I2`, monotonic `boost`, byte-identical zero-feedback prompt, `C1` delimiter breakout in feedback title+note, deterministic & LLM distillation + `200`-rule cap, full local loopback mock Telegram Bot API E2E delivery + `link_preview_options.is_disabled == True` + bare-domain/tg:// strip + inline `👍/👎` preserving Web note + forged `chat_id` offset advance without `answerCallbackQuery` + concurrent poll lock + `3xx`/oversize/token redaction, 4-domain template install + valid `FetchTier` + `409` duplicate).
- **Verification:** `ruff`, `mypy --strict`, targeted pytest + M3/M5/M6b regression suites (`0 skipped`).

### `T3` — REST Routers, App Lifespan Wiring, OpenAPI/TS Regeneration & API Tests (`C2`, `C3`, `m3`)
- **Files:**
  - `backend/faren/api/dto.py` (M7 DTOs: `PreferenceRuleDTO`, `PreferenceRuleCreateRequest`, `PreferenceRuleUpdateRequest`, `PreferenceRuleListResponse`, `PreferenceDistillRequest`, `PreferenceDistillResponse`, `TelegramStatusDTO` [`configured`, `enabled`, `masked_chat_id`, `last_sent_at`, `last_error`], `TelegramSettingsUpdateRequest`, `TelegramTestResponse`, `TelegramPollCallbacksResponse`, `TemplateCardDTO` [`recommended_fetch_tier: Literal["static_http", "browser"]`], `TemplateListResponse`, `TemplateInstallSkillRequest`)
  - `backend/faren/api/preferences_router.py` (`/api/preference-rules/*`)
  - `backend/faren/api/telegram_router.py` (`/api/telegram/*`)
  - `backend/faren/api/templates_router.py` (`/api/templates/*`)
  - `backend/faren/api/app.py` (resolve `secrets_env_path` independent of `llm`, add `telegram_transport` param `C2`, load Telegram env config & immediately register `bot_token` + `f"bot{bot_token}"` in `redaction_registry`, instantiate `PreferenceRuleService` & `TelegramService`, wire `telegram_notifier` into `AnalystService`, startup prune of expired `telegram_callback_tokens`, optional `enable_scheduler=True` background Telegram poller, strict 2-phase shutdown order `stop_poller + scheduler -> batch -> analyst -> telegram.close -> repair/explore/events/browser/sandbox/llm -> uninstall_log_redaction -> db.close` `C3`, mount routers, update `_API_DTO_MODELS` & `app.state`)
  - `frontend/openapi.json`, `frontend/src/api/generated.ts` (regenerated zero-drift)
  - Tests: `backend/tests/test_api_m7_preferences_telegram_templates.py` (incl. LocalhostGuard `Origin` enforcement, explicit-null `422` on `PUT`, `409` Telegram unconfigured guards, `test` allowed when configured+disabled, AST `0` production `assert` gate, OpenAPI export & TS codegen drift check).
- **Verification:** `ruff`, `mypy --strict`, `pytest -m fixture`, `pytest -m "not docker and not llm_live"`, OpenAPI/TS zero drift.

### `T4` — Bilingual `TR / EN` M7 Frontend (`ExploreCreatePanel` Gallery + `Settings -> Preferences`, `C4`, `I3`, `I4`, `m5`)
- **Files:**
  - `frontend/src/api/preferencesClient.ts`
  - `frontend/src/lib/recordView.ts` (`formatPreferenceErrorMessage`, `formatTelegramErrorMessage`, `formatTemplateErrorMessage` — bilingual `TR / EN`, zero raw English detail leaks)
  - `frontend/src/components/ExploreCreatePanel.tsx` (curated 4-domain starter template gallery swallowing both non-OK and network `TypeError` with `AbortController` `I4`, valid `"static_http"`/`"browser"` prefill with `!browserAvailable` fallback to `"static_http"` `C4`, calm `Installed`/`Kurulu` chip on `201` OR `409` `m5`)
  - `frontend/src/components/PreferencesTab.tsx` (Preference Rules CRUD + Distill + Telegram status/toggle/test, `localeRef.current` in async `.catch`, two-step delete, zero inline `style=`, zero forbidden EN jargon incl. `polling`/`webhook` `m5`)
  - `frontend/src/components/SettingsView.tsx` (5th `"preferences"` tab `"Preferences"`/`"Tercihler"`, `tabPreferencesRef`, `End` key -> `SETTINGS_TAB_ORDER[SETTINGS_TAB_ORDER.length - 1]`, `.tabs--settings` class `I3`/`m5`)
  - `frontend/src/components/M6aMcpSettings.test.tsx` (update tablist assertion for 5 tabs cleanly)
  - `frontend/src/styles/app.css` (Set A tokens only `--text`/`--muted`/`--surface`/`--hair`/`--accent`/`--danger`/`--font-mono`, zero hex/rgb/rgba/monospace, scoped `.tabs--settings` wrapping cleanly at `360px` with `0px` overflow and `>= 44px` tap targets `I3`)
  - Tests: `frontend/src/components/M7PreferencesTemplates.test.tsx`.
- **Verification:** `npm run typecheck`, `npm test` (`0 skipped`), `npm run build`.

### `T5` — Live Browser Audit, Screenshots, `README.md` (v1.0), `docs/DEMO.md` & L5 Live OpenRouter `:free` Eval
- Run live Brave CDP (`1440x900` Light/Dark EN/TR + `360x800` mobile TR/EN, `0px` overflow, `0` `<44px` controls, `0` console/network/jargon/external URL errors) + hydrated Firefox 161 WebDriver BiDi audit.
- Capture and visually inspect `docs/screenshots/starter-templates-en-light.png` & `docs/screenshots/settings-preferences-telegram-en-light.png`.
- Update `README.md` to Faren v1.0 (`M0`–`M7` Complete, `architecture.md v2.2`, link to `docs/DEMO.md`) and write `docs/DEMO.md`.
- Run real live OpenRouter `:free` + real Docker sandbox + local fixture + loopback MCP + loopback mock Telegram Bot API 5-scenario L5 eval and commit `docs/evals/M7-live.md` & `docs/evals/M7-live.results.json` (100% `.md` ↔ `.json` number match, `$0.00` paid, `0` orphan containers, `0` secrets/personal home paths).

### `T6` — Full Local & CI Gates, Independent Reviews & Final v1.0 `--no-ff` Merge
- Full local gates: `ruff`, `mypy --strict`, AST `0` prod `assert`s, OpenAPI `0` drift, `fixture`, non-Docker, `-m docker` (`0` orphans), Vitest (`0 skipped`), `vite build`, full history scan (`0` personal paths/secrets/trailers across `main..HEAD`).
- Push branch, confirm `4/4` CI green (`l3-docker` `sandboxed`), run `faren-arch` Final Branch Review (`APPROVE`) + `faren-validator` Independent Validation (`PASS`/`WARN` 0 blockers), fix any findings, verify final `4/4` CI green.
- Merge `--no-ff` to `main`, update `STATUS.md` to **v1.0 Complete (`M0`–`M7`)**, push `main`, verify `main` CI `4/4` green, clean up M7 worktree & branch, and sync project notes.
