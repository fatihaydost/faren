# M5 Design Specification — Agent X-Ray, Manual Hood, Encrypted Secrets & UI Polish

- **Status:** Approved v2 (locked by `faren-arch` regate under owner delegation, owner veto open)
- **Visual System:** Set A (**Offset** — Stone `#F4F6F5` / `#FFFFFF`, Deep Pine `#1D4B43`, Crimson `#BE1A3C` / `#E0304E`, Terracotta Danger `#AF3925`; Night `#0B1110` / `var(--surface)` `#171D1C` via `prefers-color-scheme`, zero manual theme toggle, self-hosted `Atkinson Hyperlegible Next`, zero external CDN URLs, **zero inline `style=` attributes anywhere in JSX**)
- **Languages:** Native bilingual **`TR | EN`** across all new M5 views AND server-generated Analyst briefs / host fallback alerts. Locale precedence: `?lang=` URL param > `localStorage` (`faren.locale`) > server `GET /api/preferences` (`ui_locale`) > `navigator.language`. Explicit user clicks on the desktop `TR | EN` switcher or mobile toggle invoke an optional fire-and-forget `PUT /api/preferences` callback in `App.tsx` (never inside `setActiveLocale()` in `i18n/index.tsx`).

---

## 1. Visual Hierarchy & Quiet Integration Principle

The main Live Table (`RecordsTable` + `ChangeFeed`) stays **100% calm and uncluttered** for everyday monitoring. Power-user inspection and manual controls live behind two quiet, explicitly opened surfaces:

1. **Source X-Ray & Manual Hood Drawer** — opened from a quiet secondary button (`X-Ray`, `>= 44px`, ghost button style) next to `Check now` in `SourceHeader`.
   - **Dialog Accessibility (`I5`):** Rendered with `role="dialog"`, `aria-modal="true"`, `aria-labelledby`, initial focus moved into the drawer header/close control on open, focus trapped within the drawer (`inert` on background shell or focus loop), `Esc` / backdrop / close button (`>= 44px`) restores focus to the triggering `X-Ray` button, and unsaved manual-editor changes trigger a calm inline close confirmation before discarding.
   - Desktop: wide slide-over drawer (`max-width: 760px`, `100vh`, `background: var(--surface)`, crisp `1px solid var(--border)` left edge).
   - Mobile (`360px`): full-screen sheet (`width: 100vw`, `overflow-x: hidden`, sticky top bar with `>= 44px` close button, scrollable tab strip).
   - **3 focused tabs (`role="tablist"`, `tabIndex={0}` on `tabpanel`, arrow-key navigation):**
     - **Tab 1 — Timeline & Usage (`Zaman Çizelgesi ve Kullanım` / `Timeline & Usage`):**
       - **Graduation & Health Meter:** visual 2-step progress indicator (`Exploring → Verification k/2 → Auto ($0)`), current `health_state`, daily Canary (`used/3`) and Repair (`used/4`) budget meters.
       - **7-Day Token Usage Strip (`I5` zero inline `style=`):** rendered using native `<progress max={maxTokens} value={dayTokens} />` or SVG `<rect width={...} />` bars (NEVER `style={{ width: ... }}`!) aggregated from per-source persisted tables (`runs` + `explore_sessions` + `repair_attempts` + `radar_briefs`, avoiding double-counting), plus total `$0.00` steady-state runs vs LLM-assisted runs.
       - **Persisted Live Timeline:** chronological list of redacted `run_events` (icon + timestamp + localized label + token badge; auto-refreshes via `after_event_id` on live SSE events; `Load more` cursor pagination).
     - **Tab 2 — Specs & Rollback (`Sürümler ve Düzenle` / `Specs & Rollback`):**
       - **Version List:** immutable `vN` list (`active` indicator, author badge `Keşif / Explore`, `Otomatik onarım / Auto-repair`, `Manuel / Manual`, `Geri alma / Rollback`, tier, timestamp, summary).
       - **Unified Diff Viewer:** select any two versions (`vA → vB`) to view structured `FetchPlan` / `Expectations` changes and syntax-clean line-by-line extractor diff (`+` green-tinted, `-` red-tinted using Offset CSS classes, `font-family: var(--font-mono)`).
       - **One-Click Rollback:** button on any non-active schema-compatible version with calm inline two-step confirmation (`"v1 sürümüne geri dönülsün mü? Yeni bir v3 sürümü oluşturulur."` / `"Roll back to v1? This creates a new v3 version."`), keeping full append-only history. If the source was not healthy, rollback transitions to `probation` (keeping stale indicator until the next live check passes).
       - **Manual Editor (Code + FetchPlan + Secret Header Binding):**
         - For `kind="code"` sources: editable Python extractor textarea (monospace, `spellCheck={false}`), `fetch_tier` selector, `seed_url`, `expectations` (`min_records`, `can_be_empty`), optional Tier 1 `secret_header_refs` bindings (header name + secret dropdown; disabled with calm note when `tier === "browser"`), and change summary.
         - For `kind="builtin"` sources (e.g. `faren demo`): shows calm `"Yerleşik çıkarıcı"` / `"Built-in extractor"` notice; allows editing `fetch_plan` / `expectations` / `summary` (keeping `builtin`) without requiring custom Python code.
         - Locked schema reminder banner (`"Şema ve kayıt anahtarı kilitlidir"` / `"Schema and record key are locked"`).
         - Two explicit `>= 44px` actions: **`Test et (Kuru çalıştırma)` / `Dry-run test`** (runs edited code in offline sandbox against pinned snapshot and shows preview rows / errors without saving) and **`Kaydet ve etkinleştir` / `Save & activate`** (runs AST + sandbox validation, commits `vN+1` `author="manual"`).
     - **Tab 3 — Snapshots (`Anlık Görüntüler` / `Snapshots`):**
       - Lists persisted snapshot bundles (`fetched_at`, size, document count, `pinned` / `last healthy` badges, captured XHR count).
       - Click any bundle/document/XHR to inspect bounded redacted preview (max 32 KiB UTF-8, monospace `<pre>`). PDF bundles show metadata + calm notice (`"PDF içeriği güvenlik nedeniyle yalnızca yalıtılmış ortamda okunur"` / `"PDF bytes are parsed strictly inside the isolated sandbox"`).

