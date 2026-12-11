# M1b Implementation Plan — Brand Tokens, Self-Hosted Typography & Live Table UI

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task inside an isolated worktree (`../faren-m1b`, branch `m1b/live-table-ui`). Every task follows strict TDD for logic/API/hooks/component behavior, zero skipped tests, and zero backend/OpenAPI edits.

**Goal:** Replace the M0 walking-skeleton shell with Faren's Set A (`Offset`) calm Live Table & Change Feed web UI backed by the existing M1a REST + SSE API, shipping both light (`Offset Stone`, default) and dark (`Offset Night`) themes via `prefers-color-scheme` with self-hosted `Atkinson Hyperlegible Next` `.woff2` fonts and zero external network requests.

**Architecture:** Strictly frontend-only milestone (`frontend/` only; zero changes to `backend/`, `frontend/openapi.json`, or `frontend/src/api/generated.ts`). Built around typed OpenAPI REST wrappers (`src/api/sourcesClient.ts`), a coalesced SSE-invalidation + full-reconnect hydration hook (`src/hooks/useSourceMonitor.ts`), schema-driven record/diff derivation helpers (`src/lib/recordView.ts`, `src/lib/format.ts`), and modular calm UI components matching `docs/design/M1-live-table.md` (`Fable kararı, sahip vetosu açık`).

**Tech Stack:** React 19, TypeScript 5.9 (strict), Vite 8, Tailwind CSS 4, Vitest 5 + Testing Library (`jsdom`), `openapi-typescript` generated types (read-only), self-hosted `.woff2` fonts, Set A SVG brand marks.

**Authoritative References:**
- `docs/spec/architecture.md` (Approved v1.4, §1.3, §2.2, §3.9, §6 M1b)
- `docs/design/M1-live-table.md` (Fable-locked layout, states, tokens, and `prefers-color-scheme` contract)
- `docs/brand/brand-identity/faren/kit/A/tokens/tokens.css` & `logo/`
- Visual reference PNGs (in-repo): `docs/design/m1b-reference/` (`option-a-desktop.png`, `option-a-changes-desktop.png`, `option-a-mobile.png`, `option-b-desktop.png`, `states-desktop.png`, `states-dark-desktop.png`) (`n1`)

**Hard Constraints (Checked on Every Task & Final Gate):**
- **ZERO backend or OpenAPI changes:** `git diff --stat main...HEAD -- backend/ frontend/openapi.json frontend/src/api/generated.ts` MUST be empty.
- **ZERO external network requests:** All fonts (`.woff2`) and logos (`.svg`) are served from `frontend/public/`; zero `fonts.googleapis.com` / CDN URLs anywhere in `frontend/`.
- **ZERO hardcoded hex colors or font families in `.tsx` components:** All colors/typography come from `frontend/src/styles/tokens.css`; `#E0304E` (`--mark`) is NEVER applied as normal text color.
- **Both themes (`light` default + `dark` via `prefers-color-scheme`), NO manual theme toggle:** Every visual verification step runs in BOTH light and dark themes.
- **ZERO skipped tests** (`vitest run` must pass with 0 skipped, 0 todo).

---

### Task 1: Self-Hosted Set A Brand Assets, `.woff2` Fonts & Dual-Theme `tokens.css`

**Files:**
- Create: `frontend/public/fonts/atkinson-hyperlegible-next-400.woff2`
- Create: `frontend/public/fonts/atkinson-hyperlegible-next-600.woff2`
- Create: `frontend/public/fonts/atkinson-hyperlegible-next-700.woff2`
- Create: `frontend/public/fonts/OFL.txt` (SIL OFL-1.1 attribution note pointing to Google Fonts source)
- Create: `frontend/public/brand/logo-light.svg` (cropped Set A full-color light lockup)
- Create: `frontend/public/brand/logo-dark.svg` (cropped Set A full-color dark lockup)
- Create: `frontend/public/brand/symbol-light.svg` (Set A light symbol mark)
- Create: `frontend/public/brand/symbol-dark.svg` (Set A dark symbol mark)
- Create: `frontend/public/brand/favicon.svg` (Set A `favicon-32.svg`)
- Modify: `frontend/index.html` (`<html lang="tr">`, Turkish title `Faren`, local `/brand/favicon.svg`, `color-scheme` meta `light dark`, zero CDN links)
- Modify: `frontend/src/styles/tokens.css` (Set A palette scale + light `:root` + `@media (prefers-color-scheme: dark)` + `[data-theme="dark"]` test/future hook + `@font-face` declarations + semantic variables + base rules)
- Create: `frontend/src/styles/tokens.test.ts` (static guard verifying all 3 `.woff2` files & brand SVGs exist, zero external URLs in `index.html`/`tokens.css`, `@media (prefers-color-scheme: dark)` present, `#e0304e` not assigned to `--accent-text`/`--color-text`, and `#af3925`/`#fe846e` danger tokens distinct from accent)

