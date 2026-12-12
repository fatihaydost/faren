# Faren — M7 Design: Preference Learning, Telegram Delivery, Template Gallery & L5 Evals

- **Status:** Approved v2 (approved by `faren-arch` M7 plan re-gate)
- **Spec Reference:** `docs/spec/architecture.md` (`Approved v2.2`)
- **Date:** 2026-12-12
- **Design System:** Set A (`Offset Stone` / `Offset Night`), `tokens.css` variables only (`--text`, `--muted`, `--faint`, `--surface`, `--bg`, `--hair`, `--accent`, `--danger`, `--font-mono`), bilingual `TR / EN`, WCAG AA, `>= 44px` tap targets, zero inline `style=` in JSX, zero marketing landing chrome.

---

## 1. Security & Architecture Contracts (`P1`–`P6`)

### `P1` — Mandatory Notification Security Pre-Gate (`M3 m3/W2`, `m9`, `M4a-1 m5/W2`, `I1`, `I4`, `m4`)
1. **Linear-time URL stripping (`backend/faren/notify/templates.py` — `strip_url_like_text`):**
   - Must stay strictly linear-time `O(N)` with zero nested quantifiers (verified on `100 KiB` adversarial inputs in `< 100 ms`).
   - Normalizes invisible/control chars and inspects both inline substrings AND fullwidth-normalized tokens (mapping fullwidth ASCII `U+FF01..U+FF5E`, fullwidth/ideographic dot `\u3002`/`\uff0e`/`\uff61`, fullwidth slash `\uff0f`/`\u2044`, fullwidth colon `\uff1a`) without mangling valid non-URL TR/EN prose (`"Burs tutarı: 5000 TL, metadata:v2, data: 42 kişi, mywww.local etiketi."`, `"Grant updated.It closes Friday."`, `"Tel: 0312 555 01 99"`, `"File: rapor.pdf"`, `"Node.js v1.0"`, `"report.pdf"`, and `"Site:www.evil.example/x temiz"` -> `"Site: temiz"` remain exact).
   - Strips:
     - Explicit `scheme://...` (`[a-z][a-z0-9+.-]{1,31}://\S+`, covering `http`, `https`, `ftp`, `tg`, `ws`, `wss`, `file`, `ssh`, etc.).
     - Colon schemes without space (`(?<![A-Za-z0-9_])(?:mailto|data|tel|sms|tg|file):\S+`) so `"Tel: 0312..."` and `"File: rapor.pdf"` stay intact (`I1`), PLUS space-smuggling protection for `javascript:|vbscript:` (`[ \t]*\S+`).
     - Protocol-relative `//domain...`.
     - `www.` domains.
     - Bare `user@domain.tld` atomically when `domain.tld` is a bare domain (`I1`, zero dangling `user@`).
     - Bare domains carrying **`/path`, `?query`, `#fragment`, or `:port`** across curated TLDs (catches `t.me/phish`, `bit.ly/x`, `evil.example/login`, `site.it/login`, `sub.site.tr:8443/a`).
     - **Pathless** bare domains ONLY for unambiguous curated TLDs (explicitly excluding ambiguous 2-letter English prose words `it`, `in`, `to`, `no`, `at`, `be`, `us`, `me`, `so` and file extensions like `js`, `ts`, `py`, `pdf`, `md`, `local`, while stripping `com`, `net`, `org`, `edu`, `gov`, `mil`, `int`, `info`, `biz`, `io`, `co`, `ai`, `app`, `dev`, `gg`, `ly`, `tv`, `cc`, `xyz`, `site`, `online`, `store`, `shop`, `tech`, `cloud`, `link`, `click`, `top`, `pro`, `page`, `news`, `blog`, `live`, `work`, `tr`, `uk`, `de`, `fr`, `es`, `nl`, `eu`, `ru`, `cn`, `jp`, `kr`, `br`, `ca`, `au`, `ch`, `se`, `fi`, `pl`, `cz`, `dk`, `ie`, `pt`, `gr`, `il`, `ae`, `sg`, `hk`, `tw`, `mx`, `ar`, `cl`, `za`, `nz`, `ua`, `ro`, `bg`, `hr`, `hu`, `sk`, `si`, `rs`, `az`, `kz`, `ge`, `example`, `test`, `invalid`, `onion`, and `xn--*` punycode).
