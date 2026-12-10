# Faren — M1b Live Table & Change Feed Design Specification

- **Status:** Approved (`Fable kararı, sahip vetosu açık` — Fable 5.2 decision under owner delegation on 2026-12-10; plan & design `APPROVE` with C1/C2 + n1–n4 applied; owner veto remains open)
- **Visual Reference (In-Repo):** `docs/design/m1b-reference/` (`option-a-desktop.png`, `option-a-changes-desktop.png`, `option-a-mobile.png`, `option-b-desktop.png`, `states-desktop.png`, `states-dark-desktop.png` — crafted by Opus 5.5 Medium and visually verified across `1440×900` and `360×800` in light & dark themes, 0 external requests, 0 console errors, 0 horizontal overflow, 0 `<44px` tap targets)
- **Brand Kit:** Set A (`Offset`) — `docs/brand/brand-identity/faren/kit/A/` (`#1D4B43` Spruce, `#F4F6F5` Stone, `#E0304E` Crimson-Vermilion mark/signal, `#BE1A3C` accessible light accent text, `#F8606F` dark accent, `#AF3925` light danger, `#FE846E` dark danger)
- **Typography:** Self-hosted `Atkinson Hyperlegible Next` (OFL-1.1, weights `400`, `600`, `700`, converted to `.woff2` in `frontend/public/fonts/`), tabular figures (`font-variant-numeric: tabular-nums`) for keys, dates, counts, and numeric values. Zero CDN requests.
- **UI Copy Language:** Turkish (`<html lang="tr">`, `tr-TR` locale formatting for dates, timestamps, and numbers).

---

## 1. Locked Layout & Information Architecture

### 1.1 Desktop Shell (`> 720px`)
- **Two-column application shell** (`256px` left sidebar + fluid main workspace, content column capped at `1180px`, `padding: 32px 40px 48px`):
  - **Left Sidebar (`--sidebar`, `1px` hairline right border `--hair`):**
    - Brand lockup (`full-color-crop.svg` in light, `full-color-dark-crop.svg` in dark, `height: 22px`, `min-height: 44px` row).
    - Section label: `Kaynaklar`.
    - Source list (`SourceSummaryDTO[]`): each item is a single `min-height: 48px` selectable button/link showing the source health icon (color + shape, never color alone), source `name`, and compact secondary status line (e.g., `Sağlıklı · 6 kayıt`, `Şüpheli · bayat`, `İlgilenmeniz gerekiyor`, or `Henüz kontrol edilmedi`). Active item uses `--nav-active` background without heavy outlines.
  - **Top Bar (`56px`, hairline bottom border `--hair`):**
    - Left breadcrumb: `Kaynaklar / <active source name>`.
    - Right live connection status (`role="status"`, `aria-live="polite"`):
      - Connected: green dot + `Canlı`
      - Connecting: neutral/warning dot + `Bağlanıyor`
      - Disconnected: warning icon + `Bağlantı kesildi`
    - **No manual theme toggle** in M1b (deferred to M5).
  - **Page Header:**
    - Left: `<h1>` source name (`30px`, weight `700`), single quiet metadata row below: clickable `seed_url` (safe `http://`/`https://` link, underlined, `>= 44px` vertical hit area), `Son kontrol <relative/formatted time>`, and health indicator (`Sağlıklı` / `Şüpheli` + `Bayat` / `İlgilenmeniz gerekiyor` — plus `Kontrol başarısız` warning when `last_run_status === "fetch_error"` or `"interrupted"`).
    - Right: primary CTA button `Şimdi kontrol et` (`min-height: 44px`, `--primary` fill, `--on-primary` text). Shows busy/in-flight state (`Kontrol ediliyor…`) while `POST /api/sources/{id}/run` is pending and handles `409 Conflict` gracefully without flashing an error banner.

### 1.2 Tabs & Inline Change Summary (Fable Ruling 1a)
- **Two underline tabs** (`role="tablist"`, `min-height: 44px`):
  1. `Kayıtlar` + live count (`total_count` of current view / active+gone records)
  2. `Değişiklikler` + live change-event count (`total_count` from `/change-events`)