**Steps:**
- [ ] **Step 1:** Write failing static asset & token contract tests in `frontend/src/styles/tokens.test.ts`.
- [ ] **Step 2:** Run `cd frontend && npm test -- src/styles/tokens.test.ts` and verify FAIL.
- [ ] **Step 3:** Compress local OFL-1.1 `Atkinson Hyperlegible Next` `400`/`600`/`700` `.ttf` files (`scratch/m1b-previews-v2/fonts/` or `~/.cache/brand-identity/fonts/instances/`) to `frontend/public/fonts/atkinson-hyperlegible-next-{400,600,700}.woff2` via `woff2_compress`; copy Set A SVGs (`docs/brand/brand-identity/faren/kit/A/logo/` + cropped viewBox variants) into `frontend/public/brand/`; update `frontend/index.html` and `frontend/src/styles/tokens.css` with Set A light + `@media (prefers-color-scheme: dark)` tokens, semantic aliases, `tabular-nums`, underlined links, `:focus-visible`, and `prefers-reduced-motion`.
- [ ] **Step 4:** Verify `npm test -- src/styles/tokens.test.ts && npm run typecheck && npm run build` pass (`0 skipped`).
- [ ] **Step 5:** Commit `feat(ui): wire Set A dual-theme tokens and self-hosted Atkinson woff2 fonts`.

---

### Task 2: Typed REST Client (`sourcesClient.ts`) with Strict Write Headers & Error Normalization

**Files:**
- Create: `frontend/src/api/sourcesClient.ts`
- Create: `frontend/src/api/sourcesClient.test.ts`

**Interfaces:**
- Consumes: `components["schemas"]` from `frontend/src/api/generated.ts` (`SourceSummaryDTO`, `SourceDetailDTO`, `RecordsListResponse`, `ChangeEventsListResponse`, `RunTriggerResponse`, `RecordDTO`, `ChangeEventDTO`).
- Produces:
  - `ApiError` (`status`, `detail`, `isConflict: boolean` for `409`)
  - `fetchSources(signal?) -> Promise<SourceSummaryDTO[]>`
  - `fetchSourceDetail(sourceId, signal?) -> Promise<SourceDetailDTO>`
  - `fetchSourceRecords(sourceId, options?: { status?: "active" | "gone" | "all"; limit?: number; cursor?: string | null; signal?: AbortSignal }) -> Promise<RecordsListResponse>`
  - `fetchSourceChangeEvents(sourceId, options?: { limit?: number; cursor?: string | null; signal?: AbortSignal }) -> Promise<ChangeEventsListResponse>`
  - `triggerSourceRun(sourceId, signal?) -> Promise<RunTriggerResponse>` — ALWAYS sends `method: "POST"`, `headers: { "Content-Type": "application/json", Accept: "application/json" }`, `body: "{}"`, `cache: "no-store"`, and cleanly surfaces `409` conflict via `ApiError.isConflict`.
  - Defensive runtime payload shape validation (never trusts malformed JSON blindly) and URL-encoding of `sourceId` & query parameters (`encodeURIComponent`, `URLSearchParams`).

**Steps:**
- [ ] **Step 1:** Write failing unit tests in `frontend/src/api/sourcesClient.test.ts` covering: all 5 endpoints, `POST /run` exact headers (`Content-Type: application/json`) and body `"{}"`, `409` conflict flagging, `404`/`500` error detail extraction, cursor query forwarding, `AbortSignal` passthrough, and malformed JSON rejection.
- [ ] **Step 2:** Run `npm test -- src/api/sourcesClient.test.ts` and verify FAIL.
- [ ] **Step 3:** Implement `frontend/src/api/sourcesClient.ts`.
- [ ] **Step 4:** Verify `npm test -- src/api/sourcesClient.test.ts && npm run typecheck` pass.
- [ ] **Step 5:** Commit `feat(ui): add typed M1 sources REST client with JSON write contract`.