2. **Workspace Settings View (`Ayarlar` / `Settings`)** —
   - Desktop: quiet topbar button (`>= 44px`, next to `Alerts`).
   - Mobile (`360px`, `I5`): placed cleanly inside the mobile source/workspace switcher sheet (never adding a 6th element to `.mbar` so switcher width stays generous at `360px`!).
   - **2 focused tabs:**
     - **Tab 1 — Secrets (`Gizli Anahtarlar` / `Secrets`):**
       - Write-only notice banner (`"Değerler şifreli saklanır ve bir daha gösterilmez"` / `"Values are encrypted at rest and never shown again"`).
       - Create form: `name` (slug), `kind` (`HTTP Header` / `Cookie` — M5 scope strictly Tier 1 source auth per `I1`), `allowed_domains` (comma-separated exact hostnames, required), `value` (`type="password"`, cleared immediately after submit).
       - Existing secrets list: `name`, `kind`, `allowed_domains`, referencing source count, **`Değiştir` / `Rotate`** inline form (`PUT /api/secrets/{name}`), and **`Sil` / `Delete`** (`DELETE /api/secrets/{name}` sending `Content-Type: application/json` + `"{}"` per `I5`, two-step inline confirmation; `409` localized message if referenced by an active source).
     - **Tab 2 — Models (`Modeller` / `Models`):**
       - Shows active `:free` billing guard status (`Ücretsiz model koruması etkin` / `Free-model guard active` vs paid opt-in) and workspace-wide 7-day token summary from `GET /api/usage`.
       - Role selector (`explorer`, `canary`, `repairer`, `analyst`) listing ordered failover targets (`provider` strictly `openrouter` or `openai_compat`, `priority`, `model`, `base_url`, `timeout_s`, `max_tokens`, `enabled`, preserving `extra_body`, `supports_structured_output`, and `response_format_mode` verbatim on round-trip per `C1`!) + inline save (`PUT /api/model-configs/{role}`) with calm localized feedback (including `B-R1` rejection and `reloaded=false` restart note when LLM started disabled).

---

## 2. Queued UI / A11y Polish Included in M5

1. **WCAG AA Contrast Fix (`M1b m5`):** Darken light-mode `--faint` from `#6E7573` (`4.34:1` on `#F4F6F5`) to **`#596260`** (`5.79:1` on `#F4F6F5`, `6.29:1` on `#FFFFFF`, `5.30:1` on `#EAECEB`). Dark `--faint` (`#9EA3A1`) remains `>= 5.50:1` everywhere.
2. **A11y Semantics (`M1b m4`):**
   - Render `ChangeFeed` run group headers as semantic `<h3>` elements.
   - Set `tabIndex={0}` on active `role="tabpanel"` containers for keyboard traversal.
   - Add visually hidden (`sr-only`) `aria-live="polite"` status region announcing SSE live/reconnecting/disconnected transitions and incoming run updates.
3. **Forced-Colors & Mobile Hygiene (`M1b m9` / `W6`):**
   - Add `@media (forced-colors: active)` explicit `1px solid CanvasText` / `2px solid Highlight` focus/border fallback for `.search` and controls.
   - Eliminate dangling trailing `·` separator when meta items wrap on `360px` mobile (`SourceHeader`).
   - Consolidate duplicated `sanitizeSingleLine` helpers into `frontend/src/lib/format.ts`.
4. **Sidebar `Browser unavailable` Parity (`M4b Opus W2`):**
   - In `AppShell.tsx`, when `source.last_run_status === "sandbox_unavailable"` and `source.fetch_tier === "browser"`, display `"Tarayıcı erişilemiyor"` / `"Browser unavailable"` instead of `"Sandbox erişilemiyor"` / `"Sandbox unavailable"`.
5. **Multi-Source Alert Link Disambiguation (`M3 m5`):**
   - When multiple alert links inside a single `Alert` share the same display title, append the quiet source name disambiguator (`"Title — Source Name"`).
6. **Bidirectional Probation Badge Localization (`I4`):**
   - Update `localizeProbationBadge` in `frontend/src/lib/recordView.ts` to translate BOTH directions (`"Doğrulama k/N"` ↔ `"Verifying k/N"`) when switching between `TR` and `EN`.
7. **Rebaseline-Archived Clarity (`M4a-1 W1`):**
   - Clarify two-step rebaseline confirmation copy in `TR`/`EN` to state explicitly that prior-key rows are archived under `Removed` / `Kalkanlar`, keeping `ChangeFeed` info card calm.
8. **Live Locale Re-translation (`Public+i18n m2`):**
   - Clear or re-localize active transient notices on live `TR | EN` switch, and sync explicit user selection to `PUT /api/preferences` via `App.tsx` callback so backend Analyst briefs and host fallback alerts emit matching `TR` or `EN` prose.
9. **Zero Forbidden Jargon & Zero Inline Styles:**
   - Never leak raw Python tracebacks, `browser_unavailable:`, `sandbox_unavailable:`, `invalid_content_type:`, or Fernet/SQLite internals to UI text; zero `style=` attributes anywhere in JSX (enforced by `App.test.tsx`).