- **Records Toolbar (`Kayıtlar` tab):**
  - Left: search input (`44px` height, `300px` desktop / `100%` mobile, client-side filter over loaded records by title/key/tracked fields) + quiet segmented filter (`Tümü`, `Değişenler`, `Kalkanlar`, `min-height: 44px`, only active button bordered). When `next_cursor !== null` (unloaded pages exist), clearly label loaded-page scope (`Yüklenenler içinde`) or omit exact counts for filtered subsets so unloaded records are never misrepresented (`n3`).
  - **Right (Option B addition locked by Fable + C1 latest-run truth rule):**
    - Verified in `backend/faren/sources/orchestrator.py`: Stage 5 writes the exact same UTC `finished_at` to `ChangeEvent.created_at` and `Source.last_run_at`.
    - **When the most recent change-event group matches `detail.last_run_at`** (the latest run genuinely produced record diffs): display the clickable summary `Son kontrolde: 1 yeni · 2 değişti · 1 kalktı` (showing only non-zero parts) AND highlight those rows in the Live Table (`2px` `--mark` left bar + inline `before → after` diff).
    - **When a newer no-change run has executed after the last change** (`latestGroup.created_at !== detail.last_run_at`): do **NOT** claim `"Son kontrolde"` and do **NOT** render accent bars/inline diffs on the table rows (nothing changed in the latest run). Instead show a quiet muted clickable link `Son değişiklik <zaman>` (or hide the summary cleanly) that navigates to the `Değişiklikler` tab (`C1`).
    - **Interactive behavior:** Clicking this summary activates the `Değişiklikler` tab so the user answers "what changed?" at a glance and can jump straight to the run feed in one click.
    - **Mobile (`<= 720px`):** renders as a single clean line directly below the segmented filter row (omitting the leading `"Son kontrolde:"` prefix to avoid line wrap at `360px`).
    - Hidden when no changes exist yet (pre-first-run or silent baseline) or when the latest run was a `bulk_summary` / `incident` (those surface in the contextual banner / `Değişiklikler` tab).

### 1.3 Live Records Table & Mobile Card List
- **Calm, low-chrome aesthetic (~78% fewer framed elements than v1):**
  - **No dedicated Status badge column.** Row state (`Yeni`, `Değişti`, `Kalktı`) sits quietly on the second line under the primary title beside `record_key` (with icon/dot + Turkish label).
  - **Color appears ONLY where something changed:** `new` and `changed` rows get a `2px` inset left bar (`--mark`) and inline field diffs (`old` struck through `→` bold `new` on subtle `--change-bg` pill). Unchanged rows carry zero accent color.
  - **`gone` rows:** muted text, struck-through title, `Kalktı` icon + label; remain inspectable under `Tümü` and `Kalkanlar`.
  - **Schema-driven columns:** Derived from `SourceDetailDTO.record_schema.fields`:
    - Fields with `track_changes === false` (e.g., `views_text`) are excluded from primary columns to avoid noise.
    - Primary title column uses `title` (or first non-key, non-url `str` field) with `record_key` + change indicator underneath.
    - `url` field (when present and `http:`/`https:`) renders as a quiet `44×44px` external-link icon action in the trailing column (`target="_blank" rel="noopener noreferrer"`). Non-http(s) URLs are never rendered as clickable `href`s.
    - Remaining tracked fields (e.g., `deadline`, `stipend`) render as cleanly aligned columns (`date` formatted in `tr-TR`, `int`/`float` right-aligned with `tabular-nums`, inline diff `before → after` when the record changed in the latest run).
  - **Cursor pagination:** If `next_cursor !== null`, show a quiet table footer action `Daha fazla yükle` (`min-height: 44px`) that appends the next page without resetting scroll.
- **Mobile (`<= 720px`):**
  - Sidebar & desktop topbar collapse into a compact `60px` mobile bar: Set A symbol mark (`symbol-only.svg` / `symbol-only-dark.svg`), full-width source selector button (`min-height: 44px`, opens clean bottom/dropdown source list), and live SSE indicator dot.
  - Table hides; semantic `<ul class="cards">` renders borderless hairline cards with `>= 44px` height, `2px` left `--mark` bar on changed/new rows, primary title + key + change marker on top, and two-column key/value footer row (`Son başvuru` / `Tutar` or tracked schema fields) with inline `before → after` diffs. Zero horizontal overflow at `360px`.

### 1.4 Change Feed (`Değişiklikler` Tab)
- Grouped chronologically by `run_id` (most recent run first), separated by `1px` `--hair` dividers (max width `880px`):
  - **Standard diff events (`new`, `changed`, `gone`):** 3-column desktop row (`112px` icon+label | record title + key + inline changed-field diffs | formatted timestamp; stacks cleanly on mobile).
  - **Bulk rotation (`bulk_summary`):** Single quiet summary card (`Dönem listesi yenilendi`, showing `gone_count` removed / `new_count` added / `changed_count` modified as a single notification) with `Kayıtları gör` button switching back to `Kayıtlar`.
  - **Incident (`incident`):** Single quiet alert row explaining `key_drift` (including explicit M1 recovery note) or `consecutive_suspect_escalation` (3 consecutive suspect runs).
  - **Baseline / empty feed:** Quiet explanatory line (`Henüz değişiklik yok. İlk kontrolde N kayıt başlangıç listesi olarak kaydedildi ve bildirim gönderilmedi.`).
  - Supports cursor pagination (`Daha fazla yükle`) when `next_cursor !== null`.

---

## 2. Seven Operational States (Must All Be Implemented & Verified)