---

### Task 3: Pure Formatting, Safe URL Validation & Schema-Driven Record/Diff View Models

**Files:**
- Create: `frontend/src/lib/format.ts`
- Create: `frontend/src/lib/recordView.ts`
- Create: `frontend/src/lib/recordView.test.ts`

**Interfaces:**
- Produces in `format.ts`:
  - `isSafeHttpUrl(value: unknown): value is string` — strictly `http:` or `https:` via `new URL(value)` (blocks `javascript:`, `data:`, relative paths).
  - `formatDisplayUrl(url: string): string` — compact host+path display (`127.0.0.1:8765/announcements`).
  - `formatDateTr(isoDateOrTimestamp: string): string` — Turkish date (`15 Ara 2026`) via `Intl.DateTimeFormat("tr-TR")` with safe fallback for non-date strings.
  - `formatTimestampTr(isoTimestamp: string, now?: Date): string` — calm relative/clock label (`bugün 09:42`, `dün 14:15`, or `1 Eki 08:15`).
  - `formatFieldValue(value: unknown, field: FieldDef): string` — formats `int`/`float` (`tr-TR` grouping), `date` (`formatDateTr`), `bool` (`Evet`/`Hayır`), nullish (`—`).
- Produces in `recordView.ts`:
  - `deriveTableColumns(schema: RecordSchema, recordKey: readonly string[])` — selects primary title field, optional external URL field, and tracked display columns (`track_changes === true`, excluding key/title/url so untracked fields like `views_text` never clutter the table).
  - `deriveLatestRunDiffs(events: readonly ChangeEventDTO[], lastRunAt: string | null)` — compares the newest change-event group's `created_at` against `detail.last_run_at` (both written from the exact same `finished_at` UTC timestamp in `orchestrator.py` Stage 5, compared via normalized ISO timestamp equality). Returns `{ isFromLatestRun: boolean, latestChangeAt: string | null, byRecordKey, summary: { newCount, changedCount, goneCount, total }, latestIncident, latestBulkSummary }`. **Crucial (`C1`):** when `isFromLatestRun === false` (e.g., a `v2` change run was followed by a no-change run), `byRecordKey` for live-table highlights MUST be empty (zero accent bars / zero inline diffs on rows), and the toolbar summary MUST NOT display `"Son kontrolde:"` (instead renders a muted non-accented `"Son değişiklik <zaman>"` jump to `Değişiklikler`, or stays hidden).
  - `filterRecords(records, { query, filter, latestRunDiffs })` — supports `all` (`Tümü`), `changed` (`Değişenler` = `new` or `changed` in the latest run when `isFromLatestRun` is true), `gone` (`Kalkanlar` = `record.status === "gone"`), and Turkish case-insensitive search (`toLocaleLowerCase("tr-TR")`) across title, `record_key`, and tracked fields.
  - `groupEventsByRun(events: readonly ChangeEventDTO[])` — groups change feed chronologically by `run_id` preserving newest-first order.
  - `deriveSourceOperationalState(detail, events, sseStatus)` — deterministic derivation of all 7 operational states (SSE disconnected, key-drift `needs_attention`, consecutive-suspect `needs_attention`, `suspect`/stale, `bulk_summary`, silent baseline, pre-first-run empty, `fetch_error` / `interrupted` while `healthy` (`n2`)).

**Steps:**
- [ ] **Step 1:** Write comprehensive failing unit tests in `frontend/src/lib/recordView.test.ts` covering all 7 operational states (including `last_run_status === "interrupted"`), `isSafeHttpUrl` XSS protocol rejection (`javascript:`, `data:`), `views_text` (`track_changes: false`) exclusion, Turkish search (`İ`/`ı`/`Ş`/`ğ`), latest-run summary counts (`1 yeni · 2 değişti · 1 kalktı`), **`C1` no-change run after `v2` run** (verifying `isFromLatestRun === false`, empty row-highlight map, and no `"Son kontrolde"` claim), and `run_id` grouping.
- [ ] **Step 2:** Run `npm test -- src/lib/recordView.test.ts` and verify FAIL.
- [ ] **Step 3:** Implement `frontend/src/lib/format.ts` and `frontend/src/lib/recordView.ts`.
- [ ] **Step 4:** Verify `npm test -- src/lib/recordView.test.ts && npm run typecheck` pass.
- [ ] **Step 5:** Commit `feat(ui): add Turkish formatters and schema-driven record/diff view models`.