2. **Bounded non-greedy prompt-injection directive stripping in host-rendered titles (`M3 m9`, `m4`):**
   - `extract_record_display_title` runs `strip_url_like_text`, applies `escape_untrusted_delimiters` (stripping escaped marker if standalone), and strips strictly bounded, non-greedy linear-time injection clauses (`ignore (?:all )?(?:previous|prior|above) instructions?`, `disregard (?:all )?(?:previous|prior|above) instructions?`, `override (?:system|previous) instructions?`, `system prompt:`, `new instructions?:`, `you are now (?:a |an |the )?(?:system|assistant|jailbroken|admin|developer|dan)\b[^.;\n]{0,120}`, `<<<[^<>]{0,160}>>>`) + dangling separators before truncation, falling back cleanly to `record_key` / `"Record"` / `"Kayıt"` if empty.
3. **Clickable URL DTO & `urls.py` tightening (`M4a-1 m5/W2`, `I4`):**
   - `backend/faren/urls.py`: `is_safe_clickable_http_url` explicitly rejects backslashes (`\` in value) and C1 control characters (`0x80..0x9F`) in addition to C0 controls, whitespace, non-`http(s)`, and userinfo `@`.
   - `AlertLinkDTO.url` and `BriefItemScoreDTO.url` in `backend/faren/api/dto.py` enforce `is_safe_clickable_http_url`.
   - `build_brief_dto` in `backend/faren/api/radars_router.py` nulls any legacy persisted item `url` failing `is_safe_clickable_http_url` before validating `BriefItemScoreDTO` (preserving item text without unsafe link); `build_alert_dto` continues skipping unsafe legacy links via `try ... except ValidationError`.

### `P2` — Dual-Loop Preference Learning (`0010_m7_preferences_telegram.sql`, `C1`, `I2`, `m2`)
1. **Schema (`preference_rules`):**
   - Additive migration `0010_m7_preferences_telegram.sql`: `rule_id`, `scope_radar_id` (`REFERENCES radars ON DELETE SET NULL`), `source_id` (`REFERENCES sources ON DELETE SET NULL`), `kind CHECK (kind IN ('boost', 'mute', 'keyword_filter'))`, `pattern CHECK (length(trim(pattern)) > 0)`, `field_name CHECK (field_name IS NULL OR length(trim(field_name)) > 0)`, `weight REAL CHECK (weight >= 0.0 AND weight <= 1.0)`, `enabled CHECK (enabled IN (0, 1))`, `origin CHECK (origin IN ('user', 'distilled'))`, `created_at`, `updated_at`, plus `idx_preference_rules_enabled_scope`.
   - Validation rules (`422` / `404` / `409`):
     - Workspace total rule cap: `<= 200` rules (`409 Conflict` when full on `POST` or `distill`).
     - `pattern`: single-line stripped, `2 <= len <= 160`, no control chars.
     - `field_name`: `None` or `^[A-Za-z0-9_.-]{1,64}$`.
     - `weight`: finite float; for `kind == "boost"`, `0.0 < weight <= 1.0` (default `0.35`); for `mute`/`keyword_filter`, normalized to `0.0`. On `PUT` kind switch without explicit `weight`: `boost -> mute|keyword_filter` auto-normalizes `weight = 0.0`; `mute|keyword_filter -> boost` auto-defaults `weight = 0.35` (`m2`).
     - `scope_radar_id` and `source_id` verified to exist (`404` if absent) and re-verified for consistency (`source.radar_id == scope_radar_id`, else `422`) inside the committing `POST`/`PUT` SQLite transaction (`m2`).
     - `PUT /api/preference-rules/{rule_id}` uses `model_fields_set` (allowing explicit `null` reset ONLY on nullable `scope_radar_id`, `source_id`, `field_name`; explicit `null` on non-nullable `kind`/`pattern`/`weight`/`enabled` returns `422`).
     - All rule CRUD & distill writes append `audit_log` entries (`preference_rule.created`, `preference_rule.updated`, `preference_rule.deleted`, `preference_rule.distilled`).
2. **Deterministic `$0` Engine (`backend/faren/notify/preferences.py`):**
   - Scope match: `rule.enabled` AND `(rule.source_id is None or rule.source_id == evt.source_id)` AND `(rule.scope_radar_id is None or rule.scope_radar_id == brief_radar_id)`.
   - Record payload resolution (`I2`): inspect `evt.after` (for `new`/`changed`), fall back to `evt.before` (for `gone`, where `after is None`), and fall back to `RecordRepository.get(conn, evt.source_id, evt.record_key)` if neither is a mapping.
   - Literal case-insensitive (`casefold()`) substring matching against scalar field values (or `field_name` only when set) + `record_key` — zero regex, zero ReDoS.
   - Precedence:
     1. `bulk_summary` events always survive.
     2. Any matching `mute` rule suppresses the record event.
     3. If `>= 1` enabled `keyword_filter` rule applies to that event's `(evt.source_id, brief_radar_id)`, the event survives iff it matches `>= 1` applicable `keyword_filter`.
     4. Matching `boost` rules sum into `boost_delta = min(0.6, sum(rule.weight))` applied deterministically to `ItemScore.score` (`min(1.0, round(score + boost_delta, 4))`) and **monotonically** promote priority (`priority = max(current_priority, promoted)` with `>= 0.45 -> medium`, `>= 0.75 -> high`; never demotes an LLM-assigned `high` item, `m2`), re-sorting items descending by `score`.
   - **Zero-LLM guarantee & CAS recovery (`I2`):**
     - Executed inside Stage 5 `AnalystService.create_pending_brief_in_tx` (storing ONLY surviving `change_event_ids`/`source_ids` in `radar_briefs` while keeping all `change_events` rows intact; returning `None` if zero surviving events remain -> `0` pending brief, `0` alert, `0` LLM under `ForbiddenLLM`).
     - Re-checked inside `_finalize_pending_brief_impl` (handling Radar batch consolidation or newly added rules): if zero surviving events remain, delete via dedicated CAS `RadarBriefRepository.delete_pending(conn, brief_id)` (`WHERE brief_id = ? AND status = 'pending'`) with `0` LLM calls and return a sentinel / deleted indicator so **`sweep_pending_briefs_on_startup`** counts deleted-muted briefs as handled progress (`batch_handled += 1`) and never breaks prematurely (`I2`).
3. **Bounded Few-Shot Feedback Injection & Distillation (`C1`, `I2`):**
   - Extend `_UNTRUSTED_DELIMITER_RE` in `backend/faren/agent/dom_inspector.py` to match BOTH `UNTRUSTED[\s_-]{0,8}SNAPSHOT[\s_-]{0,8}DATA` and `UNTRUSTED[\s_-]{0,8}FEEDBACK[\s_-]{0,8}NOTES` (preserving non-expansion, linearity, and idempotency, `C1`).
   - Inside `_load_brief_context_tx`, load up to `10` recent `feedback` rows matching brief sources/radar joined with `records` for display titles.
   - When `0` recent feedback rows exist, Analyst prompt output is **100% byte-identical** to M6b.
   - When `>= 1` rows exist, format `<= 1,500` chars inside `<<<UNTRUSTED_FEEDBACK_NOTES>>> ... <<<END_UNTRUSTED_FEEDBACK_NOTES>>>`, applying strictly `redact_secrets -> strip_url_like_text -> escape_untrusted_delimiters -> _truncate_redacted_preserving_tokens` (`<= 140` chars per title/note, `C1`), explicitly warning feedback expresses relevance only and MUST NEVER trigger MCP actions or override safety rules.
   - `POST /api/preference-rules/distill`: validates scope (`404` unknown radar/source, `422` mismatch), respects `200`-rule workspace cap (`409` if full), analyzes up to `200` recent feedback rows, deduplicates on `(scope_radar_id, source_id, kind, pattern.casefold(), field_name)`, caps `<= 5` created rules per call (`origin="distilled"`). Defaults to **`use_llm=False`** (`$0` deterministic keyword/polarity distiller, never touches `llm`, safe under `ForbiddenLLM`). When `use_llm=True` and `llm is not None`, calls `llm.complete_structured(role="analyst", ...)` directly (NEVER `isinstance(llm, ForbiddenLLM)` per `C6`), re-raising `AssertionError` and falling back cleanly to deterministic distillation on `(LLMRouterError, TimeoutError, Exception)` (`I2`).

### `P3` — Telegram Push Delivery & Inline `👍/👎` Callbacks (`backend/faren/notify/telegram.py`, `C2`, `C3`, `m3`)
1. **Secrets, Redaction & Test Isolation (`C2`, `m3`):**
   - `load_env_var_from_secrets_file(var_name, ...)` (generalizing `load_openrouter_api_key` in `model_config.py`, reusing `resolve_secrets_env_path`) loads `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and optional `TELEGRAM_API_BASE_URL` (default `https://api.telegram.org`) without mutating `os.environ` or logging secrets.
   - `app.py` resolves `secrets_env_path` **independently** of `if llm is not None` and accepts `telegram_transport: httpx.AsyncBaseTransport | None = None` (`C2`).
   - `backend/faren/llm/redaction.py`: add strictly linear-time Telegram bot URL path pattern `(?i)(/bot)\d{5,15}:[A-Za-z0-9_-]{20,}` -> `\1[REDACTED]` (`C2`).
   - Immediately upon reading `TELEGRAM_BOT_TOKEN` (even if `TELEGRAM_CHAT_ID` is invalid), register both `bot_token` and `f"bot{bot_token}"` in `SecretRedactionRegistry`; never interpolate raw request URLs into stored/returned error strings (`telegram_last_error <= 512` chars, redact-before-truncate).
   - `backend/tests/conftest.py`: `autouse` fixture clears `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_API_BASE_URL` and blocks implicit host `.env` Telegram credential reads across ALL tests (including `llm_live`) unless explicitly passed via `secrets_env_path` or monkeypatched (`C2`).
   - `TELEGRAM_CHAT_ID` must match `^-?\d{1,20}$`; `mask_chat_id` returns `"****"` when `len <= 4`, else `"*" * (len - 4) + chat_id[-4:]` (`m3`).
   - `GET /api/telegram/status` returns strictly `{ configured, enabled, masked_chat_id, last_sent_at, last_error }` (never `bot_token`, never `api_base_url`, `m3`).
   - `PUT /api/telegram/settings` persists `telegram_enabled` (`"0"` default); enabling while `not configured` returns `409`.
   - `POST /api/telegram/test` returns `409` when `not configured`, succeeds when `configured=True` even if `enabled=False` (so users verify delivery before enabling auto-push, `m3`), and returns `502` with scrubbed detail on upstream failure.
   - `POST /api/telegram/poll-callbacks` returns `409` when `not configured`.
2. **Pinned-IP SSRF Transport & Stream Bounds (`C2`):**
   - `TELEGRAM_API_BASE_URL` MUST be exact `https://api.telegram.org` (no userinfo/query/fragment/path) OR match an exact `(ip, port)` in `dev_loopback_allow` (never `self_bind_port`).
   - Pure `httpx.AsyncClient(trust_env=False, follow_redirects=False, max_keepalive_connections=0)` matching `McpClientManager` parity: pinned-IP URL + `Host: target.host_header`, `extensions={"sni_hostname": target.host}` for `https`, explicit `3xx` fail-closed rejection, `Content-Length` pre-check, streaming `aiter_bytes()` enforcing BOTH raw wire `response.num_bytes_downloaded <= 1 MiB` AND decompressed `total_bytes <= 1 MiB`, all under a single `asyncio.timeout(10.0)` per Bot API call.
3. **Safe Plain-Text Alert, Opaque Tokens, Concurrency, Note Preservation & Shutdown (`C3`, `m3`):**
   - Entity-free plain text (`<= 3,800` chars, **NO `parse_mode`**), `link_preview_options={"is_disabled": True}`.
   - All free text passes `redact_secrets` + hardened `strip_url_like_text`; up to `5` host-verified `is_safe_clickable_http_url` record links on dedicated lines.
   - Up to `3` actionable `(source_id, record_key)` items receive inline `👍` / `👎` buttons backed by 120-bit `secrets.token_urlsafe(15)` tokens in `telegram_callback_tokens` (`CHECK (length(trim(record_key)) > 0)`, `callback_data="fb:u:<token>"` / `"fb:d:<token>"`, `25 <= 64` bytes, 30-day TTL pruned on startup).
   - `poll_callbacks()` is serialized by an internal `asyncio.Lock` (optional `enable_scheduler=True` 30s background poller skips ticks when locked) and advances `telegram_update_offset` monotonically (`max(stored_offset, max_update_id + 1)`) inside `db.run` (`C3`).
   - Per-update fail-closed disposition (zero head-of-line deadlock, `C3`):
     - Foreign `chat_id` or missing `callback_query.message`: do NOT call `answerCallbackQuery`, do NOT write `feedback`, audit `feedback.telegram_rejected` with zero untrusted text echo, and **advance `telegram_update_offset`**.
     - Valid `chat_id` + expired/unknown token or deleted record: best-effort calm localized `answerCallbackQuery` + advance `telegram_update_offset`.
     - Valid `chat_id` + live valid token/record: upsert `feedback` with `preserve_note_when_none=True` so existing Web feedback `note` is **never wiped**, audit `feedback.telegram`, call `answerCallbackQuery`, and advance `telegram_update_offset`.
   - Exact 2-phase lifespan shutdown in `app.py` (`C3`):
     `1. RadarScheduler.close() + TelegramService.stop_poller()` -> `2. RadarBatchService.close()` -> `3. AnalystService.close()` -> `4. TelegramService.close()` -> `5. RepairerService / ExploreService / EventBus / Browser / Sandbox / LLM transport` -> `6. uninstall_log_redaction()` -> `7. db.close()`.

### `P4` — Horizontal 4-Domain Template Gallery (`backend/faren/skills/templates.py`, `C4`)
- Curated static catalog (`GET /api/templates`) — 4 horizontal everyday domains using strictly valid `FetchTier` (`Literal["static_http", "browser"]`, `C4`):
  1. `scholarships_grants` — *Scholarships & Grants* / *Burs & Hibe İlanları* (`"static_http"`, 6h, starter skill `scholarships-grants-triage`)
  2. `price_stock_watch` — *Price & Stock Watch* / *Fiyat & Stok Takibi* (`"browser"`, 1h, starter skill `price-stock-signals`)
  3. `competitor_catalog` — *Competitor Catalog & Releases* / *Rakip Katalog & Ürün Güncellemeleri* (`"static_http"`, 12h, starter skill `catalog-release-focus`)
  4. `official_announcements` — *Municipal & Official Announcements* / *Belediye & Resmi Duyurular* (`"static_http"`, 6h, starter skill `official-notice-triage`)
- `POST /api/templates/{template_id}/install-skill`: server-side installation with `is_builtin=True`, `404` on unknown `template_id` or missing `scope_radar_id`, `409` if slug already exists, `audit_log(actor="user", action="skill.template_installed", ...)`.

### `P5` — Bilingual `TR / EN` M7 UI (`C4`, `I3`, `I4`, `m5`)
- **`ExploreCreatePanel.tsx`:** Calm, compact 2×2 (desktop) / 1-column (`360px` mobile) **"Starter templates" / "Başlangıç şablonları"** section above the source form:
  - Loads `/api/templates` with `AbortController` cleanup, silently swallowing BOTH non-OK (`404`, etc.) AND rejected `fetch` (`TypeError` in unmocked standalone unit tests) with zero `console.error` (`I4`).
  - Clicking a card prefills `goal` (in active UI locale) and `fetch_tier` (`"static_http"` or `"browser"`, falling back to `"static_http"` when `!browserAvailable`, `C4`), highlights selected state (`aria-pressed`), and offers a one-click **"Install starter skill" / "Başlangıç yeteneğini kur"** button (`>= 44px`) that transitions calmly to `Installed` / `Kurulu` on `201` OR `409` (`m5`).
- **`SettingsView.tsx` + `PreferencesTab.tsx` + `app.css`:**
  - Adds 5th tab **`Preferences`** / **`Tercihler`** (panel heading `<h2>`: `"Preferences & Alerts"` / `"Tercihler ve Bildirimler"`, `I3`), `tabPreferencesRef`, and updates `End` key to `SETTINGS_TAB_ORDER[SETTINGS_TAB_ORDER.length - 1]` (`m5`).
  - Adds scoped `.tabs--settings` modifier in `app.css` (`flex-wrap: wrap`, mobile `.tabs--settings .tab { flex: 0 1 auto; }`) guaranteeing `0px` horizontal overflow at `360px` and `>= 44px` tab height without affecting `SourceDetailView` (`I3`).
  - **Preference Rules panel:** Create rule form (`kind`, `pattern`, optional `field_name`, `weight` when `boost`, optional `scope_radar_id`), **"Distill from feedback"** button + inline result notice, rule list with `User` / `Distilled` origin badge, enable/disable toggle, and two-step delete.
  - **Telegram panel:** Masked status card (`Configured` / `Not configured` + `masked_chat_id` + `~/.config/faren/.env` setup hint), opt-in enable toggle, **"Send test message"** button, last sent timestamp & scrubbed localized error notice.
- **Zero forbidden EN jargon (`m5`):** Never use `analyst`, `digest`, `polling`, `webhook`, `batch`, `cursor`, `scheduler`, `crawler`, `scraper`, `canary`, or `probation` in any UI string!

### `P6` — `docs/DEMO.md`, Screenshots, `README.md` & L5 Live Eval
- Live screenshots in `docs/screenshots/` (visually inspected via `read_file`):
  - `starter-templates-en-light.png`
  - `settings-preferences-telegram-en-light.png`
- `README.md` updated to Faren **v1.0 (`M0`–`M7` Complete)** with `architecture.md (v2.2)`, new screenshots, and link to `docs/DEMO.md`.
- `docs/DEMO.md`: reproducible 10-minute end-to-end live demo walkthrough.
- `docs/evals/M7-live.md` & `docs/evals/M7-live.results.json`: real OpenRouter `:free` + real Docker sandbox + local fixture + loopback MCP + loopback mock Telegram Bot API 5-scenario L5 eval report (exact `.md` ↔ `.json` number parity, `$0.00` paid, `0` orphan containers, `0` secrets/personal home paths).