1. **SSE Disconnected (`status === "disconnected"`):** Topbar shows warning icon + `Bağlantı kesildi`. Inline banner above content: *"Canlı güncelleme durdu. Tablo son kontrol itibarıyla doğru. Bağlantı geri gelince liste baştan yüklenir, arada kaçan değişiklik kaybolmaz."* Existing table remains readable; reconnecting triggers a full REST refetch.
2. **Key Drift (`health_state === "needs_attention"` with latest `incident.after.reason === "key_drift"`):** Header shows `İlgilenmeniz gerekiyor` (danger icon + label). Contextual banner clearly states: *"Sitedeki tüm kayıt kimlikleri birden değişti. İçerik aynı göründüğü için bunu toplu kalkış/ekleme saymadık; değişiklikler uygulanmadı ve bildirim gitmedi. Önceki kayıtlar gösteriliyor. Bu sürümde Faren kendiliğinden onaramaz: site eski kimliklere döndüğünde bir sonraki kontrol kaynağı yeniden sağlıklı yapar (elle yeniden temel alma M4'te eklenir)."* Prior records stay visible with `Son sağlıklı veri` footer.
3. **Silent Empty / Layout Break (`health_state === "suspect"`, `is_stale === true`):** Header shows `Şüpheli` + `Bayat`. Contextual warning banner shows current count (`Üst üste 3 kontrol böyle geçerse "İlgilenmeniz gerekiyor" olur; bu N.'si`) and preserves prior records with stale footer. After 3rd consecutive suspect run, escalates cleanly to `needs_attention` (`consecutive_suspect_escalation` banner).
4. **Bulk Rotation (`bulk_summary`, `health_state === "healthy"`):** No false alarm storm; single `Toplu` summary entry in `Değişiklikler` with `Kayıtları gör` action.
5. **Silent Baseline (`baseline_established === true`, `change_events.total_count === 0`):** Records table displays the baseline items calmly with zero accent highlights; `Değişiklikler` tab shows quiet baseline note.
6. **Pre-First-Run Empty (`baseline_established === false`, `last_run_at === null`, `active_record_count === 0`):** Quiet empty state explaining that the first check will establish the silent baseline, with a `Şimdi kontrol et` CTA button.
7. **Fetch Error / Interrupted Run (`last_run_status === "fetch_error"` or `"interrupted"`):** Header shows `Kontrol başarısız` warning **beside** preserved `Sağlıklı` status (fetch failure or sandbox/runtime interruption never counts as extraction drift). Contextual banner shows the single-line sanitized `last_error_message` and confirms prior records are untouched (`n2`).

---

## 3. Theme, Color & Accessibility Contract (Fable Ruling 1b)

- **Automatic Theme Selection (`prefers-color-scheme`):**
  - Default `:root` uses **Offset Stone (light)** (`color-scheme: light`).
  - `@media (prefers-color-scheme: dark)` applies **Offset Night (dark)** (`color-scheme: dark`) on `:root:not([data-theme="light"])` (also honoring `[data-theme="dark"]` strictly for test harnesses / future M5 toggle).
  - **No manual theme toggle button** and **no theme persistence** in M1b (both deferred to M5).
- **Zero Hardcoded Hex/Fonts in Components:** All colors, surfaces, borders, radii, and font families come exclusively from CSS custom properties declared in `frontend/src/styles/tokens.css`.
- **Contrast & Brand Guardrails:**
  - `--mark` (`#E0304E` light) is **never** used for normal text — only `2px` row left accent bar, `7px` status dot, and small icons. Normal accent text uses `--accent-text` (`#BE1A3C` light, `>= 5.8:1` on white; `#F8606F` dark on `#0B1110`/`#171D1C`).
  - Danger (`--danger`: `#AF3925` light, `#FE846E` dark) remains visually distinct from accent (`ΔE2000 >= 10`).
  - Links are **always underlined** (`text-decoration: underline`, `text-underline-offset: 3px`) so dark-mode link `#6DA499` never relies on color alone against body text.
  - Every interactive control meets `>= 44×44px` touch target minimum (`min-height: 44px`).
  - Visible keyboard focus ring (`:focus-visible`, `2px solid var(--focus)`), skip link (`İçeriğe geç`), proper landmark/tablist/table semantics, `prefers-reduced-motion` respected.

---

## 4. Data Flow, REST & SSE Contract (Zero Backend/OpenAPI Changes)

- **Strict Read/Write Discipline:**
  - `GET /api/sources`, `GET /api/sources/{id}`, `GET /api/sources/{id}/records?status=all&limit=50`, `GET /api/sources/{id}/change-events?limit=50`, `GET /api/health` are read-only.
  - `POST /api/sources/{id}/run` ALWAYS sends `headers: { "Content-Type": "application/json", Accept: "application/json" }` and `body: "{}"`.
- **SSE Invalidation + Coalesced Refetch + Full Reconnect Hydration:**
  - Connects to `/api/events` via `createSSEConnection` (`frontend/src/api/sseClient.ts`).
  - Incoming non-heartbeat events (`run.started`, `fetch.completed`, `extract.completed`, `diff.computed`, `health.changed`, `run.finished`) trigger a coalesced refetch (debounced/in-flight serialized, aborting superseded fetches) of sources list + active source detail + records + change events.
  - Transitioning `disconnected -> connected` triggers an immediate full REST refetch so zero changes are dropped across outages.
- **Out of Scope for M1b:** Backend/OpenAPI schema changes, scheduler controls, Explorer/onboarding flows (M2c), Analyst briefs & `👍/👎` feedback (M3), manual `rebaseline` (M4), X-Ray & manual theme switcher (M5), MCP/Skills (M6).