---

### Task 4: Coalesced SSE Invalidation & Full-Reconnect Hydration Hook (`useSourceMonitor`)

**Files:**
- Create: `frontend/src/hooks/useSourceMonitor.ts`
- Create: `frontend/src/hooks/useSourceMonitor.test.ts`

**Interfaces:**
- Consumes: `createSSEConnection` (`src/api/sseClient.ts`), `sourcesClient.ts`.
- Produces `useSourceMonitor({ eventsUrl, eventSourceFactory, reconnectDelayMs, invalidationDebounceMs })`:
  - Hydrates `sources` on mount, auto-selects first source (or preserves currently selected `sourceId`), and loads `detail`, `records` (`status=all`), and `changeEvents` in parallel.
  - **Coalesced SSE invalidation:** Burst of `run.started`, `fetch.completed`, `extract.completed`, `diff.computed`, `health.changed`, `run.finished` events within `invalidationDebounceMs` (default `80ms`, immediate flush on `run.finished` / `health.changed`) coalesces into a single serialized REST refresh, canceling superseded fetches with `AbortController` and ignoring stale sequence completions (zero race conditions).
  - **Full reconnect hydration:** Transition `disconnected -> connected` unconditionally triggers a full REST refresh of sources + selected source detail + records + change events so zero changes are missed during SSE disconnect.
  - **Manual run trigger:** `triggerRun()` calls `POST /api/sources/{id}/run` with `{}`, sets `isRunning`, handles `409 Conflict` gracefully (surfaces non-alarming status note `"Kontrol zaten sürüyor"` and refreshes state), and reconciles cleanly when SSE `run.finished` arrives.
  - **Cursor pagination:** `loadMoreRecords()` and `loadMoreEvents()` append next pages cleanly using `next_cursor` without losing existing items; full refresh resets cursor cleanly to fresh head.

**Steps:**
- [ ] **Step 1:** Write failing unit/hook tests in `frontend/src/hooks/useSourceMonitor.test.ts` covering: initial hydration, burst SSE event coalescing (5 rapid events -> 1 refresh), SSE `disconnected -> connected` full refetch with zero lost changes, aborting stale in-flight fetches on rapid source switching, `POST /run` `200` & `409` handling, and `loadMoreRecords` / `loadMoreEvents` cursor appending.
- [ ] **Step 2:** Run `npm test -- src/hooks/useSourceMonitor.test.ts` and verify FAIL.
- [ ] **Step 3:** Implement `frontend/src/hooks/useSourceMonitor.ts`.
- [ ] **Step 4:** Verify `npm test -- src/hooks/useSourceMonitor.test.ts && npm run typecheck` pass.
- [ ] **Step 5:** Commit `feat(ui): add coalesced SSE invalidation and reconnect hydration hook`.

---

### Task 5: App Shell — Left Sidebar, Desktop Topbar, Mobile Source Switcher & Icons

**Files:**
- Create: `frontend/src/components/Icons.tsx` (crisp 16px inline SVG icons: check-circle, alert-triangle, alert-octagon, clock, refresh, search, external-link, chevron-down, arrow-right, minus-circle, layers, flag, inbox, wifi-off — zero external icon library)
- Create: `frontend/src/components/AppShell.tsx` (desktop `256px` sidebar with theme-aware `<picture>` Set A lockup + source list, `56px` topbar with breadcrumb + `Canlı`/`Bağlanıyor`/`Bağlantı kesildi` status, `60px` mobile bar with `<picture>` symbol + accessible source selector menu + live dot, skip-link `İçeriğe geç`)
- Create: `frontend/src/components/AppShell.test.tsx`

**Details:**
- Theme-aware `<picture>` uses `<source media="(prefers-color-scheme: dark)" srcSet="/brand/logo-dark.svg" />` + `<img src="/brand/logo-light.svg" alt="Faren" />` (same for mobile symbol) so both themes render exact Set A logos with zero JS theme state and zero flash!
- Every sidebar source item shows icon + name + secondary status line (e.g., `Sağlıklı · 6 kayıt`, `Şüpheli · bayat`, `İlgilenmeniz gerekiyor`, `Kontrol başarısız`, `Henüz kontrol edilmedi`).
- **No manual theme toggle button.**

**Steps:**
- [ ] **Step 1:** Write failing tests in `frontend/src/components/AppShell.test.tsx` covering: multi-source sidebar rendering, active `aria-current="page"` selection, keyboard/click switching, mobile source selector dropdown switching, and all 3 SSE connection indicator labels (`Canlı`, `Bağlanıyor`, `Bağlantı kesildi`).
- [ ] **Step 2:** Run `npm test -- src/components/AppShell.test.tsx` and verify FAIL.
- [ ] **Step 3:** Implement `Icons.tsx` and `AppShell.tsx`.
- [ ] **Step 4:** Verify `npm test -- src/components/AppShell.test.tsx && npm run typecheck` pass.
- [ ] **Step 5:** Commit `feat(ui): build calm AppShell with sidebar, topbar, and mobile switcher`.

---

### Task 6: Source Header & 7 Operational State Banners (`SourceHeader` + `StateBanner`)

**Files:**
- Create: `frontend/src/components/SourceHeader.tsx`
- Create: `frontend/src/components/StateBanner.tsx`
- Create: `frontend/src/components/StateBanner.test.tsx`

**Details:**
- `SourceHeader`: renders `<h1>` source name, safe clickable `seed_url`, formatted `last_run_at`, orthogonal health indicator (`Sağlıklı`, `Şüpheli` + `Bayat`, `İlgilenmeniz gerekiyor`) + `Kontrol başarısız` warning when `last_run_status === "fetch_error"` or `"interrupted"`, and `Şimdi kontrol et` primary CTA (`disabled` + spinner while running).
- `StateBanner`: renders calm, non-alarmist inline notices for:
  1. SSE disconnected (`Bağlantı kesildi` — live updates paused, table accurate as of last check, full reload on reconnect)
  2. Key drift (`needs_attention` + `key_drift` — explicit M1 recovery note that site keys must return; manual `rebaseline` arrives in M4; prior records preserved)
  3. Consecutive suspect escalation (`needs_attention` + `consecutive_suspect_escalation` — 3 consecutive extraction/empty failures, prior records preserved)
  4. Suspect/stale (`suspect` + `is_stale` — current count `N/3`, diff skipped, prior records preserved)
  5. Fetch error / interrupted run (`last_run_status === "fetch_error"` or `"interrupted"`, `n2`) — health remains `Sağlıklı`, shows sanitized single-line `last_error_message` in monospace box, confirms no drift counted
  6. Run conflict / API error (`409` quiet info notice or transient error retry notice)

**Steps:**
- [ ] **Step 1:** Write failing component tests in `frontend/src/components/StateBanner.test.tsx` verifying every single operational state notice, M1 key-drift recovery copy, `fetch_error` preserving `Sağlıklı` while showing `last_error_message`, and `Şimdi kontrol et` trigger/busy state.
- [ ] **Step 2:** Run `npm test -- src/components/StateBanner.test.tsx` and verify FAIL.
- [ ] **Step 3:** Implement `SourceHeader.tsx` and `StateBanner.tsx`.
- [ ] **Step 4:** Verify `npm test -- src/components/StateBanner.test.tsx && npm run typecheck` pass.
- [ ] **Step 5:** Commit `feat(ui): add SourceHeader and operational state banners`.

---

### Task 7: Live Records Table, Mobile Cards, Search/Filter Toolbar & Clickable Summary Bar

**Files:**
- Create: `frontend/src/components/RecordsToolbar.tsx` (search box + `Tümü` / `Değişenler` / `Kalkanlar` segmented filter + Fable-locked clickable summary on right of desktop toolbar / single line below filters on mobile, calling `onOpenChanges()` on click: displays `"Son kontrolde: 1 yeni · 2 değişti · 1 kalktı"` ONLY when `isFromLatestRun === true`, and switches to muted `"Son değişiklik <zaman>"` when a newer no-change run occurred (`C1`); when `hasMoreRecords` (`next_cursor !== null`), clearly labels loaded-page filter scope `"Yüklenenler içinde"` or omits exact filtered subset counts so unloaded records are not misrepresented (`n3`)).
- Create: `frontend/src/components/RecordsTable.tsx` (desktop hairline `<table>` + mobile `<ul class="cards">` sharing exact diff/state semantics: `2px` `--mark` left accent on `new`/`changed` ONLY when `isFromLatestRun === true`, inline `before → after` diff with subtle `--change-bg` highlight, muted struck-through `gone` rows, safe external URL icon button, stale footer `"Bu kayıtlar ... son sağlıklı kontrolden"`, and `"Daha fazla yükle"` cursor pagination button, plus quiet pre-first-run empty state & zero-search-match state)
- Create: `frontend/src/components/RecordsTable.test.tsx`

**Steps:**
- [ ] **Step 1:** Write failing tests in `frontend/src/components/RecordsTable.test.tsx` covering: baseline rendering (zero accent bars), `v1 -> v2` diffs (`new`, `changed` inline `old -> new`, `gone` struck-through), **`C1` post-`v2` no-change run** (no `"Son kontrolde"` summary and zero row accent bars; muted `"Son değişiklik ..."` link still jumps to `Değişiklikler`), `views_text` hidden, unsafe `javascript:` URL NOT rendered as link, toolbar search + filter buttons (`Tümü` / `Değişenler` / `Kalkanlar`) + `hasMoreRecords` loaded-scope indicator (`n3`), clickable summary bar invoking `onOpenChanges`, stale footer text, pre-first-run empty state with CTA, and `Daha fazla yükle` cursor button.
- [ ] **Step 2:** Run `npm test -- src/components/RecordsTable.test.tsx` and verify FAIL.
- [ ] **Step 3:** Implement `RecordsToolbar.tsx` and `RecordsTable.tsx`.
- [ ] **Step 4:** Verify `npm test -- src/components/RecordsTable.test.tsx && npm run typecheck` pass.
- [ ] **Step 5:** Commit `feat(ui): implement calm Live RecordsTable, mobile cards, and summary bar`.

---

### Task 8: Change Feed Tab (`ChangeFeed`) — Grouped Runs, `bulk_summary`, `incident` & Silent Baseline

**Files:**
- Create: `frontend/src/components/ChangeFeed.tsx`
- Create: `frontend/src/components/ChangeFeed.test.tsx`

**Details:**
- Renders grouped runs (newest first) inside `max-width: 880px` calm hairline list:
  - Per-record events (`new`, `changed`, `gone`) with icon + label, record title & key, inline `before → after` diff for changed fields, and formatted timestamp.
  - `bulk_summary` card (`Toplu` + `Dönem listesi yenilendi`, showing `gone_count` removed / `new_count` added + `Kayıtları gör` button switching back to `Kayıtlar`).
  - `incident` row (`key_drift` or `consecutive_suspect_escalation`) with clear calm explanation.
  - Silent baseline empty state (`Henüz değişiklik yok. İlk kontrolde N kayıt başlangıç listesi olarak kaydedildi ve bildirim gönderilmedi.`) and pre-first-run empty state.
  - Cursor pagination (`Daha fazla yükle`) when `next_cursor !== null`.

**Steps:**
- [ ] **Step 1:** Write failing tests in `frontend/src/components/ChangeFeed.test.tsx` covering: grouped run order, `new`/`changed`/`gone` diff rendering, `bulk_summary` card + `Kayıtları gör` callback, `incident` (`key_drift` and `consecutive_suspect_escalation`), silent baseline message, and `Daha fazla yükle` pagination.
- [ ] **Step 2:** Run `npm test -- src/components/ChangeFeed.test.tsx` and verify FAIL.
- [ ] **Step 3:** Implement `ChangeFeed.tsx`.
- [ ] **Step 4:** Verify `npm test -- src/components/ChangeFeed.test.tsx && npm run typecheck` pass.
- [ ] **Step 5:** Commit `feat(ui): implement ChangeFeed tab with bulk summary and incident views`.

---

### Task 9: Assemble `App.tsx`, Layout Styles (`app.css`) & Full Frontend Integration Tests

**Files:**
- Create: `frontend/src/styles/app.css` (all semantic layout/table/card/feed/banner/mobile styles using ONLY `tokens.css` variables — ZERO hardcoded hex colors or font names, exact calm spacing and `@media (max-width: 720px)` breakpoints from `docs/design/M1-live-table.md`)
- Modify: `frontend/src/main.tsx` (import `./styles/tokens.css` and `./styles/app.css`)
- Modify: `frontend/src/App.tsx` (wire `useSourceMonitor`, `AppShell`, `SourceHeader`, `StateBanner`, accessible `Kayıtlar` / `Değişiklikler` tabs with keyboard arrow support, `RecordsToolbar`, `RecordsTable`, `ChangeFeed`, plus empty-workspace state when `sources` is empty)
- Create: `frontend/src/App.test.tsx` (end-to-end Vitest + Testing Library integration tests: initial REST hydration, tab switching & clickable summary jump, manual `Şimdi kontrol et` `POST /run`, live SSE `run.finished` auto-updating table without page reload, SSE disconnect banner + reconnect full refetch with zero lost changes, key-drift/suspect/bulk-rotation/fetch-error rendering, and static CSS audit asserting ZERO hardcoded `#...` hex literals or CDN URLs in `src/**/*.tsx` and `src/styles/app.css`!)

**Steps:**
- [ ] **Step 1:** Write failing integration + static CSS hygiene tests in `frontend/src/App.test.tsx`.
- [ ] **Step 2:** Run `npm test -- src/App.test.tsx` and verify FAIL.
- [ ] **Step 3:** Implement `frontend/src/styles/app.css`, update `frontend/src/main.tsx` and `frontend/src/App.tsx`.
- [ ] **Step 4:** Run full frontend verification:
  ```bash
  cd frontend
  npm run typecheck
  npm test
  npm run build
  ```
  Verify `0 skipped`, `0` TypeScript errors, clean Vite production bundle, and zero OpenAPI/backend diff.
- [ ] **Step 5:** Commit `feat(ui): assemble M1b Live Table & Change Feed application`.

---

### Task 10: Real-Browser Dual-Theme End-to-End Verification (Brave DevTools MCP + Firefox `tr-TR` + Mobile)

**Files:**
- None modified unless a real visual/a11y/runtime defect is discovered during live browser inspection (any defect found gets a regression test + targeted fix commit before closing!).

**Verification Matrix (MUST run against live `uv run faren demo` + Vite dev/preview server — zero mocks!):**
1. **Live Stack Launch:** Start `uv run faren demo` (fixture + Faren API on `127.0.0.1:8000` + `127.0.0.1:8765`) and `npm run dev` (`127.0.0.1:5173`, proxying `/api`).
2. **Brave DevTools MCP Verification — BOTH Themes (`light` default AND `prefers-color-scheme: dark` emulation) × BOTH Viewports (`1440×900` desktop AND `360×800` mobile):**
   - Inspect network requests: **0 external requests** (every asset from `127.0.0.1:5173`, local `.woff2` loaded with `200`, `document.fonts` confirms `Atkinson Hyperlegible Next` `400`/`600`/`700` `loaded`).
   - Inspect console messages: **0 console errors, 0 uncaught exceptions**.
   - Live interactive scenario walkthrough (no manual page refresh! Switch modes via `POST http://127.0.0.1:8765/_fixture/mode` with `{"mode": "..."}` (`C2`); reset back to `v1` + trigger run between fault scenarios so states never mix!):
     - Pre-first-run / `v1` baseline → click `Şimdi kontrol et` → verify silent baseline (`6` active records, `0` changes, zero accent bars).
     - Switch fixture to `v2` → trigger run → verify live SSE update renders `Son kontrolde: 1 yeni · 2 değişti · 1 kalktı` summary bar, `2px` left bars, inline `before → after` diffs, and clicking summary opens `Değişiklikler`.
     - Trigger a second no-change run on `v2` (`C1`) → verify `"Son kontrolde"` and row accent bars clear cleanly, replaced by quiet `"Son değişiklik <zaman>"` link.
     - Switch fixture to `v3_keydrift` → trigger run → verify `İlgilenmeniz gerekiyor` + M1 recovery banner + prior records preserved (`<= 1` incident event).
     - Reset fixture to `v1` → trigger run → verify recovery back to `Sağlıklı`.
     - Switch fixture to `v3_empty` → trigger 3 consecutive runs (`C2`) → verify `1/3` and `2/3` show `Şüpheli` + `Bayat` with prior records preserved, and `3/3` escalates to `İlgilenmeniz gerekiyor` (`consecutive_suspect_escalation`, single incident).
     - Reset fixture to `v1` → trigger run → verify full recovery back to `Sağlıklı`.
     - Switch fixture to `v3_layout` → trigger run → verify `Şüpheli` + `Bayat` (diff skipped, prior records preserved) → reset to `v1` + run → verify `Sağlıklı`.
     - Switch fixture to `bulk_rotation` → trigger run → verify single `bulk_summary` card in `Değişiklikler` + `Sağlıklı`.
     - Switch fixture to `fetch_error_403` (and `fetch_error_429` or `fetch_error_timeout`) → trigger run → verify `Kontrol başarısız` notice + sanitized single-line `last_error_message` while `Sağlıklı` preserved.
     - Simulate SSE disconnect & reconnect (restart API or toggle offline) → verify `Bağlantı kesildi` banner and zero lost changes on reconnect.
   - Automated DOM measurements in BOTH themes and BOTH viewports:
     - `scrollWidth <= clientWidth` (0 horizontal overflow at `360px` and `1440px`).
     - Every visible interactive control (`button`, `a`, `input`) has `height >= 44px` (or `width >= 44px && height >= 44px` for icon buttons).
     - Zero elements render normal text in `#E0304E`; dark-mode diff highlight and `#F8606F` contrast verified visually from saved screenshots in `scratch/m1b-verify/`.
3. **Firefox (`tr-TR`) Verification:** Open the live app in headless/scripted Firefox (`LC_ALL=tr_TR.UTF-8` / `tr-TR` locale) in both light and dark color schemes, verify Turkish date/number formatting, font rendering, zero console errors, zero external requests, and capture verification screenshots.
4. **Real-Phone Readiness (`adb reverse`, `n4`):** Check `adb devices`; if a physical Android phone is attached, run `adb reverse tcp:5173 tcp:5173 && adb reverse tcp:8000 tcp:8000` and verify live access + dark-mode diff highlight / `#F8606F` contrast without loosening localhost guards; if NO physical phone is attached, explicitly keep real-phone verification as an **open item for Fatih in `STATUS.md`** (do NOT mark real-phone check done!).
5. **Final Gate Commands:**
   ```bash
   cd ../faren-m1b
   git diff --stat main...HEAD -- backend/ frontend/openapi.json frontend/src/api/generated.ts  # MUST be empty
   cd frontend && npm run typecheck && npm test && npm run build
   cd .. && uv run pytest -m "not docker and not llm_live" -rs
   ```

---

## Acceptance Criteria Checklist (Maps to Opus M1b Validator Criteria #1–#8)
1. **Live Update Without Refresh:** Fixture `v1 -> v2` updates Live Table and clickable summary bar via SSE invalidation without reloading the page.
2. **SSE Disconnect/Reconnect Safety:** Disconnect surfaces calm banner while preserving data; reconnect performs full REST refetch with zero lost changes.
3. **All 7 Operational States Accurate:** Disconnected, key-drift (`needs_attention` + M1 recovery note), suspect/stale (`1/3..3/3`), bulk rotation (`bulk_summary`), silent baseline, pre-first-run empty, and `fetch_error` (preserving `Sağlıklı` + single-line `last_error_message`).
4. **Dual-Theme `prefers-color-scheme` Without Manual Toggle:** Both Set A themes (`Offset Stone` light default + `Offset Night` dark) render cleanly with zero manual toggle button, verified in Brave + Firefox.
5. **Brand, Token & A11y Discipline:** Zero hardcoded hex/fonts in components, `#E0304E` never normal text, danger `ΔE >= 10` separated, links always underlined, `>= 44px` tap targets, zero horizontal scroll at `360px`, status never color-only.
6. **Zero External Network Requests:** `Atkinson Hyperlegible Next` `.woff2` (`400`/`600`/`700`) and Set A SVGs served locally; `0` external requests in Brave & Firefox network audit.
7. **Write Guard Compliance & Pagination:** `POST /api/sources/{id}/run` sends `Content-Type: application/json` + `{}` and handles `409`; `records` and `change-events` honor cursor pagination (`Daha fazla yükle`).
8. **Strict Scope Boundary & Zero Skips:** Zero changes outside `frontend/` (zero backend/OpenAPI drift), no M2c–M7 features (no scheduler, Explorer, Analyst/feedback, rebaseline, X-Ray, manual theme switcher), `0 skipped` in Vitest & pytest.
